// Label/Text baseline widget — grapheme-safe truncation, alignment,
// scheduler-driven marquee, and reduced-motion fallback (AVUI-WID-012).
#include <gtest/gtest.h>

#include <memory>
#include <string>

#include <avui/render/canvas.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/label.hpp>

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
    WidgetConfig c;
    c.id = std::move(id);
    return c;
}

std::string paint_row(Label& label, std::int32_t width) {
    layout::LayoutContext ctx;
    label.measure(ctx, Size{width, 1});
    label.arrange(ctx, Rect{0, 0, width, 1});
    Canvas canvas(Size{width, 1});
    Painter painter(canvas, Rect{0, 0, width, 1});
    label.paint(painter);
    std::string row;
    for (std::int32_t x = 0; x < width; ++x) {
        row += canvas.cell(Point{x, 0}).grapheme;
    }
    return row;
}

TEST(Label, PaintsGraphemeSafeEllipsisAlignmentAndNewlineMarker) {
    Label label(config("label"));
    EXPECT_EQ(label.type_name(), "Label");
    EXPECT_EQ(label.style_role(), "label");

    label.set_text("abcdef");
    EXPECT_EQ(paint_row(label, 4), "abc…");
    label.set_ellipsis(layout::EllipsisPlacement::Start);
    EXPECT_EQ(paint_row(label, 4), "…def");
    label.set_ellipsis(layout::EllipsisPlacement::Middle);
    EXPECT_EQ(paint_row(label, 5), "ab…ef");

    label.set_text("hi");
    label.set_align(LabelAlign::Center);
    EXPECT_EQ(paint_row(label, 6), "  hi  ");
    label.set_align(LabelAlign::Right);
    EXPECT_EQ(paint_row(label, 6), "    hi");

    label.set_align(LabelAlign::Left);
    label.set_text("first\nsecond");
    EXPECT_EQ(paint_row(label, 8), "first…  ");

    label.set_text("a\xCC\x81" "b"); // a + combining acute, then b
    label.set_max_length(1);
    const std::string row = paint_row(label, 2);
    EXPECT_EQ(row.substr(0, 3), "a\xCC\x81");
    EXPECT_EQ(row.substr(3), " ");
}

TEST(Label, ValidatesPropertiesAndSelectableControlsFocusability) {
    Label label(config("label"));
    EXPECT_FALSE(label.focusable());
    label.set_selectable(true);
    EXPECT_TRUE(label.focusable());
    EXPECT_THROW(label.set_max_length(-1), PropertyError);
    EXPECT_THROW(label.set_marquee_speed(0.0), PropertyError);
    EXPECT_THROW(label.set_marquee_gap(-1), PropertyError);

    label.set_text("full accessible name");
    label.set_max_length(4);
    const nlohmann::json inspected = label.inspect();
    EXPECT_EQ(inspected["accessible_name"], "full accessible name");
    EXPECT_EQ(inspected["label"]["max_length"], 4);
}

TEST(Label, MarqueeTicksOnlyThroughSchedulerAndCancelsAfterDetach) {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.scheduler = &scheduler;
    WidgetTree tree(tree_config);

    auto owner = std::make_unique<Label>(config("ticker"));
    owner->set_text("abcdef");
    owner->set_marquee(true);
    owner->set_marquee_speed(2.2); // ceil -> 3 invalidations/s
    Label& label = static_cast<Label&>(tree.mount_root(std::move(owner)));
    layout::LayoutContext ctx;
    label.measure(ctx, Size{3, 1});
    label.arrange(ctx, Rect{0, 0, 3, 1});

    EXPECT_EQ(label.marquee_offset(), 0u);
    queue.drain(); // on_mount arms the timer
    EXPECT_TRUE(label.marquee_armed());
    EXPECT_EQ(label.marquee_interval_ms(), 333);
    EXPECT_EQ(scheduler.pending_count(), 1u);

    clock.advance_ms(label.marquee_interval_ms());
    EXPECT_EQ(scheduler.run_due(), 1u);
    EXPECT_EQ(label.marquee_offset(), 0u); // tick is queue-mediated
    queue.drain();
    EXPECT_EQ(label.marquee_offset(), 1u);

    tree.suspend_all();
    queue.drain();
    EXPECT_FALSE(label.marquee_armed());
    EXPECT_EQ(scheduler.pending_count(), 0u);
    tree.resume_all();
    queue.drain();
    EXPECT_TRUE(label.marquee_armed());

    std::unique_ptr<Widget> detached = tree.unmount("ticker");
    ASSERT_NE(detached, nullptr);
    queue.drain(); // on_unmount runs after tree() was cleared
    EXPECT_EQ(scheduler.pending_count(), 0u);
    detached.reset();
}

TEST(Label, ReducedMotionUsesStaticEllipsisAndNeverArmsTimer) {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    scheduler.set_reduced_motion(true);
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.scheduler = &scheduler;
    WidgetTree tree(tree_config);

    auto owner = std::make_unique<Label>(config("still"));
    owner->set_text("abcdef");
    owner->set_marquee(true);
    Label& label = static_cast<Label&>(tree.mount_root(std::move(owner)));
    queue.drain();

    EXPECT_FALSE(label.marquee_armed());
    EXPECT_EQ(scheduler.pending_count(), 0u);
    EXPECT_EQ(paint_row(label, 4), "abc…");

    scheduler.set_reduced_motion(false);
    EXPECT_TRUE(label.marquee_armed());
    EXPECT_EQ(scheduler.pending_count(), 1u);
    scheduler.set_reduced_motion(true);
    EXPECT_FALSE(label.marquee_armed());
    EXPECT_EQ(scheduler.pending_count(), 0u);
}

TEST(Label, WidgetScopeCancellationSuppressesAndTeardownRemovesMarqueeTimer) {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    Scope view_scope(ScopeKind::View, "view:main");
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.scheduler = &scheduler;
    tree_config.parent_scope = &view_scope;
    WidgetTree tree(tree_config);

    auto owner = std::make_unique<Label>(config("scoped-ticker"));
    owner->set_text("abcdef");
    owner->set_marquee(true);
    Label& label = static_cast<Label&>(tree.mount_root(std::move(owner)));
    layout::LayoutContext ctx;
    label.measure(ctx, Size{3, 1});
    label.arrange(ctx, Rect{0, 0, 3, 1});
    queue.drain();
    ASSERT_TRUE(label.marquee_armed());
    ASSERT_EQ(scheduler.pending_count(), 1u);
    Scope* widget_scope = label.widget_scope();
    ASSERT_NE(widget_scope, nullptr);

    widget_scope->cancel();
    clock.advance_ms(label.marquee_interval_ms());
    EXPECT_EQ(scheduler.run_due(), 1u);
    queue.drain();
    EXPECT_EQ(label.marquee_offset(), 0u);
    EXPECT_EQ(scheduler.pending_count(), 1u);

    widget_scope->teardown();
    EXPECT_EQ(scheduler.pending_count(), 0u);
}

} // namespace
} // namespace avui::widgets::test
