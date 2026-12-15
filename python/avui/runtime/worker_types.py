"""Shared worker identity, lifecycle, and event-record types (AVUI-RUN-048/049/051/052).

This is a deliberate leaf module: it imports nothing from the runtime
package, so :mod:`avui.runtime.workers` (which imports the
application graph) and :mod:`avui.runtime.widget_worker` can both depend
on these types without an import cycle.

Everything here is payload-free by construction (RUN-049): the record
carries identity, scope kind/name, states, and a closed failure-kind
domain — never a result value, message, or traceback.

RUN-051 adds the scalar progress surface: a bounded record, its
canonical document projection, the bounded observer channel types, and the
thread-local worker context that running user code uses to report
progress and probe cancellation. RUN-052 adds the closed per-call
deadline bound and the typed deadline-exceeded error.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import Enum
import json
from typing import Final, Any

from avui.errors import CommandError

WORKER_EVENT_SCHEMA = "avui.worker-events/v1"

# Closed bounds of the handle surface (RUN-048) and the diagnostics census
# (RUN-055). Names truncate with a visible marker; the census bound caps
# live per-worker projections with a visible truncation flag.
MAX_WORKER_NAME_CHARS: Final = 256
MAX_WORKER_GROUP_CHARS: Final = 64
MAX_WORKER_CENSUS: Final = 256
MAX_WORKER_OBSERVERS: Final = 64


class WorkerState(str, Enum):
    """The monotonic per-call lifecycle of RUN-048 (textual t/12 §2 mirror)."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    ABANDONED = "abandoned"


# Monotonic transition table: PENDING admits RUNNING or an early CANCELLED
# (a failed admission-side path may also fall straight to FAILED); RUNNING
# admits exactly one terminal; only CANCELLED can decay to ABANDONED when
# the cancellation grace expires. Terminal states admit nothing.
WORKER_TRANSITIONS: Final[dict[WorkerState, frozenset[WorkerState]]] = {
    WorkerState.PENDING: frozenset(
        {WorkerState.RUNNING, WorkerState.CANCELLED, WorkerState.FAILED}
    ),
    WorkerState.RUNNING: frozenset(
        {WorkerState.COMPLETED, WorkerState.FAILED, WorkerState.CANCELLED}
    ),
    WorkerState.CANCELLED: frozenset({WorkerState.ABANDONED}),
    WorkerState.COMPLETED: frozenset(),
    WorkerState.FAILED: frozenset(),
    WorkerState.ABANDONED: frozenset(),
}

# Admission is the None -> PENDING transition; its record is the one place a
# record carries a null prior state.
WORKER_ADMISSION_STATES: Final[frozenset[WorkerState]] = frozenset(
    {WorkerState.PENDING}
)

WORKER_TERMINAL_STATES: Final[frozenset[WorkerState]] = frozenset(
    {
        WorkerState.COMPLETED,
        WorkerState.FAILED,
        WorkerState.CANCELLED,
        WorkerState.ABANDONED,
    }
)

# Closed failure-kind domain (RUN-048/049): a stable code, never a message.
WORKER_EXCEPTION_KINDS: Final[frozenset[str]] = frozenset({"", "timeout", "error"})


def truncate_worker_text(text: str, maximum: int) -> str:
    """Bound one identity string by characters with a visible marker."""

    if len(text) <= maximum:
        return text
    return text[: maximum - 3] + "…"


def worker_name_text(value: object) -> str:
    """Normalize one worker name to the 256-char bound (default empty)."""

    if not isinstance(value, str):
        raise TypeError("worker name must be a string")
    return truncate_worker_text(value, MAX_WORKER_NAME_CHARS)


def worker_group_text(value: object) -> str:
    """Normalize one group label to the 64-char bound (default empty)."""

    if not isinstance(value, str):
        raise TypeError("worker group must be a string")
    return truncate_worker_text(value, MAX_WORKER_GROUP_CHARS)


@dataclass(frozen=True, slots=True)
class WorkerSnapshot:
    """A value-copy projection of one live worker (RUN-048/055)."""

    id: int
    name: str
    group: str
    state: WorkerState


@dataclass(frozen=True, slots=True)
class WorkerLifecycleRecord:
    """One structured lifecycle transition record (RUN-049).

    ``prior_state`` is ``None`` only on the admission record. The
    exception kind is a closed-domain code and is empty for every state
    except FAILED.
    """

    worker_id: int
    name: str
    group: str
    scope_kind: str
    scope_name: str
    prior_state: WorkerState | None
    new_state: WorkerState
    exception_kind: str = ""


WorkerEventObserver = Callable[[WorkerLifecycleRecord], None]


@dataclass(frozen=True, slots=True)
class WorkerEventCounters:
    """Visible accounting for the bounded observer channel (RUN-049)."""

    emitted: int = 0
    overflow: int = 0
    observer_failures: int = 0


def worker_event_document(record: WorkerLifecycleRecord) -> dict[str, Any]:
    """Project one record onto the canonical camelCase document keys."""

    return {
        "workerId": record.worker_id,
        "name": record.name,
        "group": record.group,
        "scopeKind": record.scope_kind,
        "scopeName": record.scope_name,
        "priorState": (
            None if record.prior_state is None else record.prior_state.value
        ),
        "newState": record.new_state.value,
        "exceptionKind": record.exception_kind,
    }


def canonical_worker_event(record: WorkerLifecycleRecord) -> str:
    """Return the canonical JSON of one record's document projection."""

    return json.dumps(
        worker_event_document(record),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


# Closed bound of the per-call deadline domain (RUN-052): the runtime
# monotonic/virtual clock is the only measuring stick, 0 explicitly
# disables the deadline, and every other accepted value must land in
# (0, MAX_WORKER_DEADLINE_MS].
MAX_WORKER_DEADLINE_MS: Final = 600_000


def validated_worker_deadline(value: object) -> int | None:
    """Validate one per-call ``deadline_ms`` value (RUN-052).

    ``None`` keeps the facility default, ``0`` explicitly disables the
    deadline, and every other value must be an ``int`` in
    ``(0, MAX_WORKER_DEADLINE_MS]``.
    """

    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError("deadline_ms must be an integer or None")
    if value < 0 or value > MAX_WORKER_DEADLINE_MS:
        raise ValueError(
            "deadline_ms must be 0 (disabled) or at most "
            f"{MAX_WORKER_DEADLINE_MS}"
        )
    return value


def validated_worker_progress(
    completed: object, total: object = None
) -> tuple[int, int | None]:
    """Validate the scalar progress pair (RUN-051).

    ``completed`` and an optional ``total`` must be non-negative
    ``int`` values; the pair is returned unchanged when valid.
    """

    if not isinstance(completed, int) or isinstance(completed, bool):
        raise TypeError("completed must be an integer")
    if completed < 0:
        raise ValueError("completed must be non-negative")
    if total is not None:
        if not isinstance(total, int) or isinstance(total, bool):
            raise TypeError("total must be an integer or None")
        if total < 0:
            raise ValueError("total must be non-negative")
    return completed, total


@dataclass(frozen=True, slots=True)
class WorkerProgressRecord:
    """One latest-value scalar progress report (RUN-051).

    The surface carries nothing beyond the scalar pair plus the bounded
    fixed identity labels already shared with the lifecycle channel.
    """

    worker_id: int
    name: str
    group: str
    completed: int
    total: int | None


WorkerProgressObserver = Callable[[WorkerProgressRecord], None]


@dataclass(frozen=True, slots=True)
class WorkerProgressCounters:
    """Visible accounting for the coalesced progress channel (RUN-051)."""

    reported: int = 0
    emitted: int = 0
    coalesced: int = 0
    rejected: int = 0
    observer_failures: int = 0


def worker_progress_document(record: WorkerProgressRecord) -> dict[str, Any]:
    """Project one progress record onto the canonical camelCase keys."""

    return {
        "workerId": record.worker_id,
        "name": record.name,
        "group": record.group,
        "completed": record.completed,
        "total": record.total,
    }


def canonical_worker_progress(record: WorkerProgressRecord) -> str:
    """Return the canonical JSON of one progress record's projection."""

    return json.dumps(
        worker_progress_document(record),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


class WorkerContextError(CommandError):
    """No worker context is installed on the calling thread (RUN-051)."""

    default_code = "runtime.worker_context_missing"
    default_remediation = (
        "Report progress only from inside a running worker call."
    )


class WorkerDeadlineExceededError(CommandError):
    """A worker call exceeded its explicit per-call deadline (RUN-052).

    Retry-safe by design: the failure is a timing observation, and the
    affected work stays cooperatively cancellable.
    """

    default_code = "runtime.worker_deadline_exceeded"
    default_retry_safe = True

    def __init__(self, worker_id: int, deadline_ms: int) -> None:
        super().__init__(
            "worker call exceeded its per-call deadline",
            context={"workerId": worker_id, "deadlineMs": deadline_ms},
        )


@dataclass(frozen=True, slots=True)
class WorkerExecutionContext:
    """The thread-local surface installed around running user code (RUN-051/052).

    ``progress`` reports the scalar pair through the owning facility and
    never raises for a rejected or coalesced delivery; ``cancel_requested``
    probes the cooperative cancellation state.
    """

    progress_reporter: Callable[[int, int | None], bool]
    cancel_probe: Callable[[], bool]

    def progress(self, completed: int, total: int | None = None) -> bool:
        return self.progress_reporter(completed, total)

    @property
    def cancel_requested(self) -> bool:
        return self.cancel_probe()


_current_worker: ContextVar[WorkerExecutionContext | None] = ContextVar(
    "avui_current_worker", default=None
)


def current_worker() -> WorkerExecutionContext:
    """Return the worker context of the calling thread (RUN-051).

    Raises :class:`WorkerContextError` when the caller is not running
    inside a worker call.
    """

    context = _current_worker.get()
    if context is None:
        raise WorkerContextError(
            "no worker context is installed on this thread"
        )
    return context


@contextmanager
def installed_worker_context(
    context: WorkerExecutionContext,
) -> Iterator[WorkerExecutionContext]:
    """Install one worker context for the duration of a ``with`` block."""

    token = _current_worker.set(context)
    try:
        yield context
    finally:
        _current_worker.reset(token)


__all__ = [
    "MAX_WORKER_CENSUS",
    "MAX_WORKER_DEADLINE_MS",
    "MAX_WORKER_GROUP_CHARS",
    "MAX_WORKER_NAME_CHARS",
    "MAX_WORKER_OBSERVERS",
    "WORKER_ADMISSION_STATES",
    "WORKER_EVENT_SCHEMA",
    "WORKER_EXCEPTION_KINDS",
    "WORKER_TERMINAL_STATES",
    "WORKER_TRANSITIONS",
    "WorkerContextError",
    "WorkerDeadlineExceededError",
    "WorkerEventCounters",
    "WorkerEventObserver",
    "WorkerExecutionContext",
    "WorkerLifecycleRecord",
    "WorkerProgressCounters",
    "WorkerProgressObserver",
    "WorkerProgressRecord",
    "WorkerSnapshot",
    "WorkerState",
    "canonical_worker_event",
    "canonical_worker_progress",
    "current_worker",
    "installed_worker_context",
    "truncate_worker_text",
    "validated_worker_deadline",
    "validated_worker_progress",
    "worker_event_document",
    "worker_group_text",
    "worker_name_text",
    "worker_progress_document",
]
