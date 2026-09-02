"""Declarative live model-graph construction from inert stage-10 plans."""

from __future__ import annotations

import pytest

from avui.config import (
    ConstructionPlan,
    ModelConstructionError,
    build_app_construction_plan,
    instantiate_model_graph,
    parse_app_source,
)
from avui.data import (
    KeyedListModel,
    MergePolicy,
    ObjectModel,
    ScalarModel,
    SelectionModel,
    StreamModel,
    TableModel,
    TreeModel,
    ValidationModel,
)


def plan_from(source: str) -> ConstructionPlan:
    parsed = parse_app_source(source, "model-runtime-test.yaml")
    assert parsed.document is not None and not parsed.has_errors
    built = build_app_construction_plan(parsed.document)
    assert built.ok and built.plan is not None
    return built.plan


def test_constructs_every_core_model_in_dependency_order() -> None:
    plan = plan_from(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
models:
  count: {type: scalar, value_type: int, value: 7}
  form: {type: object, values: {name: Ada, active: true}}
  items:
    type: keyed-list
    key: id
    buffer: {capacity: 2, eviction: drop-oldest}
    values: [{id: a, text: Alpha}, {id: b, text: Beta}, {id: c, text: Gamma}]
  chosen: {type: selection, host: model:items, keys: [b]}
  nodes:
    type: tree
    node_key: id
    parent_key: parent
    values: [{id: child, parent: root}, {id: root, parent: null}]
  rows:
    type: table
    key: id
    columns:
      - {key: id, name: Identifier, type: int, width: cells(4)}
      - {key: value, type: string, hidden: true}
    buffer: {capacity: 2, eviction: drop-oldest}
    values: [{id: 1, value: one}, {id: 2, value: two}, {id: 3, value: three}]
  checked: {type: validation, host: model:form}
  log:
    type: stream
    key: id
    buffer: {capacity: 3, eviction: summarize}
    values: [{id: 1}, {id: 2}, {id: 3}, {id: 4}]
views: {}
"""
    )
    graph = instantiate_model_graph(plan, "com.example.demo")
    assert len(graph.registry) == 8

    count = graph.find("count")
    form = graph.find("form")
    items = graph.find("items")
    chosen = graph.find("chosen")
    nodes = graph.find("nodes")
    rows = graph.find("rows")
    checked = graph.find("checked")
    log = graph.find("log")
    assert isinstance(count, ScalarModel) and count.value == 7
    assert isinstance(form, ObjectModel) and form.field("name") == "Ada"
    assert isinstance(items, KeyedListModel) and items.size == 2
    assert items.keys == ("b", "c") and items.buffer.dropped == 1
    assert isinstance(chosen, SelectionModel) and chosen.selected == ("b",)
    assert isinstance(nodes, TreeModel) and nodes.parent_of("child") == "root"
    assert isinstance(rows, TableModel)
    assert rows.columns[0].header == "Identifier"
    assert rows.columns[0].width_policy == "cells(4)"
    assert rows.columns[1].hidden
    assert rows.row_count == 2 and rows.buffer.dropped == 1
    assert isinstance(checked, ValidationModel) and checked.valid
    assert isinstance(log, StreamModel)
    assert log.size == 3 and log.buffer.dropped == 2
    assert log.buffer.summarized == 2
    assert count.address == "avui://app/com.example.demo/model/count"


def test_close_detaches_dependent_model_host_subscriptions() -> None:
    plan = plan_from(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
models:
  form: {type: object, values: {name: Ada}}
  checked: {type: validation, host: model:form}
  items:
    type: keyed-list
    key: id
    values: [{id: a}, {id: b}]
  chosen: {type: selection, host: model:items, keys: [b]}
views: {}
"""
    )
    graph = instantiate_model_graph(plan, "close-models")
    form = graph.find("form")
    checked = graph.find("checked")
    items = graph.find("items")
    chosen = graph.find("chosen")
    assert isinstance(form, ObjectModel)
    assert isinstance(checked, ValidationModel)
    assert isinstance(items, KeyedListModel)
    assert isinstance(chosen, SelectionModel)
    checked.add_validator(
        "name",
        lambda value: "name is required" if value == "" else None,
    )
    chosen_version = chosen.version
    checked_version = checked.version

    graph.close()
    assert graph.closed
    assert graph.model_order == ("form", "checked", "items", "chosen")
    assert graph.registry.closed
    assert graph.registry.model_ids == ("checked", "chosen", "form", "items")
    assert graph.find("form") is None
    assert items.apply_merge([{"id": "a"}], MergePolicy.REPLACE).ok
    assert form.set_field("name", "")
    assert chosen.selected == ("b",)
    assert chosen.version == chosen_version
    assert checked.valid
    assert checked.version == checked_version
    graph.close()


def test_failed_selection_construction_closes_its_host_subscription(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = plan_from(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
models:
  items:
    type: keyed-list
    key: id
    values: [{id: present}]
  chosen: {type: selection, host: model:items, keys: [missing]}
views: {}
"""
    )
    closed: list[str] = []
    close_selection = SelectionModel.close

    def record_close(model: SelectionModel) -> None:
        closed.append(model.id)
        close_selection(model)

    monkeypatch.setattr(SelectionModel, "close", record_close)
    with pytest.raises(ModelConstructionError, match="initial selection key"):
        instantiate_model_graph(plan, "failed-models")
    assert closed == ["chosen"]


def test_supplies_typed_scalar_defaults() -> None:
    plan = plan_from(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
models:
  text: {type: scalar, value_type: string}
  integer: {type: scalar, value_type: int}
  number: {type: scalar, value_type: number}
  flag: {type: scalar, value_type: bool}
  object: {type: scalar, value_type: object}
  array: {type: scalar, value_type: array}
  anything: {type: scalar}
views: {}
"""
    )
    graph = instantiate_model_graph(plan, "defaults")
    expected = {
        "text": "",
        "integer": 0,
        "number": 0.0,
        "flag": False,
        "object": {},
        "array": [],
        "anything": None,
    }
    for identifier, value in expected.items():
        model = graph.find(identifier)
        assert isinstance(model, ScalarModel)
        assert model.value == value


def test_rejects_inapplicable_fields_wrong_hosts_and_incomplete_order() -> None:
    inapplicable = plan_from(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
models: {value: {type: scalar, value: 1, buffer: {capacity: 3}}}
views: {}
"""
    )
    with pytest.raises(ModelConstructionError) as caught:
        instantiate_model_graph(inapplicable, "invalid")
    assert caught.value.model_id == "value"
    assert caught.value.object_path == "/declarations/models/value/buffer"

    wrong_host = plan_from(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
models:
  value: {type: scalar, value: 1}
  selected: {type: selection, host: model:value}
views: {}
"""
    )
    with pytest.raises(ModelConstructionError, match="stable keys"):
        instantiate_model_graph(wrong_host, "invalid")

    incomplete = plan_from(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
models:
  first: {type: scalar, value: 1}
  second: {type: scalar, value: 2}
views: {}
"""
    )
    incomplete.value["model_order"] = ["first", "first"]
    with pytest.raises(ModelConstructionError, match="duplicate model order"):
        instantiate_model_graph(incomplete, "invalid")
