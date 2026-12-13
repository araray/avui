"""Bounded print-above lane for managed terminal suspensions (AVUI-CMD-007).

While a managed suspension owns the released terminal, ``app.print_above``
emits bounded single lines above the (suspended) live region: at most
64 KiB per line, at most 1024 lines queued, oldest dropped with a
structured overflow report. Outside a suspension the emission is a no-op
that delivers exactly one structured ``avui.error/v1`` failure and
performs zero terminal writes.

The lane never touches the backend, the runtime queue, or process-wide
stream state: writes go to an injectable sink, and during every accepted
emission window the session has already released its stdio capture, so the
process stdout the default sink resolves is the real terminal.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
import sys
import threading

from avui.errors import AvuiError

MAX_PRINT_ABOVE_LINE_BYTES = 64 * 1024
MAX_PRINT_ABOVE_QUEUE = 1024

PRINT_ABOVE_WRONG_CONTEXT_CODE = "runtime.print_above.wrong_context"
PRINT_ABOVE_OVER_BUDGET_CODE = "runtime.print_above.over_budget"
PRINT_ABOVE_QUEUE_OVERFLOW_CODE = "runtime.print_above.queue_overflow"


def wrong_context_failure() -> AvuiError:
    return AvuiError(
        "app.print_above emitted outside a managed suspension",
        code=PRINT_ABOVE_WRONG_CONTEXT_CODE,
        context={"command": "app.print_above"},
        remediation=(
            "Invoke app.print_above only from activity running inside "
            "suspend_for or suspend_for_async."
        ),
    )


def over_budget_failure(actual_bytes: int) -> AvuiError:
    return AvuiError(
        "app.print_above line exceeds the per-line byte bound",
        code=PRINT_ABOVE_OVER_BUDGET_CODE,
        detail=(
            f"the line measures {actual_bytes} bytes; the bound is "
            f"{MAX_PRINT_ABOVE_LINE_BYTES} bytes"
        ),
        context={
            "limitBytes": MAX_PRINT_ABOVE_LINE_BYTES,
            "actualBytes": actual_bytes,
        },
        remediation="Split long output into bounded lines of at most 64 KiB each.",
    )


def queue_overflow_failure(dropped_total: int) -> AvuiError:
    return AvuiError(
        "app.print_above queue is full; the oldest queued line was dropped",
        code=PRINT_ABOVE_QUEUE_OVERFLOW_CODE,
        detail=(
            f"{dropped_total} line(s) dropped total; the queue retains "
            f"{MAX_PRINT_ABOVE_QUEUE} newest lines"
        ),
        context={
            "capacity": MAX_PRINT_ABOVE_QUEUE,
            "droppedTotal": dropped_total,
        },
        remediation=(
            "Emit fewer lines during one suspension, or resume the runtime "
            "so queued lines can drain."
        ),
    )


def _write_line_to_stdout(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


class PrintAboveLane:
    """Thread-safe bounded line queue feeding one injectable write sink."""

    def __init__(
        self,
        *,
        write_sink: Callable[[str], None] | None = None,
        failure_sink: Callable[[AvuiError], None] | None = None,
    ) -> None:
        if write_sink is not None and not callable(write_sink):
            raise TypeError("print-above write sink must be callable or None")
        if failure_sink is not None and not callable(failure_sink):
            raise TypeError("print-above failure sink must be callable or None")
        self._write_sink = _write_line_to_stdout if write_sink is None else write_sink
        self._failure_sink = failure_sink
        self._lock = threading.RLock()
        self._queue: deque[str] = deque()
        self._emitted = 0
        self._overflow_dropped = 0
        self._drained = 0
        self._reported_failures = 0
        self._sink_failures = 0
        self._sink_active = False

    @property
    def queued(self) -> int:
        with self._lock:
            return len(self._queue)

    @property
    def emitted(self) -> int:
        with self._lock:
            return self._emitted

    @property
    def overflow_dropped(self) -> int:
        with self._lock:
            return self._overflow_dropped

    @property
    def drained(self) -> int:
        with self._lock:
            return self._drained

    @property
    def reported_failures(self) -> int:
        with self._lock:
            return self._reported_failures

    @property
    def sink_failures(self) -> int:
        with self._lock:
            return self._sink_failures

    def set_failure_sink(self, sink: Callable[[AvuiError], None] | None) -> None:
        """Attach or clear the structured-failure sink."""

        if sink is not None and not callable(sink):
            raise TypeError("print-above failure sink must be callable or None")
        with self._lock:
            self._failure_sink = sink

    def report_failure(self, failure: AvuiError) -> None:
        """Deliver one structured failure; a throwing sink is contained."""

        with self._lock:
            self._reported_failures += 1
            if self._failure_sink is None or self._sink_active:
                return
            self._sink_active = True
        try:
            try:
                self._failure_sink(failure)
            except BaseException:
                with self._lock:
                    self._sink_failures += 1
        finally:
            with self._lock:
                self._sink_active = False

    def emit(self, line: str) -> bool:
        """Bound-check and enqueue one line; the writer drains it.

        Returns True when the line was accepted into the queue. An
        over-budget line yields one structured failure and no queue entry.
        """

        if not isinstance(line, str):
            raise TypeError("print-above line must be a string")
        encoded_size = len(line.encode("utf-8"))
        if encoded_size > MAX_PRINT_ABOVE_LINE_BYTES:
            self.report_failure(over_budget_failure(encoded_size))
            return False
        pending_report: AvuiError | None = None
        with self._lock:
            if len(self._queue) >= MAX_PRINT_ABOVE_QUEUE:
                self._queue.popleft()
                self._overflow_dropped += 1
                pending_report = queue_overflow_failure(self._overflow_dropped)
            self._queue.append(line)
            self._emitted += 1
        if pending_report is not None:
            self.report_failure(pending_report)
        return True

    def drain(self) -> None:
        """Hand every queued line to the write sink, oldest first.

        Never raises: a failing sink loses its line, the loss is counted,
        and the remaining lines still drain. The queue is swapped under the
        lock so concurrent emissions order after the drained batch.
        """

        with self._lock:
            batch = self._queue
            self._queue = deque()
        for line in batch:
            try:
                self._write_sink(line)
            except BaseException:
                with self._lock:
                    self._sink_failures += 1
                continue
            with self._lock:
                self._drained += 1


__all__: list[str] = [
    "MAX_PRINT_ABOVE_LINE_BYTES",
    "MAX_PRINT_ABOVE_QUEUE",
    "PRINT_ABOVE_QUEUE_OVERFLOW_CODE",
    "PRINT_ABOVE_OVER_BUDGET_CODE",
    "PRINT_ABOVE_WRONG_CONTEXT_CODE",
    "PrintAboveLane",
    "over_budget_failure",
    "queue_overflow_failure",
    "wrong_context_failure",
]
