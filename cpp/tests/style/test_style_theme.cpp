// Theme tests — file 04 §5.5.2: validation (AVUI-STY-002/005/006), glyph-set
// selection by capability, and the versioned JSON round-trip.
#include <gtest/gtest.h>

#include <avui/style/theme.hpp>

#include "mock_widget.hpp"

namespace avui::style {
namespace {

backend::CapabilityProfile caps(ColorLevel level, bool utf8) {
    backend::CapabilityProfile p;
    p.color.level = level;
    p.unicode.utf8 = utf8;
    return p;
}

bool has_error(const ThemeCompileResult& r, std::string_view code) {
    for (const Diagnostic& d : r.diagnostics)
        if (d.code == code && d.severity == DiagSeverity::Error)
            return true;
    return false;
}

TEST(StyleTheme, DefaultThemeCompiles) {
    Theme t;
    t.name = "default";
    t.version = "1.0.0";
    ThemeCompileResult r = compile_theme(t);
    EXPECT_TRUE(r.ok()) << (r.diagnostics.empty() ? "?" : r.diagnostics[0].message);
}

TEST(StyleTheme, NameAndVersionRequired) {
    Theme t;
    ThemeCompileResult r = compile_theme(t);
    EXPECT_FALSE(r.ok());
    EXPECT_TRUE(has_error(r, "style.theme.name"));
    EXPECT_TRUE(has_error(r, "style.theme.version"));
}

TEST(StyleTheme, UnknownTokenReferenceRejected) {
    Theme t;
    t.name = "t";
    t.version = "1";
    TagRule rule;
    rule.selector = ".x";
    rule.style.fg = ColorRef{std::nullopt, "no.such.token"};
    t.tag_rules.push_back(rule);
    ThemeCompileResult r = compile_theme(t);
    EXPECT_FALSE(r.ok());
    EXPECT_TRUE(has_error(r, "style.token.unknown"));
}

TEST(StyleTheme, OutOfSurfaceSelectorRejected) {
    Theme t;
    t.name = "t";
    t.version = "1";
    t.tag_rules.push_back(TagRule{"A > B", StylePatch{}});
    ThemeCompileResult r = compile_theme(t);
    EXPECT_FALSE(r.ok());
    EXPECT_TRUE(has_error(r, "style.selector.surface"));
}

TEST(StyleTheme, ColorOnlyStateRejected_STY005) {
    Theme t;
    t.name = "t";
    t.version = "1";
    // Disabled overlay distinguishes by color only; strip the default dim
    // indicator. (error/stale/selected always carry the glyph set's mark —
    // the glyph IS their non-color indicator.)
    t.overlays[static_cast<std::size_t>(StateOverlay::Disabled)].fg =
        ColorRef{Color::named(1), std::nullopt};
    t.indicators[static_cast<std::size_t>(StateOverlay::Disabled)] =
        StateIndicator{};
    ThemeCompileResult r = compile_theme(t);
    EXPECT_FALSE(r.ok());
    EXPECT_TRUE(has_error(r, "style.theme.color_only_state"));
}

TEST(StyleTheme, NonColorIndicatorSatisfies_STY005) {
    Theme t;
    t.name = "t";
    t.version = "1";
    // Same color-only overlay, but keep the default ✕+reverse indicator.
    t.overlays[static_cast<std::size_t>(StateOverlay::Error)].fg =
        ColorRef{Color::named(1), std::nullopt};
    EXPECT_TRUE(compile_theme(t).ok());

    // Attribute in the overlay itself also satisfies the rule.
    Theme t2;
    t2.name = "t2";
    t2.version = "1";
    const std::size_t sel = static_cast<std::size_t>(StateOverlay::Selected);
    t2.overlays[sel].fg = ColorRef{Color::named(2), std::nullopt};
    t2.overlays[sel].attrs = Attrs{}.with(Attr::Reverse);
    t2.indicators[sel] = StateIndicator{};
    EXPECT_TRUE(compile_theme(t2).ok());
}

TEST(StyleTheme, AsciiGlyphSetRequired_STY006) {
    // A JSON theme document that drops the ASCII set must not compile.
    auto j = nlohmann::json::parse(R"({
        "schema": "avui.theme/v1", "name": "t", "version": "1",
        "glyphs": {"requested": "light", "sets": ["light", "heavy"]}
    })");
    Theme t = Theme::from_json(j);
    ThemeCompileResult r = compile_theme(t);
    EXPECT_FALSE(r.ok());
    EXPECT_TRUE(has_error(r, "style.theme.no_ascii_glyphs"));
}

TEST(StyleTheme, GlyphSetSelectionByCapability) {
    Theme t;
    t.name = "t";
    t.version = "1";
    t.glyph_sets.push_back(GlyphSet::light());
    t.glyph_sets.push_back(GlyphSet::heavy());
    t.requested_glyph_set = GlyphSetKind::Heavy;
    ThemeCompileResult r = compile_theme(t);
    ASSERT_TRUE(r.ok());
    const auto& sets = r.theme->glyph_sets;

    // UTF-8 terminal: the requested unicode set is honored.
    EXPECT_EQ(select_glyph_set(sets, t.requested_glyph_set,
                               caps(ColorLevel::TrueColor, true)).kind,
              GlyphSetKind::Heavy);
    // Non-UTF-8 terminal: ASCII fallback, always (AVUI-STY-006).
    EXPECT_EQ(select_glyph_set(sets, t.requested_glyph_set,
                               caps(ColorLevel::Colors16, false)).kind,
              GlyphSetKind::Ascii);
    // render.ascii_only escape hatch forces ASCII even under UTF-8.
    EXPECT_EQ(select_glyph_set(sets, t.requested_glyph_set,
                               caps(ColorLevel::TrueColor, true),
                               /*force_ascii=*/true).kind,
              GlyphSetKind::Ascii);
    // Requested set absent from the theme: ASCII, never assume UTF-8.
    EXPECT_EQ(select_glyph_set(sets, GlyphSetKind::Double,
                               caps(ColorLevel::TrueColor, true)).kind,
              GlyphSetKind::Ascii);
    // Color level alone never unlocks unicode glyphs.
    EXPECT_EQ(select_glyph_set(sets, GlyphSetKind::Light,
                               caps(ColorLevel::TrueColor, false)).kind,
              GlyphSetKind::Ascii);
}

TEST(StyleTheme, GlyphContents) {
    const GlyphSet a = GlyphSet::ascii();
    EXPECT_EQ(a.horizontal, "-");
    EXPECT_EQ(a.vertical, "|");
    EXPECT_EQ(a.top_left, "+");
    EXPECT_EQ(a.error_mark, "x");   // ✕ fallback (AVUI-STY-005)
    EXPECT_EQ(a.stale_mark, "o");   // ○ fallback
    EXPECT_EQ(a.password_mask, "*");
    const GlyphSet h = GlyphSet::heavy();
    EXPECT_EQ(h.error_mark, "\xE2\x9C\x95"); // ✕
    EXPECT_EQ(h.stale_mark, "\xE2\x97\x8B"); // ○
    EXPECT_EQ(h.password_mask, "\xE2\x80\xA2"); // •
    EXPECT_TRUE(h.requires_utf8());
    EXPECT_FALSE(a.requires_utf8());
}

TEST(StyleTheme, VersionedJsonRoundTrip) {
    Theme t;
    t.name = "round-trip";
    t.version = "2.1.0";

    Style primary;
    primary.fg = Color::rgb(220, 220, 220);
    ASSERT_TRUE(t.tokens.define(kTokenTextPrimary, primary));
    t.defaults.token = std::string(kTokenTextPrimary);

    ClassRule cr;
    cr.class_name = "button";
    cr.style.bg = ColorRef{Color::named(4), std::nullopt};
    cr.style.attrs = Attrs{}.with(Attr::Bold);
    cr.parts.emplace_back("label", [] {
        StylePatch p;
        p.attrs = Attrs{}.with(Attr::Underline);
        return p;
    }());
    t.class_rules.push_back(cr);
    t.tag_rules.push_back(TagRule{"Dialog Button", test::concrete_fg(Color::named(2))});
    t.overlays[static_cast<std::size_t>(StateOverlay::Error)].bg =
        ColorRef{Color::indexed(196), std::nullopt};
    t.glyph_sets.push_back(GlyphSet::light());
    t.requested_glyph_set = GlyphSetKind::Light;

    const std::string bytes = t.serialize();
    Theme back = Theme::deserialize(bytes);
    EXPECT_EQ(back, t);                 // full structural round-trip
    EXPECT_EQ(back.serialize(), bytes); // byte-stable (canonical JSON)
}

TEST(StyleTheme, JsonRejectsUnknownStatesAndKinds) {
    EXPECT_THROW(Theme::deserialize(R"({"schema":"avui.theme/v1","name":"t",
        "version":"1","overlays":{"bogus":{}}})"), std::invalid_argument);
    EXPECT_THROW(Theme::deserialize(R"({"schema":"avui.theme/v1","name":"t",
        "version":"1","glyphs":{"sets":["gothic"]}})"), std::invalid_argument);
    EXPECT_THROW(Theme::deserialize(R"({"schema":"other/v9","name":"t",
        "version":"1"})"), std::invalid_argument);
}

} // namespace
} // namespace avui::style
