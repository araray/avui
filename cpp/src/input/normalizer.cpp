// input/normalizer.hpp implementation (§5.6.5, AVUI-EVT-004/005).
#include <avui/input/normalizer.hpp>

#include <algorithm>
#include <charconv>

#include <avui/text/grapheme.hpp>
#include <avui/text/utf8.hpp>

namespace avui::input {
namespace {

// CSI ~-code → base key (xterm/rxvt conventional encoding; F13…F24 use the
// rxvt-style codes — the spec pins F1…F24 names but no byte encoding, so
// this table is the documented M2d interpretation).
const char* tilde_key(int code) {
    switch (code) {
    case 1:
    case 7: return "Home";
    case 2: return "Insert";
    case 3: return "Delete";
    case 4:
    case 8: return "End";
    case 5: return "PageUp";
    case 6: return "PageDown";
    case 11: return "F1";
    case 12: return "F2";
    case 13: return "F3";
    case 14: return "F4";
    case 15: return "F5";
    case 17: return "F6";
    case 18: return "F7";
    case 19: return "F8";
    case 20: return "F9";
    case 21: return "F10";
    case 23: return "F11";
    case 24: return "F12";
    case 25: return "F13";
    case 26: return "F14";
    case 28: return "F15";
    case 29: return "F16";
    case 31: return "F17";
    case 32: return "F18";
    case 33: return "F19";
    case 34: return "F20";
    case 35: return "F21";
    case 36: return "F22";
    case 37: return "F23";
    case 38: return "F24";
    default: return nullptr;
    }
}

const char* letter_key(char final) {
    switch (final) {
    case 'A': return "Up";
    case 'B': return "Down";
    case 'C': return "Right";
    case 'D': return "Left";
    case 'H': return "Home";
    case 'F': return "End";
    case 'P': return "F1";
    case 'Q': return "F2";
    case 'R': return "F3";
    case 'S': return "F4";
    default: return nullptr;
    }
}

// xterm modifier parameter: value = 1 + bitmask(shift 1, alt 2, ctrl 4,
// meta 8).
std::vector<std::string> decode_modifiers(int param) {
    const int bits = param > 1 ? param - 1 : 0;
    std::vector<std::string> mods;
    if (bits & 1)
        mods.emplace_back("shift");
    if (bits & 2)
        mods.emplace_back("alt");
    if (bits & 4)
        mods.emplace_back("ctrl");
    if (bits & 8)
        mods.emplace_back("meta");
    return mods;
}

// SGR/X10 button-word modifier bits (shift 4, alt 8, ctrl 16).
std::vector<std::string> mouse_modifiers(int b) {
    std::vector<std::string> mods;
    if (b & 4)
        mods.emplace_back("shift");
    if (b & 8)
        mods.emplace_back("alt");
    if (b & 16)
        mods.emplace_back("ctrl");
    return mods;
}

const char* mouse_button_name(int code) {
    switch (code) {
    case 0: return "left";
    case 1: return "middle";
    case 2: return "right";
    default: return "none";
    }
}

// C0 control byte → key chord (consumed 1). 0x1B never reaches here.
KeyChord control_chord(std::uint8_t b) {
    if (b == 0x09)
        return make_chord("Tab");
    if (b == 0x0A || b == 0x0D)
        return make_chord("Enter");
    if (b == 0x7F)
        return make_chord("Backspace");
    if (b == 0x00)
        return make_chord("Space", {"ctrl"});
    if (b >= 0x01 && b <= 0x1A) {
        return make_chord(std::string(1, static_cast<char>('A' + b - 1)),
                          {"ctrl"});
    }
    switch (b) {
    case 0x1C: return make_chord("\\", {"ctrl"}); // Ctrl+\  (AVUI-EVT-009)
    case 0x1D: return make_chord("]", {"ctrl"});
    case 0x1E: return make_chord("^", {"ctrl"});
    case 0x1F: return make_chord("_", {"ctrl"});
    default: break;
    }
    return make_chord("Esc"); // unreachable; defensive
}

// Parse one ";"-separated CSI parameter field (empty → fallback).
int parse_param(std::string_view field, int fallback) {
    if (field.empty()) {
        return fallback;
    }
    int value = 0;
    const auto res =
        std::from_chars(field.data(), field.data() + field.size(), value);
    if (res.ec != std::errc()) {
        return fallback;
    }
    return value;
}

bool parse_code_point(std::string_view field, char32_t& value) {
    if (field.empty()) {
        return false;
    }
    std::uint32_t parsed = 0;
    const auto res = std::from_chars(field.data(),
                                     field.data() + field.size(), parsed);
    if (res.ec != std::errc() || res.ptr != field.data() + field.size() ||
        parsed > 0x10FFFF || (parsed >= 0xD800 && parsed <= 0xDFFF)) {
        return false;
    }
    value = static_cast<char32_t>(parsed);
    return true;
}

std::vector<std::string> decode_kitty_modifiers(int encoded) {
    const int bits = encoded > 0 ? encoded - 1 : 0;
    std::vector<std::string> modifiers;
    if (bits & 1)
        modifiers.emplace_back("shift");
    if (bits & 2)
        modifiers.emplace_back("alt");
    if (bits & 4)
        modifiers.emplace_back("ctrl");
    // AVUI has one portable meta modifier; kitty super/hyper/meta collapse to
    // it rather than leaking protocol-specific modifier names.
    if (bits & (8 | 16 | 32))
        modifiers.emplace_back("meta");
    return modifiers;
}

const char* kitty_functional_key(char32_t code_point) {
    switch (code_point) {
    case 57344: return "Esc";
    case 57345: return "Enter";
    case 57346: return "Tab";
    case 57347: return "Backspace";
    case 57348: return "Insert";
    case 57349: return "Delete";
    case 57350: return "Left";
    case 57351: return "Right";
    case 57352: return "Up";
    case 57353: return "Down";
    case 57354: return "PageUp";
    case 57355: return "PageDown";
    case 57356: return "Home";
    case 57357: return "End";
    default: return nullptr;
    }
}

} // namespace

std::optional<std::int64_t> InputNormalizer::esc_deadline_ms() const {
    if (pending_.empty() || pending_since_ < 0) {
        return std::nullopt;
    }
    return pending_since_ + config_.esc_delay_ms;
}

void InputNormalizer::configure_pixel_mouse(std::int64_t pixel_width,
                                           std::int64_t pixel_height,
                                           std::int64_t columns,
                                           std::int64_t rows) {
    const char* name = pixel_width <= 0    ? "pixel_width"
                       : pixel_height <= 0 ? "pixel_height"
                       : columns <= 0     ? "columns"
                                          : "rows";
    if (pixel_width <= 0 || pixel_height <= 0 || columns <= 0 || rows <= 0) {
        throw std::invalid_argument(
            std::string("avui::input::InputNormalizer: ") + name +
            " must be a positive integer");
    }
    PixelBounds bounds;
    bounds.pixel_width = pixel_width;
    bounds.pixel_height = pixel_height;
    bounds.columns = columns;
    bounds.rows = rows;
    pixel_bounds_ = bounds;
}

void InputNormalizer::clear_pixel_mouse() noexcept { pixel_bounds_.reset(); }

InputNormalizer::Step
InputNormalizer::decode_mouse_x10(std::string_view buf) const {
    // ESC [ M cb cx cy — each of cb/cx/cy is a raw byte with offset 32.
    if (buf.size() < 6) {
        return Step{}; // incomplete
    }
    Step s;
    s.kind = Step::Kind::Mouse;
    s.consumed = 6;
    const auto b = static_cast<std::uint8_t>(buf[3]) - 32;
    s.button = b;
    s.x = static_cast<std::uint8_t>(buf[4]) - 33; // 1-based → 0-based
    s.y = static_cast<std::uint8_t>(buf[5]) - 33;
    const bool wheel = (b & 64) != 0;
    s.mouse_release = !wheel && (b & 3) == 3;
    if (wheel) {
        s.mouse_release = false;
    }
    return s;
}

InputNormalizer::Step
InputNormalizer::decode_mouse_sgr(std::string_view buf) const {
    // ESC [ < b ; x ; y (M = press/motion/wheel, m = release).
    const std::size_t final_pos = buf.find_first_of("Mm", 3);
    if (final_pos == std::string_view::npos) {
        if (buf.size() >= config_.max_sequence_bytes) {
            Step s; // overlong garbage: drop the ESC, keep scanning
            s.kind = Step::Kind::Drop;
            s.consumed = 1;
            return s;
        }
        return Step{};
    }
    Step s;
    s.kind = Step::Kind::Mouse;
    s.consumed = final_pos + 1;
    s.mouse_release = buf[final_pos] == 'm';
    const std::string_view body = buf.substr(3, final_pos - 3);
    const std::size_t p1 = body.find(';');
    const std::size_t p2 =
        p1 == std::string_view::npos ? p1 : body.find(';', p1 + 1);
    if (p1 == std::string_view::npos || p2 == std::string_view::npos) {
        s.kind = Step::Kind::Drop; // malformed: drop the whole sequence
        return s;
    }
    s.button = parse_param(body.substr(0, p1), 0);
    if (!pixel_bounds_.has_value()) {
        s.x = parse_param(body.substr(p1 + 1, p2 - p1 - 1), 1) - 1;
        s.y = parse_param(body.substr(p2 + 1), 1) - 1;
        return s;
    }
    // BCK-019: parameters are 1-based pixels; clamp into the reported
    // geometry, then fold back to cell coordinates.
    const PixelBounds& bounds = *pixel_bounds_;
    const int pixel_x = std::clamp(
        parse_param(body.substr(p1 + 1, p2 - p1 - 1), 1) - 1,
        0, static_cast<int>(bounds.pixel_width) - 1);
    const int pixel_y = std::clamp(parse_param(body.substr(p2 + 1), 1) - 1,
                                  0, static_cast<int>(bounds.pixel_height) - 1);
    s.x = std::min<int>(pixel_x * static_cast<int>(bounds.columns) /
                           static_cast<int>(bounds.pixel_width),
                       static_cast<int>(bounds.columns) - 1);
    s.y = std::min<int>(pixel_y * static_cast<int>(bounds.rows) /
                           static_cast<int>(bounds.pixel_height),
                       static_cast<int>(bounds.rows) - 1);
    s.pixel_x = pixel_x;
    s.pixel_y = pixel_y;
    return s;
}

InputNormalizer::Step InputNormalizer::decode_csi(std::string_view buf) const {
    // buf starts ESC [ …
    if (buf.size() < 3) {
        return Step{};
    }
    if (buf[2] == 'M') {
        return decode_mouse_x10(buf); // X10 fallback (§5.6.5)
    }
    if (buf[2] == '<') {
        return decode_mouse_sgr(buf); // SGR 1006
    }
    // Scan for the final byte (0x40–0x7E); param bytes are 0x30–0x3F and
    // intermediates 0x20–0x2F. Anything else is not a CSI we recognize:
    // emit Esc and reprocess the remainder.
    std::size_t final_pos = std::string_view::npos;
    for (std::size_t i = 2; i < buf.size() && i < config_.max_sequence_bytes;
         ++i) {
        const auto c = static_cast<std::uint8_t>(buf[i]);
        if (c >= 0x40 && c <= 0x7E) {
            final_pos = i;
            break;
        }
        if (c < 0x20 || c > 0x3F) {
            Step s;
            s.kind = Step::Kind::Key;
            s.chord = make_chord("Esc");
            s.consumed = 1;
            return s;
        }
    }
    if (final_pos == std::string_view::npos) {
        if (buf.size() >= config_.max_sequence_bytes) {
            Step s;
            s.kind = Step::Kind::Drop;
            s.consumed = 1;
            return s;
        }
        return Step{};
    }
    const char final = buf[final_pos];
    const std::string_view params = buf.substr(2, final_pos - 2);

    if (final == 'u') {
        return decode_kitty(params, final_pos + 1);
    }

    Step s;
    s.consumed = final_pos + 1;

    // Split params into fields.
    std::vector<int> pv;
    std::size_t pos = 0;
    while (true) {
        const std::size_t semi = params.find(';', pos);
        if (semi == std::string_view::npos) {
            pv.push_back(parse_param(params.substr(pos), 0));
            break;
        }
        pv.push_back(parse_param(params.substr(pos, semi - pos), 0));
        pos = semi + 1;
    }
    const int first = pv.empty() ? 0 : pv[0];

    if (final == '~') {
        if (first == 200) { // bracketed paste open (§5.6.5)
            s.kind = Step::Kind::PasteStart;
            return s;
        }
        const char* base = tilde_key(first);
        if (base == nullptr) {
            s.kind = Step::Kind::Drop; // well-formed but unknown: drop
            return s;
        }
        s.kind = Step::Kind::Key;
        s.chord = make_chord(base, pv.size() > 1 ? decode_modifiers(pv[1])
                                                 : std::vector<std::string>{});
        return s;
    }

    if (final == 'Z') { // Shift+Tab (with any additional modifiers)
        std::vector<std::string> mods = pv.size() > 1
                                            ? decode_modifiers(pv[1])
                                            : std::vector<std::string>{};
        mods.emplace_back("shift");
        s.kind = Step::Kind::Key;
        s.chord = make_chord("Tab", std::move(mods));
        return s;
    }

    if (const char* base = letter_key(final)) {
        s.kind = Step::Kind::Key;
        s.chord = make_chord(base, pv.size() > 1 && first <= 1
                                       ? decode_modifiers(pv[1])
                                       : (pv.size() > 2
                                              ? decode_modifiers(pv[2])
                                              : std::vector<std::string>{}));
        return s;
    }

    s.kind = Step::Kind::Drop; // well-formed but unknown: drop
    return s;
}

InputNormalizer::Step InputNormalizer::decode_kitty(
    std::string_view params, std::size_t consumed) const {
    Step step;
    step.consumed = consumed;
    step.kind = Step::Kind::Drop;

    std::vector<std::string_view> fields;
    std::size_t begin = 0;
    while (begin <= params.size()) {
        const std::size_t end = params.find(';', begin);
        fields.push_back(params.substr(
            begin, end == std::string_view::npos ? params.size() - begin
                                                  : end - begin));
        if (end == std::string_view::npos) {
            break;
        }
        begin = end + 1;
    }
    if (fields.empty()) {
        return step;
    }

    // key[:shifted-key[:base-layout-key]]
    const std::string_view key_field = fields[0];
    const std::size_t key_colon = key_field.find(':');
    char32_t key = 0;
    if (!parse_code_point(key_field.substr(0, key_colon), key)) {
        return step;
    }
    std::optional<char32_t> shifted_key;
    if (key_colon != std::string_view::npos) {
        const std::size_t shifted_end = key_field.find(':', key_colon + 1);
        char32_t parsed = 0;
        if (parse_code_point(
                key_field.substr(key_colon + 1,
                                 shifted_end == std::string_view::npos
                                     ? key_field.size() - key_colon - 1
                                     : shifted_end - key_colon - 1),
                parsed)) {
            shifted_key = parsed;
        }
    }

    // modifiers[:event-type], where event 1=press, 2=repeat, 3=release.
    int modifiers_encoded = 1;
    int event_type = 1;
    if (fields.size() > 1 && !fields[1].empty()) {
        const std::size_t colon = fields[1].find(':');
        modifiers_encoded = parse_param(fields[1].substr(0, colon), 1);
        if (colon != std::string_view::npos) {
            event_type = parse_param(fields[1].substr(colon + 1), 1);
        }
    }
    if (event_type == 3) {
        return step; // AVUI's normalized taxonomy has no key-release event.
    }
    if (event_type != 1 && event_type != 2) {
        return step;
    }
    std::vector<std::string> modifiers =
        decode_kitty_modifiers(modifiers_encoded);
    step.repeat = event_type == 2;

    // Associated text wins when present; it may contain a complete composed
    // grapheme encoded as colon-separated Unicode scalar values. Decoded only
    // while the flag-16 push is in force (BCK-016); otherwise the same
    // bytes fall through to the ordinary key/text report branches.
    if (config_.kitty_associated_text && fields.size() > 2 &&
        !fields[2].empty()) {
        std::string associated;
        std::size_t text_begin = 0;
        while (text_begin <= fields[2].size()) {
            const std::size_t end = fields[2].find(':', text_begin);
            char32_t code_point = 0;
            if (!parse_code_point(
                    fields[2].substr(
                        text_begin,
                        end == std::string_view::npos
                            ? fields[2].size() - text_begin
                            : end - text_begin),
                    code_point) ||
                code_point < 0x20 || code_point == 0x7F ||
                (code_point >= 0x80 && code_point <= 0x9F)) {
                return step;
            }
            text::encode_one(code_point, associated);
            if (end == std::string_view::npos) {
                break;
            }
            text_begin = end + 1;
        }
        step.kind = Step::Kind::Text;
        step.text = std::move(associated);
        return step;
    }

    if (const char* functional = kitty_functional_key(key)) {
        step.kind = Step::Kind::Key;
        step.chord = make_chord(functional, std::move(modifiers));
        return step;
    }
    if (key >= 57364 && key < 57364 + 24) {
        step.kind = Step::Kind::Key;
        step.chord = make_chord(
            "F" + std::to_string(static_cast<int>(key - 57364 + 1)),
            std::move(modifiers));
        return step;
    }

    const bool modified = std::find(modifiers.begin(), modifiers.end(), "ctrl") !=
                              modifiers.end() ||
                          std::find(modifiers.begin(), modifiers.end(), "alt") !=
                              modifiers.end() ||
                          std::find(modifiers.begin(), modifiers.end(), "meta") !=
                              modifiers.end();
    const bool shifted =
        std::find(modifiers.begin(), modifiers.end(), "shift") !=
        modifiers.end();
    const char32_t printable = shifted && shifted_key.has_value()
                                   ? *shifted_key
                                   : key;
    if (!modified && printable >= 0x20 && printable != 0x7F &&
        !(printable >= 0x80 && printable <= 0x9F)) {
        step.kind = Step::Kind::Text;
        text::encode_one(printable, step.text);
        return step;
    }
    if (printable == U' ') {
        step.kind = Step::Kind::Key;
        step.chord = make_chord("Space", std::move(modifiers));
        return step;
    }
    if (printable >= 0x21 && printable <= 0x7E) {
        step.kind = Step::Kind::Key;
        step.chord = make_chord(
            std::string(1, static_cast<char>(printable)),
            std::move(modifiers));
    }
    return step;
}

InputNormalizer::Step
InputNormalizer::decode_escape(std::string_view buf) const {
    // buf starts with ESC.
    if (buf.size() == 1) {
        return Step{}; // lone ESC: hold for the disambiguation window
    }
    const std::uint8_t b1 = static_cast<std::uint8_t>(buf[1]);
    if (b1 == 'P') {
        // A late XTVERSION reply is DCS >|... ST. Hold the ambiguous ESC P
        // prefix briefly so it cannot leak as Alt+P plus printable response
        // bytes; an actual Alt+P still resolves at ESCDELAY.
        const bool expired = pending_since_ >= 0 &&
                             clock_.now_ms() - pending_since_ >=
                                 config_.esc_delay_ms;
        const bool dcs_prefix =
            buf.size() >= 4 && buf[2] == '>' && buf[3] == '|';
        if (buf.size() == 2 ||
            (buf.size() >= 3 && buf[2] == '>' && !dcs_prefix)) {
            if (!expired) {
                return Step{};
            }
            Step s;
            s.kind = Step::Kind::Key;
            s.chord = make_chord("P", {"alt"});
            s.consumed = 2;
            return s;
        }
        if (dcs_prefix) {
            const std::size_t end = buf.find("\x1b\\", 4);
            if (end != std::string_view::npos) {
                Step s;
                s.kind = Step::Kind::Drop;
                s.consumed = end + 2;
                return s;
            }
            if (buf.size() >= config_.max_sequence_bytes) {
                Step s;
                s.kind = Step::Kind::Drop;
                s.consumed = config_.max_sequence_bytes;
                return s;
            }
            if (!expired) {
                return Step{};
            }
            Step s;
            s.kind = Step::Kind::Key;
            s.chord = make_chord("P", {"alt"});
            s.consumed = 2;
            return s;
        }
    }
    if (b1 == '[') {
        return decode_csi(buf);
    }
    if (b1 == 'O') { // SS3
        if (buf.size() < 3) {
            return Step{};
        }
        if (const char* base = letter_key(buf[2])) {
            Step s;
            s.kind = Step::Kind::Key;
            s.chord = make_chord(base);
            s.consumed = 3;
            return s;
        }
        Step s; // unknown SS3: Esc + reprocess the remainder
        s.kind = Step::Kind::Key;
        s.chord = make_chord("Esc");
        s.consumed = 1;
        return s;
    }
    if (b1 == 0x1B) { // ESC ESC: first is a standalone Esc, hold the second
        Step s;
        s.kind = Step::Kind::Key;
        s.chord = make_chord("Esc");
        s.consumed = 1;
        return s;
    }
    if (b1 < 0x20 || b1 == 0x7F) { // Alt+<control key>
        Step s;
        s.kind = Step::Kind::Key;
        KeyChord chord = control_chord(b1);
        chord.modifiers.emplace_back("alt");
        std::sort(chord.modifiers.begin(), chord.modifiers.end());
        chord.modifiers.erase(
            std::unique(chord.modifiers.begin(), chord.modifiers.end()),
            chord.modifiers.end());
        s.chord = std::move(chord);
        s.consumed = 2;
        return s;
    }
    // Alt + printable: decode one code point (DS:EVT-031).
    const text::DecodeResult d = text::decode_one(buf, 1);
    if (d.status == text::DecodeStatus::Truncated) {
        return Step{};
    }
    if (d.status == text::DecodeStatus::Invalid || d.code_point > 0x7E ||
        d.code_point < 0x21) {
        // Non-ASCII / invalid after ESC: emit Esc, reprocess the rest.
        Step s;
        s.kind = Step::Kind::Key;
        s.chord = make_chord("Esc");
        s.consumed = 1;
        return s;
    }
    Step s;
    s.kind = Step::Kind::Key;
    const char c = static_cast<char>(d.code_point);
    std::vector<std::string> mods{"alt"};
    std::string base(1, c);
    if (c >= 'A' && c <= 'Z') {
        mods.emplace_back("shift"); // the shifted letter carries Shift
    }
    s.chord = make_chord(base, std::move(mods));
    s.consumed = 1 + d.length;
    return s;
}

InputNormalizer::Step InputNormalizer::decode_step(std::string_view buf) const {
    const auto b = static_cast<std::uint8_t>(buf.front());
    if (b == 0x1B) {
        return decode_escape(buf);
    }
    if (b < 0x20 || b == 0x7F) {
        Step s;
        s.kind = Step::Kind::Key;
        s.chord = control_chord(b);
        s.consumed = 1;
        return s;
    }
    const text::DecodeResult d = text::decode_one(buf, 0);
    if (d.status == text::DecodeStatus::Truncated) {
        return Step{}; // hold the partial multi-byte sequence
    }
    if (d.status == text::DecodeStatus::Invalid) {
        Step s; // ill-formed byte: drop, resync at the next byte
        s.kind = Step::Kind::Drop;
        s.consumed = d.length;
        return s;
    }
    if (d.code_point >= 0x80 && d.code_point <= 0x9F) {
        Step s; // C1 control code point: drop (§5.6.5 legacy fallback)
        s.kind = Step::Kind::Drop;
        s.consumed = d.length;
        return s;
    }
    Step s;
    s.kind = Step::Kind::Text;
    s.code_point = d.code_point;
    s.consumed = d.length;
    return s;
}

void InputNormalizer::emit_key(NormalizeResult& out, const KeyChord& chord,
                               bool repeat) {
    flush_text(out);
    Event e = emitter_.emit(
        "input.key.pressed",
        {{"key", chord.canonical()}, {"text", nullptr}, {"repeat", repeat}});
    e.modifiers = chord.modifiers;
    out.events.push_back(std::move(e));
}

void InputNormalizer::emit_text(NormalizeResult&, char32_t cp) {
    text::encode_one(cp, text_acc_);
}

void InputNormalizer::flush_text(NormalizeResult& out) {
    if (text_acc_.empty()) {
        return;
    }
    // Grapheme-safe (§5.3.1, AVUI-EVT-004): one input.text event per
    // complete extended grapheme cluster.
    for (const std::string_view cluster : text::graphemes(text_acc_)) {
        out.events.push_back(
            emitter_.emit("input.text", {{"text", std::string(cluster)}}));
    }
    text_acc_.clear();
}

void InputNormalizer::emit_mouse(NormalizeResult& out, const Step& s) {
    flush_text(out);
    const bool wheel = (s.button & 64) != 0;
    const bool motion = (s.button & 32) != 0;
    const int code = s.button & 3;
    std::string type;
    int delta_x = 0, delta_y = 0;
    if (wheel) {
        type = "input.mouse.wheel";
        if (code == 0)
            delta_y = 1;
        else if (code == 1)
            delta_y = -1;
        else if (code == 2)
            delta_x = -1;
        else
            delta_x = 1;
    } else if (motion) {
        type = "input.mouse.moved";
    } else if (s.mouse_release) {
        type = "input.mouse.released";
    } else {
        type = "input.mouse.pressed";
    }
    const std::string button = wheel ? "none" : mouse_button_name(code);
    Event e = emitter_.emit(type, {{"x", s.x},
                                   {"y", s.y},
                                   {"button", button},
                                   {"delta_x", delta_x},
                                   {"delta_y", delta_y},
                                   {"capture", false}});
    if (s.pixel_x >= 0) {
        // BCK-019: the pixel payload rides along only when decoded.
        e.payload["pixel"] = {{"x", s.pixel_x}, {"y", s.pixel_y}};
    }
    e.modifiers = mouse_modifiers(s.button);
    // Motion coalescing (§5.6.5): consecutive moves with identical button
    // and modifier state merge, keeping the latest position.
    if (type == "input.mouse.moved" && !out.events.empty()) {
        Event& last = out.events.back();
        if (last.type == "input.mouse.moved" && last.modifiers == e.modifiers &&
            last.payload.value("button", "") == button) {
            last = std::move(e);
            return;
        }
    }
    out.events.push_back(std::move(e));
}

void InputNormalizer::process(NormalizeResult& out, bool resolve_held) {
    while (!pending_.empty()) {
        if (in_paste_) {
            const std::size_t end = pending_.find("\x1b[201~");
            const std::size_t take =
                end == std::string::npos ? pending_.size() : end;
            const std::size_t room =
                config_.paste_cap_bytes > paste_buf_.size()
                    ? config_.paste_cap_bytes - paste_buf_.size()
                    : 0;
            paste_buf_.append(pending_, 0, take < room ? take : room);
            paste_received_ += take;
            if (take > room) {
                paste_truncated_ = true; // bounded payload (§5.6.5)
            }
            if (end == std::string::npos) {
                pending_.clear();
                break; // wait for the terminator
            }
            pending_.erase(0, end + 6);
            in_paste_ = false;
            // Committed UTF-8 text payload (Table 5.9 paste row).
            std::string text;
            for (const char32_t cp : text::decode_to_utf32(paste_buf_)) {
                text::encode_one(cp, text);
            }
            paste_buf_.clear();
            const std::size_t received = paste_received_;
            paste_received_ = 0;
            out.events.push_back(emitter_.emit(
                "input.paste", {{"text", std::move(text)},
                                {"size", received},
                                {"truncated", paste_truncated_}}));
            paste_truncated_ = false;
            continue;
        }

        const Step s = decode_step(pending_);
        if (s.kind == Step::Kind::Incomplete) {
            if (!resolve_held) {
                break; // hold until more bytes or the ESCDELAY window closes
            }
            if (pending_.front() == '\x1b') {
                // Timeout (AVUI-EVT-004): the lone ESC is the Esc key.
                emit_key(out, make_chord("Esc"));
                pending_.erase(0, 1);
                continue;
            }
            pending_.clear(); // truncated non-escape tail: drop
            break;
        }

        pending_.erase(0, s.consumed);
        switch (s.kind) {
        case Step::Kind::Key: emit_key(out, s.chord, s.repeat); break;
        case Step::Kind::Text:
            if (!s.text.empty()) {
                text_acc_ += s.text;
            } else {
                emit_text(out, s.code_point);
            }
            break;
        case Step::Kind::PasteStart:
            flush_text(out);
            in_paste_ = true;
            paste_buf_.clear();
            paste_received_ = 0;
            paste_truncated_ = false;
            break;
        case Step::Kind::Mouse: emit_mouse(out, s); break;
        case Step::Kind::Drop:
        case Step::Kind::Incomplete: break;
        }
    }
    flush_text(out);
    pending_since_ = pending_.empty() ? -1
                                      : (pending_since_ < 0 ? clock_.now_ms()
                                                            : pending_since_);
}

NormalizeResult InputNormalizer::feed(std::string_view bytes) {
    NormalizeResult out;
    // A held sequence whose window has closed resolves before new bytes.
    if (!pending_.empty() && pending_since_ >= 0 &&
        clock_.now_ms() - pending_since_ >= config_.esc_delay_ms) {
        process(out, /*resolve_held=*/true);
    }
    if (pending_since_ < 0 && !bytes.empty()) {
        pending_since_ = clock_.now_ms();
    }
    pending_.append(bytes);
    process(out, /*resolve_held=*/false);
    return out;
}

NormalizeResult InputNormalizer::poll_timeouts() {
    NormalizeResult out;
    if (!pending_.empty() && pending_since_ >= 0 &&
        clock_.now_ms() - pending_since_ >= config_.esc_delay_ms) {
        process(out, /*resolve_held=*/true);
    }
    return out;
}

NormalizeResult InputNormalizer::end_of_input() {
    NormalizeResult out;
    // EOF/disconnect (§5.6.5): flush held input, then request shutdown per
    // file 03 §4.3.3 (the runtime posts the lane-0 lifecycle message).
    if (!pending_.empty()) {
        process(out, /*resolve_held=*/true);
    }
    flush_text(out);
    out.shutdown_requested = true;
    return out;
}

} // namespace avui::input
