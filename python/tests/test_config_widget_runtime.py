"""Live Python widget-forest construction from declarative plans."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest

from avui.config import (
    ConstructionPlan,
    RuntimeConstructionError,
    instantiate_model_graph,
    instantiate_widget_forest,
    load_fully_validated_app,
)
from avui.data import MergePolicy, StreamModel
from avui.layout import Axis, DockEdge
from avui.widgets import Dock, ProgressBar, SplitPane, Table, TextView


EXAMPLES = Path(__file__).parents[2] / "examples"


def _plan(path: Path) -> ConstructionPlan:
    result = load_fully_validated_app(path)
    assert result.ok and result.plan is not None
    return result.plan


def _forest(plan: ConstructionPlan):  # type: ignore[no-untyped-def]
    application = plan.value["application"]
    assert isinstance(application, dict)
    graph = instantiate_model_graph(plan, application["id"])
    return graph, instantiate_widget_forest(plan, models=graph.registry)


def test_constructs_every_checked_in_declarative_example() -> None:
    counts: dict[str, int] = {}
    for path in sorted(EXAMPLES.glob("**/*.yaml")):
        _graph, forest = _forest(_plan(path))
        counts[path.name] = len(forest.widget_ids)
        assert forest.views
        assert all(view.roots for view in forest.views)

    assert counts == {
        "disk_usage.yaml": 14,
        "environment_browser.yaml": 13,
        "git_activity.yaml": 13,
        "hello.yaml": 4,
        "live_stream.yaml": 14,
        "process_monitor.yaml": 11,
        "user_accounts.yaml": 11,
    }


def test_preserves_container_models_properties_and_live_stream_text() -> None:
    graph, forest = _forest(_plan(EXAMPLES / "declarative" / "live_stream.yaml"))
    root = forest.find("root")
    workspace = forest.find("workspace")
    progress = forest.find("metric-bar")
    text = forest.find("metric-log-view")
    table = forest.find("event-table")

    assert isinstance(root, Dock)
    assert root.edges == (DockEdge.TOP, DockEdge.FILL, DockEdge.BOTTOM)
    assert [child.identifier for child in root.children] == [
        "title",
        "workspace",
        "status",
    ]
    assert isinstance(workspace, SplitPane)
    assert workspace.axis is Axis.HORIZONTAL
    assert workspace.weights == (1, 2)
    assert workspace.minima == (28, 46)
    assert isinstance(progress, ProgressBar)
    assert progress.properties.find("min") is not None
    assert progress.properties.find("max") is not None
    assert isinstance(table, Table)
    assert table.model is graph.find("event-rows")
    assert isinstance(text, TextView)
    assert text.export_text == ""

    stream = graph.find("metric-log")
    assert isinstance(stream, StreamModel)
    outcome = stream.apply_merge(
        [{"tick": 1, "value": 42}, {"tick": 2, "value": 43}],
        MergePolicy.APPEND,
    )
    assert outcome.applied == 2
    assert text.export_text == '{"tick":1,"value":42}\n{"tick":2,"value":43}'


def test_rejects_wrong_model_key_and_invalid_plan_order_and_roots() -> None:
    source = _plan(EXAMPLES / "declarative" / "environment_browser.yaml")
    graph = instantiate_model_graph(source, "runtime-errors")

    wrong_key = ConstructionPlan(deepcopy(source.value))
    widget = next(
        item
        for item in wrong_key.value["widgets"]
        if item["id"] == "environment-table"
    )
    widget["config"]["row_key"] = "wrong"
    with pytest.raises(RuntimeConstructionError, match="referenced model key") as caught:
        instantiate_widget_forest(wrong_key, models=graph.registry)
    assert caught.value.widget_id == "environment-table"
    assert caught.value.object_path.endswith("/row_key")

    bad_order = ConstructionPlan(deepcopy(source.value))
    widgets = bad_order.value["widgets"]
    parent_index = next(
        index for index, item in enumerate(widgets) if item["id"] == "root"
    )
    child_index = next(
        index for index, item in enumerate(widgets) if item["id"] == "title"
    )
    widgets[parent_index], widgets[child_index] = widgets[child_index], widgets[parent_index]
    with pytest.raises(RuntimeConstructionError, match="must precede its child"):
        instantiate_widget_forest(bad_order, models=graph.registry)

    wrong_roots = ConstructionPlan(deepcopy(source.value))
    wrong_roots.value["views"][0]["roots"] = ["title"]
    with pytest.raises(RuntimeConstructionError, match="do not match its planned roots"):
        instantiate_widget_forest(wrong_roots, models=graph.registry)
