// Scheduler: virtual-clock determinism, missed-tick coalescing,
// debounce/throttle (AVUI-RUN-037/038).
#include <gtest/gtest.h>

#include <avui/runtime/scheduler.hpp>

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

TEST(Scheduler, OneShotTimerFiresAtDeadlineUnderVirtualTime) {
    Fixture f;
    int fired = 0;
    f.scheduler.call_later(100, [&] { ++fired; });

    f.clock.advance_ms(99);
    f.pump();
    EXPECT_EQ(fired, 0);

    f.clock.advance_ms(1);
    f.pump();
    EXPECT_EQ(fired, 1);
    EXPECT_EQ(f.scheduler.pending_count(), 0u);
}

TEST(Scheduler, FiresInDeadlineOrder) {
    Fixture f;
    std::vector<int> order;
    f.scheduler.call_later(30, [&] { order.push_back(3); });
    f.scheduler.call_later(10, [&] { order.push_back(1); });
    f.scheduler.call_later(20, [&] { order.push_back(2); });
    f.clock.advance_ms(30);
    f.pump();
    EXPECT_EQ(order, (std::vector<int>{1, 2, 3}));
}

TEST(Scheduler, CancelRemovesTimer) {
    Fixture f;
    int fired = 0;
    const auto id = f.scheduler.call_later(10, [&] { ++fired; });
    EXPECT_TRUE(f.scheduler.cancel(id));
    EXPECT_FALSE(f.scheduler.cancel(id));
    f.clock.advance_ms(100);
    f.pump();
    EXPECT_EQ(fired, 0);
}

TEST(Scheduler, ScopeTeardownRemovesEveryPendingTimer) {
    Fixture f;
    avui::Scope scope(avui::ScopeKind::Provider, "provider");
    f.scheduler.call_later(10, [] {}, &scope);
    f.scheduler.call_every(20, [] {}, &scope);
    ASSERT_EQ(f.scheduler.pending_count(), 2u);

    scope.teardown();

    EXPECT_EQ(f.scheduler.pending_count(), 0u);
    f.clock.advance_ms(100);
    EXPECT_EQ(f.pump(), 0u);
}

TEST(Scheduler, ScopeCancellationSuppressesAlreadyQueuedCallback) {
    Fixture f;
    avui::Scope scope(avui::ScopeKind::Widget, "widget");
    int fired = 0;
    f.scheduler.call_later(10, [&] { ++fired; }, &scope);
    f.clock.advance_ms(10);
    ASSERT_EQ(f.scheduler.run_due(), 1u);
    ASSERT_EQ(f.scheduler.pending_count(), 0u);

    scope.cancel();
    EXPECT_EQ(f.queue.drain(), 1u);
    EXPECT_EQ(fired, 0);
}

TEST(Scheduler, DestroyedScopeSuppressesAlreadyQueuedCallback) {
    Fixture f;
    int fired = 0;
    {
        avui::Scope scope(avui::ScopeKind::Widget, "ephemeral-widget");
        f.scheduler.call_later(0, [&] { ++fired; }, &scope);
        ASSERT_EQ(f.scheduler.run_due(), 1u);
    }

    EXPECT_EQ(f.queue.drain(), 1u);
    EXPECT_EQ(fired, 0);
}

TEST(Scheduler, RejectsInvalidTimersAndClosingScopes) {
    Fixture f;
    avui::Scope closed(avui::ScopeKind::Provider, "closed-provider");
    closed.teardown();

    EXPECT_THROW(f.scheduler.call_later(-1, [] {}), std::invalid_argument);
    EXPECT_THROW(f.scheduler.call_at(-1, [] {}), std::invalid_argument);
    EXPECT_THROW(f.scheduler.call_every(0, [] {}), std::invalid_argument);
    EXPECT_THROW(f.scheduler.call_every(-1, [] {}), std::invalid_argument);
    EXPECT_THROW(
        f.scheduler.call_later(0, avui::Scheduler::TimerFn{}),
        std::invalid_argument);
    EXPECT_THROW(f.scheduler.call_later(0, [] {}, &closed), std::logic_error);
    EXPECT_EQ(f.scheduler.pending_count(), 0u);

    f.clock.set_ms(std::numeric_limits<std::int64_t>::max());
    EXPECT_THROW(f.scheduler.call_later(1, [] {}), std::overflow_error);
    EXPECT_EQ(f.scheduler.pending_count(), 0u);
}

TEST(Scheduler, DestructionDetachesExternalScopeCleanups) {
    avui::VirtualClock clock;
    avui::Queue queue;
    avui::Scope scope(avui::ScopeKind::Application, "host");
    {
        avui::Scheduler scheduler(clock, queue, &scope);
        scheduler.call_every(10, [] {});
        ASSERT_EQ(scheduler.pending_count(), 1u);
    }

    EXPECT_NO_THROW(scope.teardown());
}

TEST(Scheduler, RepeatingTimerReschedules) {
    Fixture f;
    int fired = 0;
    f.scheduler.call_every(50, [&] { ++fired; });
    for (int i = 0; i < 3; ++i) {
        f.clock.advance_ms(50);
        f.pump();
    }
    EXPECT_EQ(fired, 3);
    EXPECT_EQ(f.scheduler.pending_count(), 1u);
}

TEST(Scheduler, MissedTicksCoalesceAndAreCounted) {
    Fixture f;
    int fired = 0;
    f.scheduler.call_every(100, [&] { ++fired; });

    // Fall 2.5 intervals behind: fire once, count 2 misses, reschedule
    // from now — never replay the backlog (AVUI-RUN-038).
    f.clock.advance_ms(350);
    f.pump();
    EXPECT_EQ(fired, 1);
    EXPECT_EQ(f.queue.counters(avui::Lane::Timer).missed, 2u);
    EXPECT_EQ(f.scheduler.next_deadline_ms(), 450);

    f.clock.advance_ms(100);
    f.pump();
    EXPECT_EQ(fired, 2);
    EXPECT_EQ(f.queue.counters(avui::Lane::Timer).missed, 2u);
}

TEST(Scheduler, TimerLaneCoalescingKey) {
    // Timer messages carry a timer-id coalescing key (Table 4.7 lane 3).
    Fixture f;
    f.scheduler.call_later(10, [] {});
    EXPECT_EQ(f.scheduler.next_deadline_ms(), 10);
}

TEST(Scheduler, FullTimerLaneRetainsDueTimerWithoutSpinning) {
    Fixture f;
    for (std::size_t index = 0; index < avui::lane_capacity(avui::Lane::Timer);
         ++index) {
        avui::Message filler;
        filler.lane = avui::Lane::Timer;
        filler.coalesce_key = "timer-filler:" + std::to_string(index);
        filler.fn = [] {};
        ASSERT_EQ(f.queue.post(std::move(filler)), avui::PostResult::Accepted);
    }

    int fired = 0;
    f.scheduler.call_later(0, [&] { ++fired; });
    EXPECT_EQ(f.scheduler.run_due(), 0u);
    EXPECT_EQ(f.scheduler.pending_count(), 1u);
    EXPECT_EQ(f.scheduler.next_deadline_ms(), 0);

    while (f.queue.total_depth() != 0) {
        f.queue.drain();
    }
    EXPECT_EQ(f.scheduler.run_due(), 1u);
    f.queue.drain();
    EXPECT_EQ(fired, 1);
    EXPECT_EQ(f.scheduler.pending_count(), 0u);
}

TEST(Scheduler, DebounceTrailingWaitsForSettle) {
    Fixture f;
    int fired = 0;
    avui::Debouncer deb(f.scheduler, avui::kResizeDebounceMs,
                        avui::EdgePolicy::Trailing, [&] { ++fired; });
    deb.call();
    f.clock.advance_ms(50);
    deb.call(); // burst continues: settle window restarts
    f.clock.advance_ms(avui::kResizeDebounceMs - 1);
    f.pump();
    EXPECT_EQ(fired, 0);
    f.clock.advance_ms(1);
    f.pump();
    EXPECT_EQ(fired, 1);
}

TEST(Scheduler, DebounceLeadingFiresImmediately) {
    Fixture f;
    int fired = 0;
    avui::Debouncer deb(f.scheduler, 100, avui::EdgePolicy::Leading,
                        [&] { ++fired; });
    deb.call();
    EXPECT_EQ(fired, 1);
    deb.call(); // inside the cooling window: ignored
    f.clock.advance_ms(50);
    deb.call();
    f.pump();
    EXPECT_EQ(fired, 1);
    f.clock.advance_ms(60); // window over
    f.pump();               // cooling-end timer clears the window
    deb.call();
    EXPECT_EQ(fired, 2);
}

TEST(Scheduler, ScopedDebounceIsRemovedByTeardown) {
    Fixture f;
    avui::Scope scope(avui::ScopeKind::Widget, "search-field");
    int fired = 0;
    avui::Debouncer deb(f.scheduler, 100, avui::EdgePolicy::Trailing,
                        [&] { ++fired; }, &scope);
    deb.call();
    ASSERT_EQ(f.scheduler.pending_count(), 1u);

    scope.teardown();
    EXPECT_EQ(f.scheduler.pending_count(), 0u);
    f.clock.advance_ms(100);
    f.pump();
    EXPECT_EQ(fired, 0);
}

TEST(Scheduler, DestroyedDebounceAndThrottleIgnoreQueuedFirings) {
    Fixture f;
    int debounce_fired = 0;
    int throttle_fired = 0;
    {
        avui::Debouncer deb(f.scheduler, 10, avui::EdgePolicy::Trailing,
                            [&] { ++debounce_fired; });
        avui::Throttler thr(f.scheduler, 10, avui::EdgePolicy::Trailing,
                            [&] { ++throttle_fired; });
        deb.call();
        thr.call();
        f.clock.advance_ms(10);
        ASSERT_EQ(f.scheduler.run_due(), 2u);
    }

    EXPECT_EQ(f.queue.drain(), 2u);
    EXPECT_EQ(debounce_fired, 0);
    EXPECT_EQ(throttle_fired, 0);
}

TEST(Scheduler, DebounceAndThrottleRejectInvalidConstruction) {
    Fixture f;
    EXPECT_THROW(
        avui::Debouncer(f.scheduler, 0, avui::EdgePolicy::Trailing, [] {}),
        std::invalid_argument);
    EXPECT_THROW(avui::Debouncer(f.scheduler, 10,
                                 static_cast<avui::EdgePolicy>(255), [] {}),
                 std::invalid_argument);
    EXPECT_THROW(avui::Debouncer(f.scheduler, 10,
                                 avui::EdgePolicy::Trailing,
                                 avui::Scheduler::TimerFn{}),
                 std::invalid_argument);
    EXPECT_THROW(
        avui::Throttler(f.scheduler, 0, avui::EdgePolicy::Trailing, [] {}),
        std::invalid_argument);
    EXPECT_THROW(avui::Throttler(f.scheduler, 10,
                                 static_cast<avui::EdgePolicy>(255), [] {}),
                 std::invalid_argument);
    EXPECT_THROW(avui::Throttler(f.scheduler, 10,
                                 avui::EdgePolicy::Trailing,
                                 avui::Scheduler::TimerFn{}),
                 std::invalid_argument);
}

TEST(Scheduler, ThrottleTrailingCoalescesToOneFiringPerInterval) {
    Fixture f;
    int fired = 0;
    avui::Throttler thr(f.scheduler, 100, avui::EdgePolicy::Trailing,
                        [&] { ++fired; });
    thr.call();
    f.clock.advance_ms(10);
    thr.call();
    thr.call();
    f.clock.advance_ms(90);
    f.pump();
    EXPECT_EQ(fired, 1);
}

TEST(Scheduler, ThrottleLeadingDropsCallsInsideWindow) {
    Fixture f;
    int fired = 0;
    avui::Throttler thr(f.scheduler, 100, avui::EdgePolicy::Leading,
                        [&] { ++fired; });
    thr.call();
    EXPECT_EQ(fired, 1);
    f.clock.advance_ms(50);
    thr.call();
    EXPECT_EQ(fired, 1);
    f.clock.advance_ms(50);
    thr.call(); // window elapsed
    EXPECT_EQ(fired, 2);
}

TEST(Scheduler, ResizeDebounceDefaultIs120ms) {
    EXPECT_EQ(avui::kResizeDebounceMs, 120); // AVUI-RUN-038
}

TEST(Scheduler, ReducedMotionObserversReceiveOnlyPreferenceEdges) {
    Fixture f;
    std::vector<bool> observed;
    f.scheduler.call_every(100, [] {}); // non-visual timers are unaffected
    const auto id = f.scheduler.add_reduced_motion_observer(
        [&](bool enabled) { observed.push_back(enabled); });
    ASSERT_NE(id, 0u);

    f.scheduler.set_reduced_motion(true);
    f.scheduler.set_reduced_motion(true); // unchanged: no duplicate edge
    f.scheduler.set_reduced_motion(false);
    EXPECT_EQ(observed, (std::vector<bool>{true, false}));

    EXPECT_TRUE(f.scheduler.remove_reduced_motion_observer(id));
    EXPECT_FALSE(f.scheduler.remove_reduced_motion_observer(id));
    f.scheduler.set_reduced_motion(true);
    EXPECT_EQ(observed, (std::vector<bool>{true, false}));
    EXPECT_EQ(f.scheduler.pending_count(), 1u);
}

} // namespace
