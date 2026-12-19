// AVUI bounded inline markup parser (AVUI-STY-009). Mirrors
// python/avui/style/markup.py exactly: same scan, same diagnostics, same
// byte-offset domains. Keep the two implementations in lockstep.
#include <avui/style/markup.hpp>

#include <cstdint>
#include <stdexcept>
#include <utility>

#include <avui/text/sanitize.hpp>

namespace avui::style {

namespace {

constexpr char kOpenBracket = '[';
constexpr char kCloseBracket = ']';
constexpr char kBackslash = '\\';

// The closed set of Unicode whitespace codepoints that survive
// sanitize(): Python's str.strip() removes these from diagnostic
// contexts, so the C++ preview strip must match.
constexpr std::uint32_t kUnicodeWhitespace[] = {
    0x00A0, 0x1680, 0x2000, 0x2001, 0x2002, 0x2003, 0x2004, 0x2005,
    0x2006, 0x2007, 0x2008, 0x2009, 0x200A, 0x2028, 0x2029, 0x202F,
    0x205F, 0x3000,
};

constexpr std::size_t kPreviewCodepoints = 64;

bool is_ascii_ws(char c) {
    return c == ' ' || c == '\t' || c == '\n' || c == '\v' || c == '\f' ||
           c == '\r';
}

bool is_strip_whitespace(std::uint32_t cp) {
    if (cp < 0x80) {
        return is_ascii_ws(static_cast<char>(cp));
    }
    for (const auto ws : kUnicodeWhitespace) {
        if (cp == ws) {
            return true;
        }
    }
    return false;
}

// Decode the codepoint starting at `i` (a UTF-8 lead byte); ill-formed
// input decodes as U+FFFD with length 1, mirroring sanitize output.
std::pair<std::uint32_t, std::size_t> decode_forward(const std::string& s,
                                                      std::size_t i) {
    const auto b = static_cast<unsigned char>(s[i]);
    std::size_t len = 0;
    std::uint32_t cp = 0;
    if (b < 0x80) {
        len = 1;
        cp = b;
    } else if ((b & 0xE0) == 0xC0) {
        len = 2;
        cp = b & 0x1F;
    } else if ((b & 0xF0) == 0xE0) {
        len = 3;
        cp = b & 0x0F;
    } else if ((b & 0xF8) == 0xF0) {
        len = 4;
        cp = b & 0x07;
    } else {
        return {0xFFFD, 1};
    }
    if (i + len > s.size()) {
        return {0xFFFD, 1};
    }
    for (std::size_t k = 1; k < len; ++k) {
        cp = (cp << 6) | (static_cast<unsigned char>(s[i + k]) & 0x3F);
    }
    return {cp, len};
}

// Decode the codepoint that ends at `end` (exclusive bound).
std::pair<std::uint32_t, std::size_t> decode_backward(const std::string& s,
                                                       std::size_t end) {
    for (std::size_t len = 1; len <= 4 && len <= end; ++len) {
        const std::size_t start = end - len;
        const auto b = static_cast<unsigned char>(s[start]);
        if ((b & 0xC0) == 0x80) {
            continue; // continuation byte: not a lead
        }
        const auto decoded = decode_forward(s, start);
        if (decoded.second == len && start + len == end) {
            return decoded;
        }
        break;
    }
    return {0xFFFD, 1};
}

// Diagnostic context preview: sanitize (idempotent here), Unicode
// whitespace strip, codepoint cap with an ellipsis, "<empty>" floor —
// the same value Python records through Diagnostic validation.
std::string preview(std::string_view value) {
    std::string cleaned = avui::text::sanitize(value);
    std::size_t begin = 0;
    while (begin < cleaned.size()) {
        const auto decoded = decode_forward(cleaned, begin);
        if (!is_strip_whitespace(decoded.first) || decoded.second == 0) {
            break;
        }
        begin += decoded.second;
    }
    std::size_t end = cleaned.size();
    while (end > begin) {
        const auto decoded = decode_backward(cleaned, end);
        if (!is_strip_whitespace(decoded.first) || decoded.second == 0) {
            break;
        }
        end -= decoded.second;
    }
    cleaned = cleaned.substr(begin, end - begin);

    // Codepoint count of the raw value drives the cap (Python: len(value)).
    const std::string raw(value);
    std::size_t codepoints = 0;
    for (std::size_t i = 0; i < raw.size();) {
        const auto decoded = decode_forward(raw, i);
        if (decoded.second == 0) {
            break;
        }
        ++codepoints;
        i += decoded.second;
    }
    if (codepoints > kPreviewCodepoints) {
        std::string capped;
        std::size_t kept = 0;
        for (std::size_t i = 0; i < cleaned.size() && kept < kPreviewCodepoints;) {
            const auto decoded = decode_forward(cleaned, i);
            if (decoded.second == 0) {
                break;
            }
            capped.append(cleaned, i, decoded.second);
            ++kept;
            i += decoded.second;
        }
        capped.append("…");
        cleaned = std::move(capped);
    }
    if (cleaned.empty()) {
        cleaned = "<empty>";
    }
    return cleaned;
}

// ASCII-whitespace-only word split (parity with the Python splitter).
std::vector<std::string> split_words(std::string_view value) {
    std::vector<std::string> words;
    std::size_t i = 0;
    while (i < value.size()) {
        while (i < value.size() && is_ascii_ws(value[i])) {
            ++i;
        }
        const std::size_t start = i;
        while (i < value.size() && !is_ascii_ws(value[i])) {
            ++i;
        }
        if (i > start) {
            words.emplace_back(value.substr(start, i - start));
        }
    }
    return words;
}

// ASCII identifier byte: digits, letters, underscore. UTF-8 continuation
// bytes never qualify, so a multibyte character before `link=` counts
// as a boundary on both runtimes.
bool is_ascii_identifier_byte(unsigned char b) {
    return (b >= '0' && b <= '9') || (b >= 'A' && b <= 'Z') ||
           (b >= 'a' && b <= 'z') || b == '_';
}

// link="<uri>" attribute scan (the AVUI-REN-002 grammar extension),
// mirroring Python's regex byte-exactly without <regex>: adjacent
// `link=`, double quotes, a non-empty value, and a boundary (start of
// the tag body or a preceding byte that is not an ASCII identifier
// byte), so `blink="..."` never matches. Each match folds to one
// space in the scrubbed copy; URIs collect in order (the last one wins
// through merge).
struct LinkAttributeScan {
    std::vector<std::string> uris;
    std::string scrubbed;
};

LinkAttributeScan scan_link_attributes(std::string_view inner) {
    LinkAttributeScan out;
    for (std::size_t i = 0; i < inner.size();) {
        bool matched = false;
        if (inner.size() - i >= 6 && inner.compare(i, 6, "link=\"") == 0) {
            const bool boundary =
                i == 0 ||
                !is_ascii_identifier_byte(static_cast<unsigned char>(inner[i - 1]));
            if (boundary) {
                const std::size_t close_quote = inner.find('"', i + 6);
                if (close_quote != std::string::npos && close_quote > i + 6) {
                    out.uris.emplace_back(
                        inner.substr(i + 6, close_quote - (i + 6)));
                    out.scrubbed.push_back(' ');
                    i = close_quote + 1;
                    matched = true;
                }
            }
        }
        if (!matched) {
            out.scrubbed.push_back(inner[i]);
            ++i;
        }
    }
    return out;
}

struct AttrWord {
    const char* name;
    Attr attr;
};

const AttrWord kAttrWords[] = {
    {"bold", Attr::Bold},          {"dim", Attr::Dim},
    {"italic", Attr::Italic},      {"underline", Attr::Underline},
    {"underline-double", Attr::UnderlineDouble},
    {"reverse", Attr::Reverse},    {"blink", Attr::Blink},
    {"strike", Attr::Strike},      {"conceal", Attr::Conceal},
};

struct OpenTag {
    std::size_t output_start = 0;
    std::size_t input_start = 0;
    Style style{};
    std::string raw;
};

} // namespace

MarkupResult parse_markup(std::string_view text, const TokenTable& tokens) {
    const std::string data = avui::text::sanitize(text);

    std::string out;
    std::size_t input_bytes = 0;
    std::vector<OpenTag> stack;
    std::vector<MarkupSpan> spans;
    std::vector<Diagnostic> diagnostics;

    const auto record = [&](std::string_view code, std::string_view context,
                            std::string_view message, std::string_view hint) {
        if (diagnostics.size() >= kMaxMarkupDiagnostics) {
            return;
        }
        diagnostics.push_back(Diagnostic{DiagSeverity::Error,
                                      std::string(code),
                                      std::string(context),
                                      std::string(message),
                                      std::string(hint)});
    };

    const std::size_t length = data.size();
    std::size_t index = 0;
    std::size_t literal_start = 0;

    while (index < length) {
        const char character = data[index];
        if (character == kBackslash && index + 1 < length &&
            (data[index + 1] == kOpenBracket ||
             data[index + 1] == kBackslash)) {
            out.append(data, literal_start, index - literal_start);
            out.push_back(data[index + 1]);
            input_bytes += 2;
            index += 2;
            literal_start = index;
        } else if (character == kOpenBracket &&
                   data.compare(index, 3, "[/]") == 0) {
            out.append(data, literal_start, index - literal_start);
            const std::size_t offset = input_bytes;
            input_bytes += 3;
            index += 3;
            literal_start = index;
            if (!stack.empty()) {
                const OpenTag entry = stack.back();
                stack.pop_back();
                spans.push_back(
                    MarkupSpan{entry.output_start, out.size(), entry.style});
            } else {
                record("markup.unterminated_tag", "[/]",
                       "markup close at byte " + std::to_string(offset) +
                           " has no open tag",
                       "open a tag before closing one");
                out.append("[/]");
            }
        } else if (character == kOpenBracket) {
            const std::size_t open_index = index;
            const std::size_t close = data.find(kCloseBracket, open_index + 1);
            if (close == std::string::npos) {
                out.append(data, literal_start, length - literal_start);
                record("markup.unterminated_tag",
                       preview(data.substr(open_index)),
                       "markup tag opened at byte " +
                           std::to_string(input_bytes) +
                           " has no closing bracket",
                       "close the tag or escape the bracket with a backslash");
                input_bytes += length - open_index;
                index = length;
                literal_start = length;
                break;
            }
            const std::string segment =
                std::string(data.substr(open_index, close + 1 - open_index));
            const std::size_t segment_start = input_bytes;
            out.append(data, literal_start, open_index - literal_start);
            literal_start = close + 1;
            input_bytes += segment.size();
            index = close + 1;
            // link="<uri>" extraction happens before the word split, so a
            // link-only tag is a valid open tag (AVUI-REN-002).
            const LinkAttributeScan link_scan = scan_link_attributes(
                data.substr(open_index + 1, close - open_index - 1));
            const std::vector<std::string> words =
                split_words(link_scan.scrubbed);
            if (words.empty() && link_scan.uris.empty()) {
                record("markup.unknown_word", preview(segment),
                       "markup tag at byte " +
                           std::to_string(segment_start) + " has no words",
                       "use an attribute word or a semantic token name");
                out.append(segment);
                continue;
            }
            Style style{};
            std::vector<std::pair<std::string, bool>> unknown;
            for (const auto& word : words) {
                const Attr* attr = nullptr;
                for (const auto& candidate : kAttrWords) {
                    if (word == candidate.name) {
                        attr = &candidate.attr;
                        break;
                    }
                }
                if (attr != nullptr) {
                    style = style.merge(
                        Style{std::nullopt, std::nullopt, Attrs{}.with(*attr)});
                    continue;
                }
                if (tokens.contains(word)) {
                    style = style.merge(*tokens.find(word));
                    continue;
                }
                if (valid_token_name(word) &&
                    word.find('.') != std::string::npos) {
                    unknown.emplace_back(word, true);
                } else {
                    unknown.emplace_back(word, false);
                }
            }
            if (!unknown.empty()) {
                for (const auto& word : unknown) {
                    const bool token_shaped = word.second;
                    const std::string code = token_shaped
                                                 ? "markup.unknown_token"
                                                 : "markup.unknown_word";
                    const std::string hint =
                        token_shaped
                            ? "define the token or use an attribute word"
                            : "use an attribute word or a semantic token name";
                    record(code, preview(word.first),
                           "unknown markup word '" + word.first +
                               "' in tag at byte " +
                               std::to_string(segment_start),
                           hint);
                }
                out.append(segment);
                continue;
            }
            if (stack.size() >= kMaxMarkupDepth) {
                record("markup.depth_overflow", preview(segment),
                       "markup nesting at byte " +
                           std::to_string(segment_start) +
                           " exceeds the maximum depth " +
                           std::to_string(kMaxMarkupDepth),
                       "close an open tag before opening another");
                out.append(segment);
                continue;
            }
            for (const auto& uri : link_scan.uris) {
                style = style.merge(
                    Style{std::nullopt, std::nullopt, Attrs{}, Hyperlink(uri)});
            }
            Style cumulative{};
            for (const auto& enclosing : stack) {
                cumulative = cumulative.merge(enclosing.style);
            }
            OpenTag pushed;
            pushed.output_start = out.size();
            pushed.input_start = segment_start;
            pushed.style = cumulative.merge(style);
            pushed.raw = segment;
            stack.push_back(std::move(pushed));
        } else {
            ++index;
        }
    }

    out.append(data, literal_start, length - literal_start);
    for (const auto& entry : stack) {
        record("markup.unterminated_tag", preview(entry.raw),
               "markup tag opened at byte " +
                   std::to_string(entry.input_start) + " was never closed",
               "add a [/] close tag");
    }
    return MarkupResult{std::move(out), std::move(spans),
                       std::move(diagnostics)};
}

namespace {

bool diagnostics_equal(const Diagnostic& a, const Diagnostic& b) {
    return a.severity == b.severity && a.code == b.code &&
           a.context == b.context && a.message == b.message &&
           a.hint == b.hint;
}

} // namespace

bool MarkupResult::operator==(const MarkupResult& o) const {
    if (text != o.text || spans.size() != o.spans.size() ||
        diagnostics.size() != o.diagnostics.size()) {
        return false;
    }
    for (std::size_t i = 0; i < spans.size(); ++i) {
        if (!(spans[i] == o.spans[i])) {
            return false;
        }
    }
    for (std::size_t i = 0; i < diagnostics.size(); ++i) {
        if (!diagnostics_equal(diagnostics[i], o.diagnostics[i])) {
            return false;
        }
    }
    return true;
}

} // namespace avui::style
