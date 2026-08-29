// Container policy tests (§5.4.2 Table 5.6, AVUI-LAY-002/005/006/008):
// arrangement goldens for stack/dock/overlay/scroll over mock trees, box
// model math, and the six overflow policies' recorded decisions.
#include <gtest/gtest.h>

#include <avui/layout/engine.hpp>
#include <avui/layout/inspect.hpp>

#include "mock_layout_node.hpp"

namespace avui::layout::test {
namespace {

LayoutContext fresh_ctx(LayoutRecorder* rec = nullptr) {
    LayoutContext ctx;
    ctx.epoch = 1;
    ctx.pass = 1;
    ctx.cause = InvalidationCause::Initial;
    ctx.recorder = rec;
    return ctx;
}

// --- Stack (vertical/horizontal) ---

TEST(LayoutContainers, VerticalStackGolden) {
    // 40x10: cells(3) header, auto content (intrinsic height 2), 1fr footer.
    MockContainer root("root", StackLayout{});
    root.add_leaf("header", Size{5, 5});
    root.add_leaf("content", Size{5, 2});
    root.add_leaf("footer", Size{5, 5});
    root.policy<StackLayout>().tracks = {Length::cells(3), Length::auto_(),
                                         Length::fr(1)};
    LayoutRecorder rec;
    LayoutContext ctx = fresh_ctx(&rec);
    root.measure(ctx, Size{40, 10});
    root.arrange(ctx, Rect{0, 0, 40, 10});

    EXPECT_EQ(root.child(0)->arranged_rect(), (Rect{0, 0, 40, 3}));
    EXPECT_EQ(root.child(1)->arranged_rect(), (Rect{0, 3, 40, 2}));
    EXPECT_EQ(root.child(2)->arranged_rect(), (Rect{0, 5, 40, 5}));
}

TEST(LayoutContainers, HorizontalStackWithGap) {
    MockContainer root("root", StackLayout{});
    root.policy<StackLayout>().axis = Axis::Horizontal;
    root.policy<StackLayout>().gap = 1;
    root.policy<StackLayout>().tracks = {Length::cells(5), Length::fr(1),
                                         Length::fr(1)};
    root.add_leaf("a", Size{2, 2});
    root.add_leaf("b", Size{2, 2});
    root.add_leaf("c", Size{2, 2});
    LayoutContext ctx = fresh_ctx();
    root.measure(ctx, Size{21, 4});
    root.arrange(ctx, Rect{0, 0, 21, 4});
    // 21 - 2 gaps = 19 for tracks: 5 fixed, 14 shared 7/7.
    EXPECT_EQ(root.child(0)->arranged_rect(), (Rect{0, 0, 5, 4}));
    EXPECT_EQ(root.child(1)->arranged_rect(), (Rect{6, 0, 7, 4}));
    EXPECT_EQ(root.child(2)->arranged_rect(), (Rect{14, 0, 7, 4}));
}

TEST(LayoutContainers, StackCrossClampToIntrinsic) {
    MockContainer root("root", StackLayout{});
    root.policy<StackLayout>().cross_fill = false;
    root.policy<StackLayout>().tracks = {Length::fr(1)};
    root.add_leaf("narrow", Size{4, 2});
    LayoutContext ctx = fresh_ctx();
    root.measure(ctx, Size{40, 10});
    root.arrange(ctx, Rect{0, 0, 40, 10});
    // Main axis takes the full extent; cross clamps to the intrinsic 4.
    EXPECT_EQ(root.child(0)->arranged_rect(), (Rect{0, 0, 4, 10}));
}

TEST(LayoutContainers, StackSkipsCollapsedChildren) {
    // COLLAPSED consumes no layout space (Table 3.7); HIDDEN participates.
    MockContainer root("root", StackLayout{});
    root.policy<StackLayout>().gap = 1;
    root.policy<StackLayout>().tracks = {Length::fr(1), Length::fr(1),
                                         Length::fr(1)};
    root.add_leaf("a", Size{1, 1});
    MockLeaf& hidden = root.add_leaf("b", Size{1, 1});
    hidden.visibility_ = Visibility::HIDDEN;
    MockLeaf& collapsed = root.add_leaf("c", Size{1, 1});
    collapsed.visibility_ = Visibility::COLLAPSED;
    LayoutContext ctx = fresh_ctx();
    root.measure(ctx, Size{30, 8});
    root.arrange(ctx, Rect{0, 0, 30, 8});
    // Only two tracks share 8 with one gap: 7 cells split 4/3 (leftover in
    // declaration order).
    EXPECT_EQ(root.child(0)->arranged_rect(), (Rect{0, 0, 30, 4}));
    EXPECT_EQ(root.child(1)->arranged_rect(), (Rect{0, 5, 30, 3}));
    EXPECT_EQ(root.child(2)->arranged_rect(), (Rect{0, 0, 0, 0}));
}

TEST(LayoutContainers, StackBoxModelInsetsChildren) {
    // §5.4.4: the container's margin/border/padding inset the content rect
    // that children are arranged in; margin is never painted space.
    MockContainer root("root", StackLayout{});
    root.box.margin = EdgeSizes::uniform(1);
    root.box.border = EdgeSizes::uniform(1);
    root.box.padding = EdgeSizes::symmetric(1, 2);
    root.policy<StackLayout>().tracks = {Length::fill()};
    root.add_leaf("only", Size{3, 3});
    LayoutContext ctx = fresh_ctx();
    root.measure(ctx, Size{40, 20});
    root.arrange(ctx, Rect{0, 0, 40, 20});
    // content = 40x20 inset by 1+1+(2,1) per side -> origin (4,3) 32x14.
    EXPECT_EQ(root.child(0)->arranged_rect(), (Rect{4, 3, 32, 14}));
}

TEST(LayoutContainers, BoxModelCollapseRule) {
    // AVUI-LAY-006: content below one cell -> collapsed; border only, or a
    // single `·` at 1x1.
    const BoxModel box{{}, EdgeSizes::uniform(1), {}};
    const BoxRects dot = resolve_box(Rect{0, 0, 1, 1}, box);
    EXPECT_TRUE(dot.collapsed);
    EXPECT_EQ(dot.presentation, CollapsePresentation::Dot);
    const BoxRects border_only = resolve_box(Rect{0, 0, 4, 2}, box);
    EXPECT_TRUE(border_only.collapsed); // content height 0
    EXPECT_EQ(border_only.presentation, CollapsePresentation::BorderOnly);
    const BoxRects healthy = resolve_box(Rect{0, 0, 4, 3}, box);
    EXPECT_FALSE(healthy.collapsed);
    EXPECT_EQ(healthy.content, (Rect{1, 1, 2, 1}));
    // Margin is outside the painted area entirely.
    const BoxRects margined =
        resolve_box(Rect{0, 0, 10, 10},
                    BoxModel{EdgeSizes::uniform(2), EdgeSizes::uniform(1),
                             EdgeSizes::uniform(1)});
    EXPECT_EQ(margined.bordered, (Rect{2, 2, 6, 6}));
    EXPECT_EQ(margined.content, (Rect{4, 4, 2, 2}));
}

// --- Dock ---

TEST(LayoutContainers, DockGolden) {
    // Top bar (intrinsic height 2), left rail (intrinsic width 3), last
    // child fills the remainder (Table 5.6).
    MockContainer root("root", DockLayout{});
    root.policy<DockLayout>().edges = {DockEdge::Top, DockEdge::Left};
    root.add_leaf("topbar", Size{9, 2});
    root.add_leaf("rail", Size{3, 9});
    root.add_leaf("main", Size{9, 9});
    LayoutContext ctx = fresh_ctx();
    root.measure(ctx, Size{40, 10});
    root.arrange(ctx, Rect{0, 0, 40, 10});
    EXPECT_EQ(root.child(0)->arranged_rect(), (Rect{0, 0, 40, 2}));
    EXPECT_EQ(root.child(1)->arranged_rect(), (Rect{0, 2, 3, 8}));
    EXPECT_EQ(root.child(2)->arranged_rect(), (Rect{3, 2, 37, 8}));
}

TEST(LayoutContainers, DockBottomRightDeclarationOrder) {
    MockContainer root("root", DockLayout{});
    root.policy<DockLayout>().edges = {DockEdge::Bottom, DockEdge::Right,
                                       DockEdge::Fill};
    root.add_leaf("status", Size{9, 1});
    root.add_leaf("gutter", Size{2, 9});
    root.add_leaf("body", Size{9, 9});
    LayoutContext ctx = fresh_ctx();
    root.measure(ctx, Size{20, 6});
    root.arrange(ctx, Rect{0, 0, 20, 6});
    EXPECT_EQ(root.child(0)->arranged_rect(), (Rect{0, 5, 20, 1}));
    EXPECT_EQ(root.child(1)->arranged_rect(), (Rect{18, 0, 2, 5}));
    EXPECT_EQ(root.child(2)->arranged_rect(), (Rect{0, 0, 18, 5}));
}

TEST(LayoutContainers, DockConfiguredExtent) {
    // Configured percent resolves against the REMAINING extent at claim
    // time: the top band docks on the vertical axis, percent(25) of 20 = 5.
    MockContainer root("root", DockLayout{});
    root.policy<DockLayout>().edges = {DockEdge::Top, DockEdge::Fill};
    root.policy<DockLayout>().extents = {Length::percent(25), Length::auto_()};
    root.add_leaf("band", Size{9, 9});
    root.add_leaf("body", Size{9, 9});
    LayoutContext ctx = fresh_ctx();
    root.measure(ctx, Size{40, 20});
    root.arrange(ctx, Rect{0, 0, 40, 20});
    EXPECT_EQ(root.child(0)->arranged_rect(), (Rect{0, 0, 40, 5}));
    EXPECT_EQ(root.child(1)->arranged_rect(), (Rect{0, 5, 40, 15}));
}

TEST(LayoutContainers, DockClampsOverclaim) {
    MockContainer root("root", DockLayout{});
    root.policy<DockLayout>().edges = {DockEdge::Top, DockEdge::Top};
    root.add_leaf("a", Size{9, 8});
    root.add_leaf("b", Size{9, 8});
    LayoutContext ctx = fresh_ctx();
    root.measure(ctx, Size{40, 10});
    root.arrange(ctx, Rect{0, 0, 40, 10});
    // a claims 8 of 10; b clamps to the residue of 2.
    EXPECT_EQ(root.child(0)->arranged_rect(), (Rect{0, 0, 40, 8}));
    EXPECT_EQ(root.child(1)->arranged_rect(), (Rect{0, 8, 40, 2}));
}

// --- Overlay / absolute ---

TEST(LayoutContainers, OverlayGolden) {
    MockContainer root("root", OverlayLayout{});
    root.policy<OverlayLayout>().placements = {
        OverlayLayout::Placement{Point{2, 1}, Size{10, 3}},
        OverlayLayout::Placement{Point{35, 8}, Size{10, 5}}, // clipped
    };
    root.add_leaf("panel", Size{10, 3});
    root.add_leaf("corner", Size{10, 5});
    LayoutContext ctx = fresh_ctx();
    root.measure(ctx, Size{40, 10});
    root.arrange(ctx, Rect{0, 0, 40, 10});
    // No negotiation: declared geometry clipped to the parent (Table 5.6).
    EXPECT_EQ(root.child(0)->arranged_rect(), (Rect{2, 1, 10, 3}));
    EXPECT_EQ(root.child(1)->arranged_rect(), (Rect{35, 8, 5, 2}));
}

TEST(LayoutContainers, OverlayDefaultPlacementIsFullContent) {
    MockContainer root("root", OverlayLayout{});
    root.add_leaf("backdrop", Size{1, 1});
    LayoutContext ctx = fresh_ctx();
    root.measure(ctx, Size{30, 7});
    root.arrange(ctx, Rect{0, 0, 30, 7});
    EXPECT_EQ(root.child(0)->arranged_rect(), (Rect{0, 0, 30, 7}));
}

// --- Scroll view ---

TEST(LayoutContainers, ScrollViewGolden) {
    // One child at its full intrinsic extent inside the clipped viewport;
    // offsets in cells (Table 5.6).
    MockContainer root("root", ScrollLayout{});
    root.add_leaf("log", Size{60, 100});
    LayoutContext ctx = fresh_ctx();
    root.measure(ctx, Size{40, 10});
    root.arrange(ctx, Rect{0, 0, 40, 10});
    EXPECT_EQ(root.child(0)->arranged_rect(), (Rect{0, 0, 40, 100}));

    root.policy<ScrollLayout>().set_offsets(0, 25);
    root.measure(ctx, Size{40, 10});
    root.arrange(ctx, Rect{0, 0, 40, 10});
    EXPECT_EQ(root.child(0)->arranged_rect(), (Rect{0, -25, 40, 100}));

    // Offsets clamp to [0, extent - viewport].
    root.policy<ScrollLayout>().set_offsets(0, 9999);
    root.arrange(ctx, Rect{0, 0, 40, 10});
    EXPECT_EQ(root.child(0)->arranged_rect(), (Rect{0, -90, 40, 100}));
}

TEST(LayoutContainers, ScrollViewHorizontalUnclamped) {
    MockContainer root("root", ScrollLayout{});
    root.policy<ScrollLayout>().scroll_x = true;
    root.policy<ScrollLayout>().scroll_y = false;
    MockLeaf& wide = root.add_leaf("wide", Size{200, 3});
    LayoutContext ctx = fresh_ctx();
    root.measure(ctx, Size{40, 10});
    root.arrange(ctx, Rect{0, 0, 40, 10});
    EXPECT_EQ(wide.arranged_rect(), (Rect{0, 0, 200, 10}));
    // The scrolled axis is measured without the viewport clamp (Table 5.6).
    EXPECT_EQ(wide.last_constraint.width, ScrollLayout::kScrolledAxisExtent);
    EXPECT_EQ(wide.last_constraint.height, 10);
}

// --- Flex (staged-1.0, AVUI-LAY-011) ---

TEST(LayoutContainers, FlexGrowUsesDeterministicIntegerWeights) {
    MockContainer root("root", FlexLayout{});
    root.policy<FlexLayout>().gap = 1;
    root.policy<FlexLayout>().items = {
        FlexItem{1, 1, FlexAlign::Auto},
        FlexItem{2, 1, FlexAlign::Auto},
        FlexItem{0, 1, FlexAlign::Auto},
    };
    root.add_leaf("one", Size{3, 1});
    root.add_leaf("two", Size{3, 1});
    root.add_leaf("fixed", Size{3, 1});

    LayoutContext ctx = fresh_ctx();
    root.measure(ctx, Size{20, 4});
    root.arrange(ctx, Rect{0, 0, 20, 4});

    EXPECT_EQ(root.child(0)->arranged_rect(), (Rect{0, 0, 6, 4}));
    EXPECT_EQ(root.child(1)->arranged_rect(), (Rect{7, 0, 9, 4}));
    EXPECT_EQ(root.child(2)->arranged_rect(), (Rect{17, 0, 3, 4}));
}

TEST(LayoutContainers, FlexShrinkWeightsAndZeroShrinkLast) {
    MockContainer root("root", FlexLayout{});
    root.policy<FlexLayout>().items = {
        FlexItem{0, 1, FlexAlign::Auto},
        FlexItem{0, 3, FlexAlign::Auto},
        FlexItem{0, 0, FlexAlign::Auto},
    };
    root.add_leaf("one", Size{8, 1});
    root.add_leaf("two", Size{8, 1});
    root.add_leaf("last", Size{4, 1});

    LayoutContext ctx = fresh_ctx();
    root.measure(ctx, Size{12, 2});
    root.arrange(ctx, Rect{0, 0, 12, 2});

    EXPECT_EQ(root.child(0)->arranged_rect(), (Rect{0, 0, 6, 2}));
    EXPECT_EQ(root.child(1)->arranged_rect(), (Rect{6, 0, 2, 2}));
    EXPECT_EQ(root.child(2)->arranged_rect(), (Rect{8, 0, 4, 2}));
}

TEST(LayoutContainers, FlexAlignmentAndCollapsedChild) {
    MockContainer root("root", FlexLayout{});
    root.policy<FlexLayout>().justify = FlexJustify::Center;
    root.policy<FlexLayout>().align_items = FlexAlign::End;
    root.policy<FlexLayout>().items = {
        FlexItem{0, 1, FlexAlign::Center},
        FlexItem{},
        FlexItem{},
    };
    root.add_leaf("centered", Size{3, 2});
    MockLeaf& collapsed = root.add_leaf("gone", Size{9, 9});
    collapsed.visibility_ = Visibility::COLLAPSED;
    root.add_leaf("ended", Size{3, 1});

    LayoutContext ctx = fresh_ctx();
    root.measure(ctx, Size{20, 6});
    root.arrange(ctx, Rect{0, 0, 20, 6});

    EXPECT_EQ(root.child(0)->arranged_rect(), (Rect{7, 2, 3, 2}));
    EXPECT_EQ(root.child(1)->arranged_rect(), (Rect{0, 0, 0, 0}));
    EXPECT_EQ(root.child(2)->arranged_rect(), (Rect{10, 5, 3, 1}));
}

TEST(LayoutContainers, FlexWeightedExtentsAreSumExactAndMonotone) {
    std::vector<std::int32_t> previous(3, 0);
    for (std::int32_t available = 1; available <= 48; ++available) {
        MockContainer root("root", FlexLayout{});
        root.policy<FlexLayout>().items = {
            FlexItem{1, 1, FlexAlign::Auto},
            FlexItem{3, 3, FlexAlign::Auto},
            FlexItem{1, 0, FlexAlign::Auto},
        };
        for (const std::int32_t basis : {8, 8, 4}) {
            MockLeaf& child = root.add_leaf("child", Size{basis, 1});
            child.measure_fn = [basis](Size, const MockLeaf&) {
                return Size{basis, 1};
            };
        }
        LayoutContext ctx = fresh_ctx();
        root.measure(ctx, Size{available, 1});
        root.arrange(ctx, Rect{0, 0, available, 1});

        std::int32_t sum = 0;
        for (std::size_t index = 0; index < 3; ++index) {
            const std::int32_t extent =
                root.child(index)->arranged_rect().size.width;
            sum += extent;
            EXPECT_GE(extent, previous[index])
                << "child " << index << " shrank at width " << available;
            previous[index] = extent;
        }
        EXPECT_EQ(sum, available);
    }
}

// --- Grid (staged-1.0, AVUI-LAY-011) ---

TEST(LayoutContainers, GridTrackMatrixAndImplicitRowMajorPlacement) {
    MockContainer root("root", GridLayout{});
    root.policy<GridLayout>().columns = {Length::cells(5), Length::fr(1)};
    root.policy<GridLayout>().rows = {Length::cells(2), Length::fr(1)};
    root.policy<GridLayout>().column_gap = 1;
    root.policy<GridLayout>().row_gap = 1;
    for (const char* id : {"a", "b", "c", "d"}) {
        root.add_leaf(id, Size{1, 1});
    }

    LayoutContext ctx = fresh_ctx();
    root.measure(ctx, Size{20, 10});
    root.arrange(ctx, Rect{0, 0, 20, 10});

    EXPECT_EQ(root.child(0)->arranged_rect(), (Rect{0, 0, 5, 2}));
    EXPECT_EQ(root.child(1)->arranged_rect(), (Rect{6, 0, 14, 2}));
    EXPECT_EQ(root.child(2)->arranged_rect(), (Rect{0, 3, 5, 7}));
    EXPECT_EQ(root.child(3)->arranged_rect(), (Rect{6, 3, 14, 7}));
}

TEST(LayoutContainers, GridSpanResidueFollowsTrackDeclarationOrder) {
    MockContainer root("root", GridLayout{});
    root.policy<GridLayout>().columns = {
        Length::auto_(), Length::auto_(), Length::auto_()};
    root.policy<GridLayout>().rows = {Length::auto_()};
    root.policy<GridLayout>().placements = {
        GridPlacement{0, 0, 1, 3},
    };
    MockLeaf& spanning = root.add_leaf("span", Size{7, 2});

    LayoutContext ctx = fresh_ctx();
    EXPECT_EQ(root.measure(ctx, Size{7, 2}), (Size{7, 2}));
    root.arrange(ctx, Rect{0, 0, 7, 2});

    EXPECT_EQ(spanning.arranged_rect(), (Rect{0, 0, 7, 2}));
    // Exact span constraint proves the first measure was followed by the
    // arrangement-equivalent measurement pass.
    EXPECT_EQ(spanning.last_constraint, (Size{7, 2}));
}

TEST(LayoutContainers, GridExplicitSpanAndInspectionRecords) {
    MockContainer root("root", GridLayout{});
    root.policy<GridLayout>().columns = {Length::cells(3), Length::fr(1),
                                         Length::cells(2)};
    root.policy<GridLayout>().rows = {Length::cells(1), Length::fr(1)};
    root.policy<GridLayout>().placements = {
        GridPlacement{0, 0, 1, 3}, GridPlacement{1, 1, 1, 2}};
    root.add_leaf("header", Size{8, 1});
    root.add_leaf("body", Size{4, 2});
    LayoutRecorder recorder;
    LayoutContext ctx = fresh_ctx(&recorder);

    root.measure(ctx, Size{12, 5});
    root.arrange(ctx, Rect{2, 3, 12, 5});

    EXPECT_EQ(root.child(0)->arranged_rect(), (Rect{2, 3, 12, 1}));
    EXPECT_EQ(root.child(1)->arranged_rect(), (Rect{5, 4, 9, 4}));
    ASSERT_EQ(recorder.records().size(), 2u);
    EXPECT_EQ(recorder.records()[0].arranged_by, "grid");
    EXPECT_EQ(recorder.records()[1].constraint, (Size{9, 4}));
}

TEST(LayoutContainers, GridRejectsZeroAndUnboundedSpans) {
    LayoutContext ctx = fresh_ctx();
    MockContainer zero("zero", GridLayout{});
    zero.policy<GridLayout>().placements = {GridPlacement{0, 0, 0, 1}};
    zero.add_leaf("child", Size{1, 1});
    EXPECT_THROW(zero.measure(ctx, Size{10, 10}), std::invalid_argument);

    MockContainer huge("huge", GridLayout{});
    huge.policy<GridLayout>().placements = {GridPlacement{4096, 0, 1, 1}};
    huge.add_leaf("child", Size{1, 1});
    EXPECT_THROW(huge.measure(ctx, Size{10, 10}), std::invalid_argument);
}

// --- Frame / panel (staged-1.0, AVUI-LAY-011) ---

TEST(LayoutContainers, FrameUsesBoxModelForItsSingleContentChild) {
    MockContainer root("root", FrameLayout{});
    root.box.border = EdgeSizes::uniform(1);
    root.box.padding = EdgeSizes::symmetric(1, 2);
    MockLeaf& child = root.add_leaf("content", Size{5, 2});
    LayoutRecorder recorder;
    LayoutContext ctx = fresh_ctx(&recorder);

    EXPECT_EQ(root.measure(ctx, Size{20, 10}), (Size{11, 6}));
    root.arrange(ctx, Rect{3, 4, 20, 10});

    EXPECT_EQ(child.last_constraint, (Size{14, 6}));
    EXPECT_EQ(child.arranged_rect(), (Rect{6, 6, 14, 6}));
    ASSERT_EQ(recorder.records().size(), 1u);
    EXPECT_EQ(recorder.records()[0].arranged_by, "frame");
    EXPECT_EQ(recorder.records()[0].constraint, (Size{14, 6}));
}

TEST(LayoutContainers, FrameRejectsASecondContentChild) {
    MockContainer root("root", FrameLayout{});
    root.add_leaf("first", Size{1, 1});
    root.add_leaf("second", Size{1, 1});
    LayoutContext ctx = fresh_ctx();

    EXPECT_THROW(root.measure(ctx, Size{10, 5}), std::invalid_argument);
    EXPECT_THROW(root.arrange(ctx, Rect{0, 0, 10, 5}),
                 std::invalid_argument);
}

// --- Tabs / view stack (staged-1.0, AVUI-LAY-011) ---

TEST(LayoutContainers, ViewStackMeasuresAndArrangesOnlyItsActiveChild) {
    MockContainer root("root", ViewStackLayout{});
    root.box.padding = EdgeSizes::uniform(1);
    MockLeaf& first = root.add_leaf("first", Size{3, 2});
    MockLeaf& second = root.add_leaf("second", Size{7, 4});
    root.policy<ViewStackLayout>().active_index = 1;
    LayoutRecorder recorder;
    LayoutContext ctx = fresh_ctx(&recorder);

    EXPECT_EQ(root.measure(ctx, Size{12, 8}), (Size{9, 6}));
    EXPECT_EQ(first.last_constraint, Size{});
    EXPECT_EQ(second.last_constraint, (Size{10, 6}));
    root.arrange(ctx, Rect{2, 3, 12, 8});

    EXPECT_EQ(first.arranged_rect(), (Rect{3, 4, 0, 0}));
    EXPECT_EQ(second.arranged_rect(), (Rect{3, 4, 10, 6}));
    ASSERT_EQ(recorder.records().size(), 2u);
    EXPECT_EQ(recorder.records()[0].arranged_by, "view-stack-inactive");
    EXPECT_EQ(recorder.records()[1].arranged_by, "view-stack");
}

TEST(LayoutContainers, ViewStackRejectsAnOutOfRangeSelection) {
    MockContainer root("root", ViewStackLayout{});
    root.add_leaf("only", Size{1, 1});
    root.policy<ViewStackLayout>().active_index = 1;
    LayoutContext ctx = fresh_ctx();

    EXPECT_THROW(root.measure(ctx, Size{5, 3}), std::invalid_argument);
    EXPECT_THROW(root.arrange(ctx, Rect{0, 0, 5, 3}),
                 std::invalid_argument);
}

// --- Split pane (staged-1.0, AVUI-LAY-011) ---

TEST(LayoutContainers, SplitPaneDistributesWeightedRegionsAndDividers) {
    MockContainer root("root", SplitPaneLayout{});
    root.policy<SplitPaneLayout>().weights = {1, 2, 1};
    root.policy<SplitPaneLayout>().minima = {2, 3, 1};
    MockLeaf& first = root.add_leaf("first", Size{2, 1});
    MockLeaf& second = root.add_leaf("second", Size{3, 2});
    MockLeaf& third = root.add_leaf("third", Size{1, 1});
    LayoutRecorder recorder;
    LayoutContext ctx = fresh_ctx(&recorder);

    EXPECT_EQ(root.measure(ctx, Size{18, 4}), (Size{8, 2}));
    root.arrange(ctx, Rect{2, 3, 18, 4});

    EXPECT_EQ(first.arranged_rect(), (Rect{2, 3, 4, 4}));
    EXPECT_EQ(second.arranged_rect(), (Rect{7, 3, 8, 4}));
    EXPECT_EQ(third.arranged_rect(), (Rect{16, 3, 4, 4}));
    EXPECT_EQ(root.policy<SplitPaneLayout>().divider_rects(),
              (std::vector<Rect>{Rect{6, 3, 1, 4}, Rect{15, 3, 1, 4}}));
    ASSERT_EQ(recorder.records().size(), 3u);
    EXPECT_EQ(recorder.records()[0].arranged_by, "split");
    EXPECT_EQ(recorder.records()[1].constraint, (Size{8, 4}));
}

TEST(LayoutContainers, SplitPaneHonorsMinimaAndSupportsVerticalAxis) {
    SplitPaneLayout policy;
    policy.axis = Axis::Vertical;
    policy.weights = {9, 1};
    policy.minima = {2, 4};
    MockContainer root("root", policy);
    MockLeaf& top = root.add_leaf("top", Size{3, 2});
    MockLeaf& bottom = root.add_leaf("bottom", Size{5, 4});
    LayoutContext ctx = fresh_ctx();

    root.measure(ctx, Size{7, 11});
    root.arrange(ctx, Rect{0, 0, 7, 11});

    EXPECT_EQ(top.arranged_rect(), (Rect{0, 0, 7, 6}));
    EXPECT_EQ(bottom.arranged_rect(), (Rect{0, 7, 7, 4}));
    ASSERT_EQ(root.policy<SplitPaneLayout>().divider_rects().size(), 1u);
    EXPECT_EQ(root.policy<SplitPaneLayout>().divider_rects()[0],
              (Rect{0, 6, 7, 1}));
}

TEST(LayoutContainers, SplitPaneDividerResizePersistsExactIntegerCells) {
    MockContainer root("root", SplitPaneLayout{});
    root.policy<SplitPaneLayout>().weights = {1, 1, 1};
    root.policy<SplitPaneLayout>().minima = {2, 3, 2};
    MockLeaf& first = root.add_leaf("first", Size{1, 1});
    MockLeaf& second = root.add_leaf("second", Size{1, 1});
    MockLeaf& third = root.add_leaf("third", Size{1, 1});
    LayoutContext ctx = fresh_ctx();
    root.measure(ctx, Size{20, 2});
    root.arrange(ctx, Rect{0, 0, 20, 2});
    ASSERT_EQ(first.arranged_rect().size.width, 6);
    ASSERT_EQ(second.arranged_rect().size.width, 6);
    ASSERT_EQ(third.arranged_rect().size.width, 6);

    EXPECT_TRUE(root.policy<SplitPaneLayout>().resize_divider(0, 3));
    root.measure(ctx, Size{20, 2});
    root.arrange(ctx, Rect{0, 0, 20, 2});
    EXPECT_EQ(first.arranged_rect().size.width, 9);
    EXPECT_EQ(second.arranged_rect().size.width, 3);
    EXPECT_EQ(third.arranged_rect().size.width, 6);

    // The second region is at its minimum, so a farther rightward drag is a
    // no-op and does not corrupt the persisted ratio.
    EXPECT_FALSE(root.policy<SplitPaneLayout>().resize_divider(0, 20));
    EXPECT_EQ(root.policy<SplitPaneLayout>().weights,
              (std::vector<std::int32_t>{9, 3, 6}));
}

TEST(LayoutContainers, SplitPaneRejectsInvalidShapeAndBounds) {
    LayoutContext ctx = fresh_ctx();
    MockContainer empty("empty", SplitPaneLayout{});
    EXPECT_THROW(empty.measure(ctx, Size{8, 2}), std::invalid_argument);
    EXPECT_THROW(empty.arrange(ctx, Rect{0, 0, 8, 2}),
                 std::invalid_argument);

    MockContainer one("one", SplitPaneLayout{});
    one.add_leaf("only", Size{1, 1});
    EXPECT_THROW(one.measure(ctx, Size{8, 2}), std::invalid_argument);
    EXPECT_THROW(one.arrange(ctx, Rect{0, 0, 8, 2}),
                 std::invalid_argument);

    MockContainer bad("bad", SplitPaneLayout{});
    bad.policy<SplitPaneLayout>().weights = {0, 1};
    bad.add_leaf("a", Size{1, 1});
    bad.add_leaf("b", Size{1, 1});
    EXPECT_THROW(bad.measure(ctx, Size{8, 2}), std::invalid_argument);
}

// --- Overflow policy decisions (§5.4.5, AVUI-LAY-008) ---

TEST(LayoutOverflow, ClipIsDefaultAndRecorded) {
    MockLeaf leaf("w", Size{50, 1}); // measured wider than arranged
    LayoutRecorder rec;
    LayoutContext ctx = fresh_ctx(&rec);
    leaf.measure(ctx, Size{50, 1});
    leaf.arrange(ctx, Rect{0, 0, 10, 1});
    const OverflowDecision d =
        resolve_overflow(leaf.overflow_policy(Axis::Horizontal),
                         leaf.overflow_policy(Axis::Vertical),
                         leaf.measured_size(), Size{10, 1});
    EXPECT_TRUE(d.overflow_x);
    EXPECT_TRUE(d.clipped_x);
    EXPECT_FALSE(d.error);
}

TEST(LayoutOverflow, AllSixPolicies) {
    const Size measured{50, 3}, arranged{10, 1};
    // clip (default)
    EXPECT_TRUE(resolve_overflow(OverflowPolicy::Clip, OverflowPolicy::Clip,
                                 measured, arranged)
                    .clipped_x);
    // wrap: horizontal overflow reflows into height (§5.3.3, AVUI-LAY-005)
    {
        const OverflowDecision d = resolve_overflow(
            OverflowPolicy::Wrap, OverflowPolicy::Wrap, measured, arranged);
        EXPECT_TRUE(d.reflowed);
        EXPECT_FALSE(d.clipped_x);
        EXPECT_TRUE(d.clipped_y); // residual vertical overflow hard-clips
    }
    // ellipsis: grapheme-boundary truncation with a placement marker
    {
        const OverflowDecision d =
            resolve_overflow(OverflowPolicy::Ellipsis, OverflowPolicy::Clip,
                             measured, arranged, EllipsisPlacement::Middle);
        EXPECT_TRUE(d.ellipsis_x);
        EXPECT_EQ(d.ellipsis_placement, EllipsisPlacement::Middle);
        EXPECT_FALSE(d.clipped_x);
    }
    // scroll: viewport offset within a scroll view
    {
        const OverflowDecision d = resolve_overflow(
            OverflowPolicy::Scroll, OverflowPolicy::Scroll, measured, arranged);
        EXPECT_TRUE(d.scrolled);
        EXPECT_FALSE(d.clipped_x);
    }
    // marquee: scheduler-driven at paint; reduced motion -> static ellipsis
    // (AVUI-TXT-007).
    {
        const OverflowDecision moving =
            resolve_overflow(OverflowPolicy::Marquee, OverflowPolicy::Clip,
                             measured, arranged);
        EXPECT_FALSE(moving.ellipsis_x);
        EXPECT_FALSE(moving.marquee_static);
        const OverflowDecision reduced =
            resolve_overflow(OverflowPolicy::Marquee, OverflowPolicy::Clip,
                             measured, arranged, EllipsisPlacement::End,
                             /*reduced_motion=*/true);
        EXPECT_TRUE(reduced.marquee_static);
        EXPECT_TRUE(reduced.ellipsis_x);
    }
    // strict-error: diagnostic surfaced (file 14), geometry still clipped
    {
        const OverflowDecision d =
            resolve_overflow(OverflowPolicy::StrictError, OverflowPolicy::Clip,
                             measured, arranged);
        EXPECT_TRUE(d.error);
        EXPECT_FALSE(d.detail.empty());
        EXPECT_TRUE(d.clipped_x);
    }
    // No overflow -> no action regardless of policy.
    const OverflowDecision none = resolve_overflow(
        OverflowPolicy::StrictError, OverflowPolicy::StrictError, Size{5, 1},
        Size{10, 1});
    EXPECT_FALSE(none.overflowed());
    EXPECT_FALSE(none.error);
    EXPECT_FALSE(none.clipped_x);
}

TEST(LayoutOverflow, PolicySpellingRoundTrip) {
    for (const char* s :
         {"clip", "wrap", "ellipsis", "scroll", "marquee", "strict-error"}) {
        OverflowPolicy p;
        ASSERT_TRUE(overflow_policy_from_string(s, p));
        EXPECT_STREQ(to_string(p), s);
    }
    OverflowPolicy p;
    EXPECT_FALSE(overflow_policy_from_string("truncate", p));
}

TEST(LayoutOverflow, PolicyDecisionLandsInInspectionRecord) {
    MockContainer root("root", StackLayout{});
    root.policy<StackLayout>().tracks = {Length::cells(1)};
    MockLeaf& wide = root.add_leaf("wide", Size{50, 1});
    wide.policy_x = OverflowPolicy::Ellipsis;
    // An honest intrinsic that exceeds the arranged cross extent (the
    // measure constraint is 1 cell on the track axis).
    wide.measure_fn = [](Size, const MockLeaf&) { return Size{50, 1}; };
    LayoutRecorder rec;
    LayoutContext ctx = fresh_ctx(&rec);
    root.measure(ctx, Size{10, 5});
    root.arrange(ctx, Rect{0, 0, 10, 5});
    ASSERT_EQ(rec.records().size(), 1u);
    const LayoutRecord& r = rec.records().front();
    EXPECT_EQ(r.overflow.policy_x, OverflowPolicy::Ellipsis);
    EXPECT_TRUE(r.overflow.overflow_x);
    EXPECT_TRUE(r.overflow.ellipsis_x);
}

} // namespace
} // namespace avui::layout::test
