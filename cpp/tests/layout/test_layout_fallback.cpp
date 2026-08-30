// Too-small fallback tests (§5.4.4, AVUI-LAY-006/007): the layout.min_size
// boundary (default 20x5), centered-message geometry, the widget collapse
// rule + once-per-epoch `widget.collapsed` discipline, and the pipeline's
// opt-in fallback branch.
#include <gtest/gtest.h>

#include <algorithm>
#include <memory>
#include <string>
#include <vector>

#include <avui/backend/headless.hpp>
#include <avui/layout/engine.hpp>
#include <avui/layout/fallback.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/scheduler.hpp>

#include "mock_layout_node.hpp"

namespace {

using avui::Point;
using avui::Rect;
using avui::Size;
using avui::Style;
using avui::VirtualClock;
using avui::backend::HeadlessBackend;
using avui::layout::CollapseTracker;
using avui::layout::LayoutContext;
using avui::layout::LayoutEngine;
using avui::layout::LayoutResult;
using avui::render::FramePipeline;
using avui::render::Paintable;
using avui::Painter;
using avui::render::PipelineConfig;

TEST(LayoutFallback, MinSizeBoundary) {
    // Below layout.min_size (default 20x5) in either dimension (AVUI-LAY-007).
    EXPECT_TRUE(avui::layout::below_min_size(Size{19, 5}));
    EXPECT_TRUE(avui::layout::below_min_size(Size{20, 4}));
    EXPECT_TRUE(avui::layout::below_min_size(Size{19, 4}));
    EXPECT_FALSE(avui::layout::below_min_size(Size{20, 5}));
    EXPECT_FALSE(avui::layout::below_min_size(Size{80, 24}));
    // Custom minima.
    EXPECT_TRUE(avui::layout::below_min_size(Size{9, 9}, Size{10, 10}));
    EXPECT_FALSE(avui::layout::below_min_size(Size{10, 10}, Size{10, 10}));
}

TEST(LayoutFallback, CenteredMessageGeometry) {
    // 20x5 viewport: the 18-cell message centers at (1, 2).
    const Rect r = avui::layout::centered_message_rect(
        Size{20, 5},
        static_cast<std::int32_t>(avui::layout::kTooSmallMessage.size()));
    EXPECT_EQ(r, (Rect{1, 2, 18, 1}));
    // A viewport narrower than the message shows a clipped prefix at the
    // vertical middle.
    const Rect narrow = avui::layout::centered_message_rect(Size{10, 3}, 18);
    EXPECT_EQ(narrow, (Rect{0, 1, 10, 1}));
    EXPECT_EQ(avui::layout::centered_message_rect(Size{0, 5}, 18).size,
              (Size{0, 0}));
}

TEST(LayoutFallback, CollapseEventOncePerEpoch) {
    // AVUI-LAY-006: `widget.collapsed` once per geometry epoch, not per frame.
    CollapseTracker tracker;
    EXPECT_TRUE(tracker.note("w", /*epoch=*/7, true));
    EXPECT_FALSE(tracker.note("w", 7, true)); // same epoch: already reported
    EXPECT_FALSE(tracker.note("w", 7, false)); // healthy: never
    EXPECT_TRUE(tracker.note("w", 8, true));  // next epoch: again
    EXPECT_TRUE(tracker.note("other", 8, true));
}

TEST(LayoutFallback, EngineGatesOnMinSize) {
    avui::layout::test::MockContainer root("root", avui::layout::StackLayout{});
    root.add_leaf("a", Size{3, 3});
    LayoutEngine engine; // default min_size = 20x5
    LayoutContext ctx;
    ctx.epoch = 1;
    LayoutResult small = engine.run(ctx, root, Size{19, 5});
    EXPECT_TRUE(small.too_small);
    EXPECT_EQ(small.passes, 0u); // layout does not run at all
    LayoutResult ok = engine.run(ctx, root, Size{20, 5});
    EXPECT_FALSE(ok.too_small);
    EXPECT_TRUE(ok.settled);
}

// Minimal paintable for the pipeline fallback test.
class TextNode : public Paintable {
public:
    explicit TextNode(std::string text) : text_(std::move(text)) {}
    Size measure(Size available) override {
        return Size{std::min<std::int32_t>(
                        static_cast<std::int32_t>(text_.size()), available.width),
                    1};
    }
    void arrange(Rect) override {}
    void paint(Painter& p) const override {
        ++paints;
        p.write_text(Point{0, 0}, text_, Style{});
    }
    mutable int paints = 0;

private:
    std::string text_;
};

TEST(LayoutFallback, PipelineSuspendsPaintingBelowMinSize) {
    VirtualClock clock;
    HeadlessBackend backend{HeadlessBackend::Config{Size{20, 5}}};
    PipelineConfig config;
    config.min_size = avui::layout::kDefaultMinSize;
    FramePipeline pipeline{backend, clock, config};
    backend.initialize();

    auto* node = new TextNode("hello");
    pipeline.mount("main/label", std::unique_ptr<Paintable>(node));
    const auto m1 = pipeline.render_frame();
    ASSERT_TRUE(m1.has_value());
    EXPECT_FALSE(m1->too_small);
    EXPECT_EQ(node->paints, 1);

    // Shrink below the minimum: normal painting suspends and the centered
    // too-small message is committed instead (AVUI-LAY-007).
    clock.advance_ms(100);
    backend.resize(Size{19, 4});
    const auto m2 = pipeline.render_frame();
    ASSERT_TRUE(m2.has_value());
    EXPECT_TRUE(m2->too_small);
    EXPECT_TRUE(m2->commit_succeeded);
    EXPECT_EQ(node->paints, 1); // the node was never measured/arranged/painted
    const std::string small_frame = backend.plain_text(
        HeadlessBackend::TrailingSpacePolicy::Preserve);
    // 4 rows, and the centered message sits on the middle row (y=1).
    EXPECT_EQ(std::count(small_frame.begin(), small_frame.end(), '\n'), 3);
    const std::string row1 =
        small_frame.substr(small_frame.find('\n') + 1, 19);
    EXPECT_NE(row1.find("terminal too small"), std::string::npos);

    // Recovery resumes with a full correct frame (AVUI-LAY-007).
    clock.advance_ms(100);
    backend.resize(Size{20, 5});
    const auto m3 = pipeline.render_frame();
    ASSERT_TRUE(m3.has_value());
    EXPECT_FALSE(m3->too_small);
    EXPECT_EQ(node->paints, 2);
    const std::string recovered = backend.plain_text();
    EXPECT_NE(recovered.find("hello"), std::string::npos);
    EXPECT_EQ(recovered.find("terminal too small"), std::string::npos);
}

TEST(LayoutFallback, EngineCollectsCollapsedWidgets) {
    // A leaf whose box model collapses its content rect sets the too-small
    // flag; the engine reports it once per epoch via the collapse sink.
    avui::layout::test::MockContainer root("root", avui::layout::StackLayout{});
    root.policy<avui::layout::StackLayout>().tracks = {
        avui::layout::Length::cells(1)};
    auto& leaf = root.add_leaf("tiny", Size{5, 5});
    leaf.box.border = avui::layout::EdgeSizes::uniform(1);
    std::vector<std::pair<std::string, std::uint64_t>> collapsed_events;
    LayoutEngine engine;
    engine.set_collapse_sink([&](const std::string& id, std::uint64_t epoch) {
        collapsed_events.emplace_back(id, epoch);
    });
    LayoutContext ctx;
    ctx.epoch = 3;
    LayoutResult r = engine.run(ctx, root, Size{30, 10});
    EXPECT_TRUE(r.settled);
    // The leaf's frame is 30x1; border 1 per side leaves no content cell.
    ASSERT_EQ(r.collapsed_nodes, std::vector<std::string>{"tiny"});
    EXPECT_EQ(collapsed_events,
              (std::vector<std::pair<std::string, std::uint64_t>>{
                  {"tiny", 3}}));
    // Re-running in the same epoch does not re-report.
    LayoutResult again = engine.run(ctx, root, Size{30, 10});
    EXPECT_TRUE(again.collapsed_nodes.empty());
    EXPECT_EQ(collapsed_events.size(), 1u);
    // A new geometry epoch reports the still-collapsed widget again and
    // carries that exact epoch through the sink.
    ctx.epoch = 4;
    LayoutResult next_epoch = engine.run(ctx, root, Size{30, 10});
    ASSERT_EQ(next_epoch.collapsed_nodes,
              std::vector<std::string>{"tiny"});
    ASSERT_EQ(collapsed_events.size(), 2u);
    EXPECT_EQ(collapsed_events.back(),
              (std::pair<std::string, std::uint64_t>{"tiny", 4}));
}

TEST(LayoutFallback, CollapseSinkCanDetachItselfSafely) {
    avui::layout::test::MockContainer root("root", avui::layout::StackLayout{});
    root.policy<avui::layout::StackLayout>().tracks = {
        avui::layout::Length::cells(1)};
    auto& leaf = root.add_leaf("tiny", Size{5, 5});
    leaf.box.border = avui::layout::EdgeSizes::uniform(1);

    LayoutEngine engine;
    int calls = 0;
    engine.set_collapse_sink([&](const std::string&, std::uint64_t) {
        engine.set_collapse_sink({});
        ++calls;
    });
    LayoutContext context;
    context.epoch = 1;
    EXPECT_EQ(engine.run(context, root, Size{30, 10}).collapsed_nodes,
              std::vector<std::string>{"tiny"});
    context.epoch = 2;
    EXPECT_EQ(engine.run(context, root, Size{30, 10}).collapsed_nodes,
              std::vector<std::string>{"tiny"});
    EXPECT_EQ(calls, 1);
}

} // namespace
