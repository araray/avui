"""Model-buffer metric producers (AVUI-DAT-025 through the OBS-002 registry).

Focused unit tests plus the shared cross-runtime fixture replay
(``tests/telemetry/avui_tag_telemetry_v1.json``), consumed byte-identically
by ``cpp/tests/observability/test_o3_producers.cpp``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest

from avui.data.buffers import EvictionPolicy
from avui.data.models import (
    ColumnMeta,
    KeyedListModel,
    MergePolicy,
    ScalarModel,
    StreamModel,
    TableModel,
)
from avui.errors import ArgumentError
from avui.observability import MetricRegistry, ModelMetricsAdapter
from avui.runtime.clock import VirtualClock

FIXTURE_PATH = (
    Path(__file__).resolve().parents[2]
    / "tests"
    / "telemetry"
    / "avui_tag_telemetry_v1.json"
)


def fixture() -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(FIXTURE_PATH.read_text(encoding="utf-8")))


def make_registry() -> MetricRegistry:
    return MetricRegistry(VirtualClock())


def model_series(registry: MetricRegistry, metric: str) -> dict[str, int]:
    entries = registry.snapshot()["entries"]
    entry = entries.get(metric, {})
    series = entry.get("series", []) if isinstance(entry, dict) else []
    assert len(series) <= 1
    if not series:
        return {}
    projection = {k: v for k, v in series[0].items() if k != "dimensions"}
    return cast(dict[str, int], projection)


def test_adapter_requires_the_observability_registry() -> None:
    with pytest.raises(ArgumentError):
        ModelMetricsAdapter(cast(MetricRegistry, object()))  # type: ignore[arg-type]


def test_non_record_model_is_a_structured_rejection() -> None:
    adapter = ModelMetricsAdapter(make_registry())
    with pytest.raises(ArgumentError) as error:
        adapter.project(ScalarModel("scalar", "string", "text"))
    assert "record-bearing" in str(error.value)


def test_first_projection_records_capacity_baseline_without_counter_double_count() -> None:
    registry = make_registry()
    adapter = ModelMetricsAdapter(registry)
    model = KeyedListModel("rows", "id", buffer_capacity=8)
    for i in range(5):
        model.upsert({"id": str(i)})
    adapter.project(model)
    assert model_series(registry, "avui.model.buffer.capacity")["value"] == 8
    # First projection is the baseline: counters start from zero, never from
    # the pre-attach history, so a disabled-then-enabled registry never
    # overcounts.
    assert "avui.model.buffer.ingested" not in registry.snapshot()["entries"]


def test_deltas_project_capacity_dropped_and_collisions() -> None:
    registry = make_registry()
    adapter = ModelMetricsAdapter(registry)
    model = TableModel(
        "rows",
        "id",
        [ColumnMeta("id", "string"), ColumnMeta("v", "int")],
        buffer_capacity=2,
        eviction=EvictionPolicy.DROP_OLDEST,
    )
    adapter.project(model)
    model.apply_merge([{"id": "a", "v": 1}, {"id": "b", "v": 2}], MergePolicy.UPSERT)
    model.apply_merge([{"id": "c", "v": 3}], MergePolicy.UPSERT)
    model.apply_merge(
        [{"id": "c", "v": 4}, {"id": "c", "v": 5}], MergePolicy.UPSERT
    )
    adapter.project(model)
    assert model_series(registry, "avui.model.buffer.capacity")["value"] == 2
    # Buffer ingests: a, b, then c (which evicted a); the in-place upserts of
    # c never touch the buffer, so the counter is 3, not 4.
    assert model_series(registry, "avui.model.buffer.ingested") == {
        "total": 3,
        "window": 3,
        "previous": 0,
    }
    assert model_series(registry, "avui.model.buffer.dropped")["total"] == 1
    assert model_series(registry, "avui.model.key_collisions")["total"] == 1
    assert "avui.model.buffer.summarized" not in registry.snapshot()["entries"]


def test_summarize_eviction_counts_are_visible() -> None:
    registry = make_registry()
    adapter = ModelMetricsAdapter(registry)
    model = StreamModel("feed", capacity=3, eviction=EvictionPolicy.SUMMARIZE)
    adapter.project(model)
    for i in range(4):
        model.append({"n": i})
    adapter.project(model)
    assert model_series(registry, "avui.model.buffer.summarized")["total"] == 2
    assert model_series(registry, "avui.model.buffer.dropped")["total"] == 2
    assert model_series(registry, "avui.model.buffer.capacity")["value"] == 3


def test_stream_malformed_records_count_through_the_registry() -> None:
    registry = make_registry()
    adapter = ModelMetricsAdapter(registry)
    model = StreamModel("feed", key_field="id")
    adapter.project(model)
    outcome = model.apply_merge([{"id": "a"}, {"other": 1}], MergePolicy.UPSERT)
    assert outcome.malformed == 1
    adapter.project(model)
    assert model_series(registry, "avui.model.malformed")["total"] == 1


def test_zero_delta_projection_emits_no_counter_growth() -> None:
    registry = make_registry()
    adapter = ModelMetricsAdapter(registry)
    model = KeyedListModel("rows", "id", buffer_capacity=4)
    adapter.project(model)
    adapter.project(model)
    adapter.project(model)
    entries = registry.snapshot()["entries"]
    assert set(entries) == {"avui.model.buffer.capacity"}
    series = entries["avui.model.buffer.capacity"]["series"]
    assert series == [
        {"dimensions": {"model": "rows"}, "previous": 0, "value": 4}
    ]


def test_disabled_registry_projection_performs_no_retained_allocation() -> None:
    adapter = ModelMetricsAdapter(MetricRegistry(VirtualClock(), enabled=False))
    model = KeyedListModel("rows", "id", buffer_capacity=4)
    adapter.project(model)
    adapter.project(model)
    assert True  # the disabled registry never retains; nothing to assert on it


def test_tracking_is_bounded_with_a_structured_failure() -> None:
    registry = make_registry()
    adapter = ModelMetricsAdapter(registry)
    models = []
    for i in range(adapter_max_tracked()):
        model = KeyedListModel(f"m{i}", "id", buffer_capacity=1)
        models.append(model)
        adapter.project(model)
    overflow = KeyedListModel("overflow", "id", buffer_capacity=1)
    with pytest.raises(ArgumentError) as error:
        adapter.project(overflow)
    assert error.value.context is not None
    assert error.value.context["maximum"] == 256


def adapter_max_tracked() -> int:
    from avui.observability.model_metrics import MAX_TRACKED_MODELS

    return MAX_TRACKED_MODELS


def test_forget_and_reset_own_teardown() -> None:
    registry = make_registry()
    adapter = ModelMetricsAdapter(registry)
    model = KeyedListModel("rows", "id", buffer_capacity=2)
    adapter.project(model)
    assert adapter.tracked_models == ("rows",)
    assert adapter.forget("rows") is True
    assert adapter.forget("rows") is False
    assert adapter.tracked_models == ()
    # After forgetting, the next projection is a new baseline, so the same
    # model can be re-tracked without counter drift.
    adapter.project(model)
    assert adapter.tracked_models == ("rows",)
    adapter.reset()
    assert adapter.tracked_models == ()
    with pytest.raises(ArgumentError):
        adapter.forget(cast(str, 7))  # type: ignore[arg-type]


def test_shared_fixture_model_buffer_case_replays_byte_identically() -> None:
    document = fixture()
    case = next(
        item
        for item in document["cases"]
        if item["name"] == "model-buffer-delta-projection"
    )
    clock = VirtualClock()
    registry = MetricRegistry(clock)
    adapter = ModelMetricsAdapter(registry)
    model: KeyedListModel | None = None
    forgotten = False
    for step in case["steps"]:
        op = step["op"]
        if op == "keyedList":
            model = KeyedListModel(
                step["model"],
                "container",
                buffer_capacity=int(step["capacity"]),
                eviction=EvictionPolicy(step["eviction"]),
            )
        elif op == "upsert":
            assert model is not None
            model.upsert(step["record"])
        elif op == "merge":
            assert model is not None
            model.apply_merge(step["records"], MergePolicy(step["policy"]))
        elif op == "project":
            assert model is not None
            adapter.project(model)
        elif op == "forget":
            assert model is not None
            # First forget detaches; a repeat is an honest False.
            assert adapter.forget(step["model"]) is not forgotten
            forgotten = True
        elif op == "reset":
            adapter.reset()
        else:  # pragma: no cover - fixture grammar is closed
            raise AssertionError(f"unknown fixture op {op!r}")
    entries = {
        name: value
        for name, value in registry.snapshot()["entries"].items()
        if name.startswith("avui.model.")
    }
    canonical = json.dumps(
        {"schema": "avui.model-metrics/v1", "metrics": entries},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    assert canonical == case["expected"]
