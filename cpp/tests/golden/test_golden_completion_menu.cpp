// Golden E2E for the completion menu (AVUI-WID-060/061): mount the menu
// on a fully wired widget tree (queue, scheduler, commands, router, focus and
// the shared completion service), source a 16-candidate result through the
// captured provider sink, and pin the closed → open → scrolled → accepted
// display-list stream.
#include <gtest/gtest.h>

#include <cstdio>
#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <avui/commands/commands.hpp>
#include <avui/data/transforms.hpp>
#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/input/completion.hpp>
#include <avui/layout/engine.hpp>
#include <avui/style/engine.hpp>
#include <avui/style/theme.hpp>
#include <avui/tags/index.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/completion_menu.hpp>

#include "golden_harness.hpp"

namespace avui::golden {
namespace {

using input::CompletionCandidate;
using input::CompletionRequest;
using input::CompletionResult;
using Sink = input::CompletionRegistry::Sink;
using Cancel = input::CompletionRegistry::Cancel;

backend::CapabilityProfile completion_caps() {
    backend::CapabilityProfile profile;
    profile.color.level = ColorLevel::TrueColor;
    profile.unicode.utf8 = true;
    return profile;
}

// Adapter that captures (request, sink) for later scripted delivery.
struct Capture {
    std::vector<std::pair<CompletionRequest, Sink>> calls;

    Cancel operator()(const CompletionRequest& request, Sink sink) {
        calls.emplace_back(request, std::move(sink));
        return {};
    }
};

std::vector<CompletionCandidate> sixteen_items() {
    std::vector<CompletionCandidate> candidates;
    for (int index = 0; index < 16; ++index) {
        char label[16];
        std::snprintf(label, sizeof(label), "item-%02d", index);
        candidates.emplace_back(label);
    }
    return candidates;
}

TEST(GoldenCompletionMenu, OpenScrollAndAcceptReachHeadlessDisplayList) {
    Harness harness({48, 14});

    // Referenced services must outlive the tree (declared before it).
    input::CompletionService service;
    Capture capture;
    std::string adapter_error;
    ASSERT_TRUE(service.registry().add(
        input::CompletionRegistry::Registration{
            "golden.capture", "golden.provider",
            [&capture](const CompletionRequest& request, Sink sink) {
                return capture(request, std::move(sink));
            }},
        &adapter_error))
        << adapter_error;

    tags::TagIndex tag_index;
    style::Theme theme;
    theme.name = "completion-menu-golden";
    theme.version = "1.0.0";
    theme.defaults.fg =
        style::ColorRef{Color::rgb(210, 220, 230), std::nullopt};
    tags::TypeRegistry types;
    for (const std::string type : {"View", "Menu", "ChoicePopupLayer",
                                  "ChoicePopupPanel"}) {
        types.register_type(type);
    }
    style::ThemeCompileResult compiled = style::compile_theme(theme, &types);
    ASSERT_TRUE(compiled.ok());
    style::StyleEngine styles(std::move(*compiled.theme), completion_caps());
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
    tree_config.completion_service = &service;
    WidgetTree tree(std::move(tree_config));

    WidgetConfig menu_widget_config;
    menu_widget_config.id = "completion-menu";
    widgets::CompletionMenuConfig menu_config;
    menu_config.completion_adapter = "golden.capture";
    auto menu_owner = std::make_unique<widgets::CompletionMenu>(
        std::move(menu_widget_config), menu_config);
    auto* menu = menu_owner.get();

    Widget& root = tree.mount_root(std::move(menu_owner));
    harness.pipeline().set_style_engine(&styles);
    harness.pipeline().set_layout_root(&root, &layout);
    harness.app().drain(128);

    // Frame 1: the closed menu.
    ASSERT_TRUE(harness.render());
    tree.note_frame_committed();
    harness.app().drain(128);

    // Source one budgeted request and deliver 16 candidates through the
    // captured provider sink; the popup reopens bounded to 12 rows.
    ASSERT_TRUE(menu->request_completion("item"));
    ASSERT_EQ(capture.calls.size(), 1u);
    capture.calls.back().second(
        CompletionResult::success(sixteen_items()));
    harness.app().drain(128);
    harness.app().drain(128);

    // Frame 2: popup open, rows 0-11 visible.
    harness.advance_ms(34);
    ASSERT_TRUE(harness.render());
    tree.note_frame_committed();
    harness.app().drain(128);

    // Frame 3: 15 cursor moves scroll the bounded window to the tail.
    for (int step = 0; step < 15; ++step) {
        ASSERT_TRUE(menu->move_cursor(1));
    }
    harness.advance_ms(34);
    ASSERT_TRUE(harness.render());
    tree.note_frame_committed();
    harness.app().drain(128);

    // Frame 4: the accepted item dismisses the popup again.
    ASSERT_TRUE(menu->choose_cursor());
    harness.advance_ms(34);
    ASSERT_TRUE(harness.render());
    tree.note_frame_committed();
    harness.app().drain(128);

    harness.expect_golden("completion_menu");
}

} // namespace
} // namespace avui::golden
