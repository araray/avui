"""The metrics signal of Table 14.20 (AVUI-OBS-002).

One closed registry owns every canonical metric identity of Table 14.20 —
queue, events, frames, invalidations, providers, commands, tasks, widgets,
configuration reloads, and the reserved tag-telemetry series — with closed
kinds (counter/gauge/histogram), closed dimension sets, fixed histogram
bucket profiles, and fixed aggregation windows. Collection is disableable:
a disabled registry performs no retained allocation after construction and
its emissions are pure no-ops.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import Mapping, Protocol

from avui.errors import ArgumentError

COUNTER_MAX = 2**64 - 1
DEFAULT_METRIC_WINDOW_MS = 60_000
MIN_METRIC_WINDOW_MS = 1_000
MAX_METRIC_WINDOW_MS = 3_600_000
MAX_DIMENSION_VALUES = 64
DIMENSION_VALUE_MAX_BYTES = 64
DIMENSION_OVERFLOW = "*"

DURATION_BUCKETS: tuple[int, ...] = (
    0, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000,
)
COUNT_BUCKETS: tuple[int, ...] = (0, 1, 10, 100, 1000, 10000, 100000)


class MetricKind(str, enum.Enum):
    COUNTER = "counter"
    GAUGE = "gauge"
    HISTOGRAM = "histogram"


@dataclass(frozen=True)
class MetricDescriptor:
    """One closed Table 14.20 metric identity."""

    name: str
    kind: MetricKind
    dimensions: tuple[str, ...] = ()
    profile: str | None = None


def _metric(
    name: str, kind: MetricKind, dimensions: tuple[str, ...] = (),
    profile: str | None = None,
) -> MetricDescriptor:
    return MetricDescriptor(name=name, kind=kind, dimensions=dimensions, profile=profile)


_LANE_DIM = ("lane",)
_MODEL_DIM = ("model",)
METRIC_CATALOG: tuple[MetricDescriptor, ...] = (
    _metric("avui.queue.depth", MetricKind.GAUGE, _LANE_DIM),
    _metric("avui.queue.max", MetricKind.GAUGE, _LANE_DIM),
    _metric("avui.queue.accepted", MetricKind.COUNTER, _LANE_DIM),
    _metric("avui.queue.coalesced", MetricKind.COUNTER, _LANE_DIM),
    _metric("avui.queue.dropped", MetricKind.COUNTER, _LANE_DIM),
    _metric("avui.queue.missed", MetricKind.COUNTER, _LANE_DIM),
    _metric("avui.queue.overflow_collapsed", MetricKind.COUNTER, _LANE_DIM),
    _metric("avui.events.count", MetricKind.COUNTER, ("event",)),
    _metric("avui.frames.count", MetricKind.COUNTER),
    _metric("avui.frames.full_frame", MetricKind.COUNTER),
    _metric("avui.frames.duration", MetricKind.HISTOGRAM, (), "duration_ms"),
    _metric("avui.frames.stage.style", MetricKind.HISTOGRAM, (), "duration_ms"),
    _metric("avui.frames.stage.layout", MetricKind.HISTOGRAM, (), "duration_ms"),
    _metric("avui.frames.stage.paint", MetricKind.HISTOGRAM, (), "duration_ms"),
    _metric("avui.frames.stage.diff", MetricKind.HISTOGRAM, (), "duration_ms"),
    _metric("avui.frames.stage.commit", MetricKind.HISTOGRAM, (), "duration_ms"),
    _metric("avui.frames.changed_cells", MetricKind.HISTOGRAM, (), "count"),
    _metric("avui.frames.damage_regions", MetricKind.HISTOGRAM, (), "count"),
    _metric(
        "avui.invalidation.count",
        MetricKind.COUNTER,
        ("class", "source"),
    ),
    _metric("avui.provider.latency", MetricKind.HISTOGRAM, ("provider",), "duration_ms"),
    _metric("avui.provider.errors", MetricKind.COUNTER, ("provider",)),
    _metric("avui.provider.stale_ms", MetricKind.GAUGE, ("provider",)),
    _metric("avui.provider.retries", MetricKind.COUNTER, ("provider",)),
    _metric("avui.command.count", MetricKind.COUNTER, ("command",)),
    _metric("avui.command.duration", MetricKind.HISTOGRAM, ("command",), "duration_ms"),
    _metric("avui.command.failures", MetricKind.COUNTER, ("command",)),
    _metric("avui.tasks.count", MetricKind.GAUGE),
    _metric("avui.tasks.cancellation_ms", MetricKind.HISTOGRAM, (), "duration_ms"),
    _metric("avui.widgets.count", MetricKind.GAUGE),
    _metric("avui.widgets.mounted_depth", MetricKind.GAUGE),
    _metric("avui.widgets.virtualized_items", MetricKind.GAUGE),
    _metric(
        "avui.config.reload.count",
        MetricKind.COUNTER,
        ("outcome", "delta_class"),
    ),
    _metric("avui.config.reload.apply_ms", MetricKind.HISTOGRAM, (), "duration_ms"),
    _metric("avui.config.reload.rollback_ms", MetricKind.HISTOGRAM, (), "duration_ms"),
    _metric("avui.config.generation", MetricKind.GAUGE),
    _metric("avui.model.buffer.capacity", MetricKind.GAUGE, _MODEL_DIM),
    _metric("avui.model.buffer.ingested", MetricKind.COUNTER, _MODEL_DIM),
    _metric("avui.model.buffer.dropped", MetricKind.COUNTER, _MODEL_DIM),
    _metric("avui.model.buffer.summarized", MetricKind.COUNTER, _MODEL_DIM),
    _metric("avui.model.malformed", MetricKind.COUNTER, _MODEL_DIM),
    _metric("avui.model.key_collisions", MetricKind.COUNTER, _MODEL_DIM),
    _metric(
        "avui.telemetry.frame_paint_ms",
        MetricKind.HISTOGRAM,
        ("query",),
        "duration_ms",
    ),
    _metric("avui.telemetry.provider_errors", MetricKind.COUNTER, ("query",)),
    _metric("avui.telemetry.invalidations", MetricKind.COUNTER, ("query",)),
    _metric("avui.telemetry.events", MetricKind.COUNTER, ("query",)),
)

METRIC_DESCRIPTORS: dict[str, MetricDescriptor] = {
    descriptor.name: descriptor for descriptor in METRIC_CATALOG
}

# Closed dimension value sets. Values outside these sets are rejected for the
# dimensions that own a closed taxonomy; open dimensions (``event``,
# ``source``, ``provider``, ``command``, ``model``, ``query``) are bounded by
# cardinality instead.
CLOSED_DIMENSION_VALUES: dict[str, tuple[str, ...]] = {
    "lane": ("lifecycle", "input", "provider", "timer", "internal"),
    "class": (
        "semantics",
        "paint",
        "style",
        "arrange",
        "measure",
        "tree",
        "full",
    ),
    "outcome": ("applied", "rolled_back", "failed"),
    "delta_class": (
        "live_safe",
        "provider_restart",
        "view_rebuild",
        "restart_required",
    ),
}

BUCKET_PROFILES: dict[str, tuple[int, ...]] = {
    "duration_ms": DURATION_BUCKETS,
    "count": COUNT_BUCKETS,
}


class Clock(Protocol):
    @property
    def now_ms(self) -> int: ...


def _validate_value(value: int, parameter: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ArgumentError(
            "metric values must be integers",
            parameter=parameter,
            source="avui.observability",
        )
    if value < 0:
        raise ArgumentError(
            "metric values must be non-negative",
            parameter=parameter,
            source="avui.observability",
        )
    return value


@dataclass(frozen=True)
class CounterSeries:
    dimensions: tuple[tuple[str, str], ...]
    total: int
    window: int
    previous: int


@dataclass(frozen=True)
class GaugeSeries:
    dimensions: tuple[tuple[str, str], ...]
    value: int
    previous: int


@dataclass(frozen=True)
class HistogramSeries:
    dimensions: tuple[tuple[str, str], ...]
    buckets: tuple[int, ...]
    count: int
    total: int
    minimum: int
    maximum: int
    previous_count: int
    previous_total: int
    previous_minimum: int
    previous_maximum: int
    previous_buckets: tuple[int, ...]


class MetricRegistry:
    """Closed-catalog metric collection with fixed windows and bounded cardinality.

    The registry accepts only catalog identities. Counters saturate at the
    closed 64-bit maximum; every series aggregates over a fixed window that
    rolls over deterministically against the injected clock, retaining the
    current window and the last completed window; open dimension values fold
    into the visible ``*`` overflow value once the per-dimension cardinality
    bound is reached. When constructed with ``enabled=False`` no state is
    ever retained: emissions are pure no-ops and the snapshot is empty.
    """

    __slots__ = (
        "_clock",
        "_dimension_values_max",
        "_dimension_values_seen",
        "_enabled",
        "_overflow",
        "_series",
        "_window_ms",
    )

    def __init__(
        self,
        clock: Clock,
        *,
        enabled: bool = True,
        window_ms: int = DEFAULT_METRIC_WINDOW_MS,
        dimension_values_max: int = MAX_DIMENSION_VALUES,
    ) -> None:
        if not isinstance(enabled, bool):
            raise ArgumentError(
                "metrics enabled must be a bool",
                parameter="enabled",
                source="avui.observability",
            )
        if isinstance(window_ms, bool) or not isinstance(window_ms, int):
            raise ArgumentError(
                "metric window must be an integer",
                parameter="window_ms",
                source="avui.observability",
            )
        if not MIN_METRIC_WINDOW_MS <= window_ms <= MAX_METRIC_WINDOW_MS:
            raise ArgumentError(
                "metric window is outside the closed range",
                parameter="window_ms",
                source="avui.observability",
                context={"minimum": MIN_METRIC_WINDOW_MS, "maximum": MAX_METRIC_WINDOW_MS},
            )
        if isinstance(dimension_values_max, bool) or not isinstance(
            dimension_values_max, int
        ):
            raise ArgumentError(
                "metric dimension cap must be an integer",
                parameter="dimension_values_max",
                source="avui.observability",
            )
        if dimension_values_max < 1:
            raise ArgumentError(
                "metric dimension cap must be positive",
                parameter="dimension_values_max",
                source="avui.observability",
            )
        self._clock = clock
        self._enabled = enabled
        self._window_ms = window_ms
        self._dimension_values_max = dimension_values_max
        self._series: dict[str, dict[tuple[tuple[str, str], ...], object]] = {}
        self._overflow: dict[str, int] = {}
        self._dimension_values_seen: dict[str, dict[str, set[str]]] = {}

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def window_ms(self) -> int:
        return self._window_ms

    def record_counter(
        self,
        metric: str,
        value: int,
        dimensions: Mapping[str, str] | None = None,
    ) -> None:
        descriptor = self._descriptor(metric, MetricKind.COUNTER)
        if not self._enabled:
            return
        _validate_value(value, "value")
        key, descriptor = self._series_key(descriptor, dimensions)
        bucket_map = self._series.setdefault(metric, {})
        state = bucket_map.get(key)
        if state is None:
            state = _CounterState()
            self._series[metric][key] = state
        assert isinstance(state, _CounterState)
        now = self._clock.now_ms
        self._roll(state, now)
        state.total = min(state.total + value, COUNTER_MAX)
        state.window += value

    def record_gauge(
        self,
        metric: str,
        value: int,
        dimensions: Mapping[str, str] | None = None,
    ) -> None:
        descriptor = self._descriptor(metric, MetricKind.GAUGE)
        if not self._enabled:
            return
        _validate_value(value, "value")
        key, _ = self._series_key(descriptor, dimensions)
        bucket_map = self._series.setdefault(metric, {})
        state = bucket_map.get(key)
        if state is None:
            state = _GaugeState()
            self._series[metric][key] = state
        assert isinstance(state, _GaugeState)
        now = self._clock.now_ms
        if now >= state.window_start + self._window_ms:
            state.previous = state.value
            state.window_start = now
        state.value = value

    def record_histogram(
        self,
        metric: str,
        value: int,
        dimensions: Mapping[str, str] | None = None,
    ) -> None:
        descriptor = self._descriptor(metric, MetricKind.HISTOGRAM)
        if not self._enabled:
            return
        _validate_value(value, "value")
        key, descriptor = self._series_key(descriptor, dimensions)
        bucket_map = self._series.setdefault(metric, {})
        state = bucket_map.get(key)
        if state is None:
            bounds = BUCKET_PROFILES[descriptor.profile or "duration_ms"]
            state = _HistogramState(len(bounds) + 1)
            bucket_map[key] = state
        assert isinstance(state, _HistogramState)
        now = self._clock.now_ms
        self._roll(state, now)
        bounds = BUCKET_PROFILES[descriptor.profile or "duration_ms"]
        bucket = len(bounds)
        for index, bound in enumerate(bounds):
            if value <= bound:
                bucket = index
                break
        state.buckets[bucket] += 1
        if state.count == 0:
            state.minimum = value
            state.maximum = value
        else:
            state.minimum = min(state.minimum, value)
            state.maximum = max(state.maximum, value)
        state.count += 1
        state.total += value

    def overflow(self, metric: str) -> int:
        return self._overflow.get(metric, 0)

    def snapshot(self) -> dict[str, object]:
        """Return the canonical metrics snapshot document fragment."""

        if not self._enabled:
            return {"enabled": False, "entries": {}}
        entries: dict[str, object] = {}
        now = self._clock.now_ms
        for name in sorted(self._series):
            descriptor = METRIC_DESCRIPTORS[name]
            series_states = self._series[name]
            entry: dict[str, object] = {"kind": descriptor.kind.value}
            projected: list[dict[str, object]] = []
            for key in sorted(series_states):
                state = series_states[key]
                dimensions = {dimension: value for dimension, value in key}
                if descriptor.kind is MetricKind.COUNTER:
                    assert isinstance(state, _CounterState)
                    self._roll(state, now)
                    projected.append(
                        {
                            "dimensions": dimensions,
                            "total": state.total,
                            "window": state.window,
                            "previous": state.previous,
                        }
                    )
                elif descriptor.kind is MetricKind.GAUGE:
                    assert isinstance(state, _GaugeState)
                    projected.append(
                        {
                            "dimensions": dimensions,
                            "value": state.value,
                            "previous": state.previous,
                        }
                    )
                else:
                    assert isinstance(state, _HistogramState)
                    self._roll(state, now)
                    bounds = BUCKET_PROFILES[descriptor.profile or "duration_ms"]
                    projected.append(
                        {
                            "dimensions": dimensions,
                            "bounds": list(bounds),
                            "buckets": list(state.buckets),
                            "count": state.count,
                            "total": state.total,
                            "minimum": state.minimum,
                            "maximum": state.maximum,
                            "previous": {
                                "buckets": list(state.previous_buckets),
                                "count": state.previous_count,
                                "total": state.previous_total,
                                "minimum": state.previous_minimum,
                                "maximum": state.previous_maximum,
                            },
                        }
                    )
            entry["series"] = projected
            overflow = self._overflow.get(name, 0)
            if overflow:
                entry["dimensionOverflow"] = overflow
            entries[name] = entry
        return {
            "enabled": True,
            "windowMs": self._window_ms,
            "entries": entries,
        }

    def _descriptor(self, metric: str, kind: MetricKind) -> MetricDescriptor:
        if not isinstance(metric, str):
            raise ArgumentError(
                "metric name must be a string",
                parameter="metric",
                source="avui.observability",
            )
        descriptor = METRIC_DESCRIPTORS.get(metric)
        if descriptor is None or descriptor.kind is not kind:
            raise ArgumentError(
                "metric name must be a catalog identity of the matching kind",
                parameter="metric",
                source="avui.observability",
                context={"metric": metric},
            )
        return descriptor

    def _series_key(
        self, descriptor: MetricDescriptor, dimensions: Mapping[str, str] | None
    ) -> tuple[tuple[tuple[str, str], ...], MetricDescriptor]:
        if dimensions is None:
            dimensions = {}
        if not isinstance(dimensions, Mapping):
            raise ArgumentError(
                "metric dimensions must be a mapping",
                parameter="dimensions",
                source="avui.observability",
            )
        declared = set(descriptor.dimensions)
        supplied = set(dimensions)
        if supplied != declared:
            raise ArgumentError(
                "metric dimensions must match the catalog declaration exactly",
                parameter="dimensions",
                source="avui.observability",
                context={"metric": descriptor.name},
            )
        resolved: list[tuple[str, str]] = []
        for dimension in sorted(declared):
            raw = dimensions[dimension]
            if not isinstance(raw, str):
                raise ArgumentError(
                    "metric dimension values must be strings",
                    parameter=dimension,
                    source="avui.observability",
                    context={"metric": descriptor.name},
                )
            closed = CLOSED_DIMENSION_VALUES.get(dimension)
            if closed is not None:
                if raw not in closed:
                    raise ArgumentError(
                        "metric dimension value is outside the closed set",
                        parameter=dimension,
                        source="avui.observability",
                        context={"metric": descriptor.name},
                    )
                resolved.append((dimension, raw))
                continue
            raw = raw[:DIMENSION_VALUE_MAX_BYTES]
            seen = self._dimension_values_seen.setdefault(
                descriptor.name, {}
            ).setdefault(dimension, set())
            if raw not in seen and len(seen) >= self._dimension_values_max:
                raw = DIMENSION_OVERFLOW
                self._overflow[descriptor.name] = (
                    self._overflow.get(descriptor.name, 0) + 1
                )
            else:
                seen.add(raw)
            resolved.append((dimension, raw))
        return tuple(sorted(resolved)), descriptor

    def _roll(self, state: "_CounterState | _HistogramState", now: int) -> None:
        if now < state.window_start + self._window_ms:
            return
        if isinstance(state, _CounterState):
            state.previous = state.window
            state.window = 0
        else:
            assert isinstance(state, _HistogramState)
            state.previous_count = state.count
            state.previous_total = state.total
            state.previous_minimum = state.minimum
            state.previous_maximum = state.maximum
            state.previous_buckets = tuple(state.buckets)
            state.buckets = [0] * len(state.buckets)
            state.count = 0
            state.total = 0
            state.minimum = -1
            state.maximum = -1
        state.window_start = now


class _CounterState:
    __slots__ = ("total", "window", "previous", "window_start")

    def __init__(self) -> None:
        self.total = 0
        self.window = 0
        self.previous = 0
        self.window_start = 0


class _GaugeState:
    __slots__ = ("value", "previous", "window_start")

    def __init__(self) -> None:
        self.value = 0
        self.previous = 0
        self.window_start = 0


class _HistogramState:
    __slots__ = (
        "buckets",
        "count",
        "total",
        "minimum",
        "maximum",
        "previous_count",
        "previous_total",
        "previous_minimum",
        "previous_maximum",
        "previous_buckets",
        "window_start",
    )

    def __init__(self, bucket_count: int) -> None:
        self.buckets = [0] * bucket_count
        self.count = 0
        self.total = 0
        self.minimum = -1
        self.maximum = -1
        self.previous_count = 0
        self.previous_total = 0
        self.previous_minimum = -1
        self.previous_maximum = -1
        self.previous_buckets: tuple[int, ...] = ()
        self.window_start = 0


__all__ = [
    "BUCKET_PROFILES",
    "CLOSED_DIMENSION_VALUES",
    "COUNTER_MAX",
    "DEFAULT_METRIC_WINDOW_MS",
    "DIMENSION_OVERFLOW",
    "MAX_DIMENSION_VALUES",
    "MAX_METRIC_WINDOW_MS",
    "METRIC_CATALOG",
    "METRIC_DESCRIPTORS",
    "MIN_METRIC_WINDOW_MS",
    "MetricDescriptor",
    "MetricKind",
    "MetricRegistry",
]