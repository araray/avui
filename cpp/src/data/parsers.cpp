// Parser library implementation — Table 7.12 (AVUI-DAT-021/022/023).
// Every parser is a total function: malformed records become counted skips
// or `_error` records, never exceptions (AVUI-DAT-022).
#include <avui/data/parsers.hpp>

#include <algorithm>
#include <utility>

#include <avui/text/sanitize.hpp>
#include <avui/text/utf8.hpp>
#include <avui/text/width.hpp>

namespace avui::data {

bool is_parser_kind(std::string_view kind) noexcept {
    static constexpr std::string_view kKinds[] = {
        "raw", "lines", "columns", "csv", "tsv", "json",
        "jsonl", "regex", "kv", "proc", "passthrough",
    };
    for (const std::string_view k : kKinds) {
        if (k == kind) {
            return true;
        }
    }
    return false;
}

bool default_keep_raw(std::string_view kind) {
    // DS:DATA-050: keep_raw doubles memory; true only where the raw line IS
    // the content.
    return kind == "raw" || kind == "lines";
}

bool parser_preserves_lexical_tabs(const ParserSpec& spec) {
    if (spec.kind == "tsv") {
        return true;
    }
    if (!spec.options.is_object()) {
        return false;
    }
    const auto option_is_tab = [&spec](const char* name) {
        const auto it = spec.options.find(name);
        return it != spec.options.end() && it->is_string() &&
               it->get_ref<const std::string&>() == "\t";
    };
    return (spec.kind == "csv" && option_is_tab("delimiter")) ||
           (spec.kind == "columns" && option_is_tab("sep")) ||
           (spec.kind == "kv" &&
            (option_is_tab("sep") || option_is_tab("pair_sep")));
}

bool decode_utf8(std::string_view bytes, std::string_view errors,
                 std::string& pending, bool finish, std::string& output,
                 std::string& error) {
    if (errors != "strict" && errors != "replace" && errors != "ignore") {
        error = "unsupported UTF-8 decoding error policy";
        return false;
    }
    std::string input = std::move(pending);
    pending.clear();
    input.append(bytes.data(), bytes.size());
    std::size_t offset = 0;
    while (offset < input.size()) {
        const text::DecodeResult decoded = text::decode_one(input, offset);
        if (decoded.status == text::DecodeStatus::Ok) {
            output.append(input, offset, decoded.length);
            offset += decoded.length;
            continue;
        }
        if (decoded.status == text::DecodeStatus::Truncated && !finish) {
            pending.assign(input, offset, std::string::npos);
            break;
        }
        if (errors == "strict") {
            error = "invalid UTF-8 under strict decoding policy";
            return false;
        }
        if (errors == "replace") {
            text::encode_one(text::kReplacementChar, output);
        }
        offset += decoded.status == text::DecodeStatus::Invalid
                      ? decoded.length
                      : input.size() - offset;
    }
    return true;
}

IncrementalParserSanitizer::IncrementalParserSanitizer(
    std::uint8_t tab_width, bool preserve_tabs)
    : tab_width_(tab_width == 0 ? 1 : tab_width),
      preserve_tabs_(preserve_tabs) {}

std::string IncrementalParserSanitizer::feed(std::string_view input) {
    if (finished_) {
        throw ParserError("cannot feed a finished parser sanitizer");
    }
    std::string output;
    output.reserve(input.size());
    std::size_t offset = 0;
    while (offset < input.size()) {
        const text::DecodeResult decoded = text::decode_one(input, offset);
        const char32_t code_point =
            decoded.status == text::DecodeStatus::Ok
                ? decoded.code_point
                : text::kReplacementChar;
        const std::size_t length =
            decoded.status == text::DecodeStatus::Ok
                ? decoded.length
                : (decoded.status == text::DecodeStatus::Invalid
                       ? decoded.length
                       : std::size_t{1});
        bool consume = true;
        switch (state_) {
        case State::Normal:
            if (code_point == 0x1B) {
                state_ = State::Escape;
            } else if (code_point == '\t' && preserve_tabs_) {
                output.push_back('\t');
                ++column_;
            } else if (code_point == '\t') {
                const std::uint32_t spaces =
                    tab_width_ - (column_ % tab_width_);
                output.append(spaces, ' ');
                column_ += spaces;
            } else if (code_point == '\n') {
                output.push_back('\n');
                column_ = 0;
            } else if (code_point == '\r' && offset + length < input.size() &&
                       input[offset + length] == '\n') {
                // CRLF is the RFC 4180 record separator: one newline,
                // never a control-rendered pair (see text::sanitize).
                output.push_back('\n');
                offset += length + 1; // CR and LF together
                column_ = 0;
                consume = false;      // offset already advanced
            } else if (code_point < 0x20 || code_point == 0x7F ||
                       (code_point >= 0x80 && code_point <= 0x9F) ||
                       (code_point >= 0xD800 && code_point <= 0xDFFF)) {
                text::encode_one(text::kReplacementChar, output);
                ++column_;
            } else {
                text::encode_one(code_point, output);
                column_ += text::code_point_width(code_point);
            }
            break;
        case State::Escape:
            if (code_point == '[') {
                state_ = State::Csi;
            } else if (code_point == ']') {
                state_ = State::Osc;
            } else if (code_point == 'P' || code_point == 'X' ||
                       code_point == '^' || code_point == '_') {
                state_ = State::String;
            } else if (code_point >= 0x20 && code_point <= 0x2F) {
                state_ = State::EscapeIntermediate;
            } else if (code_point >= 0x30 && code_point <= 0x7E) {
                state_ = State::Normal;
            } else {
                state_ = State::Normal;
                consume = false;
            }
            break;
        case State::Csi:
            if (code_point >= 0x40 && code_point <= 0x7E) {
                state_ = State::Normal;
            }
            break;
        case State::Osc:
            if (code_point == 0x07) {
                state_ = State::Normal;
            } else if (code_point == 0x1B) {
                state_ = State::OscEscape;
            }
            break;
        case State::OscEscape:
            if (code_point == '\\') {
                state_ = State::Normal;
            } else if (code_point != 0x1B) {
                state_ = State::Osc;
            }
            break;
        case State::String:
            if (code_point == 0x1B) {
                state_ = State::StringEscape;
            }
            break;
        case State::StringEscape:
            if (code_point == '\\') {
                state_ = State::Normal;
            } else if (code_point != 0x1B) {
                state_ = State::String;
            }
            break;
        case State::EscapeIntermediate:
            if (code_point >= 0x30 && code_point <= 0x7E) {
                state_ = State::Normal;
            }
            break;
        }
        if (consume) {
            offset += length;
        }
    }
    return output;
}

std::string IncrementalParserSanitizer::finish() {
    if (finished_) {
        return {};
    }
    finished_ = true;
    state_ = State::Normal;
    return {};
}

void IncrementalParserSanitizer::reset() {
    column_ = 0;
    state_ = State::Normal;
    finished_ = false;
}

std::string sanitize_for_parsing(std::string_view bytes) {
    // The §7.4.1 fixed order (AVUI-DAT-023): incremental UTF-8 decode,
    // ANSI/CSI strip with OSC ALWAYS stripped and never interpreted
    // (DS:SEC-011), then display-cell-aware tab expansion.
    IncrementalParserSanitizer sanitizer;
    std::string output = sanitizer.feed(bytes);
    output += sanitizer.finish();
    return output;
}

std::string sanitize_for_parsing(std::string_view bytes,
                                 const ParserSpec& spec,
                                 std::uint8_t tab_width) {
    IncrementalParserSanitizer sanitizer(
        tab_width, parser_preserves_lexical_tabs(spec));
    std::string output = sanitizer.feed(bytes);
    output += sanitizer.finish();
    return output;
}

nlohmann::json make_error_record(std::string message, std::string raw) {
    nlohmann::json record = nlohmann::json::object();
    record["_error"] = std::move(message);
    record["_raw"] = std::move(raw);
    return record;
}

// --- RecordParser base ---

RecordParser::RecordParser(std::string kind, bool keep_raw)
    : kind_(std::move(kind)), keep_raw_(keep_raw) {}

void RecordParser::feed(std::string_view text) {
    require_active();
    if (run_error_) {
        return;
    }
    pending_ += text;
    std::size_t start = 0;
    for (;;) {
        const std::size_t nl = pending_.find('\n', start);
        if (nl == std::string::npos) {
            break;
        }
        std::size_t len = nl - start;
        if (len > 0 && pending_[start + len - 1] == '\r') {
            --len; // tolerate CRLF input
        }
        const std::string_view line(pending_.data() + start, len);
        process_line(line);
        start = nl + 1;
        if (run_error_) {
            // Run-level abort (regex budget, jsonl strict): the rest of the
            // batch is not parsed; counted via the run error itself.
            pending_.clear();
            return;
        }
    }
    pending_.erase(0, start);
}

void RecordParser::feed_record(nlohmann::json record) {
    require_active();
    if (run_error_) {
        return;
    }
    // Only passthrough accepts structured input; everything else counts it
    // as a non-conforming structure (totality, AVUI-DAT-022).
    emit_error("structured record fed to a text parser", record.dump());
}

std::vector<nlohmann::json> RecordParser::take_records() {
    std::vector<nlohmann::json> out;
    out.swap(records_);
    return out;
}

void RecordParser::process_tail(std::string_view tail) {
    if (!tail.empty()) {
        process_line(tail);
    }
}

ParseOutcome RecordParser::finish() {
    require_active();
    finished_ = true;
    if (!run_error_) {
        // process_tail runs even on an EMPTY tail: derived parsers may hold
        // open state (an unterminated CSV quoted field, an incomplete JSON
        // document) that must surface as counted `_error` records at end of
        // stream (Table 7.12 totality, AVUI-DAT-022).
        std::string tail = std::move(pending_);
        pending_.clear();
        process_tail(tail);
    }
    pending_.clear();
    ParseOutcome outcome;
    outcome.records = take_records();
    outcome.skipped = skipped_;
    outcome.malformed = malformed_;
    outcome.short_rows = short_rows_;
    outcome.run_error = run_error_;
    outcome.error = run_error_message_;
    return outcome;
}

bool RecordParser::can_checkpoint_stream_progress() const {
    return pending_.empty();
}

void RecordParser::require_active() const {
    if (finished_) {
        throw ParserError("cannot operate on finished " + kind_ + " parser");
    }
}

void RecordParser::set_run_error(std::string message) {
    run_error_ = true;
    run_error_message_ = std::move(message);
}

void RecordParser::emit(nlohmann::json record) {
    records_.push_back(std::move(record));
}

void RecordParser::emit_error(std::string message, std::string raw) {
    ++malformed_;
    emit(make_error_record(std::move(message), std::move(raw)));
}

nlohmann::json RecordParser::with_raw(nlohmann::json record,
                                      std::string_view raw) const {
    if (keep_raw_ && record.is_object()) {
        record["_raw"] = raw;
    }
    return record;
}

// --- bounded byte pipeline ---

ParserPipeline::ParserPipeline(ParserSpec spec, std::string encoding,
                               std::string errors,
                               std::uint16_t tab_width,
                               std::uint64_t max_bytes)
    : parser_(RecordParser::create(spec)),
      sanitizer_(
          static_cast<std::uint8_t>(tab_width == 0 ? 1 : tab_width),
          parser_preserves_lexical_tabs(spec)),
      errors_(std::move(errors)), max_bytes_(max_bytes) {
    if (encoding != "utf-8" && encoding != "utf8") {
        throw ParserError("parser encoding must be utf-8 in the native core");
    }
    if (errors_ != "strict" && errors_ != "replace" &&
        errors_ != "ignore") {
        throw ParserError("parser errors must be strict, replace, or ignore");
    }
    if (tab_width > kMaxParserTabWidth) {
        throw ParserError("parser tab_width must be in range 0..255");
    }
    if (max_bytes_ == 0 || max_bytes_ > kMaxParseBytes) {
        throw ParserError("parser max_bytes must be in range 1.." +
                          std::to_string(kMaxParseBytes));
    }
}

void ParserPipeline::require_active() const {
    if (finished_) {
        throw ParserError("cannot operate on a finished parser pipeline");
    }
}

void ParserPipeline::fail(std::string message, bool malformed) {
    if (parser_->run_error_) {
        return;
    }
    if (malformed) {
        ++parser_->malformed_;
    }
    parser_->set_run_error(std::move(message));
}

void ParserPipeline::feed_bytes(std::string_view chunk) {
    require_active();
    if (parser_->has_run_error()) {
        return;
    }
    if (chunk.size() > max_bytes_ - bytes_) {
        bytes_ = max_bytes_;
        fail("parser input exceeded " + std::to_string(max_bytes_) +
                 " bytes",
             true);
        return;
    }
    bytes_ += chunk.size();
    std::string decoded;
    std::string error;
    if (!decode_utf8(chunk, errors_, decode_pending_, false, decoded, error)) {
        fail(std::move(error), true);
        return;
    }
    parser_->feed(sanitizer_.feed(decoded));
}

void ParserPipeline::feed_record(nlohmann::json record) {
    require_active();
    if (!parser_->has_run_error()) {
        parser_->feed_record(std::move(record));
    }
}

std::vector<nlohmann::json> ParserPipeline::take_records() {
    return parser_->take_records();
}

bool ParserPipeline::checkpoint_stream_progress() {
    require_active();
    if (parser_->has_run_error()) {
        throw ParserError("cannot checkpoint a failed parser pipeline");
    }
    if (!parser_->can_checkpoint_stream_progress()) {
        return false;
    }
    bytes_ = 0;
    return true;
}

ParseOutcome ParserPipeline::finish() {
    require_active();
    finished_ = true;
    if (!parser_->has_run_error()) {
        std::string decoded;
        std::string error;
        if (!decode_utf8({}, errors_, decode_pending_, true, decoded, error)) {
            fail(std::move(error), true);
        } else {
            parser_->feed(sanitizer_.feed(decoded));
            parser_->feed(sanitizer_.finish());
        }
    }
    return parser_->finish();
}

ParseOutcome parse_bytes(std::string_view value, const ParserSpec& spec,
                         std::string encoding, std::string errors,
                         std::uint16_t tab_width,
                         std::uint64_t max_bytes) {
    ParserPipeline pipeline(spec, std::move(encoding), std::move(errors),
                            tab_width, max_bytes);
    pipeline.feed_bytes(value);
    return pipeline.finish();
}

// --- option helpers ---

namespace {

const nlohmann::json* opt(const nlohmann::json& o, const char* key) {
    const auto it = o.find(key);
    return it == o.end() ? nullptr : &*it;
}

bool opt_bool(const nlohmann::json& o, const char* key, bool fallback,
              const char* kind) {
    const nlohmann::json* v = opt(o, key);
    if (v == nullptr) {
        return fallback;
    }
    if (!v->is_boolean()) {
        throw ParserError(std::string(kind) + ": option '" + key +
                          "' must be a boolean");
    }
    return v->get<bool>();
}

std::string opt_string(const nlohmann::json& o, const char* key,
                       const std::string& fallback, const char* kind) {
    const nlohmann::json* v = opt(o, key);
    if (v == nullptr) {
        return fallback;
    }
    if (!v->is_string()) {
        throw ParserError(std::string(kind) + ": option '" + key +
                          "' must be a string");
    }
    return v->get<std::string>();
}

std::int64_t opt_int(const nlohmann::json& o, const char* key,
                     std::int64_t fallback, const char* kind) {
    const nlohmann::json* v = opt(o, key);
    if (v == nullptr) {
        return fallback;
    }
    if (!v->is_number_integer()) {
        throw ParserError(std::string(kind) + ": option '" + key +
                          "' must be an integer");
    }
    return v->get<std::int64_t>();
}

std::vector<std::string> opt_names(const nlohmann::json& o, const char* key,
                                   const char* kind) {
    std::vector<std::string> names;
    const nlohmann::json* v = opt(o, key);
    if (v == nullptr) {
        return names;
    }
    if (!v->is_array()) {
        throw ParserError(std::string(kind) + ": option '" + key +
                          "' must be an array of strings");
    }
    for (const auto& item : *v) {
        if (!item.is_string()) {
            throw ParserError(std::string(kind) + ": option '" + key +
                              "' must be an array of strings");
        }
        names.push_back(item.get<std::string>());
    }
    return names;
}

std::string trim(std::string_view s) {
    const auto is_space = [](char c) {
        return c == ' ' || c == '\t' || c == '\r' || c == '\n';
    };
    std::size_t lo = 0, hi = s.size();
    while (lo < hi && is_space(s[lo])) {
        ++lo;
    }
    while (hi > lo && is_space(s[hi - 1])) {
        --hi;
    }
    return std::string(s.substr(lo, hi - lo));
}

// Split `s` on whitespace runs (Python str.split semantics) or a literal
// separator, honoring maxsplit (negative = unlimited; n = at most n splits,
// the remainder stays in the last field).
std::vector<std::string> split_fields(std::string_view s,
                                      const std::string& sep,
                                      std::int64_t maxsplit) {
    std::vector<std::string> fields;
    const auto limited = [&]() {
        return maxsplit >= 0 &&
               static_cast<std::int64_t>(fields.size()) >= maxsplit;
    };
    if (sep.empty()) {
        // Whitespace: runs of space/tab; leading whitespace is skipped.
        std::size_t i = 0;
        while (i < s.size()) {
            while (i < s.size() && (s[i] == ' ' || s[i] == '\t')) {
                ++i;
            }
            if (i >= s.size()) {
                break;
            }
            if (limited()) {
                // Remainder (leading whitespace trimmed) is the last field.
                fields.emplace_back(s.substr(i));
                break;
            }
            std::size_t j = i;
            while (j < s.size() && s[j] != ' ' && s[j] != '\t') {
                ++j;
            }
            fields.emplace_back(s.substr(i, j - i));
            i = j;
        }
        return fields;
    }
    std::size_t pos = 0;
    for (;;) {
        if (limited()) {
            fields.emplace_back(s.substr(pos));
            break;
        }
        const std::size_t at = s.find(sep, pos);
        if (at == std::string_view::npos) {
            fields.emplace_back(s.substr(pos));
            break;
        }
        fields.emplace_back(s.substr(pos, at - pos));
        pos = at + sep.size();
    }
    return fields;
}

// --- raw / lines ---

class RawParser final : public RecordParser {
  public:
    RawParser(bool keep_raw) : RecordParser("raw", keep_raw) {}
    // Never malformed after decoding (Table 7.12): one record per line.
    void process_line(std::string_view line) override {
        emit(nlohmann::json{{"line", line}});
    }
};

class LinesParser final : public RecordParser {
  public:
    LinesParser(bool keep_raw, const nlohmann::json& o)
        : RecordParser("lines", keep_raw),
          strip_(opt_bool(o, "strip", false, "lines")),
          skip_empty_(opt_bool(o, "skip_empty", false, "lines")) {
        const std::string pattern = opt_string(o, "skip_pattern", "", "lines");
        if (!pattern.empty()) {
            BudgetRegex::CompileError error;
            if (!BudgetRegex::compile(pattern, skip_pattern_, error)) {
                throw ParserError(text::sanitize(
                    "lines: skip_pattern does not compile: " + error.message));
            }
            has_skip_pattern_ = true;
        }
    }

    void process_line(std::string_view line) override {
        std::string value = strip_ ? trim(line) : std::string(line);
        if (skip_empty_ && value.empty()) {
            note_skipped(); // counted separately from malformed (Table 7.12)
            return;
        }
        if (has_skip_pattern_) {
            const auto m = skip_pattern_.search(value);
            if (m.budget_exceeded) {
                set_run_error("lines: skip_pattern too slow");
                return;
            }
            if (m.matched) {
                note_skipped();
                return;
            }
        }
        emit(nlohmann::json{{"line", value}});
    }

  private:
    bool strip_;
    bool skip_empty_;
    bool has_skip_pattern_ = false;
    BudgetRegex skip_pattern_;
};

// --- columns ---

class ColumnsParser final : public RecordParser {
  public:
    ColumnsParser(bool keep_raw, const nlohmann::json& o)
        : RecordParser("columns", keep_raw) {
        const std::string sep = opt_string(o, "sep", "whitespace", "columns");
        sep_ = sep == "whitespace" ? "" : sep; // "" = whitespace runs
        header_ = opt_bool(o, "header", false, "columns");
        skip_rows_ = opt_int(o, "skip_rows", 0, "columns");
        names_ = opt_names(o, "names", "columns");
        maxsplit_ = opt_int(o, "maxsplit", -1, "columns");
        // DS:DATA-020: with `names`, maxsplit defaults to len(names) − 1 so
        // `ps -eo pid,comm` splits into exactly two fields even when comm
        // contains spaces.
        if (maxsplit_ < 0 && !names_.empty()) {
            maxsplit_ = static_cast<std::int64_t>(names_.size()) - 1;
        }
        short_policy_ = opt_string(o, "short_rows", "pad", "columns");
        if (short_policy_ != "pad" && short_policy_ != "skip") {
            throw ParserError(
                "columns: short_rows must be 'pad' or 'skip'");
        }
    }

    void process_line(std::string_view line) override {
        if (skipped_rows_ < skip_rows_) {
            ++skipped_rows_;
            note_skipped();
            return;
        }
        if (header_ && names_.empty() && !header_consumed_) {
            header_consumed_ = true;
            names_ = split_fields(line, sep_, maxsplit_);
            return;
        }
        header_consumed_ = true;
        const std::vector<std::string> fields = split_fields(line, sep_, maxsplit_);
        if (fields.empty()) {
            return; // empty line: no record, nothing to count
        }
        nlohmann::json record = nlohmann::json::object();
        if (!names_.empty()) {
            if (fields.size() < names_.size()) {
                // Short rows: padded with nulls or skipped per declaration;
                // both counted (Table 7.12).
                note_short_row();
                if (short_policy_ == "skip") {
                    note_skipped();
                    return;
                }
            }
            for (std::size_t i = 0; i < names_.size(); ++i) {
                record[names_[i]] =
                    i < fields.size() ? nlohmann::json(fields[i])
                                      : nlohmann::json(nullptr);
            }
        } else {
            for (std::size_t i = 0; i < fields.size(); ++i) {
                record["c" + std::to_string(i)] = fields[i];
            }
        }
        emit(with_raw(std::move(record), line));
    }

  private:
    std::string sep_;
    bool header_ = false;
    bool header_consumed_ = false;
    std::int64_t skip_rows_ = 0;
    std::int64_t skipped_rows_ = 0;
    std::int64_t maxsplit_ = -1;
    std::vector<std::string> names_;
    std::string short_policy_;
};

// --- csv / tsv (RFC 4180 quoting; incremental quote-state machine) ---

class CsvParser final : public RecordParser {
  public:
    CsvParser(bool keep_raw, const nlohmann::json& o, bool tsv)
        : RecordParser(tsv ? "tsv" : "csv", keep_raw) {
        const std::string delim =
            tsv ? "\t" : opt_string(o, "delimiter", ",", kind_.c_str());
        if (delim.size() != 1) {
            throw ParserError(kind_ + ": delimiter must be one character");
        }
        delimiter_ = delim[0];
        const std::string q = opt_string(o, "quotechar", "\"", kind_.c_str());
        if (q.size() != 1 || delimiter_ == q[0]) {
            throw ParserError(kind_ + ": quotechar must be one character "
                                      "distinct from the delimiter");
        }
        quote_ = q[0];
        header_ = opt_bool(o, "header", false, kind_.c_str());
        names_ = opt_names(o, "names", kind_.c_str());
        const std::string dialect = opt_string(o, "dialect", "excel", kind_.c_str());
        if (dialect != "excel") {
            throw ParserError(kind_ + ": unsupported dialect '" + dialect +
                              "' (RFC 4180 'excel' only)");
        }
    }

    void process_line(std::string_view line) override {
        // Continue an open quoted field across physical lines (RFC 4180).
        if (in_quote_) {
            cur_field_ += '\n';
        }
        for (std::size_t i = 0; i < line.size(); ++i) {
            const char c = line[i];
            if (in_quote_) {
                if (c == quote_) {
                    if (i + 1 < line.size() && line[i + 1] == quote_) {
                        cur_field_ += quote_; // "" escape
                        ++i;
                    } else {
                        in_quote_ = false;
                    }
                } else {
                    cur_field_ += c;
                }
                continue;
            }
            if (c == quote_ && cur_field_.empty()) {
                in_quote_ = true;
            } else if (c == delimiter_) {
                fields_.push_back(std::move(cur_field_));
                cur_field_.clear();
            } else {
                cur_field_ += c;
            }
        }
        if (in_quote_) {
            return; // record continues on the next physical line
        }
        complete_record(line);
    }

    void process_tail(std::string_view tail) override {
        if (in_quote_) {
            // Unterminated quotes yield `_error` records, counted.
            cur_field_.clear();
            fields_.clear();
            in_quote_ = false;
            emit_error(kind_ + ": unterminated quoted field",
                       std::string(tail));
            return;
        }
        if (!tail.empty()) {
            process_line(tail);
        }
    }

    bool can_checkpoint_stream_progress() const override {
        return RecordParser::can_checkpoint_stream_progress() && !in_quote_;
    }

  private:
    void complete_record(std::string_view raw) {
        fields_.push_back(std::move(cur_field_));
        cur_field_.clear();
        const std::size_t width = fields_.size();
        if (header_ && names_.empty() && !header_consumed_) {
            header_consumed_ = true;
            names_ = std::move(fields_);
            fields_.clear();
            return;
        }
        header_consumed_ = true;
        if (!names_.empty() && width != names_.size()) {
            // Column-count mismatches yield `_error` records (Table 7.12).
            const std::string raw_copy(raw);
            fields_.clear();
            emit_error(kind_ + ": column-count mismatch (got " +
                           std::to_string(width) + ", expected " +
                           std::to_string(names_.size()) + ")",
                       raw_copy);
            return;
        }
        nlohmann::json record = nlohmann::json::object();
        if (!names_.empty()) {
            for (std::size_t i = 0; i < names_.size(); ++i) {
                record[names_[i]] = fields_[i];
            }
        } else {
            for (std::size_t i = 0; i < fields_.size(); ++i) {
                record["c" + std::to_string(i)] = fields_[i];
            }
        }
        const std::string raw_copy(raw);
        fields_.clear();
        emit(with_raw(std::move(record), raw_copy));
    }

    char delimiter_ = ',';
    char quote_ = '"';
    bool header_ = false;
    bool header_consumed_ = false;
    std::vector<std::string> names_;
    // Incremental record state:
    std::vector<std::string> fields_;
    std::string cur_field_;
    bool in_quote_ = false;
};

// --- json (whole document) ---

class JsonParser final : public RecordParser {
  public:
    JsonParser(bool keep_raw, const nlohmann::json& o)
        : RecordParser("json", keep_raw),
          path_(opt_string(o, "path", "", "json")),
          array_(opt_bool(o, "array", false, "json")) {}

    void process_line(std::string_view line) override {
        doc_ += line;
        doc_ += '\n';
    }

    void process_tail(std::string_view tail) override {
        doc_ += tail;
        nlohmann::json doc =
            nlohmann::json::parse(doc_, nullptr, /*allow_exceptions=*/false);
        if (doc.is_discarded()) {
            // Undecodable document = one run-level error (Table 7.12), NOT
            // per-record errors.
            ++malformed_;
            set_run_error("json: undecodable document");
            return;
        }
        nlohmann::json* value = &doc;
        if (!path_.empty()) {
            value = navigate(doc);
            if (value == nullptr) {
                set_run_error("json: path '" + path_ + "' not found");
                return;
            }
        }
        if (value->is_array()) {
            for (const auto& element : *value) {
                emit_record(element);
            }
        } else {
            emit_record(*value);
        }
    }

    bool can_checkpoint_stream_progress() const override { return false; }

  private:
    nlohmann::json* navigate(nlohmann::json& doc) {
        nlohmann::json* cur = &doc;
        if (path_.front() == '/') {
            // JSON Pointer spelling.
            try {
                cur = &doc.at(nlohmann::json::json_pointer(path_));
            } catch (...) {
                return nullptr;
            }
            return cur;
        }
        // Dotted path spelling ("a.b.0"); numeric segments index arrays.
        std::size_t pos = 0;
        while (pos <= path_.size()) {
            const std::size_t dot = path_.find('.', pos);
            const std::string seg =
                path_.substr(pos, dot == std::string::npos
                                      ? std::string::npos
                                      : dot - pos);
            if (seg.empty()) {
                return nullptr;
            }
            if (cur->is_object()) {
                const auto it = cur->find(seg);
                if (it == cur->end()) {
                    return nullptr;
                }
                cur = &*it;
            } else if (cur->is_array()) {
                std::size_t idx = 0;
                const char* begin = seg.c_str();
                char* end = nullptr;
                const unsigned long parsed = std::strtoul(begin, &end, 10);
                if (end == begin || *end != '\0') {
                    return nullptr;
                }
                idx = static_cast<std::size_t>(parsed);
                if (idx >= cur->size()) {
                    return nullptr;
                }
                cur = &(*cur)[idx];
            } else {
                return nullptr;
            }
            if (dot == std::string::npos) {
                break;
            }
            pos = dot + 1;
        }
        return cur;
    }

    void emit_record(const nlohmann::json& value) {
        if (value.is_object()) {
            emit(with_raw(value, ""));
        } else {
            // Non-object extractions are wrapped so records stay mappings.
            emit(nlohmann::json{{"value", value}});
        }
    }

    std::string path_;
    bool array_ = false;
    std::string doc_;
};

// --- jsonl ---

class JsonlParser final : public RecordParser {
  public:
    JsonlParser(bool keep_raw, const nlohmann::json& o)
        : RecordParser("jsonl", keep_raw),
          strict_(opt_bool(o, "strict", false, "jsonl")) {}

    void process_line(std::string_view line) override {
        if (trim(line).empty()) {
            return; // blank lines carry no record; not counted
        }
        nlohmann::json value = nlohmann::json::parse(
            line, nullptr, /*allow_exceptions=*/false);
        if (value.is_discarded()) {
            if (strict_) {
                // strict: a bad line is a run-level error (Table 7.12).
                ++malformed_;
                set_run_error("jsonl: malformed line under strict mode");
                return;
            }
            emit_error("jsonl: malformed line", std::string(line));
            return;
        }
        if (!value.is_object()) {
            value = nlohmann::json{{"value", value}};
        }
        emit(with_raw(std::move(value), line));
    }

  private:
    bool strict_;
};

// --- regex ---

class RegexParser final : public RecordParser {
  public:
    RegexParser(bool keep_raw, const nlohmann::json& o)
        : RecordParser("regex", keep_raw) {
        const std::string pattern = opt_string(o, "pattern", "", "regex");
        if (pattern.empty()) {
            throw ParserError("regex: option 'pattern' is required");
        }
        multiline_ = opt_bool(o, "multiline", false, "regex");
        on_nomatch_ = opt_string(o, "on_nomatch", "skip", "regex");
        if (on_nomatch_ != "skip" && on_nomatch_ != "raw" &&
            on_nomatch_ != "error") {
            throw ParserError(
                "regex: on_nomatch must be 'skip', 'raw', or 'error'");
        }
        budget_ = static_cast<std::uint64_t>(
            opt_int(o, "budget", 0, "regex")); // 0 → engine default
        BudgetRegex::CompileError error;
        if (!BudgetRegex::compile(pattern, regex_, error, multiline_)) {
            throw ParserError(text::sanitize(
                "regex: pattern does not compile: " + error.message));
        }
    }

    void process_line(std::string_view line) override {
        if (multiline_) {
            doc_ += line;
            doc_ += '\n';
            return;
        }
        apply(line, line);
    }

    void process_tail(std::string_view tail) override {
        if (multiline_) {
            doc_ += tail;
            apply(doc_, "");
            return;
        }
        if (!tail.empty()) {
            process_line(tail);
        }
    }

    bool can_checkpoint_stream_progress() const override {
        return !multiline_ && RecordParser::can_checkpoint_stream_progress();
    }

  private:
    void apply(std::string_view text, std::string_view raw) {
        if (run_error()) {
            return;
        }
        const auto m = regex_.search(text, budget_);
        if (m.budget_exceeded) {
            // Budget-bounded per record (AVUI-DAT-022): a pattern exceeding
            // the budget aborts the parse with a "pattern too slow"
            // run-level error — a diagnostic, never a hang.
            set_run_error("regex: pattern too slow (budget exhausted)");
            return;
        }
        if (!m.matched) {
            if (on_nomatch_ == "skip") {
                note_skipped();
            } else if (on_nomatch_ == "raw") {
                emit(nlohmann::json{{"line", text}});
            } else {
                emit_error("regex: no match", std::string(raw));
            }
            return;
        }
        nlohmann::json record = nlohmann::json::object();
        if (m.named.empty()) {
            record["match"] = m.matched_text;
        } else {
            for (const auto& [name, value] : m.named) {
                record[name] = value;
            }
        }
        emit(with_raw(std::move(record), raw));
    }

    BudgetRegex regex_;
    bool multiline_ = false;
    std::string on_nomatch_;
    std::uint64_t budget_ = 0;
    std::string doc_;
};

// --- kv ---

class KvParser final : public RecordParser {
  public:
    KvParser(bool keep_raw, const nlohmann::json& o)
        : RecordParser("kv", keep_raw),
          sep_(opt_string(o, "sep", "=", "kv")),
          pair_sep_(opt_string(o, "pair_sep", "\n", "kv")),
          unquote_(opt_bool(o, "unquote", false, "kv")) {
        if (sep_.empty()) {
            throw ParserError("kv: sep must not be empty");
        }
    }

    void process_line(std::string_view line) override {
        nlohmann::json record = nlohmann::json::object();
        std::vector<std::string_view> pairs;
        if (pair_sep_ == "\n") {
            pairs.push_back(line);
        } else {
            std::size_t pos = 0;
            for (;;) {
                const std::size_t at = line.find(pair_sep_, pos);
                if (at == std::string_view::npos) {
                    pairs.push_back(line.substr(pos));
                    break;
                }
                pairs.push_back(line.substr(pos, at - pos));
                pos = at + pair_sep_.size();
            }
        }
        for (const std::string_view pair : pairs) {
            if (trim(pair).empty()) {
                continue;
            }
            const std::size_t at = pair.find(sep_);
            if (at == std::string_view::npos) {
                // Pairs without sep are skipped and counted (Table 7.12).
                note_skipped();
                continue;
            }
            std::string key(pair.substr(0, at));
            std::string value(pair.substr(at + sep_.size()));
            if (unquote_ && value.size() >= 2 &&
                (value.front() == '"' || value.front() == '\'') &&
                value.back() == value.front()) {
                value = value.substr(1, value.size() - 2);
            }
            record[key] = value;
        }
        if (!record.empty()) {
            emit(with_raw(std::move(record), line));
        }
    }

  private:
    std::string sep_;
    std::string pair_sep_;
    bool unquote_;
};

// --- proc (well-known Linux formats) ---

class ProcParser final : public RecordParser {
  public:
    ProcParser(bool keep_raw, const nlohmann::json& o)
        : RecordParser("proc", keep_raw),
          format_(opt_string(o, "format", "", "proc")) {
        if (format_ != "stat" && format_ != "meminfo") {
            throw ParserError("proc: format must be 'stat' or 'meminfo'");
        }
    }

    void process_line(std::string_view line) override {
        if (format_ == "meminfo") {
            parse_meminfo(line);
        } else {
            parse_stat(line);
        }
    }

  private:
    void parse_meminfo(std::string_view line) {
        // "MemTotal:       16384000 kB" → {"name","value","unit"?}
        const std::size_t colon = line.find(':');
        if (colon == std::string_view::npos || colon == 0) {
            emit_error("proc/meminfo: format violation (missing 'key:')",
                       std::string(line));
            return;
        }
        const std::string name(line.substr(0, colon));
        const std::vector<std::string> rest =
            split_fields(line.substr(colon + 1), "", -1);
        if (rest.empty()) {
            emit_error("proc/meminfo: format violation (missing value)",
                       std::string(line));
            return;
        }
        const char* begin = rest[0].c_str();
        char* end = nullptr;
        const long long value = std::strtoll(begin, &end, 10);
        if (end == begin || *end != '\0') {
            emit_error("proc/meminfo: format violation (non-numeric value)",
                       std::string(line));
            return;
        }
        nlohmann::json record = nlohmann::json::object();
        record["name"] = name;
        record["value"] = value;
        if (rest.size() > 1) {
            record["unit"] = rest[1];
        }
        emit(with_raw(std::move(record), line));
    }

    void parse_stat(std::string_view line) {
        // "pid (comm) state ppid …" — comm may contain spaces/parens, so it
        // is read between the first '(' and the LAST ')'.
        const std::size_t open = line.find('(');
        const std::size_t close = line.rfind(')');
        if (open == std::string_view::npos ||
            close == std::string_view::npos || close <= open) {
            emit_error("proc/stat: format violation (no (comm) field)",
                       std::string(line));
            return;
        }
        const std::string pid_text = trim(line.substr(0, open));
        const char* begin = pid_text.c_str();
        char* end = nullptr;
        const long long pid = std::strtoll(begin, &end, 10);
        if (end == begin || *end != '\0') {
            emit_error("proc/stat: format violation (bad pid)",
                       std::string(line));
            return;
        }
        const std::vector<std::string> rest =
            split_fields(line.substr(close + 1), "", -1);
        if (rest.size() < 2) {
            emit_error("proc/stat: format violation (missing state/ppid)",
                       std::string(line));
            return;
        }
        nlohmann::json record = nlohmann::json::object();
        record["pid"] = pid;
        record["comm"] = std::string(line.substr(open + 1, close - open - 1));
        record["state"] = rest[0];
        const char* pbegin = rest[1].c_str();
        char* pend = nullptr;
        const long long ppid = std::strtoll(pbegin, &pend, 10);
        if (pend == pbegin || *pend != '\0') {
            emit_error("proc/stat: format violation (bad ppid)",
                       std::string(line));
            return;
        }
        record["ppid"] = ppid;
        emit(with_raw(std::move(record), line));
    }

    std::string format_;
};

// --- passthrough ---

class PassthroughParser final : public RecordParser {
  public:
    explicit PassthroughParser(bool keep_raw)
        : RecordParser("passthrough", keep_raw) {}

    // Records arrive already structured (callable/combined providers);
    // non-conforming structures become counted `_error` records.
    void feed_record(nlohmann::json record) override {
        require_active();
        if (run_error()) {
            return;
        }
        if (record.is_object()) {
            emit(std::move(record));
        } else {
            emit_error("passthrough: non-conforming record (not an object)",
                       record.dump());
        }
    }

    void process_line(std::string_view line) override {
        emit_error("passthrough: non-conforming record (raw text)",
                   std::string(line));
    }
};

} // namespace

std::unique_ptr<RecordParser> RecordParser::create(const ParserSpec& spec) {
    if (!is_parser_kind(spec.kind)) {
        throw ParserError("unknown parser kind '" + spec.kind + "'");
    }
    const bool keep_raw =
        spec.keep_raw.has_value() ? *spec.keep_raw : default_keep_raw(spec.kind);
    const nlohmann::json& o =
        spec.options.is_object() ? spec.options : nlohmann::json::object();
    if (spec.kind == "raw") {
        return std::make_unique<RawParser>(keep_raw);
    }
    if (spec.kind == "lines") {
        return std::make_unique<LinesParser>(keep_raw, o);
    }
    if (spec.kind == "columns") {
        return std::make_unique<ColumnsParser>(keep_raw, o);
    }
    if (spec.kind == "csv") {
        return std::make_unique<CsvParser>(keep_raw, o, false);
    }
    if (spec.kind == "tsv") {
        return std::make_unique<CsvParser>(keep_raw, o, true);
    }
    if (spec.kind == "json") {
        return std::make_unique<JsonParser>(keep_raw, o);
    }
    if (spec.kind == "jsonl") {
        return std::make_unique<JsonlParser>(keep_raw, o);
    }
    if (spec.kind == "regex") {
        return std::make_unique<RegexParser>(keep_raw, o);
    }
    if (spec.kind == "kv") {
        return std::make_unique<KvParser>(keep_raw, o);
    }
    if (spec.kind == "proc") {
        return std::make_unique<ProcParser>(keep_raw, o);
    }
    return std::make_unique<PassthroughParser>(keep_raw);
}

} // namespace avui::data
