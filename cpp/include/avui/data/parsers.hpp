// Parser library — file 06 §7.4.1 Table 7.12 (AVUI-DAT-021/022/023).
//
// Raw provider output is untrusted byte text: it passes the fixed
// sanitization pipeline (incremental UTF-8 decode → ANSI/CSI strip with OSC
// ALWAYS stripped → tab expansion, text/sanitize) BEFORE any parser runs
// (AVUI-DAT-023). Every parser is a TOTAL function over its input
// (AVUI-DAT-022): a malformed record yields either a counted skip or a
// record carrying an `_error` field — never an exception that kills the
// provider. Malformed counts are first-class metrics surfaced exactly like
// dropped counts (DS:CMP-021, DS:DATA-021).
//
// The parser set and per-parser malformed behavior are exactly Table 7.12;
// `keep_raw` defaults to false for structured parsers and true for
// raw/lines (DS:DATA-050); regex evaluation is budget-bounded per record
// via BudgetRegex.
//
// The conformance corpus lives in committed JSONL data files under
// cpp/tests/data/parsers/ so a cross-language driver can reuse them.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <avui/core/error.hpp>
#include <cstdint>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/data/regex_lite.hpp>

namespace avui::data {

inline constexpr std::uint64_t kDefaultMaxParseBytes =
    8u * 1024u * 1024u;
inline constexpr std::uint64_t kMaxParseBytes = 0x7FFF'FFFFu;
inline constexpr std::uint16_t kMaxParserTabWidth = 255;

// Parser-kind configuration errors (bad options, unknown kind, uncompilable
// pattern) — thrown at declaration time, never per record.
class ParserError : public Error {
public:
  explicit ParserError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "config.validation_failed";
            options.category = ErrorCategory::Config;
            options.scope = ErrorScope::Property;
            options.remediation = "Correct the configuration and retry construction.";
            return options;
        }()) {}
};

// Parser declaration (§7.4.1). `kind` is one of the eleven Table 7.12
// names; `options` carries the kind-specific keys; `keep_raw` overrides the
// per-kind default when present.
struct ParserSpec {
    std::string kind = "raw";
    nlohmann::json options = nlohmann::json::object();
    std::optional<bool> keep_raw;
};

// True when parser syntax itself uses a literal tab delimiter. The fixed
// sanitizer must preserve those tabs until the parser consumes them; tabs in
// ordinary record content are still expanded before parsing.
bool parser_preserves_lexical_tabs(const ParserSpec& spec);

// The eleven Table 7.12 parser kinds.
bool is_parser_kind(std::string_view kind) noexcept;
// keep_raw defaults (DS:DATA-050): true for raw/lines, false otherwise.
bool default_keep_raw(std::string_view kind);

// Incremental UTF-8 decoding under the closed provider `errors` policies.
// `pending` retains at most three bytes between calls. On strict failure the
// function returns false with a display-safe error and emits no replacement.
bool decode_utf8(std::string_view bytes, std::string_view errors,
                 std::string& pending, bool finish, std::string& output,
                 std::string& error);

// Stateful escape stripping and display-cell tab expansion for decoded
// provider text. Escape/control-string state spans feed() calls, so splitting
// OSC/CSI/DCS at an arbitrary source boundary cannot expose its payload.
// Unterminated control strings retain only this fixed state, never payload
// bytes. Instances are single-context and not thread-safe.
class IncrementalParserSanitizer {
  public:
    explicit IncrementalParserSanitizer(std::uint8_t tab_width = 8,
                                        bool preserve_tabs = false);

    std::string feed(std::string_view text);
    // Drops any incomplete escape sequence. Idempotent.
    std::string finish();
    void reset();

  private:
    enum class State : std::uint8_t {
        Normal,
        Escape,
        Csi,
        Osc,
        OscEscape,
        String,
        StringEscape,
        EscapeIntermediate,
    };

    std::uint8_t tab_width_ = 8;
    bool preserve_tabs_ = false;
    std::uint32_t column_ = 0;
    State state_ = State::Normal;
    bool finished_ = false;
};

// The §7.4.1 sanitization stage applied before parsing (AVUI-DAT-023):
// incremental-safe UTF-8 + ANSI/CSI strip + OSC always stripped + tab
// expansion under the same state machine used by streaming providers.
std::string sanitize_for_parsing(std::string_view bytes);
std::string sanitize_for_parsing(std::string_view bytes,
                                 const ParserSpec& spec,
                                 std::uint8_t tab_width = 8);

// A completed parse: records plus the first-class counters. `run_error`
// marks a run-level failure (undecodable json document, jsonl strict bad
// line, regex budget exhaustion) — the provider turns it into a
// quality:error sample, never an exception.
struct ParseOutcome {
    std::vector<nlohmann::json> records;
    std::uint64_t skipped = 0;   // counted skips (skip_empty/skip_pattern,
                                 // kv pairs without sep, on_nomatch=skip…)
    std::uint64_t malformed = 0; // `_error` records + malformed documents
    std::uint64_t short_rows = 0; // columns: short rows padded or skipped
    bool run_error = false;
    std::string error;
};

// Error-record shape (Table 7.12): {"_error": message, "_raw": original}.
nlohmann::json make_error_record(std::string message, std::string raw);

// The streaming parser interface. Text arrives already sanitized
// (sanitize_for_parsing); feed() processes complete lines, holding a
// partial trailing line; take_records() drains parsed records
// incrementally; finish() flushes the tail and reports totals. Parsers are
// single-context objects (one run/batch each) and are NOT thread-safe.
class RecordParser {
  public:
    virtual ~RecordParser() = default;

    // Factory: validates the declaration (unknown kind, bad options,
    // uncompilable regex → ParserError).
    static std::unique_ptr<RecordParser> create(const ParserSpec& spec);

    const std::string& kind() const { return kind_; }
    bool keep_raw() const { return keep_raw_; }

    // Feed sanitized text (line-oriented and document parsers).
    void feed(std::string_view text);
    // Feed an already-structured record (passthrough parser, AVUI-DAT-022:
    // non-conforming structures become counted `_error` records).
    virtual void feed_record(nlohmann::json record);

    // Drain the records parsed so far.
    std::vector<nlohmann::json> take_records();

    std::uint64_t skipped() const { return skipped_; }
    std::uint64_t malformed() const { return malformed_; }
    std::uint64_t short_rows() const { return short_rows_; }
    bool has_run_error() const { return run_error_; }
    const std::string& error() const { return run_error_message_; }

    // True only when the parser retains no incomplete logical record. A
    // long-lived source may re-arm its parser-work byte budget at this exact
    // boundary; whole-document and open multiline parsers return false.
    virtual bool can_checkpoint_stream_progress() const;

    // Flush the partial tail and report the final outcome.
    ParseOutcome finish();

  protected:
    RecordParser(std::string kind, bool keep_raw);

    // One complete line (no trailing '\n'; a trailing '\r' is stripped).
    virtual void process_line(std::string_view line) = 0;
    // The held partial tail at end of input (default: process as a line
    // when non-empty). Document parsers (json, regex multiline) override.
    virtual void process_tail(std::string_view tail);
    // Run-level error hook (json parse failure, jsonl strict, regex budget).
    void set_run_error(std::string message);

    void emit(nlohmann::json record);
    void emit_error(std::string message, std::string raw);
    void note_skipped() { ++skipped_; }
    void note_malformed() { ++malformed_; }
    void note_short_row() { ++short_rows_; }
    bool run_error() const { return run_error_; }
    void require_active() const;
    // attach `_raw` when keep_raw is on (structured parsers only).
    nlohmann::json with_raw(nlohmann::json record, std::string_view raw) const;

    std::string kind_;
    bool keep_raw_;
    std::vector<nlohmann::json> records_;
    std::uint64_t skipped_ = 0;
    std::uint64_t malformed_ = 0;
    std::uint64_t short_rows_ = 0;
    bool run_error_ = false;
    std::string run_error_message_;

  private:
    friend class ParserPipeline;

    std::string pending_; // partial trailing line
    bool finished_ = false;
};

// Fixed decode -> hostile-control sanitization -> total-parser facade for
// untrusted bytes. The byte ceiling bounds retained parser work across
// arbitrary chunks, including whole-document and multiline parser state.
// Long-lived sources may checkpoint only after the parser proves that no
// incomplete logical record remains.
class ParserPipeline {
  public:
    explicit ParserPipeline(
        ParserSpec spec, std::string encoding = "utf-8",
        std::string errors = "replace", std::uint16_t tab_width = 8,
        std::uint64_t max_bytes = kDefaultMaxParseBytes);

    RecordParser& parser() { return *parser_; }
    const RecordParser& parser() const { return *parser_; }

    void feed_bytes(std::string_view chunk);
    void feed_record(nlohmann::json record);
    std::vector<nlohmann::json> take_records();
    bool checkpoint_stream_progress();
    ParseOutcome finish();

    std::uint64_t bytes_since_checkpoint() const { return bytes_; }
    std::uint64_t max_bytes() const { return max_bytes_; }

  private:
    void require_active() const;
    void fail(std::string message, bool malformed);

    std::unique_ptr<RecordParser> parser_;
    IncrementalParserSanitizer sanitizer_;
    std::string errors_;
    std::string decode_pending_;
    std::uint64_t max_bytes_ = kDefaultMaxParseBytes;
    std::uint64_t bytes_ = 0;
    bool finished_ = false;
};

ParseOutcome parse_bytes(
    std::string_view value, const ParserSpec& spec,
    std::string encoding = "utf-8", std::string errors = "replace",
    std::uint16_t tab_width = 8,
    std::uint64_t max_bytes = kDefaultMaxParseBytes);

} // namespace avui::data
