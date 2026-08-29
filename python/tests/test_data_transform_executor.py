"""Bounded managed-transform executor coverage (AVUI-DAT-036)."""

from __future__ import annotations

import threading

import pytest

from avui.data import TransformExecutor


def test_executor_is_bounded_nonblocking_and_counts_completion() -> None:
    with pytest.raises(ValueError, match="max_workers"):
        TransformExecutor(max_workers=0)
    with pytest.raises(ValueError, match="max_pending"):
        TransformExecutor(max_workers=1, max_pending=0)

    entered = threading.Event()
    release = threading.Event()
    executor = TransformExecutor(max_workers=1, max_pending=1)

    def block() -> None:
        entered.set()
        release.wait(5)

    try:
        assert executor.submit(block)
        assert entered.wait(5)
        assert not executor.submit(lambda: None)
        assert executor.active == 1
        assert executor.counters.submitted == 1
        assert executor.counters.rejected == 1
    finally:
        release.set()
        executor.shutdown()

    assert executor.active == 0
    assert executor.counters.completed == 1
    assert not executor.submit(lambda: None)
    assert executor.counters.rejected == 2


def test_executor_contains_task_failures_and_keeps_worker_alive() -> None:
    completed = threading.Event()
    executor = TransformExecutor(max_workers=1, max_pending=2)

    def fail() -> None:
        raise RuntimeError("boom")

    assert executor.submit(fail)
    assert executor.submit(completed.set)
    assert completed.wait(5)
    executor.shutdown()

    counters = executor.counters
    assert counters.submitted == 2
    assert counters.completed == 2
    assert counters.exceptions == 1
