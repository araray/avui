"""Live Python widget-forest construction from declarative plans (AVUI-ARCH-003)."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from avui.config import (
    ConstructionPlan,
    RuntimeConstructionError,
    core_widget_registry,
    instantiate_model_graph,
    instantiate_widget_forest,
    load_fully_validated_app,
)
from avui.core import Lifecycle, Size
from avui.data import MergePolicy, StreamModel
from avui.layout import Axis, DockEdge
from avui.widget import Widget, WidgetConfig, WidgetRegistry
from avui.widgets import (
    Dock,
    Label,
    ProgressBar,
    SplitPane,
    Stack,
    Table,
    TextView,
)


EXAMPLES = Path(__file__).parents[2] / "examples"

# Plugin-backed documents register their provider/widget types through a
# plugin (loaded by their own app tests with the plugin path); they are
# not standalone-validatable and are skipped here by name.
PLUGIN_BACKED = {"reference/hybrid_application/shell.yaml"}
FIXTURE_DOCS = {"trust-command.yaml"}


class ProbeLabel(Label):
    def __init__(
        self,
        config: WidgetConfig,
        events: list[str],
        *,
        fail_dispose: bool = False,
    ) -> None:
        super().__init__(config)
        self._events = events
        self._fail_dispose = fail_dispose

    def on_dispose(self) -> None:
        self._events.append(f"dispose:{self.identifier}")
        super().on_dispose()
        if self._fail_dispose:
            raise RuntimeError(f"dispose failed: {self.identifier}")


class ProbeStack(Stack):
    def __init__(
        self,
        config: WidgetConfig,
        events: list[str],
        *,
        fail_second_child: bool = False,
    ) -> None:
        super().__init__(config)
        self._events = events
        self._fail_second_child = fail_second_child

    def on_children_changed(self) -> None:
        if self._fail_second_child and len(self.children) == 2:
            raise RuntimeError("second child rejected")

    def on_dispose(self) -> None:
        self._events.append(f"dispose:{self.identifier}")


def _override_factory(
    registry: WidgetRegistry,
    name: str,
    factory: Any,
) -> None:
    registration = registry.lookup(name)
    assert registration is not None
    result = registry.add(
        replace(
            registration,
            configured_factory=factory,
            origin=f"test:{name}",
            override_existing=True,
        )
    )
    assert result.ok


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
        relative = path.relative_to(EXAMPLES).as_posix()  # skip sets are posix-spelled
        if relative in PLUGIN_BACKED or path.name in FIXTURE_DOCS:
            continue
        _graph, forest = _forest(_plan(path))
        counts[path.name] = len(forest.widget_ids)
        assert forest.views
        assert all(view.roots for view in forest.views)

    assert counts == {
        "arco.yaml": 23,
        "dashboard.yaml": 13,
        "disk_usage.yaml": 14,
        "disco.yaml": 38,
        "environment_browser.yaml": 13,
        "farol.yaml": 45,
        "git_activity.yaml": 13,
        "hello.yaml": 4,
        "live_stream.yaml": 14,
        "morning_briefing.yaml": 21,
        "process_monitor.yaml": 11,
        "travessia.yaml": 34,
        "user_accounts.yaml": 11,
    }


def test_preserves_container_models_properties_and_inert_stream_text() -> None:
    plan = _plan(EXAMPLES / "declarative" / "live_stream.yaml")
    application = plan.value["application"]
    assert isinstance(application, dict)
    graph = instantiate_model_graph(plan, application["id"])
    forest = instantiate_widget_forest(
        plan,
        models=graph.registry,
        builder_persistence={"event-table": {"columns": {"message": 17}}},
    )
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
    assert workspace.weights == (2, 3)
    assert workspace.minima == (28, 46)
    assert isinstance(progress, ProgressBar)
    assert progress.properties.find("min") is not None
    assert progress.properties.find("max") is not None
    assert isinstance(table, Table)
    assert table.model is graph.find("event-rows")
    assert table.capture_persistence_field("columns") == {"message": 17}
    assert isinstance(text, TextView)
    assert text.export_text == ""

    stream = graph.find("metric-log")
    assert isinstance(stream, StreamModel)
    outcome = stream.apply_merge(
        [{"tick": 1, "value": 42}, {"tick": 2, "value": 43}],
        MergePolicy.APPEND,
    )
    assert outcome.applied == 2
    assert text.export_text == ""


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


def test_late_factory_failure_disposes_earlier_widget_results() -> None:
    registry = core_widget_registry()
    events: list[str] = []
    created: list[ProbeLabel] = []

    def create_label(config: WidgetConfig) -> Widget:
        if config.id == "greeting":
            raise RuntimeError("label factory exploded")
        widget = ProbeLabel(config, events)
        created.append(widget)
        return widget

    _override_factory(registry, "label", create_label)

    with pytest.raises(RuntimeConstructionError, match="label factory exploded"):
        instantiate_widget_forest(_plan(EXAMPLES / "hello.yaml"), registry)

    assert events == ["dispose:title"]
    assert created[0].lifecycle is Lifecycle.DISPOSED
    assert created[0].parent is None


def test_rejected_current_factory_result_is_disposed() -> None:
    registry = core_widget_registry()
    events: list[str] = []
    created: list[ProbeLabel] = []

    def create_wrong_label(config: WidgetConfig) -> Widget:
        widget = ProbeLabel(
            replace(config, id=f"{config.id}-wrong"), events
        )
        created.append(widget)
        return widget

    _override_factory(registry, "label", create_wrong_label)

    with pytest.raises(RuntimeConstructionError, match="preserve the validated widget id"):
        instantiate_widget_forest(_plan(EXAMPLES / "hello.yaml"), registry)

    assert events == ["dispose:title-wrong"]
    assert created[0].lifecycle is Lifecycle.DISPOSED


def test_partial_attachment_failure_disposes_child_first_and_detaches() -> None:
    registry = core_widget_registry()
    events: list[str] = []
    labels: list[ProbeLabel] = []
    stacks: list[ProbeStack] = []

    def create_label(config: WidgetConfig) -> Widget:
        widget = ProbeLabel(config, events)
        labels.append(widget)
        return widget

    def create_stack(config: WidgetConfig) -> Widget:
        widget = ProbeStack(config, events, fail_second_child=True)
        stacks.append(widget)
        return widget

    _override_factory(registry, "label", create_label)
    _override_factory(registry, "stack", create_stack)

    with pytest.raises(RuntimeConstructionError, match="second child rejected"):
        instantiate_widget_forest(_plan(EXAMPLES / "hello.yaml"), registry)

    assert events == ["dispose:greeting", "dispose:title", "dispose:root"]
    assert stacks[0].children == ()
    assert all(widget.parent is None for widget in labels)
    assert all(widget.lifecycle is Lifecycle.DISPOSED for widget in [*labels, *stacks])


def test_construction_preserves_factory_and_disposal_failures() -> None:
    registry = core_widget_registry()
    events: list[str] = []
    created: list[ProbeLabel] = []

    def create_label(config: WidgetConfig) -> Widget:
        if config.id == "greeting":
            raise RuntimeError("late label failure")
        widget = ProbeLabel(config, events, fail_dispose=True)
        created.append(widget)
        return widget

    _override_factory(registry, "label", create_label)

    with pytest.raises(BaseExceptionGroup) as caught:
        instantiate_widget_forest(_plan(EXAMPLES / "hello.yaml"), registry)

    assert isinstance(caught.value.exceptions[0], RuntimeConstructionError)
    assert "late label failure" in str(caught.value.exceptions[0])
    assert isinstance(caught.value.exceptions[1], RuntimeError)
    assert "dispose failed: title" in str(caught.value.exceptions[1])
    assert events == ["dispose:title"]
    assert created[0].lifecycle is Lifecycle.DISPOSED


def test_widget_forest_close_is_child_first_idempotent_and_terminal() -> None:
    registry = core_widget_registry()
    events: list[str] = []

    def create_label(config: WidgetConfig) -> Widget:
        return ProbeLabel(config, events)

    def create_stack(config: WidgetConfig) -> Widget:
        return ProbeStack(config, events)

    _override_factory(registry, "label", create_label)
    _override_factory(registry, "stack", create_stack)
    forest = instantiate_widget_forest(
        _plan(EXAMPLES / "hello.yaml"), registry
    )
    widgets = [forest.find(identifier) for identifier in forest.widget_ids]

    forest.close()
    forest.close()

    assert forest.closed
    assert events == ["dispose:greeting", "dispose:title", "dispose:root"]
    assert all(
        widget is not None and widget.lifecycle is Lifecycle.DISPOSED
        for widget in widgets
    )


@pytest.mark.parametrize(
    ("mapping", "message"),
    [
        ("missing: avui.label", "existing column"),
        ("name: {code: invalid}", "nonempty renderer name"),
        ("name: avui.badge", "conflicts with column"),
    ],
)
def test_table_renderer_mapping_rejects_bad_names_and_conflicts(
    tmp_path: Path, mapping: str, message: str
) -> None:
    path = tmp_path / "renderers.yaml"
    path.write_text(
        """
schema: avui.app/v1
application: {name: Renderer, id: org.avui.test, profile: trusted}
models:
  venues:
    type: table
    key: name
    columns: [{key: name, name: Venue, type: string}]
views:
  main:
    children:
      - type: table
        id: display
        model: model:venues
        row_key: name
        columns: [{key: name, cell_renderer: avui.label}]
        renderers: {MAP}
""".replace("MAP", mapping),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeConstructionError, match=message):
        _forest(_plan(path))

def test_instance_style_scope_and_measurement_bounds(tmp_path: Path) -> None:
    path = tmp_path / "appearance.yaml"
    path.write_text(
        """
schema: avui.app/v1
application: {name: Style, id: com.example.avui, profile: trusted}
themes:
  - name: custom
    styles: {defaults: {bg: {n: 5}}}
views:
  main:
    children:
      - type: label
        id: title
        text: Trama
        style: {fg: {n: 2}, attrs: [bold]}
        constraints: {width: "cells(15)", min_height: 1}
        theme: theme:custom
""",
        encoding="utf-8",
    )
    plan = _plan(path)
    _, forest = _forest(plan)
    title = forest.find("title")
    assert title is not None and title.measure(Size(80, 8)).width == 15
    assert title.instance_style is not None
    scope = title.theme_scope()
    assert scope is not None and scope.name == "custom"
    config = plan.value["widgets"][0]["config"]
    for limits in ({"width": 15, "max_width": 3}, {"min_height": "fill"}):
        config["constraints"] = limits
        with pytest.raises(RuntimeConstructionError, match="constraints"):
            _forest(plan)


def test_table_conditions_compile_after_column_overrides(tmp_path: Path) -> None:
    path = tmp_path / "tide.yaml"
    path.write_text(
        """
schema: avui.app/v1
application: {name: Tide, id: org.avui.tide, profile: core}
views:
  main:
    children:
      - type: table
        id: readings
        columns: [{key: tide, header: Tide}]
        conditional_styles:
          - {column: tide, op: ge, value: 80, style: {fg: {n: 9}, attrs: [bold]}}
          - {column: tide, op: isnull, style: {attrs: [italic]}}
""",
        encoding="utf-8",
    )
    plan = _plan(path)
    _, forest = _forest(plan)
    table = forest.find("readings")
    assert isinstance(table, Table)
    assert table.inspect()["table"]["conditional_style_rules"] == 2
    rule = next(
        row["config"]["conditional_styles"][0]
        for row in plan.value["widgets"]
        if row["id"] == "readings"
    )
    original = rule.copy()
    for key, value, message in (
        ("column", "wind", "unknown table column"),
        ("op", "eval", "unknown table predicate"),
        ("op", "contains", "contains requires a string"),
        ("style", {}, "expected fg, bg or attrs"),
        ("script", "run", "unknown conditional style member"),
    ):
        rule.clear()
        rule.update(original)
        rule[key] = value
        with pytest.raises(RuntimeConstructionError, match=message):
            _forest(plan)
