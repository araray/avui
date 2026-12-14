"""Public scheduling facade over the runtime Scheduler (AVUI-RUN-044)."""

from __future__ import annotations

import pytest

from avui.runtime import (
    MAX_TIMERS_PER_SCOPE,
    MotionLevel,
    Scope,
    ScopeKind,
    Scheduler,
    TimerFacade,
    TimerHandle,
    TimerScopeCapacityError,
    VirtualClock,
)
from avui.runtime.queue import RuntimeQueue


def make_scheduler() -> tuple[VirtualClock, RuntimeQueue, Scheduler]:
    clock = VirtualClock()
    queue = RuntimeQueue()
    return clock, queue, Scheduler(clock, queue)


def drive(
    clock: VirtualClock,
    scheduler: Scheduler,
    queue: RuntimeQueue,
    delta_ms: int,
) -> None:
    clock.advance_ms(delta_ms)
    scheduler.run_due()
    queue.drain()


def noop() -> None:
    return None


def test_facade_handle_cancel_is_idempotent() -> None:
    _clock, _queue, scheduler = make_scheduler()
    facade = TimerFacade(scheduler)
    fired: list[int] = []
    handle = facade.call_later(50, lambda: fired.append(1))
    assert isinstance(handle, TimerHandle)
    assert handle.active
    assert facade.pending_count == 1
    handle.cancel()
    handle.cancel()
    handle.cancel()
    assert not handle.active
    assert facade.pending_count == 0


def test_one_shot_fires_once_and_handle_reports_inactive() -> None:
    clock, queue, scheduler = make_scheduler()
    facade = TimerFacade(scheduler)
    fired: list[int] = []
    handle = facade.call_later(50, lambda: fired.append(1))
    drive(clock, scheduler, queue, 49)
    assert fired == []
    assert handle.active
    drive(clock, scheduler, queue, 1)
    assert fired == [1]
    assert not handle.active
    assert facade.pending_count == 0


def test_call_at_uses_absolute_virtual_deadline() -> None:
    clock, queue, scheduler = make_scheduler()
    facade = TimerFacade(scheduler)
    fired: list[int] = []
    facade.call_at(120, lambda: fired.append(1))
    drive(clock, scheduler, queue, 119)
    assert fired == []
    drive(clock, scheduler, queue, 1)
    assert fired == [1]


def test_repeating_timer_runs_until_cancelled() -> None:
    clock, queue, scheduler = make_scheduler()
    facade = TimerFacade(scheduler)
    fired: list[int] = []
    handle = facade.call_every(10, lambda: fired.append(1))
    for _ in range(3):
        drive(clock, scheduler, queue, 10)
        assert handle.active
    assert len(fired) == 3
    handle.cancel()
    assert not handle.active
    drive(clock, scheduler, queue, 100)
    assert len(fired) == 3


def test_stalled_loop_yields_one_rephased_tick_not_a_burst() -> None:
    clock, queue, scheduler = make_scheduler()
    facade = TimerFacade(scheduler)
    fired: list[int] = []
    facade.call_every(10, lambda: fired.append(1))
    drive(clock, scheduler, queue, 95)
    assert len(fired) == 1
    drive(clock, scheduler, queue, 10)
    assert len(fired) == 2
    drive(clock, scheduler, queue, 10)
    assert len(fired) == 3


def test_per_scope_ceiling_refuses_with_typed_error_and_visible_counters() -> None:
    _clock, _queue, scheduler = make_scheduler()
    facade = TimerFacade(scheduler)
    scope = Scope(ScopeKind.WIDGET, "gadget")
    handles = [
        facade.call_later(1_000, noop, scope) for _ in range(MAX_TIMERS_PER_SCOPE)
    ]
    assert MAX_TIMERS_PER_SCOPE == 256
    assert facade.scope_pending(scope) == MAX_TIMERS_PER_SCOPE
    assert facade.pending_count == MAX_TIMERS_PER_SCOPE

    with pytest.raises(TimerScopeCapacityError) as info:
        facade.call_later(1_000, noop, scope)
    error = info.value
    assert error.code == "runtime.timer_scope_capacity_exhausted"
    assert error.retry_safe is True
    assert error.context["scope"] == "gadget"
    assert error.context["pending"] == MAX_TIMERS_PER_SCOPE
    assert error.context["ceiling"] == MAX_TIMERS_PER_SCOPE
    assert facade.overflow_count == 1
    assert facade.scope_overflow_count(scope) == 1

    other = Scope(ScopeKind.WIDGET, "other")
    facade.call_later(1_000, noop, other)
    assert facade.scope_overflow_count(other) == 0

    handles[0].cancel()
    assert facade.scope_pending(scope) == MAX_TIMERS_PER_SCOPE - 1
    facade.call_later(1_000, noop, scope)
    assert facade.overflow_count == 1


def test_facade_capacity_tables_are_per_facade() -> None:
    _clock, _queue, scheduler = make_scheduler()
    first = TimerFacade(scheduler)
    second = TimerFacade(scheduler)
    scope = Scope(ScopeKind.PROVIDER, "shared")
    for _ in range(MAX_TIMERS_PER_SCOPE):
        first.call_later(1_000, noop, scope)
    with pytest.raises(TimerScopeCapacityError):
        first.call_later(1_000, noop, scope)
    second.call_later(1_000, noop, scope)
    assert second.pending_count == 1


def test_raising_one_shot_callback_does_not_leak_capacity() -> None:
    clock, queue, scheduler = make_scheduler()
    facade = TimerFacade(scheduler)
    scope = Scope(ScopeKind.WIDGET, "boom")

    def boom() -> None:
        raise RuntimeError("boom")

    facade.call_later(10, boom, scope)
    clock.advance_ms(10)
    scheduler.run_due()
    with pytest.raises(RuntimeError, match="boom"):
        queue.drain()
    assert facade.pending_count == 0
    assert facade.scope_pending(scope) == 0
    for _ in range(MAX_TIMERS_PER_SCOPE):
        facade.call_later(1_000, noop, scope)
    assert facade.scope_pending(scope) == MAX_TIMERS_PER_SCOPE


def test_cancel_after_post_suppresses_user_callback() -> None:
    clock, queue, scheduler = make_scheduler()
    facade = TimerFacade(scheduler)
    fired: list[int] = []
    handle = facade.call_later(10, lambda: fired.append(1))
    clock.advance_ms(10)
    scheduler.run_due()
    handle.cancel()
    queue.drain()
    assert fired == []
    assert not handle.active


def test_scope_teardown_joins_every_facade_timer() -> None:
    clock, queue, scheduler = make_scheduler()
    facade = TimerFacade(scheduler)
    scope = Scope(ScopeKind.VIEW, "main")
    child = scope.create_child(ScopeKind.WIDGET, "child")
    fired: list[int] = []
    facade.call_later(1_000, lambda: fired.append(1), child)
    facade.call_every(10, lambda: fired.append(2), child)
    facade.call_later(1_000, lambda: fired.append(3), scope)
    assert facade.pending_count == 3
    scope.teardown()
    assert facade.pending_count == 0
    assert facade.scope_pending(child) == 0
    assert scheduler.pending_count == 0
    drive(clock, scheduler, queue, 2_000)
    assert fired == []


def test_facade_rejects_bad_arguments() -> None:
    _clock, _queue, scheduler = make_scheduler()
    with pytest.raises(TypeError):
        TimerFacade("not-a-scheduler")  # type: ignore[arg-type]
    facade = TimerFacade(scheduler)
    torn = Scope(ScopeKind.APPLICATION, "torn")
    torn.teardown()
    with pytest.raises(RuntimeError, match="torn-down"):
        facade.call_later(10, noop, torn)
    with pytest.raises(ValueError):
        facade.call_later(-1, noop)
    with pytest.raises(ValueError):
        facade.call_every(0, noop)
    with pytest.raises(TypeError):
        facade.call_later(10, "not-callable")  # type: ignore[arg-type]


def test_scheduler_exposes_default_scope() -> None:
    clock, queue, scheduler = make_scheduler()
    assert scheduler.default_scope is scheduler.default_scope
    own = Scope(ScopeKind.APPLICATION, "explicit")
    assert Scheduler(clock, queue, own).default_scope is own


def test_scheduler_motion_level_ladder() -> None:
    _clock, _queue, scheduler = make_scheduler()
    assert scheduler.motion_level is MotionLevel.FULL
    assert scheduler.reduced_motion is False
    assert scheduler.decorative_motion_allowed is True

    scheduler.set_reduced_motion(MotionLevel.BASIC)
    assert scheduler.motion_level is MotionLevel.BASIC
    assert scheduler.reduced_motion is False
    assert scheduler.decorative_motion_allowed is True

    scheduler.set_reduced_motion(MotionLevel.NONE)
    assert scheduler.motion_level is MotionLevel.NONE
    assert scheduler.reduced_motion is True
    assert scheduler.decorative_motion_allowed is False

    scheduler.set_reduced_motion(False)
    assert scheduler.motion_level is MotionLevel.FULL
    assert scheduler.reduced_motion is False
    scheduler.set_reduced_motion(True)
    assert scheduler.motion_level is MotionLevel.NONE
    with pytest.raises(TypeError):
        scheduler.set_reduced_motion("basic")  # type: ignore[arg-type]


def test_motion_observers_hear_boolean_edges_only() -> None:
    _clock, _queue, scheduler = make_scheduler()
    edges: list[bool] = []
    scheduler.add_reduced_motion_observer(edges.append)
    scheduler.set_reduced_motion(MotionLevel.BASIC)
    assert edges == []
    scheduler.set_reduced_motion(MotionLevel.NONE)
    assert edges == [True]
    scheduler.set_reduced_motion(MotionLevel.BASIC)
    assert edges == [True, False]
    scheduler.set_reduced_motion(MotionLevel.FULL)
    assert edges == [True, False,]
    scheduler.set_reduced_motion(MotionLevel.FULL)
    assert edges == [True, False,]


def test_application_exposes_scheduling_facade() -> None:
    from avui import Application
    from avui.runtime import TimerFacade, TransitionEngine

    application = Application(id="facade-smoke")
    timers = application.timers
    transitions = application.transitions
    assert isinstance(timers, TimerFacade)
    assert isinstance(transitions, TransitionEngine)
    assert application.timers is timers
    assert application.transitions is transitions
    handle = timers.call_later(10_000, noop)
    assert handle.active
    handle.cancel()
    assert not handle.active
