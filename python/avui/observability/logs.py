"""The structured log signal of Table 14.20 (AVUI-OBS-001).

Named log categories carry per-category levels, structured sanitized fields,
sampling for the high-frequency ``render``/``input`` categories, and one
bounded ring per category (default 4,096 entries) with visible eviction
accounting. No sink writes to stdout/stderr: publication to sinks is
writer-owned (:meth:`avui.observability.ObservabilitySession.publish`) and
sinks are injected, so a terminal backend can never have its frame corrupted
by observability output.
"""

from __future__ import annotations

import enum
from collections import deque
from dataclasses import dataclass, field
from threading import Lock
from typing import Deque

from avui.data.redaction import Redactor
from avui.errors import ArgumentError

from ._fields import (
    JsonScalar,
    canonical_fields,
    prepare_log_fields,
    sanitize_single_line,
)

LOG_MESSAGE_MAX_BYTES = 512
LOG_FIELD_COUNT_MAX = 16
LOG_FIELD_KEY_MAX_BYTES = 64
LOG_FIELD_VALUE_MAX_BYTES = 256
DEFAULT_LOG_RING_CAPACITY = 4096
MAX_LOG_RING_CAPACITY = 65536


class LogLevel(str, enum.Enum):
    """Closed log severity set ordered ``debug < info < warning < error``."""

    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"

    @property
    def rank(self) -> int:
        return _LEVEL_RANK[self]


_LEVEL_RANK: dict[LogLevel, int] = {
    LogLevel.DEBUG: 0,
    LogLevel.INFO: 1,
    LogLevel.WARNING: 2,
    LogLevel.ERROR: 3,
}


class LogCategory(str, enum.Enum):
    """The closed named-logger set of Table 14.20 (AVUI-OBS-001)."""

    LIFECYCLE = "avui.lifecycle"
    INPUT = "avui.input"
    EVENT = "avui.event"
    COMMAND = "avui.command"
    FOCUS = "avui.focus"
    LAYOUT = "avui.layout"
    RENDER = "avui.render"
    BACKEND = "avui.backend"
    PROVIDER = "avui.provider"
    BINDING = "avui.binding"
    CONFIG = "avui.config"
    PERSISTENCE = "avui.persistence"
    PLUGIN = "avui.plugin"
    PERFORMANCE = "avui.performance"


LOG_CATEGORIES: tuple[LogCategory, ...] = tuple(LogCategory)
SAMPLING_CATEGORIES: tuple[LogCategory, ...] = (LogCategory.RENDER, LogCategory.INPUT)
DEFAULT_LOG_LEVEL = LogLevel.INFO


@dataclass(frozen=True)
class LogRecord:
    """One retained structured log record; every field is already bounded."""

    category: LogCategory
    level: LogLevel
    timestamp_ms: int
    sequence: int
    message: str
    fields: dict[str, JsonScalar] = field(default_factory=dict)
    fields_overflow: int = 0


class LogRing:
    """One bounded per-category ring with deterministic eviction accounting."""

    __slots__ = ("_capacity", "_entries", "_lock", "_sequence")

    def __init__(self, capacity: int) -> None:
        self._capacity = capacity
        self._entries: Deque[LogRecord] = deque(maxlen=capacity)
        self._lock = Lock()
        self._sequence = 0

    @property
    def capacity(self) -> int:
        return self._capacity

    def next_sequence(self) -> int:
        with self._lock:
            self._sequence += 1
            return self._sequence

    def append(self, record: LogRecord) -> int:
        """Retain ``record``; return the number of older entries evicted."""

        with self._lock:
            before = len(self._entries)
            self._entries.append(record)
            return before + 1 - len(self._entries)

    def entries(self) -> tuple[LogRecord, ...]:
        with self._lock:
            return tuple(self._entries)

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


def validate_log_level(level: LogLevel, *, parameter: str = "level") -> LogLevel:
    if not isinstance(level, LogLevel):
        raise ArgumentError(
            "log level must be a LogLevel",
            parameter=parameter,
            source="avui.observability",
        )
    return level


def prepare_message(message: str) -> str:
    """Validate and bound one log message to the closed message domain."""

    if not isinstance(message, str):
        raise ArgumentError(
            "log message must be text",
            parameter="message",
            source="avui.observability",
        )
    return sanitize_single_line(message, LOG_MESSAGE_MAX_BYTES, field="message")


def build_log_record(
    category: LogCategory,
    level: LogLevel,
    timestamp_ms: int,
    sequence: int,
    message: str,
    raw_fields: dict[str, JsonScalar] | None,
    redactor: Redactor,
) -> LogRecord:
    """Prepare one already-validated emission into its retained form."""

    fields, overflow = prepare_log_fields(
        raw_fields,
        redactor,
        field_key_max=LOG_FIELD_KEY_MAX_BYTES,
        field_value_max=LOG_FIELD_VALUE_MAX_BYTES,
        field_count_max=LOG_FIELD_COUNT_MAX,
    )
    return LogRecord(
        category=category,
        level=level,
        timestamp_ms=timestamp_ms,
        sequence=sequence,
        message=prepare_message(message),
        fields=canonical_fields(fields),
        fields_overflow=overflow,
    )


__all__ = [
    "DEFAULT_LOG_LEVEL",
    "DEFAULT_LOG_RING_CAPACITY",
    "LOG_CATEGORIES",
    "LOG_FIELD_COUNT_MAX",
    "LOG_FIELD_KEY_MAX_BYTES",
    "LOG_FIELD_VALUE_MAX_BYTES",
    "LOG_MESSAGE_MAX_BYTES",
    "MAX_LOG_RING_CAPACITY",
    "SAMPLING_CATEGORIES",
    "LogCategory",
    "LogLevel",
    "LogRecord",
    "LogRing",
]