"""Bounded executor for blocking work outside the UI-writer context."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
import os
from threading import Condition, Thread, current_thread


DEFAULT_THREAD_EXECUTOR_QUEUE_CAPACITY = 256


def default_executor_pool_size() -> int:
    """Return the normative min(32, 2 × CPUs), with a one-thread floor."""

    return max(1, min(32, (os.cpu_count() or 1) * 2))


@dataclass(frozen=True, slots=True)
class ThreadExecutorCounters:
    submitted: int = 0
    skipped: int = 0
    completed: int = 0
    exceptions: int = 0


class ThreadExecutor:
    """Own a fixed worker pool and a non-blocking bounded submission queue."""

    def __init__(
        self,
        threads: int = 0,
        queue_capacity: int = DEFAULT_THREAD_EXECUTOR_QUEUE_CAPACITY,
    ) -> None:
        if type(threads) is not int or threads < 0:
            raise ValueError("thread executor worker count must be non-negative")
        if type(queue_capacity) is not int or queue_capacity < 0:
            raise ValueError("thread executor queue capacity must be non-negative")
        selected_threads = default_executor_pool_size() if threads == 0 else threads
        selected_capacity = (
            DEFAULT_THREAD_EXECUTOR_QUEUE_CAPACITY
            if queue_capacity == 0
            else queue_capacity
        )
        self._queue_capacity = selected_capacity
        self._condition = Condition()
        self._pending: deque[Callable[[], None]] = deque()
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
        if not callable(task):
            raise TypeError("thread executor task must be callable")
        with self._condition:
            if self._stopping or len(self._pending) >= self._queue_capacity:
                self._counters = replace(
                    self._counters,
                    skipped=self._counters.skipped + 1,
                )
                return False
            self._pending.append(task)
            self._counters = replace(
                self._counters,
                submitted=self._counters.submitted + 1,
            )
            self._condition.notify()
            return True

    def shutdown(self) -> None:
        with self._condition:
            already_stopping = self._stopping
            self._stopping = True
            self._condition.notify_all()
        if already_stopping:
            return
        caller = current_thread()
        for worker in self._workers:
            if worker is not caller:
                worker.join()

    def _worker_loop(self) -> None:
        while True:
            with self._condition:
                self._condition.wait_for(
                    lambda: self._stopping or bool(self._pending)
                )
                if not self._pending:
                    return
                task = self._pending.popleft()
            try:
                task()
            except BaseException:
                with self._condition:
                    self._counters = replace(
                        self._counters,
                        exceptions=self._counters.exceptions + 1,
                    )
            else:
                with self._condition:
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
    "ThreadExecutor",
    "ThreadExecutorCounters",
    "default_executor_pool_size",
]
