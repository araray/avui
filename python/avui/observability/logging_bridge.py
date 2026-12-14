"""The stdlib ``logging`` bridge into the observability pipeline (OBS-034).

One ``logging.Handler`` adapter carries Python stdlib log records into the
canonical bounded observability session: logger names map onto the closed
category set through an explicit prefix map, stdlib severities map onto the
closed ``LogLevel`` set, and message text is sanitized and bounded by the
same pipeline every runtime signal uses. The handler never installs itself
anywhere, never writes stdout/stderr, and counts every record it could not
forward (OBS-035) — a closed session, unformattable messages, and extras
beyond the scalar/field bounds are all accounted in visible counters instead
of being silently dropped.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from threading import Lock
from typing import Any

from avui.errors import ArgumentError, LifecycleError

from ._fields import JsonScalar, sanitize_single_line
from .logs import LOG_MESSAGE_MAX_BYTES, LogCategory, LogLevel
from .session import ObservabilitySession

MAX_LOG_HANDLER_PREFIXES = 64
MAX_LOG_HANDLER_FIELDS = 32

_BRIDGE_SOURCE = "avui.observability.AvuiLogHandler"

_SENTINEL_RECORD = logging.LogRecord(
    name="avui.observability.sentinel",
    level=logging.INFO,
    pathname=__file__,
    lineno=0,
    msg="",
    args=(),
    exc_info=None,
)
_STANDARD_RECORD_ATTRS: frozenset[str] = frozenset(_SENTINEL_RECORD.__dict__) | {
    "message",
    "asctime",
}

COUNTER_NAMES = (
    "emitted",
    "suppressed",
    "droppedClosed",
    "droppedFields",
    "droppedInvalid",
)


def _is_scalar(value: object) -> bool:
    return value is None or isinstance(value, (bool, int, float, str))


def _level_for(levelno: object) -> LogLevel:
    if isinstance(levelno, bool) or not isinstance(levelno, int):
        raise ArgumentError(
            "log record level number must be an integer",
            parameter="levelno",
            source=_BRIDGE_SOURCE,
        )
    if levelno < logging.INFO:
        return LogLevel.DEBUG
    if levelno < logging.WARNING:
        return LogLevel.INFO
    if levelno < logging.ERROR:
        return LogLevel.WARNING
    return LogLevel.ERROR


class AvuiLogHandler(logging.Handler):
    """One bounded ``logging.Handler`` adapter (OBS-034/OBS-035).

    Records flow ``emit`` → :meth:`ObservabilitySession.emit_log` with the
    category chosen by longest-prefix match on the logger name (unmatched
    names fall back to the configured default category) and the severity
    mapped from the stdlib level number. The handler forwards scalar
    extras as structured fields — up to :data:`MAX_LOG_HANDLER_FIELDS`
    kept, the rest and every non-scalar extra counted in ``droppedFields``
    — and never raises from ``emit``: a closed session counts
    ``droppedClosed`` and any other failure counts ``droppedInvalid``.
    Publication to sinks stays writer-owned on the session.
    """

    def __init__(
        self,
        session: ObservabilitySession,
        *,
        category: LogCategory = LogCategory.PLUGIN,
        prefix_map: Mapping[str, LogCategory] | None = None,
    ) -> None:
        super().__init__(level=logging.NOTSET)
        if not isinstance(session, ObservabilitySession):
            raise ArgumentError(
                "log bridge session must be an ObservabilitySession",
                parameter="session",
                source=_BRIDGE_SOURCE,
            )
        if not isinstance(category, LogCategory):
            raise ArgumentError(
                "log bridge category must be a LogCategory",
                parameter="category",
                source=_BRIDGE_SOURCE,
            )
        prefixes: dict[str, LogCategory] = {}
        if prefix_map is not None:
            if not isinstance(prefix_map, Mapping):
                raise ArgumentError(
                    "log bridge prefix map must map name prefixes to "
                    "LogCategory values",
                    parameter="prefix_map",
                    source=_BRIDGE_SOURCE,
                )
            if len(prefix_map) > MAX_LOG_HANDLER_PREFIXES:
                raise ArgumentError(
                    "log bridge prefix map exceeds "
                    f"{MAX_LOG_HANDLER_PREFIXES} entries",
                    parameter="prefix_map",
                    source=_BRIDGE_SOURCE,
                )
            for prefix, mapped in prefix_map.items():
                if not isinstance(prefix, str) or not prefix:
                    raise ArgumentError(
                        "log bridge prefix map keys must be non-empty "
                        "strings",
                        parameter="prefix_map",
                        source=_BRIDGE_SOURCE,
                    )
                if not isinstance(mapped, LogCategory):
                    raise ArgumentError(
                        "log bridge prefix map values must be "
                        "LogCategory values",
                        parameter="prefix_map",
                        source=_BRIDGE_SOURCE,
                    )
                prefixes[prefix] = mapped
        self._session = session
        self._category = category
        self._prefixes: dict[str, LogCategory] = prefixes
        self._guard = Lock()
        self._closed = False
        self._counters: dict[str, int] = {name: 0 for name in COUNTER_NAMES}

    @property
    def counters(self) -> dict[str, int]:
        """Return a copy of the handler's visible drop/suppress accounting."""

        with self._guard:
            return dict(self._counters)

    def _category_for(self, name: str) -> LogCategory:
        matched: LogCategory | None = None
        matched_length = -1
        for prefix, mapped in self._prefixes.items():
            if len(prefix) > matched_length and name.startswith(prefix):
                matched = mapped
                matched_length = len(prefix)
        return self._category if matched is None else matched

    def emit(self, record: logging.LogRecord) -> None:
        try:
            with self._guard:
                if self._closed:
                    self._counters["droppedClosed"] += 1
                    return
                category = self._category_for(record.name)
                level = _level_for(record.levelno)
                message = sanitize_single_line(
                    record.getMessage().replace("\x00", " "),
                    LOG_MESSAGE_MAX_BYTES,
                    field="message",
                )
                fields: dict[str, JsonScalar] = {}
                dropped = 0
                extras = sorted(set(record.__dict__) - _STANDARD_RECORD_ATTRS)
                for key in extras:
                    value: Any = record.__dict__[key]
                    if not _is_scalar(value):
                        dropped += 1
                    elif len(fields) < MAX_LOG_HANDLER_FIELDS:
                        fields[key] = value
                    else:
                        dropped += 1
                if dropped:
                    self._counters["droppedFields"] += dropped
                if self._session.emit_log(category, level, message, fields):
                    self._counters["emitted"] += 1
                else:
                    self._counters["suppressed"] += 1
        except LifecycleError:
            with self._guard:
                self._counters["droppedClosed"] += 1
        except Exception:
            with self._guard:
                self._counters["droppedInvalid"] += 1

    def flush(self) -> None:
        pass

    def close(self) -> None:
        """Mark the handler closed; idempotent and lock-free.

        The base class ``close`` is deliberately not invoked: it deregisters
        through the stdlib's ambient module machinery, which this bridge
        never touches.
        """

        self._closed = True


__all__ = [
    "MAX_LOG_HANDLER_FIELDS",
    "MAX_LOG_HANDLER_PREFIXES",
    "AvuiLogHandler",
]
