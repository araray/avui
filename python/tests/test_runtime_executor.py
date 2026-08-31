"""Bounded runtime thread-executor contracts."""

from __future__ import annotations

from threading import Event, Lock

import pytest

from avui.runtime import ThreadExecutor, default_executor_pool_size


def test_runs_submitted_tasks_and_reports_completion() -> None:
    count = 0
    lock = Lock()

    def increment() -> None:
        nonlocal count
        with lock:
            count += 1

    executor = ThreadExecutor(2)
    for _ in range(50):
        assert executor.try_submit(increment)
    executor.shutdown()
    assert count == 50
    assert executor.counters.submitted == 50
    assert executor.counters.completed == 50
    assert executor.counters.skipped == 0


def test_full_submission_queue_skips_without_blocking() -> None:
    release = Event()
    held = Event()
    ran = 0

    def block() -> None:
        held.set()
        assert release.wait(5)

    def increment() -> None:
        nonlocal ran
        ran += 1

    executor = ThreadExecutor(1, 2)
    assert executor.try_submit(block)
    assert held.wait(5)
    assert executor.pending == 0
    assert executor.try_submit(increment)
    assert executor.try_submit(increment)
    assert not executor.try_submit(increment)
    assert not executor.try_submit(increment)
    release.set()
    executor.shutdown()
    assert ran == 2
    assert executor.counters.submitted == 3
    assert executor.counters.skipped == 2


def test_default_pool_bound_and_constructor_validation() -> None:
    assert 1 <= default_executor_pool_size() <= 32
    with pytest.raises(ValueError, match="worker"):
        ThreadExecutor(-1)
    with pytest.raises(ValueError, match="capacity"):
        ThreadExecutor(1, -1)


def test_throwing_task_is_contained_and_worker_survives() -> None:
    after = Event()
    executor = ThreadExecutor(1)

    def fail() -> None:
        raise RuntimeError("boom")

    assert executor.try_submit(fail)
    assert executor.try_submit(after.set)
    executor.shutdown()
    assert after.is_set()
    assert executor.counters.exceptions == 1
    assert executor.counters.completed == 1


def test_shutdown_is_idempotent_and_rejects_new_work() -> None:
    executor = ThreadExecutor(1)
    executor.shutdown()
    executor.shutdown()
    assert executor.stopping
    assert not executor.try_submit(lambda: None)
    assert executor.counters.skipped == 1
