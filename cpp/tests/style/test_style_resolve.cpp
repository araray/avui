// Fixed resolution chain tests — file 04 §5.5.2 (AVUI-STY-003): chain
// ordering, field-wise merge (not replacement), sub-target resolution, and
// the state overlay order disabled → stale → error → selected → focus.
#include <gtest/gtest.h>

#include <memory>

#include <avui/style/resolve.hpp>
#include <avui/style/theme.hpp>

#include "mock_widget.hpp"

namespace avui::style {
namespace {

using test::MockWidget;
using test::concrete_fg;

struct ChainFixture {
    tags::TypeRegistry types;
    Theme theme;

    ChainFixture() {
        for (const char* t : {"View", "Button"})
            types.register_type(t);
        theme.name = "chain-test";
        theme.version = "1.0.0";

        theme.defaults = concrete_fg(Color::named(0)); // tier 1

        ClassRule cr;                                   // tier 2
        cr.class_name = "button";
        cr.style = concrete_fg(Color::named(1));
        cr.parts.emplace_back("label", concrete_fg(Color::named(11))); // tier 3
        theme.class_rules.push_back(cr);

        theme.tag_rules.push_back(
            TagRule{"Button", concrete_fg(Color::named(2))});    // tier 4a
        theme.tag_rules.push_back(
            TagRule{".attention", concrete_fg(Color::named(3))}); // tier 4b

        // tier 6: one fg per overlay state, in chain order
        for (std::size_t i = 0; i < kStateOverlayCount; ++i)
            theme.overlays[i] = concrete_fg(Color::named(static_cast<std::uint8_t>(10 + i)));
    }

    ThemeCompileResult compile() { return compile_theme(theme, &types); }
};

std::unique_ptr<MockWidget> make_button(bool attention = false) {
    auto b = std::make_unique<MockWidget>("b", "Button");
    b->assign("button");
    if (attention)
        b->assign("attention");
    return b;
}

TEST(StyleResolve, ChainOrderingPerStage) {
    ChainFixture f;
    ThemeCompileResult c = f.compile();
    ASSERT_TRUE(c.ok());
    const CompiledTheme& t = *c.theme;
    auto node = make_button(true);

    // All tiers present: focus overlay (last state) wins.
    Style inst;
    inst.fg = Color::named(7);
    node->set_instance_style(inst);
    for (const char* s : {"disabled", "error", "selected", "focus"})
        node->set_state(s);
    node->set_stale(true);
    EXPECT_EQ(resolve_base(t, *node).fg, Color::named(14)); // focus

    node->clear_state("focus");
    EXPECT_EQ(resolve_base(t, *node).fg, Color::named(13)); // selected
    node->clear_state("selected");
    EXPECT_EQ(resolve_base(t, *node).fg, Color::named(12)); // error
    node->clear_state("error");
    EXPECT_EQ(resolve_base(t, *node).fg, Color::named(11)); // stale
    node->set_stale(false);
    EXPECT_EQ(resolve_base(t, *node).fg, Color::named(10)); // disabled
    node->clear_state("disabled");
    EXPECT_EQ(resolve_base(t, *node).fg, Color::named(7)); // instance style
    node->set_instance_style(Style{}); // empty instance: no override
    // tier 4 tag rules next; .attention declared later wins over Button
    EXPECT_EQ(resolve_base(t, *node).fg, Color::named(3));

    auto plain = make_button(false); // no .attention tag
    EXPECT_EQ(resolve_base(t, *plain).fg, Color::named(2)); // Button rule

    // Neither tag rule matches → tier 2 class rule.
    auto view = std::make_unique<MockWidget>("v", "View");
    view->assign("button");
    EXPECT_EQ(resolve_base(t, *view).fg, Color::named(1));

    // Nothing matches → tier 1 defaults.
    auto bare = std::make_unique<MockWidget>("x", "View");
    EXPECT_EQ(resolve_base(t, *bare).fg, Color::named(0));
}

TEST(StyleResolve, WithinTierDeclarationOrderLaterWins) {
    ChainFixture f;
    f.theme.tag_rules.clear();
    f.theme.tag_rules.push_back(TagRule{".x", concrete_fg(Color::named(1))});
    f.theme.tag_rules.push_back(TagRule{".x", concrete_fg(Color::named(2))});
    ThemeCompileResult c = f.compile();
    ASSERT_TRUE(c.ok());
    auto node = std::make_unique<MockWidget>("n", "View");
    node->assign("x");
    EXPECT_EQ(resolve_base(*c.theme, *node).fg, Color::named(2));
}

TEST(StyleResolve, FieldWiseMergeNotReplacement) {
    ChainFixture f;
    f.theme.tag_rules.clear();
    // Class rule sets attrs only; tag rule sets fg only. Both survive.
    StylePatch attrs_only;
    attrs_only.attrs = Attrs{}.with(Attr::Bold);
    f.theme.class_rules[0].style = attrs_only;
    f.theme.tag_rules.push_back(TagRule{".button", concrete_fg(Color::named(5))});
    ThemeCompileResult c = f.compile();
    ASSERT_TRUE(c.ok());
    auto node = make_button();
    Style s = resolve_base(*c.theme, *node);
    EXPECT_EQ(s.fg, Color::named(5));            // from tag rule
    EXPECT_TRUE(s.attrs.has(Attr::Bold));        // from class rule
    EXPECT_EQ(s.bg, std::nullopt);
}

TEST(StyleResolve, AttrsUnionAcrossTiers) {
    ChainFixture f;
    StylePatch a, b;
    a.attrs = Attrs{}.with(Attr::Bold);
    b.attrs = Attrs{}.with(Attr::Italic);
    f.theme.class_rules[0].style = a;
    f.theme.tag_rules.clear();
    f.theme.tag_rules.push_back(TagRule{".button", b});
    ThemeCompileResult c = f.compile();
    ASSERT_TRUE(c.ok());
    auto node = make_button();
    Style s = resolve_base(*c.theme, *node);
    EXPECT_TRUE(s.attrs.has(Attr::Bold));
    EXPECT_TRUE(s.attrs.has(Attr::Italic));
}

TEST(StyleResolve, PartResolution) {
    ChainFixture f;
    ThemeCompileResult c = f.compile();
    ASSERT_TRUE(c.ok());
    auto node = make_button();
    // class.part tier merges over the node's resolved base.
    Style base = resolve_base(*c.theme, *node);
    Style part = resolve_part(*c.theme, *node, "label");
    EXPECT_EQ(part.fg, Color::named(11)); // .button.label patch
    // Non-matching part: base unchanged.
    Style other = resolve_part(*c.theme, *node, "track");
    EXPECT_EQ(other, base);
    // Part rules respect class matching: a node without the class gets base.
    auto view = std::make_unique<MockWidget>("v", "View");
    EXPECT_EQ(resolve_part(*c.theme, *view, "label"),
              resolve_base(*c.theme, *view));
}

TEST(StyleResolve, OverlayOrderDisabledToFocus) {
    ChainFixture f;
    ThemeCompileResult c = f.compile();
    ASSERT_TRUE(c.ok());
    const CompiledTheme& t = *c.theme;

    // Pairwise order check over the fixed chain (AVUI-STY-003).
    auto expect_pair = [&](StateOverlay lower, StateOverlay higher) {
        auto node = make_button();
        const char* names[] = {"disabled", "", "error", "selected", "focus"};
        if (lower != StateOverlay::Stale)
            node->set_state(names[static_cast<std::size_t>(lower)]);
        else
            node->set_stale(true);
        if (higher != StateOverlay::Stale)
            node->set_state(names[static_cast<std::size_t>(higher)]);
        else
            node->set_stale(true);
        EXPECT_EQ(resolve_base(t, *node).fg,
                  Color::named(static_cast<std::uint8_t>(
                      10 + static_cast<std::size_t>(higher))))
            << state_overlay_name(lower) << " vs " << state_overlay_name(higher);
    };
    expect_pair(StateOverlay::Disabled, StateOverlay::Stale);
    expect_pair(StateOverlay::Stale, StateOverlay::Error);
    expect_pair(StateOverlay::Error, StateOverlay::Selected);
    expect_pair(StateOverlay::Selected, StateOverlay::Focus);
    expect_pair(StateOverlay::Disabled, StateOverlay::Focus);
}

TEST(StyleResolve, StaleOverlayUsesFreshnessProjection) {
    ChainFixture f;
    ThemeCompileResult c = f.compile();
    ASSERT_TRUE(c.ok());
    auto node = make_button();
    EXPECT_NE(resolve_base(*c.theme, *node).fg, Color::named(11));
    node->set_stale(true); // freshness projection, not a pseudo-state
    EXPECT_EQ(resolve_base(*c.theme, *node).fg, Color::named(11));
}

} // namespace
} // namespace avui::style
