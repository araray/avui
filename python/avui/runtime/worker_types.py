"""Shared worker identity, lifecycle, and event-record types (AVUI-RUN-048/049).

This is a deliberate leaf module: it imports nothing from the runtime
package, so :mod:`avui.runtime.workers` (which imports the
application graph) and :mod:`avui.runtime.widget_worker` can both depend
on these types without an import cycle.

Everything here is payload-free by construction (RUN-049): the record
carries identity, scope kind/name, states, and a closed failure-kind
domain — never a result value, message, or traceback.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
import json
from typing import Final, Any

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


__all__ = [
    "MAX_WORKER_CENSUS",
    "MAX_WORKER_GROUP_CHARS",
    "MAX_WORKER_NAME_CHARS",
    "MAX_WORKER_OBSERVERS",
    "WORKER_ADMISSION_STATES",
    "WORKER_EVENT_SCHEMA",
    "WORKER_EXCEPTION_KINDS",
    "WORKER_TERMINAL_STATES",
    "WORKER_TRANSITIONS",
    "WorkerEventCounters",
    "WorkerEventObserver",
    "WorkerLifecycleRecord",
    "WorkerSnapshot",
    "WorkerState",
    "canonical_worker_event",
    "truncate_worker_text",
    "worker_event_document",
    "worker_group_text",
    "worker_name_text",
]
