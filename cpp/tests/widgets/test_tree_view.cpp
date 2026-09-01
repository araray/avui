// TreeView stable hierarchy/lazy/virtualization contract (AVUI-WID-022).
#include <gtest/gtest.h>

#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <avui/focus/focus_manager.hpp>
#include <avui/render/canvas.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/tree_view.hpp>

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
    WidgetConfig value;
    value.id = std::move(id);
    return value;
}

nlohmann::json node(std::string id, std::string label,
                    bool has_children = false) {
    nlohmann::json value = {{"id", std::move(id)}, {"label", std::move(label)}};
    if (has_children) {
        value["has_children"] = true;
    }
    return value;
}

void add(data::TreeModel& model, nlohmann::json value,
         nlohmann::json parent = nullptr) {
    std::string error;
    ASSERT_TRUE(model.add_node(std::move(value), parent, error)) << error;
}

std::vector<std::string> paint_rows(TreeView& tree, std::int32_t width,
                                    std::int32_t height) {
    layout::LayoutContext layout;
    tree.measure(layout, Size{width, height});
    tree.arrange(layout, Rect{0, 0, width, height});
    Canvas canvas(Size{width, height});
    Painter painter(canvas, Rect{0, 0, width, height});
    tree.paint(painter);
    std::vector<std::string> rows;
    for (std::int32_t y = 0; y < height; ++y) {
        std::string row;
        for (std::int32_t x = 0; x < width; ++x) {
            row += canvas.cell(Point{x, y}).grapheme;
        }
        rows.push_back(std::move(row));
    }
    return rows;
}

struct TreeViewFixture : ::testing::Test {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler{clock, queue};
    std::uint64_t sequence = 0;
    EventEmitter emitter{[this] { return ++sequence; }, clock, "tree-test"};
    commands::CommandRegistry commands{emitter};
    focus::FocusManager focus{emitter};
    events::Router router{emitter, commands};
    std::vector<Event> widget_events;
    std::vector<std::string> diagnostics;
    std::unique_ptr<data::TreeModel> model;
    std::unique_ptr<WidgetTree> widget_tree;
    TreeView* view = nullptr;

    void SetUp() override {
        router.set_focus_manager(&focus);
        model = std::make_unique<data::TreeModel>("nodes", "id");
        add(*model, node("root", "root"));
        add(*model, node("alpha", "alpha"), "root");
        add(*model, node("beta", "beta"), "root");
        add(*model, node("other", "other"));

        WidgetTree::Config tree_config;
        tree_config.queue = &queue;
        tree_config.scheduler = &scheduler;
        tree_config.commands = &commands;
        tree_config.router = &router;
        tree_config.focus = &focus;
        tree_config.emitter = &emitter;
        tree_config.widget_event_sink = [this](const Event& event) {
            widget_events.push_back(event);
        };
        tree_config.diagnostic_sink = [this](std::string message) {
            diagnostics.push_back(std::move(message));
        };
        widget_tree = std::make_unique<WidgetTree>(std::move(tree_config));
    }

    TreeView& mount(std::int32_t width = 24, std::int32_t height = 4) {
        auto owner = std::make_unique<TreeView>(config("tree"), *model);
        view =
            static_cast<TreeView*>(&widget_tree->mount_root(std::move(owner)));
        layout::LayoutContext layout;
        view->measure(layout, Size{width, height});
        view->arrange(layout, Rect{0, 0, width, height});
        router.set_roots({view});
        focus.push_scope(focus::ScopeConfig{"main", view});
        queue.drain();
        EXPECT_TRUE(focus.request_focus(*view, "test"));
        return *view;
    }

    Event key(std::string value) {
        return emitter.emit("input.key.pressed",
                            {{"key", std::move(value)}, {"repeat", false}});
    }

    Event mouse(std::int32_t x, std::int32_t y) {
        return emitter.emit("input.mouse.pressed", {{"x", x},
                                                    {"y", y},
                                                    {"button", "left"},
                                                    {"delta_x", 0},
                                                    {"delta_y", 0},
                                                    {"capture", false}});
    }
};

TEST(TreeViewGolden, AsciiConnectorsExpansionCursorAndSelectionAreExact) {
    data::TreeModel model("nodes", "id");
    add(model, node("root", "root"));
    add(model, node("a", "alpha"), "root");
    add(model, node("b", "beta"), "root");
    TreeView view(config("golden"), model);
    view.set_connectors("ascii");
    ASSERT_TRUE(view.expand("root"));
    ASSERT_TRUE(view.toggle_selection());
    EXPECT_EQ(paint_rows(view, 16, 3),
              (std::vector<std::string>{"- root          ", "|-  alpha       ",
                                        "+-  beta        "}));

    layout::LayoutContext layout;
    view.measure(layout, Size{16, 3});
    view.arrange(layout, Rect{0, 0, 16, 3});
    Canvas canvas(Size{16, 3});
    Painter painter(canvas, Rect{0, 0, 16, 3});
    view.paint(painter);
    EXPECT_TRUE(canvas.cell(Point{0, 0}).style.attrs.has(Attr::Reverse));
    EXPECT_TRUE(canvas.cell(Point{0, 0}).style.attrs.has(Attr::Underline));
}

TEST_F(TreeViewFixture, KeyboardCommandsAndDisclosurePointerConverge) {
    TreeView& mounted = mount();
    EXPECT_EQ(*mounted.cursor_key(), "root");
    router.dispatch_input(key("Right"));
    EXPECT_TRUE(mounted.is_expanded("root"));
    ASSERT_FALSE(widget_events.empty());
    EXPECT_EQ(widget_events.back().type, "tree.node_expanded");

    router.dispatch_input(key("Right"));
    EXPECT_EQ(*mounted.cursor_key(), "alpha");
    router.dispatch_input(key("Space"));
    EXPECT_TRUE(mounted.selection().contains("alpha"));
    EXPECT_EQ(widget_events.back().type, "tree.selection_changed");
    router.dispatch_input(key("Left"));
    EXPECT_EQ(*mounted.cursor_key(), "root");

    mounted.move_cursor_edge(true);
    ASSERT_EQ(*mounted.cursor_key(), "other");
    router.dispatch_input(mouse(0, 0));
    EXPECT_FALSE(mounted.is_expanded("root"));
    EXPECT_EQ(*mounted.cursor_key(), "other");
    EXPECT_EQ(widget_events.back().type, "tree.node_collapsed");
}

TEST_F(TreeViewFixture, StableKeysSurviveMovesAndRemovedKeysArePruned) {
    TreeView& mounted = mount();
    ASSERT_TRUE(mounted.expand("root"));
    mounted.move_cursor(1);
    ASSERT_EQ(*mounted.cursor_key(), "alpha");
    ASSERT_TRUE(mounted.toggle_selection());
    ASSERT_TRUE(mounted.expand("other") == false);

    std::string error;
    ASSERT_TRUE(model->move_node("alpha", nullptr, error)) << error;
    EXPECT_EQ(*mounted.cursor_key(), "alpha");
    EXPECT_TRUE(mounted.selection().contains("alpha"));
    EXPECT_EQ(mounted.visible_node_count(), 4u);

    EXPECT_EQ(model->remove_node("alpha"), 1u);
    EXPECT_FALSE(mounted.selection().contains("alpha"));
    EXPECT_TRUE(mounted.cursor_key().has_value());
    EXPECT_NE(*mounted.cursor_key(), "alpha");
}

TEST_F(TreeViewFixture, BranchFailureEmitsOneScopedRetryableEvent) {
    TreeView& mounted = mount();
    mounted.set_lazy(true);
    add(*model, node("remote", "remote", true));
    ASSERT_TRUE(mounted.expand("remote"));
    ASSERT_TRUE(mounted.fail_branch_load("remote", "offline"));
    ASSERT_FALSE(widget_events.empty());
    const Event& failed = widget_events.back();
    EXPECT_EQ(failed.type, "tree.branch_error");
    EXPECT_EQ(failed.payload["key"], "remote");
    EXPECT_EQ(failed.payload["message"], "offline");
    EXPECT_TRUE(failed.payload["retryable"]);
    EXPECT_EQ(mounted.presentation_state(), PresentationState::Normal);
    EXPECT_TRUE(model->contains("other"));
}

TEST(TreeView, LazyLoadingErrorRetryAndCompletionStayBranchScoped) {
    data::TreeModel model("remote", "id");
    add(model, node("remote", "remote", true));
    add(model, node("local", "local"));
    TreeView view(config("lazy"), model);
    view.set_lazy(true);
    view.set_connectors("ascii");

    ASSERT_TRUE(view.expand("remote"));
    EXPECT_EQ(view.branch_state("remote"), TreeBranchState::Loading);
    EXPECT_EQ(view.presentation_state(), PresentationState::Normal);
    EXPECT_NE(paint_rows(view, 28, 2)[0].find("loading"), std::string::npos);
    EXPECT_NE(paint_rows(view, 28, 2)[1].find("local"), std::string::npos);

    ASSERT_TRUE(view.fail_branch_load("remote", "network down\nretry"));
    EXPECT_EQ(view.branch_state("remote"), TreeBranchState::Error);
    EXPECT_EQ(view.branch_error("remote"), "network down retry");
    EXPECT_NE(paint_rows(view, 34, 2)[0].find("(error)"), std::string::npos);
    EXPECT_NE(paint_rows(view, 34, 2)[1].find("local"), std::string::npos);

    ASSERT_TRUE(view.expand("remote"));
    EXPECT_EQ(view.branch_state("remote"), TreeBranchState::Loading);
    std::string error;
    ASSERT_TRUE(view.complete_branch_load(
        "remote", {node("child", "loaded child")}, error))
        << error;
    EXPECT_EQ(view.branch_state("remote"), TreeBranchState::Ready);
    EXPECT_TRUE(model.contains("child"));
    EXPECT_EQ(view.visible_node_count(), 3u);
    EXPECT_NE(paint_rows(view, 34, 3)[1].find("loaded child"),
              std::string::npos);
    EXPECT_FALSE(view.fail_branch_load("remote", "late failure"));

    add(model, node("empty", "empty remote", true));
    ASSERT_TRUE(view.expand("empty"));
    ASSERT_TRUE(view.complete_branch_load("empty", {}, error)) << error;
    EXPECT_FALSE(view.is_expanded("empty"));
    EXPECT_EQ(view.branch_state("empty"), TreeBranchState::Ready);
    EXPECT_FALSE(view.complete_branch_load("empty", {}, error));
    EXPECT_NE(error.find("not loading"), std::string::npos);
}

TEST_F(TreeViewFixture, AccessibilityUsesHierarchyAndViewportPositions) {
    TreeView& mounted = mount(18, 2);
    ASSERT_TRUE(mounted.expand("root"));
    mounted.move_cursor_edge(true);
    const nlohmann::json inspected = mounted.inspect();
    EXPECT_EQ(inspected["accessibility"]["role"], "tree");
    EXPECT_EQ(inspected["accessibility"]["set_size"], 4);
    ASSERT_EQ(inspected["accessibility"]["items"].size(), 2u);
    EXPECT_EQ(inspected["accessibility"]["items"][0]["key"], "beta");
    EXPECT_EQ(inspected["accessibility"]["items"][0]["level"], 2);
    EXPECT_EQ(inspected["accessibility"]["items"][0]["position_in_set"], 2);
    EXPECT_EQ(inspected["accessibility"]["items"][0]["set_size"], 2);
    EXPECT_EQ(inspected["accessibility"]["items"][1]["key"], "other");
    EXPECT_EQ(inspected["accessibility"]["items"][1]["level"], 1);
    ASSERT_EQ(mounted.persistence_fields().size(), 2u);
    EXPECT_EQ(mounted.persistence_fields()[0].key, "expanded_keys");
    EXPECT_EQ(mounted.persistence_fields()[1].key, "selection_keys");
    ASSERT_TRUE(mounted.toggle_selection());
    EXPECT_EQ(mounted.capture_persistence_field("expanded_keys"),
              nlohmann::json::array({"root"}));
    EXPECT_EQ(mounted.capture_persistence_field("selection_keys"),
              nlohmann::json::array({"other"}));
    mounted.restore_persistence_field("expanded_keys", nlohmann::json::array());
    EXPECT_FALSE(mounted.is_expanded("root"));
    mounted.restore_persistence_field("expanded_keys",
                                      nlohmann::json::array({"root"}));
    EXPECT_TRUE(mounted.is_expanded("root"));
}

TEST(TreeView, LargeProjectionPaintAndAccessibilityStayViewportBounded) {
    data::TreeModel model("large", "id");
    add(model, node("root", "root"));
    std::vector<nlohmann::json> children;
    children.reserve(100000);
    for (int index = 0; index < 100000; ++index) {
        children.push_back(
            {{"id", index}, {"label", "row-" + std::to_string(index)}});
    }
    std::string error;
    ASSERT_TRUE(model.add_children("root", std::move(children), error))
        << error;
    TreeView view(config("large-tree"), model);
    ASSERT_TRUE(view.expand("root"));
    EXPECT_EQ(view.visible_node_count(), 100001u);
    EXPECT_EQ(paint_rows(view, 18, 5).size(), 5u);
    EXPECT_EQ(view.visible_range().count, 5u);
    EXPECT_EQ(view.visible_range().overscan_count, 7u);
    EXPECT_EQ(view.inspect()["accessibility"]["items"].size(), 5u);
    EXPECT_EQ(view.inspect()["accessibility"]["set_size"], 100001);
}

TEST(TreeView, PropertiesAreBoundedAndOwnedModelUsesDeclaredKey) {
    TreeView view(config("owned"), "slug");
    EXPECT_EQ(view.model().node_key_field(), "slug");
    EXPECT_THROW(view.set_indent(0), PropertyError);
    EXPECT_THROW(view.set_indent(17), PropertyError);
    EXPECT_THROW(view.set_connectors("sparkly"), PropertyError);
    view.set_indent(16);
    view.set_connectors("double");
    EXPECT_EQ(view.indent(), 16);
    EXPECT_EQ(view.connectors(), "double");

    data::TreeModel malformed("malformed", "id");
    add(malformed, {{"id", "leaf"}, {"has_children", "yes"}});
    TreeView guarded(config("guarded"), malformed);
    guarded.set_lazy(true);
    EXPECT_FALSE(guarded.expand("leaf"));
    EXPECT_EQ(paint_rows(guarded, 12, 1)[0], "  leaf      ");
}

} // namespace
} // namespace avui::widgets::test
