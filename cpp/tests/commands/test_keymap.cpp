// Keymap layer/precedence tests (§5.6.6 phase 1, Table 5.10,
// AVUI-CMD-003/004, AVUI-EVT-009).
#include <gtest/gtest.h>

#include <string>
#include <type_traits>
#include <utility>
#include <vector>

#include <avui/commands/keymap.hpp>

#include "../events/mock_widget.hpp"

namespace avui::commands::test {
namespace {

using events::test::MockWidget;
using input::make_chord;
using input::parse_key_chord;

// AVUI-CMD-011: binding resolution admits no priority/bypass lane — the
// binding record carries no priority field; precedence is layer order only.
template <typename T, typename = void>
struct HasPriorityMember : std::false_type {};
template <typename T>
struct HasPriorityMember<T, std::void_t<decltype(std::declval<T&>().priority)>>
    : std::true_type {};
static_assert(!HasPriorityMember<KeyBinding>::value,
              "KeyBinding must not carry a priority/bypass lane");
static_assert(!HasPriorityMember<Keymap>::value,
              "Keymap must not expose a priority/bypass lane");

struct KeymapFixture : ::testing::Test {
    // root(view "main") ── panel ── editor (focused)
    MockWidget root{"root", "View"};
    Keymap km;

    KeymapFixture() {
        auto panel = std::make_unique<MockWidget>("panel", "View");
        panel->add_child(
            std::make_unique<MockWidget>("editor", "TextInput", true));
        root.add_child(std::move(panel));
    }

    KeyContext ctx() {
        KeyContext c;
        c.view_id = "main";
        c.scope_id = "main";
        c.focused = root.find("editor");
        return c;
    }

    static KeyBinding binding(KeymapLayer layer, std::string chord,
                              std::string scope, std::string command,
                              std::string provenance) {
        KeyBinding b;
        b.layer = layer;
        b.chord = parse_key_chord(chord);
        b.scope = std::move(scope);
        b.command = std::move(command);
        b.provenance = std::move(provenance);
        return b;
    }
};

TEST_F(KeymapFixture, HigherLayerShadowsLower) {
    // Table 5.10 low → high: framework < application < view < modal/scope <
    // widget < user overrides.
    EXPECT_TRUE(km.add_binding(binding(KeymapLayer::Framework, "Ctrl+S", "",
                                       "file.save", "framework")));
    EXPECT_TRUE(km.add_binding(binding(KeymapLayer::Application, "Ctrl+S", "",
                                       "app.save_all", "app.toml")));
    EXPECT_TRUE(km.add_binding(binding(KeymapLayer::View, "Ctrl+S", "main",
                                       "view.save", "view.toml")));

    const KeyBinding* eff = km.effective(parse_key_chord("Ctrl+S"), ctx());
    ASSERT_NE(eff, nullptr);
    EXPECT_EQ(eff->command, "view.save"); // view shadows application+framework

    // Outside the view's scope the application binding is effective.
    KeyContext other = ctx();
    other.view_id = "settings";
    other.scope_id = "settings";
    eff = km.effective(parse_key_chord("Ctrl+S"), other);
    ASSERT_NE(eff, nullptr);
    EXPECT_EQ(eff->command, "app.save_all");

    // Widget layer (scoped to the focused chain) shadows view; user
    // overrides shadow everything.
    EXPECT_TRUE(km.add_binding(binding(KeymapLayer::Widget, "Ctrl+S", "editor",
                                       "text.save_snippet", "code")));
    EXPECT_EQ(km.effective(parse_key_chord("Ctrl+S"), ctx())->command,
              "text.save_snippet");
    EXPECT_TRUE(km.add_binding(binding(KeymapLayer::UserOverride, "Ctrl+S", "",
                                       "user.macro", "user.toml")));
    EXPECT_EQ(km.effective(parse_key_chord("Ctrl+S"), ctx())->command,
              "user.macro");
}

TEST_F(KeymapFixture, ControlZDefaultsToManagedApplicationSuspension) {
    const KeyBinding* binding =
        km.effective(parse_key_chord("Ctrl+Z"), ctx());
    ASSERT_NE(binding, nullptr);
    EXPECT_EQ(binding->layer, KeymapLayer::Framework);
    EXPECT_EQ(binding->command, "app.suspend");
    EXPECT_EQ(binding->provenance, "avui:default");
}

TEST_F(KeymapFixture, ControlTabDefaultsToSemanticViewSwitching) {
    for (const auto& expected :
         std::vector<std::pair<std::string, std::string>>{
             {"Ctrl+Tab", "view.next"},
             {"Ctrl+Shift+Tab", "view.previous"}}) {
        const KeyBinding* selected =
            km.effective(parse_key_chord(expected.first), ctx());
        ASSERT_NE(selected, nullptr);
        EXPECT_EQ(selected->layer, KeymapLayer::Framework);
        EXPECT_EQ(selected->command, expected.second);
        EXPECT_EQ(selected->provenance, "avui:default");
    }
}

TEST_F(KeymapFixture, InterruptQuitAndDiagnosticsDefaultsAreRebindable) {
    for (const auto& expected :
         std::vector<std::pair<std::string, std::string>>{
             {"Ctrl+C", "app.interrupt"},
             {"Ctrl+Q", "app.quit"},
             {"Ctrl+\\", "app.diagnostics_dump"},
             {"Ctrl+Z", "app.suspend"}}) {
        const KeyBinding* selected =
            km.effective(parse_key_chord(expected.first), ctx());
        ASSERT_NE(selected, nullptr);
        EXPECT_EQ(selected->command, expected.second);
        EXPECT_EQ(selected->provenance, "avui:default");
    }

    EXPECT_TRUE(km.add_binding(binding(KeymapLayer::UserOverride, "Ctrl+Q", "",
                                       "user.quit", "user.toml")));
    EXPECT_TRUE(km.add_binding(binding(KeymapLayer::UserOverride, "Ctrl+\\", "",
                                       "user.force", "user.toml")));
    EXPECT_EQ(km.effective(parse_key_chord("Ctrl+Q"), ctx())->command,
              "user.quit");
    EXPECT_EQ(km.effective(parse_key_chord("Ctrl+\\"), ctx())->command,
              "user.force");
}

TEST_F(KeymapFixture, WidgetLayerMatchesFocusedAncestorChain) {
    EXPECT_TRUE(km.add_binding(binding(KeymapLayer::Widget, "Ctrl+B", "panel",
                                       "panel.toggle_bold", "code")));
    // "panel" is an ancestor of the focused "editor" (leaf→root chain).
    const KeyBinding* eff = km.effective(parse_key_chord("Ctrl+B"), ctx());
    ASSERT_NE(eff, nullptr);
    EXPECT_EQ(eff->command, "panel.toggle_bold");

    // Unrelated widget scope does not match.
    EXPECT_TRUE(km.add_binding(binding(KeymapLayer::Widget, "Ctrl+B",
                                       "statusbar", "status.toggle", "code")));
    // (same chord+layer, different scope: not a conflict; panel still wins)
    EXPECT_EQ(km.effective(parse_key_chord("Ctrl+B"), ctx())->command,
              "panel.toggle_bold");
}

TEST_F(KeymapFixture, WidgetLayerFirstScopeMatchWinsWithinLayer) {
    // Both scopes sit on the focused editor's ancestor chain; the first
    // registered scope match inside the layer wins (AVUI-CMD-011).
    EXPECT_TRUE(km.add_binding(binding(KeymapLayer::Widget, "Ctrl+B", "panel",
                                       "panel.toggle_bold", "code")));
    EXPECT_TRUE(km.add_binding(binding(KeymapLayer::Widget, "Ctrl+B", "editor",
                                       "editor.bold", "code")));
    const KeyBinding* eff = km.effective(parse_key_chord("Ctrl+B"), ctx());
    ASSERT_NE(eff, nullptr);
    EXPECT_EQ(eff->command, "panel.toggle_bold");
}

TEST_F(KeymapFixture, NonMatchingPredicateNeitherFiresNorShadows) {
    // §5.6.6 phase 1: a higher-layer binding whose context predicate
    // evaluates false leaves the lower-layer binding effective.
    EXPECT_TRUE(km.add_binding(
        binding(KeymapLayer::Application, "Ctrl+Z", "", "app.undo", "app")));
    KeyBinding b =
        binding(KeymapLayer::UserOverride, "Ctrl+Z", "", "user.undo", "user");
    b.when = [](const KeyContext& kc) { return kc.view_id == "modal-run"; };
    EXPECT_TRUE(km.add_binding(std::move(b)));

    const KeyBinding* eff = km.effective(parse_key_chord("Ctrl+Z"), ctx());
    ASSERT_NE(eff, nullptr);
    EXPECT_EQ(eff->command, "app.undo"); // predicate false: no shadowing

    KeyContext modal = ctx();
    modal.view_id = "modal-run";
    eff = km.effective(parse_key_chord("Ctrl+Z"), modal);
    ASSERT_NE(eff, nullptr);
    EXPECT_EQ(eff->command, "user.undo"); // predicate true: shadows now
}

TEST_F(KeymapFixture, SameLayerSameScopeConflictIsAConfigurationError) {
    EXPECT_TRUE(km.add_binding(binding(KeymapLayer::Application, "Ctrl+W", "",
                                       "view.close", "a.toml")));
    EXPECT_FALSE(km.add_binding(binding(KeymapLayer::Application, "Ctrl+W", "",
                                        "app.close_all", "b.toml")));
    ASSERT_EQ(km.conflicts().size(), 1u);
    const KeymapConflict& c = km.conflicts().front();
    EXPECT_EQ(c.chord, "Ctrl+W");
    EXPECT_EQ(c.layer, KeymapLayer::Application);
    EXPECT_EQ(c.first_provenance, "a.toml");
    EXPECT_EQ(c.second_provenance, "b.toml");
    EXPECT_NE(c.message().find("AVUI-CMD-004"), std::string::npos);
    // The first binding stays.
    EXPECT_EQ(km.effective(parse_key_chord("Ctrl+W"), ctx())->command,
              "view.close");
}

TEST_F(KeymapFixture, ProvenExclusivePredicatesCoexistAndTrackedRemovalIsExact) {
    KeyBinding enabled = binding(KeymapLayer::Application, "Ctrl+E", "",
                                 "app.enabled", "enabled.yaml");
    enabled.when = [](const KeyContext&) { return true; };
    enabled.exclusive_dimension = "enablement";
    enabled.exclusive_value = "enabled";
    const auto enabled_id = km.add_binding_tracked(std::move(enabled));
    ASSERT_TRUE(enabled_id.has_value());

    KeyBinding disabled = binding(KeymapLayer::Application, "Ctrl+E", "",
                                  "app.disabled", "disabled.yaml");
    disabled.when = [](const KeyContext&) { return false; };
    disabled.exclusive_dimension = "enablement";
    disabled.exclusive_value = "disabled";
    const auto disabled_id = km.add_binding_tracked(std::move(disabled));
    ASSERT_TRUE(disabled_id.has_value());
    EXPECT_TRUE(km.conflicts().empty());
    ASSERT_NE(km.effective(parse_key_chord("Ctrl+E"), ctx()), nullptr);
    EXPECT_EQ(km.effective(parse_key_chord("Ctrl+E"), ctx())->command,
              "app.enabled");

    EXPECT_TRUE(km.remove_binding(*enabled_id));
    EXPECT_EQ(km.effective(parse_key_chord("Ctrl+E"), ctx()), nullptr);
    EXPECT_TRUE(km.remove_binding(*disabled_id));
    EXPECT_FALSE(km.remove_binding(*disabled_id));
}

TEST_F(KeymapFixture, EmergencyBindingsUnshadowable) {
    // AVUI-EVT-009 [DS:EVT-030]: semantic F-key fallbacks are reserved;
    // Table 10.8 chords remain ordinary rebindable bindings.
    EXPECT_FALSE(Keymap::is_emergency(parse_key_chord("Ctrl+Q")));
    EXPECT_TRUE(Keymap::is_emergency(parse_key_chord("F10")));
    EXPECT_TRUE(Keymap::is_emergency(parse_key_chord("F12")));
    EXPECT_FALSE(Keymap::is_emergency(parse_key_chord("Ctrl+\\")));
    EXPECT_FALSE(Keymap::is_emergency(parse_key_chord("Ctrl+W")));

    EXPECT_FALSE(km.add_binding(binding(KeymapLayer::UserOverride, "F10", "",
                                        "user.remap", "user.toml")));
    EXPECT_FALSE(km.add_binding(binding(KeymapLayer::UserOverride, "F12", "",
                                        "user.remap", "user.toml")));
    EXPECT_TRUE(km.conflicts().empty()); // rejected, not a conflict

    const KeyBinding* eff = km.effective(parse_key_chord("F10"), ctx());
    ASSERT_NE(eff, nullptr);
    EXPECT_EQ(eff->command, "app.quit");
    eff = km.effective(parse_key_chord("F12"), ctx());
    ASSERT_NE(eff, nullptr);
    EXPECT_EQ(eff->command, "app.diagnostics_dump");
}

TEST_F(KeymapFixture, UnboundKeyHasNoEffectiveBinding) {
    EXPECT_EQ(km.effective(parse_key_chord("Ctrl+Alt+F9"), ctx()), nullptr);
}

} // namespace
} // namespace avui::commands::test
