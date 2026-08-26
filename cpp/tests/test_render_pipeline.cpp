// Frame pipeline (AVUI-REN-007/008/012, AVUI-BCK-013): idle = zero work,
// one frame per invalidation, damage accumulation, diff+commit exactness
// against a direct full redraw, committed-canvas advance discipline, metrics
// population, target_fps under virtual time, resize epoch bump.
#include <gtest/gtest.h>

#include <memory>

#include <avui/backend/headless.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/scheduler.hpp>

namespace {

using avui::Cell;
using avui::Canvas;
using avui::Painter;
using avui::Point;
using avui::Rect;
using avui::Size;
using avui::Style;
using avui::VirtualClock;
using avui::backend::HeadlessBackend;
using avui::render::FramePipeline;
using avui::render::Paintable;
using avui::render::PipelineConfig;

// Minimal scripted paintable: writes its text at its point every frame.
class TextNode : public Paintable {
public:
    TextNode(std::string text, Point at) : text_(std::move(text)), at_(at) {}
    void set_text(std::string t) { text_ = std::move(t); }

    Size measure(Size available) override {
        return Size{std::min<std::int32_t>(
                        static_cast<std::int32_t>(text_.size()), available.width),
                    1};
    }
    void arrange(Rect r) override { arranged_ = r; }
    void paint(Painter& p) const override { p.write_text(at_, text_, Style{}); }

    Rect arranged() const { return arranged_; }

private:
    std::string text_;
    Point at_;
    Rect arranged_;
};

struct Fixture {
    VirtualClock clock;
    HeadlessBackend backend{HeadlessBackend::Config{Size{20, 5}}};
    FramePipeline pipeline{backend, clock};
    Fixture() { backend.initialize(); }
};

TEST(RenderPipeline, IdleProducesZeroFrames) {
    Fixture f;
    // No mounts, no damage: no frame, no backend interaction (AVUI-REN-008).
    EXPECT_FALSE(f.pipeline.render_frame().has_value());
    f.clock.advance_ms(1000);
    EXPECT_FALSE(f.pipeline.render_frame().has_value());
    EXPECT_EQ(f.backend.commits_attempted(), 0u);
}

TEST(RenderPipeline, InvalidationProducesExactlyOneFrame) {
    Fixture f;
    auto* node = new TextNode("hello", Point{0, 0});
    f.pipeline.mount("main/label", std::unique_ptr<Paintable>(node));

    const auto m1 = f.pipeline.render_frame();
    ASSERT_TRUE(m1.has_value());
    EXPECT_TRUE(m1->commit_succeeded);
    EXPECT_EQ(f.backend.commits_succeeded(), 1u);
    EXPECT_EQ(node->arranged(), (Rect{0, 0, 20, 5}));
    EXPECT_EQ(f.backend.committed_canvas().cell(Point{0, 0}).grapheme, "h");

    // No new damage: no second frame (past the frame interval).
    f.clock.advance_ms(100);
    EXPECT_FALSE(f.pipeline.render_frame().has_value());
    EXPECT_EQ(f.backend.commits_succeeded(), 1u);
}

TEST(RenderPipeline, DamageAccumulatesAcrossStages) {
    Fixture f; // viewport 20x5
    // Two one-row invalidations two rows apart: bbox {2,1,10,3} = 30 >
    // 1.25 * (10 + 10) = 25, so they stay separate (§5.2.6 rule).
    f.pipeline.invalidate(Rect{2, 1, 10, 1});
    f.pipeline.invalidate(Rect{2, 3, 10, 1});
    EXPECT_EQ(f.pipeline.pending_damage().rects().size(), 2u);
    // A bridging rect merges and cascades into a single rect.
    f.pipeline.invalidate(Rect{2, 2, 10, 1});
    const auto rects = f.pipeline.pending_damage().rects();
    ASSERT_EQ(rects.size(), 1u);
    EXPECT_EQ(rects.front(), (Rect{2, 1, 10, 3}));
}

TEST(RenderPipeline, DiffCommitEqualsDirectRedraw) {
    Fixture f;
    auto* node = new TextNode("abc", Point{3, 2});
    f.pipeline.mount("main/label", std::unique_ptr<Paintable>(node));
    ASSERT_TRUE(f.pipeline.render_frame().has_value());

    f.clock.advance_ms(50);
    node->set_text("axcy");
    f.pipeline.invalidate(Rect{3, 2, 4, 1});
    ASSERT_TRUE(f.pipeline.render_frame().has_value());

    // The committed canvas after the differential transaction equals a
    // canvas painted directly with the same content (AVUI-REN-011
    // exactness, transported through the backend transaction).
    Canvas direct(Size{20, 5});
    Painter painter(direct, Rect{0, 0, 20, 5});
    painter.write_text(Point{3, 2}, "axcy", Style{});
    EXPECT_EQ(f.backend.committed_canvas(), direct);
}

TEST(RenderPipeline, FailedCommitKeepsDiffBase) {
    Fixture f;
    auto* node = new TextNode("one", Point{0, 0});
    f.pipeline.mount("main/label", std::unique_ptr<Paintable>(node));
    ASSERT_TRUE(f.pipeline.render_frame().has_value());

    // Recoverable failure on the next commit (AVUI-BCK-013): the frame is
    // retried and the committed canvas stays at frame 1 (AVUI-REN-012).
    f.clock.advance_ms(50); // past the 30 fps frame interval
    f.backend.fail_next_commits(1);
    node->set_text("tw");
    f.pipeline.invalidate(Rect{0, 0, 3, 1});
    const auto failed = f.pipeline.render_frame();
    ASSERT_TRUE(failed.has_value());
    EXPECT_FALSE(failed->commit_succeeded);
    EXPECT_EQ(f.backend.committed_canvas().cell(Point{0, 0}).grapheme, "o");
    EXPECT_EQ(f.pipeline.frames_committed(), 1u);

    // Retry: damage was re-added, so the very next pass repaints frame 2 —
    // and the diff is relative to frame 1, not the failed frame.
    const auto retried = f.pipeline.render_frame();
    ASSERT_TRUE(retried.has_value());
    EXPECT_TRUE(retried->commit_succeeded);
    EXPECT_EQ(f.backend.committed_canvas().cell(Point{0, 0}).grapheme, "t");
    EXPECT_EQ(f.backend.committed_canvas().cell(Point{1, 0}).grapheme, "w");
    // Frame 1 had 'e' here; frame 2 leaves it blank again.
    EXPECT_EQ(f.backend.committed_canvas().cell(Point{2, 0}).grapheme, " ");
    EXPECT_EQ(f.pipeline.frames_committed(), 2u);
}

TEST(RenderPipeline, MetricsPopulated) {
    Fixture f;
    std::uint64_t app_seq = 100;
    f.pipeline.set_sequence_source([&app_seq] { return ++app_seq; });
    f.pipeline.mount("main/label", std::make_unique<TextNode>("metrics", Point{0, 0}));

    const auto m = f.pipeline.render_frame();
    ASSERT_TRUE(m.has_value());
    EXPECT_EQ(m->seq, 101u); // application sequence domain (§5.2.2)
    EXPECT_EQ(m->epoch, 0u);
    EXPECT_EQ(m->damage_rects, 1u); // full-frame damage: exactly the viewport
    EXPECT_EQ(m->damaged_area, 20 * 5);
    EXPECT_GT(m->cells_written, 0u);
    EXPECT_EQ(m->diff_runs, 1u);
    EXPECT_EQ(m->diff_moves, m->diff_runs);
    EXPECT_TRUE(m->commit_succeeded);
    // Stage timings are populated (zero under VirtualClock by design).
    EXPECT_EQ(m->stages.paint_ms, 0);
    ASSERT_TRUE(f.pipeline.last_metrics().has_value());
    EXPECT_EQ(f.pipeline.last_metrics()->seq, 101u);
}

TEST(RenderPipeline, TargetFpsRespectedUnderVirtualTime) {
    Fixture f; // default target_fps = 30 -> minimum 33 ms between frames
    auto* node = new TextNode("f0", Point{0, 0});
    f.pipeline.mount("main/label", std::unique_ptr<Paintable>(node));
    ASSERT_TRUE(f.pipeline.render_frame().has_value());

    node->set_text("f1");
    f.pipeline.invalidate(Rect{0, 0, 2, 1});
    f.clock.advance_ms(10); // < 33 ms: throttled (AVUI-REN-008)
    EXPECT_FALSE(f.pipeline.render_frame().has_value());
    EXPECT_EQ(f.backend.commits_succeeded(), 1u);

    f.clock.advance_ms(30); // t = 40 >= 33 ms: frame allowed
    EXPECT_TRUE(f.pipeline.render_frame().has_value());
    EXPECT_EQ(f.backend.commits_succeeded(), 2u);
}

TEST(RenderPipeline, TargetFpsRangeValidated) {
    VirtualClock clock;
    HeadlessBackend backend;
    PipelineConfig config;
    config.target_fps = 0;
    EXPECT_THROW(FramePipeline p(backend, clock, config), std::invalid_argument);
    config.target_fps = 121;
    EXPECT_THROW(FramePipeline p(backend, clock, config), std::invalid_argument);
    config.target_fps = 120;
    EXPECT_NO_THROW(FramePipeline p(backend, clock, config));
}

TEST(RenderPipeline, ResizeBumpsEpochAndRepaintsFully) {
    Fixture f;
    f.pipeline.mount("main/label", std::make_unique<TextNode>("resize", Point{0, 0}));
    ASSERT_TRUE(f.pipeline.render_frame().has_value());
    EXPECT_EQ(f.pipeline.epoch(), 0u);

    f.clock.advance_ms(50);
    f.backend.resize(Size{8, 2});
    // Resize settle (AVUI-BCK-011): epoch bump + full damage, one full
    // correct frame at the new size — no explicit invalidation needed.
    const auto m = f.pipeline.render_frame();
    ASSERT_TRUE(m.has_value());
    EXPECT_EQ(f.pipeline.epoch(), 1u);
    EXPECT_EQ(m->damaged_area, 8 * 2);
    EXPECT_EQ(f.backend.committed_canvas().size(), (Size{8, 2}));
    EXPECT_EQ(f.backend.committed_canvas().cell(Point{0, 0}).grapheme, "r");
    // Cells outside the new viewport are gone; the old frame's trailing
    // content does not linger.
    EXPECT_EQ(f.backend.committed_canvas().cell(Point{5, 0}).grapheme, "e");
}

TEST(RenderPipeline, StructuralMutationAppliesAtFrameBoundary) {
    Fixture f;
    f.pipeline.mount("main/a", std::make_unique<TextNode>("aaa", Point{0, 0}));
    ASSERT_TRUE(f.pipeline.render_frame().has_value());

    f.clock.advance_ms(50);
    ASSERT_TRUE(f.pipeline.unmount("main/a"));
    f.pipeline.mount("main/b", std::make_unique<TextNode>("b", Point{0, 1}));
    // Unmount promotes full-frame damage (M1b): the old text is erased.
    ASSERT_TRUE(f.pipeline.render_frame().has_value());
    EXPECT_EQ(f.backend.committed_canvas().cell(Point{0, 0}).grapheme, " ");
    EXPECT_EQ(f.backend.committed_canvas().cell(Point{0, 1}).grapheme, "b");
    EXPECT_FALSE(f.pipeline.unmount("main/missing"));
}

} // namespace
