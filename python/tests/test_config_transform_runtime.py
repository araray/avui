"""Declarative named-transform runtime construction."""

from __future__ import annotations

import pytest

from avui.config import (
    ConstructionPlan,
    TransformConstructionError,
    build_app_construction_plan,
    instantiate_transform_graph,
    parse_app_source,
)


def plan_from(source: str) -> ConstructionPlan:
    parsed = parse_app_source(source, "transform-runtime-test.yaml")
    assert parsed.document is not None and not parsed.has_errors
    built = build_app_construction_plan(parsed.document)
    assert built.ok and built.plan is not None
    return built.plan


def test_compiles_and_runs_named_bounded_expressions() -> None:
    graph = instantiate_transform_graph(
        plan_from(
            """
schema: avui.app/v1
application: {name: Demo, id: com.example.transforms, profile: core}
transforms:
  busy: value.cpu >= 80
  label: value.name
models: {}
views: {}
"""
        )
    )

    assert graph.transform_order == ("busy", "label")
    assert graph.registry.apply("busy", {"cpu": 84}).value is True
    assert graph.registry.apply("busy", {"cpu": 32}).value is False
    assert graph.registry.apply("label", {"name": "worker-1"}).value == "worker-1"


def test_rejects_builtin_shadowing_and_tampered_expressions() -> None:
    shadow = plan_from(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.transforms, profile: core}
transforms: {custom: value}
models: {}
views: {}
"""
    )
    shadow.value["declarations"]["transforms"] = {"round": "value"}
    with pytest.raises(TransformConstructionError, match="cannot shadow"):
        instantiate_transform_graph(shadow)

    invalid = plan_from(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.transforms, profile: core}
transforms: {custom: value}
models: {}
views: {}
"""
    )
    invalid.value["declarations"]["transforms"]["custom"] = "value.["
    with pytest.raises(TransformConstructionError) as caught:
        instantiate_transform_graph(invalid)
    assert caught.value.transform_id == "custom"
    assert caught.value.object_path == "/declarations/transforms/custom"
