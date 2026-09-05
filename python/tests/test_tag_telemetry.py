"""Tag-scoped telemetry engines (AVUI-TAG-026 / AVUI-OBS-017) — focused tests.

Attribution by membership at emission time, overlap independence, the
32-query ceiling, structured query errors, deterministic removal/close, and
the shared cross-runtime fixture replay
(``tests/telemetry/avui_tag_telemetry_v1.json``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest

from avui.errors import ArgumentError, LifecycleError
from avui.observability import (
    MAX_TELEMETRY_QUERIES,
    MetricRegistry,
    TagTelemetryEngine,
)
from avui.runtime.clock import VirtualClock
from avui.tags import Provenance, Tag, TagAssignment, TagIndex

FIXTURE_PATH = (
    Path(__file__).resolve().parents[2]
    / "tests"
    / "telemetry"
    / "avui_tag_telemetry_v1.json"
)


class MockNode:
    """A minimal TaggableNode realization for headless telemetry tests."""

    def __init__(self, identifier: str, tags: list[str], type_name: str) -> None:
        self._identifier = identifier
        self._type_name = type_name
        self._tags = [TagAssignment(Tag.parse(tag), Provenance.CODE) for tag in tags]
        self.pseudo_states: set[str] = set()

    @property
    def identifier(self) -> str:
        return self._identifier

    @property
    def type_name(self) -> str:
        return self._type_name

    @property
    def tag_assignments(self) -> list[TagAssignment]:
        return list(self._tags)

    def add_tag(self, tag: Tag) -> None:
        self._tags.append(TagAssignment(tag, Provenance.CODE))

    def pseudo_state(self, name: str) -> bool:
        return name in self.pseudo_states

    @property
    def parent(self) -> MockNode | None:
        return None

    @property
    def children(self) -> tuple[MockNode, ...]:
        return ()


def fixture() -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(FIXTURE_PATH.read_text(encoding="utf-8")))


def make_engine(
    max_queries: int = MAX_TELEMETRY_QUERIES,
    **registry_kwargs: Any,
) -> tuple[TagTelemetryEngine, MetricRegistry, dict[str, MockNode], TagIndex]:
    index = TagIndex()
    index.types.register_type("Panel")
    index.types.register_type("Chip")
    nodes = {
        "panel-a": MockNode("panel-a", ["prod", "agent:planner"], "Panel"),
        "panel-b": MockNode("panel-b", ["prod"], "Panel"),
        "chip-c": MockNode("chip-c", ["agent:planner"], "Chip"),
    }
    for node in nodes.values():
        index.notify_mounted(node)
    registry = MetricRegistry(VirtualClock(), **registry_kwargs)
    engine = TagTelemetryEngine(index, registry, max_queries=max_queries)
    return engine, registry, nodes, index


def series_totals(registry: MetricRegistry, metric: str) -> dict[str, int]:
    entries = cast(dict[str, Any], registry.snapshot()["entries"])
    entry = entries.get(metric, {})
    return {
        cast(dict[str, Any], series)["dimensions"]["query"]: cast(
            dict[str, Any], series
        )["total"]
        for series in entry.get("series", [])
    }


def test_constructor_validates_its_closed_dependencies() -> None:
    _engine, registry, _nodes, index = make_engine()
    with pytest.raises(ArgumentError):
        TagTelemetryEngine(cast(TagIndex, object()), registry)  # type: ignore[arg-type]
    with pytest.raises(ArgumentError):
        TagTelemetryEngine(index, cast(MetricRegistry, object()))  # type: ignore[arg-type]
    with pytest.raises(ArgumentError):
        make_engine(max_queries=0)
    with pytest.raises(ArgumentError):
        make_engine(max_queries=True)  # type: ignore[arg-type]


def test_attribution_is_by_membership_at_emission_time() -> None:
    engine, registry, nodes, _index = make_engine()
    assert engine.activate("planner", "agent:planner") is True
    engine.emit_event(nodes["panel-a"], 3)
    engine.emit_event(nodes["chip-c"], 1)
    engine.emit_event(nodes["panel-b"], 5)
    assert series_totals(registry, "avui.telemetry.events") == {
        "planner": 4  # panel-b does not carry agent:planner
    }


def test_membership_changes_reweigh_later_emissions_deterministically() -> None:
    engine, registry, nodes, index = make_engine()
    assert engine.activate("prod", "prod") is True
    engine.emit_provider_error(nodes["panel-b"])
    assert series_totals(registry, "avui.telemetry.provider_errors") == {"prod": 1}
    # Documented in-code tag mutation rechecked at the next emission point.
    tag = Tag.parse("prod")
    nodes["chip-c"].add_tag(tag)
    index.notify_tag_added(nodes["chip-c"], tag, Provenance.CODE)
    engine.emit_provider_error(nodes["chip-c"])
    assert series_totals(registry, "avui.telemetry.provider_errors") == {"prod": 2}


def test_overlapping_queries_count_independently() -> None:
    engine, registry, nodes, _index = make_engine()
    assert engine.activate("prod", "prod") is True
    assert engine.activate("planner", "agent:planner") is True
    engine.emit_event(nodes["panel-a"], 2)
    assert series_totals(registry, "avui.telemetry.events") == {
        "prod": 2,
        "planner": 2,
    }
    engine.emit_invalidation(nodes["panel-b"])
    assert series_totals(registry, "avui.telemetry.invalidations") == {"prod": 1}


def test_paint_values_fold_into_the_fixed_histogram_buckets() -> None:
    engine, registry, nodes, _index = make_engine()
    assert engine.activate("planner", "agent:planner") is True
    engine.emit_frame_paint_ms(25, nodes["panel-a"])
    engine.emit_frame_paint_ms(90, nodes["chip-c"])
    entries = cast(dict[str, Any], registry.snapshot()["entries"])
    series = entries["avui.telemetry.frame_paint_ms"]["series"]
    assert len(series) == 1
    assert series[0]["count"] == 2
    assert series[0]["total"] == 115
    assert series[0]["maximum"] == 90


def test_unmounted_subjects_attribute_to_nothing() -> None:
    engine, registry, _nodes, _index = make_engine()
    assert engine.activate("prod", "prod") is True
    ghost = MockNode("ghost", ["prod"], "Panel")
    engine.emit_event(ghost, 4)
    engine.emit_provider_error(ghost)
    assert registry.snapshot()["entries"] == {}


def test_activation_compile_failures_are_counted_bounded_errors() -> None:
    engine, _registry, _nodes, _index = make_engine()
    assert engine.activate("ok", "prod") is True
    assert engine.activate("bad", "((( handle") is False
    assert len(engine.errors) == 1
    error = engine.errors[0]
    assert error.code == "tag.query.parse"
    assert error.query_id == "bad"
    assert engine.snapshot()["errorsOverflow"] == 0


def test_query_ceiling_and_duplicates_fail_before_mutation() -> None:
    engine, _registry, _nodes, _index = make_engine(max_queries=2)
    assert engine.activate("one", "prod") is True
    assert engine.activate("two", "agent:planner") is True
    with pytest.raises(ArgumentError) as error:
        engine.activate("three", "prod")
    assert error.value.context is not None
    assert error.value.context["maximum"] == 2
    with pytest.raises(ArgumentError):
        engine.activate("one", "prod")
    assert engine.active_queries[0].query_id == "one"
    assert len(engine.active_queries) == 2


def test_ceiling_is_the_normative_32_by_default() -> None:
    engine, _registry, _nodes, _index = make_engine()
    assert engine.max_queries == 32
    for n in range(32):
        assert engine.activate(f"q{n:02d}", f"tag{n:02d}") is True
    with pytest.raises(ArgumentError):
        engine.activate("q32", "overflow")
    assert engine.max_queries == MAX_TELEMETRY_QUERIES
    with pytest.raises(ArgumentError):
        make_engine(max_queries=33)


def test_deactivation_discards_the_series_identity() -> None:
    engine, registry, nodes, _index = make_engine()
    assert engine.activate("prod", "prod") is True
    engine.emit_event(nodes["panel-b"], 2)
    assert engine.deactivate("prod") is True
    assert engine.deactivate("prod") is False
    engine.emit_event(nodes["panel-b"], 7)
    totals = series_totals(registry, "avui.telemetry.events")
    assert totals == {"prod": 2}
    assert [q.query_id for q in engine.active_queries] == []


def test_close_is_idempotent_and_emissions_fail_closed() -> None:
    engine, _registry, nodes, _index = make_engine()
    assert engine.activate("prod", "prod") is True
    engine.close()
    engine.close()
    with pytest.raises(LifecycleError) as error:
        engine.emit_event(nodes["panel-b"])
    assert error.value.code == "observability.closed"
    with pytest.raises(LifecycleError):
        engine.activate("prod", "prod")
    document = engine.snapshot()
    assert document["closed"] is True
    assert document["activeQueries"] == []


def test_disabled_registry_has_a_zero_retention_telemetry_path() -> None:
    engine, registry, nodes, _index = make_engine(enabled=False)
    assert engine.activate("prod", "prod") is True
    engine.emit_event(nodes["panel-a"], 9)
    engine.emit_frame_paint_ms(5, nodes["panel-a"])
    assert registry.snapshot() == {"enabled": False, "entries": {}}


def test_argument_failures_precede_any_state_change() -> None:
    engine, _registry, nodes, _index = make_engine()
    assert engine.activate("prod", "prod") is True
    with pytest.raises(ArgumentError):
        engine.emit_event(nodes["panel-b"], -1)
    with pytest.raises(ArgumentError):
        engine.activate("", "prod")
    with pytest.raises(ArgumentError):
        engine.activate("x" * 513, "prod")
    with pytest.raises(ArgumentError):
        engine.emit_event(cast(Any, {"not": "a node"}))
    # The failed activations left the engine state exactly as it was.
    assert [q.query_id for q in engine.active_queries] == ["prod"]
    assert engine.errors == ()


def test_snapshot_is_canonical_and_deterministic() -> None:
    engine, _registry, nodes, _index = make_engine()
    engine.activate("planner", "agent:planner")
    engine.activate("prod", "prod")
    engine.emit_event(nodes["panel-a"], 1)
    first = engine.serialize()
    engine2, _registry2, nodes2, _index2 = make_engine()
    engine2.activate("planner", "agent:planner")
    engine2.activate("prod", "prod")
    engine2.emit_event(nodes2["panel-a"], 1)
    assert engine2.serialize() == first


def test_shared_fixture_telemetry_case_replays_byte_identically() -> None:
    document = fixture()
    case = next(
        item
        for item in document["cases"]
        if item["name"] == "attribution-overlap-and-rollover"
    )
    index = TagIndex()
    index.types.register_type("Panel")
    index.types.register_type("Chip")
    nodes: dict[str, MockNode] = {}
    for spec in document["nodes"]:
        node = MockNode(spec["id"], list(spec["tags"]), spec["type"])
        nodes[spec["id"]] = node
        index.notify_mounted(node)
    clock = VirtualClock()
    registry = MetricRegistry(clock)
    engine = TagTelemetryEngine(index, registry)
    for step in case["steps"]:
        op = step["op"]
        if op == "advance":
            clock.advance(int(step["ms"]))
        elif op == "activate":
            assert engine.activate(step["queryId"], step["text"]) is True
        elif op == "deactivate":
            assert engine.deactivate(step["queryId"]) is True
        elif op == "emitEvent":
            engine.emit_event(nodes[step["node"]], step.get("count", 1))
        elif op == "emitProviderError":
            engine.emit_provider_error(nodes[step["node"]])
        elif op == "emitInvalidation":
            engine.emit_invalidation(nodes[step["node"]])
        elif op == "emitFramePaintMs":
            engine.emit_frame_paint_ms(int(step["value"]), nodes[step["node"]])
        else:  # pragma: no cover - fixture grammar is closed
            raise AssertionError(f"unknown fixture op {op!r}")
    assert engine.serialize() == case["expected"]
    if "activationError" in case:
        expectation = case["activationError"]
        # Only the stable fields are frozen; diagnostic message text is
        # compiler-authored and intentionally excluded from the fixture.
        assert engine.activate(expectation["queryId"], expectation["text"]) is False
        error = engine.errors[0]
        assert error.code == expectation["code"]
        assert error.position == expectation["position"]
