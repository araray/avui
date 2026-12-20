// Timer facade: scope-visible capacity accounting and teardown joins
// (AVUI-RUN-044) plus the motion-degradation ladder (AVUI-RUN-046).
#include <gtest/gtest.h>

#include <cstddef>
#include <stdexcept>
#include <string>
#include <vector>

#include <avui/runtime/application.hpp>
#include <avui/runtime/scheduler.hpp>

namespace {

struct Fixture {
    avui::VirtualClock clock;
    avui::Queue queue;
    avui::Scheduler scheduler{clock, queue};
    avui::TimerFacade facade{scheduler};

    // Pump due timers into the queue and execute one drain cycle.
    std::size_t pump() {
        scheduler.run_due();
        return queue.drain();
    }
};

TEST(TimerFacade, OneShotFiresOnceAndHandleTracksState) {
    Fixture f;
    int fired = 0;
    const auto handle = f.facade.call_later(100, [&] { ++fired; });

    EXPECT_TRUE(handle.active());
    EXPECT_EQ(f.facade.pending_count(), 1u);
    EXPECT_EQ(f.facade.scope_pending(&f.facade.default_scope()), 1u);

    f.clock.advance_ms(99);
    f.pump();
    EXPECT_EQ(fired, 0);
    EXPECT_TRUE(handle.active());

    f.clock.advance_ms(1);
    f.pump();
    EXPECT_EQ(fired, 1);
    EXPECT_FALSE(handle.active());
    EXPECT_EQ(f.facade.pending_count(), 0u);
    EXPECT_EQ(f.facade.scope_pending(&f.facade.default_scope()), 0u);

    // Cancelling a fired handle is a no-op.
    handle.cancel();
    EXPECT_FALSE(handle.active());
}

TEST(TimerFacade, CallAtFiresAtDeadline) {
    Fixture f;
    int fired = 0;
    (void)f.facade.call_at(500, [&] { ++fired; });
    f.clock.advance_ms(499);
    f.pump();
    EXPECT_EQ(fired, 0);
    f.clock.advance_ms(1);
    f.pump();
    EXPECT_EQ(fired, 1);
}

TEST(TimerFacade, RepeatingFiresEachTickUntilCancel) {
    Fixture f;
    int fired = 0;
    const auto handle = f.facade.call_every(20, [&] { ++fired; });
    for (int i = 0; i < 3; ++i) {
        f.clock.advance_ms(20);
        f.pump();
    }
    EXPECT_EQ(fired, 3);
    EXPECT_TRUE(handle.active());

    handle.cancel();
    EXPECT_FALSE(handle.active());
    f.clock.advance_ms(100);
    EXPECT_EQ(f.pump(), 0u);
    EXPECT_EQ(fired, 3);
    EXPECT_EQ(f.scheduler.pending_count(), 0u);
}

TEST(TimerFacade, StallRephasesWithoutBurst) {
    // A 95 ms stall coalesces the missed repeating ticks into one firing;
    // the next deadline re-phases from the current monotonic time
    // (AVUI-RUN-038 missed-tick policy).
    Fixture f;
    int fired = 0;
    (void)f.facade.call_every(16, [&] { ++fired; });
    f.clock.advance_ms(95);
    f.pump();
    EXPECT_EQ(fired, 1);
    f.clock.advance_ms(16);
    f.pump();
    EXPECT_EQ(fired, 2);
}

TEST(TimerFacade, CancelIsIdempotent) {
    Fixture f;
    int fired = 0;
    const auto handle = f.facade.call_later(10, [&] { ++fired; });
    handle.cancel();
    handle.cancel();
    f.clock.advance_ms(50);
    EXPECT_EQ(f.pump(), 0u);
    EXPECT_EQ(fired, 0);
    EXPECT_EQ(f.facade.pending_count(), 0u);
}

TEST(TimerFacade, RejectsInvalidCallbacksAndClosingScopes) {
    Fixture f;
    avui::Scope closed(avui::ScopeKind::Provider, "closed");
    closed.teardown();

    EXPECT_THROW(f.facade.call_later(0, avui::TimerFacade::TimerFn{}),
                 std::invalid_argument);
    EXPECT_THROW(f.facade.call_later(0, [] {}, &closed),
                 std::logic_error);
    EXPECT_EQ(f.facade.pending_count(), 0u);
    EXPECT_EQ(f.facade.overflow_count(), 0u);
}

TEST(TimerFacade, PerScopeCapRefusesWithTypedErrorAndCounters) {
    Fixture f;
    avui::Scope scope(avui::ScopeKind::Widget, "capped-widget");
    std::vector<avui::TimerHandle> handles;
    handles.reserve(257);
    for (std::size_t i = 0; i < 256; ++i) {
        handles.push_back(f.facade.call_every(10, [] {}, &scope));
    }
    EXPECT_EQ(f.facade.scope_pending(&scope), 256u);
    EXPECT_EQ(f.facade.pending_count(), 256u);
    EXPECT_EQ(f.facade.overflow_count(), 0u);

    // AVUI-PLG-025. Repeat the refusal before inspecting the live state.
    for (int attempt = 0; attempt < 2; ++attempt) {
        try {
            (void)f.facade.call_every(10, [] {}, &scope);
            ADD_FAILURE() << "expected TimerScopeCapacityError";
        } catch (const avui::TimerScopeCapacityError& error) {
            EXPECT_EQ(std::string(error.code()),
                      "runtime.timer_scope_capacity_exhausted");
            EXPECT_TRUE(error.retry_safe());
            EXPECT_EQ(error.context().at("scope").get<std::string>(),
                      scope.name());
            EXPECT_EQ(error.context().at("pending"), 256);
            EXPECT_EQ(error.context().at("ceiling"), 256);
        }
    }
    EXPECT_EQ(f.facade.overflow_count(), 2u);
    EXPECT_EQ(f.facade.scope_overflow_count(&scope), 2u);
    EXPECT_EQ(f.facade.pending_count(), 256u);

    // A second scope is unaffected; ceilings are per scope.
    avui::Scope other(avui::ScopeKind::Widget, "other-widget");
    (void)f.facade.call_every(10, [] {}, &other);
    EXPECT_EQ(f.facade.scope_pending(&other), 1u);
    EXPECT_EQ(f.facade.scope_overflow_count(&other), 0u);

    // Freeing one slot admits one more start.
    handles.front().cancel();
    EXPECT_EQ(f.facade.scope_pending(&scope), 255u);
    (void)f.facade.call_every(10, [] {}, &scope);
    EXPECT_EQ(f.facade.scope_pending(&scope), 256u);
    EXPECT_EQ(f.facade.overflow_count(), 2u);
}

TEST(TimerFacade, ScopeTeardownJoinsEveryPendingTimer) {
    Fixture f;
    avui::Scope scope(avui::ScopeKind::View, "joined-view");
    int fired = 0;
    (void)f.facade.call_later(10, [&] { ++fired; }, &scope);
    (void)f.facade.call_every(20, [&] { ++fired; }, &scope);
    (void)f.facade.call_every(30, [] {}, &scope);
    ASSERT_EQ(f.facade.scope_pending(&scope), 3u);

    scope.teardown();

    EXPECT_EQ(f.facade.pending_count(), 0u);
    EXPECT_EQ(f.facade.scope_pending(&scope), 0u);
    EXPECT_EQ(f.scheduler.pending_count(), 0u);
    f.clock.advance_ms(100);
    EXPECT_EQ(f.pump(), 0u);
    EXPECT_EQ(fired, 0);
}

TEST(TimerFacade, RaisingCallbackDoesNotLeakCapacity) {
    // The one-shot shim forgets its bookkeeping before invoking the
    // callback, so an exception escaping through the drain leaves no
    // pending slot behind.
    Fixture f;
    avui::Scope scope(avui::ScopeKind::Widget, "raising");
    (void)f.facade.call_later(
        10, [] { throw std::runtime_error("boom"); }, &scope);
    EXPECT_EQ(f.facade.scope_pending(&scope), 1u);

    f.clock.advance_ms(10);
    EXPECT_THROW(f.pump(), std::runtime_error);

    EXPECT_EQ(f.facade.pending_count(), 0u);
    EXPECT_EQ(f.facade.scope_pending(&scope), 0u);
    EXPECT_EQ(f.facade.overflow_count(), 0u);
    for (std::size_t i = 0; i < 256; ++i) {
        (void)f.facade.call_later(1000, [] {}, &scope);
    }
    EXPECT_EQ(f.facade.scope_pending(&scope), 256u);
    EXPECT_EQ(f.facade.overflow_count(), 0u);
}

TEST(TimerFacade, MotionLadderAndObserverBooleanEdges) {
    Fixture f;
    std::vector<bool> observed;
    const auto id = f.scheduler.add_reduced_motion_observer(
        [&](bool enabled) { observed.push_back(enabled); });

    EXPECT_EQ(f.scheduler.motion_level(), avui::MotionLevel::Full);
    EXPECT_TRUE(f.scheduler.decorative_motion_allowed());
    EXPECT_FALSE(f.scheduler.reduced_motion());

    f.scheduler.set_reduced_motion(true);
    EXPECT_EQ(f.scheduler.motion_level(), avui::MotionLevel::None);
    EXPECT_FALSE(f.scheduler.decorative_motion_allowed());
    EXPECT_TRUE(f.scheduler.reduced_motion());
    EXPECT_EQ(observed, (std::vector<bool>{true}));

    f.scheduler.set_reduced_motion(true); // unchanged: no duplicate edge
    EXPECT_EQ(observed, (std::vector<bool>{true}));

    f.scheduler.set_reduced_motion(false);
    EXPECT_EQ(f.scheduler.motion_level(), avui::MotionLevel::Full);
    EXPECT_EQ(observed, (std::vector<bool>{true, false}));

    // BASIC keeps the boolean false: no observer edge, but decorative
    // motion is allowed again (AVUI-RUN-046).
    f.scheduler.set_reduced_motion(avui::MotionLevel::Basic);
    EXPECT_EQ(f.scheduler.motion_level(), avui::MotionLevel::Basic);
    EXPECT_TRUE(f.scheduler.decorative_motion_allowed());
    EXPECT_FALSE(f.scheduler.reduced_motion());
    EXPECT_EQ(observed, (std::vector<bool>{true, false}));

    // NONE -> BASIC flips the boolean: one edge each way.
    f.scheduler.set_reduced_motion(avui::MotionLevel::None);
    EXPECT_EQ(observed, (std::vector<bool>{true, false, true}));
    f.scheduler.set_reduced_motion(avui::MotionLevel::Basic);
    EXPECT_EQ(observed, (std::vector<bool>{true, false, true, false}));

    EXPECT_THROW(
        f.scheduler.set_reduced_motion(
            static_cast<avui::MotionLevel>(99)),
        std::invalid_argument);
    EXPECT_EQ(f.scheduler.motion_level(), avui::MotionLevel::Basic);
    EXPECT_TRUE(f.scheduler.remove_reduced_motion_observer(id));
    EXPECT_FALSE(f.scheduler.remove_reduced_motion_observer(id));
}

TEST(TimerFacade, ApplicationExposesFacadeOverRootScope) {
    avui::VirtualClock clock;
    avui::Application app("facade-smoke", clock);
    int fired = 0;
    auto& facade = app.timers();
    const auto handle =
        facade.call_later(10, [&] { ++fired; }, &app.root_scope());
    EXPECT_TRUE(handle.active());
    EXPECT_EQ(facade.scope_pending(&app.root_scope()), 1u);

    clock.advance_ms(10);
    app.drain_once();
    EXPECT_EQ(fired, 1);
    EXPECT_FALSE(handle.active());
    EXPECT_EQ(app.scheduler().pending_count(), 0u);
}

} // namespace
