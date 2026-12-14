"""Cross-runtime observability signal core (Table 14.20; AVUI-OBS-001..004).

One bounded pipeline carries structured logs, the closed Table 14.20 metric
identities, correlation/trace identity, and frame stats from runtime signals
to neutral snapshot/query APIs and injected sinks. Every buffer is bounded
with visible overflow; collection is disableable with a zero-retention
disabled path; the clock and sinks are injected; no ambient global logger is
installed and no signal ever writes stdout/stderr.

This module is the single observability substrate of the framework:
runtime diagnostics (file 03), provider/model telemetry, and tag-scoped
telemetry series emit into these canonical structures rather than private
ones.
"""

from __future__ import annotations

from . import frame_stats, logs, metrics, model_metrics, overlay, overlay_render, telemetry, traces
from ._fields import JsonScalar, sanitize_single_line, truncate_utf8
from .frame_stats import (
    DEFAULT_FRAME_WINDOW_CAPACITY,
    FRAME_STAGES,
    FrameRecord,
    FrameStatsWindow,
)
from .logging_bridge import (
    MAX_LOG_HANDLER_FIELDS,
    MAX_LOG_HANDLER_PREFIXES,
    AvuiLogHandler,
)
from .overlay import (
    DEFAULT_REPAINT_WINDOW_CAPACITY,
    HEAT_LEVEL_MAX,
    MAX_ANOMALY_REPORTS_PER_FRAME,
    MAX_NODES_PER_FRAME,
    MAX_OVERLAY_LABEL_BYTES,
    MAX_REPAINT_WINDOW_CAPACITY,
    OverlayFocusEntry,
    OverlayFrame,
    OverlayHitTarget,
    OverlayKind,
    OverlayNodeIdentity,
    OverlayRegion,
    OverlayRepaintWindow,
    OverlayWidthAnomaly,
    collect_clip_rectangles,
    collect_damaged_regions,
    collect_focusability,
    collect_hit_targets,
    collect_layout_boxes,
    collect_width_anomalies,
    collect_z_order,
    overlay_frame_serialize,
    overlay_frame_to_json,
    overlay_repaint_window_to_json,
)
from .overlay_render import (
    OverlayConfig,
    OverlayPresentation,
    apply_overlays,
    overlay_presentation_for,
)
from .logs import (
    DEFAULT_LOG_LEVEL,
    DEFAULT_LOG_RING_CAPACITY,
    LOG_CATEGORIES,
    LOG_FIELD_COUNT_MAX,
    LOG_FIELD_KEY_MAX_BYTES,
    LOG_FIELD_VALUE_MAX_BYTES,
    LOG_MESSAGE_MAX_BYTES,
    MAX_LOG_RING_CAPACITY,
    SAMPLING_CATEGORIES,
    LogCategory,
    LogLevel,
    LogRecord,
    LogRing,
)
from .metrics import (
    BUCKET_PROFILES,
    CLOSED_DIMENSION_VALUES,
    COUNTER_MAX,
    DEFAULT_METRIC_WINDOW_MS,
    DIMENSION_OVERFLOW,
    METRIC_CATALOG,
    METRIC_DESCRIPTORS,
    MetricDescriptor,
    MetricKind,
    MetricRegistry,
)
from .model_metrics import ModelMetricsAdapter
from .session import (
    OBSERVABILITY_SCHEMA,
    LogSink,
    ObservabilityConfig,
    ObservabilitySession,
)
from .telemetry import (
    MAX_TELEMETRY_QUERIES,
    TELEMETRY_METRICS,
    TELEMETRY_SCHEMA,
    TagTelemetryEngine,
    TelemetryQuery,
    TelemetryQueryError,
)
from .traces import (
    DEFAULT_TRACE_BUFFER_CAPACITY,
    DEFAULT_TRACE_SAMPLE_RATE,
    TRACE_ID_MAX_BYTES,
    TraceBuffer,
    TraceContext,
    TraceEntry,
    TraceStage,
    make_sequenced_trace_id_source,
    prepare_trace_id,
)

__all__ = [
    "BUCKET_PROFILES",
    "CLOSED_DIMENSION_VALUES",
    "COUNTER_MAX",
    "DEFAULT_FRAME_WINDOW_CAPACITY",
    "DEFAULT_LOG_LEVEL",
    "DEFAULT_LOG_RING_CAPACITY",
    "DEFAULT_METRIC_WINDOW_MS",
    "DEFAULT_REPAINT_WINDOW_CAPACITY",
    "DEFAULT_TRACE_BUFFER_CAPACITY",
    "DEFAULT_TRACE_SAMPLE_RATE",
    "DIMENSION_OVERFLOW",
    "FRAME_STAGES",
    "HEAT_LEVEL_MAX",
    "LOG_CATEGORIES",
    "LOG_FIELD_COUNT_MAX",
    "LOG_FIELD_KEY_MAX_BYTES",
    "LOG_FIELD_VALUE_MAX_BYTES",
    "LOG_MESSAGE_MAX_BYTES",
    "MAX_ANOMALY_REPORTS_PER_FRAME",
    "MAX_LOG_HANDLER_FIELDS",
    "MAX_LOG_HANDLER_PREFIXES",
    "MAX_LOG_RING_CAPACITY",
    "MAX_NODES_PER_FRAME",
    "MAX_OVERLAY_LABEL_BYTES",
    "MAX_REPAINT_WINDOW_CAPACITY",
    "MAX_TELEMETRY_QUERIES",
    "METRIC_CATALOG",
    "METRIC_DESCRIPTORS",
    "OBSERVABILITY_SCHEMA",
    "SAMPLING_CATEGORIES",
    "TELEMETRY_METRICS",
    "TELEMETRY_SCHEMA",
    "TRACE_ID_MAX_BYTES",
    "AvuiLogHandler",
    "JsonScalar",
    "LogCategory",
    "LogLevel",
    "LogRecord",
    "LogRing",
    "LogSink",
    "MetricDescriptor",
    "MetricKind",
    "MetricRegistry",
    "ModelMetricsAdapter",
    "ObservabilityConfig",
    "ObservabilitySession",
    "FrameRecord",
    "FrameStatsWindow",
    "OverlayConfig",
    "OverlayFocusEntry",
    "OverlayFrame",
    "OverlayHitTarget",
    "OverlayKind",
    "OverlayNodeIdentity",
    "OverlayPresentation",
    "OverlayRegion",
    "OverlayRepaintWindow",
    "OverlayWidthAnomaly",
    "TagTelemetryEngine",
    "TelemetryQuery",
    "TelemetryQueryError",
    "TraceBuffer",
    "TraceContext",
    "TraceEntry",
    "TraceStage",
    "apply_overlays",
    "collect_clip_rectangles",
    "collect_damaged_regions",
    "collect_focusability",
    "collect_hit_targets",
    "collect_layout_boxes",
    "collect_width_anomalies",
    "collect_z_order",
    "frame_stats",
    "logs",
    "make_sequenced_trace_id_source",
    "metrics",
    "model_metrics",
    "overlay",
    "overlay_frame_serialize",
    "overlay_frame_to_json",
    "overlay_presentation_for",
    "overlay_render",
    "overlay_repaint_window_to_json",
    "prepare_trace_id",
    "sanitize_single_line",
    "telemetry",
    "truncate_utf8",
    "traces",
]