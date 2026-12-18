"""Focused tests for the virtual-clock absolute jump (AVUI-TEST-045).

Covers the typed ``testing.clock_non_monotonic`` record on backward
jumps, absolute-target movement, deterministic deadline-order firing of every
scheduled expiry inside the jump window, interval re-phasing with the
visible missed-tick counter (never bursting), and the one-semantics
equivalence between ``advance_to`` and the harness ``advance``.
"""

from __future__ import annotations


import pytest

from avui import ArgumentError
from avui.errors import validate_error_record
from avui.runtime.clock import VirtualClock
from avui.runtime.queue import Lane, RuntimeQueue
from avui.runtime.scheduler import NO_TIMER, Scheduler
from avui.testing import HeadlessHarness
from avui.testing.clock import ClockNonMonotonicError, advance_to
from avui.widgets import Label


class _ClockFixture:
    """One fresh virtual clock, queue, and scheduler per construction."""

    def __init__(self) -> None:
        self.clock = VirtualClock()
        self.queue = RuntimeQueue()
        self.scheduler = Scheduler(self.clock, self.queue)

    def pump(self) -> int:
        self.scheduler.run_due()
        return self.queue.drain()


def test_advance_to_moves_the_clock_to_the_absolute_target() -> None:
    clock = VirtualClock(10)
    assert advance_to(clock, 40) == 40
    assert clock.now_ms == 40
    # A target at the current time is a permitted no-op jump.
    assert advance_to(clock, 40) == 40
    assert advance_to(clock, 41) == 41


def test_advance_to_backward_jump_fails_the_typed_record() -> None:
    clock = VirtualClock(50)
    with pytest.raises(ClockNonMonotonicError) as raised:
        advance_to(clock, 49)
    error = raised.value
    assert error.code == "testing.clock_non_monotonic"
    assert error.now_ms == 50
    assert error.target_ms == 49
    record = error.to_error_record()
    validate_error_record(record)
    assert record["code"] == "testing.clock_non_monotonic"
    # The failed jump leaves virtual time untouched.
    assert clock.now_ms == 50


def test_advance_to_rejects_non_integer_targets() -> None:
    clock = VirtualClock()
    for target in (10.0, "100", -1, None):
        with pytest.raises(ArgumentError):
            advance_to(clock, target)  # type: ignore[arg-type]


def test_advance_to_fires_every_window_expiry_in_deadline_order() -> None:
    fixture = _ClockFixture()
    order: list[str] = []
    fixture.scheduler.call_later(30, lambda: order.append("late"))
    fixture.scheduler.call_later(10, lambda: order.append("early"))
    fixture.scheduler.call_later(20, lambda: order.append("middle"))
    fixture.scheduler.call_later(70, lambda: order.append("beyond"))

    advance_to(fixture.clock, 50)
    fixture.pump()

    assert order == ["early", "middle", "late"]
    # The beyond-window timer stays pending at its unchanged deadline.
    assert fixture.scheduler.next_deadline_ms == 70
    assert fixture.scheduler.pending_count == 1


def test_advance_to_rephases_intervals_never_bursts() -> None:
    fixture = _ClockFixture()
    fired = 0

    def tick() -> None:
        nonlocal fired
        fired += 1

    fixture.scheduler.call_every(25, tick)
    missed_before = fixture.queue.counters(Lane.TIMER).missed

    advance_to(fixture.clock, 100)
    fixture.pump()

    # One firing for the whole jump: the interval re-phases from the new
    # now (100 + 25), and the three skipped periods are counted visibly
    # on the queue's timer-lane missed-tick counter, never burst.
    assert fired == 1
    assert fixture.scheduler.next_deadline_ms == 125
    missed = fixture.queue.counters(Lane.TIMER).missed
    assert missed == missed_before + 3


def test_advance_to_same_deadline_ties_fire_in_schedule_order() -> None:
    fixture = _ClockFixture()
    order: list[str] = []
    fixture.scheduler.call_later(10, lambda: order.append("first"))
    fixture.scheduler.call_later(10, lambda: order.append("second"))

    advance_to(fixture.clock, 10)
    fixture.pump()

    assert order == ["first", "second"]


def test_advance_to_without_a_wake_leaves_the_scheduler_to_the_drain() -> None:
    fixture = _ClockFixture()
    fixture.scheduler.call_later(5, lambda: None)
    advance_to(fixture.clock, 10)
    # The jump itself must not drain anything: only the pump does.
    assert fixture.scheduler.pending_count == 1
    fixture.pump()
    assert fixture.scheduler.next_deadline_ms == NO_TIMER


@pytest.mark.asyncio
async def test_advance_to_shares_one_semantics_with_advance() -> None:
    """advance_to(target) must equal advance(target - now) exactly."""

    async def run(jump: object) -> tuple[list[str], int, int]:
        order: list[str] = []

        def note(tag: str) -> None:
            order.append(tag)

        harness = HeadlessHarness(Label("clock"))
        async with harness:
            scheduler = harness.application._runtime.scheduler
            scheduler.call_later(30, lambda: note("t30"))
            scheduler.call_later(10, lambda: note("t10"))
            scheduler.call_every(25, lambda: note("tick"))
            start = harness.clock.now_ms
            target = start + 100
            if jump is None:
                advance_to(harness.clock, target, wake=harness._wake)
            else:
                harness.advance(100)
            assert harness.clock.now_ms == target
            await harness.settle()
            deadline = scheduler.next_deadline_ms
            await harness.stop()
            return order, deadline, target

    absolute_order, absolute_deadline, absolute_target = await run(None)
    relative_order, relative_deadline, relative_target = await run("relative")

    assert absolute_order == relative_order == ["t10", "tick", "t30"]
    # The interval timer re-phased from the jump target in both forms
    # (settle's own trailing tick may move the clock past it afterwards).
    assert absolute_deadline == absolute_target + 25
    assert relative_deadline == relative_target + 25


@pytest.mark.asyncio
async def test_advance_to_through_the_harness_fires_window_timers() -> None:
    harness = HeadlessHarness(Label("clock"))
    async with harness:
        scheduler = harness.application._runtime.scheduler
        fired: list[int] = []
        scheduler.call_later(40, lambda: fired.append(40))
        scheduler.call_later(80, lambda: fired.append(80))
        scheduler.call_later(400, lambda: fired.append(400))
        start = harness.clock.now_ms

        advance_to(harness.clock, start + 100, wake=harness._wake)
        await harness.settle()

        assert fired == [40, 80]
        assert scheduler.pending_count == 1
        await harness.stop()
    assert harness.exit_code == 0
