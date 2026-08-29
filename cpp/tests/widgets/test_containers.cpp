// Real Widget wrappers around the M2c container policies, including the
// content-rect Painter clip chain (AVUI-LAY-002, AVUI-REN-004).
#include <gtest/gtest.h>

#include <algorithm>
#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <avui/render/canvas.hpp>
#include <avui/widgets/containers.hpp>

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
    WidgetConfig c;
    c.id = std::move(id);
    return c;
}

class Rows final : public Widget {
  public:
    Rows(std::string id, std::vector<std::string> rows)
        : Widget(config(std::move(id))), rows_(std::move(rows)) {}

    Size on_measure(layout::LayoutContext&, Size available) override {
        std::size_t width = 0;
        for (const std::string& row : rows_) {
            width = std::max(width, row.size());
        }
        return Size{std::min<std::int32_t>(static_cast<std::int32_t>(width),
                                           available.width),
                    std::min<std::int32_t>(
                        static_cast<std::int32_t>(rows_.size()),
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
    stack.add_child(std::make_unique<Rows>("left",
                                           std::vector<std::string>{"L"}));
    stack.add_child(std::make_unique<Rows>("right",
                                           std::vector<std::string>{"R"}));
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
    dock.add_child(std::make_unique<Rows>("bar",
                                          std::vector<std::string>{"B"}));
    dock.add_child(std::make_unique<Rows>("body",
                                          std::vector<std::string>{"X"}));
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
    EXPECT_THROW(
        flex.set_item(0, layout::FlexItem{layout::kMaxFrWeight + 1, 1,
                                          layout::FlexAlign::Auto}),
        std::invalid_argument);
    EXPECT_THROW(flex.set_align_items(layout::FlexAlign::Auto),
                 std::invalid_argument);

    Grid grid(config("grid"));
    EXPECT_THROW(grid.set_gaps(-1, 0), std::invalid_argument);
    EXPECT_THROW(grid.set_placement(
                     0, layout::GridPlacement{0, 0, 1, 0}),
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

TEST(WidgetContainers, ScrollViewClipsPaintToItsViewport) {
    ScrollView scroll(config("scroll"));
    scroll.set_scroll_axes(false, true);
    Widget& rows = scroll.add_child(std::make_unique<Rows>(
        "rows", std::vector<std::string>{"AAAA", "BBBB", "CCCC", "DDDD",
                                               "EEEE"}));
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
