// Frame pipeline (AVUI-REN-007/008/012, AVUI-BCK-013): idle = zero work,
// one frame per invalidation, damage accumulation, diff+commit exactness
// against a direct full redraw, committed-canvas advance discipline, metrics
// population, target_fps under virtual time, resize epoch bump.
#include <gtest/gtest.h>

#include <memory>
#include <string>
#include <variant>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/backend/headless.hpp>
#include <avui/render/display_list.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/scheduler.hpp>

namespace {

using avui::Cell;
using avui::Canvas;
using avui::Cursor;
using avui::DisplayList;
using avui::Hyperlink;
using avui::Painter;
using avui::PaintError;
using avui::Point;
using avui::Rect;
using avui::RunOp;
using avui::Size;
using avui::Style;
using avui::VirtualClock;
using avui::display_list_from_canvas;
using avui::style_from_json;
using avui::style_to_json;
using avui::backend::HeadlessBackend;
using avui::render::FramePipeline;
using avui::render::Paintable;
using avui::render::PipelineConfig;

// Minimal scripted paintable: writes its text at its point every frame.
class TextNode : public Paintable {
public:
    TextNode(std::string text, Point at, Style style = {})
        : text_(std::move(text)), at_(at), style_(style) {}
    void set_text(std::string t) { text_ = std::move(t); }
    void set_cursor(Cursor cursor) { cursor_ = cursor; }
    void set_title(std::string title) { title_ = std::move(title); }

    Size measure(Size available) override {
        return Size{std::min<std::int32_t>(
                        static_cast<std::int32_t>(text_.size()), available.width),
                    1};
    }
    void arrange(Rect r) override { arranged_ = r; }
    void paint(Painter& p) const override { p.write_text(at_, text_, style_); }
    std::optional<Cursor> cursor_request() const override { return cursor_; }
    std::optional<std::string> title_request() const override { return title_; }

    Rect arranged() const { return arranged_; }

private:
    std::string text_;
    Point at_;
    Style style_;
    Rect arranged_;
    std::optional<Cursor> cursor_;
    std::optional<std::string> title_;
};

class OutOfBoundsNode final : public Paintable {
public:
    Size measure(Size available) override { return available; }
    void arrange(Rect) override {}
    void paint(Painter& painter) const override {
        painter.put(Point{-1, 0}, "x", 1, Style{});
    }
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

TEST(RenderPipeline, StrictPaintConfigRaisesAtFrameBoundary) {
    VirtualClock clock;
    HeadlessBackend backend{HeadlessBackend::Config{Size{20, 5}}};
    backend.initialize();
    PipelineConfig config;
    config.strict_paint = true;
    FramePipeline pipeline{backend, clock, config};
    pipeline.mount("bad", std::make_unique<OutOfBoundsNode>());
    EXPECT_THROW((void)pipeline.render_frame(), PaintError);
    EXPECT_EQ(backend.commits_attempted(), 0u);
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

TEST(RenderPipeline, SplitDamagePublishesOnlyCellsSentToTheBackend) {
    Fixture f;
    auto* node = new TextNode("aa", Point{0, 0});
    f.pipeline.mount("main/label", std::unique_ptr<Paintable>(node));
    ASSERT_TRUE(f.pipeline.render_frame().has_value());
    std::vector<DisplayList> frames;
    f.pipeline.set_frame_observer(
        [&](const DisplayList& frame) { frames.push_back(frame); });

    node->set_text("bb");
    f.clock.advance_ms(50);
    f.pipeline.invalidate(Rect{0, 0, 1, 1});
    const auto first = f.pipeline.render_frame();
    ASSERT_TRUE(first.has_value());
    EXPECT_EQ(f.backend.plain_text().substr(0, 2), "ba");
    auto expected = display_list_from_canvas(f.backend.committed_canvas());
    expected.seq = first->seq;
    expected.epoch = first->epoch;
    ASSERT_EQ(frames.size(), 1u);
    EXPECT_EQ(frames.front().serialize(), expected.serialize());

    f.clock.advance_ms(50);
    f.pipeline.invalidate(Rect{1, 0, 1, 1});
    ASSERT_TRUE(f.pipeline.render_frame().has_value());
    EXPECT_EQ(f.backend.plain_text().substr(0, 2), "bb");
}

TEST(RenderPipeline, FailedCommitKeepsDiffBase) {
    std::vector<DisplayList> published;
    Fixture f;
    auto* node = new TextNode("one", Point{0, 0});
    f.pipeline.mount("main/label", std::unique_ptr<Paintable>(node));
    ASSERT_TRUE(f.pipeline.render_frame().has_value());

    // Recoverable failure on the next commit (AVUI-BCK-013): the frame is
    // retried and the committed canvas stays at frame 1 (AVUI-REN-012).
    f.pipeline.set_frame_observer(
        [&](const DisplayList& frame) { published.push_back(frame); });
    f.clock.advance_ms(50); // past the 30 fps frame interval
    f.backend.fail_next_commits(1);
    node->set_text("tw");
    node->set_title("retry");
    f.pipeline.invalidate(Rect{0, 0, 3, 1});
    const auto failed = f.pipeline.render_frame();
    ASSERT_TRUE(failed.has_value());
    EXPECT_FALSE(failed->commit_succeeded);
    EXPECT_TRUE(published.empty());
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
    ASSERT_EQ(published.size(), 1u);
    auto expected = display_list_from_canvas(f.backend.committed_canvas());
    expected.seq = retried->seq;
    expected.epoch = retried->epoch;
    expected.title = "retry";
    EXPECT_EQ(published.front().serialize(), expected.serialize());
}

TEST(RenderPipeline, ForcedRepairClearsReplaysAndRetriesWithoutNewDamage) {
    Fixture f;
    f.pipeline.mount("main/label",
                     std::make_unique<TextNode>("repair", Point{0, 0}));
    ASSERT_TRUE(f.pipeline.render_frame().has_value());

    f.pipeline.request_full_repair();
    f.backend.fail_next_commits(1);
    const auto failed = f.pipeline.render_frame_now();
    ASSERT_TRUE(failed.has_value());
    EXPECT_FALSE(failed->commit_succeeded);
    EXPECT_GE(failed->cells_written, 20u * 5u);
    EXPECT_TRUE(f.pipeline.work_pending());

    const auto retried = f.pipeline.render_frame();
    ASSERT_TRUE(retried.has_value());
    EXPECT_TRUE(retried->commit_succeeded);
    EXPECT_GE(retried->cells_written, 20u * 5u);
    EXPECT_EQ(f.backend.plain_text().substr(0, 6), "repair");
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

TEST(RenderPipeline, FrameObserverCanDetachItselfSafely) {
    Fixture f;
    int calls = 0;
    f.pipeline.set_frame_observer([&](const avui::DisplayList&) {
        f.pipeline.set_frame_observer({});
        ++calls;
    });
    auto* node = new TextNode("first", Point{0, 0});
    f.pipeline.mount("main/label", std::unique_ptr<Paintable>(node));
    ASSERT_TRUE(f.pipeline.render_frame().has_value());

    node->set_text("second");
    f.pipeline.invalidate(Rect{0, 0, 6, 1});
    f.clock.advance_ms(100);
    ASSERT_TRUE(f.pipeline.render_frame().has_value());
    EXPECT_EQ(calls, 1);
}

TEST(RenderPipeline, SequenceSourceCanReplaceItselfSafely) {
    Fixture f;
    EXPECT_THROW(f.pipeline.set_sequence_source({}), std::invalid_argument);
    f.pipeline.set_sequence_source([&] {
        f.pipeline.set_sequence_source([] { return 22u; });
        return 11u;
    });
    auto* node = new TextNode("first", Point{0, 0});
    f.pipeline.mount("main/label", std::unique_ptr<Paintable>(node));
    const auto first = f.pipeline.render_frame();
    ASSERT_TRUE(first.has_value());
    EXPECT_EQ(first->seq, 11u);

    node->set_text("second");
    f.pipeline.invalidate(Rect{0, 0, 6, 1});
    f.clock.advance_ms(100);
    const auto second = f.pipeline.render_frame();
    ASSERT_TRUE(second.has_value());
    EXPECT_EQ(second->seq, 22u);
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

// Covers AVUI-REN-009: structural mutations queue and apply only
// at the frame boundary, never between layout and commit.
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

TEST(RenderPipeline, NonOwnedSameIdReplacementSurvivesFrameBoundary) {
    Fixture f;
    TextNode old_node("old", Point{0, 0});
    TextNode new_node("new", Point{0, 0});
    f.pipeline.mount_ref("same", &old_node);
    ASSERT_TRUE(f.pipeline.render_frame().has_value());

    f.clock.advance_ms(50);
    ASSERT_TRUE(f.pipeline.unmount("same"));
    f.pipeline.mount_ref("same", &new_node);
    ASSERT_TRUE(f.pipeline.render_frame().has_value());
    EXPECT_EQ(f.backend.committed_canvas().cell(Point{0, 0}).grapheme, "n");
}

TEST(RenderPipeline, OverlayStackComposesTransparencyAndModalDimming) {
    Fixture f;
    f.pipeline.mount("base", std::make_unique<TextNode>("abcdef", Point{0, 0}));

    Style underline;
    underline.attrs = underline.attrs.with(avui::Attr::Underline);
    f.pipeline.mount_overlay(
        "low", std::make_unique<TextNode>("12", Point{1, 0}, underline));
    avui::render::OverlayOptions modal;
    modal.modal = true;
    f.pipeline.mount_overlay(
        "modal", std::make_unique<TextNode>("M ", Point{2, 0}), modal);

    ASSERT_TRUE(f.pipeline.render_frame().has_value());
    EXPECT_EQ(f.pipeline.overlay_count(), 2u);
    const Canvas& canvas = f.backend.committed_canvas();
    EXPECT_EQ(canvas.cell(Point{0, 0}).grapheme, "a");
    EXPECT_TRUE(canvas.cell(Point{0, 0}).style.attrs.has(avui::Attr::Dim));
    EXPECT_EQ(canvas.cell(Point{1, 0}).grapheme, "1");
    EXPECT_TRUE(
        canvas.cell(Point{1, 0}).style.attrs.has(avui::Attr::Underline));
    EXPECT_TRUE(canvas.cell(Point{1, 0}).style.attrs.has(avui::Attr::Dim));
    EXPECT_EQ(canvas.cell(Point{2, 0}).grapheme, "M");
    EXPECT_FALSE(canvas.cell(Point{2, 0}).style.attrs.has(avui::Attr::Dim));
    // The explicitly painted blank is opaque; an untouched cell remains the
    // dimmed base. Transparency exists only in this composition step.
    EXPECT_EQ(canvas.cell(Point{3, 0}).grapheme, " ");
    EXPECT_FALSE(canvas.cell(Point{3, 0}).style.attrs.has(avui::Attr::Dim));
    EXPECT_EQ(canvas.cell(Point{4, 0}).grapheme, "e");
    EXPECT_TRUE(canvas.cell(Point{4, 0}).style.attrs.has(avui::Attr::Dim));
}

TEST(RenderPipeline, OverlayCompositionPreservesWideCellFootprints) {
    Fixture f;
    f.pipeline.mount("base", std::make_unique<TextNode>("abcd", Point{0, 0}));
    f.pipeline.mount_overlay(
        "wide", std::make_unique<TextNode>("你", Point{1, 0}));
    ASSERT_TRUE(f.pipeline.render_frame().has_value());
    EXPECT_EQ(f.backend.committed_canvas().cell(Point{1, 0}).grapheme, "你");
    EXPECT_EQ(f.backend.committed_canvas().cell(Point{1, 0}).width, 2);
    EXPECT_TRUE(
        f.backend.committed_canvas().cell(Point{2, 0}).continuation);

    // A higher layer covering only the old continuation must clear the whole
    // lower wide footprint before installing its narrow cell.
    f.clock.advance_ms(50);
    f.pipeline.mount_overlay(
        "narrow", std::make_unique<TextNode>("X", Point{2, 0}));
    ASSERT_TRUE(f.pipeline.render_frame().has_value());
    EXPECT_EQ(f.backend.committed_canvas().cell(Point{1, 0}), Cell::blank());
    EXPECT_EQ(f.backend.committed_canvas().cell(Point{2, 0}).grapheme, "X");
}

TEST(RenderPipeline, ClosingOverlayDamagesOnlyItsLastPaintedFootprint) {
    Fixture f;
    f.pipeline.mount("base",
                     std::make_unique<TextNode>("under", Point{5, 2}));
    f.pipeline.mount_overlay(
        "tip", std::make_unique<TextNode>("tip", Point{5, 2}));
    ASSERT_TRUE(f.pipeline.render_frame().has_value());
    EXPECT_EQ(f.backend.committed_canvas().cell(Point{5, 2}).grapheme, "t");

    f.clock.advance_ms(50);
    ASSERT_TRUE(f.pipeline.unmount("tip"));
    const std::optional<avui::render::FrameMetrics> closed =
        f.pipeline.render_frame();
    ASSERT_TRUE(closed.has_value());
    EXPECT_EQ(closed->damage_rects, 1u);
    EXPECT_EQ(closed->damaged_area, 3);
    EXPECT_EQ(f.pipeline.overlay_count(), 0u);
    EXPECT_EQ(f.backend.committed_canvas().cell(Point{5, 2}).grapheme, "u");

    // An overlay that painted nothing has no footprint to damage on close.
    f.clock.advance_ms(50);
    f.pipeline.mount_overlay(
        "empty", std::make_unique<TextNode>("", Point{0, 0}));
    ASSERT_TRUE(f.pipeline.render_frame().has_value());
    f.clock.advance_ms(50);
    ASSERT_TRUE(f.pipeline.unmount("empty"));
    const std::optional<avui::render::FrameMetrics> empty_closed =
        f.pipeline.render_frame();
    ASSERT_TRUE(empty_closed.has_value());
    EXPECT_EQ(empty_closed->damage_rects, 0u);
    EXPECT_EQ(empty_closed->damaged_area, 0);
}

// Covers AVUI-REN-014: the single effective cursor resolves from
// the focused widget, respects caps and higher overlays, and is
// recorded with the title; unfocused/obscured are ignored.
TEST(RenderPipeline, EffectiveCursorAndTitleRespectHigherOverlays) {
    Fixture f;
    auto base = std::make_unique<TextNode>("base", Point{0, 0});
    base->set_cursor(
        Cursor{Point{1, 0}, avui::CursorShape::Bar, true, false});
    base->set_title("base-title");
    f.pipeline.mount("base", std::move(base));
    f.pipeline.mount_overlay(
        "blocker", std::make_unique<TextNode>("XX", Point{1, 0}));
    ASSERT_TRUE(f.pipeline.render_frame().has_value());
    EXPECT_FALSE(f.backend.recorded_frames().back().cursor.has_value());

    f.clock.advance_ms(50);
    ASSERT_TRUE(f.pipeline.unmount("blocker"));
    ASSERT_TRUE(f.pipeline.render_frame().has_value());
    ASSERT_TRUE(f.backend.recorded_frames().back().cursor.has_value());
    EXPECT_EQ(f.backend.recorded_frames().back().cursor->at, (Point{1, 0}));
    EXPECT_EQ(f.backend.current_title(), "base-title");

    f.clock.advance_ms(50);
    auto top = std::make_unique<TextNode>("top", Point{6, 1});
    top->set_cursor(
        Cursor{Point{7, 1}, avui::CursorShape::Underline, true, false});
    top->set_title("overlay-title");
    f.pipeline.mount_overlay("top", std::move(top));
    ASSERT_TRUE(f.pipeline.render_frame().has_value());
    ASSERT_TRUE(f.backend.recorded_frames().back().cursor.has_value());
    EXPECT_EQ(f.backend.recorded_frames().back().cursor->at, (Point{7, 1}));
    EXPECT_EQ(f.backend.current_title(), "overlay-title");
}

// Covers AVUI-REN-002: Style.link bridges into per-cell URIs with zero
// widget changes, runs split at the link boundary the style equality
// creates, and the link round-trips display-list JSON. Byte-parity
// twin of test_style_link_flows_to_cells_runs_and_display_json in
// python/tests/test_render_pipeline.py.
TEST(RenderPipeline, StyleLinkFlowsToCellsRunsAndDisplayJson) {
    Fixture f;
    const std::string uri = "https://example/pipeline";
    Style linked_style;
    linked_style.link = Hyperlink(uri, "run-1");
    f.pipeline.mount(
        "linked",
        std::make_unique<TextNode>("ab", Point{0, 0}, linked_style));
    f.pipeline.mount(
        "plain", std::make_unique<TextNode>("cd", Point{2, 0}));
    const auto metrics = f.pipeline.render_frame();
    ASSERT_TRUE(metrics.has_value());
    EXPECT_TRUE(metrics->commit_succeeded);

    const Canvas& canvas = f.backend.committed_canvas();
    ASSERT_TRUE(canvas.cell(Point{0, 0}).link.has_value());
    EXPECT_EQ(*canvas.cell(Point{0, 0}).link, uri);
    ASSERT_TRUE(canvas.cell(Point{1, 0}).link.has_value());
    EXPECT_EQ(*canvas.cell(Point{1, 0}).link, uri);
    EXPECT_FALSE(canvas.cell(Point{2, 0}).link.has_value());
    ASSERT_TRUE(canvas.cell(Point{0, 0}).style.link.has_value());
    EXPECT_EQ(*canvas.cell(Point{0, 0}).style.link, (Hyperlink(uri, "run-1")));

    // Runs split at the style-equality boundary the link creates.
    const DisplayList list = display_list_from_canvas(canvas);
    std::vector<const RunOp*> runs;
    for (const auto& op : list.ops) {
        if (const auto* run = std::get_if<RunOp>(&op)) {
            runs.push_back(run);
        }
    }
    ASSERT_EQ(runs.size(), 2u);
    EXPECT_EQ(runs.front()->at, (Point{0, 0}));
    ASSERT_TRUE(runs.front()->style.link.has_value());
    EXPECT_EQ(*runs.front()->style.link, (Hyperlink(uri, "run-1")));
    EXPECT_EQ(runs.back()->at, (Point{2, 0}));
    EXPECT_FALSE(runs.back()->style.link.has_value());
    std::string glyphs;
    for (const RunOp* run : runs) {
        for (const Cell& cell : run->cells) {
            glyphs += cell.grapheme;
        }
    }
    EXPECT_EQ(glyphs, "abcd");

    const nlohmann::json encoded = style_to_json(linked_style);
    ASSERT_TRUE(encoded.contains("link"));
    EXPECT_EQ(encoded.at("link").at("uri").get<std::string>(), uri);
    EXPECT_EQ(encoded.at("link").at("id").get<std::string>(), "run-1");
    EXPECT_EQ(style_from_json(encoded), linked_style);

    Style uri_only;
    uri_only.link = Hyperlink(uri);
    const nlohmann::json uri_json = style_to_json(uri_only);
    ASSERT_TRUE(uri_json.contains("link"));
    EXPECT_EQ(uri_json.at("link").at("uri").get<std::string>(), uri);
    EXPECT_TRUE(uri_json.at("link").at("id").is_null());
    EXPECT_EQ(style_from_json(uri_json), uri_only);

    const Style plain;
    const nlohmann::json plain_json = style_to_json(plain);
    EXPECT_FALSE(plain_json.contains("link"));
    EXPECT_EQ(style_from_json(plain_json), plain);

    // A link object with an empty uri is rejected by the decoder.
    nlohmann::json empty_uri = plain_json;
    empty_uri["link"] = nlohmann::json{{"uri", ""}, {"id", nullptr}};
    EXPECT_THROW((void)style_from_json(empty_uri), std::invalid_argument);
    // The id key is required: a link object without it is rejected
    // (nlohmann's at() throws out_of_range, the twin of Python's
    // required-key DisplayListError).
    nlohmann::json missing_id = plain_json;
    missing_id["link"] = nlohmann::json{{"uri", uri}};
    EXPECT_THROW((void)style_from_json(missing_id),
                 nlohmann::json::out_of_range);
}

} // namespace
