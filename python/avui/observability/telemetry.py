"""Tag-scoped telemetry series (file 08 §9.6.3, AVUI-TAG-026/OBS-017).

One bounded engine per application attributes the four normative series —
``frame.paint_ms``, ``provider.errors``, ``invalidations``, and ``events`` —
to active telemetry queries by membership at emission time. Attribution is
evaluation of the compiled §9.2.2 predicate core against the live tag index
(AVUI-TAG-024: one engine, no private selector semantics); overlapping
queries each count independently because each series answers a separate
question. Cardinality is bounded: at most :data:`MAX_TELEMETRY_QUERIES` (32)
queries are active per application, each aggregated over the registry's
fixed windows with counters only — no per-event buffering. Deactivating a
query discards its series; ``close`` is idempotent and exhausts teardown.

The engine emits exclusively into the one closed OBS-002 metric registry
(the reserved ``avui.telemetry.*`` identities with the stable ``query``
dimension), so telemetry is queryable through the same metrics surface as
every other signal — no adapter-specific endpoint and no private metric
store. The activation-error history is bounded with visible overflow.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from avui.errors import ArgumentError, LifecycleError
from avui.observability.metrics import MetricRegistry
from avui.tags import TagIndex, compile_query
from avui.tags.predicate import CompileResult, Matcher, TaggableNode

MAX_TELEMETRY_QUERIES = 32
QUERY_IDENTITY_MAX_BYTES = 512
QUERY_ERROR_HISTORY_MAX = 64
TELEMETRY_SCHEMA = "avui.telemetry/v1"

FRAME_PAINT_MS_METRIC = "avui.telemetry.frame_paint_ms"
PROVIDER_ERRORS_METRIC = "avui.telemetry.provider_errors"
INVALIDATIONS_METRIC = "avui.telemetry.invalidations"
EVENTS_METRIC = "avui.telemetry.events"
TELEMETRY_METRICS: tuple[str, ...] = (
    FRAME_PAINT_MS_METRIC,
    PROVIDER_ERRORS_METRIC,
    INVALIDATIONS_METRIC,
    EVENTS_METRIC,
)

_QUERY_DIMENSION = "query"


@dataclass(frozen=True, slots=True)
class TelemetryQuery:
    """One active telemetry query with its stable compiled identity."""

    query_id: str
    text: str
    normalized_text: str

    def to_json(self) -> dict[str, object]:
        return {
            "queryId": self.query_id,
            "text": self.text,
            "normalizedText": self.normalized_text,
        }


@dataclass(frozen=True, slots=True)
class TelemetryQueryError:
    """One counted activation failure with its stable diagnostic code."""

    query_id: str
    text: str
    code: str
    message: str
    position: int | None
    hint: str

    def to_json(self) -> dict[str, object]:
        return {
            "queryId": self.query_id,
            "text": self.text,
            "code": self.code,
            "message": self.message,
            "position": self.position,
            "hint": self.hint,
        }


def _validate_query_identity(query_id: object) -> str:
    if not isinstance(query_id, str):
        raise ArgumentError(
            "telemetry query id must be a string",
            parameter="query_id",
            source="avui.observability.telemetry",
        )
    if not query_id:
        raise ArgumentError(
            "telemetry query id must be non-empty",
            parameter="query_id",
            source="avui.observability.telemetry",
        )
    if len(query_id.encode("utf-8")) > QUERY_IDENTITY_MAX_BYTES:
        raise ArgumentError(
            "telemetry query id exceeds the closed identity bound",
            parameter="query_id",
            source="avui.observability.telemetry",
            context={"maximum": QUERY_IDENTITY_MAX_BYTES},
        )
    return query_id


class TagTelemetryEngine:
    """Bounded tag-scoped telemetry attribution over one live tag index.

    The engine holds no per-event buffers: every emission folds into the
    fixed-window counter/histogram series of the injected metric registry,
    keyed by the stable ``query`` dimension value. Argument failures raise
    structured :class:`avui.errors.ArgumentError` records before any
    mutation; activation compile failures are recorded as bounded query
    errors and leave the engine state unchanged. Emissions after ``close``
    fail with the stable ``observability.closed`` lifecycle code.
    """

    __slots__ = (
        "_active",
        "_closed",
        "_error_overflow",
        "_errors",
        "_index",
        "_max_queries",
        "_metrics",
    )

    def __init__(
        self,
        index: TagIndex,
        metrics: MetricRegistry,
        *,
        max_queries: int = MAX_TELEMETRY_QUERIES,
    ) -> None:
        if not isinstance(index, TagIndex):
            raise ArgumentError(
                "tag telemetry requires a TagIndex",
                parameter="index",
                source="avui.observability.telemetry",
                context={"actual_type": type(index).__name__},
            )
        if not isinstance(metrics, MetricRegistry):
            raise ArgumentError(
                "tag telemetry requires the OBS-002 MetricRegistry",
                parameter="metrics",
                source="avui.observability.telemetry",
                context={"actual_type": type(metrics).__name__},
            )
        if isinstance(max_queries, bool) or not isinstance(max_queries, int):
            raise ArgumentError(
                "telemetry query ceiling must be an integer",
                parameter="max_queries",
                source="avui.observability.telemetry",
            )
        if not 1 <= max_queries <= MAX_TELEMETRY_QUERIES:
            raise ArgumentError(
                "telemetry query ceiling is outside the closed domain",
                parameter="max_queries",
                source="avui.observability.telemetry",
                context={"maximum": MAX_TELEMETRY_QUERIES},
            )
        self._index = index
        self._metrics = metrics
        self._max_queries = max_queries
        self._active: dict[str, tuple[str, Matcher]] = {}
        self._closed = False
        self._errors: list[TelemetryQueryError] = []
        self._error_overflow = 0

    @property
    def max_queries(self) -> int:
        return self._max_queries

    @property
    def active_queries(self) -> tuple[TelemetryQuery, ...]:
        """The active queries in activation order with stable identities."""

        self._guard("active_queries")
        return tuple(
            TelemetryQuery(
                query_id=query_id,
                text=text,
                normalized_text=matcher.normalized_text,
            )
            for query_id, (text, matcher) in self._active.items()
        )

    @property
    def errors(self) -> tuple[TelemetryQueryError, ...]:
        """The bounded activation-error history (oldest first)."""

        return tuple(self._errors)

    @property
    def error_overflow(self) -> int:
        """Counted activation errors beyond the bounded history."""
        return self._error_overflow

    def activate(self, query_id: str, text: str) -> bool:
        """Compile ``text`` through §9.2.2 and bind it as an active query.

        Returns True when the query became active. A compile failure records
        one bounded error and returns False; an already-active query id or
        the 33rd distinct query raises a structured failure before any
        state changes.
        """

        _validate_query_identity(query_id)
        if not isinstance(text, str):
            raise ArgumentError(
                "telemetry query text must be a string",
                parameter="text",
                source="avui.observability.telemetry",
            )
        self._guard("activate")
        if query_id in self._active:
            raise ArgumentError(
                "telemetry query id is already active",
                parameter="query_id",
                source="avui.observability.telemetry",
                context={"queryId": query_id[:64]},
            )
        if len(self._active) >= self._max_queries:
            raise ArgumentError(
                "telemetry query cardinality ceiling reached",
                parameter="query_id",
                source="avui.observability.telemetry",
                context={"maximum": self._max_queries},
            )
        result = compile_query(text, self._index.types)
        if not result.ok:
            self._record_error(query_id, text, result)
            return False
        assert result.matcher is not None
        self._active[query_id] = (text, result.matcher)
        return True

    def deactivate(self, query_id: str) -> bool:
        """Remove one active query and discard its series identity."""

        _validate_query_identity(query_id)
        self._guard("deactivate")
        return self._active.pop(query_id, None) is not None

    def emit_frame_paint_ms(self, duration_ms: int, subject: TaggableNode) -> None:
        """Attribute one per-widget paint duration to every matching query."""

        self._emit_histogram(FRAME_PAINT_MS_METRIC, duration_ms, subject)

    def emit_provider_error(self, subject: TaggableNode) -> None:
        """Attribute one provider error to every matching query."""

        self._emit_counter(PROVIDER_ERRORS_METRIC, 1, subject)

    def emit_invalidation(self, subject: TaggableNode) -> None:
        """Attribute one invalidation to every matching query."""

        self._emit_counter(INVALIDATIONS_METRIC, 1, subject)

    def emit_event(self, subject: TaggableNode, count: int = 1) -> None:
        """Attribute ``count`` events to every matching query."""

        self._emit_counter(EVENTS_METRIC, count, subject)

    def snapshot(self) -> dict[str, object]:
        """Return the canonical telemetry query snapshot document.

        Readable after close (the closed engine reports an empty query set),
        so the control plane's read path never needs a privileged channel.
        """

        entries = self._metrics.snapshot().get("entries", {})
        if not isinstance(entries, dict):  # pragma: no cover - closed shape
            entries = {}
        metrics: dict[str, object] = {}
        for name in TELEMETRY_METRICS:
            entry = entries.get(name, {})
            if not isinstance(entry, dict):  # pragma: no cover - closed shape
                entry = {}
            metrics[name] = {
                "kind": entry.get("kind"),
                "series": list(entry.get("series", [])),
            }
        return {
            "schema": TELEMETRY_SCHEMA,
            "closed": self._closed,
            "activeQueries": [
                TelemetryQuery(
                    query_id=query_id,
                    text=text,
                    normalized_text=matcher.normalized_text,
                ).to_json()
                for query_id, (text, matcher) in self._active.items()
            ],
            "maxQueries": self._max_queries,
            "errors": [error.to_json() for error in self._errors],
            "errorsOverflow": self._error_overflow,
            "metrics": metrics,
        }

    def serialize(self) -> str:
        """Return the deterministic canonical JSON of :meth:`snapshot`."""

        return json.dumps(
            self.snapshot(),
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )

    def close(self) -> None:
        """Discard every series; idempotent."""

        if self._closed:
            return
        self._closed = True
        self._active = {}

    # --- internal -----------------------------------------------------

    def _validate_subject(self, subject: object) -> None:
        if not isinstance(subject, TaggableNode):
            raise ArgumentError(
                "telemetry subject must be a TaggableNode",
                parameter="subject",
                source="avui.observability.telemetry",
                context={"actual_type": type(subject).__name__},
            )

    def _guard(self, operation: str) -> None:
        if self._closed:
            raise LifecycleError(
                "tag telemetry engine is closed",
                code="observability.closed",
                context={"operation": operation},
                remediation="Create a new telemetry engine for further series.",
            )

    def _record_error(
        self, query_id: str, text: str, result: CompileResult
    ) -> None:
        diagnostic = next(
            (item for item in result.diagnostics if item.severity.value == "error"),
            None,
        )
        if len(self._errors) >= QUERY_ERROR_HISTORY_MAX:
            self._error_overflow += 1
            return
        self._errors.append(
            TelemetryQueryError(
                query_id=query_id[:64],
                text=text[:QUERY_IDENTITY_MAX_BYTES],
                code=diagnostic.code if diagnostic is not None else "tags.query",
                message=(
                    diagnostic.message
                    if diagnostic is not None
                    else "query failed to compile"
                ),
                position=diagnostic.position if diagnostic is not None else None,
                hint=diagnostic.hint if diagnostic is not None else "",
            )
        )

    def _emit_counter(
        self, metric: str, value: int, subject: TaggableNode
    ) -> None:
        self._guard("emit")
        self._validate_subject(subject)
        if not self._index.is_mounted(subject):
            return
        for query_id, (_text, matcher) in tuple(self._active.items()):
            if matcher.matches(subject):
                self._metrics.record_counter(
                    metric, value, {_QUERY_DIMENSION: query_id}
                )

    def _emit_histogram(
        self, metric: str, value: int, subject: TaggableNode
    ) -> None:
        self._guard("emit")
        self._validate_subject(subject)
        if not self._index.is_mounted(subject):
            return
        for query_id, (_text, matcher) in tuple(self._active.items()):
            if matcher.matches(subject):
                self._metrics.record_histogram(
                    metric, value, {_QUERY_DIMENSION: query_id}
                )


__all__ = [
    "EVENTS_METRIC",
    "FRAME_PAINT_MS_METRIC",
    "INVALIDATIONS_METRIC",
    "MAX_TELEMETRY_QUERIES",
    "PROVIDER_ERRORS_METRIC",
    "QUERY_ERROR_HISTORY_MAX",
    "QUERY_IDENTITY_MAX_BYTES",
    "TELEMETRY_METRICS",
    "TELEMETRY_SCHEMA",
    "TagTelemetryEngine",
    "TelemetryQuery",
    "TelemetryQueryError",
]
