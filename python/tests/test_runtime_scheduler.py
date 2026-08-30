"""Deterministic monotonic timers, debounce, and throttle."""

from __future__ import annotations

import pytest

from avui.runtime import (
    RESIZE_DEBOUNCE_MS,
    Debouncer,
    EdgePolicy,
    Lane,
    Message,
    PostResult,
    RuntimeQueue,
    Scheduler,
    Scope,
    ScopeKind,
    Throttler,
    VirtualClock,
    lane_capacity,
)


def fixture() -> tuple[VirtualClock, RuntimeQueue, Scheduler]:
    clock = VirtualClock()
    queue = RuntimeQueue()
    return clock, queue, Scheduler(clock, queue)


def pump(queue: RuntimeQueue, scheduler: Scheduler) -> int:
    scheduler.run_due()
    return queue.drain()


def test_one_shots_fire_in_deadline_order() -> None:
    clock, queue, scheduler = fixture()
    order: list[int] = []
    scheduler.call_later(30, lambda: order.append(3))
    scheduler.call_later(10, lambda: order.append(1))
    scheduler.call_later(20, lambda: order.append(2))
    clock.advance(9)
    assert pump(queue, scheduler) == 0
    clock.advance(21)
    assert pump(queue, scheduler) == 3
    assert order == [1, 2, 3]
    assert scheduler.pending_count == 0


def test_cancel_and_scope_cancellation_suppress_callbacks() -> None:
    clock, queue, scheduler = fixture()
    fired: list[str] = []
    timer = scheduler.call_later(10, lambda: fired.append("cancelled"))
    assert scheduler.cancel(timer)
    assert not scheduler.cancel(timer)

    scope = Scope(ScopeKind.WIDGET, "widget")
    scheduler.call_later(10, lambda: fired.append("scope"), scope)
    clock.advance(10)
    scheduler.run_due()
    scope.cancel()
    queue.drain()
    assert fired == []


def test_scope_teardown_removes_pending_timer() -> None:
    _clock, _queue, scheduler = fixture()
    scope = Scope(ScopeKind.PROVIDER, "provider")
    scheduler.call_later(50, lambda: None, scope)
    assert scheduler.pending_count == 1
    scope.teardown()
    assert scheduler.pending_count == 0


def test_repeating_timer_counts_and_skips_missed_ticks() -> None:
    clock, queue, scheduler = fixture()
    fired = 0

    def tick() -> None:
        nonlocal fired
        fired += 1

    scheduler.call_every(100, tick)
    clock.advance(350)
    pump(queue, scheduler)
    assert fired == 1
    assert queue.counters(Lane.TIMER).missed == 2
    assert scheduler.next_deadline_ms == 450
    clock.advance(100)
    pump(queue, scheduler)
    assert fired == 2


def test_full_timer_lane_retains_due_timer_without_spinning() -> None:
    _clock, queue, scheduler = fixture()
    for index in range(lane_capacity(Lane.TIMER)):
        assert (
            queue.post(
                Message(
                    Lane.TIMER,
                    lambda: None,
                    coalesce_key=f"timer-filler:{index}",
                )
            )
            is PostResult.ACCEPTED
        )

    fired: list[bool] = []
    scheduler.call_later(0, lambda: fired.append(True))
    assert scheduler.run_due() == 0
    assert scheduler.pending_count == 1
    assert scheduler.next_deadline_ms == 0

    while queue.total_depth:
        queue.drain()
    assert scheduler.run_due() == 1
    queue.drain()
    assert fired == [True]
    assert scheduler.pending_count == 0


def test_trailing_debounce_restarts_settle_window() -> None:
    clock, queue, scheduler = fixture()
    fired = 0

    def callback() -> None:
        nonlocal fired
        fired += 1

    debouncer = Debouncer(
        scheduler,
        RESIZE_DEBOUNCE_MS,
        EdgePolicy.TRAILING,
        callback,
    )
    debouncer.call()
    clock.advance(50)
    debouncer.call()
    clock.advance(RESIZE_DEBOUNCE_MS - 1)
    pump(queue, scheduler)
    assert fired == 0
    clock.advance(1)
    pump(queue, scheduler)
    assert fired == 1
    assert not debouncer.pending


def test_leading_and_combined_debounce_edges() -> None:
    clock, queue, scheduler = fixture()
    leading: list[int] = []
    combined: list[int] = []
    lead = Debouncer(
        scheduler, 100, EdgePolicy.LEADING, lambda: leading.append(clock.now_ms)
    )
    both = Debouncer(
        scheduler,
        100,
        EdgePolicy.LEADING_AND_TRAILING,
        lambda: combined.append(clock.now_ms),
    )
    lead.call()
    lead.call()
    both.call()
    both.call()
    assert leading == [0]
    assert combined == [0]
    clock.advance(100)
    pump(queue, scheduler)
    assert combined == [0, 100]
    assert leading == [0]


def test_throttle_edges_bound_firing() -> None:
    clock, queue, scheduler = fixture()
    leading: list[int] = []
    trailing: list[int] = []
    combined: list[int] = []
    lead = Throttler(
        scheduler, 100, EdgePolicy.LEADING, lambda: leading.append(clock.now_ms)
    )
    trail = Throttler(
        scheduler, 100, EdgePolicy.TRAILING, lambda: trailing.append(clock.now_ms)
    )
    both = Throttler(
        scheduler,
        100,
        EdgePolicy.LEADING_AND_TRAILING,
        lambda: combined.append(clock.now_ms),
    )
    lead.call()
    trail.call()
    both.call()
    clock.advance(50)
    lead.call()
    trail.call()
    both.call()
    assert leading == [0]
    assert combined == [0]
    clock.advance(50)
    pump(queue, scheduler)
    assert trailing == [100]
    assert combined == [0, 100]
    lead.call()
    assert leading == [0, 100]


def test_reduced_motion_is_explicit_runtime_policy() -> None:
    _clock, _queue, scheduler = fixture()
    assert not scheduler.reduced_motion
    observed: list[bool] = []
    observer = scheduler.add_reduced_motion_observer(observed.append)
    scheduler.call_every(100, lambda: None)  # non-visual timers are unaffected
    scheduler.set_reduced_motion(True)
    scheduler.set_reduced_motion(True)
    assert scheduler.reduced_motion
    scheduler.set_reduced_motion(False)
    assert observed == [True, False]
    assert scheduler.remove_reduced_motion_observer(observer)
    assert not scheduler.remove_reduced_motion_observer(observer)
    scheduler.set_reduced_motion(True)
    assert observed == [True, False]
    assert scheduler.pending_count == 1

    with pytest.raises(TypeError):
        scheduler.add_reduced_motion_observer(None)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        scheduler.remove_reduced_motion_observer("1")  # type: ignore[arg-type]
