"""Shared ``avui.observability/v1`` conformance corpus and signal-core tests.

Consumes the cross-runtime fixture at ``tests/observability/avui_observability_v1.json``;
the C++ realization (``cpp/tests/observability/test_observability.cpp``) replays the
same snapshot cases, so names, defaults, bounds, and canonical JSON snapshots are
byte-parity-checked in both runtimes (AVUI-OBS-001..004, OBS-008, RUN-041/042
foundations; Table 14.20).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast


from avui.observability import (
    BUCKET_PROFILES,
    CLOSED_DIMENSION_VALUES,
    DEFAULT_LOG_LEVEL,
    DEFAULT_LOG_RING_CAPACITY,
    DEFAULT_METRIC_WINDOW_MS,
    DEFAULT_TRACE_BUFFER_CAPACITY,
    LOG_CATEGORIES,
    LOG_FIELD_COUNT_MAX,
    LOG_FIELD_KEY_MAX_BYTES,
    LOG_FIELD_VALUE_MAX_BYTES,
    LOG_MESSAGE_MAX_BYTES,
    METRIC_CATALOG,
    LogCategory,
    LogLevel,
    MetricKind,
    ObservabilityConfig,
    ObservabilitySession,
    SAMPLING_CATEGORIES,
    TraceStage,
)
from avui.observability.session import OBSERVABILITY_SCHEMA
from avui.runtime.clock import VirtualClock

CORPUS_PATH = (
    Path(__file__).resolve().parents[2]
    / "tests"
    / "observability"
    / "avui_observability_v1.json"
)


def corpus() -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(CORPUS_PATH.read_text(encoding="utf-8")))


def _config_from_case(config: dict[str, Any]) -> ObservabilityConfig:
    kwargs: dict[str, Any] = {}
    if "logSampling" in config:
        kwargs["log_sampling"] = {
            LogCategory(category): int(rate)
            for category, rate in config["logSampling"].items()
        }
    if "metricWindowMs" in config:
        kwargs["metric_window_ms"] = int(config["metricWindowMs"])
    if "metricDimensionValuesMax" in config:
        kwargs["metric_dimension_values_max"] = int(config["metricDimensionValuesMax"])
    if "frameWindowCapacity" in config:
        kwargs["frame_window_capacity"] = int(config["frameWindowCapacity"])
    unknown = set(config) - {
        "logSampling",
        "metricWindowMs",
        "metricDimensionValuesMax",
        "frameWindowCapacity",
    }
    if unknown:
        raise AssertionError(f"case config uses keys outside the closed grammar: {sorted(unknown)}")
    return ObservabilityConfig(**kwargs)


def replay_case(case: dict[str, Any]) -> tuple[ObservabilitySession, str]:
    """Replay one fixture snapshot case; return the session and canonical JSON."""

    clock = VirtualClock()
    session = ObservabilitySession(
        _config_from_case(case.get("config", {})), clock=clock
    )
    context = None
    for step in case["steps"]:
        op = step["op"]
        if op == "advance":
            clock.advance(int(step["ms"]))
        elif op == "emit":
            session.emit_log(
                LogCategory(step["category"]),
                LogLevel(step["level"]),
                step["message"],
                step.get("fields"),
            )
        elif op == "configureSampling":
            session.configure_sampling(
                LogCategory(step["category"]), int(step["rate"])
            )
        elif op == "recordCounter":
            session.record_counter(
                step["metric"], int(step["value"]), step.get("dimensions")
            )
        elif op == "recordGauge":
            session.record_gauge(
                step["metric"], int(step["value"]), step.get("dimensions")
            )
        elif op == "recordHistogram":
            session.record_histogram(
                step["metric"], int(step["value"]), step.get("dimensions")
            )
        elif op == "frame":
            session.record_frame(
                durations=step.get("stages"),
                changed_cells=int(step.get("changedCells", 0)),
                damage_regions=int(step.get("damageRegions", 0)),
                full_frame=bool(step.get("fullFrame", False)),
            )
        elif op == "beginTrace":
            context = session.begin_trace(step.get("traceId"))
        elif op == "traceStage":
            assert context is not None
            context = session.trace_stage(
                context, TraceStage(step["stage"]), step.get("fields")
            )
        elif op == "endTrace":
            assert context is not None
            session.end_trace(context)
        else:  # pragma: no cover - fixture grammar is closed
            raise AssertionError(f"unknown fixture op {op!r}")
    return session, session.serialize()


def test_log_catalog_matches_the_shared_fixture() -> None:
    fixture = corpus()
    assert [category.value for category in LOG_CATEGORIES] == fixture["logCategories"]
    assert [level.value for level in LogLevel] == fixture["logLevels"]
    assert [category.value for category in SAMPLING_CATEGORIES] == fixture[
        "samplingCategories"
    ]
    defaults = fixture["defaults"]
    assert DEFAULT_LOG_RING_CAPACITY == defaults["logRingCapacity"]
    assert DEFAULT_LOG_LEVEL.value == defaults["logLevel"]
    assert LOG_MESSAGE_MAX_BYTES == defaults["logMessageMaxBytes"]
    assert LOG_FIELD_COUNT_MAX == defaults["logFieldCountMax"]
    assert LOG_FIELD_KEY_MAX_BYTES == defaults["logFieldKeyMaxBytes"]
    assert LOG_FIELD_VALUE_MAX_BYTES == defaults["logFieldValueMaxBytes"]
    assert DEFAULT_TRACE_BUFFER_CAPACITY == defaults["traceBufferCapacity"]
    assert DEFAULT_METRIC_WINDOW_MS == defaults["metricWindowMs"]


def test_metric_catalog_matches_the_shared_fixture() -> None:
    fixture = corpus()
    fixture_metrics = fixture["metrics"]
    assert len(METRIC_CATALOG) == len(fixture_metrics)
    for descriptor, entry in zip(METRIC_CATALOG, fixture_metrics):
        assert descriptor.name == entry["name"]
        assert descriptor.kind is MetricKind(entry["kind"])
        assert list(descriptor.dimensions) == entry["dimensions"]
        assert descriptor.profile == entry.get("profile")
    for profile, bounds in fixture["histogramProfiles"].items():
        assert list(BUCKET_PROFILES[profile]) == bounds
    for dimension, values in fixture["dimensionValueSets"].items():
        assert list(CLOSED_DIMENSION_VALUES[dimension]) == values


def test_stages_match_the_shared_fixture() -> None:
    fixture = corpus()
    from avui.observability import traces as trace_module
    from avui.observability.frame_stats import FRAME_STAGES

    assert [stage.value for stage in trace_module.TraceStage] == fixture["stages"]
    assert list(FRAME_STAGES) == ["style", "layout", "paint", "diff", "commit"]


def test_schema_version_is_stable() -> None:
    assert OBSERVABILITY_SCHEMA == "avui.observability/v1"


def test_case_replay_is_deterministic_across_fresh_sessions() -> None:
    fixture = corpus()
    for case in fixture["snapshotCases"]:
        _, first = replay_case(case)
        _, second = replay_case(case)
        assert first == second


def test_snapshot_cases_replay_to_the_frozen_canonical_snapshots() -> None:
    fixture = corpus()
    for case in fixture["snapshotCases"]:
        session, serialized = replay_case(case)
        assert "expected" in case, f"case {case['name']} has no frozen snapshot"
        assert (
            serialized == case["expected"]
        ), f"case {case['name']} diverged from the frozen snapshot"
        assert session.snapshot()["schema"] == OBSERVABILITY_SCHEMA
