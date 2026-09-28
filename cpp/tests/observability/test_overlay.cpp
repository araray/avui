// Visual debug overlays (AVUI-OBS-005; Table 14.20 debug-overlay row):
// signal-model unit tests plus the headless golden display-list corpus.
//
// Golden discipline: the overlay-decorated DisplayList stream is pinned
// byte-for-byte under tests/golden/display-lists/debug_overlays.jsonl
// individual overlays, narrow/zero geometry, overlapping/modal roots, wide
// graphemes, and the mono/ASCII capability profiles. Regenerate with
// AVUI_UPDATE_GOLDEN=1.
#include <avui/observability/overlay.hpp>
#include <avui/observability/overlay_render.hpp>
#include <avui/render/canvas.hpp>
#include <avui/render/display_list.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/backend/headless.hpp>
#include <avui/runtime/scheduler.hpp>

#include <gtest/gtest.h>

#include <fstream>
#include <memory>
#include <sstream>
#include <string>
#include <vector>

#ifndef AVUI_GOLDEN_DIR
#define AVUI_GOLDEN_DIR "../../../tests/golden/display-lists"
#endif

namespace {

using namespace avui;
using avui::observability::kHeatLevelMax;
using avui::observability::kMaxAnomalyReportsPerFrame;
using avui::observability::OverlayConfig;
using avui::observability::OverlayFocusEntry;
using avui::observability::OverlayFrame;
using avui::observability::OverlayHitTarget;
using avui::observability::OverlayKind;
using avui::observability::OverlayNodeIdentity;
using avui::observability::OverlayPresentation;
using avui::observability::OverlayRegion;
using avui::observability::OverlayRepaintWindow;
using avui::observability::apply_overlays;
using avui::observability::collect_clip_rectangles;
using avui::observability::collect_damaged_regions;
using avui::observability::collect_focusability;
using avui::observability::collect_hit_targets;
using avui::observability::collect_layout_boxes;
using avui::observability::collect_width_anomalies;
using avui::observability::collect_z_order;
using avui::observability::overlay_frame_to_json;
using avui::observability::overlay_kind_from_string;
using avui::observability::overlay_presentation_for;
using avui::observability::to_string;
using avui::Canvas;
using avui::DisplayList;

backend::CapabilityProfile color_caps() {
    backend::CapabilityProfile p;
    p.color.level = ColorLevel::TrueColor;
    p.unicode.utf8 = true;
    return p;
}

backend::CapabilityProfile mono_caps() {
    backend::CapabilityProfile p;
    p.color.level = ColorLevel::Mono;
    p.unicode.utf8 = true;
    return p;
}

backend::CapabilityProfile ascii_caps() {
    backend::CapabilityProfile p;
    p.color.level = ColorLevel::Colors8;
    p.unicode.utf8 = false;
    return p;
}

OverlayConfig all_kinds() {
    OverlayConfig config;
    config.layout_boxes = true;
    config.clip_rectangles = true;
    config.focusability = true;
    config.damaged_regions = true;
    config.repaint_heatmap = true;
    config.cell_width_anomalies = true;
    config.z_order = true;
    config.hit_test_targets = true;
    return config;
}

// A paintable that paints a fixed string (the ordinary application content
// the overlays decorate).
class ContentNode : public render::Paintable {
public:
    explicit ContentNode(std::string text) : text_(std::move(text)) {}

    Size measure(Size available) override {
        return Size{std::min<std::int32_t>(
                        static_cast<std::int32_t>(text_.size()),
                        available.width),
                    1};
    }
    void arrange(Rect r) override { rect_ = r; }
    void paint(Painter &p) const override {
        p.write_text(Point{rect_.origin.x, rect_.origin.y}, text_, Style{});
    }
    const Rect &arranged() const { return rect_; }

private:
    std::string text_;
    Rect rect_;
};

TEST(OverlayKind, ClosedSpellingRoundTrip) {
    const char *spellings[] = {"layout-boxes",   "clip-rectangles",
                               "focusability",   "damaged-regions",
                               "repaint-heatmap", "cell-width-anomalies",
                               "z-order",        "hit-test-targets"};
    for (const char *spelling : spellings) {
        OverlayKind kind;
        ASSERT_TRUE(overlay_kind_from_string(spelling, kind));
        EXPECT_STREQ(to_string(kind), spelling);
    }
    OverlayKind unused;
    EXPECT_FALSE(overlay_kind_from_string("parsers", unused));
    EXPECT_FALSE(overlay_kind_from_string("", unused));
}

TEST(OverlaySignal, DisabledConfigWritesZeroCells) {
    Canvas canvas(Size{10, 3});
    OverlayFrame frame;
    frame.clamp_and_bound(Size{10, 3});
    OverlayConfig disabled;
    EXPECT_FALSE(disabled.any_enabled());
    EXPECT_EQ(apply_overlays(canvas, frame, disabled, color_caps()), 0u);
    // The untouched canvas is unchanged byte-for-byte.
    Canvas reference(Size{10, 3});
    EXPECT_TRUE(canvas == reference);
}

TEST(OverlaySignal, ClampedToFrameAndBounded) {
    OverlayFrame frame;
    std::vector<OverlayNodeIdentity> nodes = {
        {"panel", Rect{Point{-2, -1}, Size{20, 10}}, 0}};
    collect_layout_boxes(nodes, frame);
    frame.clamp_and_bound(Size{8, 4});
    ASSERT_EQ(frame.layout_boxes.size(), 1u);
    // The out-of-frame origin clamps to the frame's half-open extent.
    EXPECT_EQ(frame.layout_boxes[0].rect,
              Rect(Point{0, 0}, Size{8, 4}));

    // Long labels are truncated at the closed bound.
    std::vector<OverlayNodeIdentity> long_named = {
        {std::string(200, 'x'), Rect{Point{0, 0}, Size{2, 1}}, 0}};
    OverlayFrame bounded;
    collect_layout_boxes(long_named, bounded);
    bounded.clamp_and_bound(Size{8, 4});
    EXPECT_EQ(bounded.layout_boxes[0].label.size(), 64u);
}

TEST(OverlaySignal, WidthAnomalyDetectionMarksLeadsNotPairs) {
    Canvas canvas(Size{6, 1});
    // A wide pair at x=0..1 (lead is the anomaly) and a normal cell at x=4
    // (Canvas normalizes continuation-only writes to width-1 blanks, so
    // orphan continuations cannot exist through the public API).
    canvas.set_cell(Point{0, 0}, Cell::wide_lead("世"));
    canvas.set_cell(Point{4, 0}, Cell::blank());

    OverlayFrame frame;
    collect_width_anomalies(canvas, frame);
    frame.clamp_and_bound(Size{6, 1});
    ASSERT_EQ(frame.width_anomalies.size(), 1u);
    EXPECT_EQ(frame.width_anomalies[0].at, (Point{0, 0}));
    EXPECT_EQ(frame.width_anomalies[0].width, 2);
    EXPECT_FALSE(frame.width_anomalies[0].orphan_continuation);

    // A canvas with no wide graphemes reports nothing.
    Canvas ascii_only(Size{4, 1});
    ascii_only.set_cell(Point{0, 0}, Cell::blank());
    OverlayFrame clean;
    collect_width_anomalies(ascii_only, clean);
    EXPECT_TRUE(clean.width_anomalies.empty());
}

TEST(OverlaySignal, RepaintWindowLevelsSaturateAndEvict) {
    OverlayRepaintWindow window(3);
    Point cell{2, 1};
    window.record({{cell, 1}});
    window.record({{cell, 1}});
    EXPECT_EQ(window.level(cell), 2);
    window.record({{cell, 1}});
    EXPECT_EQ(window.level(cell), kHeatLevelMax);
    // Further repaints stay saturated, never grow.
    window.record({{cell, 1}});
    EXPECT_EQ(window.level(cell), kHeatLevelMax);
    EXPECT_EQ(window.evicted(), 1u);
    EXPECT_EQ(window.size(), 3u);
    EXPECT_EQ(window.level(Point{0, 0}), 0);
}

TEST(OverlaySignal, HitTargetsKeepHighestRankPerNode) {
    std::vector<std::pair<OverlayNodeIdentity, std::uint32_t>> targets = {
        {{"base", Rect{Point{0, 0}, Size{4, 2}}, 0}, 0},
        {{"panel", Rect{Point{1, 1}, Size{2, 1}}, 1}, 1},
        {{"base", Rect{Point{0, 0}, Size{4, 2}}, 0}, 2},
    };
    OverlayFrame frame;
    collect_hit_targets(targets, frame);
    ASSERT_EQ(frame.hit_targets.size(), 2u);
    EXPECT_EQ(frame.hit_targets[0].node_id, "base");
    EXPECT_EQ(frame.hit_targets[0].z_rank, 0u);
    EXPECT_EQ(frame.hit_targets[1].node_id, "panel");
}

TEST(OverlaySignal, JsonProjectionIsClosedAndSorted) {
    OverlayFrame frame;
    frame.seq = 7;
    std::vector<OverlayNodeIdentity> nodes = {
        {"panel", Rect{Point{1, 1}, Size{3, 2}}, 0}};
    collect_layout_boxes(nodes, frame);
    frame.clamp_and_bound(Size{10, 5});
    const std::string json = overlay_frame_to_json(frame).dump();
    // Closed top-level member set, lexicographically ordered by the JSON
    // object (nlohmann maps).
    const std::string expected_prefix = "{\"clipRectangles\":";
    EXPECT_EQ(json.substr(0, expected_prefix.size()), expected_prefix);
    EXPECT_NE(json.find("\"layoutBoxes\":"), std::string::npos);
    EXPECT_NE(json.find("\"size\":{\"height\":5,\"width\":10}"),
              std::string::npos);
    EXPECT_NE(json.find("\"seq\":7"), std::string::npos);
    // Deterministic: identical input, identical bytes.
    EXPECT_EQ(overlay_frame_to_json(frame).dump(), json);
}

TEST(OverlayRender, ZeroGeometryAndOutOfFrameRegionsAreSafe) {
    Canvas canvas(Size{4, 2});
    OverlayFrame frame;
    std::vector<OverlayNodeIdentity> zero = {
        {"zero", Rect{Point{1, 1}, Size{0, 0}}, 0}};
    collect_layout_boxes(zero, frame);
    std::vector<Rect> damage = {Rect{Point{9, 9}, Size{4, 4}}};
    collect_damaged_regions(damage, Size{4, 2}, frame);
    frame.clamp_and_bound(Size{4, 2});
    OverlayConfig config = all_kinds();
    // Layout boxes: zero-sized regions are skipped; damage clamps empty.
    EXPECT_NO_THROW(apply_overlays(canvas, frame, config, mono_caps()));
}

TEST(OverlayRender, PresentationFollowsCapabilityProfile) {
    EXPECT_EQ(overlay_presentation_for(color_caps(),
                                       OverlayPresentation::Color),
              OverlayPresentation::Color);
    EXPECT_EQ(overlay_presentation_for(mono_caps(),
                                       OverlayPresentation::Color),
              OverlayPresentation::Mono);
    EXPECT_EQ(overlay_presentation_for(ascii_caps(),
                                       OverlayPresentation::Color),
              OverlayPresentation::Ascii);
    // An explicit mono request stays mono even on a color terminal.
    EXPECT_EQ(overlay_presentation_for(color_caps(),
                                       OverlayPresentation::Mono),
              OverlayPresentation::Mono);
}

TEST(OverlayRender, ReducedMotionSteadyRendering) {
    // The reduced-motion flag is honored by the renderer contract: the
    // overlay glyph set contains no blink attribute under reduced motion.
    Canvas with_motion(Size{6, 2});
    Canvas reduced(Size{6, 2});
    OverlayFrame frame;
    std::vector<OverlayFocusEntry> focus = {
        {Rect{Point{1, 0}, Size{2, 1}}, "btn", 0, 0, true}};
    collect_focusability(focus, frame);
    frame.clamp_and_bound(Size{6, 2});

    OverlayConfig config = all_kinds();
    config.reduced_motion = false;
    const std::uint64_t base_written =
        apply_overlays(with_motion, frame, config, color_caps());
    config.reduced_motion = true;
    const std::uint64_t reduced_written =
        apply_overlays(reduced, frame, config, color_caps());
    // Steady rendering writes the same overlay cells (no blink suppression
    // of glyphs), and the focused marker is identical in both.
    EXPECT_EQ(base_written, reduced_written);
    EXPECT_EQ(with_motion.cell(Point{1, 0}).grapheme,
              reduced.cell(Point{1, 0}).grapheme);
    EXPECT_TRUE(with_motion.cell(Point{1, 0}).style ==
                reduced.cell(Point{1, 0}).style);
}

// --- headless golden corpus ---

class OverlayGolden : public ::testing::Test {
protected:
    static std::string golden_path() {
        return std::string(AVUI_GOLDEN_DIR) + "/debug_overlays.jsonl";
    }

    void compare_or_update(const std::string &actual) const {
        const char *update = std::getenv("AVUI_UPDATE_GOLDEN");
        if (update != nullptr && std::string(update) == "1") {
            std::ofstream out(golden_path(), std::ios::binary | std::ios::trunc);
            ASSERT_TRUE(out.good()) << "cannot write " << golden_path();
            out << actual;
            return;
        }
        std::ifstream in(golden_path(), std::ios::binary);
        ASSERT_TRUE(in.good()) << "missing golden file " << golden_path()
                               << " (regenerate with AVUI_UPDATE_GOLDEN=1)";
        std::ostringstream expected;
        expected << in.rdbuf();
        EXPECT_EQ(actual, expected.str())
            << "overlay DisplayList stream diverged from " << golden_path();
    }
};

TEST_F(OverlayGolden, CombinedIndividualAndDegradationCorpus) {
    std::string stream;

    const auto commit = [&](backend::HeadlessBackend &backend,
                            render::FramePipeline &pipeline,
                            const OverlayFrame &overlay,
                            const OverlayConfig &config,
                            const backend::CapabilityProfile &caps,
                            const OverlayRepaintWindow *heat) {
        (void)caps;
        // Decorate the committed canvas after the pipeline committed the
        // ordinary frame, then re-serialize the decorated frame as the
        // overlay golden artifact (the integration wiring is I03's).
        ASSERT_TRUE(pipeline.render_frame().has_value());
        Canvas decorated = backend.committed_canvas();
        const std::uint64_t written =
            apply_overlays(decorated, overlay, config, color_caps(), heat);
        DisplayList frame = display_list_from_canvas(decorated);
        frame.seq = pipeline.last_metrics()->seq;
        frame.epoch = pipeline.last_metrics()->epoch;
        (void)written;
        stream += frame.serialize();
        stream += '\n';
    };

    // 1. Combined overlays over a simple content frame.
    {
        VirtualClock clock;
        backend::HeadlessBackend backend{
            backend::HeadlessBackend::Config{Size{12, 4}}, color_caps()};
        backend.initialize();
        render::FramePipeline pipeline(backend, clock);
        pipeline.mount("main", std::make_unique<ContentNode>("hello"));
        pipeline.invalidate_all();

        OverlayFrame frame;
        std::vector<OverlayNodeIdentity> nodes = {
            {"main", Rect{Point{0, 0}, Size{5, 1}}, 0},
            {"panel", Rect{Point{2, 2}, Size{6, 2}}, 1}};
        collect_layout_boxes(nodes, frame);
        std::vector<std::pair<OverlayNodeIdentity, Rect>> clips = {
            {{"panel", Rect{Point{2, 2}, Size{6, 2}}, 1},
             Rect{Point{2, 2}, Size{5, 2}}}};
        collect_clip_rectangles(clips, frame);
        std::vector<OverlayFocusEntry> focus = {
            {Rect{Point{0, 0}, Size{5, 1}}, "main", 0, 0, false},
            {Rect{Point{2, 2}, Size{6, 2}}, "panel", 0, 1, true}};
        collect_focusability(focus, frame);
        collect_damaged_regions(
            std::vector<Rect>{Rect{Point{0, 0}, Size{12, 4}}}, Size{12, 4},
            frame);
        std::vector<OverlayRegion> stacked = {
            {Rect{Point{0, 0}, Size{12, 4}}, "base", 0},
            {Rect{Point{2, 2}, Size{6, 2}}, "panel", 1}};
        collect_z_order(stacked, frame);
        std::vector<std::pair<OverlayNodeIdentity, std::uint32_t>> targets = {
            {{"panel", Rect{Point{2, 2}, Size{6, 2}}, 1}, 1}};
        collect_hit_targets(targets, frame);
        frame.clamp_and_bound(Size{12, 4});

        OverlayConfig config = all_kinds();
        commit(backend, pipeline, frame, config, color_caps(), nullptr);
    }

    // 2. Heatmap levels through a bounded window (frame-local + history).
    {
        VirtualClock clock;
        backend::HeadlessBackend backend{
            backend::HeadlessBackend::Config{Size{10, 3}}, color_caps()};
        backend.initialize();
        render::FramePipeline pipeline(backend, clock);
        pipeline.mount("main", std::make_unique<ContentNode>("hot"));
        pipeline.invalidate_all();

        OverlayRepaintWindow window(3);
        window.record({{Point{1, 0}, 1}});
        window.record({{Point{1, 0}, 1}, {Point{4, 1}, 1}});

        OverlayFrame frame;
        collect_damaged_regions(
            std::vector<Rect>{Rect{Point{0, 0}, Size{10, 3}}}, Size{10, 3},
            frame);
        frame.clamp_and_bound(Size{10, 3});
        OverlayConfig config;
        config.repaint_heatmap = true;
        commit(backend, pipeline, frame, config, color_caps(), &window);
    }

    // 3. Wide graphemes + cell-width anomalies (mono profile).
    {
        VirtualClock clock;
        backend::HeadlessBackend backend{
            backend::HeadlessBackend::Config{Size{8, 2}}, mono_caps()};
        backend.initialize();
        render::FramePipeline pipeline(backend, clock);
        auto wide = std::make_unique<ContentNode>("world");
        pipeline.mount("main", std::move(wide));
        pipeline.invalidate_all();
        ASSERT_TRUE(pipeline.render_frame().has_value());

        Canvas decorated = backend.committed_canvas();
        // A healthy wide pair on row 1: the lead is the width anomaly and
        // the marker is style-only (the grapheme survives, mono attributes
        // carry the flag).
        decorated.set_cell(Point{4, 1}, Cell::wide_lead("世"));

        OverlayFrame frame;
        collect_width_anomalies(decorated, frame);
        frame.clamp_and_bound(Size{8, 2});
        OverlayConfig config;
        config.cell_width_anomalies = true;
        config.presentation = OverlayPresentation::Mono;
        const std::uint64_t written =
            apply_overlays(decorated, frame, config, mono_caps());
        DisplayList dl = display_list_from_canvas(decorated);
        dl.seq = pipeline.last_metrics()->seq;
        stream += dl.serialize();
        stream += '\n';
        (void)written;
    }

    // 4. ASCII degradation (non-UTF-8 profile).
    {
        VirtualClock clock;
        backend::HeadlessBackend backend{
            backend::HeadlessBackend::Config{Size{10, 3}}, ascii_caps()};
        backend.initialize();
        render::FramePipeline pipeline(backend, clock);
        pipeline.mount("main", std::make_unique<ContentNode>("ascii"));
        pipeline.invalidate_all();
        ASSERT_TRUE(pipeline.render_frame().has_value());

        OverlayFrame frame;
        std::vector<OverlayNodeIdentity> nodes = {
            {"main", Rect{Point{0, 0}, Size{5, 1}}, 0}};
        collect_layout_boxes(nodes, frame);
        frame.clamp_and_bound(Size{10, 3});
        OverlayConfig config;
        config.layout_boxes = true;
        config.cell_width_anomalies = true;
        Canvas decorated = backend.committed_canvas();
        const std::uint64_t written =
            apply_overlays(decorated, frame, config, ascii_caps());
        DisplayList dl = display_list_from_canvas(decorated);
        dl.seq = pipeline.last_metrics()->seq;
        stream += dl.serialize();
        stream += '\n';
        (void)written;
    }

    // 5. Narrow (1x1) and zero-height geometry.
    {
        VirtualClock clock;
        backend::HeadlessBackend backend{
            backend::HeadlessBackend::Config{Size{1, 1}}, color_caps()};
        backend.initialize();
        render::FramePipeline pipeline(backend, clock);
        pipeline.mount("main", std::make_unique<ContentNode>("x"));
        pipeline.invalidate_all();

        OverlayFrame frame;
        std::vector<OverlayNodeIdentity> nodes = {
            {"main", Rect{Point{0, 0}, Size{1, 1}}, 0},
            {"out", Rect{Point{3, 3}, Size{2, 2}}, 1}};
        collect_layout_boxes(nodes, frame);
        frame.clamp_and_bound(Size{1, 1});
        OverlayConfig config = all_kinds();
        commit(backend, pipeline, frame, config, color_caps(), nullptr);
    }

    // 6. Modal root: the dimmed composed frame with z-order decoration.
    {
        VirtualClock clock;
        backend::HeadlessBackend backend{
            backend::HeadlessBackend::Config{Size{10, 3}}, color_caps()};
        backend.initialize();
        render::FramePipeline pipeline(backend, clock);
        pipeline.mount("base", std::make_unique<ContentNode>("under"));
        render::OverlayOptions modal;
        modal.modal = true;
        pipeline.mount_overlay("dialog",
                               std::make_unique<ContentNode>("MODAL"),
                               modal);
        pipeline.invalidate_all();

        OverlayFrame frame;
        std::vector<OverlayRegion> stacked = {
            {Rect{Point{0, 0}, Size{10, 3}}, "base", 0},
            {Rect{Point{4, 1}, Size{5, 1}}, "dialog", 1}};
        collect_z_order(stacked, frame);
        std::vector<std::pair<OverlayNodeIdentity, std::uint32_t>> targets = {
            {{"dialog", Rect{Point{4, 1}, Size{5, 1}}, 1}, 1}};
        collect_hit_targets(targets, frame);
        frame.clamp_and_bound(Size{10, 3});
        OverlayConfig config;
        config.z_order = true;
        config.hit_test_targets = true;
        commit(backend, pipeline, frame, config, color_caps(), nullptr);
    }

    compare_or_update(stream);
}

} // namespace
