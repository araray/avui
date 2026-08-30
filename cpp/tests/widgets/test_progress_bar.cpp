// ProgressBar range/formatting/animation contract (AVUI-WID-016).
#include <gtest/gtest.h>

#include <memory>
#include <string>
#include <utility>

#include <avui/data/transforms.hpp>
#include <avui/render/canvas.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/progress_bar.hpp>

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
    WidgetConfig c;
    c.id = std::move(id);
    return c;
}

std::string paint_row(ProgressBar& bar, std::int32_t width) {
    layout::LayoutContext layout;
    bar.measure(layout, Size{width, 1});
    bar.arrange(layout, Rect{0, 0, width, 1});
    Canvas canvas(Size{width, 1});
    Painter painter(canvas, Rect{0, 0, width, 1});
    bar.paint(painter);
    std::string out;
    for (std::int32_t x = 0; x < width; ++x) {
        out += canvas.cell(Point{x, 0}).grapheme;
    }
    return out;
}

struct ProgressFixture : ::testing::Test {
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

    ProgressBar& mount(std::unique_ptr<ProgressBar> owner) {
        ProgressBar& bar =
            static_cast<ProgressBar&>(tree->mount_root(std::move(owner)));
        queue.drain();
        return bar;
    }
};

TEST(ProgressBar, ClampIsDefaultErrorPolicyRejectsAndRangeIsAtomic) {
    ProgressBar bar(config("progress"));
    EXPECT_EQ(bar.clamp_policy(), ProgressClampPolicy::Clamp);
    bar.set_value(120.0);
    EXPECT_DOUBLE_EQ(bar.value(), 100.0);
    bar.set_value(-5.0);
    EXPECT_DOUBLE_EQ(bar.value(), 0.0);

    bar.set_value(75.0);
    bar.set_range(50.0, 60.0);
    EXPECT_DOUBLE_EQ(bar.min(), 50.0);
    EXPECT_DOUBLE_EQ(bar.max(), 60.0);
    EXPECT_DOUBLE_EQ(bar.value(), 60.0); // reconciled after atomic range set

    bar.set_clamp_policy(ProgressClampPolicy::Error);
    EXPECT_THROW(bar.set_value(61.0), PropertyError);
    EXPECT_DOUBLE_EQ(bar.value(), 60.0);
    EXPECT_THROW(bar.set_range(70.0, 60.0), PropertyError);
    EXPECT_THROW(bar.set_max(55.0), PropertyError); // excludes current value
}

TEST(ProgressBarGolden, ZeroSpanRendersEmptyTrackWithValueText) {
    ProgressBar bar(config("zero"));
    bar.set_range(5.0, 5.0);
    EXPECT_DOUBLE_EQ(bar.value(), 5.0);
    EXPECT_EQ(paint_row(bar, 8), "---5----");
    EXPECT_EQ(bar.accessible_value_text(), "5 (range 5 to 5)");
}

TEST_F(ProgressFixture, RegisteredFormatterDrivesVisualAndAccessibleValue) {
    auto owner = std::make_unique<ProgressBar>(config("formatted"));
    owner->set_value(25.0);
    owner->set_formatter("percent");
    ProgressBar& bar = mount(std::move(owner));

    EXPECT_EQ(bar.formatted_value(), "25%");
    EXPECT_EQ(bar.accessible_value_text(), "25% (range 0 to 100)");
    EXPECT_EQ(paint_row(bar, 10), "##-25%----");
    const nlohmann::json inspected = bar.inspect();
    EXPECT_EQ(inspected["accessibility"]["role"], "progressbar");
    EXPECT_EQ(inspected["accessibility"]["value_text"],
              "25% (range 0 to 100)");
    EXPECT_TRUE(inspected["progress_bar"]["formatter_error"].is_null());
}

TEST_F(ProgressFixture, UnknownFormatterIsVisibleAndNeverExecutesAdHocCode) {
    auto owner = std::make_unique<ProgressBar>(config("bad-format"));
    owner->set_formatter("app.not_registered");
    ProgressBar& bar = mount(std::move(owner));
    std::string error;
    EXPECT_EQ(bar.formatted_value(&error), "(format error)");
    EXPECT_NE(error.find("transform.unknown"), std::string::npos);
    EXPECT_EQ(bar.inspect()["progress_bar"]["formatter_error"], error);
}

TEST_F(ProgressFixture, IndeterminateMovesOnlyOnSchedulerTicksAndCancels) {
    auto owner = std::make_unique<ProgressBar>(config("working"));
    owner->set_indeterminate(true);
    ProgressBar& bar = mount(std::move(owner));
    layout::LayoutContext layout;
    bar.measure(layout, Size{8, 1});
    bar.arrange(layout, Rect{0, 0, 8, 1});

    EXPECT_TRUE(bar.pseudo_state("indeterminate"));
    EXPECT_TRUE(bar.animation_armed());
    EXPECT_EQ(bar.animation_phase(), 0u);
    clock.advance_ms(100);
    EXPECT_EQ(scheduler.run_due(), 1u);
    EXPECT_EQ(bar.animation_phase(), 0u); // scheduler posts to the queue
    queue.drain();
    EXPECT_EQ(bar.animation_phase(), 1u);

    bar.set_presentation_state(PresentationState::Loading);
    EXPECT_FALSE(bar.animation_armed());
    EXPECT_EQ(scheduler.pending_count(), 0u);
    bar.set_presentation_state(PresentationState::Normal);
    EXPECT_TRUE(bar.animation_armed());

    std::unique_ptr<Widget> detached = tree->unmount("working");
    queue.drain();
    EXPECT_EQ(scheduler.pending_count(), 0u);
    detached.reset();
}

TEST(ProgressBarGolden, ReducedMotionUsesStaticBusyMarkerAndText) {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    scheduler.set_reduced_motion(true);
    WidgetTree::Config tc;
    tc.queue = &queue;
    tc.scheduler = &scheduler;
    WidgetTree tree(tc);

    auto owner = std::make_unique<ProgressBar>(config("still"));
    owner->set_indeterminate(true);
    ProgressBar& bar =
        static_cast<ProgressBar&>(tree.mount_root(std::move(owner)));
    queue.drain();

    EXPECT_FALSE(bar.animation_armed());
    EXPECT_EQ(scheduler.pending_count(), 0u);
    EXPECT_EQ(paint_row(bar, 12), "*-working…--");
    EXPECT_EQ(bar.accessible_value_text(), "working");

    scheduler.set_reduced_motion(false);
    EXPECT_TRUE(bar.animation_armed());
    EXPECT_EQ(scheduler.pending_count(), 1u);
    scheduler.set_reduced_motion(true);
    EXPECT_FALSE(bar.animation_armed());
    EXPECT_EQ(scheduler.pending_count(), 0u);
}

TEST(ProgressBarGolden, DataPresentationStateReplacesNormalBarContent) {
    ProgressBar bar(config("loading"));
    bar.set_presentation_state(PresentationState::Loading);
    EXPECT_EQ(paint_row(bar, 10), "loading…  ");
}

} // namespace
} // namespace avui::widgets::test
