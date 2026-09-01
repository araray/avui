// Real Widget wrappers around the M2c container policies, including the
// content-rect Painter clip chain (AVUI-LAY-002, AVUI-REN-004).
#include <gtest/gtest.h>

#include <algorithm>
#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/render/canvas.hpp>
#include <avui/runtime/application.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/list_view.hpp>

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
    WidgetConfig c;
    c.id = std::move(id);
    return c;
}

WidgetConfig rows_config(std::string id, bool focusable) {
    WidgetConfig value = config(std::move(id));
    value.focusable = focusable;
    return value;
}

class Rows final : public Widget {
  public:
    Rows(std::string id, std::vector<std::string> rows, bool focusable = false)
        : Widget(rows_config(std::move(id), focusable)),
          rows_(std::move(rows)) {}

    Size on_measure(layout::LayoutContext&, Size available) override {
        std::size_t width = 0;
        for (const std::string& row : rows_) {
            width = std::max(width, row.size());
        }
        return Size{
            std::min<std::int32_t>(static_cast<std::int32_t>(width),
                                   available.width),
            std::min<std::int32_t>(static_cast<std::int32_t>(rows_.size()),
                                   available.height)};
    }

    void on_paint(Painter& painter) const override {
        for (std::size_t y = 0; y < rows_.size(); ++y) {
            painter.write_text(
                Point{content_rect().origin.x,
                      content_rect().origin.y + static_cast<std::int32_t>(y)},
                rows_[y], resolved_style());
        }
    }

  private:
    std::vector<std::string> rows_;
};

std::string canvas_row(const Canvas& canvas, std::int32_t y) {
    std::string out;
    for (std::int32_t x = 0; x < canvas.size().width; ++x) {
        out += canvas.cell(Point{x, y}).grapheme;
    }
    return out;
}

TEST(WidgetContainers, StackDockAndOverlayDelegateGeometry) {
    layout::LayoutContext ctx;

    Stack stack(config("stack"), layout::Axis::Horizontal);
    stack.set_gap(1);
    stack.set_track(0, layout::Length::cells(3));
    stack.set_track(1, layout::Length::fill());
    stack.add_child(
        std::make_unique<Rows>("left", std::vector<std::string>{"L"}));
    stack.add_child(
        std::make_unique<Rows>("right", std::vector<std::string>{"R"}));
    stack.measure(ctx, Size{10, 2});
    stack.arrange(ctx, Rect{0, 0, 10, 2});
    EXPECT_EQ(stack.type_name(), "Stack");
    EXPECT_EQ(stack.style_role(), "stack");
    EXPECT_EQ(stack.child_widget(0)->arranged_rect(), (Rect{0, 0, 3, 2}));
    EXPECT_EQ(stack.child_widget(1)->arranged_rect(), (Rect{4, 0, 6, 2}));

    Dock dock(config("dock"));
    dock.set_edge(0, layout::DockEdge::Top);
    dock.set_edge(1, layout::DockEdge::Fill);
    dock.set_extent(0, layout::Length::cells(1));
    dock.add_child(
        std::make_unique<Rows>("bar", std::vector<std::string>{"B"}));
    dock.add_child(
        std::make_unique<Rows>("body", std::vector<std::string>{"X"}));
    dock.measure(ctx, Size{8, 4});
    dock.arrange(ctx, Rect{0, 0, 8, 4});
    EXPECT_EQ(dock.child_widget(0)->arranged_rect(), (Rect{0, 0, 8, 1}));
    EXPECT_EQ(dock.child_widget(1)->arranged_rect(), (Rect{0, 1, 8, 3}));

    Overlay overlay(config("overlay"));
    overlay.set_placement(0, Point{2, 1}, Size{4, 2});
    overlay.add_child(std::make_unique<Rows>(
        "panel", std::vector<std::string>{"PPPP", "PPPP"}));
    overlay.measure(ctx, Size{8, 4});
    overlay.arrange(ctx, Rect{0, 0, 8, 4});
    EXPECT_EQ(overlay.child_widget(0)->arranged_rect(), (Rect{2, 1, 4, 2}));
}

TEST(WidgetContainers, FlexAndGridDelegateGeometry) {
    layout::LayoutContext ctx;

    Flex flex(config("flex"));
    flex.set_gap(1);
    flex.set_item(0, layout::FlexItem{1, 1, layout::FlexAlign::Auto});
    flex.set_item(1, layout::FlexItem{2, 1, layout::FlexAlign::End});
    flex.add_child(
        std::make_unique<Rows>("left", std::vector<std::string>{"LL"}));
    flex.add_child(
        std::make_unique<Rows>("right", std::vector<std::string>{"RR"}));
    flex.measure(ctx, Size{12, 3});
    flex.arrange(ctx, Rect{0, 0, 12, 3});
    EXPECT_EQ(flex.type_name(), "Flex");
    EXPECT_EQ(flex.style_role(), "flex");
    EXPECT_EQ(flex.child_widget(0)->arranged_rect(), (Rect{0, 0, 4, 3}));
    EXPECT_EQ(flex.child_widget(1)->arranged_rect(), (Rect{5, 2, 7, 1}));

    Grid grid(config("grid"));
    grid.set_columns({layout::Length::cells(3), layout::Length::fr(1)});
    grid.set_rows({layout::Length::cells(1), layout::Length::fr(1)});
    grid.set_gaps(1, 1);
    grid.set_placement(0, layout::GridPlacement{0, 0, 1, 2});
    grid.set_placement(1, layout::GridPlacement{1, 1, 1, 1});
    grid.add_child(
        std::make_unique<Rows>("header", std::vector<std::string>{"HEAD"}));
    grid.add_child(
        std::make_unique<Rows>("body", std::vector<std::string>{"BODY"}));
    grid.measure(ctx, Size{10, 4});
    grid.arrange(ctx, Rect{0, 0, 10, 4});
    EXPECT_EQ(grid.type_name(), "Grid");
    EXPECT_EQ(grid.style_role(), "grid");
    EXPECT_EQ(grid.child_widget(0)->arranged_rect(), (Rect{0, 0, 10, 1}));
    EXPECT_EQ(grid.child_widget(1)->arranged_rect(), (Rect{4, 2, 6, 2}));
}

TEST(WidgetContainers, FlexAndGridRejectInvalidBoundedConfiguration) {
    Flex flex(config("flex"));
    EXPECT_THROW(flex.set_gap(-1), std::invalid_argument);
    EXPECT_THROW(flex.set_item(0, layout::FlexItem{layout::kMaxFrWeight + 1, 1,
                                                   layout::FlexAlign::Auto}),
                 std::invalid_argument);
    EXPECT_THROW(flex.set_align_items(layout::FlexAlign::Auto),
                 std::invalid_argument);

    Grid grid(config("grid"));
    EXPECT_THROW(grid.set_gaps(-1, 0), std::invalid_argument);
    EXPECT_THROW(grid.set_placement(0, layout::GridPlacement{0, 0, 1, 0}),
                 std::invalid_argument);
}

TEST(WidgetContainers, FrameDecoratesAndInsetsItsSingleContentChild) {
    Frame frame(config("frame"));
    frame.set_title("Title");
    frame.set_footer("Foot");
    frame.set_padding(1);
    Widget& content = frame.add_child(
        std::make_unique<Rows>("content", std::vector<std::string>{"X"}));

    layout::LayoutContext ctx;
    EXPECT_EQ(frame.measure(ctx, Size{12, 7}), (Size{9, 5}));
    frame.arrange(ctx, Rect{0, 0, 12, 7});
    EXPECT_EQ(frame.type_name(), "Frame");
    EXPECT_EQ(frame.style_role(), "frame");
    EXPECT_EQ(content.arranged_rect(), (Rect{2, 2, 8, 3}));
    EXPECT_EQ(frame.style_parts(),
              (std::vector<std::string>{"border", "title", "footer"}));

    Canvas canvas(Size{12, 7});
    Painter painter(canvas, Rect{0, 0, 12, 7});
    frame.paint(painter);
    EXPECT_EQ(canvas_row(canvas, 0), "+ Title ---+");
    EXPECT_EQ(canvas_row(canvas, 2), "| X        |");
    EXPECT_EQ(canvas_row(canvas, 6), "+ Foot ----+");
    EXPECT_EQ(painter.dropped_writes(), 0u);
}

TEST(WidgetContainers, FramePreservesCollapsedDecorationAndBoundsProperties) {
    layout::LayoutContext ctx;
    Frame border(config("border"));
    border.arrange(ctx, Rect{0, 0, 4, 2});
    Canvas border_canvas(Size{4, 2});
    Painter border_painter(border_canvas, Rect{0, 0, 4, 2});
    border.paint(border_painter);
    EXPECT_EQ(canvas_row(border_canvas, 0), "+--+");
    EXPECT_EQ(canvas_row(border_canvas, 1), "+--+");

    Frame dot(config("dot"));
    dot.arrange(ctx, Rect{0, 0, 1, 1});
    Canvas dot_canvas(Size{1, 1});
    Painter dot_painter(dot_canvas, Rect{0, 0, 1, 1});
    dot.paint(dot_painter);
    EXPECT_EQ(canvas_row(dot_canvas, 0), "\xc2\xb7");

    EXPECT_THROW(dot.set_padding(-1), PropertyError);
    EXPECT_THROW(dot.set_padding(kMaxFramePadding + 1), PropertyError);
    EXPECT_THROW(dot.set_title(std::string(kMaxFrameDecorationBytes + 1, 'x')),
                 PropertyError);
}

TEST(WidgetContainers, TabsShowsAndPaintsOnlyItsActivePage) {
    Tabs tabs(config("tabs"));
    Widget& first = tabs.add_child(
        std::make_unique<Rows>("first", std::vector<std::string>{"AAAA"}));
    Widget& second = tabs.add_child(
        std::make_unique<Rows>("second", std::vector<std::string>{"BBBBBB"}));
    layout::LayoutContext ctx;

    EXPECT_EQ(tabs.measure(ctx, Size{8, 2}), (Size{4, 1}));
    tabs.arrange(ctx, Rect{0, 0, 8, 2});
    EXPECT_EQ(tabs.type_name(), "Tabs");
    EXPECT_EQ(tabs.style_role(), "tabs");
    EXPECT_EQ(first.visibility(), Visibility::VISIBLE);
    EXPECT_EQ(second.visibility(), Visibility::HIDDEN);
    EXPECT_EQ(first.arranged_rect(), (Rect{0, 0, 8, 2}));
    EXPECT_EQ(second.arranged_rect(), (Rect{0, 0, 0, 0}));

    Canvas first_canvas(Size{8, 2});
    Painter first_painter(first_canvas, Rect{0, 0, 8, 2});
    tabs.paint(first_painter);
    EXPECT_EQ(canvas_row(first_canvas, 0), "AAAA    ");

    tabs.set_active_index(1);
    EXPECT_EQ(tabs.measure(ctx, Size{8, 2}), (Size{6, 1}));
    tabs.arrange(ctx, Rect{0, 0, 8, 2});
    EXPECT_EQ(first.visibility(), Visibility::HIDDEN);
    EXPECT_EQ(second.visibility(), Visibility::VISIBLE);
    EXPECT_EQ(first.arranged_rect(), (Rect{0, 0, 0, 0}));
    EXPECT_EQ(second.arranged_rect(), (Rect{0, 0, 8, 2}));

    Canvas second_canvas(Size{8, 2});
    Painter second_painter(second_canvas, Rect{0, 0, 8, 2});
    tabs.paint(second_painter);
    EXPECT_EQ(canvas_row(second_canvas, 0), "BBBBBB  ");
    EXPECT_TRUE(tabs.activate_previous());
    EXPECT_EQ(tabs.active_index(), 0u);
    EXPECT_THROW(tabs.set_active_index(2), PropertyError);
}

TEST(WidgetContainers, TabsRestoresFocusWhenReturningToAPage) {
    VirtualClock clock;
    Application app{"tabs-focus", clock};
    EventEmitter emitter{[&app] { return app.next_sequence(); }, clock,
                         "tabs-focus"};
    focus::FocusManager focus{emitter};
    WidgetTree::Config tree_config;
    tree_config.queue = &app.queue();
    tree_config.focus = &focus;
    tree_config.emitter = &emitter;
    tree_config.parent_scope = &app.root_scope();
    tree_config.address_prefix = "avui://app/tabs-focus/view/main/widget/";
    WidgetTree tree(std::move(tree_config));

    auto owner = std::make_unique<Tabs>(config("tabs"));
    owner->add_child(std::make_unique<Rows>(
        "page-one", std::vector<std::string>{"ONE"}, true));
    owner->add_child(std::make_unique<Rows>(
        "page-two", std::vector<std::string>{"TWO"}, true));
    Tabs& tabs = static_cast<Tabs&>(tree.mount_root(std::move(owner)));
    app.drain(64);
    layout::LayoutContext layout_context;
    tabs.measure(layout_context, Size{8, 2});
    tabs.arrange(layout_context, Rect{0, 0, 8, 2});

    focus.push_scope(focus::ScopeConfig{"main", &tabs});
    ASSERT_NE(focus.focused(), nullptr);
    EXPECT_EQ(focus.focused()->id(), "page-one");
    ASSERT_NE(events::hit_test({&tabs}, Point{0, 0}).target, nullptr);
    EXPECT_EQ(events::hit_test({&tabs}, Point{0, 0}).target->id(), "page-one");

    tabs.set_active_index(1);
    tabs.measure(layout_context, Size{8, 2});
    tabs.arrange(layout_context, Rect{0, 0, 8, 2});
    ASSERT_NE(focus.focused(), nullptr);
    EXPECT_EQ(focus.focused()->id(), "page-two");
    EXPECT_EQ(focus.traversal_order().size(), 1u);
    ASSERT_NE(events::hit_test({&tabs}, Point{0, 0}).target, nullptr);
    EXPECT_EQ(events::hit_test({&tabs}, Point{0, 0}).target->id(), "page-two");

    tabs.set_active_index(0);
    ASSERT_NE(focus.focused(), nullptr);
    EXPECT_EQ(focus.focused()->id(), "page-one");
    EXPECT_TRUE(tree.find("page-one")->mounted());
    EXPECT_TRUE(tree.find("page-two")->mounted());
}

TEST(WidgetContainers, TabsViewCommandsUseDefaultChordsAndDisableHonestly) {
    VirtualClock clock;
    Application app{"tabs-commands", clock};
    EventEmitter emitter{[&app] { return app.next_sequence(); }, clock,
                         "tabs-commands"};
    commands::CommandRegistry commands{emitter};
    focus::FocusManager focus{emitter};
    events::Router router{emitter, commands};
    router.set_focus_manager(&focus);
    router.set_view_id_provider([] { return std::string("main"); });
    WidgetTree::Config tree_config;
    tree_config.queue = &app.queue();
    tree_config.commands = &commands;
    tree_config.router = &router;
    tree_config.focus = &focus;
    tree_config.emitter = &emitter;
    tree_config.parent_scope = &app.root_scope();
    tree_config.address_prefix =
        "avui://app/tabs-commands/view/main/widget/";
    WidgetTree tree(std::move(tree_config));

    auto owner = std::make_unique<Tabs>(config("tabs"));
    owner->add_child(std::make_unique<Rows>(
        "page-one", std::vector<std::string>{"ONE"}, true));
    owner->add_child(std::make_unique<Rows>(
        "page-two", std::vector<std::string>{"TWO"}, true));
    Tabs& tabs = static_cast<Tabs&>(tree.mount_root(std::move(owner)));
    app.drain(64);
    layout::LayoutContext layout_context;
    tabs.measure(layout_context, Size{8, 2});
    tabs.arrange(layout_context, Rect{0, 0, 8, 2});
    router.set_roots({&tabs});
    focus.push_scope(focus::ScopeConfig{"main", &tabs});
    ASSERT_NE(focus.focused(), nullptr);

    commands::CommandContext context;
    context.target = focus.focused();
    context.view_id = "main";
    context.scope_id = "main";
    EXPECT_TRUE(commands.is_enabled("view.next", context));
    router.dispatch_input(emitter.emit(
        "input.key.pressed", {{"key", "Ctrl+Tab"}, {"repeat", false}}));
    EXPECT_EQ(tabs.active_index(), 1u);
    ASSERT_NE(focus.focused(), nullptr);
    EXPECT_EQ(focus.focused()->id(), "page-two");

    context.target = focus.focused();
    router.dispatch_input(emitter.emit(
        "input.key.pressed",
        {{"key", "Ctrl+Shift+Tab"}, {"repeat", false}}));
    EXPECT_EQ(tabs.active_index(), 0u);
    ASSERT_NE(focus.focused(), nullptr);
    EXPECT_EQ(focus.focused()->id(), "page-one");

    std::unique_ptr<Widget> second = tree.unmount("page-two");
    app.drain(64);
    context.target = focus.focused();
    const commands::EnablementResult disabled =
        commands.query_enablement("view.next", context);
    EXPECT_FALSE(disabled.enabled);
    EXPECT_NE(disabled.reason.find("multiple views"), std::string::npos);
    second.reset();

    std::unique_ptr<Widget> detached = tree.unmount("tabs");
    app.drain(64);
    EXPECT_FALSE(commands.is_enabled("view.next", context));
    detached.reset();
}

TEST(WidgetContainers, TabsKeepsInactivePageScrollAndSelectionState) {
    VirtualClock clock;
    Application app{"tabs-state", clock};
    EventEmitter emitter{[&app] { return app.next_sequence(); }, clock,
                         "tabs-state"};
    WidgetTree::Config tree_config;
    tree_config.queue = &app.queue();
    tree_config.emitter = &emitter;
    tree_config.parent_scope = &app.root_scope();
    tree_config.address_prefix = "avui://app/tabs-state/view/main/widget/";
    WidgetTree tree(std::move(tree_config));

    auto owner = std::make_unique<Tabs>(config("tabs"));
    auto scroll_owner = std::make_unique<ScrollView>(config("scroll-page"));
    ScrollView* scroll = scroll_owner.get();
    scroll->set_scroll_axes(false, true);
    scroll->scroll_to(0, 3);
    scroll->add_child(std::make_unique<Rows>(
        "scroll-content", std::vector<std::string>{"0", "1", "2", "3", "4"}));
    owner->add_child(std::move(scroll_owner));

    auto list_owner = std::make_unique<ListView>(config("selection-page"));
    ListView* list = list_owner.get();
    ASSERT_TRUE(list->model().upsert({{"id", "chosen"}, {"text", "Chosen"}}));
    ASSERT_TRUE(list->toggle_selection());
    owner->add_child(std::move(list_owner));

    Tabs& tabs = static_cast<Tabs&>(tree.mount_root(std::move(owner)));
    app.drain(64);
    tabs.set_active_index(1);
    tabs.set_active_index(0);
    app.drain(64);

    EXPECT_TRUE(scroll->mounted());
    EXPECT_TRUE(list->mounted());
    EXPECT_EQ(scroll->requested_offset_y(), 3);
    EXPECT_TRUE(list->selection().contains("chosen"));
}

TEST(WidgetContainers, SplitPanePaintsAndInspectsItsDividerGeometry) {
    SplitPane split(config("split"));
    split.set_weights({1, 1});
    split.set_minima({2, 2});
    Widget& first = split.add_child(
        std::make_unique<Rows>("first", std::vector<std::string>{"A"}));
    Widget& second = split.add_child(
        std::make_unique<Rows>("second", std::vector<std::string>{"B"}));
    layout::LayoutContext ctx;

    EXPECT_EQ(split.measure(ctx, Size{13, 2}), (Size{3, 1}));
    split.arrange(ctx, Rect{0, 0, 13, 2});
    EXPECT_EQ(split.type_name(), "SplitPane");
    EXPECT_EQ(split.style_role(), "splitpane");
    EXPECT_EQ(first.arranged_rect(), (Rect{0, 0, 6, 2}));
    EXPECT_EQ(second.arranged_rect(), (Rect{7, 0, 6, 2}));
    ASSERT_EQ(split.divider_rects().size(), 1u);
    EXPECT_EQ(split.divider_rects()[0], (Rect{6, 0, 1, 2}));

    Canvas canvas(Size{13, 2});
    Painter painter(canvas, Rect{0, 0, 13, 2});
    split.paint(painter);
    EXPECT_EQ(canvas_row(canvas, 0), "A     |B     ");
    EXPECT_EQ(canvas_row(canvas, 1), "      |      ");

    const nlohmann::json inspected = split.inspect();
    EXPECT_EQ(inspected["split"]["axis"], "horizontal");
    EXPECT_EQ(inspected["split"]["extents"], (nlohmann::json::array({6, 6})));
    ASSERT_EQ(inspected["persistence_fields"].size(), 1u);
    EXPECT_EQ(inspected["persistence_fields"][0]["key"], "weights");
    EXPECT_EQ(split.capture_persistence_field("weights"),
              nlohmann::json::array({1, 1}));
    split.restore_persistence_field("weights", nlohmann::json::array({3, 2}));
    EXPECT_EQ(split.weights(), (std::vector<std::int32_t>{3, 2}));
}

TEST(WidgetContainers, SplitPanePointerDragResizesNeighborsWithCapture) {
    VirtualClock clock;
    Application app{"split-drag", clock};
    EventEmitter emitter{[&app] { return app.next_sequence(); }, clock,
                         "split-drag"};
    commands::CommandRegistry commands{emitter};
    events::Router router{emitter, commands};
    WidgetTree::Config tree_config;
    tree_config.queue = &app.queue();
    tree_config.commands = &commands;
    tree_config.router = &router;
    tree_config.emitter = &emitter;
    tree_config.parent_scope = &app.root_scope();
    tree_config.address_prefix = "avui://app/split-drag/view/main/widget/";
    WidgetTree tree(std::move(tree_config));

    auto owner = std::make_unique<SplitPane>(config("split"));
    owner->set_minima({2, 3});
    owner->add_child(
        std::make_unique<Rows>("first", std::vector<std::string>{"A"}));
    owner->add_child(
        std::make_unique<Rows>("second", std::vector<std::string>{"B"}));
    SplitPane& split =
        static_cast<SplitPane&>(tree.mount_root(std::move(owner)));
    app.drain(64);
    layout::LayoutContext ctx;
    split.measure(ctx, Size{13, 2});
    split.arrange(ctx, Rect{0, 0, 13, 2});
    router.set_roots({&split});

    const auto mouse = [&emitter](std::string type, int x, int y) {
        return emitter.emit(std::move(type), {{"x", x},
                                              {"y", y},
                                              {"button", "left"},
                                              {"delta_x", 0},
                                              {"delta_y", 0},
                                              {"capture", false}});
    };
    router.dispatch_input(mouse("input.mouse.pressed", 6, 0));
    EXPECT_EQ(router.pointer_capture(), &split);
    router.dispatch_input(mouse("input.mouse.moved", 9, 8));
    router.dispatch_input(mouse("input.mouse.released", 9, 8));
    EXPECT_EQ(router.pointer_capture(), nullptr);

    split.measure(ctx, Size{13, 2});
    split.arrange(ctx, Rect{0, 0, 13, 2});
    EXPECT_EQ(split.child_widget(0)->arranged_rect(), (Rect{0, 0, 9, 2}));
    EXPECT_EQ(split.child_widget(1)->arranged_rect(), (Rect{10, 0, 3, 2}));
    EXPECT_EQ(split.weights(), (std::vector<std::int32_t>{9, 3}));

    router.dispatch_input(mouse("input.mouse.pressed", 9, 0));
    ASSERT_EQ(router.pointer_capture(), &split);
    std::unique_ptr<Widget> detached = tree.unmount("split");
    app.drain(64);
    EXPECT_EQ(router.pointer_capture(), nullptr);
    ASSERT_NE(detached, nullptr);
}

TEST(WidgetContainers, SplitPaneRejectsInvalidBoundedConfiguration) {
    SplitPane split(config("split"));
    EXPECT_THROW(split.set_weights({0, 1}), std::invalid_argument);
    EXPECT_THROW(split.set_weights({layout::kMaxSplitWeight + 1, 1}),
                 std::invalid_argument);
    EXPECT_THROW(split.set_minima({1, 0}), std::invalid_argument);
    EXPECT_THROW(split.set_minima({layout::kMaxSplitMinimum + 1, 1}),
                 std::invalid_argument);
}

TEST(WidgetContainers, ScrollViewClipsPaintToItsViewport) {
    ScrollView scroll(config("scroll"));
    scroll.set_scroll_axes(false, true);
    Widget& rows = scroll.add_child(std::make_unique<Rows>(
        "rows",
        std::vector<std::string>{"AAAA", "BBBB", "CCCC", "DDDD", "EEEE"}));
    scroll.scroll_to(0, 2); // retained across the first arrange

    layout::LayoutContext ctx;
    scroll.measure(ctx, Size{4, 2});
    scroll.arrange(ctx, Rect{0, 0, 4, 2});
    EXPECT_EQ(rows.arranged_rect(), (Rect{0, -2, 4, 5}));
    EXPECT_EQ(scroll.offset_y(), 2);

    Canvas canvas(Size{4, 2});
    Painter painter(canvas, Rect{0, 0, 4, 2});
    scroll.paint(painter);
    EXPECT_EQ(canvas_row(canvas, 0), "CCCC");
    EXPECT_EQ(canvas_row(canvas, 1), "DDDD");
    EXPECT_EQ(painter.dropped_writes(), 12u);
}

TEST(WidgetContainers, SubPainterClearUsesTheNarrowedClip) {
    Canvas canvas(Size{8, 2});
    Painter parent(canvas, Rect{2, 0, 6, 2});
    Style base;
    base.bg = Color::named(1);
    parent.fill(Rect{0, 0, 6, 2}, base);

    Painter sub = parent.sub_painter(Rect{4, 0, 2, 2});
    Style cleared;
    cleared.bg = Color::named(2);
    sub.clear(cleared);
    parent.absorb_dropped(sub.dropped_writes());

    EXPECT_EQ(canvas.cell(Point{3, 0}).style, base);
    EXPECT_EQ(canvas.cell(Point{4, 0}).style, cleared);
    EXPECT_EQ(canvas.cell(Point{5, 1}).style, cleared);
    EXPECT_EQ(canvas.cell(Point{6, 1}).style, base);
    EXPECT_EQ(parent.dropped_writes(), 0u);
}

} // namespace
} // namespace avui::widgets::test
