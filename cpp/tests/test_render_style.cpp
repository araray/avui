// Style: field-wise merge algebra (AVUI-STY-001) and the color degradation
// ladder (AVUI-STY-004), incl. CIE76 256-color approximation against a
// hand-checked reference table.
#include <gtest/gtest.h>

#include <avui/render/style.hpp>

namespace {

using avui::Attr;
using avui::Attrs;
using avui::Color;
using avui::ColorLevel;
using avui::Style;

TEST(RenderStyle, MergeFieldWiseLaterWins) {
    Style base;
    base.fg = Color::named(1);
    base.attrs = Attrs{}.with(Attr::Bold);

    Style overlay;
    overlay.bg = Color::rgb(10, 20, 30);
    overlay.attrs = Attrs{}.with(Attr::Underline);

    const Style merged = base.merge(overlay);
    ASSERT_TRUE(merged.fg.has_value());
    EXPECT_EQ(*merged.fg, Color::named(1)); // kept from base
    ASSERT_TRUE(merged.bg.has_value());
    EXPECT_EQ(*merged.bg, Color::rgb(10, 20, 30)); // taken from overlay
    EXPECT_TRUE(merged.attrs.has(Attr::Bold));
    EXPECT_TRUE(merged.attrs.has(Attr::Underline));
    EXPECT_FALSE(merged.attrs.has(Attr::Italic));

    // Overlay wins where both set a field.
    Style clash;
    clash.fg = Color::named(4);
    EXPECT_EQ(*base.merge(clash).fg, Color::named(4));
}

TEST(RenderStyle, MergeIsAssociativeAndTotal) {
    Style a;
    a.fg = Color::named(2);
    Style b;
    b.bg = Color::indexed(200);
    b.attrs = Attrs{}.with(Attr::Italic);
    Style c;
    c.fg = Color::rgb(1, 2, 3);
    c.attrs = Attrs{}.with(Attr::Bold);

    EXPECT_EQ(a.merge(b).merge(c), a.merge(b.merge(c)));

    // Merge with the empty style is the identity (total, no exceptions).
    EXPECT_EQ(a.merge(Style{}), a);
    EXPECT_EQ(Style{}.merge(a), a);
}

TEST(RenderStyle, PaletteCollisionPreservesTextAndSolidFills) {
    for (const bool light : {true, false}) {
        Style s;
        s.fg = light ? Color::rgb(240, 240, 240) : Color::rgb(2, 2, 2);
        s.bg = light ? Color::rgb(250, 250, 250) : Color::rgb(1, 1, 1);
        const Style reduced = avui::degrade_style(s, ColorLevel::Colors8);
        EXPECT_EQ(reduced.fg, Color::named(light ? 0 : 7));
        EXPECT_EQ(reduced.bg, avui::degrade_color(*s.bg, ColorLevel::Colors8));
        EXPECT_EQ(avui::degrade_style(s, ColorLevel::TrueColor), s);
        s.fg = s.bg;
        const Style solid = avui::degrade_style(s, ColorLevel::Colors8);
        EXPECT_EQ(solid.fg, solid.bg);
    }
}

TEST(RenderStyle, DegradeTruecolorIsIdentity) {
    const Color c = Color::rgb(12, 34, 56);
    EXPECT_EQ(avui::degrade_color(c, ColorLevel::TrueColor), c);
    EXPECT_EQ(avui::degrade_color(Color::named(7), ColorLevel::TrueColor),
              Color::named(7));
    EXPECT_EQ(avui::degrade_color(Color::indexed(199), ColorLevel::TrueColor),
              Color::indexed(199));
}

// CIE76 nearest-xterm-256 table, computed independently from the published
// sRGB->Lab conversion and the xterm palette (cube 16-231 + gray ramp).
TEST(RenderStyle, Degrade256Cie76Table) {
    struct Case {
        std::uint8_t r, g, b, expected;
    };
    const Case cases[] = {
        {255, 0, 0, 196},   {0, 255, 0, 46},   {0, 0, 255, 21},
        {128, 128, 128, 244},                    // exact gray-ramp hit
        {255, 255, 255, 231}, {0, 0, 0, 16},   {123, 200, 45, 70},
        {200, 60, 120, 125},  {64, 64, 64, 238}, {10, 10, 10, 232},
    };
    for (const auto& c : cases) {
        EXPECT_EQ(avui::degrade_color(Color::rgb(c.r, c.g, c.b),
                                      ColorLevel::Colors256),
                  Color::indexed(c.expected))
            << "rgb(" << int(c.r) << ',' << int(c.g) << ',' << int(c.b) << ')';
    }
    // Named and indexed colors already fit the 256 palette.
    EXPECT_EQ(avui::degrade_color(Color::named(9), ColorLevel::Colors256),
              Color::named(9));
    EXPECT_EQ(avui::degrade_color(Color::indexed(42), ColorLevel::Colors256),
              Color::indexed(42));
    EXPECT_EQ(avui::degrade_color(Color::default_color(), ColorLevel::Colors256),
              Color::default_color());
}

TEST(RenderStyle, DegradeTo16) {
    // RGB -> nearest system color (CIE76 over the 16-entry palette).
    EXPECT_EQ(avui::degrade_color(Color::rgb(255, 0, 0), ColorLevel::Colors16),
              Color::named(9));
    EXPECT_EQ(avui::degrade_color(Color::rgb(123, 200, 45), ColorLevel::Colors16),
              Color::named(2));
    EXPECT_EQ(avui::degrade_color(Color::rgb(200, 60, 120), ColorLevel::Colors16),
              Color::named(5));
    // 256-palette indices map through their canonical RGB.
    EXPECT_EQ(avui::degrade_color(Color::indexed(196), ColorLevel::Colors16),
              Color::named(9));
    EXPECT_EQ(avui::degrade_color(Color::indexed(46), ColorLevel::Colors16),
              Color::named(10));
    EXPECT_EQ(avui::degrade_color(Color::indexed(244), ColorLevel::Colors16),
              Color::named(8));
    // Low indices are already system colors.
    EXPECT_EQ(avui::degrade_color(Color::indexed(3), ColorLevel::Colors16),
              Color::named(3));
    EXPECT_EQ(avui::degrade_color(Color::named(12), ColorLevel::Colors16),
              Color::named(12));
}

TEST(RenderStyle, DegradeTo8DropsBrightVariants) {
    EXPECT_EQ(avui::degrade_color(Color::named(9), ColorLevel::Colors8),
              Color::named(1));
    EXPECT_EQ(avui::degrade_color(Color::named(15), ColorLevel::Colors8),
              Color::named(7));
    EXPECT_EQ(avui::degrade_color(Color::named(5), ColorLevel::Colors8),
              Color::named(5));
    // RGB searches only the base 8.
    EXPECT_EQ(avui::degrade_color(Color::rgb(255, 0, 0), ColorLevel::Colors8),
              Color::named(1));
    EXPECT_EQ(avui::degrade_color(Color::indexed(196), ColorLevel::Colors8),
              Color::named(1));
}

TEST(RenderStyle, DegradeMonoKeepsAttributesOnly) {
    Style s;
    s.fg = Color::rgb(200, 60, 120);
    s.bg = Color::indexed(244);
    s.attrs = Attr::Bold | Attr::Underline;

    const Style mono = avui::degrade_style(s, ColorLevel::Mono);
    EXPECT_FALSE(mono.fg.has_value());
    EXPECT_FALSE(mono.bg.has_value());
    EXPECT_EQ(mono.attrs, s.attrs); // attributes only (AVUI-STY-004)

    EXPECT_EQ(avui::degrade_color(Color::rgb(1, 2, 3), ColorLevel::Mono),
              Color::default_color());
}

TEST(RenderStyle, DegradeStyleNonMonoKeepsDegradedColors) {
    Style s;
    s.fg = Color::rgb(255, 0, 0);
    s.attrs = Attrs{}.with(Attr::Blink);
    const Style d = avui::degrade_style(s, ColorLevel::Colors256);
    ASSERT_TRUE(d.fg.has_value());
    EXPECT_EQ(*d.fg, Color::indexed(196));
    EXPECT_FALSE(d.bg.has_value());
    EXPECT_TRUE(d.attrs.has(Attr::Blink));
}

} // namespace
