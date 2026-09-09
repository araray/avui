"""Executor long-work diagnostics (AVUI-PERF-004).

Bounded-executor tasks that run past a configured threshold are reported
through the injected sink with an injected clock, so the behavior is
deterministic under virtual time; reporting is off by default.
"""

from __future__ import annotations

import threading
import time

from avui.runtime.executor import ThreadExecutor


class FakeClock:
    def __init__(self) -> None:
        self._value = 0
        self._lock = threading.Lock()

    def __call__(self) -> int:
        with self._lock:
            return self._value

    def advance(self, milliseconds: int) -> None:
        with self._lock:
            self._value += milliseconds


def _await_completed(executor: ThreadExecutor, expected: int) -> None:
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        if executor.counters.completed == expected:
            return
        time.sleep(0.001)
    raise AssertionError(
        f"expected {expected} completed tasks, saw {executor.counters.completed}"
    )


def test_long_task_reported_with_injected_clock() -> None:
    clock = FakeClock()
    messages: list[str] = []
    executor = ThreadExecutor(
        threads=1,
        queue_capacity=8,
        long_work_threshold_ms=100,
        long_work_sink=messages.append,
        clock_ms=clock,
    )
    try:
        started = threading.Event()
        release = threading.Event()

        def task() -> None:
            clock.advance(150)
            started.set()
            release.wait(10)

        submission = executor.submit(task)
        assert submission is not None
        started.wait(10)
        release.set()
        _await_completed(executor, 1)
        assert submission.state.value == "completed"
    finally:
        assert executor.shutdown(wait=True, timeout=10)

    assert len(messages) == 1
    assert "long work: executor task ran 150 ms" in messages[0]
    assert "threshold 100 ms" in messages[0]
    assert "AVUI-PERF-004" in messages[0]


def test_short_task_is_silent() -> None:
    clock = FakeClock()
    messages: list[str] = []
    executor = ThreadExecutor(
        threads=1,
        queue_capacity=8,
        long_work_threshold_ms=100,
        long_work_sink=messages.append,
        clock_ms=clock,
    )
    try:
        submission = executor.submit(lambda: clock.advance(99))
        assert submission is not None
        _await_completed(executor, 1)
    finally:
        assert executor.shutdown(wait=True, timeout=10)

    assert messages == []


def test_reporting_disabled_by_default() -> None:
    clock = FakeClock()
    executor = ThreadExecutor(threads=1, queue_capacity=8, clock_ms=clock)
    try:
        submission = executor.submit(lambda: clock.advance(10_000))
        assert submission is not None
        _await_completed(executor, 1)
    finally:
        assert executor.shutdown(wait=True, timeout=10)


def test_threshold_validation_and_sink_types() -> None:
    try:
        ThreadExecutor(threads=1, long_work_threshold_ms=-1)
    except ValueError as error:
        assert "non-negative" in str(error)
    else:
        raise AssertionError("negative threshold must be rejected")
    try:
        ThreadExecutor(threads=1, long_work_sink=object())  # type: ignore[arg-type]
    except TypeError as error:
        assert "callable" in str(error)
    else:
        raise AssertionError("non-callable sink must be rejected")
