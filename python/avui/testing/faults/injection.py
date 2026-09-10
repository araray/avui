"""Reusable fault-injection primitives for the local fault harness.

Every primitive is evidence tooling: it injects a fault into one process at
one declared seam and records exactly what it did. Nothing here mutates
production code; private seams are reached only from the harness and only
for the duration of one injection.
"""

from __future__ import annotations

import errno
import sys
from collections.abc import Callable, Mapping
from typing import Any

# The snapshot storage layer declares this exact seam
# (``avui.persistence.storage.StorageFaultStep`` -> ``StorageFaultInjector``).
StorageFaultStep = Any
StorageFaultInjector = Callable[[StorageFaultStep], None]


def enospc_error() -> OSError:
    """A realistic disk-full error, clearly marked as injected."""

    return OSError(errno.ENOSPC, "no space left on device (fault-injected)")


class StorageFaultScript:
    """A ``SnapshotStorageConfig.fault_injector`` driven by a step script.

    The script maps a fault step (for example ``before-primary-replace``)
    to the exception that must be raised when the storage layer reaches it.
    Steps observed without a mapped fault are recorded only.
    """

    def __init__(
        self,
        faults: Mapping[StorageFaultStep, BaseException] | None = None,
    ) -> None:
        self._faults: dict[StorageFaultStep, BaseException] = dict(faults or {})
        self.observed: list[str] = []
        self.raised: list[str] = []

    def arm(self, step: StorageFaultStep, error: BaseException) -> None:
        self._faults[step] = error

    def clear(self) -> None:
        self._faults.clear()

    def __call__(self, step: StorageFaultStep) -> None:
        self.observed.append(str(step))
        error = self._faults.pop(step, None)
        if error is not None:
            self.raised.append(str(step))
            raise error


class ShortWriteStream:
    """A stream proxy that drops the tail of the first write.

    ``write(data)`` delegates only the first ``keep`` bytes to the wrapped
    stream and reports the short count as its return value, exactly like a
    torn write underneath the buffered layer. Every other operation is
    delegated unchanged. Installed over ``AuditSegmentStore._active_stream``
    for the duration of one append, this produces a real torn final line on
    disk while the store's in-memory accounting believes the batch landed.
    """

    def __init__(self, stream: Any, *, keep: int) -> None:
        self._stream = stream
        self._keep = max(1, keep)
        self.injected = False

    def write(self, data: Any) -> int:
        if not self.injected:
            self.injected = True
            payload = bytes(data)
            kept = payload[: self._keep]
            self._stream.write(kept)
            return len(kept)
        written: int = self._stream.write(data)
        return written

    def flush(self) -> None:
        self._stream.flush()

    def fileno(self) -> int:
        descriptor: int = self._stream.fileno()
        return descriptor

    def close(self) -> None:
        self._stream.close()

    @property
    def closed(self) -> bool:
        is_closed: bool = self._stream.closed
        return is_closed

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


class FaultingMsClock:
    """An ``AuditStorageConfig.clock`` that regresses after N readings.

    Millisecond timestamps move forward until ``regress_after`` calls have
    been observed, then the returned time steps backwards, emulating a
    regressed host clock under a live writer.
    """

    def __init__(
        self, *, start_ms: int = 1_788_258_443_512, regress_after: int = 4
    ) -> None:
        self._start_ms = start_ms
        self._now_ms = start_ms
        self._regress_after = max(1, regress_after)
        self._calls = 0
        self.regressed_at: int | None = None

    def __call__(self) -> int:
        self._calls += 1
        if self._calls > self._regress_after:
            if self.regressed_at is None:
                self.regressed_at = self._calls
            self._now_ms -= 1_000
            return self._now_ms
        self._now_ms += 10
        return self._now_ms


class RegressingMonotonic:
    """A ``time.monotonic`` replacement that steps backwards after N calls.

    Used with ``LifecycleCoordinator(clock=...)`` to observe how consumers
    of a monotonic source behave when the source regresses (NTP step, VM
    pause, operator error). The regression is bounded: the clock keeps
    stepping back by ``step_s`` per call after the trigger point.
    """

    def __init__(self, *, regress_after: int = 8, step_s: float = 5.0) -> None:
        self._value = 10_000.0
        self._regress_after = max(1, regress_after)
        self._step_s = step_s
        self._calls = 0
        self.regressed_at: int | None = None

    def __call__(self) -> float:
        self._calls += 1
        if self._calls > self._regress_after:
            if self.regressed_at is None:
                self.regressed_at = self._calls
            self._value -= self._step_s
            return self._value
        self._value += 0.01
        return self._value


def crashing_writer_argv() -> tuple[str, ...]:
    """Subprocess argv for a command-stream writer that dies immediately."""

    return (sys.executable, "-c", "import sys; sys.exit(1)")


def hanging_writer_argv(seconds: float = 30.0) -> tuple[str, ...]:
    """Subprocess argv for a writer that starts and then never emits."""

    return (
        sys.executable,
        "-c",
        f"import time; time.sleep({float(seconds):.3f})",
    )


def garbage_writer_argv(lines: int = 512) -> tuple[str, ...]:
    """Subprocess argv for a writer that floods non-JSON output."""

    return (
        sys.executable,
        "-c",
        (
            "import sys\n"
            f"for _ in range({int(lines)}):\n"
            "    sys.stdout.write('not-json\\n')\n"
            "    sys.stdout.flush()\n"
        ),
    )


__all__ = [
    "FaultingMsClock",
    "RegressingMonotonic",
    "ShortWriteStream",
    "StorageFaultInjector",
    "StorageFaultScript",
    "StorageFaultStep",
    "crashing_writer_argv",
    "enospc_error",
    "garbage_writer_argv",
    "hanging_writer_argv",
]
