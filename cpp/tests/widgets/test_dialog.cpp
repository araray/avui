// Dialog overlay/focus/confirmation conformance — AVUI-WID-025.
#include <gtest/gtest.h>

#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <avui/focus/focus_manager.hpp>
#include <avui/render/canvas.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/button.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/dialog.hpp>

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
    WidgetConfig value;
    value.id = std::move(id);
    return value;
}

class TallBody final : public Widget {
  public:
    explicit TallBody(std::string id)
        : Widget([&id] {
              WidgetConfig value = config(std::move(id));
              value.type_name = "TallBody";
              value.style_role = "body-content";
              value.focusable = true;
              return value;
          }()) {}

    Size on_measure(layout::LayoutContext&, Size available) override {
        return Size{available.width, std::min<std::int32_t>(available.height,
                                                            20)};
    }

    void on_paint(Painter& painter) const override {
        for (std::int32_t row = 0; row < content_rect().size.height; ++row) {
            painter.write_text(
                Point{content_rect().origin.x, content_rect().origin.y + row},
                "body-" + std::to_string(row), resolved_style());
        }
    }
};

struct DialogFixture : ::testing::Test {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler{clock, queue};
    std::uint64_t sequence = 0;
    EventEmitter emitter{[this] { return ++sequence; }, clock, "dialog-test"};
    commands::CommandRegistry commands{emitter};
    focus::FocusManager focus{emitter};
    events::Router router{emitter, commands};
    DialogConfirmationService confirmations;
    std::vector<Event> widget_events;
    std::vector<std::string> diagnostics;
    std::unique_ptr<WidgetTree> tree;
    Stack* base = nullptr;
    Button* invoker = nullptr;
    Button* fallback = nullptr;
    Dialog* dialog = nullptr;
    Size viewport{60, 16};

    void SetUp() override {
        router.set_focus_manager(&focus);
        router.set_view_id_provider([] { return std::string("main"); });
        WidgetTree::Config tree_config;
        tree_config.queue = &queue;
        tree_config.scheduler = &scheduler;
        tree_config.commands = &commands;
        tree_config.router = &router;
        tree_config.focus = &focus;
        tree_config.confirmations = &confirmations;
        tree_config.emitter = &emitter;
        tree_config.widget_event_sink =
            [this](const Event& event) { widget_events.push_back(event); };
        tree_config.diagnostic_sink = [this](std::string message) {
            diagnostics.push_back(std::move(message));
        };
        tree = std::make_unique<WidgetTree>(std::move(tree_config));
        confirmations.attach(*tree);
    }

    void TearDown() override {
        confirmations.detach();
        tree.reset();
    }

    void arrange_all() {
        layout::LayoutContext context;
        for (const auto& root : tree->roots()) {
            root->measure(context, viewport);
            root->arrange(context, Rect{Point{0, 0}, viewport});
        }
    }

    void drain() {
        for (int pass = 0; pass < 5; ++pass) {
            queue.drain();
        }
        arrange_all();
    }

    Dialog& mount_dialog(std::unique_ptr<Dialog> owner) {
        auto root = std::make_unique<Stack>(config("base"));
        base = root.get();
        auto invoke = std::make_unique<Button>(config("invoke"));
        invoke->set_text("Open");
        invoker = invoke.get();
        root->add_child(std::move(invoke));
        auto other = std::make_unique<Button>(config("fallback"));
        other->set_text("Fallback");
        fallback = other.get();
        root->add_child(std::move(other));
        dialog = owner.get();
        root->add_child(std::move(owner));
        tree->mount_root(std::move(root));
        arrange_all();
        queue.drain();
        focus::ScopeConfig scope;
        scope.id = "main";
        scope.root = base;
        scope.default_target = invoker;
        focus.push_scope(std::move(scope), "test-view");
        EXPECT_TRUE(focus.request_focus(*invoker, "test-invoker"));
        tree->note_frame_committed();
        drain();
        EXPECT_TRUE(dialog->is_open());
        return *dialog;
    }

    Event key(std::string name, bool repeat = false) {
        return emitter.emit("input.key.pressed",
                            {{"key", std::move(name)}, {"repeat", repeat}});
    }

    Event mouse(int x, int y) {
        return emitter.emit("input.mouse.pressed",
                            {{"x", x},
                             {"y", y},
                             {"button", "left"},
                             {"delta_x", 0},
                             {"delta_y", 0},
                             {"capture", false}});
    }

    Event mouse_release(int x, int y) {
        return emitter.emit("input.mouse.released",
                            {{"x", x},
                             {"y", y},
                             {"button", "left"},
                             {"delta_x", 0},
                             {"delta_y", 0},
                             {"capture", false}});
    }

    Canvas paint() {
        Canvas canvas(viewport);
        Painter painter(canvas, Rect{Point{0, 0}, viewport});
        for (const auto& root : tree->roots()) {
            root->paint(painter);
        }
        return canvas;
    }

    std::string row(const Canvas& canvas, std::int32_t y) {
        std::string result;
        for (std::int32_t x = 0; x < canvas.size().width; ++x) {
            result += canvas.cell(Point{x, y}).grapheme;
        }
        return result;
    }
};

TEST_F(DialogFixture, ModalDefaultActionTabsAndRestoresInvoker) {
    ASSERT_TRUE(commands.register_command("app.save", "Save"));
    int saves = 0;
    commands.add_handler(
        "app.save", commands::HandlerTier::Application, "", nullptr,
        [&saves](const commands::CommandContext&) {
            ++saves;
            return commands::CommandResult::completed({{"saved", true}});
        });

    auto owner = std::make_unique<Dialog>(config("editor"));
    owner->set_title("Save changes?");
    owner->set_body("The default action is selected on entry.");
    owner->set_actions(nlohmann::json::array(
        {{{"label", "More"}, {"role", "ordinary"}},
         {{"label", "Cancel"}, {"role", "cancel"}},
         {{"label", "Save"},
          {"command", "app.save"},
          {"role", "default"},
          {"variant", "primary"}}}));
    Dialog& mounted = mount_dialog(std::move(owner));

    ASSERT_EQ(focus.trap_state(), focus::TrapState::TRAPPED);
    ASSERT_NE(focus.focused(), nullptr);
    EXPECT_EQ(focus.focused()->id(),
              "editor/__dialog_overlay/panel/action/2");

    router.dispatch_input(key("Tab"));
    ASSERT_NE(focus.focused(), nullptr);
    EXPECT_EQ(focus.focused()->id(),
              "editor/__dialog_overlay/panel/action/0");
    router.dispatch_input(key("Shift+Tab"));
    ASSERT_NE(focus.focused(), nullptr);
    EXPECT_EQ(focus.focused()->id(),
              "editor/__dialog_overlay/panel/action/2");

    router.dispatch_input(key("Enter"));
    EXPECT_EQ(saves, 1);
    EXPECT_FALSE(mounted.is_open());
    EXPECT_EQ(focus.focused(), invoker);
    EXPECT_EQ(focus.trap_state(), focus::TrapState::UNTRAPPED);
    drain();
    EXPECT_EQ(tree->roots().size(), 1u);

    ASSERT_GE(widget_events.size(), 2u);
    EXPECT_EQ(widget_events.front().type, "dialog.opened");
    EXPECT_EQ(widget_events.back().type, "dialog.closed");
    EXPECT_EQ(widget_events.back().payload["role"], "default");
    EXPECT_EQ(widget_events.back().payload["command"], "app.save");
    EXPECT_TRUE(mounted.persistence_fields().empty());
}

TEST_F(DialogFixture, EscapeUsesCancelActionAndFailedDefaultStaysOpen) {
    ASSERT_TRUE(commands.register_command("app.fail", "Fail"));
    ASSERT_TRUE(commands.register_command("app.cancel", "Cancel"));
    int cancellations = 0;
    commands.add_handler(
        "app.fail", commands::HandlerTier::Application, "", nullptr,
        [](const commands::CommandContext&) {
            return commands::CommandResult::failed("expected failure");
        });
    commands.add_handler(
        "app.cancel", commands::HandlerTier::Application, "", nullptr,
        [&cancellations](const commands::CommandContext&) {
            ++cancellations;
            return commands::CommandResult::completed();
        });
    auto owner = std::make_unique<Dialog>(config("failure"));
    owner->set_actions(nlohmann::json::array(
        {{{"label", "Cancel"},
          {"command", "app.cancel"},
          {"role", "cancel"}},
         {{"label", "Try"},
          {"command", "app.fail"},
          {"role", "default"}}}));
    Dialog& mounted = mount_dialog(std::move(owner));

    router.dispatch_input(key("Enter"));
    EXPECT_TRUE(mounted.is_open());
    EXPECT_FALSE(diagnostics.empty());
    EXPECT_NE(diagnostics.back().find("expected failure"), std::string::npos);

    router.dispatch_input(key("Escape"));
    EXPECT_EQ(cancellations, 1);
    EXPECT_FALSE(mounted.is_open());
    EXPECT_EQ(widget_events.back().payload["role"], "cancel");
}

TEST_F(DialogFixture, PointerActivationUsesTheSameActionCommandPath) {
    ASSERT_TRUE(commands.register_command("app.run", "Run"));
    int runs = 0;
    commands.add_handler(
        "app.run", commands::HandlerTier::Application, "", nullptr,
        [&runs](const commands::CommandContext&) {
            ++runs;
            return commands::CommandResult::completed();
        });
    auto owner = std::make_unique<Dialog>(config("pointer"));
    owner->set_actions(nlohmann::json::array(
        {{{"label", "Run"},
          {"command", "app.run"},
          {"role", "ordinary"}}}));
    Dialog& mounted = mount_dialog(std::move(owner));
    Widget* action =
        tree->find("pointer/__dialog_overlay/panel/action/0");
    ASSERT_NE(action, nullptr);
    ASSERT_FALSE(action->frame_rect().empty());
    const Point point = action->frame_rect().origin;
    router.dispatch_input(mouse(point.x, point.y));
    router.dispatch_input(mouse_release(point.x, point.y));
    EXPECT_EQ(runs, 1);
    EXPECT_FALSE(mounted.is_open());
    EXPECT_EQ(widget_events.back().payload["role"], "ordinary");
}

TEST_F(DialogFixture, OutsideRejectCountsViolationAndDismissPolicyCloses) {
    auto rejected = std::make_unique<Dialog>(config("rejecting"));
    rejected->set_actions(nlohmann::json::array(
        {{{"label", "OK"}, {"role", "default"}}}));
    Dialog& first = mount_dialog(std::move(rejected));
    ASSERT_FALSE(first.panel_rect().contains(Point{0, 0}));
    const std::uint64_t before = focus.trap_violations();
    router.dispatch_input(mouse(0, 0));
    EXPECT_TRUE(first.is_open());
    EXPECT_EQ(focus.trap_violations(), before + 1);
    EXPECT_TRUE(first.dismiss());
    drain();

    auto second_owner = std::make_unique<Dialog>(config("dismissing"));
    second_owner->set_dismiss_policy("dismiss");
    second_owner->set_actions(nlohmann::json::array(
        {{{"label", "OK"}, {"role", "default"}}}));
    // Mount the second dialog under the existing base after the first has
    // closed; its active view scope allows immediate auto-open.
    Dialog* second = second_owner.get();
    tree->mount(*base, std::move(second_owner));
    drain();
    ASSERT_TRUE(second->is_open());
    ASSERT_FALSE(second->panel_rect().contains(Point{0, 0}));
    router.dispatch_input(mouse(0, 0));
    EXPECT_FALSE(second->is_open());
    EXPECT_EQ(widget_events.back().payload["role"], "dismiss");
    EXPECT_EQ(focus.focused(), invoker);
}

TEST_F(DialogFixture, OverlayDismissCommandHonorsLiveDialogPolicy) {
    auto owner = std::make_unique<Dialog>(config("overlay-command"));
    owner->set_actions(nlohmann::json::array(
        {{{"label", "OK"}, {"role", "default"}}}));
    Dialog& mounted = mount_dialog(std::move(owner));
    commands::CommandContext context;
    context.target = &mounted;
    context.view_id = "main";
    context.scope_id = mounted.overlay_root_id();

    const commands::EnablementResult rejected =
        commands.query_enablement("overlay.dismiss", context);
    EXPECT_FALSE(rejected.enabled);
    EXPECT_NE(rejected.reason.find("not dismissible"), std::string::npos);
    EXPECT_TRUE(mounted.is_open());

    mounted.set_dismiss_policy("dismiss");
    drain();
    ASSERT_TRUE(mounted.is_open());
    ASSERT_TRUE(commands.is_enabled("overlay.dismiss", context));
    EXPECT_EQ(commands.invoke("overlay.dismiss", nlohmann::json::object(),
                              context)
                  .status,
              commands::CommandStatus::Completed);
    drain();
    EXPECT_FALSE(mounted.is_open());
    EXPECT_EQ(widget_events.back().payload["role"], "dismiss");
}

TEST_F(DialogFixture, ModelessScopeAndLiveModalPolicyRebuildRemainCoherent) {
    auto owner = std::make_unique<Dialog>(config("modeless"));
    owner->set_modal(false);
    owner->set_dismiss_policy("dismiss");
    owner->set_actions(nlohmann::json::array(
        {{{"label", "Cancel"}, {"role", "cancel"}},
         {{"label", "OK"}, {"role", "default"}}}));
    Dialog& mounted = mount_dialog(std::move(owner));

    EXPECT_EQ(focus.trap_state(), focus::TrapState::UNTRAPPED);
    ASSERT_NE(focus.active_scope(), nullptr);
    EXPECT_EQ(focus.active_scope()->id, mounted.overlay_root_id());
    EXPECT_FALSE(
        mounted.inspect()["accessibility"]["background_inert"].get<bool>());

    mounted.set_modal(true);
    drain();
    EXPECT_TRUE(mounted.is_open());
    EXPECT_EQ(focus.trap_state(), focus::TrapState::TRAPPED);
    mounted.set_modal(false);
    drain();
    EXPECT_TRUE(mounted.is_open());
    EXPECT_EQ(focus.trap_state(), focus::TrapState::UNTRAPPED);
    EXPECT_EQ(std::count_if(widget_events.begin(), widget_events.end(),
                            [](const Event& event) {
                                return event.type == "dialog.opened";
                            }),
              1);

    ASSERT_FALSE(mounted.panel_rect().contains(Point{0, 0}));
    router.dispatch_input(mouse(0, 0));
    EXPECT_FALSE(mounted.is_open());
    EXPECT_EQ(widget_events.back().payload["role"], "dismiss");
    EXPECT_EQ(focus.focused(), invoker);
}

TEST_F(DialogFixture, ResizeReclampsBodyScrollsAndActionRowRemainsVisible) {
    auto owner = std::make_unique<Dialog>(config("small"));
    owner->set_title("Constrained dialog");
    std::string body;
    for (int line = 0; line < 24; ++line) {
        body += "line-" + std::to_string(line) +
                (line == 23 ? std::string() : "\n");
    }
    owner->set_body(body);
    owner->set_actions(nlohmann::json::array(
        {{{"label", "OK"}, {"role", "default"}}}));
    Dialog& mounted = mount_dialog(std::move(owner));

    viewport = Size{24, 6};
    arrange_all();
    EXPECT_LE(mounted.panel_rect().size.width, viewport.width);
    EXPECT_EQ(mounted.panel_rect().size.height, viewport.height);
    EXPECT_EQ(mounted.panel_rect().origin.x,
              (viewport.width - mounted.panel_rect().size.width) / 2);
    EXPECT_EQ(mounted.action_row_rect().bottom(),
              mounted.panel_rect().bottom());
    EXPECT_GT(mounted.body_row_count(),
              static_cast<std::size_t>(mounted.body_viewport_rect().size.height));
    router.dispatch_input(key("End"));
    arrange_all();
    EXPECT_GT(mounted.body_scroll_row(), 0u);
    const Canvas constrained = paint();
    EXPECT_NE(row(constrained, mounted.action_row_rect().origin.y).find("[OK]"),
              std::string::npos);

    viewport = Size{40, 10};
    arrange_all();
    EXPECT_EQ(mounted.panel_rect().origin.x,
              (viewport.width - mounted.panel_rect().size.width) / 2);
    EXPECT_EQ(mounted.panel_rect().origin.y,
              (viewport.height - mounted.panel_rect().size.height) / 2);
    EXPECT_EQ(mounted.action_row_rect().bottom(),
              mounted.panel_rect().bottom());
}

TEST_F(DialogFixture, WidgetBodyIsClippedReparentedAndRestoreFallsBack) {
    auto owner = std::make_unique<Dialog>(config("body-dialog"));
    auto body = std::make_unique<TallBody>("dialog-body-content");
    TallBody* body_ptr = body.get();
    owner->set_body_widget(std::move(body));
    owner->set_actions(nlohmann::json::array(
        {{{"label", "Cancel"}, {"role", "cancel"}}}));
    Dialog& mounted = mount_dialog(std::move(owner));

    ASSERT_NE(body_ptr->parent_widget(), nullptr);
    EXPECT_EQ(body_ptr->parent_widget()->id(),
              "body-dialog/__dialog_overlay/panel/body");
    EXPECT_TRUE(body_ptr->parent_widget()->clips_children());

    ASSERT_NE(tree->unmount("invoke"), nullptr);
    router.dispatch_input(key("Escape"));
    EXPECT_FALSE(mounted.is_open());
    EXPECT_EQ(focus.focused(), fallback);
    drain();
    EXPECT_EQ(body_ptr->parent_widget(), &mounted);
}

TEST_F(DialogFixture, ActionAssignmentIsAtomicAndInspectionIsAccessible) {
    Dialog standalone(config("atomic"));
    standalone.set_title("Atomic");
    standalone.set_actions(nlohmann::json::array(
        {{{"label", "OK"}, {"role", "default"}}}));
    const nlohmann::json before = standalone.actions_json();
    EXPECT_THROW(
        standalone.set_actions(nlohmann::json::array(
            {{{"label", "One"}, {"role", "default"}},
             {{"label", "Two"}, {"role", "default"}}})),
        PropertyError);
    EXPECT_EQ(standalone.actions_json(), before);
    const nlohmann::json inspected = standalone.inspect();
    EXPECT_EQ(inspected["accessibility"]["role"], "dialog");
    EXPECT_EQ(inspected["accessibility"]["name"], "Atomic");
    EXPECT_TRUE(inspected["accessibility"]["modal"].get<bool>());
    EXPECT_TRUE(standalone.persistence_fields().empty());
}

TEST_F(DialogFixture, SaturatedCloseHidesAndReopenOrOwnerUnmountRecovers) {
    auto owner = std::make_unique<Dialog>(config("recover"));
    owner->set_actions(nlohmann::json::array(
        {{{"label", "Cancel"}, {"role", "cancel"}}}));
    Dialog& mounted = mount_dialog(std::move(owner));

    for (std::size_t index = 0; index < lane_capacity(Lane::Internal);
         ++index) {
        Message message;
        message.lane = Lane::Internal;
        message.coalesce_key = "fill-dialog-" + std::to_string(index);
        message.fn = [] {};
        ASSERT_EQ(queue.post(std::move(message)), PostResult::Accepted);
    }
    router.dispatch_input(key("Escape"));
    EXPECT_FALSE(mounted.is_open());
    Widget* stale = tree->find(mounted.overlay_root_id());
    ASSERT_NE(stale, nullptr);
    EXPECT_EQ(stale->visibility(), Visibility::HIDDEN);
    EXPECT_FALSE(diagnostics.empty());

    while (queue.total_depth() != 0) {
        queue.drain();
    }
    ASSERT_TRUE(mounted.open());
    arrange_all();
    EXPECT_TRUE(mounted.is_open());
    EXPECT_EQ(tree->find(mounted.overlay_root_id())->visibility(),
              Visibility::VISIBLE);

    std::unique_ptr<Widget> removed = tree->unmount("recover");
    ASSERT_NE(removed, nullptr);
    EXPECT_EQ(tree->find("recover/__dialog_overlay"), nullptr);
    EXPECT_EQ(focus.focused(), invoker);
}

TEST_F(DialogFixture, RealButtonConfirmationCancelsThenAccepts) {
    ASSERT_TRUE(commands.register_command("app.remove", "Remove"));
    int removals = 0;
    commands.add_handler(
        "app.remove", commands::HandlerTier::Application, "", nullptr,
        [&removals](const commands::CommandContext&) {
            ++removals;
            return commands::CommandResult::completed();
        });

    auto button = std::make_unique<Button>(config("remove"));
    Button* mounted = button.get();
    button->set_text("Remove");
    button->set_command("app.remove");
    button->set_confirm("Really remove it?");
    tree->mount_root(std::move(button));
    arrange_all();
    queue.drain();
    focus.push_scope(focus::ScopeConfig{"main", mounted, mounted});
    ASSERT_TRUE(focus.request_focus(*mounted, "test"));

    router.dispatch_input(key("Enter"));
    EXPECT_TRUE(mounted->busy());
    drain();
    auto* confirmation = dynamic_cast<Dialog*>(
        tree->find("remove/__confirmation_dialog"));
    ASSERT_NE(confirmation, nullptr);
    ASSERT_TRUE(confirmation->is_open());
    router.dispatch_input(key("Escape"));
    drain();
    EXPECT_EQ(removals, 0);
    EXPECT_FALSE(mounted->busy());
    EXPECT_EQ(confirmations.pending_count(), 0u);

    router.dispatch_input(key("Enter"));
    drain();
    confirmation = dynamic_cast<Dialog*>(
        tree->find("remove/__confirmation_dialog"));
    ASSERT_NE(confirmation, nullptr);
    ASSERT_TRUE(confirmation->is_open());
    router.dispatch_input(key("Enter"));
    drain();
    EXPECT_EQ(removals, 1);
    EXPECT_FALSE(mounted->busy());
    EXPECT_EQ(confirmations.pending_count(), 0u);
}

TEST_F(DialogFixture, UnmountingConfirmingButtonCancelsWithoutCommandSideEffect) {
    ASSERT_TRUE(commands.register_command("app.erase", "Erase"));
    int erases = 0;
    commands.add_handler(
        "app.erase", commands::HandlerTier::Application, "", nullptr,
        [&erases](const commands::CommandContext&) {
            ++erases;
            return commands::CommandResult::completed();
        });
    auto button = std::make_unique<Button>(config("erase"));
    Button* mounted = button.get();
    button->set_text("Erase");
    button->set_command("app.erase");
    button->set_confirm("Erase everything?");
    tree->mount_root(std::move(button));
    arrange_all();
    queue.drain();
    focus.push_scope(focus::ScopeConfig{"main", mounted, mounted});
    ASSERT_TRUE(focus.request_focus(*mounted, "test"));
    router.dispatch_input(key("Enter"));
    drain();
    ASSERT_EQ(confirmations.pending_count(), 1u);
    ASSERT_NE(tree->find("erase/__confirmation_dialog"), nullptr);

    std::unique_ptr<Widget> removed = tree->unmount("erase");
    ASSERT_NE(removed, nullptr);
    queue.drain();
    EXPECT_EQ(confirmations.pending_count(), 0u);
    EXPECT_EQ(tree->find("erase/__confirmation_dialog"), nullptr);
    EXPECT_EQ(erases, 0);
}

} // namespace
} // namespace avui::widgets::test
