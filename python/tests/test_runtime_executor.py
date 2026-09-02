"""Bounded runtime thread-executor contracts."""

from __future__ import annotations

from threading import Event, Lock

import pytest

from avui.runtime import (
    MAX_THREAD_EXECUTOR_QUEUE_CAPACITY,
    MAX_THREAD_EXECUTOR_WORKERS,
    ThreadExecutor,
    ThreadWorkState,
    default_executor_pool_size,
)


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
    with pytest.raises(ValueError, match="worker"):
        ThreadExecutor(MAX_THREAD_EXECUTOR_WORKERS + 1)
    with pytest.raises(ValueError, match="capacity"):
        ThreadExecutor(1, MAX_THREAD_EXECUTOR_QUEUE_CAPACITY + 1)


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


def test_submission_handle_removes_queued_work_exactly_once() -> None:
    release = Event()
    started = Event()
    queued_ran = Event()
    executor = ThreadExecutor(1, 1)

    def block() -> None:
        started.set()
        assert release.wait(5)

    running = executor.submit(block)
    assert running is not None
    assert started.wait(5)
    queued = executor.submit(queued_ran.set)
    assert queued is not None
    assert queued.state is ThreadWorkState.QUEUED
    assert queued.cancel()
    assert not queued.cancel()
    assert queued.state is ThreadWorkState.CANCELLED
    assert executor.pending == 0
    assert executor.counters.cancelled == 1

    release.set()
    assert executor.shutdown()
    assert running.state is ThreadWorkState.COMPLETED
    assert not queued_ran.is_set()


def test_non_waiting_shutdown_reports_live_worker_without_blocking() -> None:
    release = Event()
    started = Event()
    executor = ThreadExecutor(1, 1)

    def block() -> None:
        started.set()
        assert release.wait(5)

    assert executor.submit(block) is not None
    assert started.wait(5)
    assert not executor.shutdown(wait=False)
    assert not executor.shutdown(timeout=0)
    release.set()
    assert executor.shutdown(timeout=5)
