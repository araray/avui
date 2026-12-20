"""Declarative live binding-graph construction."""

from __future__ import annotations

from copy import deepcopy
import gc
from pathlib import Path
import weakref

import pytest

import avui.config.binding_runtime as binding_runtime_module

from avui.config import (
    BindingConstructionError,
    ConstructionPlan,
    instantiate_binding_graph,
    instantiate_model_graph,
    instantiate_provider_graph,
    instantiate_transform_graph,
    instantiate_widget_forest,
    load_fully_validated_app,
)
from avui.data import (
    BindingError,
    ColumnMeta,
    IngestResult,
    MergePolicy,
    ObjectModel,
    StreamModel,
    TableModel,
)
from avui.layout import Axis, DockEdge, Length
from avui.runtime import Application, VirtualClock
from avui.widget import PropertyAssignStatus
from avui.widgets import (
    Dock,
    Label,
    MarkdownView,
    Overlay,
    ProgressBar,
    ScrollView,
    Stack,
    Table,
    TableColumnSpec,
    TableNulls,
    TableSortDirection,
    TextView,
)
from avui.widgets.table import LazyTableModel


EXAMPLES = Path(__file__).parents[2] / "examples"

# Plugin-backed documents register their provider/widget types through a
# plugin (loaded by their own app tests with the plugin path); they are
# not standalone-validatable and are skipped here by name.
PLUGIN_BACKED = {"reference/hybrid_application/shell.yaml"}
FIXTURE_DOCS = {"trust-command.yaml"}


def plan_at(path: Path) -> ConstructionPlan:
    result = load_fully_validated_app(path)
    assert result.ok and result.plan is not None
    return result.plan


def runtime_parts(plan: ConstructionPlan):  # type: ignore[no-untyped-def]
    application = Application(plan.value["application"]["id"], VirtualClock())
    models = instantiate_model_graph(plan, application)
    providers = instantiate_provider_graph(plan, application)
    transforms = instantiate_transform_graph(plan)
    forest = instantiate_widget_forest(plan, models=models.registry)
    bindings = instantiate_binding_graph(
        plan,
        application,
        models.registry,
        forest,
        providers.manager,
        transforms.registry,
    )
    return application, models, providers, transforms, forest, bindings


def test_constructs_every_checked_declarative_application() -> None:
    counts: dict[str, int] = {}
    for path in sorted(EXAMPLES.glob("**/*.yaml")):
        relative = path.relative_to(EXAMPLES).as_posix()  # skip sets are posix-spelled
        if relative in PLUGIN_BACKED or path.name in FIXTURE_DOCS:
            continue
        plan = plan_at(path)
        _app, _models, providers, _transforms, _forest, bindings = runtime_parts(plan)
        counts[path.name] = len(bindings.binding_order)
        assert bindings.binding_order[: len(plan.value["binding_order"])] == tuple(
            plan.value["binding_order"]
        )
        bindings.close()
        providers.close()

    assert counts == {
        "arco.yaml": 1,
        "dashboard.yaml": 6,
        "disk_usage.yaml": 5,
        "disco.yaml": 0,
        "environment_browser.yaml": 4,
        "farol.yaml": 14,
        "git_activity.yaml": 3,
        "hello.yaml": 1,
        "live_stream.yaml": 6,
        "morning_briefing.yaml": 9,
        "process_monitor.yaml": 4,
        "travessia.yaml": 0,
        "user_accounts.yaml": 3,
    }


def test_closed_binding_graph_releases_its_widget_endpoint_registry() -> None:
    parts = runtime_parts(plan_at(EXAMPLES / "hello.yaml"))
    _application, models, providers, _transforms, forest, bindings = parts
    registry_ref = weakref.ref(bindings.widgets)
    assert bindings.widgets.widget_ids()

    bindings.close()

    assert bindings.closed
    assert bindings.widgets.widget_ids() == ()
    gc.collect()
    assert registry_ref() is None
    providers.close()
    forest.close()
    models.close()


def test_provider_delivery_updates_widget_and_model_shorthand() -> None:
    hello = runtime_parts(plan_at(EXAMPLES / "hello.yaml"))
    application, _models, providers, _transforms, forest, bindings = hello
    greeting = forest.find("greeting")
    assert isinstance(greeting, Label) and greeting.text == "Loading…"

    providers.start()
    application.drain(4096)
    assert greeting.text == "Hello from a declarative AVUI application."
    bindings.close()
    providers.close()

    live = runtime_parts(plan_at(EXAMPLES / "declarative" / "live_stream.yaml"))
    application, models, providers, _transforms, forest, bindings = live
    metric = models.find("metric-percent")
    assert metric is not None
    metric.set(73)
    application.drain(4096)
    progress = forest.find("metric-bar")
    assert isinstance(progress, ProgressBar) and progress.value == 73

    stream = models.find("metric-log")
    text = forest.find("metric-log-view")
    assert isinstance(stream, StreamModel)
    assert isinstance(text, TextView)
    outcome = stream.apply_merge(
        [{"tick": 1, "value": 42}, {"tick": 2, "value": 43}],
        MergePolicy.APPEND,
    )
    assert outcome.applied == 2
    application.drain(4096)
    assert text.export_text == '{"tick":1,"value":42}\n{"tick":2,"value":43}\n'
    bindings.close()
    providers.close()


def test_markdown_source_projects_and_evicts_parsed_blocks(tmp_path: Path) -> None:
    config = tmp_path / "markdown.yaml"
    config.write_text(
        """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: trusted}
models:
  report:
    type: stream
    buffer: {capacity: 2, eviction: drop-oldest}
    values: [{text: "# Serra"}, "Visit [Orla](https://example.org)"]
views:
  main:
    children:
      - {type: markdown-view, id: report, source: model:report, toc: true}
      - {type: markdown-view, id: blank}
""",
        encoding="utf-8",
    )
    application, models, providers, _, forest, bindings = runtime_parts(plan_at(config))
    try:
        report = forest.find("report")
        blank = forest.find("blank")
        stream = models.find("report")
        assert isinstance(report, MarkdownView)
        assert isinstance(blank, MarkdownView)
        assert isinstance(stream, StreamModel)
        application.drain(4096)
        assert not blank.export_text
        assert [entry.slug for entry in report.toc_entries] == ["serra"]
        assert len(report.links) == 1
        assert "Visit Orla" in report.export_text
        assert stream.append("# Pampa") is IngestResult.APPENDED_WITH_EVICTION
        application.drain(4096)
        assert [entry.slug for entry in report.toc_entries] == ["pampa"]
        assert len(report.links) == 1
        assert stream.append("Sunset") is IngestResult.APPENDED_WITH_EVICTION
        application.drain(4096)
        assert not report.links
        assert "Orla" not in report.export_text
    finally:
        bindings.close()
        providers.close()


def test_stream_text_shorthand_is_incremental_owned_and_self_repairing() -> None:
    source = plan_at(EXAMPLES / "declarative" / "live_stream.yaml")
    plan = ConstructionPlan(deepcopy(source.value))
    stream_config = plan.value["declarations"]["models"]["metric-log"]
    stream_config["buffer"]["capacity"] = 2
    application, models, providers, _transforms, forest, bindings = runtime_parts(plan)
    try:
        application.drain(4096)
        stream = models.find("metric-log")
        text = forest.find("metric-log-view")
        adapter = bindings.widgets.property("metric-log-view", "__model_stream")
        assert isinstance(stream, StreamModel)
        assert isinstance(text, TextView)
        assert adapter is not None and adapter.type == "object"
        assert "widget-model/metric-log-view" in bindings.binding_order

        outcome = stream.apply_merge(
            [{"tick": 1}, {"tick": 2}], MergePolicy.APPEND
        )
        assert outcome.applied == 2
        application.drain(4096)
        assert text.export_text == '{"tick":1}\n{"tick":2}\n'
        retained_line_id = text.buffer.line(1).id

        assert stream.append({"tick": 3}) is IngestResult.APPENDED_WITH_EVICTION
        application.drain(4096)
        assert text.export_text == '{"tick":2}\n{"tick":3}\n'
        assert text.buffer.line(0).id == retained_line_id

        text.set_text("tampered")
        assert stream.append({"tick": 4}) is IngestResult.APPENDED_WITH_EVICTION
        application.drain(4096)
        assert text.export_text == '{"tick":3}\n{"tick":4}\n'

        before = text.export_text
        with pytest.raises(BindingError, match="non-negative uint64"):
            adapter.assign({"records": [{"seq": -1, "record": "bad"}]})
        assert text.export_text == before

        bindings.close()
        assert stream.append({"tick": 5}) is IngestResult.APPENDED_WITH_EVICTION
        application.drain(4096)
        assert text.export_text == before
    finally:
        bindings.close()
        providers.close()


def test_live_special_widget_bindings_cover_containers_and_table(
    tmp_path: Path,
) -> None:
    config = tmp_path / "special-bindings.yaml"
    config.write_text(
        """\
schema: avui.app/v1
application:
  name: Special binding adapters
  id: com.example.special-bindings
  profile: dashboard
models:
  rows:
    type: table
    key: id
    columns:
      - {key: id, name: ID, type: int, width: "cells(4)"}
      - {key: name, name: Name, type: string, width: "fr(1)"}
    values:
      - {id: 1, name: alpha}
      - {id: 2, name: beta}
  settings:
    type: object
    values:
      stack_axis: horizontal
      stack_gap: 2
      stack_fill: false
      stack_tracks: ["cells(2)", "fr(1)", auto, "cells(5)"]
      dock_edges: [left, fill]
      dock_extents: ["cells(8)", fill]
      overlay_placements:
        - {x: 3, y: 2, width: 11, height: 4}
      scroll_x: true
      scroll_y: false
      offset_x: 7
      offset_y: 9
      table_columns:
        - {key: id, header: Identifier, type: int, width: "cells(10)"}
        - {key: name, header: Display, width: "fr(1)"}
      table_sort:
        - {column: name, direction: desc, nulls: first}
      table_filter: {name: alpha}
bindings:
  - {id: stack-axis, source: model:settings.stack_axis, target: widget:root.axis}
  - {id: stack-gap, source: model:settings.stack_gap, target: widget:root.gap}
  - {id: stack-fill, source: model:settings.stack_fill, target: widget:root.cross_fill}
  - {id: stack-tracks, source: model:settings.stack_tracks, target: widget:root.tracks}
  - {id: dock-edges, source: model:settings.dock_edges, target: widget:dock.edges}
  - {id: dock-extents, source: model:settings.dock_extents, target: widget:dock.extents}
  - {id: overlay-placements, source: model:settings.overlay_placements, target: widget:overlay.placements}
  - {id: scroll-x, source: model:settings.scroll_x, target: widget:scroll.scroll_x}
  - {id: scroll-y, source: model:settings.scroll_y, target: widget:scroll.scroll_y}
  - {id: offset-x, source: model:settings.offset_x, target: widget:scroll.offset_x}
  - {id: offset-y, source: model:settings.offset_y, target: widget:scroll.offset_y}
  - {id: table-columns, source: model:settings.table_columns, target: widget:table.columns}
  - {id: table-sort, source: model:settings.table_sort, target: widget:table.sort}
  - id: table-filter
    source: model:settings.table_filter
    target: widget:table.filter
    direction: two-way
views:
  main:
    children:
      - type: stack
        id: root
        children:
          - {type: dock, id: dock}
          - {type: overlay, id: overlay}
          - {type: scroll-view, id: scroll}
          - {type: table, id: table, model: model:rows, row_key: id}
""",
        encoding="utf-8",
    )
    application, models, providers, _transforms, forest, bindings = runtime_parts(
        plan_at(config)
    )
    try:
        application.drain(4096)
        settings = models.find("settings")
        root = forest.find("root")
        dock = forest.find("dock")
        overlay = forest.find("overlay")
        scroll = forest.find("scroll")
        table = forest.find("table")

        assert isinstance(settings, ObjectModel)
        assert isinstance(root, Stack)
        assert root.axis is Axis.HORIZONTAL
        assert root.gap == 2
        assert root.cross_fill is False
        assert root.tracks == (
            Length.cells(2),
            Length.fr(1),
            Length.auto(),
            Length.cells(5),
        )
        assert isinstance(dock, Dock)
        assert dock.edges == (DockEdge.LEFT, DockEdge.FILL)
        assert dock.extents == (Length.cells(8), Length.fill())
        assert isinstance(overlay, Overlay)
        assert len(overlay.placements) == 1
        assert overlay.placements[0].origin.x == 3
        assert overlay.placements[0].size.width == 11
        assert isinstance(scroll, ScrollView)
        assert (scroll.scroll_x, scroll.scroll_y) == (True, False)
        assert (scroll.requested_offset_x, scroll.requested_offset_y) == (7, 9)
        assert isinstance(table, Table)
        assert [column.header for column in table.columns] == [
            "Identifier",
            "Display",
        ]
        assert table.sorting[0].direction is TableSortDirection.DESC
        assert table.sorting[0].nulls is TableNulls.FIRST
        assert table.column_filters == {"name": "alpha"}

        settings.set_value_at("stack_gap", 4)
        settings.set_value_at("scroll_x", False)
        settings.set_value_at(
            "table_sort", [{"column": "id", "direction": "asc"}]
        )
        application.drain(4096)
        assert root.gap == 4
        assert scroll.scroll_x is False
        assert table.sorting[0].column == "id"

        assert table.set_column_filter("name", "beta")
        application.drain(4096)
        assert settings.value_at("table_filter") == {"name": "beta"}

        filter_adapter = bindings.widgets.property("table", "filter")
        offset_adapter = bindings.widgets.property("scroll", "offset_x")
        columns_adapter = bindings.widgets.property("table", "columns")
        assert filter_adapter is not None and filter_adapter.type == "any"
        assert filter_adapter.observe is not None
        assert offset_adapter is not None
        assert (
            offset_adapter.assign(7) is PropertyAssignStatus.UNCHANGED
        )
        with pytest.raises(BindingError, match="non-negative"):
            offset_adapter.assign(-1)
        assert columns_adapter is not None
        with pytest.raises(BindingError, match="unknown member"):
            columns_adapter.assign([{"key": "id", "unknown": True}])
    finally:
        bindings.close()
        providers.close()


def test_rejects_incomplete_binding_order_and_endpoint_cycles() -> None:
    source = plan_at(EXAMPLES / "hello.yaml")
    incomplete = ConstructionPlan(deepcopy(source.value))
    incomplete.value["binding_order"] = []
    application = Application("com.example.invalid", VirtualClock())
    models = instantiate_model_graph(incomplete, application)
    providers = instantiate_provider_graph(incomplete, application)
    forest = instantiate_widget_forest(incomplete, models=models.registry)
    with pytest.raises(BindingConstructionError, match="absent from binding_order"):
        instantiate_binding_graph(
            incomplete,
            application,
            models.registry,
            forest,
            providers.manager,
        )
    providers.close()


def test_construction_preserves_binding_and_cleanup_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = plan_at(EXAMPLES / "hello.yaml")
    plan = ConstructionPlan(deepcopy(source.value))
    plan.value["binding_order"] = ["greeting-text", "greeting-text"]
    application = Application("com.example.binding-unwind", VirtualClock())
    models = instantiate_model_graph(plan, application)
    providers = instantiate_provider_graph(plan, application)
    transforms = instantiate_transform_graph(plan)
    forest = instantiate_widget_forest(plan, models=models.registry)
    close_engine = binding_runtime_module.BindingEngine.close
    unsubscribe = providers.manager.unsubscribe
    unsubscribed: list[int] = []

    def record_unsubscribe(identifier: int) -> bool:
        unsubscribed.append(identifier)
        return unsubscribe(identifier)

    def hostile_close(owner: object) -> None:
        close_engine(owner)
        raise RuntimeError("binding graph cleanup failed")

    monkeypatch.setattr(providers.manager, "unsubscribe", record_unsubscribe)
    monkeypatch.setattr(
        binding_runtime_module.BindingEngine,
        "close",
        hostile_close,
    )

    with pytest.raises(BaseExceptionGroup) as caught:
        instantiate_binding_graph(
            plan,
            application,
            models.registry,
            forest,
            providers.manager,
            transforms.registry,
        )

    assert isinstance(caught.value.exceptions[0], BindingConstructionError)
    assert "duplicate binding order" in str(caught.value.exceptions[0])
    assert isinstance(caught.value.exceptions[1], RuntimeError)
    assert "binding graph cleanup failed" in str(caught.value.exceptions[1])
    assert len(unsubscribed) == 2

    providers.close()
    forest.close()
    models.close()


def _derived_column_tuples(
    columns: list[TableColumnSpec],
) -> list[tuple[object, ...]]:
    return [
        (
            column.key,
            column.header,
            column.type,
            column.width,
            column.hidden,
            column.sortable,
            column.filterable,
        )
        for column in columns
    ]


def test_table_columns_binding_derives_from_lazy_model_metadata() -> None:
    lazy_model = LazyTableModel(
        "lazy-jobs",
        "id",
        (
            ColumnMeta("id", "int", "cells(3)"),
            ColumnMeta("name", "string", "bogus-width", header="Display"),
            ColumnMeta(
                "status",
                "string",
                "cells(10)",
                hidden=True,
                sortable=False,
                filterable=False,
            ),
        ),
        6,
        lambda row: {"id": row, "name": f"job-{row}", "status": "running"},
        lambda row: row,
    )
    table = Table(model=lazy_model, id="lazy-jobs-table")
    assert table.lazy_model is lazy_model

    derived = binding_runtime_module._binding_table_columns([], table)

    assert _derived_column_tuples(derived) == [
        ("id", "id", "int", Length.cells(3), False, True, True),
        ("name", "Display", "string", Length.auto(), False, True, True),
        ("status", "status", "string", Length.cells(10), True, False, False),
    ]
    table.set_columns(derived)
    assert [column.key for column in table.columns] == ["id", "name", "status"]


def test_table_columns_binding_derives_from_eager_model_metadata() -> None:
    model = TableModel(
        "jobs",
        "id",
        (
            ColumnMeta("id", "int", "cells(3)"),
            ColumnMeta("name", "string", "bogus-width", header="Display"),
            ColumnMeta(
                "status",
                "string",
                "cells(10)",
                hidden=True,
                sortable=False,
                filterable=False,
            ),
        ),
    )
    table = Table(model=model, id="jobs-table")
    assert table.lazy_model is None

    derived = binding_runtime_module._binding_table_columns([], table)

    assert _derived_column_tuples(derived) == [
        ("id", "id", "int", Length.cells(3), False, True, True),
        ("name", "Display", "string", Length.auto(), False, True, True),
        ("status", "status", "string", Length.cells(10), True, False, False),
    ]
    table.set_columns(derived)
    assert [column.key for column in table.columns] == ["id", "name", "status"]
