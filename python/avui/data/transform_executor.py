"""Bounded managed workers for CPU-heavy binding transforms."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
import os
import threading

from avui.errors import ArgumentError


@dataclass(frozen=True, slots=True)
class TransformExecutorCounters:
    submitted: int = 0
    rejected: int = 0
    completed: int = 0
    exceptions: int = 0


class TransformExecutor:
    """Non-blocking bounded executor owned by a binding engine.

    ``max_pending`` bounds all accepted work that has not completed, including
    running calls. Submission never waits for capacity: saturation is returned
    to the binding and routed through its declared error policy.
    """

    def __init__(
        self,
        max_workers: int | None = None,
        max_pending: int | None = None,
    ) -> None:
        workers = (
            min(32, max(1, (os.cpu_count() or 1) * 2))
            if max_workers is None
            else max_workers
        )
        pending = workers * 4 if max_pending is None else max_pending
        if type(workers) is not int or workers <= 0:
            raise ArgumentError(
                "transform executor max_workers must be positive",
                parameter="max_workers",
                source="avui.data.TransformExecutor",
            )
        if type(pending) is not int or pending <= 0:
            raise ArgumentError(
                "transform executor max_pending must be positive",
                parameter="max_pending",
                source="avui.data.TransformExecutor",
            )
        self.max_workers = workers
        self.max_pending = pending
        self._pool = ThreadPoolExecutor(
            max_workers=workers,
            thread_name_prefix="avui-transform",
        )
        self._lock = threading.Lock()
        self._futures: set[Future[None]] = set()
        self._submitted = 0
        self._rejected = 0
        self._completed = 0
        self._exceptions = 0
        self._closed = False

    def submit(self, task: Callable[[], None]) -> bool:
        """Accept ``task`` without blocking, or return ``False`` when full."""

        if not callable(task):
            raise ArgumentError(
                "transform executor task must be callable",
                parameter="task",
                source="avui.data.TransformExecutor.submit",
            )
        with self._lock:
            if self._closed or len(self._futures) >= self.max_pending:
                self._rejected += 1
                return False
            try:
                future = self._pool.submit(task)
            except RuntimeError:
                self._rejected += 1
                return False
            self._futures.add(future)
            self._submitted += 1
        future.add_done_callback(self._complete)
        return True

    def _complete(self, future: Future[None]) -> None:
        with self._lock:
            self._futures.discard(future)
            if future.cancelled():
                return
            self._completed += 1
            if future.exception() is not None:
                self._exceptions += 1

    @property
    def counters(self) -> TransformExecutorCounters:
        with self._lock:
            return TransformExecutorCounters(
                self._submitted,
                self._rejected,
                self._completed,
                self._exceptions,
            )

    @property
    def active(self) -> int:
        with self._lock:
            return len(self._futures)

    def shutdown(self, *, cancel: bool = False) -> None:
        """Stop acceptance and join workers; optionally cancel queued calls."""

        if type(cancel) is not bool:
            raise ArgumentError(
                "transform executor cancel flag must be a boolean",
                parameter="cancel",
                source="avui.data.TransformExecutor.shutdown",
            )
        with self._lock:
            if self._closed:
                return
            self._closed = True
            futures = tuple(self._futures)
        if cancel:
            for future in futures:
                future.cancel()
        self._pool.shutdown(wait=True, cancel_futures=cancel)


__all__ = ["TransformExecutor", "TransformExecutorCounters"]
