// Oscillation detection tests (§5.4.6, AVUI-LAY-009): layout settles within
// the bounded pass count; engineered non-settling input emits the
// `layout.oscillation` diagnostic naming participants with per-pass values
// and applies the deterministic keep-last-stable fallback — never an
// unbounded loop.
#include <gtest/gtest.h>

#include <cstdint>
#include <string>
#include <vector>

#include <avui/layout/engine.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/scheduler.hpp>

#include "mock_layout_node.hpp"

namespace avui::layout::test {
namespace {

LayoutContext ctx_for(std::uint64_t epoch, LayoutRecorder* rec = nullptr) {
    LayoutContext ctx;
    ctx.epoch = epoch;
    ctx.cause = InvalidationCause::Resize;
    ctx.recorder = rec;
    return ctx;
}

TEST(LayoutOscillation, StableTreeSettlesWithinBound) {
    MockContainer root("root", StackLayout{});
    root.policy<StackLayout>().tracks = {Length::cells(2), Length::fr(1)};
    root.add_leaf("a", Size{4, 4});
    root.add_leaf("b", Size{4, 4});
    LayoutEngine engine;
    LayoutContext ctx = ctx_for(1);
    const LayoutResult r = engine.run(ctx, root, Size{30, 10});
    EXPECT_TRUE(r.settled);
    EXPECT_FALSE(r.oscillated);
    EXPECT_LE(r.passes, 4u); // default bound (AVUI-LAY-009)
    EXPECT_EQ(r.geometry.at("a"), (Rect{0, 0, 30, 2}));
    EXPECT_EQ(r.geometry.at("b"), (Rect{0, 2, 30, 8}));
}

// A feedback widget whose intrinsic measurement depends on its previously
// arranged width — the §5.4.6 scrollbar/wrap oscillation class.
class FlipFlop : public MockLeaf {
public:
    FlipFlop() : MockLeaf("flip", Size{0, 1}) {
        measure_fn = [](Size available, const MockLeaf& self) {
            const std::int32_t w = self.arranged_rect().size.width;
            // Alternate: if arranged at the full width, ask for less, and
            // vice versa — no fixed point exists.
            return Size{w == available.width ? available.width - 1
                                             : available.width,
                        1};
        };
    }
};

TEST(LayoutOscillation, NonSettlingInputEmitsDiagnosticAndFallsBack) {
    // Horizontal stack with an auto track: the flip widget's arranged width
    // tracks its measured width, so the feedback loop never settles.
    MockContainer root("root", StackLayout{});
    root.policy<StackLayout>().axis = Axis::Horizontal;
    root.policy<StackLayout>().tracks = {Length::auto_()};
    root.children_push(std::make_unique<FlipFlop>());

    std::vector<OscillationDiagnostic> diags;
    LayoutEngine engine;
    engine.set_oscillation_sink(
        [&](const OscillationDiagnostic& d) { diags.push_back(d); });

    LayoutContext ctx = ctx_for(9);
    const LayoutResult r = engine.run(ctx, root, Size{20, 5});

    EXPECT_FALSE(r.settled);
    EXPECT_TRUE(r.oscillated);
    EXPECT_EQ(r.passes, 4u); // bounded: never an unbounded loop

    // The diagnostic names the participating widgets with per-pass values.
    ASSERT_EQ(diags.size(), 1u);
    const OscillationDiagnostic& d = diags.front();
    EXPECT_EQ(d.epoch, 9u);
    EXPECT_EQ(d.passes, 4u);
    const OscillationParticipant* flip_part = nullptr;
    for (const OscillationParticipant& p : d.participants) {
        if (p.node_id == "flip") {
            flip_part = &p;
        }
    }
    ASSERT_NE(flip_part, nullptr);
    ASSERT_EQ(flip_part->samples.size(), 4u);
    for (std::size_t p = 0; p < 4; ++p) {
        EXPECT_EQ(flip_part->samples[p].pass, p + 1);
    }
    // The alternating requested widths are visible in the samples.
    EXPECT_NE(flip_part->samples[0].measured, flip_part->samples[1].measured);
    EXPECT_NE(flip_part->samples[0].arranged, flip_part->samples[1].arranged);

    // Deterministic fallback: no stable geometry existed, so the FIRST
    // pass's result is kept.
    EXPECT_EQ(r.geometry.at("flip"), flip_part->samples.front().arranged);
}

TEST(LayoutOscillation, DiagnosticSinkCanDetachItselfSafely) {
    MockContainer root("root", StackLayout{});
    root.policy<StackLayout>().axis = Axis::Horizontal;
    root.policy<StackLayout>().tracks = {Length::auto_()};
    root.children_push(std::make_unique<FlipFlop>());

    LayoutEngine engine;
    int calls = 0;
    engine.set_oscillation_sink([&](const OscillationDiagnostic&) {
        engine.set_oscillation_sink({});
        ++calls;
    });
    LayoutContext first = ctx_for(1);
    EXPECT_TRUE(engine.run(first, root, Size{20, 5}).oscillated);
    LayoutContext second = ctx_for(2);
    EXPECT_TRUE(engine.run(second, root, Size{20, 5}).oscillated);
    EXPECT_EQ(calls, 1);
}

TEST(LayoutOscillation, KeepsLastStableGeometryAcrossRuns) {
    // Horizontal stack with an auto track: the child's arranged WIDTH
    // tracks its measured width, so feedback shows in the geometry.
    MockContainer root("root", StackLayout{});
    root.policy<StackLayout>().axis = Axis::Horizontal;
    root.policy<StackLayout>().tracks = {Length::auto_()};
    auto owned = std::make_unique<FlipFlop>();
    FlipFlop& flip = *owned;
    root.children_push(std::move(owned));

    LayoutEngine engine;
    std::vector<OscillationDiagnostic> diags;
    engine.set_oscillation_sink(
        [&](const OscillationDiagnostic& d) { diags.push_back(d); });

    // Run 1: the widget behaves (constant measure) -> settles; the engine
    // records the stable geometry.
    flip.measure_fn = [](Size, const MockLeaf&) { return Size{7, 1}; };
    LayoutContext ctx1 = ctx_for(1);
    const LayoutResult r1 = engine.run(ctx1, root, Size{20, 5});
    ASSERT_TRUE(r1.settled);
    const Rect stable = r1.geometry.at("flip");
    EXPECT_EQ(stable, (Rect{0, 0, 7, 5}));

    // Run 2: the widget starts oscillating -> the runtime keeps the last
    // stable geometry (AVUI-LAY-009), not any of the flickering results.
    flip.measure_fn = [](Size available, const MockLeaf& self) {
        const std::int32_t w = self.arranged_rect().size.width;
        return Size{w == available.width ? available.width - 1
                                         : available.width,
                    1};
    };
    LayoutContext ctx2 = ctx_for(2);
    const LayoutResult r2 = engine.run(ctx2, root, Size{20, 5});
    EXPECT_TRUE(r2.oscillated);
    EXPECT_EQ(r2.passes, 4u);
    EXPECT_EQ(r2.geometry.at("flip"), stable);
    EXPECT_EQ(diags.size(), 1u);
}

TEST(LayoutOscillation, DiagnosticFeedsTheLayoutOscillationEvent) {
    // The Table 5.9 event exists and accepts the diagnostic payload
    // (delivery: direct, source: layout engine).
    OscillationDiagnostic d;
    d.epoch = 4;
    d.passes = 4;
    OscillationParticipant p;
    p.node_id = "main/log";
    p.samples.push_back(PassSample{1, Size{80, 10}, Rect{0, 0, 80, 10}});
    p.samples.push_back(PassSample{2, Size{79, 10}, Rect{0, 0, 79, 10}});
    d.participants.push_back(p);

    VirtualClock clock;
    std::uint64_t seq = 0;
    EventEmitter emitter([&seq] { return ++seq; }, clock, "layout");
    const Event e = emitter.emit("layout.oscillation", d.to_json(),
                                 std::nullopt, EventPhase::Direct);
    EXPECT_NO_THROW(e.validate());
    EXPECT_EQ(e.payload.at("participants")
                  .at(0)
                  .at("samples")
                  .at(1)
                  .at("measured")
                  .at("width"),
              79);
    // Deterministic JSON.
    EXPECT_EQ(d.to_json().dump(), d.to_json().dump());
}

TEST(LayoutOscillation, ZeroPassBoundClampsToOne) {
    MockContainer root("root", StackLayout{});
    root.add_leaf("a", Size{2, 2});
    LayoutEngine::Config config;
    config.max_passes = 0; // degenerate: clamped, never UB
    LayoutEngine engine(config);
    LayoutContext ctx = ctx_for(1);
    const LayoutResult r = engine.run(ctx, root, Size{20, 5});
    EXPECT_EQ(r.passes, 1u);
    EXPECT_FALSE(r.settled); // one pass cannot confirm a fixed point
    EXPECT_TRUE(r.oscillated);
}

} // namespace
} // namespace avui::layout::test
