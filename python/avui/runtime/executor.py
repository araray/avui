"""Bounded executor for blocking work outside the UI-writer context."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum
import math
import os
from threading import Condition, Thread, current_thread
import time


DEFAULT_THREAD_EXECUTOR_QUEUE_CAPACITY = 1024
MAX_THREAD_EXECUTOR_QUEUE_CAPACITY = 65_536
MAX_THREAD_EXECUTOR_WORKERS = 256


def default_executor_pool_size() -> int:
    """Return the Python contract's ``min(32, CPUs + 4)`` default."""

    return max(1, min(32, (os.cpu_count() or 1) + 4))


@dataclass(frozen=True, slots=True)
class ThreadExecutorCounters:
    submitted: int = 0
    skipped: int = 0
    completed: int = 0
    exceptions: int = 0
    cancelled: int = 0


class ThreadWorkState(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(slots=True, eq=False)
class _ThreadWork:
    task: Callable[[], None]
    state: ThreadWorkState = ThreadWorkState.QUEUED


class ThreadExecutorSubmission:
    """A typed handle that can remove work which has not started yet."""

    def __init__(self, owner: ThreadExecutor, work: _ThreadWork) -> None:
        self._owner = owner
        self._work = work

    @property
    def state(self) -> ThreadWorkState:
        with self._owner._condition:
            return self._work.state

    def cancel(self) -> bool:
        """Remove queued work; running Python threads cannot be force-stopped."""

        return self._owner._cancel(self._work)


class ThreadExecutor:
    """Own a fixed worker pool and a non-blocking bounded submission queue."""

    def __init__(
        self,
        threads: int = 0,
        queue_capacity: int = DEFAULT_THREAD_EXECUTOR_QUEUE_CAPACITY,
    ) -> None:
        if (
            type(threads) is not int
            or threads < 0
            or threads > MAX_THREAD_EXECUTOR_WORKERS
        ):
            raise ValueError(
                "thread executor worker count must be between 0 and "
                f"{MAX_THREAD_EXECUTOR_WORKERS}"
            )
        if (
            type(queue_capacity) is not int
            or queue_capacity < 0
            or queue_capacity > MAX_THREAD_EXECUTOR_QUEUE_CAPACITY
        ):
            raise ValueError(
                "thread executor queue capacity must be between 0 and "
                f"{MAX_THREAD_EXECUTOR_QUEUE_CAPACITY}"
            )
        selected_threads = default_executor_pool_size() if threads == 0 else threads
        selected_capacity = (
            DEFAULT_THREAD_EXECUTOR_QUEUE_CAPACITY
            if queue_capacity == 0
            else queue_capacity
        )
        self._queue_capacity = selected_capacity
        self._condition = Condition()
        self._pending: deque[_ThreadWork] = deque()
        self._counters = ThreadExecutorCounters()
        self._stopping = False
        self._workers = tuple(
            Thread(
                target=self._worker_loop,
                name=f"avui-executor-{index}",
                daemon=True,
            )
            for index in range(selected_threads)
        )
        for worker in self._workers:
            worker.start()

    @property
    def threads(self) -> int:
        return len(self._workers)

    @property
    def queue_capacity(self) -> int:
        return self._queue_capacity

    @property
    def pending(self) -> int:
        with self._condition:
            return len(self._pending)

    @property
    def counters(self) -> ThreadExecutorCounters:
        with self._condition:
            return self._counters

    @property
    def stopping(self) -> bool:
        with self._condition:
            return self._stopping

    def try_submit(self, task: Callable[[], None]) -> bool:
        return self.submit(task) is not None

    def submit(self, task: Callable[[], None]) -> ThreadExecutorSubmission | None:
        if not callable(task):
            raise TypeError("thread executor task must be callable")
        with self._condition:
            if self._stopping or len(self._pending) >= self._queue_capacity:
                self._counters = replace(
                    self._counters,
                    skipped=self._counters.skipped + 1,
                )
                return None
            work = _ThreadWork(task)
            self._pending.append(work)
            self._counters = replace(
                self._counters,
                submitted=self._counters.submitted + 1,
            )
            self._condition.notify()
            return ThreadExecutorSubmission(self, work)

    def _cancel(self, work: _ThreadWork) -> bool:
        with self._condition:
            if work.state is not ThreadWorkState.QUEUED:
                return False
            try:
                self._pending.remove(work)
            except ValueError:
                return False
            work.state = ThreadWorkState.CANCELLED
            self._counters = replace(
                self._counters,
                cancelled=self._counters.cancelled + 1,
            )
            return True

    def shutdown(
        self,
        *,
        wait: bool = True,
        timeout: float | None = None,
    ) -> bool:
        if type(wait) is not bool:
            raise TypeError("thread executor shutdown wait flag must be boolean")
        if timeout is not None and (
            type(timeout) not in {int, float}
            or not math.isfinite(timeout)
            or timeout < 0
        ):
            raise ValueError("thread executor shutdown timeout must be finite and non-negative")
        with self._condition:
            self._stopping = True
            self._condition.notify_all()
        if not wait:
            return all(not worker.is_alive() for worker in self._workers)
        caller = current_thread()
        deadline = None if timeout is None else time.monotonic() + float(timeout)
        for worker in self._workers:
            if worker is not caller:
                remaining = (
                    None
                    if deadline is None
                    else max(0.0, deadline - time.monotonic())
                )
                worker.join(remaining)
        return all(worker is caller or not worker.is_alive() for worker in self._workers)

    def _worker_loop(self) -> None:
        while True:
            with self._condition:
                self._condition.wait_for(
                    lambda: self._stopping or bool(self._pending)
                )
                if not self._pending:
                    return
                work = self._pending.popleft()
                work.state = ThreadWorkState.RUNNING
            try:
                work.task()
            except BaseException:
                with self._condition:
                    work.state = ThreadWorkState.FAILED
                    self._counters = replace(
                        self._counters,
                        exceptions=self._counters.exceptions + 1,
                    )
            else:
                with self._condition:
                    work.state = ThreadWorkState.COMPLETED
                    self._counters = replace(
                        self._counters,
                        completed=self._counters.completed + 1,
                    )

    def __enter__(self) -> ThreadExecutor:
        return self

    def __exit__(self, *_args: object) -> None:
        self.shutdown()


__all__ = [
    "DEFAULT_THREAD_EXECUTOR_QUEUE_CAPACITY",
    "MAX_THREAD_EXECUTOR_QUEUE_CAPACITY",
    "MAX_THREAD_EXECUTOR_WORKERS",
    "ThreadExecutor",
    "ThreadExecutorCounters",
    "ThreadExecutorSubmission",
    "ThreadWorkState",
    "default_executor_pool_size",
]
