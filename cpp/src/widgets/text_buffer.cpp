// TextArea/TextView bounded text substrate (AVUI-WID-015).
#include <avui/widgets/text_buffer.hpp>

#include <algorithm>
#include <stdexcept>
#include <utility>

#include <avui/text/grapheme.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/text/width.hpp>

namespace avui::widgets {
namespace {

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
    if (config_.max_line_bytes < marker_bytes) {
        throw std::invalid_argument(
            "TextBuffer max_line_bytes must fit the truncation marker");
    }
    reset_storage();
}

void TextBuffer::reset_storage() {
    lines_.clear();
    lines_.push_back(TextLine{next_line_id_++, 0, {}, false});
    decoder_ = text::Utf8Decoder{};
    ignore_lf_ = false;
}

std::string TextBuffer::plain_line(std::size_t index) const {
    return text::sanitize(line(index).bytes);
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
    ++revision_;
    notify(TextBufferChange{TextBufferChangeKind::Reset, lines_.front().id, 0,
                            1});
    append_bytes(bytes);
    finish_stream();
}

void TextBuffer::append_bytes(std::string_view bytes) {
    append_decoded(decoder_.feed(bytes));
}

void TextBuffer::finish_stream() {
    append_decoded(decoder_.finish());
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
            ++replacement_codepoints_;
            index += result.length == 0 ? 1 : result.length;
            continue;
        }
        const std::string_view encoded = decoded.substr(index, result.length);
        index += result.length;
        if (result.code_point == U'\n' && ignore_lf_) {
            ignore_lf_ = false;
            continue;
        }
        ignore_lf_ = false;
        if (result.code_point == U'\r' || result.code_point == U'\n') {
            ignore_lf_ = result.code_point == U'\r';
            start_line();
            continue;
        }
        if (result.code_point == U'\0') {
            std::string replacement;
            text::encode_one(text::kReplacementChar, replacement);
            append_code_point(replacement);
            ++nul_codepoints_;
            ++replacement_codepoints_;
            continue;
        }
        if (result.code_point == text::kReplacementChar) {
            ++replacement_codepoints_;
        }
        append_code_point(encoded);
    }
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
    ++truncated_lines_;
    mutate_line();
}

void TextBuffer::mutate_line() {
    TextLine& current = lines_.back();
    ++current.revision;
    ++revision_;
    notify(TextBufferChange{TextBufferChangeKind::LineMutated, current.id,
                            lines_.size() - 1, 1});
}

void TextBuffer::start_line() {
    if (lines_.size() == config_.max_lines) {
        lines_.pop_front();
        ++dropped_lines_;
        ++revision_;
        notify(TextBufferChange{TextBufferChangeKind::LinesEvicted, 0, 0, 1});
    }
    lines_.push_back(TextLine{next_line_id_++, 0, {}, false});
    ++revision_;
    notify(TextBufferChange{TextBufferChangeKind::LineAppended,
                            lines_.back().id, lines_.size() - 1, 1});
}

std::uint64_t TextBuffer::add_observer(Observer observer) {
    const std::uint64_t id = next_observer_id_++;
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
    ++stats_.layout_invalidations;
}

const std::vector<WrappedTextRow>&
TextWrapCache::rows(const TextLine& line, std::string_view plain_text) {
    auto found = entries_.find(line.id);
    if (found != entries_.end() && found->second.revision == line.revision) {
        ++stats_.hits;
        return found->second.rows;
    }
    ++stats_.misses;
    Entry entry;
    entry.revision = line.revision;
    entry.rows = compute(plain_text);
    found = entries_.insert_or_assign(line.id, std::move(entry)).first;
    return found->second.rows;
}

void TextWrapCache::invalidate_line(std::uint64_t line_id) {
    if (entries_.erase(line_id) != 0) {
        ++stats_.line_invalidations;
    }
}

void TextWrapCache::clear() {
    if (!entries_.empty()) {
        entries_.clear();
        ++stats_.layout_invalidations;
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
