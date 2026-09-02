// Bounded multiline text storage and wrapping substrate for TextArea/TextView
// (file 05 §6.2.4, AVUI-WID-015; file 06 §7.5.1 retention discipline).
// Stream bytes are decoded incrementally, binary NUL is made visible, lines
// have stable monotonic identities, and overlong lines are hard-truncated.
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstddef>
#include <cstdint>
#include <deque>
#include <functional>
#include <map>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <avui/text/utf8.hpp>

namespace avui::widgets {

inline constexpr std::size_t kDefaultTextLineBytes = 64 * 1024;
inline constexpr std::size_t kMaxTextBufferLines = 1'100'001;
inline constexpr std::size_t kMaxTextLineBytes = 256 * 1024 * 1024 + 4096;
inline constexpr std::size_t kMaxTextBufferObservers = 4096;
inline constexpr std::size_t kMaxTextWrapCacheEntries = kMaxTextBufferLines;
inline constexpr const char* kTextLineTruncated =
    "\xE2\x80\xA6 [line truncated]";

enum class TextWrap : std::uint8_t { None, Char, Word };
const char* to_string(TextWrap wrap) noexcept;
bool text_wrap_from_string(std::string_view value, TextWrap& out) noexcept;

enum class TextAlign : std::uint8_t { Left, Center, Right };
const char* to_string(TextAlign align) noexcept;
bool text_align_from_string(std::string_view value, TextAlign& out) noexcept;

struct TextLine {
    std::uint64_t id = 0;
    std::uint64_t revision = 0;
    std::string bytes;
    bool truncated = false;
};

enum class TextBufferChangeKind : std::uint8_t {
    Reset,
    LineMutated,
    LineAppended,
    LineInserted,
    LineErased,
    LinesEvicted,
};

struct TextBufferChange {
    TextBufferChangeKind kind = TextBufferChangeKind::LineMutated;
    std::uint64_t line_id = 0;
    std::size_t index = 0;
    std::size_t count = 0;
};

struct TextBufferPoint {
    std::uint64_t line_id = 0;
    std::size_t grapheme = 0;
};

class TextBuffer {
  public:
    struct Config {
        std::size_t max_lines = 10000;
        std::size_t max_line_bytes = kDefaultTextLineBytes;
    };

    TextBuffer();
    explicit TextBuffer(Config config);

    const Config& config() const { return config_; }
    std::size_t size() const { return lines_.size(); }
    bool empty() const {
        return lines_.size() == 1 && lines_.front().bytes.empty();
    }
    const TextLine& line(std::size_t index) const { return lines_.at(index); }
    const TextLine& back() const { return lines_.back(); }
    std::optional<std::size_t> find_line(std::uint64_t line_id) const;
    std::string plain_line(std::size_t index) const;
    std::string text() const;

    // Replacement text is treated as one complete stream and leaves no
    // pending decoder state. append_bytes accepts arbitrarily split UTF-8.
    void set_text(std::string_view bytes);
    void append_bytes(std::string_view bytes);
    void finish_stream();
    // Removes up to `count` complete leading lines while retaining at least
    // one line. Remaining line identities stay stable; one LinesEvicted
    // notification carries the actual count. Used when a bound stream model
    // evicts whole records from its front.
    std::size_t consume_front_lines(std::size_t count);
    // Replaces a grapheme-domain range with display-safe multiline text.
    // Unaffected lines retain identity/revision; the returned point is the
    // insertion end before the preserved suffix. Throws when either stable
    // line ID is no longer retained.
    TextBufferPoint replace(TextBufferPoint begin, TextBufferPoint end,
                            std::string_view bytes);

    std::uint64_t revision() const { return revision_; }
    std::uint64_t dropped_lines() const { return dropped_lines_; }
    std::uint64_t truncated_lines() const { return truncated_lines_; }
    std::uint64_t replacement_codepoints() const {
        return replacement_codepoints_;
    }
    std::uint64_t nul_codepoints() const { return nul_codepoints_; }

    using Observer = std::function<void(const TextBufferChange&)>;
    std::uint64_t add_observer(Observer observer);
    bool remove_observer(std::uint64_t id);

  private:
    enum class EscapeState : std::uint8_t {
        Normal,
        Escape,
        Csi,
        CsiDrop,
        String,
        StringEscape,
        Nf,
    };

    void reset_storage();
    void append_decoded(std::string_view decoded);
    void append_filtered(char32_t code_point, std::string_view encoded);
    void append_plain(char32_t code_point, std::string_view encoded);
    void append_code_point(std::string_view encoded);
    void start_line();
    void mutate_line();
    void truncate_current();
    void notify(TextBufferChange change);

    Config config_;
    std::deque<TextLine> lines_;
    text::Utf8Decoder decoder_;
    EscapeState escape_state_ = EscapeState::Normal;
    std::string pending_escape_;
    bool ignore_lf_ = false;
    std::uint64_t next_line_id_ = 0;
    std::uint64_t revision_ = 0;
    std::uint64_t dropped_lines_ = 0;
    std::uint64_t truncated_lines_ = 0;
    std::uint64_t replacement_codepoints_ = 0;
    std::uint64_t nul_codepoints_ = 0;
    std::uint64_t next_observer_id_ = 1;
    std::vector<std::pair<std::uint64_t, Observer>> observers_;
};

struct WrappedTextRow {
    std::string text;
    std::size_t grapheme_start = 0;
    std::size_t grapheme_end = 0;
};

class TextWrapCache {
  public:
    struct Stats {
        std::uint64_t hits = 0;
        std::uint64_t misses = 0;
        std::uint64_t line_invalidations = 0;
        std::uint64_t layout_invalidations = 0;
    };

    void set_layout(TextWrap wrap, std::int32_t content_width);
    const std::vector<WrappedTextRow>& rows(const TextLine& line,
                                            std::string_view plain_text);
    void invalidate_line(std::uint64_t line_id);
    void clear();

    TextWrap wrap() const { return wrap_; }
    std::int32_t content_width() const { return content_width_; }
    const Stats& stats() const { return stats_; }
    std::size_t entry_count() const { return entries_.size(); }

  private:
    struct Entry {
        std::uint64_t revision = 0;
        std::vector<WrappedTextRow> rows;
    };

    std::vector<WrappedTextRow> compute(std::string_view text) const;

    TextWrap wrap_ = TextWrap::Word;
    std::int32_t content_width_ = 0;
    std::map<std::uint64_t, Entry> entries_;
    Stats stats_;
};

} // namespace avui::widgets
