// Golden E2E for the spinner-backed LOADING surfaces (AVUI-OBS-022,
// AVUI-OBS-023, AVUI-OBS-024, WID-056): one busy StatusBar field,
// one container `loading` overlay over a live child, and one animated
// LOADING DataWidget placeholder — all
// three composition sites advancing the shared `dots` catalog frames on the
// same virtual-clock ticks, then pinned statically by the reduced-motion
// preference. Cross-runtime parity with the Python golden
// tests/golden/display-lists/r5_loading_spinners.jsonl (AVUI-TEST-035).
#include <gtest/gtest.h>

#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <avui/commands/commands.hpp>
#include <avui/data/transforms.hpp>
#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/layout/engine.hpp>
#include <avui/style/engine.hpp>
#include <avui/style/theme.hpp>
#include <avui/tags/index.hpp>
#include <avui/widget/presentation.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/status_surfaces.hpp>
#include <avui/widgets/text_view.hpp>

#include "golden_harness.hpp"

namespace avui::golden {
namespace {

backend::CapabilityProfile loading_caps() {
    backend::CapabilityProfile profile;
    profile.color.level = ColorLevel::TrueColor;
    profile.unicode.utf8 = true;
    return profile;
}

WidgetConfig widget_config(std::string id) {
    WidgetConfig value;
    value.id = std::move(id);
    return value;
}

TEST(GoldenR5Loading, BusyDisplayStreamAdvancesThenPinsUnderReducedMotion) {
    Harness harness({48, 8});

    tags::TagIndex tag_index;
    style::Theme theme;
    theme.name = "r5-loading-golden";
    theme.version = "1.0.0";
    theme.defaults.fg =
        style::ColorRef{Color::rgb(210, 220, 230), std::nullopt};
    style::ThemeCompileResult compiled = style::compile_theme(theme, nullptr);
    ASSERT_TRUE(compiled.ok());
    style::StyleEngine styles(std::move(*compiled.theme), loading_caps());
    layout::LayoutEngine layout{layout::LayoutEngine::Config{4, std::nullopt}};
    commands::CommandRegistry commands{harness.emitter()};
    focus::FocusManager focus{harness.emitter()};
    events::Router router{harness.emitter(), commands};
    router.set_focus_manager(&focus);

    WidgetTree::Config tree_config;
    std::shared_ptr<data::TransformRegistry> transforms =
        data::TransformRegistry::with_builtins();
    tree_config.queue = &harness.app().queue();
    tree_config.scheduler = &harness.app().scheduler();
    tree_config.commands = &commands;
    tree_config.router = &router;
    tree_config.focus = &focus;
    tree_config.tag_index = &tag_index;
    tree_config.style_engine = &styles;
    tree_config.pipeline = &harness.pipeline();
    tree_config.emitter = &harness.emitter();
    tree_config.transforms = transforms.get();
    tree_config.address_prefix = "avui://app/golden/view/main/widget/";
    WidgetTree tree(std::move(tree_config));

    auto panel_owner = std::make_unique<widgets::Stack>(
        widget_config("panel"), layout::Axis::Vertical);
    auto* panel = panel_owner.get();
    panel->set_track(0, layout::Length::cells(1));
    panel->set_track(1, layout::Length::cells(3));
    panel->set_track(2, layout::Length::cells(1));

    auto status_owner =
        std::make_unique<widgets::StatusBar>(widget_config("status"));
    auto* status = status_owner.get();
    status->set_fields(nlohmann::json::array(
        {{{"id", "busy"},
          {"text", "Sync"},
          {"state", "loading"},
          {"width", 16}}}));
    ASSERT_TRUE(status->set_animated_loading(true));
    panel->add_child(std::move(status_owner));

    auto box_owner = std::make_unique<widgets::Stack>(widget_config("busy-box"));
    auto* box = box_owner.get();
    ASSERT_TRUE(box->set_loading(true));
    auto content_owner =
        std::make_unique<widgets::Label>(widget_config("content"));
    content_owner->set_text("Ready");
    box->add_child(std::move(content_owner));
    panel->add_child(std::move(box_owner));

    auto notes_owner =
        std::make_unique<widgets::TextView>(widget_config("notes"));
    auto* notes = notes_owner.get();
    ASSERT_TRUE(notes->set_animated_loading(true));
    notes->set_presentation_state(PresentationState::Loading);
    panel->add_child(std::move(notes_owner));

    Widget& root = tree.mount_root(std::move(panel_owner));
    harness.pipeline().set_style_engine(&styles);
    harness.pipeline().set_layout_root(&root, &layout);
    harness.app().drain(128);

    // Frame 1: the initial commit at phase 0.
    ASSERT_TRUE(harness.render());
    tree.note_frame_committed();
    harness.app().drain(128);

    // Frames 2-4: one spinner tick each; frame 5: reduced-motion static.
    const std::vector<std::pair<std::int64_t, bool>> steps = {
        {100, false}, {100, false}, {100, false}, {34, true}};
    for (const auto& [advance, reduce] : steps) {
        if (reduce) {
            harness.app().scheduler().set_reduced_motion(true);
        }
        harness.advance_ms(advance);
        harness.app().drain(128);
        ASSERT_TRUE(harness.render());
        tree.note_frame_committed();
        harness.app().drain(128);
    }

    harness.expect_golden("r5_loading_spinners");
}

} // namespace
} // namespace avui::golden
