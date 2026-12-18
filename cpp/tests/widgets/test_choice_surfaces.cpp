// Select/Menu/CommandPalette overlay and command conformance —
// AVUI-WID-024, AVUI-WID-036.
#include <gtest/gtest.h>

#include <algorithm>
#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <avui/focus/focus_manager.hpp>
#include <avui/render/canvas.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/choice_surfaces.hpp>
#include <avui/widgets/operations_palette.hpp>

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
    WidgetConfig value;
    value.id = std::move(id);
    return value;
}

nlohmann::json item(std::string id, std::string label,
                    std::string command = {}) {
    nlohmann::json value = {{"id", std::move(id)},
                            {"label", std::move(label)}};
    if (!command.empty()) {
        value["command"] = std::move(command);
    }
    return value;
}

std::vector<std::string> canvas_rows(const Canvas& canvas) {
    std::vector<std::string> rows;
    for (std::int32_t y = 0; y < canvas.size().height; ++y) {
        std::string row;
        for (std::int32_t x = 0; x < canvas.size().width; ++x) {
            row += canvas.cell(Point{x, y}).grapheme;
        }
        rows.push_back(std::move(row));
    }
    return rows;
}

struct ChoiceFixture : ::testing::Test {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler{clock, queue};
    std::uint64_t seq = 0;
    EventEmitter emitter{[this] { return ++seq; }, clock, "choice-test"};
    commands::CommandRegistry commands{emitter};
    focus::FocusManager focus{emitter};
    events::Router router{emitter, commands};
    std::vector<Event> widget_events;
    std::vector<std::string> diagnostics;
    // Referenced models must outlive their mounted consumers.  Keep them in
    // the fixture so WidgetTree (declared later) tears the widgets down first.
    std::vector<std::unique_ptr<data::KeyedListModel>> models;
    std::unique_ptr<WidgetTree> tree;
    ChoiceSurface* surface = nullptr;
    Size viewport{48, 14};

    void SetUp() override {
        router.set_focus_manager(&focus);
        WidgetTree::Config tree_config;
        tree_config.queue = &queue;
        tree_config.scheduler = &scheduler;
        tree_config.commands = &commands;
        tree_config.router = &router;
        tree_config.focus = &focus;
        tree_config.emitter = &emitter;
        tree_config.widget_event_sink =
            [this](const Event& event) { widget_events.push_back(event); };
        tree_config.diagnostic_sink = [this](std::string message) {
            diagnostics.push_back(std::move(message));
        };
        tree = std::make_unique<WidgetTree>(std::move(tree_config));
    }

    template <typename T>
    T& mount(std::unique_ptr<T> owner) {
        T* mounted = owner.get();
        surface = mounted;
        tree->mount_root(std::move(owner));
        layout::LayoutContext context;
        mounted->measure(context, Size{20, 1});
        mounted->arrange(context, Rect{1, 1, 20, 1});
        queue.drain();
        focus.push_scope(focus::ScopeConfig{"main", mounted});
        EXPECT_TRUE(focus.request_focus(*mounted, "test"));
        return *mounted;
    }

    data::KeyedListModel& keyed_model(
        std::string name, std::vector<nlohmann::json> records) {
        auto model =
            std::make_unique<data::KeyedListModel>(std::move(name), "id");
        model->replace_all(std::move(records));
        data::KeyedListModel& result = *model;
        models.push_back(std::move(model));
        return result;
    }

    void drain_and_arrange() {
        queue.drain();
        queue.drain();
        layout::LayoutContext context;
        for (const auto& root : tree->roots()) {
            if (root.get() == surface) {
                continue;
            }
            root->measure(context, viewport);
            root->arrange(context, Rect{Point{0, 0}, viewport});
        }
    }

    Canvas paint_composed() {
        Canvas canvas(viewport);
        Painter painter(canvas, Rect{Point{0, 0}, viewport});
        for (const auto& root : tree->roots()) {
            root->paint(painter);
        }
        return canvas;
    }

    Event key(std::string name, bool repeat = false) {
        return emitter.emit("input.key.pressed",
                            {{"key", std::move(name)}, {"repeat", repeat}});
    }

    Event text(std::string value) {
        return emitter.emit("input.text", {{"text", std::move(value)}});
    }

    Event mouse(std::string type, int x, int y) {
        return emitter.emit(std::move(type),
                            {{"x", x},
                             {"y", y},
                             {"button", "left"},
                             {"delta_x", 0},
                             {"delta_y", 0},
                             {"capture", false}});
    }

    void open_with_keyboard() {
        router.dispatch_input(key("Enter"));
        EXPECT_FALSE(surface->popup_open()); // mutation waits for boundary
        drain_and_arrange();
        ASSERT_TRUE(surface->popup_open());
        ASSERT_EQ(tree->roots().size(), 2u);
        ASSERT_EQ(focus.trap_state(), focus::TrapState::TRAPPED);
    }
};

TEST_F(ChoiceFixture, SelectFiltersChoosesAndRestoresInvokerFocus) {
    data::KeyedListModel& model = keyed_model(
        "choices", {item("alpha", "Alpha"), item("beta", "Beta")});
    auto owner = std::make_unique<Select>(config("choice"), model);
    owner->set_placeholder("Pick one");
    Select& select = mount(std::move(owner));

    open_with_keyboard();
    router.dispatch_input(text("be"));
    EXPECT_EQ(select.filter(), "be");
    ASSERT_TRUE(select.cursor_key().has_value());
    EXPECT_EQ(*select.cursor_key(), "beta");
    EXPECT_EQ(select.visible_item_count(), 1u);

    router.dispatch_input(key("Enter"));
    EXPECT_FALSE(select.popup_open());
    ASSERT_TRUE(select.selected_key().has_value());
    EXPECT_EQ(*select.selected_key(), "beta");
    ASSERT_EQ(widget_events.size(), 1u);
    EXPECT_EQ(widget_events[0].type, "select.chosen");
    EXPECT_EQ(widget_events[0].payload["key"], "beta");
    EXPECT_TRUE(widget_events[0].payload["command"].is_null());
    EXPECT_EQ(focus.focused(), &select);
    drain_and_arrange();
    EXPECT_EQ(tree->roots().size(), 1u);

    const auto rows = canvas_rows(paint_composed());
    EXPECT_EQ(rows[1].substr(1, 8), "Beta v  ");
    EXPECT_TRUE(select.persistence_fields().empty());
}

TEST_F(ChoiceFixture, SaturatedCloseQueueLeavesHiddenOverlayAndReopenRecovers) {
    data::KeyedListModel& model =
        keyed_model("choices", {item("alpha", "Alpha")});
    Select& select =
        mount(std::make_unique<Select>(config("choice"), model));
    open_with_keyboard();

    for (std::size_t index = 0; index < lane_capacity(Lane::Internal);
         ++index) {
        Message message;
        message.lane = Lane::Internal;
        message.coalesce_key = "fill-" + std::to_string(index);
        message.fn = [] {};
        ASSERT_EQ(queue.post(std::move(message)), PostResult::Accepted);
    }

    router.dispatch_input(key("Esc"));
    EXPECT_FALSE(select.popup_open());
    ASSERT_EQ(tree->roots().size(), 2u);
    EXPECT_EQ(tree->roots()[1]->visibility(), Visibility::HIDDEN);
    ASSERT_FALSE(diagnostics.empty());
    EXPECT_NE(diagnostics.back().find("next open or owner unmount"),
              std::string::npos);

    while (queue.depth(Lane::Internal) != 0) {
        queue.drain();
    }
    router.dispatch_input(key("Enter"));
    drain_and_arrange();
    EXPECT_TRUE(select.popup_open());
    EXPECT_EQ(tree->roots().size(), 2u);
    EXPECT_EQ(tree->roots()[1]->visibility(), Visibility::VISIBLE);
}

TEST_F(ChoiceFixture, MenuDisplaysPredicateDisablementWithoutExecuting) {
    ASSERT_TRUE(commands.register_command("app.blocked", "Blocked"));
    ASSERT_TRUE(commands.register_command("app.ready", "Ready"));
    int predicate_calls = 0;
    int blocked_calls = 0;
    int ready_calls = 0;
    commands.add_handler(
        "app.blocked", commands::HandlerTier::Application, "",
        [&](const commands::CommandContext&) {
            ++predicate_calls;
            return false;
        },
        [&](const commands::CommandContext&) {
            ++blocked_calls;
            return commands::CommandResult::completed();
        },
        [](const commands::CommandContext&) {
            return "needs a session";
        });
    commands.add_handler(
        "app.ready", commands::HandlerTier::ViewScope, "main", nullptr,
        [&](const commands::CommandContext&) {
            ++ready_calls;
            return commands::CommandResult::completed();
        });

    data::KeyedListModel& model = keyed_model(
        "actions", {item("blocked", "Blocked action", "app.blocked"),
                    item("divider", "divider"),
                    item("ready", "Ready action", "app.ready")});
    auto owner = std::make_unique<Menu>(config("actions"), model);
    ASSERT_TRUE(owner->set_separators({"divider"}));
    owner->set_placeholder("Actions");
    Menu& menu = mount(std::move(owner));

    open_with_keyboard();
    const auto rows = canvas_rows(paint_composed());
    EXPECT_NE(rows[2].find("needs a session"), std::string::npos);
    EXPECT_NE(rows[3].find("----------"), std::string::npos);
    EXPECT_GT(predicate_calls, 0);
    EXPECT_EQ(blocked_calls, 0);
    ASSERT_TRUE(menu.cursor_key().has_value());
    EXPECT_EQ(*menu.cursor_key(), "ready");

    router.dispatch_input(key("Enter"));
    EXPECT_EQ(ready_calls, 1);
    EXPECT_EQ(blocked_calls, 0);
    ASSERT_EQ(widget_events.size(), 1u);
    EXPECT_EQ(widget_events[0].type, "menu.invoked");
    EXPECT_EQ(widget_events[0].payload["command"], "app.ready");
}

TEST_F(ChoiceFixture, NestedMenuUsesKeyboardHoverAndOutsideDismissal) {
    data::KeyedListModel& model =
        keyed_model("menus", {item("file", "File"), item("help", "Help")});
    auto owner = std::make_unique<Menu>(config("main-menu"), model);
    std::string error;
    nlohmann::json definitions = nlohmann::json::array();
    nlohmann::json file_items = nlohmann::json::array();
    file_items.push_back(item("open", "Open"));
    file_items.push_back(item("recent", "Recent"));
    definitions.push_back({{"parent", "file"},
                           {"items", std::move(file_items)}});
    nlohmann::json recent_items = nlohmann::json::array();
    recent_items.push_back(item("project", "Project"));
    definitions.push_back({{"parent", "recent"},
                           {"items", std::move(recent_items)}});
    ASSERT_TRUE(owner->set_submenus(std::move(definitions), &error))
        << error;
    Menu& menu = mount(std::move(owner));

    open_with_keyboard();
    router.dispatch_input(key("Right"));
    EXPECT_EQ(menu.submenu_depth(), 1u);
    EXPECT_EQ(*menu.cursor_key(), "open");
    router.dispatch_input(key("Down"));
    EXPECT_EQ(*menu.cursor_key(), "recent");
    router.dispatch_input(key("Right"));
    EXPECT_EQ(menu.submenu_depth(), 2u);
    EXPECT_EQ(*menu.cursor_key(), "project");
    drain_and_arrange();
    const auto rows = canvas_rows(paint_composed());
    EXPECT_NE(rows[2].find("File >"), std::string::npos);
    EXPECT_NE(rows[2].find("Project"), std::string::npos);

    router.dispatch_input(key("Left"));
    EXPECT_EQ(menu.submenu_depth(), 1u);
    router.dispatch_input(key("Esc"));
    EXPECT_EQ(menu.submenu_depth(), 0u); // submenu Escape closes one level

    // Hovering the root submenu item opens it through the same panel.
    drain_and_arrange();
    Widget* panel = tree->find(menu.popup_root_id() + "/panel");
    ASSERT_NE(panel, nullptr);
    router.dispatch_input(mouse("input.mouse.moved",
                                panel->content_rect().origin.x,
                                panel->content_rect().origin.y));
    EXPECT_EQ(menu.submenu_depth(), 1u);

    // The layer covers the viewport, but the focus scope is rooted at the
    // panel; a physical press elsewhere therefore takes the dismiss policy.
    router.dispatch_input(mouse("input.mouse.pressed", 47, 13));
    EXPECT_FALSE(menu.popup_open());
    EXPECT_EQ(focus.trap_state(), focus::TrapState::UNTRAPPED);
    drain_and_arrange();
    EXPECT_EQ(tree->roots().size(), 1u);
}

TEST_F(ChoiceFixture, PaletteInvokesCommandAndOwnerBoundOverlayCannotLeak) {
    ASSERT_TRUE(commands.register_command("app.run", "Run"));
    int calls = 0;
    commands.add_handler(
        "app.run", commands::HandlerTier::Application, "", nullptr,
        [&](const commands::CommandContext&) {
            ++calls;
            return commands::CommandResult::completed();
        });
    data::KeyedListModel& model =
        keyed_model("commands", {item("run", "Run command", "app.run")});
    auto owner = std::make_unique<CommandPalette>(config("palette"), model);
    CommandPalette& palette = mount(std::move(owner));

    open_with_keyboard();
    EXPECT_EQ(palette.inspect()["accessibility"]["role"], "dialog");
    EXPECT_EQ(palette.inspect()["accessibility"]["outside_press"],
              "dismiss");
    router.dispatch_input(key("Enter"));
    EXPECT_EQ(calls, 1);
    ASSERT_EQ(widget_events.size(), 1u);
    EXPECT_EQ(widget_events[0].type, "palette.invoked");
    drain_and_arrange();

    ASSERT_TRUE(palette.open_popup());
    drain_and_arrange();
    ASSERT_EQ(tree->roots().size(), 2u);
    std::unique_ptr<Widget> removed = tree->unmount("palette");
    EXPECT_NE(removed, nullptr);
    EXPECT_EQ(tree->roots().size(), 0u); // owner removed its dependent popup
    EXPECT_EQ(focus.trap_state(), focus::TrapState::UNTRAPPED);
}

TEST_F(ChoiceFixture,
       PaletteValidatesInteractiveTypedArgumentsAndRedactsSensitiveInput) {
    ASSERT_TRUE(commands.register_command(
        "app.run", "Run",
        {commands::ArgField{"count", commands::ArgKind::Integer, true},
         commands::ArgField{"verbose", commands::ArgKind::Boolean, false},
         commands::ArgField{"token", commands::ArgKind::String, false, true}}));
    nlohmann::json received;
    commands.add_handler("app.run", commands::HandlerTier::Application, "",
                         nullptr, [&](const commands::CommandContext& context) {
                             received = context.args;
                             return commands::CommandResult::completed();
                         });
    nlohmann::json record = item("run", "Run command", "app.run");
    record["command_args"] = nlohmann::json::object();
    record["argument_schema"] = nlohmann::json::array({{{"name", "count"},
                                                        {"kind", "integer"},
                                                        {"required", true},
                                                        {"sensitive", false}},
                                                       {{"name", "verbose"},
                                                        {"kind", "boolean"},
                                                        {"required", false},
                                                        {"sensitive", false}},
                                                       {{"name", "token"},
                                                        {"kind", "string"},
                                                        {"required", false},
                                                        {"sensitive", true}}});
    data::KeyedListModel& model = keyed_model("typed-commands", {record});
    auto owner = std::make_unique<CommandPalette>(config("typed"), model);
    CommandPalette& palette = mount(std::move(owner));
    std::vector<Event> journal;
    router.set_journal([&](const Event& event) { journal.push_back(event); });

    open_with_keyboard();
    router.dispatch_input(key("Enter"));
    EXPECT_TRUE(palette.argument_entry_open());
    EXPECT_TRUE(received.is_null());
    EXPECT_FALSE(palette.submit_arguments());
    EXPECT_NE(palette.argument_error().find("required"), std::string::npos);

    router.dispatch_input(text("oops"));
    EXPECT_FALSE(palette.submit_arguments());
    EXPECT_NE(palette.argument_error().find("integer"), std::string::npos);
    EXPECT_TRUE(palette.set_argument_value("count", "3"));
    router.dispatch_input(key("Tab"));
    router.dispatch_input(key("Space"));
    router.dispatch_input(key("Tab"));
    router.dispatch_input(text("secret-value"));
    ASSERT_FALSE(journal.empty());
    EXPECT_EQ(journal.back().payload.at("text"), "[REDACTED]");

    const nlohmann::json inspected = palette.inspect();
    EXPECT_EQ(inspected["choice"]["argument_entry"]["fields"][2]["value"],
              "[REDACTED]");
    EXPECT_EQ(inspected.dump().find("secret-value"), std::string::npos);
    drain_and_arrange();
    const std::vector<std::string> rows = canvas_rows(paint_composed());
    EXPECT_TRUE(
        std::any_of(rows.begin(), rows.end(), [](const std::string& row) {
            return row.find("[REDACTED]") != std::string::npos;
        }));

    router.dispatch_input(key("Enter"));
    EXPECT_FALSE(palette.popup_open());
    EXPECT_FALSE(palette.argument_entry_open());
    EXPECT_EQ(received, nlohmann::json({{"count", 3},
                                        {"verbose", true},
                                        {"token", "secret-value"}}));
}

TEST_F(ChoiceFixture, BoundOperationsPaletteRefreshesRecentStateBeforeOpen) {
    ASSERT_TRUE(commands.register_command("app.run", "Run", {},
                                        commands::CommandExposure::safe()));
    commands.add_handler("app.run", commands::HandlerTier::Application, "",
                         nullptr, [](const commands::CommandContext&) {
                             return commands::CommandResult::completed();
                         });
    auto owner = std::make_unique<CommandPalette>(config("operations"));
    CommandPalette& palette = mount(std::move(owner));
    OperationsPaletteCatalog catalog(commands, nullptr, tree.get());
    OperationsPaletteBinding binding(catalog, palette, [&] {
        commands::CommandContext context;
        context.target = &palette;
        context.scope_id = "main";
        context.view_id = "main";
        return context;
    });

    EXPECT_EQ(commands.invoke("app.run", nlohmann::json::object(), {}).status,
              commands::CommandStatus::Completed);
    open_with_keyboard();
    bool found_recent = false;
    for (std::size_t index = 0; index < palette.model().size(); ++index) {
        const nlohmann::json& row = palette.model().at(index);
        if (row.value("id", "") == "command:app.run") {
            found_recent = row.value("recent", false);
        }
    }
    EXPECT_TRUE(found_recent);
}

TEST_F(ChoiceFixture, OverlayDismissCommandClosesActivePopup) {
    data::KeyedListModel& model = keyed_model(
        "overlay-command", {item("one", "One"), item("two", "Two")});
    auto owner = std::make_unique<Select>(config("overlay-select"), model);
    Select& select = mount(std::move(owner));
    open_with_keyboard();

    commands::CommandContext context;
    context.target = &select;
    context.scope_id = select.popup_root_id();
    ASSERT_TRUE(commands.is_enabled("overlay.dismiss", context));
    EXPECT_EQ(commands.invoke("overlay.dismiss", nlohmann::json::object(),
                              context)
                  .status,
              commands::CommandStatus::Completed);
    EXPECT_FALSE(select.popup_open());
    EXPECT_EQ(focus.active_scope()->id, "main");
    EXPECT_FALSE(commands.is_enabled("overlay.dismiss", context));
}

TEST_F(ChoiceFixture, PaletteModelRefreshMayRemoveItselfDuringDelivery) {
    auto owner = std::make_unique<CommandPalette>(config("self-refresh"));
    CommandPalette& palette = mount(std::move(owner));
    std::size_t calls = 0;
    auto lifetime = std::make_shared<int>(1);
    const std::weak_ptr<int> weak_lifetime = lifetime;
    palette.set_model_refresh(
        [&palette, &calls, held = lifetime, weak_lifetime] {
            ++calls;
            palette.set_model_refresh({});
            EXPECT_FALSE(weak_lifetime.expired());
            EXPECT_EQ(*held, 1);
        });
    lifetime.reset();

    EXPECT_TRUE(palette.open_popup());
    EXPECT_EQ(calls, 1u);
    EXPECT_TRUE(weak_lifetime.expired());
}

TEST(ChoiceSurfaces, SubmenuValidationIsAtomicAndBounded) {
    data::KeyedListModel model("menu", "id");
    model.replace_all({item("root", "Root")});
    Menu menu(config("guarded"), model);
    std::string error;
    nlohmann::json missing = nlohmann::json::array();
    nlohmann::json missing_items = nlohmann::json::array();
    missing_items.push_back(item("child", "Child"));
    missing.push_back({{"parent", "missing"},
                       {"items", std::move(missing_items)}});
    EXPECT_FALSE(menu.set_submenus(std::move(missing), &error));
    EXPECT_NE(error.find("not reachable"), std::string::npos);
    EXPECT_TRUE(menu.submenus().empty());

    nlohmann::json too_many = nlohmann::json::array();
    nlohmann::json children = nlohmann::json::array();
    for (std::size_t index = 0; index < 4097; ++index) {
        children.push_back(item("item-" + std::to_string(index), "Item"));
    }
    too_many.push_back({{"parent", "root"}, {"items", std::move(children)}});
    EXPECT_FALSE(menu.set_submenus(std::move(too_many), &error));
    EXPECT_NE(error.find("exceeds 4096"), std::string::npos);
    EXPECT_TRUE(menu.submenus().empty());
}

} // namespace
} // namespace avui::widgets::test
