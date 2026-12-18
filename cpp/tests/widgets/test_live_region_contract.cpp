// Live-region widget contract (AVUI-OBS-029, AVUI-OBS-030) — the C++ mirror of
// python/tests/test_live_region_contract.py: a scoped scheduler timer
// holding its owner through a weak guard, armed only through the
// contract gates, idempotent swap-to-zero cancellation, the six re-arm
// hooks, tick bodies touching only bounded phase state, and never a
// thread or a wall-clock read (the absence scan below covers both trees).
#include <gtest/gtest.h>

#include <fstream>
#include <iterator>
#include <memory>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <avui/backend/headless.hpp>
#include <avui/data/transforms.hpp>
#include <avui/render/canvas.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/presentation.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/progress_bar.hpp>

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
    WidgetConfig c;
    c.id = std::move(id);
    return c;
}

std::string paint_row(ProgressBar& bar, std::int32_t width) {
    layout::LayoutContext ctx;
    bar.measure(ctx, Size{width, 1});
    bar.arrange(ctx, Rect{0, 0, width, 1});
    Canvas canvas(Size{width, 1});
    Painter painter(canvas, Rect{0, 0, width, 1});
    bar.paint(painter);
    std::string out;
    for (std::int32_t x = 0; x < width; ++x) {
        out += canvas.cell(Point{x, 0}).grapheme;
    }
    return out;
}

#ifndef AVUI_SOURCE_DIR
#define AVUI_SOURCE_DIR "../.."
#endif

struct AnimatedSource {
    const char *relative;
    bool python;
};

const AnimatedSource kAnimatedSources[] = {
    {"/cpp/src/widgets/progress_bar.cpp", false},
    {"/cpp/src/widgets/label.cpp", false},
    {"/cpp/include/avui/widgets/progress_bar.hpp", false},
    {"/cpp/include/avui/widgets/label.hpp", false},
    {"/python/avui/widgets/progress_bar.py", true},
    {"/python/avui/widgets/label.py", true},
};

const char *const kForbiddenCppTokens[] = {
    "std::thread", "pthread",    "std::chrono", "system_clock",
    "steady_clock", "clock_gettime", "gettimeofday", ".join(",
    ".start(",
};

const char *const kForbiddenPythonTokens[] = {
    "threading",  "Thread(",   "ThreadExecutor", "ThreadPool",
    "run_in_executor", "to_thread", "time.time", "time.monotonic",
    "perf_counter", "datetime", "date.today", "time.sleep",
    "time.gmtime", ".start(",
};

struct LiveRegionFixture : ::testing::Test {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler{clock, queue};
    std::shared_ptr<data::TransformRegistry> transforms =
        data::TransformRegistry::with_builtins();
    WidgetTree::Config tree_config;
    std::unique_ptr<WidgetTree> tree;

    void SetUp() override {
        tree_config.queue = &queue;
        tree_config.scheduler = &scheduler;
        tree_config.transforms = transforms.get();
        tree = std::make_unique<WidgetTree>(tree_config);
    }

    ProgressBar& mount_progress(std::unique_ptr<ProgressBar> owner) {
        owner->set_indeterminate(true);
        ProgressBar& bar =
            static_cast<ProgressBar&>(tree->mount_root(std::move(owner)));
        queue.drain();
        // The tick advances animation_phase modulo the laid-out content
        // width, so the mounted bar needs a real content rect.
        layout::LayoutContext ctx;
        bar.measure(ctx, Size{8, 1});
        bar.arrange(ctx, Rect{0, 0, 8, 1});
        return bar;
    }

    Label& mount_label(std::unique_ptr<Label> owner) {
        owner->set_marquee(true);
        owner->set_marquee_speed(10.0);
        Label& label =
            static_cast<Label&>(tree->mount_root(std::move(owner)));
        queue.drain();
        return label;
    }
};

// --- OBS-029: arming gates and the six re-arm hooks ---

TEST_F(LiveRegionFixture, ProgressBarArmsOnlyThroughTheContractGates) {
    ProgressBar& bar =
        mount_progress(std::make_unique<ProgressBar>(config("pb-gates")));
    EXPECT_TRUE(bar.animation_armed());

    // Activity gate: a LOADING-presented bar never arms.
    bar.set_presentation_state(PresentationState::Loading);
    EXPECT_FALSE(bar.animation_armed());
    bar.set_presentation_state(PresentationState::Normal);
    EXPECT_TRUE(bar.animation_armed());

    // on_suspend / on_resume re-arm (posted hooks drain on the queue).
    tree->suspend_all();
    queue.drain();
    EXPECT_FALSE(bar.animation_armed());
    tree->resume_all();
    queue.drain();
    EXPECT_TRUE(bar.animation_armed());

    // on_reduced_motion_changed re-arm.
    scheduler.set_reduced_motion(true);
    EXPECT_FALSE(bar.animation_armed());
    EXPECT_EQ(scheduler.pending_count(), 0u);
    scheduler.set_reduced_motion(false);
    EXPECT_TRUE(bar.animation_armed());

    // on_unmount cancels; on_mount re-arms (unmount enters DISPOSING, so
    // the re-arm half is proven on a fresh second widget).
    auto unmounted = tree->unmount("pb-gates");
    ASSERT_NE(unmounted, nullptr);
    queue.drain();
    EXPECT_EQ(scheduler.pending_count(), 0u);
    ProgressBar& second = mount_progress(
        std::make_unique<ProgressBar>(config("pb-gates-2")));
    EXPECT_TRUE(second.animation_armed());
    EXPECT_FALSE(bar.animation_armed());
}

TEST_F(LiveRegionFixture, LabelArmsOnlyThroughTheContractGates) {
    Label& label =
        mount_label(std::make_unique<Label>(config("label-gates")));
    label.set_text("marquee-contract-scrolling-text");
    EXPECT_TRUE(label.marquee_armed());

    // Activity gate: switching the marquee off disarms.
    label.set_marquee(false);
    EXPECT_FALSE(label.marquee_armed());
    label.set_marquee(true);
    EXPECT_TRUE(label.marquee_armed());

    tree->suspend_all();
    queue.drain();
    EXPECT_FALSE(label.marquee_armed());
    tree->resume_all();
    queue.drain();
    EXPECT_TRUE(label.marquee_armed());

    scheduler.set_reduced_motion(true);
    EXPECT_FALSE(label.marquee_armed());
    EXPECT_EQ(scheduler.pending_count(), 0u);
    scheduler.set_reduced_motion(false);
    EXPECT_TRUE(label.marquee_armed());

    auto unmounted = tree->unmount("label-gates");
    ASSERT_NE(unmounted, nullptr);
    queue.drain();
    EXPECT_EQ(scheduler.pending_count(), 0u);
    Label& second =
        mount_label(std::make_unique<Label>(config("label-gates-2")));
    EXPECT_TRUE(second.marquee_armed());
    EXPECT_FALSE(label.marquee_armed());
}

TEST(ProgressBar, UnmountedWidgetNeverArmsATimer) {
    ProgressBar bar(config("pb-never"));
    bar.set_indeterminate(true);
    Label label(config("label-never"));
    label.set_text("unmounted scrolling text");
    label.set_marquee(true);
    // No tree means no scheduler: arming requests find nothing.
    EXPECT_FALSE(bar.animation_armed());
    EXPECT_FALSE(label.marquee_armed());
}

// --- OBS-029: ticks touch only bounded phase state ---

TEST_F(LiveRegionFixture, ProgressBarTickAdvancesOnlyBoundedPhase) {
    ProgressBar& bar =
        mount_progress(std::make_unique<ProgressBar>(config("pb-tick")));
    EXPECT_EQ(bar.animation_phase(), 0u);

    clock.advance_ms(100);
    EXPECT_EQ(scheduler.run_due(), 1u);
    queue.drain();
    EXPECT_EQ(bar.animation_phase(), 1u);

    // Five single-interval rounds post while the previous message is still
    // pending: the queue coalesces them and the drain ticks once.
    for (int i = 0; i < 5; ++i) {
        clock.advance_ms(100);
        EXPECT_EQ(scheduler.run_due(), 1u);
    }
    EXPECT_EQ(queue.counters(Lane::Timer).coalesced, 4u);
    queue.drain();
    EXPECT_EQ(bar.animation_phase(), 2u);
}

TEST_F(LiveRegionFixture, LabelTickAdvancesOnlyBoundedOffset) {
    Label& label =
        mount_label(std::make_unique<Label>(config("label-tick")));
    label.set_text("tick-scrolling-text-payload");
    const std::int64_t interval = label.marquee_interval_ms();
    EXPECT_EQ(label.marquee_offset(), 0u);

    clock.advance_ms(interval);
    EXPECT_EQ(scheduler.run_due(), 1u);
    queue.drain();
    EXPECT_EQ(label.marquee_offset(), 1u);

    for (int i = 0; i < 5; ++i) {
        clock.advance_ms(interval);
        EXPECT_EQ(scheduler.run_due(), 1u);
    }
    EXPECT_EQ(queue.counters(Lane::Timer).coalesced, 4u);
    queue.drain();
    EXPECT_EQ(label.marquee_offset(), 2u);
}

TEST_F(LiveRegionFixture, StalePostedTickIsAWeakGuardNoop) {
    auto owner = std::make_unique<ProgressBar>(config("pb-gone"));
    owner->set_indeterminate(true);
    ProgressBar* bar = owner.get();
    tree->mount_root(std::move(owner));
    queue.drain();
    ASSERT_TRUE(bar->animation_armed());

    // One tick posted but not drained, then the owner is unmounted and
    // destroyed: the posted closure holds only the weak alive_ guard, so
    // the stale tick must no-op instead of touching freed state.
    clock.advance_ms(100);
    EXPECT_EQ(scheduler.run_due(), 1u);
    auto unmounted = tree->unmount("pb-gone");
    unmounted.reset();
    EXPECT_NO_THROW(queue.drain());
    EXPECT_EQ(scheduler.pending_count(), 0u);
}

TEST_F(LiveRegionFixture, DisposeStaysCancelledAndThrowFree) {
    ProgressBar& bar =
        mount_progress(std::make_unique<ProgressBar>(config("pb-dispose")));
    auto unmounted = tree->unmount("pb-dispose");
    queue.drain();
    EXPECT_EQ(scheduler.pending_count(), 0u);
    // C++ cancels through on_unmount; the base on_dispose is a no-op
    // (no per-widget error-collecting override, unlike the Python twin).
    EXPECT_NO_THROW(tree->dispose(*unmounted));
    EXPECT_EQ(scheduler.pending_count(), 0u);
}

std::vector<std::string> run_contract_scenario() {
    // Double-run identity (OBS-029/invariant 6): a fresh runtime per
    // run, driven only by the injected virtual clock.
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler{clock, queue};
    auto transforms = data::TransformRegistry::with_builtins();
    WidgetTree::Config cfg;
    cfg.queue = &queue;
    cfg.scheduler = &scheduler;
    cfg.transforms = transforms.get();
    auto tree = std::make_unique<WidgetTree>(cfg);
    auto owner = std::make_unique<ProgressBar>(config("pb-scenario"));
    owner->set_indeterminate(true);
    ProgressBar& bar = static_cast<ProgressBar&>(tree->mount_root(
        std::move(owner)));
    queue.drain();

    std::vector<std::string> frames;
    for (int i = 0; i < 4; ++i) {
        clock.advance_ms(100);
        scheduler.run_due();
        queue.drain();
        frames.push_back(paint_row(bar, 8));
        frames.push_back(std::to_string(bar.animation_phase()));
    }
    tree->suspend_all();
    queue.drain();
    clock.advance_ms(300);
    scheduler.run_due();
    queue.drain();
    frames.push_back(paint_row(bar, 8));
    frames.push_back(std::to_string(bar.animation_phase()));
    tree->resume_all();
    queue.drain();
    clock.advance_ms(100);
    scheduler.run_due();
    queue.drain();
    frames.push_back(paint_row(bar, 8));
    frames.push_back(std::to_string(bar.animation_phase()));
    tree->unmount("pb-scenario");
    queue.drain();
    return frames;
}

TEST(ProgressBar, ContractScenarioIsVirtualClockDeterministic) {
    EXPECT_EQ(run_contract_scenario(), run_contract_scenario());
}

// --- OBS-029: one damaged frame per coalesced tick batch ---

std::int64_t widget_interval(ProgressBar& bar) {
    (void)bar;
    return 100;
}
std::int64_t widget_interval(Label& label) { return label.marquee_interval_ms(); }

template <typename WidgetT, typename MountFn>
void run_frame_stats_scenario(MountFn mount) {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler{clock, queue};
    auto transforms = data::TransformRegistry::with_builtins();
    backend::HeadlessBackend backend{
        backend::HeadlessBackend::Config{Size{24, 4}, "1.0", 64}};
    backend.initialize();
    render::FramePipeline pipeline{backend, clock};
    WidgetTree::Config cfg;
    cfg.queue = &queue;
    cfg.scheduler = &scheduler;
    cfg.transforms = transforms.get();
    cfg.pipeline = &pipeline;
    auto tree = std::make_unique<WidgetTree>(cfg);
    WidgetT& widget = mount(*tree, queue);
    (void)widget;

    const auto first = pipeline.render_frame();
    ASSERT_TRUE(first.has_value());
    EXPECT_TRUE(first->commit_succeeded);

    const std::int64_t interval = widget_interval(widget);
    for (int i = 0; i < 5; ++i) {
        clock.advance_ms(interval);
        EXPECT_EQ(scheduler.run_due(), 1u);
    }
    EXPECT_EQ(queue.counters(Lane::Timer).coalesced, 4u);
    queue.drain();
    const auto batch = pipeline.render_frame();
    ASSERT_TRUE(batch.has_value());
    // Five timer firings coalesced into one drained tick: exactly one
    // damage rectangle, the animated row, regardless of batch size.
    EXPECT_EQ(batch->damage_rects, 1u);
    EXPECT_GE(batch->damaged_area, 24);

    // A second, smaller batch still commits exactly one damaged frame.
    for (int i = 0; i < 3; ++i) {
        clock.advance_ms(interval);
        EXPECT_EQ(scheduler.run_due(), 1u);
    }
    queue.drain();
    const auto again = pipeline.render_frame();
    ASSERT_TRUE(again.has_value());
    EXPECT_EQ(again->damage_rects, 1u);
}

TEST(ProgressBar, CoalescedTickBatchRendersOneDamagedFrame) {
    run_frame_stats_scenario<ProgressBar>([](WidgetTree& tree, Queue& queue) -> ProgressBar& {
        auto owner = std::make_unique<ProgressBar>(config("pb-frames"));
        owner->set_indeterminate(true);
        ProgressBar& bar =
            static_cast<ProgressBar&>(tree.mount_root(std::move(owner)));
        queue.drain();
        return bar;
    });
}

TEST(Label, CoalescedTickBatchRendersOneDamagedFrame) {
    run_frame_stats_scenario<Label>([](WidgetTree& tree, Queue& queue) -> Label& {
        auto owner = std::make_unique<Label>(config("label-frames"));
        owner->set_text("frame-stats-scrolling-marquee-text");
        owner->set_marquee(true);
        owner->set_marquee_speed(10.0);
        Label& label =
            static_cast<Label&>(tree.mount_root(std::move(owner)));
        queue.drain();
        return label;
    });
}

// --- OBS-030: no threads, no wall clocks, in either tree ---

template <std::size_t N>
void forbid_tokens(const std::string& path, const std::string& text,
                   const char *const (&tokens)[N]) {
    for (const char *token : tokens) {
        EXPECT_EQ(text.find(token), std::string::npos)
            << path << " mentions " << token;
    }
}

TEST(LiveRegionSources, NeverReferenceThreadsOrWallClocks) {
    int scanned = 0;
    for (const AnimatedSource& source : kAnimatedSources) {
        const std::string path =
            std::string(AVUI_SOURCE_DIR) + source.relative;
        std::ifstream stream(path, std::ios::in | std::ios::binary);
        ASSERT_TRUE(stream.is_open()) << "cannot read " << path;
        std::string text((std::istreambuf_iterator<char>(stream)),
                        std::istreambuf_iterator<char>());
        ++scanned;
        if (source.python) {
            forbid_tokens(path, text, kForbiddenPythonTokens);
        } else {
            forbid_tokens(path, text, kForbiddenCppTokens);
        }
    }
    EXPECT_GT(scanned, 0);
}

} // namespace
} // namespace avui::widgets::test
