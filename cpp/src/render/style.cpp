// Color degradation ladder (AVUI-STY-004): truecolor -> 256 -> 16 -> 8 ->
// mono. The 256 step uses CIE76 DeltaE over the xterm cube and gray ramp.
#include <avui/render/style.hpp>

#include <array>
#include <cmath>

namespace avui {
namespace {

// Standard xterm system palette (indices 0-15), canonical RGB.
constexpr std::array<std::array<std::uint8_t, 3>, 16> kSystem16 = {{
    {0, 0, 0},       {205, 0, 0},   {0, 205, 0},   {205, 205, 0},
    {0, 0, 238},     {205, 0, 205}, {0, 205, 205}, {229, 229, 229},
    {127, 127, 127}, {255, 0, 0},   {0, 255, 0},   {255, 255, 0},
    {92, 92, 255},   {255, 0, 255}, {0, 255, 255}, {255, 255, 255},
}};

// xterm color-cube levels for indices 16-231.
constexpr std::array<std::uint8_t, 6> kCubeLevels = {{0, 95, 135, 175, 215, 255}};

struct Lab {
    double l, a, b;
};

// sRGB -> CIE L*a*b* (D65). CIE76 DeltaE is the Euclidean distance in Lab.
Lab rgb_to_lab(std::uint8_t ri, std::uint8_t gi, std::uint8_t bi) {
    auto lin = [](std::uint8_t c) {
        const double v = static_cast<double>(c) / 255.0;
        return v <= 0.04045 ? v / 12.92 : std::pow((v + 0.055) / 1.055, 2.4);
    };
    const double r = lin(ri), g = lin(gi), b = lin(bi);
    const double x = (r * 0.4124 + g * 0.3576 + b * 0.1805) * 100.0;
    const double y = (r * 0.2126 + g * 0.7152 + b * 0.0722) * 100.0;
    const double z = (r * 0.0193 + g * 0.1192 + b * 0.9505) * 100.0;
    auto f = [](double t) {
        return t > 0.008856 ? std::cbrt(t) : 7.787 * t + 16.0 / 116.0;
    };
    const double fx = f(x / 95.047), fy = f(y / 100.0), fz = f(z / 108.883);
    return Lab{116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz)};
}

double cie76(const Lab& p, const Lab& q) {
    const double dl = p.l - q.l, da = p.a - q.a, db = p.b - q.b;
    return dl * dl + da * da + db * db; // squared DeltaE; ordering is identical
}

// Nearest system color in indices [0, count) by CIE76 DeltaE.
std::uint8_t nearest_system(std::uint8_t r, std::uint8_t g, std::uint8_t b,
                            std::uint8_t count) {
    const Lab target = rgb_to_lab(r, g, b);
    double best = -1.0;
    std::uint8_t best_index = 0;
    for (std::uint8_t i = 0; i < count; ++i) {
        const double d = cie76(
            target, rgb_to_lab(kSystem16[i][0], kSystem16[i][1], kSystem16[i][2]));
        if (best < 0.0 || d < best) {
            best = d;
            best_index = i;
        }
    }
    return best_index;
}

} // namespace

void xterm_256_rgb(std::uint8_t index, std::uint8_t& r, std::uint8_t& g,
                   std::uint8_t& b) {
    if (index < 16) {
        r = kSystem16[index][0];
        g = kSystem16[index][1];
        b = kSystem16[index][2];
        return;
    }
    if (index < 232) {
        const int i = index - 16;
        r = kCubeLevels[static_cast<std::size_t>(i / 36)];
        g = kCubeLevels[static_cast<std::size_t>((i / 6) % 6)];
        b = kCubeLevels[static_cast<std::size_t>(i % 6)];
        return;
    }
    const std::uint8_t v =
        static_cast<std::uint8_t>(8 + 10 * (index - 232)); // gray ramp
    r = g = b = v;
}

std::uint8_t nearest_xterm_256(std::uint8_t r, std::uint8_t g, std::uint8_t b) {
    const Lab target = rgb_to_lab(r, g, b);
    double best = -1.0;
    std::uint8_t best_index = 16;
    for (int i = 16; i < 256; ++i) { // cube + gray ramp (AVUI-STY-004)
        std::uint8_t pr, pg, pb;
        xterm_256_rgb(static_cast<std::uint8_t>(i), pr, pg, pb);
        const double d = cie76(target, rgb_to_lab(pr, pg, pb));
        if (best < 0.0 || d < best) { // strict: ties keep the lowest index
            best = d;
            best_index = static_cast<std::uint8_t>(i);
        }
    }
    return best_index;
}

std::uint8_t nearest_system_16(std::uint8_t r, std::uint8_t g, std::uint8_t b) {
    return nearest_system(r, g, b, 16);
}

Color degrade_color(Color c, ColorLevel level) {
    switch (level) {
    case ColorLevel::TrueColor:
        return c;
    case ColorLevel::Colors256:
        if (c.kind == Color::Kind::Rgb) {
            return Color::indexed(nearest_xterm_256(c.r, c.g, c.b));
        }
        return c; // Default/Named/Indexed already fit the palette
    case ColorLevel::Colors16:
    case ColorLevel::Colors8: {
        const std::uint8_t count = level == ColorLevel::Colors16 ? 16 : 8;
        std::uint8_t named = 0;
        switch (c.kind) {
        case Color::Kind::Default:
            return c;
        case Color::Kind::Named:
            // 16 -> 8: bright variants (8-15) drop to their base color.
            return Color::named(c.index < count ? c.index
                                                : static_cast<std::uint8_t>(c.index - 8));
        case Color::Kind::Indexed:
            if (c.index < count) {
                return Color::named(c.index);
            }
            {
                std::uint8_t r, g, b;
                xterm_256_rgb(c.index, r, g, b);
                named = nearest_system(r, g, b, count);
            }
            break;
        case Color::Kind::Rgb:
            named = nearest_system(c.r, c.g, c.b, count);
            break;
        }
        return Color::named(named);
    }
    case ColorLevel::Mono:
        return Color::default_color(); // color dropped (AVUI-STY-004)
    }
    return c;
}

Style degrade_style(const Style& s, ColorLevel level) {
    if (level == ColorLevel::Mono) {
        Style out;
        out.attrs = s.attrs; // attributes only (AVUI-STY-004)
        out.link = s.link;   // the hyperlink attribute survives every level
        return out;
    }
    Style out = s;
    if (out.fg.has_value()) {
        out.fg = degrade_color(*out.fg, level);
    }
    if (out.bg.has_value()) {
        out.bg = degrade_color(*out.bg, level);
    }
    // Distinct ink and paper can collapse onto one palette slot. Keep
    // the background (including selection bands) and choose a contrasting
    // foreground. Preserve intentional solid fills and terminal defaults.
    if (out.fg && out.fg == out.bg && s.fg != s.bg &&
        level != ColorLevel::TrueColor &&
        out.fg->kind != Color::Kind::Default) {
        std::uint8_t r, g, b;
        xterm_256_rgb(out.fg->index, r, g, b);
        const auto white = level == ColorLevel::Colors8 ? 7 : 15;
        out.fg = Color::named(rgb_to_lab(r, g, b).l >= 50 ? 0 : white);
    }
    return out;
}

Attrs degrade_attrs(Attrs attrs, bool double_underline_supported) {
    if (double_underline_supported || !attrs.has(Attr::UnderlineDouble)) {
        return attrs;
    }
    return attrs.without(Attr::UnderlineDouble).with(Attr::Underline);
}

} // namespace avui
