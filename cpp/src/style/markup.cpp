// AVUI bounded inline markup parser (AVUI-STY-009). Mirrors
// python/avui/style/markup.py exactly: same scan, same diagnostics, same
// byte-offset domains. Keep the two implementations in lockstep.
#include <avui/style/markup.hpp>

#include <stdexcept>
#include <utility>

#include <avui/text/sanitize.hpp>

namespace avui::style {

namespace {

constexpr char kOpenBracket = '[';
constexpr char kCloseBracket = ']';
constexpr char kBackslash = '\\';
constexpr char kSlash = '/';

// The closed set of Unicode whitespace codepoints that survive
// sanitize(): Python's str.strip() removes these from diagnostic
// contexts, so the C++ preview strip must match (Diagnostic context
// parity for pathological previews).
constexpr std::uint32_t kUnicodeWhitespace[] = {
    0x00A0, 0x1680, 0x2000, 0x2001, 0x2002, 0x2003, 0x2004, 0x2005,
    0x2006, 0x2007, 0x2008, 0x2009, 0x200A, 0x2028, 0x2029, 0x202F,
    0x205F, 0x3000,
};

bool is_ascii_ws(char c) {
    return c == ' ' || c == '\t' || c == '\n' || c == '\v' || c == '\f' ||
           c == '\r';
}

// Decode the codepoint starting at `i` (a UTF-8 lead byte). Returns the
// codepoint and its byte length.
std::pair<std::uint32_t, std::size_t> decode_forward(const std::string& s,
                                                      std::size_t i) {
    const auto b = static_cast<unsigned char>(s[i]);
    if (b < 0x80) {
        return {b, 1};
    }
    std::size_t len = 0;
    std::uint32_t cp = 0;
    if ((b & 0xE0) == 0xC0) {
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

// Decode the codepoint ending at `i` (exclusive bound). Returns the
// codepoint and its byte length.
std::pair<std::uint32_t, std::size_t> decode_backward(const std::string& s,
                                                       std::size_t i) {
    std::size_t k = i;
    while (k > 0 &&
           (static_cast<unsigned char>(s[k - 1]) & 0xC0) == 0x80) {
        --k;
    }
    if (k == 0) {
        return {0xFFFD, i};
    }
    const auto start = k - 1;
    while (start > 0 && ((static_cast<unsigned char>(s[start]) & 0xC0) == 0x80 ||
                        ((static_cast<unsigned char>(s[start]) < 0x80))) {
        // The walk above already found the lead byte at k-1.
        break;
    }
    auto [cp, len] = decode_forward(s, k - 1 + 1 - 1);
    (void)len;
    (void)start;
    return {cp, i - (k - 1)};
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

// Diagnostic context preview: sanitize (idempotent here), Unicode
// whitespace strip, 64-codepoint cap with an ellipsis, "<empty>" floor —
// the same value Python records.
std::string preview(std::string_view value) {
    std::string cleaned = avui::text::sanitize(value);
    std::size_t begin = 0;
    while (begin < cleaned.size()) {
        auto [cp, len] = decode_forward(cleaned, begin);
        if (!is_strip_whitespace(cp) || len == 0) {
            break;
        }
        begin += len;
    }
    std::size_t end = cleaned.size();
    while (end > begin) {
        auto [cp, len] = decode_backward(cleaned, end);
        if (!is_strip_whitespace(cp) || len == 0) {
            break;
        }
        end -= len;
    }
    cleaned = cleaned.substr(begin, end - begin);
    // Codepoint count of the raw value drives the cap.
    std::size_t codepoints = 0;
    for (std::size_t i = 0; i < value.size();) {
        auto [cp, len] = decode_forward(std::string(value), i);
        (void)cp;
        if (len == 0) {
            break;
        }
        ++codepoints;
        i += len;
    }
    if (codepoints > 64) {
        std::string capped;
        std::size_t kept = 0;
        for (std::size_t i = 0; i < cleaned.size() && kept < 64;) {
            auto [cp, len] = decode_forward(cleaned, i);
            (void)cp;
            if (len == 0) {
                break;
            }
            capped.append(cleaned, i, len);
            ++kept;
            i += len;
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
            const std::size_t segment_bytes = segment.size();
            const std::size_t segment_start = input_bytes;
            out.append(data, literal_start, open_index - literal_start);
            literal_start = close + 1;
            input_bytes += segment_bytes;
            index = close + 1;
            const std::vector<std::string> words =
                split_words(data.substr(open_index + 1, close - open_index - 1));
            if (words.empty()) {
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
                    style = style.merge(Style{std::nullopt, std::nullopt,
                                             Attrs{}.with(*attr)});
                    continue;
                }
                if (tokens.contains(word)) {
                    style = style.merge(*tokens.find(word));
                    continue;
                }
                if (valid_token_name(word) && word.find('.') != std::string::npos) {
                    unknown.emplace_back(word, true);
                } else {
                    unknown.emplace_back(word, false);
                }
            }
            if (!unknown.empty()) {
                for (const auto& [word, token_shaped] : unknown) {
                    const std::string code =
                        token_shaped ? "markup.unknown_token"
                                      : "markup.unknown_word";
                    const std::string hint =
                        token_shaped
                            ? "define the token or use an attribute word"
                            : "use an attribute word or a semantic token name";
                    record(code, preview(word),
                           "unknown markup word '" + word +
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
            Style cumulative{};
            for (const auto& enclosing : stack) {
                cumulative = cumulative.merge(enclosing.style);
            }
            stack.push_back(OpenTag{out.size(), segment_start,
                                   cumulative.merge(style), segment});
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

} // namespace avui::style
