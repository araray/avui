// AVUI render styling — frozen typed Style records with field-wise merge
// (AVUI-STY-001) and the capability-aware color degradation ladder
// (AVUI-STY-004). Data types only: selectors, the cascade, and theme
// resolution are M2 (AVUI-STY-002/003) and deliberately absent here.
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>

namespace avui {

// Terminal color capability levels, matching `color.level` of the capability
// profile (Table 5.1, AVUI-BCK-006).
enum class ColorLevel : std::uint8_t {
    Mono,      // attributes only
    Colors8,   // system colors 0-7
    Colors16,  // system colors 0-15
    Colors256, // xterm 256 palette
    TrueColor  // 24-bit direct
};

// One color value: default, named system color (0-15), 256-palette index
// (0-255), or 24-bit RGB.
struct Color {
    enum class Kind : std::uint8_t { Default, Named, Indexed, Rgb };

    Kind kind = Kind::Default;
    std::uint8_t index = 0;             // Named: 0-15; Indexed: 0-255
    std::uint8_t r = 0, g = 0, b = 0;   // Rgb only

    static Color default_color() { return Color{}; }

    static Color named(std::uint8_t idx) {
        if (idx > 15) {
            throw std::invalid_argument("avui::Color::named: index must be 0-15");
        }
        Color c;
        c.kind = Kind::Named;
        c.index = idx;
        return c;
    }

    static Color indexed(std::uint8_t idx) {
        Color c;
        c.kind = Kind::Indexed;
        c.index = idx;
        return c;
    }

    static Color rgb(std::uint8_t red, std::uint8_t green, std::uint8_t blue) {
        Color c;
        c.kind = Kind::Rgb;
        c.r = red;
        c.g = green;
        c.b = blue;
        return c;
    }
};

inline bool operator==(const Color& a, const Color& b) {
    return a.kind == b.kind && a.index == b.index && a.r == b.r &&
           a.g == b.g && a.b == b.b;
}
inline bool operator!=(const Color& a, const Color& b) { return !(a == b); }

// Text attribute set of §5.5.1 as bitflags (AVUI-STY-001); the double
// underline and conceal attributes join the set with AVUI-STY-008.
enum class Attr : std::uint16_t {
    Bold = 1u << 0,
    Dim = 1u << 1,
    Italic = 1u << 2,
    Underline = 1u << 3,
    Reverse = 1u << 4,
    Blink = 1u << 5,
    Strike = 1u << 6,
    UnderlineDouble = 1u << 7,
    Conceal = 1u << 8,
};

static_assert(static_cast<std::uint16_t>(Attr::UnderlineDouble) == (1u << 7));
static_assert(static_cast<std::uint16_t>(Attr::Conceal) == (1u << 8));

struct Attrs {
    std::uint16_t bits = 0;

    constexpr bool has(Attr a) const {
        return (bits & static_cast<std::uint16_t>(a)) != 0;
    }
    constexpr Attrs with(Attr a) const {
        return Attrs{static_cast<std::uint16_t>(bits | static_cast<std::uint16_t>(a))};
    }
    constexpr Attrs without(Attr a) const {
        return Attrs{static_cast<std::uint16_t>(bits & ~static_cast<std::uint16_t>(a))};
    }
};

constexpr Attrs operator|(Attr a, Attr b) {
    return Attrs{static_cast<std::uint16_t>(static_cast<std::uint16_t>(a) |
                                           static_cast<std::uint16_t>(b))};
}
constexpr Attrs operator|(Attrs a, Attr b) { return a.with(b); }
constexpr Attrs operator|(Attrs a, Attrs b) {
    return Attrs{static_cast<std::uint16_t>(a.bits | b.bits)};
}

inline bool operator==(const Attrs& a, const Attrs& b) { return a.bits == b.bits; }
inline bool operator!=(const Attrs& a, const Attrs& b) { return !(a == b); }

// One OSC 8 hyperlink attribute (AVUI-REN-002, Schema 5.2): the target a
// terminal opens around a hyperlink-marked run, plus the optional stable
// identity parameter terminals use to deduplicate consecutive opens. The
// URI itself travels per cell (Cell::link); the id rides the run style.
struct Hyperlink {
    std::string uri;
    std::optional<std::string> id;

    Hyperlink(std::string uri_value, std::optional<std::string> id_value = std::nullopt)
        : uri(std::move(uri_value)), id(std::move(id_value)) {
        if (uri.empty()) {
            throw std::invalid_argument("avui::Hyperlink: uri must be non-empty");
        }
    }
};

inline bool operator==(const Hyperlink& a, const Hyperlink& b) {
    return a.uri == b.uri && a.id == b.id;
}
inline bool operator!=(const Hyperlink& a, const Hyperlink& b) { return !(a == b); }

// Frozen typed style record: foreground, background, attributes (§5.5.1),
// hyperlink. fg/bg unset (nullopt) means "inherit / terminal default".
struct Style {
    std::optional<Color> fg;
    std::optional<Color> bg;
    Attrs attrs;
    std::optional<Hyperlink> link;

    // Field-wise merge (AVUI-STY-001): the overlay wins per field where it is
    // set; attributes combine by union. Both operations are associative, so
    // merge composition is associative and total. Attribute removal is not
    // expressible through merge — the theme cascade (M2, AVUI-STY-003)
    // constructs resolved Styles instead of subtracting attributes.
    Style merge(const Style& overlay) const {
        Style out = *this;
        if (overlay.fg.has_value()) {
            out.fg = overlay.fg;
        }
        if (overlay.bg.has_value()) {
            out.bg = overlay.bg;
        }
        out.attrs = out.attrs | overlay.attrs;
        if (overlay.link.has_value()) {
            out.link = overlay.link;
        }
        return out;
    }
};

inline bool operator==(const Style& a, const Style& b) {
    return a.fg == b.fg && a.bg == b.bg && a.attrs == b.attrs &&
           a.link == b.link;
}
inline bool operator!=(const Style& a, const Style& b) { return !(a == b); }

// --- Color degradation ladder (AVUI-STY-004) ---
// truecolor -> 256 (nearest xterm-cube/gray-ramp color by CIE76 DeltaE)
// -> 16 -> 8 -> mono (attributes only). Pure functions; backends call these
// against the frame's capability profile.

// Nearest xterm-256 palette index (cube 16-231 plus gray ramp 232-255; the
// system 16 are excluded per the spec's "nearest xterm-cube color" wording)
// to the given RGB color by CIE76 DeltaE. Ties resolve to the lowest index.
std::uint8_t nearest_xterm_256(std::uint8_t r, std::uint8_t g, std::uint8_t b);

// Nearest system color index (0-15) to the given RGB color by CIE76 DeltaE.
std::uint8_t nearest_system_16(std::uint8_t r, std::uint8_t g, std::uint8_t b);

// Canonical RGB of an xterm 256-palette index (0-255).
void xterm_256_rgb(std::uint8_t index, std::uint8_t& r, std::uint8_t& g,
                   std::uint8_t& b);

// Degrade one color to at most the given capability level.
Color degrade_color(Color c, ColorLevel level);

// Degrade a resolved style: colors walk the ladder; at Mono all colors are
// dropped and only attributes remain (AVUI-STY-004, "attributes only").
Style degrade_style(const Style& s, ColorLevel level);

// Degrade an attribute set against underline capability (AVUI-STY-008):
// terminals without SGR 21 render UnderlineDouble as plain Underline
// (bit swap). Conceal never degrades; masking glyphs is a widget/render
// side discipline, so the attribute survives every capability level.
Attrs degrade_attrs(Attrs attrs, bool double_underline_supported);

} // namespace avui
