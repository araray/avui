// AVUI VT screen projection (AVUI-TEST-041) — the C++ mirror of
// Python's avui.testing.VtScreen: applies AVUI's ANSI/VT output bytes to a
// visible cell canvas so terminal-facing tests assert what a user would
// actually see. The token families, dispatch order, retention rules, and
// alternate-screen gating match the Python realization exactly:
//   * CSI   ESC [ params* intermediates* final      (incomplete retained,
//          a bad final byte retains the token forever);
//   * OSC   ESC ] body (BEL | ESC '\')           (unterminated retained,
//          ESC not followed by '\' retains forever);
//   * two-byte escapes ESC <byte>               (consumed, no action);
//   * C0 controls + DEL                         (\r and \n act only while
//          the alternate screen is active; others are consumed, no action);
//   * text runs, which require a following control byte (ESC counts as
//          the stopper) and are written only while alternate.
#include <avui/testing/vt_screen.hpp>

#include <algorithm>
#include <cstdlib>
#include <limits>
#include <vector>

#include <avui/text/styled_sanitize.hpp>

namespace avui::testing {
namespace {

constexpr unsigned char kEscape = 0x1b;
constexpr unsigned char kBel = 0x07;

// The control-byte set of the Python token grammar: C0 plus DEL. The text
// run's stopper uses this test (ESC included); the single-control branch
// is only reached when the lead is not ESC.
bool is_control_byte(char c) {
    const unsigned char byte = static_cast<unsigned char>(c);
    return byte <= 0x1f || byte == 0x7f;
}

bool is_csi_parameter(char c) {
    const unsigned char byte = static_cast<unsigned char>(c);
    return byte >= 0x30 && byte <= 0x3f;
}

bool is_csi_intermediate(char c) {
    const unsigned char byte = static_cast<unsigned char>(c);
    return byte >= 0x20 && byte <= 0x2f;
}

bool is_csi_final(char c) {
    const unsigned char byte = static_cast<unsigned char>(c);
    return byte >= 0x40 && byte <= 0x7e;
}

bool is_empty_or_digits(const std::string& field) {
    return field.empty() ||
           field.find_first_not_of("0123456789") == std::string::npos;
}

bool is_all_digits(const std::string& field) {
    return !field.empty() &&
           field.find_first_not_of("0123456789") == std::string::npos;
}

// digits-only fields parse to a clamped non-negative index; an empty field
// takes the fallback (the Python `int(field or 1)`).
std::int64_t parse_index(const std::string& field, std::int64_t fallback) {
    if (field.empty()) return fallback;
    std::int64_t value = std::strtoll(field.c_str(), nullptr, 10);
    const std::int64_t cap = std::numeric_limits<std::int32_t>::max();
    if (value > cap) value = cap;
    return value;
}

// The Python max(0, int(n) - 1) clamp.
std::int32_t coordinate(std::int64_t index) {
    return index > 0 ? static_cast<std::int32_t>(index - 1) : 0;
}

// Band token encodings (AVUI-TEST-041): one token per lead cell,
// space-separated within a row. A color token is "." for the terminal
// default, one hex digit for the 16 named colors, "i" + two hex digits for
// the 256-palette, or "r" + six hex digits (rrggbb) for truecolor; an
// attribute token is three lowercase hex digits of the AVUI attribute bit
// set ("000".."1ff").
char hex_digit(unsigned value) {
    static constexpr char kDigits[] = "0123456789abcdef";
    return kDigits[value & 0xfu];
}

std::string color_token(const std::optional<Color>& color) {
    if (!color.has_value() || color->kind == Color::Kind::Default) {
        return ".";
    }
    if (color->kind == Color::Kind::Named) {
        return std::string(1, hex_digit(color->index));
    }
    if (color->kind == Color::Kind::Indexed) {
        std::string token(1, 'i');
        token += hex_digit(color->index >> 4);
        token += hex_digit(color->index);
        return token;
    }
    std::string token(1, 'r');
    for (const std::uint8_t channel : {color->r, color->g, color->b}) {
        token += hex_digit(channel >> 4);
        token += hex_digit(channel);
    }
    return token;
}

std::string attr_token(Attrs attrs) {
    const unsigned bits = attrs.bits;
    std::string token;
    token += hex_digit(bits >> 8);
    token += hex_digit(bits >> 4);
    token += hex_digit(bits);
    return token;
}

} // namespace

VtScreen::VtScreen(Size size, text::TextPolicy text_policy)
    : canvas_(size), text_policy_(text_policy) {}

void VtScreen::feed(std::string_view bytes) {
    pending_.append(bytes.data(), bytes.size());
    const std::size_t size = pending_.size();
    std::size_t offset = 0;
    while (offset < size) {
        const unsigned char lead = static_cast<unsigned char>(pending_[offset]);
        if (lead == kEscape) {
            if (offset + 1 >= size) break; // incomplete — retain
            const unsigned char next =
                static_cast<unsigned char>(pending_[offset + 1]);
            if (next == '[') {
                std::size_t p = offset + 2;
                while (p < size && is_csi_parameter(pending_[p])) ++p;
                while (p < size && is_csi_intermediate(pending_[p])) ++p;
                if (p >= size) break; // incomplete — retain
                const unsigned char final_byte =
                    static_cast<unsigned char>(pending_[p]);
                if (!is_csi_final(pending_[p])) {
                    break; // malformed — this token is retained forever
                }
                control_sequence(
                    std::string_view(pending_.data() + offset + 2,
                                       p - (offset + 2)),
                    final_byte);
                offset = p + 1;
            } else if (next == ']') {
                std::size_t p = offset + 2;
                bool terminated = false;
                while (p < size) {
                    const unsigned char body =
                        static_cast<unsigned char>(pending_[p]);
                    if (body == kBel) {
                        offset = p + 1;
                        terminated = true;
                        break;
                    }
                    if (body == kEscape) {
                        if (p + 1 >= size) break; // incomplete — retain
                        if (pending_[p + 1] == '\\') {
                            offset = p + 2;
                            terminated = true;
                            break;
                        }
                        break; // ESC without '\' — retained forever
                    }
                    ++p;
                }
                if (!terminated) break;
            } else {
                // two-byte escape: consumed, no action.
                offset += 2;
            }
        } else if (is_control_byte(pending_[offset])) {
            if (alternate_) {
                const char control = pending_[offset];
                if (control == '\r') {
                    cursor_ = Point{0, cursor_.y};
                } else if (control == '\n') {
                    cursor_ = Point{cursor_.x, cursor_.y + 1};
                }
            }
            offset += 1;
        } else {
            // Text run: stops at the next control byte (ESC included) and only
            // applies when one follows; a trailing run is retained.
            std::size_t p = offset;
            while (p < size && !is_control_byte(pending_[p])) ++p;
            if (p >= size) break; // no terminator yet — retain the run
            if (alternate_) {
                write_text(
                    std::string_view(pending_.data() + offset, p - offset));
            }
            offset = p;
        }
    }
    pending_.erase(0, offset);
}

void VtScreen::control_sequence(std::string_view parameters,
                               unsigned char command) {
    const char cmd = static_cast<char>(command);
    if (cmd == 'm') {
        // SGR updates the live style state unconditionally: a terminal's
        // style persists across clear and alternate-screen transitions, and
        // text runs painted later stamp the current style onto their cells.
        style_ = text::apply_sgr(parameters, Style{}, style_);
        return;
    }
    if ((cmd == 'h' || cmd == 'l') &&
        (parameters == "?1049" || parameters == "?25")) {
        const bool enable = cmd == 'h';
        if (parameters == "?25") {
            cursor_visible_ = enable;
        } else {
            alternate_ = enable;
            if (enable) {
                reset_canvas();
                cursor_ = Point{0, 0};
            }
        }
        return;
    }
    if (!alternate_) return;
    if (cmd == 'H') {
        // row[;col]: both halves default to 1; a missing separator means
        // the whole parameter is the row. Values clamp at zero.
        const std::string params(parameters);
        const std::size_t separator = params.find(';');
        const std::string row =
            separator == std::string::npos ? params : params.substr(0, separator);
        const std::string col =
            separator == std::string::npos ? std::string()
                                           : params.substr(separator + 1);
        const bool row_ok = is_empty_or_digits(row);
        const bool col_ok =
            col.empty() ||
            (separator != std::string::npos && is_all_digits(col));
        if (row_ok && col_ok) {
            cursor_ = Point{coordinate(parse_index(col, 1)),
                          coordinate(parse_index(row, 1))};
        }
        return;
    }
    if (cmd == 'J' && (parameters == "2" || parameters == "3")) {
        reset_canvas(); // the cursor stays where it is
    }
}

void VtScreen::write_text(std::string_view utf8) {
    Point position = cursor_;
    for (const std::string_view cluster : text::graphemes(utf8)) {
        const int width =
            static_cast<int>(text::grapheme_width(cluster, text_policy_));
        if (width == 0) continue;
        if (canvas_.in_bounds(position)) {
            Cell cell;
            cell.grapheme = std::string(cluster);
            cell.width = static_cast<std::uint8_t>(width);
            cell.style = style_;
            canvas_.set_cell(position, cell);
        }
        position.x += width;
    }
    cursor_ = position;
}

void VtScreen::reset_canvas() { canvas_.clear(); }

std::string VtScreen::plain_text() const {
    const Size size = canvas_.size();
    std::string text;
    for (int y = 0; y < size.height; ++y) {
        if (y > 0) text += '\n';
        std::string row;
        for (int x = 0; x < size.width; ++x) {
            const Cell& cell = canvas_.cell(Point{x, y});
            if (!cell.continuation) row += cell.grapheme;
        }
        std::size_t end = row.size();
        while (end > 0 && row[end - 1] == ' ') --end;
        row.resize(end);
        text += row;
    }
    return text;
}

Rect VtScreen::clip_to_screen(Rect rect) const {
    const Size size = canvas_.size();
    const std::int64_t left = std::max<std::int64_t>(rect.origin.x, 0);
    const std::int64_t top = std::max<std::int64_t>(rect.origin.y, 0);
    const std::int64_t right =
        std::min<std::int64_t>(static_cast<std::int64_t>(rect.origin.x) +
                                    rect.size.width,
                                size.width);
    const std::int64_t bottom =
        std::min<std::int64_t>(static_cast<std::int64_t>(rect.origin.y) +
                                    rect.size.height,
                                size.height);
    if (right <= left || bottom <= top) {
        return Rect{static_cast<std::int32_t>(left),
                    static_cast<std::int32_t>(top), 0, 0};
    }
    return Rect{static_cast<std::int32_t>(left), static_cast<std::int32_t>(top),
               static_cast<std::int32_t>(right - left),
               static_cast<std::int32_t>(bottom - top)};
}

std::string VtScreen::region_text(Rect rect) const {
    const Rect clip = clip_to_screen(rect);
    std::string text;
    for (std::int32_t y = clip.top(); y < clip.bottom(); ++y) {
        if (y > clip.top()) text += '\n';
        std::string row;
        for (std::int32_t x = clip.left(); x < clip.right(); ++x) {
            const Cell& cell = canvas_.cell(Point{x, y});
            if (!cell.continuation) row += cell.grapheme;
        }
        std::size_t end = row.size();
        while (end > 0 && row[end - 1] == ' ') --end;
        row.resize(end);
        text += row;
    }
    return text;
}

std::string VtScreen::region_color_codes(Rect rect, bool foreground) const {
    const Rect clip = clip_to_screen(rect);
    std::string codes;
    for (std::int32_t y = clip.top(); y < clip.bottom(); ++y) {
        if (y > clip.top()) codes += '\n';
        std::vector<std::string> tokens;
        for (std::int32_t x = clip.left(); x < clip.right(); ++x) {
            const Cell& cell = canvas_.cell(Point{x, y});
            if (cell.continuation) continue;
            tokens.push_back(
                color_token(foreground ? cell.style.fg : cell.style.bg));
        }
        while (!tokens.empty() && tokens.back() == ".") tokens.pop_back();
        for (std::size_t i = 0; i < tokens.size(); ++i) {
            if (i > 0) codes += ' ';
            codes += tokens[i];
        }
    }
    return codes;
}

std::string VtScreen::region_foreground_codes(Rect rect) const {
    return region_color_codes(rect, true);
}

std::string VtScreen::region_background_codes(Rect rect) const {
    return region_color_codes(rect, false);
}

std::string VtScreen::region_attribute_codes(Rect rect) const {
    const Rect clip = clip_to_screen(rect);
    std::string codes;
    for (std::int32_t y = clip.top(); y < clip.bottom(); ++y) {
        if (y > clip.top()) codes += '\n';
        std::vector<std::string> tokens;
        for (std::int32_t x = clip.left(); x < clip.right(); ++x) {
            const Cell& cell = canvas_.cell(Point{x, y});
            if (cell.continuation) continue;
            tokens.push_back(attr_token(cell.style.attrs));
        }
        while (!tokens.empty() && tokens.back() == "000") tokens.pop_back();
        for (std::size_t i = 0; i < tokens.size(); ++i) {
            if (i > 0) codes += ' ';
            codes += tokens[i];
        }
    }
    return codes;
}

} // namespace avui::testing
