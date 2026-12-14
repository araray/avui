"""Transition engine, shared easing corpus, and motion degradation
(AVUI-RUN-045/046)."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from avui.errors import ArgumentError
from avui.runtime import (
    DEFAULT_EASING,
    MAX_CONCURRENT_TRANSITIONS,
    TRANSITION_TICK_MS,
    Easing,
    MotionLevel,
    Scope,
    ScopeKind,
    Scheduler,
    TransitionCapacityError,
    TransitionEngine,
    TransitionHandle,
    TransitionSpec,
    VirtualClock,
    apply_easing,
)
from avui.runtime.queue import RuntimeQueue

REPO_ROOT = Path(__file__).resolve().parents[2]
EASING_CORPUS = REPO_ROOT / "cpp/tests/runtime/data/easing_corpus.jsonl"
TRANSITION_GOLDEN = REPO_ROOT / "tests/golden/transitions/transition_trace.jsonl"


def make_engine(
    level: MotionLevel = MotionLevel.FULL,
) -> tuple[VirtualClock, RuntimeQueue, Scheduler, TransitionEngine]:
    clock = VirtualClock()
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    scheduler.set_reduced_motion(level)
    return clock, queue, scheduler, TransitionEngine(scheduler)


def drive(
    clock: VirtualClock,
    scheduler: Scheduler,
    queue: RuntimeQueue,
    delta_ms: int,
) -> None:
    clock.advance_ms(delta_ms)
    scheduler.run_due()
    queue.drain()


class Target:
    """Records every attribute write together with the clock reading."""

    def __init__(self, clock: VirtualClock, start: float) -> None:
        self._clock = clock
        self._writes: list[tuple[int, float]] = []
        self._value = float(start)
        self._broken = False

    @property
    def value(self) -> float:
        return self._value

    @value.setter
    def value(self, new_value: float) -> None:
        self._value = float(new_value)
        if self._broken:
            raise RuntimeError("write rejected")
        self._writes.append((self._clock.now_ms, self._value))

    @property
    def writes(self) -> list[tuple[int, float]]:
        return list(self._writes)


def test_easing_corpus_replays_byte_identically() -> None:
    assert Easing is not None
    lines = EASING_CORPUS.read_text().splitlines()
    assert len(lines) == 33
    for line, easing in zip(lines, Easing, strict=True):
        record = json.loads(line)
        assert record["easing"] == easing.value
        samples = record["samples"]
        assert len(samples) == 21
        for index, sample in enumerate(samples):
            expected = apply_easing(easing, index / 20.0)
            expected_text = f"{0.0 if expected == 0.0 else expected:.9f}"
            assert sample == expected_text, (easing, index)


def test_easing_defaults_and_validation() -> None:
    assert DEFAULT_EASING is Easing.IN_OUT_CUBIC
    assert apply_easing(Easing.LINEAR, -0.5) == 0.0
    assert apply_easing(Easing.LINEAR, 2.0) == 1.0
    assert apply_easing(Easing.IN_OUT_ELASTIC, 0.5) == 0.5
    with pytest.raises(ArgumentError):
        apply_easing("linear", 0.5)  # type: ignore[arg-type]
    with pytest.raises(ArgumentError):
        apply_easing(Easing.LINEAR, "half")  # type: ignore[arg-type]


def make_spec(
    target: object,
    duration_ms: int = 150,
    easing: Easing = Easing.IN_OUT_CUBIC,
    on_complete=None,
    start: float = 0.0,
    end: float = 100.0,
) -> TransitionSpec:
    return TransitionSpec(
        target,
        "value",
        start,
        end,
        duration_ms,
        easing,
        on_complete,
    )


def test_spec_is_frozen_and_validated() -> None:
    clock, _queue, _scheduler, _engine = make_engine()
    target = Target(clock, 0.0)
    spec = make_spec(target)
    assert spec.easing is Easing.IN_OUT_CUBIC
    with pytest.raises(dataclasses.FrozenInstanceError):
        spec.duration_ms = 10  # type: ignore[misc]

    with pytest.raises(ArgumentError, match="attribute"):
        TransitionSpec(target, "", 0.0, 1.0, 100)
    with pytest.raises(ArgumentError, match="attribute"):
        TransitionSpec(target, "x" * 65, 0.0, 1.0, 100)
    with pytest.raises(ArgumentError, match="attribute"):
        TransitionSpec(target, "bad\x00name", 0.0, 1.0, 100)
    with pytest.raises(ArgumentError, match="target"):
        TransitionSpec(object(), "value", 0.0, 1.0, 100)
    with pytest.raises(ArgumentError, match="finite"):
        TransitionSpec(target, "value", float("nan"), 1.0, 100)
    with pytest.raises(ArgumentError, match="duration"):
        TransitionSpec(target, "value", 0.0, 1.0, -1)
    with pytest.raises(ArgumentError, match="duration"):
        TransitionSpec(target, "value", 0.0, 1.0, True)  # type: ignore[arg-type]
    with pytest.raises(ArgumentError, match="easing"):
        TransitionSpec(target, "value", 0.0, 1.0, 100, "linear")  # type: ignore[arg-type]
    with pytest.raises(ArgumentError, match="completion"):
        TransitionSpec(target, "value", 0.0, 1.0, 100, Easing.LINEAR, 42)  # type: ignore[arg-type]
    coerced = TransitionSpec(target, "value", 0, 100, 0)
    assert coerced.start == 0.0 and coerced.end == 100.0
    assert coerced.duration_ms == 0


def test_full_transition_interpolates_and_completes() -> None:
    clock, queue, scheduler, engine = make_engine()
    target = Target(clock, 0.0)
    completions: list[int] = []
    spec = make_spec(target, 150, on_complete=lambda: completions.append(1))
    assert engine.active_count == 0
    assert scheduler.pending_count == 0
    handle = engine.start(spec)
    assert isinstance(handle, TransitionHandle)
    assert engine.active_count == 1
    assert scheduler.pending_count == 1  # the engine tick

    for _ in range(9):
        drive(clock, scheduler, queue, TRANSITION_TICK_MS)
    assert not handle.finished
    values = [value for _elapsed, value in target.writes]
    assert all(value < 100.0 for value in values)
    drive(clock, scheduler, queue, TRANSITION_TICK_MS)
    assert handle.finished
    assert completions == [1]
    assert target.writes[-1] == (160, 100.0)
    assert engine.active_count == 0
    assert scheduler.pending_count == 0  # tick released when idle


def test_cancel_reaches_terminal_state_and_fires_once() -> None:
    clock, queue, scheduler, engine = make_engine()
    target = Target(clock, 0.0)
    completions: list[int] = []
    spec = make_spec(target, 150, on_complete=lambda: completions.append(1))
    handle = engine.start(spec)
    drive(clock, scheduler, queue, TRANSITION_TICK_MS * 3)
    writes_before = len(target.writes)
    handle.cancel()
    assert handle.finished
    assert target.writes[-1][1] == 100.0
    assert completions == [1]
    handle.cancel()
    handle.cancel()
    assert completions == [1]
    drive(clock, scheduler, queue, 200)
    assert len(target.writes) == writes_before + 1
    assert engine.active_count == 0


def test_zero_duration_completes_on_first_tick() -> None:
    clock, queue, scheduler, engine = make_engine()
    target = Target(clock, 0.0)
    completions: list[int] = []
    engine.start(make_spec(target, 0, on_complete=lambda: completions.append(1)))
    drive(clock, scheduler, queue, TRANSITION_TICK_MS)
    assert target.writes == [(16, 100.0)]
    assert completions == [1]
    assert engine.active_count == 0


def test_transition_ceiling_refuses_with_typed_error() -> None:
    clock, queue, scheduler, engine = make_engine()
    target = Target(clock, 0.0)
    assert MAX_CONCURRENT_TRANSITIONS == 64
    for _ in range(MAX_CONCURRENT_TRANSITIONS):
        engine.start(make_spec(target, 10_000))
    with pytest.raises(TransitionCapacityError) as info:
        engine.start(make_spec(target, 10_000))
    error = info.value
    assert error.code == "runtime.transition_capacity_exhausted"
    assert error.retry_safe is True
    assert error.context["active"] == MAX_CONCURRENT_TRANSITIONS
    assert error.context["ceiling"] == MAX_CONCURRENT_TRANSITIONS
    assert engine.overflow_count == 1

    # NONE snaps all of them to their terminal state on the next tick
    scheduler.set_reduced_motion(MotionLevel.NONE)
    drive(clock, scheduler, queue, TRANSITION_TICK_MS)
    assert engine.active_count == 0
    engine.start(make_spec(target, 10_000))
    assert engine.active_count == 1


def test_none_level_snaps_to_end_with_callback() -> None:
    clock, queue, scheduler, engine = make_engine(MotionLevel.NONE)
    target = Target(clock, 0.0)
    completions: list[int] = []
    handle = engine.start(make_spec(target, 150, on_complete=lambda: completions.append(1)))
    drive(clock, scheduler, queue, TRANSITION_TICK_MS)
    assert handle.finished
    assert target.writes == [(16, 100.0)]
    assert completions == [1]


def test_basic_level_interpolates_like_full() -> None:
    clock, queue, scheduler, engine = make_engine(MotionLevel.BASIC)
    target = Target(clock, 0.0)
    completions: list[int] = []
    engine.start(
        make_spec(
            target,
            96,
            Easing.LINEAR,
            on_complete=lambda: completions.append(1),
        )
    )
    drive(clock, scheduler, queue, TRANSITION_TICK_MS)
    assert target.writes[0] == (
        16,
        0.0 + (100.0 - 0.0) * apply_easing(Easing.LINEAR, 16 / 96),
    )
    for _ in range(5):
        drive(clock, scheduler, queue, TRANSITION_TICK_MS)
    assert target.writes[-1] == (96, 100.0)
    assert completions == [1]


def test_scheduler_levels_gate_interpolation_only() -> None:
    _clock, _queue, scheduler, _engine = make_engine()
    assert scheduler.decorative_motion_allowed is True
    scheduler.set_reduced_motion(MotionLevel.NONE)
    assert scheduler.decorative_motion_allowed is False
    assert scheduler.reduced_motion is True
    scheduler.set_reduced_motion(MotionLevel.BASIC)
    assert scheduler.decorative_motion_allowed is True
    assert scheduler.reduced_motion is False


def test_write_and_callback_errors_are_contained_and_counted() -> None:
    clock, queue, scheduler, engine = make_engine()
    target = Target(clock, 0.0)
    completions: list[int] = []

    def broken_complete() -> None:
        completions.append(1)
        raise RuntimeError("complete boom")

    target._broken = True
    spec = make_spec(target, 32, on_complete=broken_complete)
    handle = engine.start(spec)
    for _ in range(3):
        drive(clock, scheduler, queue, TRANSITION_TICK_MS)
    assert handle.finished
    assert engine.write_error_count >= 2
    assert engine.completion_count == 1
    assert engine.callback_error_count == 1
    assert engine.active_count == 0


def test_scope_teardown_finishes_silently() -> None:
    clock, queue, scheduler, engine = make_engine()
    target = Target(clock, 0.0)
    completions: list[int] = []
    scope = Scope(ScopeKind.WIDGET, "animated")
    engine.start(
        make_spec(target, 150, on_complete=lambda: completions.append(1)),
        scope,
    )
    drive(clock, scheduler, queue, TRANSITION_TICK_MS)
    writes_before = len(target.writes)
    scope.teardown()
    assert engine.active_count == 0
    assert scheduler.pending_count == 0
    drive(clock, scheduler, queue, 400)
    assert len(target.writes) == writes_before
    assert completions == []


def test_engine_rejects_bad_arguments() -> None:
    clock, _queue, scheduler, _engine = make_engine()
    with pytest.raises(TypeError):
        TransitionEngine("not-a-scheduler")  # type: ignore[arg-type]
    engine = TransitionEngine(scheduler)
    with pytest.raises(TypeError):
        engine.start("not-a-spec")  # type: ignore[arg-type]
    torn = Scope(ScopeKind.APPLICATION, "torn")
    torn.teardown()
    with pytest.raises(RuntimeError, match="torn-down"):
        engine.start(make_spec(Target(clock, 0.0)), torn)  # type: ignore[arg-type]


def test_transition_golden_replays_under_virtual_clock() -> None:
    assert TRANSITION_GOLDEN.exists()
    for line in TRANSITION_GOLDEN.read_text().splitlines():
        record = json.loads(line)
        clock = VirtualClock()
        queue = RuntimeQueue()
        scheduler = Scheduler(clock, queue)
        scheduler.set_reduced_motion(MotionLevel(record["motion_level"]))
        engine = TransitionEngine(scheduler)
        target = Target(clock, record["start"])
        completions: list[int] = []
        handle = engine.start(
            TransitionSpec(
                target,
                "value",
                record["start"],
                record["end"],
                record["duration_ms"],
                Easing(record["easing"]),
                lambda: completions.append(1),
            )
        )
        events: list[dict] = []
        cancel_after = record.get("cancel_after_ticks")
        step = 0
        while not handle.finished and step < 64:
            step += 1
            before = len(target.writes)
            drive(clock, scheduler, queue, record["tick_ms"])
            if cancel_after is not None and step == cancel_after:
                handle.cancel()
            for elapsed, value in target.writes[before:]:
                events.append(
                    {
                        "elapsed_ms": elapsed,
                        "value": f"{0.0 if value == 0.0 else value:.9f}",
                    }
                )
        for event in events:
            event["completed"] = False
        if events:
            events[-1]["completed"] = True
        assert events == record["events"], record["scenario"]
        assert len(completions) == record["on_complete_count"], record["scenario"]
