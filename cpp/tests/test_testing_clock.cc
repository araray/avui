// Virtual-clock absolute advance (AVUI-TEST-045): advance_to(target)
// shares one semantics with advance(delta) — forward moves delegate to
// VirtualClock::advance_ms, backward targets raise the typed
// ClockNonMonotonicError record (code "testing.clock_non_monotonic"),
// timers re-phase from the post-jump now with missed-tick accounting,
// and time never fires anything by itself (pump stays explicit).
//
// Targets the avui::testing/clock.hpp contract: free function
// avui::testing::advance_to(VirtualClock&, std::int64_t) plus
// avui::testing::ClockNonMonotonicError : public avui::Error with
// context {clock_now_ms, target_ms} and a non-empty remediation.
#include <gtest/gtest.h>

#include <stdexcept>
#include <vector>

#include <avui/runtime/scheduler.hpp>
#include <avui/testing/clock.hpp>

namespace {

struct Fixture {
    avui::VirtualClock clock;
    avui::Queue queue;
    avui::Scheduler scheduler{clock, queue};

    // Pump due timers into the queue and execute one drain cycle.
    std::size_t pump() {
        scheduler.run_due();
        return queue.drain();
    }
};

TEST(AdvanceTo, ForwardTargetAdvancesByDeltaAndReturnsIt) {
    Fixture f;
    f.clock.set_ms(100);
    EXPECT_EQ(avui::testing::advance_to(f.clock, 250), 150);
    EXPECT_EQ(f.clock.now_ms(), 250);
    EXPECT_EQ(avui::testing::advance_to(f.clock, 250), 0);
    EXPECT_EQ(f.clock.now_ms(), 250);
}

TEST(AdvanceTo, BackwardTargetRaisesTypedRecordAndLeavesClockUntouched) {
    Fixture f;
    f.clock.set_ms(100);
    EXPECT_THROW((void)avui::testing::advance_to(f.clock, -5), std::invalid_argument);
    try {
        (void)avui::testing::advance_to(f.clock, 50);
        FAIL() << "advance_to accepted a backward target";
    } catch (const avui::testing::ClockNonMonotonicError& error) {
        EXPECT_STREQ(error.code().c_str(), "testing.clock_non_monotonic");
        EXPECT_EQ(error.context().at("clock_now_ms").get<std::int64_t>(), 100);
        EXPECT_EQ(error.context().at("target_ms").get<std::int64_t>(), 50);
        EXPECT_FALSE(error.remediation().empty());
    }
    EXPECT_EQ(f.clock.now_ms(), 100);
}

TEST(AdvanceTo, WindowExpiriesFireInDeadlineOrderAfterTheJump) {
    Fixture f;
    std::vector<int> order;
    f.scheduler.call_later(30, [&] { order.push_back(3); });
    f.scheduler.call_later(10, [&] { order.push_back(1); });
    f.scheduler.call_later(20, [&] { order.push_back(2); });

    (void)avui::testing::advance_to(f.clock, 30);
    EXPECT_TRUE(order.empty()); // the jump itself fires nothing
    f.pump();
    EXPECT_EQ(order, (std::vector<int>{1, 2, 3}));
    EXPECT_EQ(f.scheduler.pending_count(), 0u);
}

TEST(AdvanceTo, IntervalTimersRePhaseFromTheJumpTarget) {
    Fixture f;
    int fired = 0;
    f.scheduler.call_every(25, [&] { ++fired; });

    (void)avui::testing::advance_to(f.clock, 100);
    EXPECT_EQ(fired, 0); // re-phase, never burst: one firing per jump
    f.pump();
    EXPECT_EQ(fired, 1);
    EXPECT_EQ(f.queue.counters(avui::Lane::Timer).missed, 3u);

    (void)avui::testing::advance_to(f.clock, 124);
    f.pump();
    EXPECT_EQ(fired, 1); // next deadline anchors at the jump target: 100 + 25

    (void)avui::testing::advance_to(f.clock, 125);
    f.pump();
    EXPECT_EQ(fired, 2);
}

TEST(AdvanceTo, TiedDeadlinesFireInScheduleOrder) {
    Fixture f;
    std::vector<int> order;
    f.scheduler.call_later(10, [&] { order.push_back(1); });
    f.scheduler.call_later(10, [&] { order.push_back(2); });

    (void)avui::testing::advance_to(f.clock, 10);
    f.pump();
    EXPECT_EQ(order, (std::vector<int>{1, 2}));
}

} // namespace
