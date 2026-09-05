"""The trace/correlation signal of Table 14.20 (AVUI-OBS-003).

A bounded trace buffer carries correlation IDs threading the closed pipeline
stage chain (raw input through backend commit), correlatable with the
``traceId`` carriers of the control plane (file 10, Schema 11.2). Trace IDs
are validated, bounded, and sanitized before entry; high-frequency chains
support deterministic sampling; every buffer is bounded with visible
eviction accounting. Sensitive field values never enter the buffer.
"""

from __future__ import annotations

import enum
from collections import deque
from dataclasses import dataclass
from threading import Lock
from typing import Callable, Deque, Mapping, Protocol

from avui.data.redaction import Redactor
from avui.errors import ArgumentError

from ._fields import JsonScalar, prepare_log_fields, sanitize_single_line
from .logs import (
    LOG_FIELD_COUNT_MAX,
    LOG_FIELD_KEY_MAX_BYTES,
    LOG_FIELD_VALUE_MAX_BYTES,
)

TRACE_ID_MAX_BYTES = 256
DEFAULT_TRACE_BUFFER_CAPACITY = 1024
MAX_TRACE_BUFFER_CAPACITY = 65536
DEFAULT_TRACE_SAMPLE_RATE = 1
MAX_SAMPLE_RATE = 10_000


class TraceStage(str, enum.Enum):
    """The closed pipeline-stage chain of Table 14.20."""

    RAW_INPUT = "raw_input"
    NORMALIZED_EVENT = "normalized_event"
    TARGET_PATH = "target_path"
    COMMAND = "command"
    STATE_CHANGE = "state_change"
    INVALIDATION = "invalidation"
    LAYOUT = "layout"
    PAINT = "paint"
    BACKEND_COMMIT = "backend_commit"


_TRACE_STAGE_ORDER: dict[TraceStage, int] = {
    stage: index for index, stage in enumerate(TraceStage)
}


@dataclass(frozen=True)
class TraceContext:
    """Immutable correlation carrier threading one trace through its stages."""

    trace_id: str
    stage: TraceStage | None = None

    def advance(self, stage: TraceStage) -> "TraceContext":
        """Return the context moved to a strictly later pipeline stage."""

        if not isinstance(stage, TraceStage):
            raise ArgumentError(
                "trace stage must be a TraceStage",
                parameter="stage",
                source="avui.observability",
            )
        if self.stage is not None and _TRACE_STAGE_ORDER[stage] <= _TRACE_STAGE_ORDER[
            self.stage
        ]:
            raise ArgumentError(
                "trace stages must advance along the pipeline chain",
                parameter="stage",
                source="avui.observability",
                context={"traceId": self.trace_id},
            )
        return TraceContext(self.trace_id, stage)


def prepare_trace_id(trace_id: str) -> str:
    """Validate and bound one correlation ID to the closed carrier domain."""

    if not isinstance(trace_id, str) or not trace_id or "\x00" in trace_id:
        raise ArgumentError(
            "trace id must be non-empty text without NUL",
            parameter="trace_id",
            source="avui.observability",
        )
    if len(trace_id.encode("utf-8")) > TRACE_ID_MAX_BYTES:
        raise ArgumentError(
            "trace id exceeds the closed carrier bound",
            parameter="trace_id",
            source="avui.observability",
            context={"maximum": TRACE_ID_MAX_BYTES},
        )
    bounded = sanitize_single_line(trace_id, TRACE_ID_MAX_BYTES, field="trace id")
    if not bounded:
        raise ArgumentError(
            "trace id must contain at least one retained character",
            parameter="trace_id",
            source="avui.observability",
        )
    return bounded


@dataclass(frozen=True)
class TraceEntry:
    """One retained trace entry with bounded sanitized fields."""

    trace_id: str
    stage: TraceStage
    timestamp_ms: int
    sequence: int
    fields: dict[str, JsonScalar]


class TraceBuffer:
    """Bounded trace buffer with deterministic sampling and eviction accounting."""

    __slots__ = (
        "_capacity",
        "_entries",
        "_lock",
        "_redactor",
        "_sample_rate",
        "_sequence",
    )

    def __init__(
        self,
        capacity: int = DEFAULT_TRACE_BUFFER_CAPACITY,
        *,
        sample_rate: int = DEFAULT_TRACE_SAMPLE_RATE,
        redactor: Redactor | None = None,
    ) -> None:
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 1:
            raise ArgumentError(
                "trace buffer capacity must be a positive integer",
                parameter="capacity",
                source="avui.observability",
            )
        if capacity > MAX_TRACE_BUFFER_CAPACITY:
            raise ArgumentError(
                "trace buffer capacity exceeds the closed maximum",
                parameter="capacity",
                source="avui.observability",
                context={"maximum": MAX_TRACE_BUFFER_CAPACITY},
            )
        if (
            isinstance(sample_rate, bool)
            or not isinstance(sample_rate, int)
            or sample_rate < 1
            or sample_rate > MAX_SAMPLE_RATE
        ):
            raise ArgumentError(
                "trace sample rate is outside the closed domain",
                parameter="sample_rate",
                source="avui.observability",
            )
        self._capacity = capacity
        self._entries: Deque[TraceEntry] = deque(maxlen=capacity)
        self._lock = Lock()
        self._sample_rate = sample_rate
        self._redactor = redactor or Redactor()
        self._sequence = 0

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    def record(
        self,
        context: TraceContext,
        timestamp_ms: int,
        raw_fields: Mapping[str, JsonScalar] | None,
    ) -> tuple[bool, int]:
        """Record ``context``; return ``(retained, evicted_count)``.

        The returned boolean is False when deterministic sampling removed the
        entry before retention. Field overflow beyond the closed field bounds
        is not retained; the prepared entry carries only retained fields.
        """

        if not isinstance(context, TraceContext):
            raise ArgumentError(
                "trace record requires a TraceContext",
                parameter="context",
                source="avui.observability",
            )
        if context.stage is None:
            raise ArgumentError(
                "trace records require an advanced context stage",
                parameter="context",
                source="avui.observability",
            )
        with self._lock:
            self._sequence += 1
            sequence = self._sequence
        if self._sample_rate > 1 and sequence % self._sample_rate != 1:
            return False, 0
        fields, _ = prepare_log_fields(
            dict(raw_fields) if raw_fields is not None else None,
            self._redactor,
            field_key_max=LOG_FIELD_KEY_MAX_BYTES,
            field_value_max=LOG_FIELD_VALUE_MAX_BYTES,
            field_count_max=LOG_FIELD_COUNT_MAX,
        )
        entry = TraceEntry(
            trace_id=context.trace_id,
            stage=context.stage,
            timestamp_ms=timestamp_ms,
            sequence=sequence,
            fields={key: value for key, value in fields},
        )
        with self._lock:
            before = len(self._entries)
            self._entries.append(entry)
            evicted = before + 1 - len(self._entries)
        return True, evicted

    def entries(self) -> tuple[TraceEntry, ...]:
        with self._lock:
            return tuple(self._entries)

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


class TraceIdSource(Protocol):
    def __call__(self) -> str: ...


def make_sequenced_trace_id_source(
    start: int = 1,
) -> Callable[[], str]:
    """Deterministic ``trc_``-prefixed generator; Schema 11.2-compatible width."""

    state = {"next": start}

    def generate() -> str:
        value = state["next"]
        state["next"] = value + 1
        return f"trc_{value:012x}"

    return generate


__all__ = [
    "DEFAULT_TRACE_BUFFER_CAPACITY",
    "DEFAULT_TRACE_SAMPLE_RATE",
    "MAX_SAMPLE_RATE",
    "MAX_TRACE_BUFFER_CAPACITY",
    "TRACE_ID_MAX_BYTES",
    "TraceBuffer",
    "TraceContext",
    "TraceEntry",
    "TraceIdSource",
    "TraceStage",
    "make_sequenced_trace_id_source",
    "prepare_trace_id",
]