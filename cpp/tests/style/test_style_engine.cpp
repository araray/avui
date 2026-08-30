// Style resolution service tests — caching with explicit invalidation
// (AVUI-STA-006), capability-aware degradation (AVUI-STY-004), glyph-set and
// indicator access (AVUI-STY-005/006), and the atomic theme change
// (AVUI-STY-007).
#include <gtest/gtest.h>

#include <memory>

#include <avui/style/engine.hpp>

#include "mock_widget.hpp"

namespace avui::style {
namespace {

using test::MockWidget;
using test::concrete_fg;

backend::CapabilityProfile caps(ColorLevel level, bool utf8 = true) {
    backend::CapabilityProfile p;
    p.color.level = level;
    p.unicode.utf8 = utf8;
    return p;
}

struct EngineFixture {
    tags::TypeRegistry types;
    Theme theme;

    EngineFixture() {
        for (const char* t : {"View", "Button"})
            types.register_type(t);
        theme.name = "engine-a";
        theme.version = "1.0.0";
        theme.defaults = concrete_fg(Color::rgb(255, 0, 0)); // truecolor red
        ClassRule cr;
        cr.class_name = "button";
        cr.style = concrete_fg(Color::named(2));
        theme.class_rules.push_back(cr);
    }

    CompiledTheme compiled() {
        ThemeCompileResult r = compile_theme(theme, &types);
        EXPECT_TRUE(r.ok());
        return std::move(*r.theme);
    }
};

TEST(StyleEngine, CacheHitMissAccounting) {
    EngineFixture f;
    StyleEngine e(f.compiled(), caps(ColorLevel::TrueColor));
    auto node = std::make_unique<MockWidget>("b", "Button");

    e.resolve(*node);
    e.resolve_part(*node, "label");
    EXPECT_EQ(e.stats().misses, 2u);
    EXPECT_EQ(e.stats().hits, 0u);

    e.resolve(*node);
    e.resolve_part(*node, "label");
    EXPECT_EQ(e.stats().hits, 2u);
    EXPECT_EQ(e.stats().misses, 2u);
    EXPECT_EQ(e.cached_nodes(), 1u);
}

TEST(StyleEngine, StateChangeInvalidatesSubtreeOnly) {
    EngineFixture f;
    StyleEngine e(f.compiled(), caps(ColorLevel::TrueColor));
    auto root = std::make_unique<MockWidget>("root", "View");
    MockWidget& child = root->add_child(std::make_unique<MockWidget>("c", "View"));
    MockWidget& grand = child.add_child(std::make_unique<MockWidget>("g", "View"));
    MockWidget& sibling = root->add_child(std::make_unique<MockWidget>("s", "View"));

    e.resolve(*root);
    e.resolve(child);
    e.resolve(grand);
    e.resolve(sibling);
    ASSERT_EQ(e.stats().misses, 4u);

    // State change on child: child + grandchild recompute (descendant
    // selectors may match on ancestor state); root and sibling stay cached.
    e.invalidate_state(child);
    EXPECT_EQ(e.stats().subtree_invalidations, 1u);
    e.resolve(*root);    // hit
    e.resolve(sibling);  // hit
    e.resolve(child);    // miss
    e.resolve(grand);    // miss
    EXPECT_EQ(e.stats().hits, 2u);
    EXPECT_EQ(e.stats().misses, 6u);
}

TEST(StyleEngine, TreeChangeInvalidatesEverything) {
    EngineFixture f;
    StyleEngine e(f.compiled(), caps(ColorLevel::TrueColor));
    auto node = std::make_unique<MockWidget>("b", "Button");
    e.resolve(*node);
    e.invalidate_tree();
    EXPECT_EQ(e.cached_nodes(), 0u);
    EXPECT_EQ(e.stats().full_invalidations, 1u);
    e.resolve(*node);
    EXPECT_EQ(e.stats().misses, 2u);
}

TEST(StyleEngine, AtomicThemeChangeViaQueue_STY007) {
    EngineFixture f;
    StyleEngine e(f.compiled(), caps(ColorLevel::TrueColor));
    auto node = std::make_unique<MockWidget>("b", "Button");
    node->assign("button");
    ASSERT_EQ(e.resolve(*node).fg, Color::named(2)); // class rule
    ASSERT_EQ(e.theme_epoch(), 0u);

    // Build a second theme with a different class-rule color.
    Theme t2 = f.theme;
    t2.name = "engine-b";
    t2.class_rules[0].style = concrete_fg(Color::named(5));
    ThemeCompileResult c2 = compile_theme(t2, &f.types);
    ASSERT_TRUE(c2.ok());

    Queue q;
    DamageSet damage(Size{80, 24});
    EXPECT_EQ(e.post_theme_change(q, std::move(*c2.theme), &damage),
              PostResult::Accepted);
    // Nothing applied until the runtime drains the transaction.
    EXPECT_EQ(e.theme().name, "engine-a");
    EXPECT_FALSE(damage.full());

    q.drain();
    EXPECT_EQ(e.theme().name, "engine-b");
    EXPECT_EQ(e.theme_epoch(), 1u);          // epoch bumped
    EXPECT_TRUE(damage.full());              // full-frame damage promoted
    EXPECT_EQ(e.cached_nodes(), 0u);         // style cache dropped
    EXPECT_EQ(e.stats().full_invalidations, 1u);
    EXPECT_EQ(e.resolve(*node).fg, Color::named(5)); // new theme resolves
}

TEST(StyleEngine, QueuedThemeChangeIsInertAfterEngineDestruction) {
    EngineFixture f;
    Theme changed = f.theme;
    changed.name = "engine-destroyed";
    ThemeCompileResult compiled = compile_theme(changed, &f.types);
    ASSERT_TRUE(compiled.ok());

    Queue queue;
    DamageSet damage(Size{80, 24});
    {
        auto engine = std::make_unique<StyleEngine>(
            f.compiled(), caps(ColorLevel::TrueColor));
        ASSERT_EQ(engine->post_theme_change(
                      queue, std::move(*compiled.theme), &damage),
                  PostResult::Accepted);
    }

    EXPECT_NO_THROW(queue.drain());
    EXPECT_FALSE(damage.full());
}

TEST(StyleEngine, QueuedThemeChangeSkipsDestroyedDamageTarget) {
    EngineFixture f;
    Theme changed = f.theme;
    changed.name = "engine-live-damage-destroyed";
    ThemeCompileResult compiled = compile_theme(changed, &f.types);
    ASSERT_TRUE(compiled.ok());

    Queue queue;
    StyleEngine engine(f.compiled(), caps(ColorLevel::TrueColor));
    {
        auto damage = std::make_unique<DamageSet>(Size{80, 24});
        ASSERT_EQ(engine.post_theme_change(
                      queue, std::move(*compiled.theme), damage.get()),
                  PostResult::Accepted);
    }

    EXPECT_NO_THROW(queue.drain());
    EXPECT_EQ(engine.theme().name, "engine-live-damage-destroyed");
    EXPECT_EQ(engine.theme_epoch(), 1u);
}

TEST(StyleEngine, DegradationLadderApplied_STY004) {
    EngineFixture f; // defaults fg = rgb(255,0,0)
    auto node = std::make_unique<MockWidget>("v", "View");

    StyleEngine tc(f.compiled(), caps(ColorLevel::TrueColor));
    EXPECT_EQ(tc.resolve(*node).fg, Color::rgb(255, 0, 0));

    StyleEngine c256(f.compiled(), caps(ColorLevel::Colors256));
    const std::optional<Color> d256 = c256.resolve(*node).fg;
    ASSERT_TRUE(d256.has_value());
    EXPECT_EQ(d256->kind, Color::Kind::Indexed);

    StyleEngine mono(f.compiled(), caps(ColorLevel::Mono));
    EXPECT_EQ(mono.resolve(*node).fg, std::nullopt); // attributes only

    // NO_COLOR forces mono regardless of the profile level (AVUI-STY-004).
    backend::CapabilityProfile nc = caps(ColorLevel::TrueColor);
    nc.color.no_color = true;
    StyleEngine forced(f.compiled(), nc);
    EXPECT_EQ(forced.resolve(*node).fg, std::nullopt);
}

TEST(StyleEngine, CapabilityChangeInvalidates) {
    EngineFixture f;
    StyleEngine e(f.compiled(), caps(ColorLevel::TrueColor));
    auto node = std::make_unique<MockWidget>("v", "View");
    ASSERT_EQ(e.resolve(*node).fg, Color::rgb(255, 0, 0));
    e.set_capabilities(caps(ColorLevel::Mono));
    EXPECT_EQ(e.stats().full_invalidations, 1u);
    EXPECT_EQ(e.resolve(*node).fg, std::nullopt);
}

TEST(StyleEngine, ReducedMotionSuppressesBlinkAndInvalidatesCaches_TXT007) {
    EngineFixture f;
    f.theme.defaults.attrs = Attrs{}.with(Attr::Blink);
    f.theme.indicators[static_cast<std::size_t>(StateOverlay::Error)].attrs =
        Attrs{}.with(Attr::Blink);
    StyleEngine e(f.compiled(), caps(ColorLevel::TrueColor));
    auto node = std::make_unique<MockWidget>("v", "View");

    EXPECT_TRUE(e.resolve(*node).attrs.has(Attr::Blink));
    EXPECT_TRUE(e.resolve_part(*node, "label").attrs.has(Attr::Blink));
    EXPECT_TRUE(e.indicator(StateOverlay::Error).attrs.has(Attr::Blink));
    const auto before = e.stats().full_invalidations;

    e.set_reduced_motion(true);
    EXPECT_TRUE(e.reduced_motion());
    EXPECT_EQ(e.stats().full_invalidations, before + 1);
    EXPECT_FALSE(e.resolve(*node).attrs.has(Attr::Blink));
    EXPECT_FALSE(e.resolve_part(*node, "label").attrs.has(Attr::Blink));
    EXPECT_FALSE(e.indicator(StateOverlay::Error).attrs.has(Attr::Blink));

    e.set_reduced_motion(true);
    EXPECT_EQ(e.stats().full_invalidations, before + 1);
    e.set_reduced_motion(false);
    EXPECT_TRUE(e.resolve(*node).attrs.has(Attr::Blink));
}

TEST(StyleEngine, ResolvedStyleDeterminism) {
    EngineFixture f;
    StyleEngine e(f.compiled(), caps(ColorLevel::TrueColor));
    auto node = std::make_unique<MockWidget>("b", "Button");
    node->assign("button");
    node->set_state("focus");

    const Style first = e.resolve(*node);
    const Style first_part = e.resolve_part(*node, "label");
    e.invalidate_tree();
    // Same inputs → identical frozen Style records.
    EXPECT_EQ(e.resolve(*node), first);
    EXPECT_EQ(e.resolve_part(*node, "label"), first_part);
}

TEST(StyleEngine, IndicatorResolution_STY005_006) {
    EngineFixture f;
    f.theme.glyph_sets.push_back(GlyphSet::light());
    f.theme.requested_glyph_set = GlyphSetKind::Light;

    StyleEngine utf8(f.compiled(), caps(ColorLevel::TrueColor, true));
    EXPECT_EQ(utf8.indicator(StateOverlay::Error).glyph, "\xE2\x9C\x95"); // ✕
    EXPECT_TRUE(utf8.indicator(StateOverlay::Error).attrs.has(Attr::Reverse));
    EXPECT_EQ(utf8.indicator(StateOverlay::Stale).glyph, "\xE2\x97\x8B"); // ○
    EXPECT_EQ(utf8.indicator(StateOverlay::Focus).border, BorderWeight::Heavy);
    EXPECT_TRUE(
        utf8.indicator(StateOverlay::Disabled).attrs.has(Attr::Dim));

    StyleEngine ascii_e(f.compiled(), caps(ColorLevel::Colors16, false));
    EXPECT_EQ(ascii_e.indicator(StateOverlay::Error).glyph, "x");
    EXPECT_EQ(ascii_e.glyphs().kind, GlyphSetKind::Ascii);
}

} // namespace
} // namespace avui::style
