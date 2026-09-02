// TextArea/TextView bounded text substrate (AVUI-WID-015).
#include <avui/widgets/text_buffer.hpp>

#include <algorithm>
#include <limits>
#include <stdexcept>
#include <utility>

#include <avui/text/grapheme.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/text/width.hpp>

namespace avui::widgets {
namespace {

constexpr char32_t kEscape = 0x1B;
constexpr char32_t kBell = 0x07;
constexpr std::size_t kMaxEscapeBytes = 128;
constexpr std::size_t kInputChunkBytes = 64 * 1024;

void checked_add(std::uint64_t& value, std::uint64_t amount,
                 const char* resource) {
    if (amount > std::numeric_limits<std::uint64_t>::max() - value) {
        throw std::overflow_error(std::string(resource) +
                                  " exhausted its unsigned 64-bit domain");
    }
    value += amount;
}

void checked_increment(std::uint64_t& value, const char* resource) {
    checked_add(value, 1, resource);
}

std::uint64_t take_counter(std::uint64_t& next, const char* resource) {
    if (next == std::numeric_limits<std::uint64_t>::max()) {
        throw std::overflow_error(std::string(resource) +
                                  " exhausted its unsigned 64-bit domain");
    }
    const std::uint64_t value = next;
    ++next;
    return value;
}

std::size_t utf8_prefix(std::string_view value, std::size_t byte_limit) {
    std::size_t end = 0;
    for (const text::GraphemeCluster& cluster :
         text::grapheme_clusters(value)) {
        const std::size_t next = cluster.byte_offset + cluster.byte_length;
        if (next > byte_limit) {
            break;
        }
        end = next;
    }
    return end;
}

struct Cluster {
    std::size_t byte = 0;
    std::size_t length = 0;
    std::uint8_t width = 0;
    bool whitespace = false;
};

std::vector<Cluster> clusters(std::string_view value) {
    std::vector<Cluster> out;
    for (const text::GraphemeCluster& grapheme :
         text::grapheme_clusters(value)) {
        const std::string_view part =
            value.substr(grapheme.byte_offset, grapheme.byte_length);
        const text::DecodeResult decoded = text::decode_one(part, 0);
        const bool whitespace =
            decoded.status == text::DecodeStatus::Ok &&
            (decoded.code_point == U' ' || decoded.code_point == U'\t');
        std::uint8_t width = text::grapheme_width(part);
        if (width == 0) {
            width = 1;
        }
        out.push_back(
            Cluster{grapheme.byte_offset, grapheme.byte_length, width,
                    whitespace});
    }
    return out;
}

std::size_t byte_at_grapheme(std::string_view value, std::size_t grapheme) {
    const auto parts = text::grapheme_clusters(value);
    return grapheme >= parts.size() ? value.size() : parts[grapheme].byte_offset;
}

std::vector<std::string> split_lines(std::string_view value) {
    std::vector<std::string> out;
    std::size_t begin = 0;
    while (begin <= value.size()) {
        const std::size_t end = value.find('\n', begin);
        out.emplace_back(value.substr(begin, end == std::string_view::npos
                                                ? value.size() - begin
                                                : end - begin));
        if (end == std::string_view::npos) {
            break;
        }
        begin = end + 1;
    }
    return out;
}

std::string bounded_line(std::string value, std::size_t max_bytes,
                         bool& truncated) {
    const std::string_view marker(kTextLineTruncated);
    if (value.size() <= max_bytes) {
        truncated = false;
        return value;
    }
    const std::size_t prefix_limit = max_bytes - marker.size();
    value.resize(utf8_prefix(value, prefix_limit));
    value += marker;
    truncated = true;
    return value;
}

} // namespace

const char* to_string(TextWrap wrap) noexcept {
    switch (wrap) {
    case TextWrap::None: return "none";
    case TextWrap::Char: return "char";
    case TextWrap::Word: return "word";
    }
    return "word";
}

bool text_wrap_from_string(std::string_view value, TextWrap& out) noexcept {
    if (value == "none") {
        out = TextWrap::None;
    } else if (value == "char") {
        out = TextWrap::Char;
    } else if (value == "word") {
        out = TextWrap::Word;
    } else {
        return false;
    }
    return true;
}

const char* to_string(TextAlign align) noexcept {
    switch (align) {
    case TextAlign::Left: return "left";
    case TextAlign::Center: return "center";
    case TextAlign::Right: return "right";
    }
    return "left";
}

bool text_align_from_string(std::string_view value, TextAlign& out) noexcept {
    if (value == "left") {
        out = TextAlign::Left;
    } else if (value == "center") {
        out = TextAlign::Center;
    } else if (value == "right") {
        out = TextAlign::Right;
    } else {
        return false;
    }
    return true;
}

TextBuffer::TextBuffer() : TextBuffer(Config{}) {}

TextBuffer::TextBuffer(Config config) : config_(config) {
    const std::size_t marker_bytes = std::string_view(kTextLineTruncated).size();
    if (config_.max_lines == 0) {
        throw std::invalid_argument("TextBuffer max_lines must be positive");
    }
    if (config_.max_lines > kMaxTextBufferLines) {
        throw std::invalid_argument("TextBuffer max_lines exceeds its limit");
    }
    if (config_.max_line_bytes < marker_bytes) {
        throw std::invalid_argument(
            "TextBuffer max_line_bytes must fit the truncation marker");
    }
    if (config_.max_line_bytes > kMaxTextLineBytes) {
        throw std::invalid_argument(
            "TextBuffer max_line_bytes exceeds its limit");
    }
    reset_storage();
}

void TextBuffer::reset_storage() {
    const std::uint64_t line_id = take_counter(next_line_id_, "text line id");
    lines_.clear();
    lines_.push_back(TextLine{line_id, 0, {}, false});
    decoder_ = text::Utf8Decoder{};
    escape_state_ = EscapeState::Normal;
    pending_escape_.clear();
    ignore_lf_ = false;
}

std::string TextBuffer::plain_line(std::size_t index) const {
    return text::sanitize(line(index).bytes);
}

std::optional<std::size_t>
TextBuffer::find_line(std::uint64_t line_id) const {
    for (std::size_t index = 0; index < lines_.size(); ++index) {
        if (lines_[index].id == line_id) {
            return index;
        }
    }
    return std::nullopt;
}

std::string TextBuffer::text() const {
    std::string out;
    for (std::size_t i = 0; i < lines_.size(); ++i) {
        if (i != 0) {
            out.push_back('\n');
        }
        out += plain_line(i);
    }
    return out;
}

void TextBuffer::set_text(std::string_view bytes) {
    reset_storage();
    checked_increment(revision_, "text buffer revision");
    notify(TextBufferChange{TextBufferChangeKind::Reset, lines_.front().id, 0,
                            1});
    append_bytes(bytes);
    finish_stream();
}

std::size_t TextBuffer::consume_front_lines(std::size_t count) {
    const std::size_t removable = lines_.empty() ? 0 : lines_.size() - 1;
    const std::size_t removed = std::min(count, removable);
    if (removed == 0) {
        return 0;
    }
    const std::uint64_t first_id = lines_.front().id;
    for (std::size_t index = 0; index < removed; ++index) {
        lines_.pop_front();
    }
    checked_add(dropped_lines_, static_cast<std::uint64_t>(removed),
                "text buffer dropped-lines counter");
    checked_increment(revision_, "text buffer revision");
    notify(TextBufferChange{TextBufferChangeKind::LinesEvicted, first_id, 0,
                            removed});
    return removed;
}

void TextBuffer::append_bytes(std::string_view bytes) {
    for (std::size_t offset = 0; offset < bytes.size();) {
        const std::size_t chunk_size =
            std::min(kInputChunkBytes, bytes.size() - offset);
        append_decoded(decoder_.feed(bytes.substr(offset, chunk_size)));
        offset += chunk_size;
    }
}

void TextBuffer::finish_stream() {
    append_decoded(decoder_.finish());
    escape_state_ = EscapeState::Normal;
    pending_escape_.clear();
}

TextBufferPoint TextBuffer::replace(TextBufferPoint begin, TextBufferPoint end,
                                    std::string_view bytes) {
    std::optional<std::size_t> begin_index = find_line(begin.line_id);
    std::optional<std::size_t> end_index = find_line(end.line_id);
    if (!begin_index.has_value() || !end_index.has_value()) {
        throw std::out_of_range(
            "TextBuffer replace point refers to an evicted line");
    }
    if (*end_index < *begin_index ||
        (*end_index == *begin_index && end.grapheme < begin.grapheme)) {
        std::swap(begin, end);
        std::swap(begin_index, end_index);
    }

    const std::string first = plain_line(*begin_index);
    const std::string last = plain_line(*end_index);
    begin.grapheme = std::min(begin.grapheme, text::grapheme_count(first));
    end.grapheme = std::min(end.grapheme, text::grapheme_count(last));
    const std::size_t begin_byte = byte_at_grapheme(first, begin.grapheme);
    const std::size_t end_byte = byte_at_grapheme(last, end.grapheme);

    TextBuffer inserted(config_);
    inserted.set_text(bytes);
    checked_add(dropped_lines_, inserted.dropped_lines(),
                "text buffer dropped-lines counter");
    checked_add(truncated_lines_, inserted.truncated_lines(),
                "text buffer truncated-lines counter");
    checked_add(replacement_codepoints_, inserted.replacement_codepoints(),
                "text buffer replacement-codepoints counter");
    checked_add(nul_codepoints_, inserted.nul_codepoints(),
                "text buffer NUL-codepoints counter");
    if (inserted.dropped_lines() != 0) {
        notify(TextBufferChange{TextBufferChangeKind::LinesEvicted, 0, 0,
                                static_cast<std::size_t>(
                                    inserted.dropped_lines())});
    }
    std::vector<std::string> replacement = split_lines(inserted.text());
    const std::size_t inserted_line_count = replacement.size() - 1;
    if (inserted_line_count >
        std::numeric_limits<std::uint64_t>::max() - next_line_id_) {
        throw std::overflow_error(
            "text line identity domain cannot fit the replacement");
    }
    if (replacement.size() == 1 && replacement.front().empty() &&
        *begin_index == *end_index && begin.grapheme == end.grapheme) {
        return begin;
    }

    const std::string prefix = first.substr(0, begin_byte);
    const std::string suffix = last.substr(end_byte);
    replacement.front().insert(0, prefix);
    std::size_t result_grapheme = text::grapheme_count(
        replacement.size() == 1 ? replacement.front() : replacement.back());
    replacement.back() += suffix;

    const std::size_t erased_begin = *begin_index + 1;
    const std::size_t erased_count = *end_index - *begin_index;
    for (std::size_t i = 0; i < erased_count; ++i) {
        const std::uint64_t erased_id = lines_[erased_begin].id;
        lines_.erase(lines_.begin() + static_cast<std::ptrdiff_t>(erased_begin));
        checked_increment(revision_, "text buffer revision");
        notify(TextBufferChange{TextBufferChangeKind::LineErased, erased_id,
                                erased_begin, 1});
    }

    TextLine& retained = lines_[*begin_index];
    bool first_truncated = false;
    retained.bytes = bounded_line(std::move(replacement.front()),
                                  config_.max_line_bytes, first_truncated);
    retained.truncated = first_truncated;
    if (first_truncated) {
        checked_increment(truncated_lines_,
                          "text buffer truncated-lines counter");
    }
    checked_increment(retained.revision, "text line revision");
    checked_increment(revision_, "text buffer revision");
    notify(TextBufferChange{TextBufferChangeKind::LineMutated, retained.id,
                            *begin_index, 1});

    std::uint64_t result_line_id = retained.id;
    std::size_t insert_index = *begin_index + 1;
    for (std::size_t i = 1; i < replacement.size(); ++i) {
        bool truncated = false;
        std::string value = bounded_line(std::move(replacement[i]),
                                         config_.max_line_bytes, truncated);
        if (truncated) {
            checked_increment(truncated_lines_,
                              "text buffer truncated-lines counter");
        }
        const std::uint64_t id = take_counter(next_line_id_, "text line id");
        lines_.insert(lines_.begin() + static_cast<std::ptrdiff_t>(insert_index),
                      TextLine{id, 1, std::move(value), truncated});
        checked_increment(revision_, "text buffer revision");
        notify(TextBufferChange{TextBufferChangeKind::LineInserted, id,
                                insert_index, 1});
        result_line_id = id;
        ++insert_index;
    }

    while (lines_.size() > config_.max_lines) {
        const std::uint64_t evicted = lines_.front().id;
        lines_.pop_front();
        checked_increment(dropped_lines_,
                          "text buffer dropped-lines counter");
        checked_increment(revision_, "text buffer revision");
        notify(TextBufferChange{TextBufferChangeKind::LinesEvicted, evicted, 0,
                                1});
    }
    if (!find_line(result_line_id).has_value()) {
        return TextBufferPoint{lines_.front().id, 0};
    }
    const std::size_t result_index = *find_line(result_line_id);
    result_grapheme = std::min(
        result_grapheme, text::grapheme_count(plain_line(result_index)));
    return TextBufferPoint{result_line_id, result_grapheme};
}

void TextBuffer::append_decoded(std::string_view decoded) {
    std::size_t index = 0;
    while (index < decoded.size()) {
        const text::DecodeResult result = text::decode_one(decoded, index);
        if (result.status != text::DecodeStatus::Ok) {
            // Utf8Decoder promises well-formed output. Stay total if a future
            // decoder implementation violates that boundary.
            std::string replacement;
            text::encode_one(text::kReplacementChar, replacement);
            append_code_point(replacement);
            checked_increment(replacement_codepoints_,
                              "text buffer replacement-codepoints counter");
            index += result.length == 0 ? 1 : result.length;
            continue;
        }
        std::string_view encoded = decoded.substr(index, result.length);
        index += result.length;
        char32_t code_point = result.code_point;
        std::string replacement;
        if (code_point == U'\0') {
            text::encode_one(text::kReplacementChar, replacement);
            encoded = replacement;
            code_point = text::kReplacementChar;
            checked_increment(nul_codepoints_,
                              "text buffer NUL-codepoints counter");
            checked_increment(replacement_codepoints_,
                              "text buffer replacement-codepoints counter");
        } else if (code_point == text::kReplacementChar) {
            checked_increment(replacement_codepoints_,
                              "text buffer replacement-codepoints counter");
        }
        append_filtered(code_point, encoded);
    }
}

void TextBuffer::append_filtered(char32_t code_point,
                                 std::string_view encoded) {
    const auto ascii = code_point <= 0x7F
                           ? static_cast<unsigned char>(code_point)
                           : static_cast<unsigned char>(0xFF);
    switch (escape_state_) {
    case EscapeState::Normal:
        if (code_point == kEscape) {
            escape_state_ = EscapeState::Escape;
            return;
        }
        append_plain(code_point, encoded);
        return;
    case EscapeState::Escape:
        if (code_point == kEscape) {
            return;
        }
        if (code_point == U'[') {
            escape_state_ = EscapeState::Csi;
            pending_escape_ = "\x1b[";
            return;
        }
        if (code_point == U']' || code_point == U'P' || code_point == U'X' ||
            code_point == U'^' || code_point == U'_') {
            escape_state_ = EscapeState::String;
            return;
        }
        if (ascii >= 0x20 && ascii <= 0x2F) {
            escape_state_ = EscapeState::Nf;
            return;
        }
        if (ascii >= 0x30 && ascii <= 0x7E) {
            escape_state_ = EscapeState::Normal;
            return;
        }
        escape_state_ = EscapeState::Normal;
        append_filtered(code_point, encoded);
        return;
    case EscapeState::Csi:
        if ((ascii >= 0x30 && ascii <= 0x3F) ||
            (ascii >= 0x20 && ascii <= 0x2F)) {
            if (pending_escape_.size() + encoded.size() <= kMaxEscapeBytes) {
                pending_escape_.append(encoded.data(), encoded.size());
            } else {
                pending_escape_.clear();
                escape_state_ = EscapeState::CsiDrop;
            }
            return;
        }
        if (ascii >= 0x40 && ascii <= 0x7E) {
            if (code_point == U'm') {
                pending_escape_.append(encoded.data(), encoded.size());
                append_code_point(pending_escape_);
            }
            pending_escape_.clear();
            escape_state_ = EscapeState::Normal;
            return;
        }
        pending_escape_.clear();
        escape_state_ = EscapeState::CsiDrop;
        return;
    case EscapeState::CsiDrop:
        if (ascii >= 0x40 && ascii <= 0x7E) {
            escape_state_ = EscapeState::Normal;
        }
        return;
    case EscapeState::String:
        if (code_point == kBell) {
            escape_state_ = EscapeState::Normal;
        } else if (code_point == kEscape) {
            escape_state_ = EscapeState::StringEscape;
        }
        return;
    case EscapeState::StringEscape:
        if (code_point == U'\\') {
            escape_state_ = EscapeState::Normal;
        } else if (code_point != kEscape) {
            escape_state_ = EscapeState::String;
        }
        return;
    case EscapeState::Nf:
        if (ascii >= 0x30 && ascii <= 0x7E) {
            escape_state_ = EscapeState::Normal;
        } else if (!(ascii >= 0x20 && ascii <= 0x2F)) {
            escape_state_ = EscapeState::Normal;
            append_filtered(code_point, encoded);
        }
        return;
    }
}

void TextBuffer::append_plain(char32_t code_point,
                              std::string_view encoded) {
    if (code_point == U'\n' && ignore_lf_) {
        ignore_lf_ = false;
        return;
    }
    ignore_lf_ = false;
    if (code_point == U'\r' || code_point == U'\n') {
        ignore_lf_ = code_point == U'\r';
        start_line();
        return;
    }
    append_code_point(encoded);
}

void TextBuffer::append_code_point(std::string_view encoded) {
    TextLine& current = lines_.back();
    if (current.truncated) {
        return;
    }
    if (current.bytes.size() + encoded.size() > config_.max_line_bytes) {
        truncate_current();
        return;
    }
    current.bytes.append(encoded.data(), encoded.size());
    mutate_line();
}

void TextBuffer::truncate_current() {
    TextLine& current = lines_.back();
    if (current.truncated) {
        return;
    }
    const std::string_view marker(kTextLineTruncated);
    const std::size_t prefix_limit = config_.max_line_bytes - marker.size();
    current.bytes.resize(utf8_prefix(current.bytes, prefix_limit));
    current.bytes += marker;
    current.truncated = true;
    checked_increment(truncated_lines_,
                      "text buffer truncated-lines counter");
    mutate_line();
}

void TextBuffer::mutate_line() {
    TextLine& current = lines_.back();
    checked_increment(current.revision, "text line revision");
    checked_increment(revision_, "text buffer revision");
    notify(TextBufferChange{TextBufferChangeKind::LineMutated, current.id,
                            lines_.size() - 1, 1});
}

void TextBuffer::start_line() {
    const std::uint64_t line_id = take_counter(next_line_id_, "text line id");
    if (lines_.size() == config_.max_lines) {
        const std::uint64_t evicted_id = lines_.front().id;
        lines_.pop_front();
        checked_increment(dropped_lines_,
                          "text buffer dropped-lines counter");
        checked_increment(revision_, "text buffer revision");
        notify(TextBufferChange{TextBufferChangeKind::LinesEvicted, evicted_id,
                                0, 1});
    }
    lines_.push_back(TextLine{line_id, 0, {}, false});
    checked_increment(revision_, "text buffer revision");
    notify(TextBufferChange{TextBufferChangeKind::LineAppended,
                            lines_.back().id, lines_.size() - 1, 1});
}

std::uint64_t TextBuffer::add_observer(Observer observer) {
    if (!observer) {
        throw std::invalid_argument("TextBuffer observer must be callable");
    }
    if (observers_.size() >= kMaxTextBufferObservers) {
        throw std::length_error("TextBuffer observer capacity is exhausted");
    }
    const std::uint64_t id =
        take_counter(next_observer_id_, "text buffer observer id");
    observers_.emplace_back(id, std::move(observer));
    return id;
}

bool TextBuffer::remove_observer(std::uint64_t id) {
    const auto found = std::find_if(
        observers_.begin(), observers_.end(),
        [id](const auto& entry) { return entry.first == id; });
    if (found == observers_.end()) {
        return false;
    }
    observers_.erase(found);
    return true;
}

void TextBuffer::notify(TextBufferChange change) {
    const auto observers = observers_;
    for (const auto& [id, observer] : observers) {
        (void)id;
        if (observer) {
            observer(change);
        }
    }
}

void TextWrapCache::set_layout(TextWrap wrap, std::int32_t content_width) {
    content_width = std::max<std::int32_t>(0, content_width);
    if (wrap_ == wrap && content_width_ == content_width) {
        return;
    }
    wrap_ = wrap;
    content_width_ = content_width;
    entries_.clear();
    checked_increment(stats_.layout_invalidations,
                      "text wrap cache layout-invalidations counter");
}

const std::vector<WrappedTextRow>&
TextWrapCache::rows(const TextLine& line, std::string_view plain_text) {
    if (plain_text.size() > kMaxTextLineBytes) {
        throw std::length_error("TextWrapCache plain text exceeds its limit");
    }
    auto found = entries_.find(line.id);
    if (found != entries_.end() && found->second.revision == line.revision) {
        checked_increment(stats_.hits, "text wrap cache hits counter");
        return found->second.rows;
    }
    Entry entry;
    entry.revision = line.revision;
    entry.rows = compute(plain_text);
    checked_increment(stats_.misses, "text wrap cache misses counter");
    if (found == entries_.end() &&
        entries_.size() >= kMaxTextWrapCacheEntries) {
        checked_increment(stats_.line_invalidations,
                          "text wrap cache line-invalidations counter");
        entries_.erase(entries_.begin());
    }
    found = entries_.insert_or_assign(line.id, std::move(entry)).first;
    return found->second.rows;
}

void TextWrapCache::invalidate_line(std::uint64_t line_id) {
    const auto found = entries_.find(line_id);
    if (found != entries_.end()) {
        checked_increment(stats_.line_invalidations,
                          "text wrap cache line-invalidations counter");
        entries_.erase(found);
    }
}

void TextWrapCache::clear() {
    if (!entries_.empty()) {
        checked_increment(stats_.layout_invalidations,
                          "text wrap cache layout-invalidations counter");
        entries_.clear();
    }
}

std::vector<WrappedTextRow>
TextWrapCache::compute(std::string_view value) const {
    const std::vector<Cluster> parts = clusters(value);
    if (wrap_ == TextWrap::None || content_width_ <= 0 || parts.empty()) {
        return {{std::string(value), 0, parts.size()}};
    }
    std::vector<WrappedTextRow> out;
    std::size_t start = 0;
    while (start < parts.size()) {
        std::size_t end = start;
        std::size_t word_break = start;
        std::uint32_t cells = 0;
        while (end < parts.size()) {
            if (cells + parts[end].width >
                static_cast<std::uint32_t>(content_width_)) {
                break;
            }
            cells += parts[end].width;
            ++end;
            if (parts[end - 1].whitespace) {
                word_break = end;
            }
        }
        if (end == start) {
            end = start + 1; // a wide cluster in a one-cell viewport
        } else if (wrap_ == TextWrap::Word && end < parts.size() &&
                   word_break > start) {
            end = word_break;
        }
        const std::size_t begin_byte = parts[start].byte;
        const std::size_t end_byte =
            end < parts.size() ? parts[end].byte : value.size();
        out.push_back({std::string(value.substr(begin_byte,
                                                end_byte - begin_byte)),
                       start, end});
        start = end;
        if (wrap_ == TextWrap::Word) {
            while (start < parts.size() && parts[start].whitespace) {
                ++start;
            }
        }
    }
    return out;
}

} // namespace avui::widgets
