"""The one observability session facade (Table 14.20; AVUI-OBS-001..004).

Signals originate in the runtime, flow into this bounded session, and are
projected onto neutral snapshot/query APIs and injected sinks. The session:

* owns the closed log category/level/sampling configuration with one bounded
  ring per category (default 4,096 entries) and visible eviction, sampling,
  and suppression accounting;
* delegates metric collection to the closed :class:`MetricRegistry`
  (disableable with a zero-retention disabled path);
* carries correlation/trace identity through the closed pipeline-stage chain
  with a bounded trace buffer;
* retains frame stats over a bounded sliding window;
* performs thread-safe ingestion with writer-owned publication to injected
  sinks, contained sink failures, and an idempotent close that releases sink
  owners;
* never installs an ambient global logger and never writes stdout/stderr.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from threading import Lock
from typing import Callable, Mapping, Protocol

from avui.data.redaction import Redactor
from avui.errors import ArgumentError, LifecycleError
from avui.runtime.clock import Clock, SystemClock

from ._fields import JsonScalar
from .frame_stats import (
    DEFAULT_FRAME_WINDOW_CAPACITY,
    MAX_FRAME_WINDOW_CAPACITY,
    FrameStatsWindow,
)
from .logs import (
    DEFAULT_LOG_LEVEL,
    DEFAULT_LOG_RING_CAPACITY,
    LOG_CATEGORIES,
    MAX_LOG_RING_CAPACITY,
    LogCategory,
    LogLevel,
    LogRecord,
    LogRing,
    build_log_record,
    validate_log_level,
)
from .metrics import (
    DEFAULT_METRIC_WINDOW_MS,
    MAX_DIMENSION_VALUES,
    MIN_METRIC_WINDOW_MS,
    METRIC_DESCRIPTORS,
    MetricRegistry,
)
from .traces import (
    DEFAULT_TRACE_BUFFER_CAPACITY,
    DEFAULT_TRACE_SAMPLE_RATE,
    MAX_SAMPLE_RATE,
    MAX_TRACE_BUFFER_CAPACITY,
    TraceBuffer,
    TraceContext,
    TraceStage,
    make_sequenced_trace_id_source,
    prepare_trace_id,
)

OBSERVABILITY_SCHEMA = "avui.observability/v1"


@dataclass(frozen=True)
class ObservabilityConfig:
    """Validated, closed configuration for one observability session."""

    log_ring_capacity: int = DEFAULT_LOG_RING_CAPACITY
    log_default_level: LogLevel = DEFAULT_LOG_LEVEL
    log_levels: Mapping[LogCategory, LogLevel] = field(default_factory=dict)
    log_sampling: Mapping[LogCategory, int] = field(default_factory=dict)
    trace_buffer_capacity: int = DEFAULT_TRACE_BUFFER_CAPACITY
    trace_sample_rate: int = DEFAULT_TRACE_SAMPLE_RATE
    frame_window_capacity: int = DEFAULT_FRAME_WINDOW_CAPACITY
    metrics_enabled: bool = True
    metric_window_ms: int = DEFAULT_METRIC_WINDOW_MS
    metric_dimension_values_max: int = MAX_DIMENSION_VALUES

    def __post_init__(self) -> None:
        if (
            isinstance(self.log_ring_capacity, bool)
            or not isinstance(self.log_ring_capacity, int)
            or not 1 <= self.log_ring_capacity <= MAX_LOG_RING_CAPACITY
        ):
            raise ArgumentError(
                "log ring capacity is outside the closed domain",
                parameter="log_ring_capacity",
                source="avui.observability",
                context={"maximum": MAX_LOG_RING_CAPACITY},
            )
        validate_log_level(self.log_default_level, parameter="log_default_level")
        if not isinstance(self.log_levels, Mapping):
            raise ArgumentError(
                "log levels must be a mapping of LogCategory to LogLevel",
                parameter="log_levels",
                source="avui.observability",
            )
        for category, level in self.log_levels.items():
            if not isinstance(category, LogCategory):
                raise ArgumentError(
                    "log level keys must be LogCategory values",
                    parameter="log_levels",
                    source="avui.observability",
                )
            validate_log_level(level, parameter="log_levels")
        if not isinstance(self.log_sampling, Mapping):
            raise ArgumentError(
                "log sampling must be a mapping of LogCategory to rates",
                parameter="log_sampling",
                source="avui.observability",
            )
        for category, rate in self.log_sampling.items():
            if not isinstance(category, LogCategory):
                raise ArgumentError(
                    "log sampling keys must be LogCategory values",
                    parameter="log_sampling",
                    source="avui.observability",
                )
            if isinstance(rate, bool) or not isinstance(rate, int):
                raise ArgumentError(
                    "log sampling rates must be integers",
                    parameter="log_sampling",
                    source="avui.observability",
                )
            if not 1 <= rate <= MAX_SAMPLE_RATE:
                raise ArgumentError(
                    "log sampling rates are outside the closed domain",
                    parameter="log_sampling",
                    source="avui.observability",
                )
        if (
            isinstance(self.trace_buffer_capacity, bool)
            or not isinstance(self.trace_buffer_capacity, int)
            or not 1 <= self.trace_buffer_capacity <= MAX_TRACE_BUFFER_CAPACITY
        ):
            raise ArgumentError(
                "trace buffer capacity is outside the closed domain",
                parameter="trace_buffer_capacity",
                source="avui.observability",
                context={"maximum": MAX_TRACE_BUFFER_CAPACITY},
            )
        if (
            isinstance(self.trace_sample_rate, bool)
            or not isinstance(self.trace_sample_rate, int)
            or not 1 <= self.trace_sample_rate <= MAX_SAMPLE_RATE
        ):
            raise ArgumentError(
                "trace sample rate is outside the closed domain",
                parameter="trace_sample_rate",
                source="avui.observability",
            )
        if (
            isinstance(self.frame_window_capacity, bool)
            or not isinstance(self.frame_window_capacity, int)
            or not 1 <= self.frame_window_capacity <= MAX_FRAME_WINDOW_CAPACITY
        ):
            raise ArgumentError(
                "frame window capacity is outside the closed domain",
                parameter="frame_window_capacity",
                source="avui.observability",
                context={"maximum": MAX_FRAME_WINDOW_CAPACITY},
            )
        if not isinstance(self.metrics_enabled, bool):
            raise ArgumentError(
                "metrics_enabled must be a bool",
                parameter="metrics_enabled",
                source="avui.observability",
            )
        if (
            isinstance(self.metric_window_ms, bool)
            or not isinstance(self.metric_window_ms, int)
            or not MIN_METRIC_WINDOW_MS <= self.metric_window_ms <= 3_600_000
        ):
            raise ArgumentError(
                "metric window is outside the closed domain",
                parameter="metric_window_ms",
                source="avui.observability",
            )
        if (
            isinstance(self.metric_dimension_values_max, bool)
            or not isinstance(self.metric_dimension_values_max, int)
            or self.metric_dimension_values_max < 1
        ):
            raise ArgumentError(
                "metric dimension cap must be a positive integer",
                parameter="metric_dimension_values_max",
                source="avui.observability",
            )

    def level_for(self, category: LogCategory) -> LogLevel:
        return self.log_levels.get(category, self.log_default_level)

    def sample_rate_for(self, category: LogCategory) -> int:
        return self.log_sampling.get(category, 1)

    def with_log_sampling(
        self, category: LogCategory, rate: int
    ) -> "ObservabilityConfig":
        """Return the configuration with one category's sampling rate replaced."""

        _validate_sampling_rate(category, rate)
        sampling = dict(self.log_sampling)
        sampling[category] = rate
        return replace(self, log_sampling=sampling)


def _validate_sampling_rate(category: object, rate: object) -> None:
    if not isinstance(category, LogCategory):
        raise ArgumentError(
            "log sampling categories must be LogCategory values",
            parameter="category",
            source="avui.observability",
        )
    if isinstance(rate, bool) or not isinstance(rate, int) or not 1 <= rate <= MAX_SAMPLE_RATE:
        raise ArgumentError(
            "log sampling rates are outside the closed domain",
            parameter="rate",
            source="avui.observability",
        )


class LogSink(Protocol):
    def __call__(self, record: LogRecord) -> None: ...


class ObservabilitySession:
    """One bounded observability pipeline; ingestion is thread-safe.

    The clock and every sink are injected — there is no ambient global
    logger and no stdout/stderr default target. ``publish`` is writer-owned:
    only the application writer drains retained records into sinks, and a
    failing sink is contained as a counted stable failure that retains no
    exception text. ``close`` is idempotent and releases sink owners.
    """

    __slots__ = (
        "_closed",
        "_clock",
        "_config",
        "_evicted",
        "_frame_stats",
        "_lock",
        "_publish_cursors",
        "_rings",
        "_redactor",
        "_sink_failures",
        "_sinks",
        "_suppressed",
        "_sampled_out",
        "_trace_buffer",
        "_trace_id_source",
        "_trace_sampled_out",
        "_traces_evicted",
        "metrics",
    )

    def __init__(
        self,
        config: ObservabilityConfig | None = None,
        *,
        clock: Clock | None = None,
        sinks: tuple[Callable[[LogRecord], None], ...] = (),
        redactor: Redactor | None = None,
        trace_id_source: Callable[[], str] | None = None,
    ) -> None:
        if config is not None and not isinstance(config, ObservabilityConfig):
            raise ArgumentError(
                "observability config must be an ObservabilityConfig",
                parameter="config",
                source="avui.observability",
            )
        self._config = config or ObservabilityConfig()
        self._clock = clock or SystemClock()
        self._redactor = redactor or Redactor()
        self._closed = False
        self._lock = Lock()
        self._sinks: tuple[Callable[[LogRecord], None], ...] = tuple(sinks)
        for sink in self._sinks:
            if not callable(sink):
                raise ArgumentError(
                    "observability sinks must be callables",
                    parameter="sinks",
                    source="avui.observability",
                )
        self._rings: dict[LogCategory, LogRing] = {
            category: LogRing(self._config.log_ring_capacity)
            for category in LOG_CATEGORIES
        }
        self._suppressed: dict[LogCategory, int] = {category: 0 for category in LOG_CATEGORIES}
        self._evicted: dict[LogCategory, int] = {category: 0 for category in LOG_CATEGORIES}
        self._sampled_out: dict[LogCategory, int] = {category: 0 for category in LOG_CATEGORIES}
        self._publish_cursors: dict[LogCategory, int] = {
            category: 0 for category in LOG_CATEGORIES
        }
        self._sink_failures = 0
        self._trace_buffer = TraceBuffer(
            self._config.trace_buffer_capacity,
            sample_rate=self._config.trace_sample_rate,
            redactor=self._redactor,
        )
        self._trace_id_source = trace_id_source or make_sequenced_trace_id_source()
        self._traces_evicted = 0
        self._trace_sampled_out = 0
        self._frame_stats = FrameStatsWindow(self._config.frame_window_capacity)
        self.metrics = MetricRegistry(
            self._clock,
            enabled=self._config.metrics_enabled,
            window_ms=self._config.metric_window_ms,
            dimension_values_max=self._config.metric_dimension_values_max,
        )

    # --- ingestion (thread-safe) -------------------------------------

    def emit_log(
        self,
        category: LogCategory,
        level: LogLevel,
        message: str,
        fields: Mapping[str, JsonScalar] | None = None,
    ) -> bool:
        """Emit one structured log record; return True when retained.

        Records below the category level are suppressed; records sampled out
        by the category rate are accounted but not retained. Closed after
        close with a structured lifecycle failure.
        """

        if not isinstance(category, LogCategory):
            raise ArgumentError(
                "log category must be a LogCategory",
                parameter="category",
                source="avui.observability",
            )
        validate_log_level(level)
        with self._lock:
            if self._closed:
                raise LifecycleError(
                    "observability session is closed",
                    code="observability.closed",
                    context={"operation": "emit_log"},
                    remediation="Create a new observability session for further signals.",
                )
            configured = self._config.level_for(category)
            if level.rank < configured.rank:
                self._suppressed[category] += 1
                return False
            sequence = self._rings[category].next_sequence()
            rate = self._config.sample_rate_for(category)
            if rate > 1 and sequence % rate != 1:
                self._sampled_out[category] += 1
                return False
            record = build_log_record(
                category,
                level,
                self._clock.now_ms,
                sequence,
                message,
                dict(fields) if fields is not None else None,
                self._redactor,
            )
            self._evicted[category] += self._rings[category].append(record)
            return True

    def begin_trace(
        self, trace_id: str | None = None
    ) -> TraceContext:
        """Start a correlation chain with a validated or generated trace ID."""

        with self._lock:
            if self._closed:
                raise LifecycleError(
                    "observability session is closed",
                    code="observability.closed",
                    context={"operation": "begin_trace"},
                    remediation="Create a new observability session for further signals.",
                )
        if trace_id is None:
            trace_id = self._trace_id_source()
        return TraceContext(prepare_trace_id(trace_id), None)

    def trace_stage(
        self,
        context: TraceContext,
        stage: TraceStage,
        fields: Mapping[str, JsonScalar] | None = None,
    ) -> TraceContext:
        """Record one pipeline stage for ``context`` and advance it."""

        with self._lock:
            if self._closed:
                raise LifecycleError(
                    "observability session is closed",
                    code="observability.closed",
                    context={"operation": "trace_stage"},
                    remediation="Create a new observability session for further signals.",
                )
        advanced = context.advance(stage)
        retained, evicted = self._trace_buffer.record(
            advanced, self._clock.now_ms, fields
        )
        if evicted:
            self._traces_evicted += evicted
        if not retained:
            self._trace_sampled_out += 1
        return advanced

    def end_trace(self, context: TraceContext) -> TraceContext:
        """End a trace; the terminal context carries the final stage."""

        if not isinstance(context, TraceContext):
            raise ArgumentError(
                "trace end requires a TraceContext",
                parameter="context",
                source="avui.observability",
            )
        return context

    def record_counter(
        self,
        metric: str,
        value: int,
        dimensions: Mapping[str, str] | None = None,
    ) -> None:
        self._guard_metric(metric)
        with self._lock:
            self.metrics.record_counter(metric, value, dimensions)

    def record_gauge(
        self,
        metric: str,
        value: int,
        dimensions: Mapping[str, str] | None = None,
    ) -> None:
        self._guard_metric(metric)
        with self._lock:
            self.metrics.record_gauge(metric, value, dimensions)

    def record_histogram(
        self,
        metric: str,
        value: int,
        dimensions: Mapping[str, str] | None = None,
    ) -> None:
        self._guard_metric(metric)
        with self._lock:
            self.metrics.record_histogram(metric, value, dimensions)

    def record_frame(
        self,
        *,
        durations: Mapping[str, int] | None = None,
        changed_cells: int = 0,
        damage_regions: int = 0,
        full_frame: bool = False,
    ) -> None:
        with self._lock:
            if self._closed:
                raise LifecycleError(
                    "observability session is closed",
                    code="observability.closed",
                    context={"operation": "record_frame"},
                    remediation="Create a new observability session for further signals.",
                )
        self._frame_stats.record(
            timestamp_ms=self._clock.now_ms,
            durations=durations,
            changed_cells=changed_cells,
            damage_regions=damage_regions,
            full_frame=full_frame,
        )

    # --- writer-owned publication and queries ------------------------

    def configure_sampling(self, category: LogCategory, rate: int) -> None:
        """Replace one category's deterministic sampling rate.

        Reconfiguration is validated with the closed rate domain and takes
        effect for later emissions without disturbing retained records.
        """

        _validate_sampling_rate(category, rate)
        with self._lock:
            if self._closed:
                raise LifecycleError(
                    "observability session is closed",
                    code="observability.closed",
                    context={"operation": "configure_sampling"},
                    remediation="Create a new observability session for further signals.",
                )
            self._config = self._config.with_log_sampling(category, rate)

    def publish(self) -> int:
        """Drain newly retained log records to the injected sinks.

        Returns the number of successful sink deliveries. A failing sink is
        contained as one counted failure; its exception text is never
        retained and process-fatal exceptions still propagate.
        """

        with self._lock:
            if self._closed:
                return 0
            pending: list[LogRecord] = []
            for category in LOG_CATEGORIES:
                cursor = self._publish_cursors[category]
                for entry in self._rings[category].entries():
                    if entry.sequence > cursor:
                        pending.append(entry)
                        self._publish_cursors[category] = entry.sequence
        delivered = 0
        for record in pending:
            for sink in self._sinks:
                try:
                    sink(record)
                except Exception:
                    self._sink_failures += 1
                else:
                    delivered += 1
        return delivered

    def snapshot(self) -> dict[str, object]:
        """Return the canonical schema-versioned observability snapshot."""

        with self._lock:
            closed = self._closed
        now = self._clock.now_ms
        categories: dict[str, list[dict[str, object]]] = {}
        evicted: dict[str, int] = {}
        sampled_out: dict[str, int] = {}
        suppressed: dict[str, int] = {}
        for category in LOG_CATEGORIES:
            records = self._rings[category].entries()
            categories[category.value] = [_log_document(record) for record in records]
            if self._evicted[category]:
                evicted[category.value] = self._evicted[category]
            if self._sampled_out[category]:
                sampled_out[category.value] = self._sampled_out[category]
            if self._suppressed[category]:
                suppressed[category.value] = self._suppressed[category]
        config = self._config
        levels = {
            category.value: config.level_for(category).value
            for category in LOG_CATEGORIES
        }
        sampling = {
            category.value: rate
            for category, rate in sorted(
                config.log_sampling.items(), key=lambda item: item[0].value
            )
        }
        document: dict[str, object] = {
            "schema": OBSERVABILITY_SCHEMA,
            "kind": "session",
            "clockMs": now,
            "closed": closed,
            "config": {
                "frameWindowCapacity": config.frame_window_capacity,
                "logDefaultLevel": config.log_default_level.value,
                "logLevels": levels,
                "logRingCapacity": config.log_ring_capacity,
                "logSampling": sampling,
                "metricDimensionValuesMax": config.metric_dimension_values_max,
                "metricWindowMs": config.metric_window_ms,
                "metricsEnabled": config.metrics_enabled,
                "traceBufferCapacity": config.trace_buffer_capacity,
                "traceSampleRate": config.trace_sample_rate,
            },
            "logs": {
                "categories": categories,
                "evicted": evicted,
                "sampledOut": sampled_out,
                "levelSuppressed": suppressed,
            },
            "metrics": self.metrics.snapshot(),
            "traces": self.trace_snapshot(),
            "frameStats": self._frame_stats.snapshot(),
            "counters": {"sinkFailures": self._sink_failures},
        }
        return document

    def serialize(self) -> str:
        """Return the deterministic canonical JSON of :meth:`snapshot`."""

        return json.dumps(
            self.snapshot(),
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )

    def frame_stats_snapshot(self) -> dict[str, object]:
        return self._frame_stats.snapshot()

    def trace_snapshot(self) -> dict[str, object]:
        entries = self._trace_buffer.entries()
        document: dict[str, object] = {
            "capacity": self._trace_buffer.capacity,
            "sampleRate": self._trace_buffer.sample_rate,
            "entries": [
                {
                    "traceId": entry.trace_id,
                    "stage": entry.stage.value,
                    "timestampMs": entry.timestamp_ms,
                    "sequence": entry.sequence,
                    "fields": dict(entry.fields),
                }
                for entry in entries
            ],
            "evicted": self._traces_evicted,
            "sampledOut": self._trace_sampled_out,
        }
        return document

    def close(self) -> None:
        """Close the session idempotently; release sink owners."""

        with self._lock:
            if self._closed:
                return
            self._closed = True
        for sink in self._sinks:
            closer = getattr(sink, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:
                    self._sink_failures += 1

    # --- internal -----------------------------------------------------

    def _guard_metric(self, metric: str) -> None:
        if not isinstance(metric, str) or metric not in METRIC_DESCRIPTORS:
            raise ArgumentError(
                "metric name must be a catalog identity",
                parameter="metric",
                source="avui.observability",
            )
        with self._lock:
            if self._closed:
                raise LifecycleError(
                    "observability session is closed",
                    code="observability.closed",
                    context={"operation": "record_metric"},
                    remediation="Create a new observability session for further signals.",
                )


def _log_document(record: LogRecord) -> dict[str, object]:
    document: dict[str, object] = {
        "category": record.category.value,
        "level": record.level.value,
        "timestampMs": record.timestamp_ms,
        "sequence": record.sequence,
        "message": record.message,
        "fields": record.fields,
    }
    if record.fields_overflow:
        document["fieldsOverflow"] = record.fields_overflow
    return document


