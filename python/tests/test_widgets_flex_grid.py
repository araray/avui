"""Native Flex/Grid widget, factory, binding, and pipeline parity tests."""

from __future__ import annotations

import pytest

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Point, Rect, Size
from avui.data import WidgetBindingRegistry, make_property_adapter
from avui.layout import (
    Axis,
    FlexAlign,
    FlexItem,
    FlexJustify,
    GridPlacement,
    LayoutContext,
    LayoutEngine,
    LayoutEngineConfig,
    Length,
)
from avui.render import Canvas, FramePipeline, Painter
from avui.runtime import RuntimeQueue, VirtualClock
from avui.widget import (
    InvalidationClass,
    PropertyAssignStatus,
    PropertyError,
    Widget,
    WidgetConfig,
    WidgetRegistry,
    WidgetTree,
    WidgetTreeConfig,
)
from avui.widgets import (
    BASELINE_WIDGET_NAMES,
    FLEX_GRID_WIDGET_NAMES,
    Flex,
    Grid,
    Label,
    flex_grid_widget_registrations,
    register_baseline_widgets,
    register_flex_grid_widgets,
)


class Rows(Widget):
    def __init__(self, identifier: str, rows: list[str]) -> None:
        super().__init__(WidgetConfig(identifier, type_name="Rows"))
        self._rows = rows

    def on_measure(self, _context: LayoutContext, available: Size) -> Size:
        return Size(
            min(max((len(row) for row in self._rows), default=0), available.width),
            min(len(self._rows), available.height),
        )

    def on_paint(self, painter: Painter) -> None:
        for index, row in enumerate(self._rows):
            painter.write_text(
                Point(self.content_rect.origin.x, self.content_rect.origin.y + index),
                row,
                self.resolved_style(),
            )


def _canvas_rows(canvas: Canvas) -> list[str]:
    return [
        "".join(
            canvas.cell(Point(column, row)).grapheme
            for column in range(canvas.size.width)
        )
        for row in range(canvas.size.height)
    ]


def test_flex_widget_matches_native_geometry_and_identity() -> None:
    flex = Flex(WidgetConfig("flex"))
    assert flex.set_gap(1)
    assert flex.set_item(0, FlexItem(1, 1, FlexAlign.AUTO))
    assert flex.set_item(1, FlexItem(2, 1, FlexAlign.END))
    left = flex.add_child(Rows("left", ["LL"]))
    right = flex.add_child(Rows("right", ["RR"]))

    assert flex.measure(Size(12, 3)) == Size(5, 1)
    flex.arrange(Rect.from_xywh(0, 0, 12, 3))

    assert flex.type_name == "Flex"
    assert flex.style_role == "flex"
    assert left.arranged_rect == Rect.from_xywh(0, 0, 4, 3)
    assert right.arranged_rect == Rect.from_xywh(5, 2, 7, 1)


def test_grid_widget_matches_native_geometry_and_identity() -> None:
    grid = Grid(WidgetConfig("grid"))
    assert grid.set_columns([Length.cells(3), Length.fr(1)])
    assert grid.set_rows([Length.cells(1), Length.fr(1)])
    assert grid.set_gaps(1, 1)
    assert grid.set_placement(0, GridPlacement(0, 0, 1, 2))
    assert grid.set_placement(1, GridPlacement(1, 1, 1, 1))
    header = grid.add_child(Rows("header", ["HEAD"]))
    body = grid.add_child(Rows("body", ["BODY"]))

    assert grid.measure(Size(10, 4)) == Size(10, 4)
    grid.arrange(Rect.from_xywh(0, 0, 10, 4))

    assert grid.type_name == "Grid"
    assert grid.style_role == "grid"
    assert header.arranged_rect == Rect.from_xywh(0, 0, 10, 1)
    assert body.arranged_rect == Rect.from_xywh(4, 2, 6, 2)


def test_flex_properties_are_canonical_bounded_and_live() -> None:
    flex = Flex(WidgetConfig("flex"))
    assert flex.properties.property_names == (
        "align_items",
        "axis",
        "gap",
        "items",
        "justify",
        "loading",
        "spinner",
    )
    assert flex.properties.config_values() == {
        "align_items": "stretch",
        "axis": "horizontal",
        "gap": 0,
        "items": [],
        "justify": "start",
        "loading": False,
        "spinner": "dots",
    }
    assert flex.axis_property.invalidation is InvalidationClass.MEASURE
    assert flex.justify_property.invalidation is InvalidationClass.ARRANGE

    assert flex.properties.assign_config("axis", "vertical")
    assert flex.properties.assign_config("gap", 2)
    assert flex.properties.assign_config("justify", "space-between")
    assert flex.properties.assign_config("align_items", "center")
    assert flex.properties.assign_config(
        "items", [{"grow": 2}, {"shrink": 3, "align_self": "end"}]
    )
    assert flex.axis is Axis.VERTICAL
    assert flex.gap == 2
    assert flex.justify is FlexJustify.SPACE_BETWEEN
    assert flex.align_items is FlexAlign.CENTER
    assert flex.items == (
        FlexItem(2, 1, FlexAlign.AUTO),
        FlexItem(0, 3, FlexAlign.END),
    )
    assert flex.items_property.value_json() == [
        {"grow": 2, "shrink": 1, "align_self": "auto"},
        {"grow": 0, "shrink": 3, "align_self": "end"},
    ]

    before = flex.items
    with pytest.raises(PropertyError, match="unknown member"):
        flex.properties.assign_config("items", [{"basis": 2}])
    assert flex.items == before
    with pytest.raises(PropertyError, match=r"\[0, 10000\]"):
        flex.properties.assign_config("items", [{"grow": 10_001}])
    with pytest.raises(PropertyError, match="one of"):
        flex.properties.assign_config("align_items", "auto")
    with pytest.raises(PropertyError, match="signed 32-bit"):
        flex.set_gap(-1)
    with pytest.raises(ValueError, match="cannot be auto"):
        flex.set_align_items(FlexAlign.AUTO)
    with pytest.raises(ValueError, match="below 4096"):
        flex.set_item(4096, FlexItem())
    with pytest.raises(ValueError, match=r"\[0, 10000\]"):
        flex.set_items([FlexItem(10_001)])


def test_grid_properties_are_canonical_bounded_and_live() -> None:
    grid = Grid(WidgetConfig("grid"))
    assert grid.properties.property_names == (
        "column_gap",
        "columns",
        "loading",
        "placements",
        "row_gap",
        "rows",
        "spinner",
    )
    assert grid.properties.config_values() == {
        "column_gap": 0,
        "columns": [],
        "loading": False,
        "placements": [],
        "row_gap": 0,
        "rows": [],
        "spinner": "dots",
    }
    assert grid.rows_property.invalidation is InvalidationClass.MEASURE

    assert grid.properties.assign_config("rows", [1, "*"])
    assert grid.properties.assign_config("columns", ["cells(3)", "fill"])
    assert grid.properties.assign_config("row_gap", 1)
    assert grid.properties.assign_config("column_gap", 2)
    assert grid.properties.assign_config(
        "placements", [{"row": 0, "column": 1, "column_span": 2}]
    )
    assert grid.rows == (Length.cells(1), Length.fr(1))
    assert grid.columns == (Length.cells(3), Length.fill())
    assert grid.row_gap == 1 and grid.column_gap == 2
    assert grid.placements == (GridPlacement(0, 1, 1, 2),)
    assert grid.rows_property.value_json() == ["cells(1)", "*"]
    assert grid.placements_property.value_json() == [
        {"row": 0, "column": 1, "row_span": 1, "column_span": 2}
    ]

    before = grid.placements
    with pytest.raises(PropertyError, match="row and column are required"):
        grid.properties.assign_config("placements", [{"row": 0}])
    assert grid.placements == before
    with pytest.raises(PropertyError, match="unknown member"):
        grid.properties.assign_config(
            "placements", [{"row": 0, "column": 0, "area": "main"}]
        )
    with pytest.raises(PropertyError, match="positive"):
        grid.properties.assign_config(
            "placements", [{"row": 0, "column": 0, "row_span": 0}]
        )
    with pytest.raises(PropertyError, match="4096-track"):
        grid.properties.assign_config(
            "placements", [{"row": 4095, "column": 0, "row_span": 2}]
        )
    with pytest.raises(PropertyError, match="signed 32-bit"):
        grid.set_gaps(-1, 0)
    with pytest.raises(ValueError, match="4096-track"):
        grid.set_placement(0, GridPlacement(0, 4095, 1, 2))
    with pytest.raises(ValueError, match="below 4096"):
        grid.set_placement(4096, GridPlacement())


def test_flex_and_grid_clip_child_paint_to_container_content() -> None:
    flex = Flex(WidgetConfig("flex"))
    flex.add_child(Rows("wide", ["XXXXXXXX"]))
    flex.measure(Size(4, 1))
    flex.arrange(Rect.from_xywh(0, 0, 4, 1))
    canvas = Canvas(Size(4, 1))
    painter = Painter(canvas, canvas.bounds)

    flex.paint(painter)

    assert _canvas_rows(canvas) == ["XXXX"]
    assert painter.dropped_writes == 4


def test_flex_grid_factories_schemas_and_live_binding_are_staged() -> None:
    assert FLEX_GRID_WIDGET_NAMES == ("flex", "grid")
    registrations = flex_grid_widget_registrations()
    assert tuple(item.name for item in registrations) == FLEX_GRID_WIDGET_NAMES
    for registration in registrations:
        assert registration.child_container
        assert not registration.focusable
        assert registration.config_schema_document is not None

    registry = WidgetRegistry()
    assert register_flex_grid_widgets(registry).ok
    flex = registry.create("flex", WidgetConfig("factory-flex"))
    grid = registry.create("grid", WidgetConfig("factory-grid"))
    assert isinstance(flex, Flex)
    assert isinstance(grid, Grid)
    assert not register_flex_grid_widgets(registry).ok

    occupied = WidgetRegistry()
    assert occupied.add(registrations[1]).ok
    refused = register_flex_grid_widgets(occupied)
    assert not refused.ok
    assert occupied.lookup("flex") is None

    endpoints = WidgetBindingRegistry()
    endpoints.register_widget(flex.identifier, flex)
    endpoints.register_widget(grid.identifier, grid)
    endpoints.expose(
        flex.identifier, "items", make_property_adapter(flex.items_property)
    )
    endpoints.expose(
        grid.identifier,
        "placements",
        make_property_adapter(grid.placements_property),
    )
    flex_items = endpoints.property(flex.identifier, "items")
    placements = endpoints.property(grid.identifier, "placements")
    assert flex_items is not None and flex_items.type == "array"
    assert placements is not None and placements.type == "array"
    assert flex_items.assign([{"grow": 3}]) is PropertyAssignStatus.CHANGED
    assert placements.assign([{"row": 1, "column": 2}]) is PropertyAssignStatus.CHANGED
    assert flex.items == (FlexItem(3),)
    assert grid.placements == (GridPlacement(1, 2),)

    baseline = WidgetRegistry()
    assert register_baseline_widgets(baseline).ok
    assert baseline.names == BASELINE_WIDGET_NAMES
    assert "flex" not in baseline.names and "grid" not in baseline.names


def test_factory_created_flex_grid_tree_reaches_real_pipeline_golden() -> None:
    registry = WidgetRegistry()
    assert register_baseline_widgets(registry).ok
    assert register_flex_grid_widgets(registry).ok
    root = registry.create("grid", WidgetConfig("root"))
    toolbar = registry.create("flex", WidgetConfig("toolbar"))
    left = registry.create("label", WidgetConfig("left"))
    right = registry.create("label", WidgetConfig("right"))
    body = registry.create("label", WidgetConfig("body"))
    assert isinstance(root, Grid)
    assert isinstance(toolbar, Flex)
    assert isinstance(left, Label)
    assert isinstance(right, Label)
    assert isinstance(body, Label)

    root.properties.assign_config("rows", [2, 2])
    root.properties.assign_config("columns", [6, "fill"])
    root.properties.assign_config(
        "placements",
        [
            {"row": 0, "column": 0, "column_span": 2},
            {"row": 1, "column": 1},
        ],
    )
    toolbar.properties.assign_config("justify", "space-between")
    left.set_text("A")
    right.set_text("B")
    body.set_text("GRID")
    toolbar.add_child(left)
    toolbar.add_child(right)
    root.add_child(toolbar)
    root.add_child(body)

    size = Size(20, 4)
    backend = HeadlessBackend(HeadlessConfig(size))
    backend.initialize()
    pipeline = FramePipeline(backend, VirtualClock())
    queue = RuntimeQueue()
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            pipeline=pipeline,
            layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
        )
    )
    tree.mount_root(root)
    queue.drain()

    metrics = pipeline.render_frame()
    assert metrics is not None and metrics.commit_succeeded
    assert toolbar.arranged_rect == Rect.from_xywh(0, 0, 20, 2)
    assert left.arranged_rect == Rect.from_xywh(0, 0, 1, 2)
    assert right.arranged_rect == Rect.from_xywh(19, 0, 1, 2)
    assert body.arranged_rect == Rect.from_xywh(6, 2, 14, 2)
    assert _canvas_rows(backend.committed_canvas) == [
        "A                  B",
        "                    ",
        "      GRID          ",
        "                    ",
    ]
