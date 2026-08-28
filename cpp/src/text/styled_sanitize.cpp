// Designated-view SGR sanitization (AVUI-TXT-006).
#include <avui/text/styled_sanitize.hpp>

#include <algorithm>
#include <cstdint>
#include <limits>
#include <vector>

#include <avui/text/utf8.hpp>
#include <avui/text/width.hpp>

namespace avui::text {
namespace {

constexpr unsigned char kEscape = 0x1B;
constexpr unsigned char kBell = 0x07;

bool is_intermediate(unsigned char value) {
    return value >= 0x20 && value <= 0x2F;
}

void set_attr(Style& style, const Style& base, Attr attr, bool enabled) {
    if (enabled) {
        style.attrs = style.attrs.with(attr);
    } else if (base.attrs.has(attr)) {
        style.attrs = style.attrs.with(attr);
    } else {
        style.attrs = style.attrs.without(attr);
    }
}

bool parse_parameters(std::string_view value, std::vector<int>& out) {
    if (value.empty()) {
        out.push_back(0);
        return true;
    }
    std::size_t begin = 0;
    while (begin <= value.size()) {
        const std::size_t end = value.find(';', begin);
        const std::string_view field = value.substr(
            begin,
            end == std::string_view::npos ? value.size() - begin : end - begin);
        if (field.empty()) {
            out.push_back(0);
        } else {
            int parsed = 0;
            for (const char c : field) {
                if (c < '0' || c > '9' ||
                    parsed >
                        (std::numeric_limits<int>::max() - (c - '0')) / 10) {
                    return false;
                }
                parsed = parsed * 10 + (c - '0');
            }
            out.push_back(parsed);
        }
        if (end == std::string_view::npos) {
            return true;
        }
        begin = end + 1;
    }
    return true;
}

void apply_extended_color(const std::vector<int>& values, std::size_t& index,
                          std::optional<Color>& field) {
    if (index + 1 >= values.size()) {
        return;
    }
    const int mode = values[++index];
    if (mode == 5 && index + 1 < values.size()) {
        const int color = values[++index];
        if (color >= 0 && color <= 255) {
            field = Color::indexed(static_cast<std::uint8_t>(color));
        }
    } else if (mode == 2 && index + 3 < values.size()) {
        const int red = values[++index];
        const int green = values[++index];
        const int blue = values[++index];
        if (red >= 0 && red <= 255 && green >= 0 && green <= 255 && blue >= 0 &&
            blue <= 255) {
            field = Color::rgb(static_cast<std::uint8_t>(red),
                               static_cast<std::uint8_t>(green),
                               static_cast<std::uint8_t>(blue));
        }
    }
}

void apply_sgr(std::string_view parameters, const Style& base, Style& style) {
    std::vector<int> values;
    if (!parse_parameters(parameters, values)) {
        return;
    }
    for (std::size_t i = 0; i < values.size(); ++i) {
        const int value = values[i];
        if (value == 0) {
            style = base;
        } else if (value == 1) {
            style.attrs = style.attrs.with(Attr::Bold);
        } else if (value == 2) {
            style.attrs = style.attrs.with(Attr::Dim);
        } else if (value == 3) {
            style.attrs = style.attrs.with(Attr::Italic);
        } else if (value == 4) {
            style.attrs = style.attrs.with(Attr::Underline);
        } else if (value == 5) {
            style.attrs = style.attrs.with(Attr::Blink);
        } else if (value == 7) {
            style.attrs = style.attrs.with(Attr::Reverse);
        } else if (value == 9) {
            style.attrs = style.attrs.with(Attr::Strike);
        } else if (value == 22) {
            set_attr(style, base, Attr::Bold, false);
            set_attr(style, base, Attr::Dim, false);
        } else if (value == 23) {
            set_attr(style, base, Attr::Italic, false);
        } else if (value == 24) {
            set_attr(style, base, Attr::Underline, false);
        } else if (value == 25) {
            set_attr(style, base, Attr::Blink, false);
        } else if (value == 27) {
            set_attr(style, base, Attr::Reverse, false);
        } else if (value == 29) {
            set_attr(style, base, Attr::Strike, false);
        } else if (value >= 30 && value <= 37) {
            style.fg = Color::named(static_cast<std::uint8_t>(value - 30));
        } else if (value >= 90 && value <= 97) {
            style.fg = Color::named(static_cast<std::uint8_t>(value - 90 + 8));
        } else if (value == 38) {
            apply_extended_color(values, i, style.fg);
        } else if (value == 39) {
            style.fg = base.fg;
        } else if (value >= 40 && value <= 47) {
            style.bg = Color::named(static_cast<std::uint8_t>(value - 40));
        } else if (value >= 100 && value <= 107) {
            style.bg = Color::named(static_cast<std::uint8_t>(value - 100 + 8));
        } else if (value == 48) {
            apply_extended_color(values, i, style.bg);
        } else if (value == 49) {
            style.bg = base.bg;
        }
    }
}

void append_styled(StyledText& out, std::string_view bytes,
                   const Style& style) {
    if (bytes.empty()) {
        return;
    }
    const std::size_t offset = out.text.size();
    out.text.append(bytes.data(), bytes.size());
    if (!out.spans.empty() && out.spans.back().style == style &&
        out.spans.back().byte_offset + out.spans.back().byte_length == offset) {
        out.spans.back().byte_length += bytes.size();
    } else {
        out.spans.push_back(StyledTextSpan{offset, bytes.size(), style});
    }
}

std::size_t consume_string(std::string_view bytes, std::size_t begin) {
    std::size_t index = begin;
    while (index < bytes.size()) {
        const auto value = static_cast<unsigned char>(bytes[index]);
        if (value == kBell) {
            return index + 1;
        }
        if (value == kEscape && index + 1 < bytes.size() &&
            bytes[index + 1] == '\\') {
            return index + 2;
        }
        ++index;
    }
    return bytes.size();
}

} // namespace

StyledText sanitize_sgr(std::string_view bytes, const Style& base,
                        const SanitizeOptions& options) {
    StyledText out;
    out.text.reserve(bytes.size());
    Style style = base;
    const std::uint8_t tab_width =
        options.tab_width == 0 ? 1 : options.tab_width;
    std::uint32_t column = 0;

    std::size_t index = 0;
    while (index < bytes.size()) {
        const auto value = static_cast<unsigned char>(bytes[index]);
        if (value == kEscape) {
            if (index + 1 >= bytes.size()) {
                break;
            }
            const auto next = static_cast<unsigned char>(bytes[index + 1]);
            if (next == '[') {
                std::size_t end = index + 2;
                while (end < bytes.size() &&
                       static_cast<unsigned char>(bytes[end]) >= 0x30 &&
                       static_cast<unsigned char>(bytes[end]) <= 0x3F) {
                    ++end;
                }
                while (
                    end < bytes.size() &&
                    is_intermediate(static_cast<unsigned char>(bytes[end]))) {
                    ++end;
                }
                if (end >= bytes.size()) {
                    break;
                }
                const auto final = static_cast<unsigned char>(bytes[end]);
                if (final < 0x40 || final > 0x7E) {
                    break;
                }
                if (final == 'm') {
                    apply_sgr(bytes.substr(index + 2, end - index - 2), base,
                              style);
                }
                index = end + 1;
                continue;
            }
            if (next == ']' || next == 'P' || next == 'X' || next == '^' ||
                next == '_') {
                index = consume_string(bytes, index + 2);
                continue;
            }
            std::size_t end = index + 1;
            while (end < bytes.size() &&
                   is_intermediate(static_cast<unsigned char>(bytes[end]))) {
                ++end;
            }
            index = end < bytes.size() ? end + 1 : bytes.size();
            continue;
        }

        const DecodeResult decoded = decode_one(bytes, index);
        char32_t code_point = kReplacementChar;
        std::string encoded;
        if (decoded.status == DecodeStatus::Ok) {
            code_point = decoded.code_point;
            encoded.assign(bytes, index, decoded.length);
            index += decoded.length;
        } else {
            encode_one(kReplacementChar, encoded);
            index += decoded.status == DecodeStatus::Invalid
                         ? std::max<std::size_t>(1, decoded.length)
                         : 1;
        }
        if (code_point == U'\t') {
            const std::uint32_t spaces = tab_width - (column % tab_width);
            append_styled(out, std::string(spaces, ' '), style);
            column += spaces;
        } else if (code_point == U'\n') {
            append_styled(out, "\n", style);
            column = 0;
        } else if (code_point < 0x20 || code_point == 0x7F ||
                   (code_point >= 0x80 && code_point <= 0x9F)) {
            if (options.control == ControlPolicy::CaretNotation &&
                code_point < 0x80) {
                const char caret[2] = {
                    '^', static_cast<char>(
                             code_point == 0x7F ? '?' : '@' + code_point)};
                append_styled(out, std::string_view(caret, 2), style);
                column += 2;
            } else {
                encoded.clear();
                encode_one(kReplacementChar, encoded);
                append_styled(out, encoded, style);
                ++column;
            }
        } else {
            append_styled(out, encoded, style);
            column += code_point_width(code_point);
        }
    }
    return out;
}

} // namespace avui::text
