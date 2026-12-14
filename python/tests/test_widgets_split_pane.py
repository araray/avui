"""Native SplitPane geometry, drag, factory, binding, and pipeline tests."""

from __future__ import annotations

from itertools import count

import pytest

from avui.backend import (
    CapabilityProfile,
    HeadlessBackend,
    HeadlessConfig,
    UnicodeCapabilities,
)
from avui.commands import CommandRegistry
from avui.core import Lifecycle, Point, Rect, Size
from avui.data import WidgetBindingRegistry, make_property_adapter
from avui.events import EventRouter
from avui.layout import Axis, LayoutContext, LayoutEngine, LayoutEngineConfig
from avui.render import Canvas, FramePipeline, Painter
from avui.runtime import Event, EventEmitter, RuntimeQueue, VirtualClock
from avui.style import GlyphSet, GlyphSetKind, StyleEngine, Theme, compile_theme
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
    MAX_SPLIT_CHILDREN,
    SPLIT_WIDGET_NAMES,
    Label,
    SplitPane,
    register_baseline_widgets,
    register_split_widgets,
    split_widget_registrations,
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
                Point(self.content_rect.left, self.content_rect.top + index),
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


def _light_style_engine() -> StyleEngine:
    theme = Theme(
        name="split-test",
        version="1",
        glyph_sets=[GlyphSet.ascii(), GlyphSet.light()],
        requested_glyph_set=GlyphSetKind.LIGHT,
    )
    compiled = compile_theme(theme)
    assert compiled.ok and compiled.theme is not None
    return StyleEngine(
        compiled.theme,
        CapabilityProfile(unicode=UnicodeCapabilities(utf8=True)),
    )


def _mouse(emitter: EventEmitter, event_type: str, x: int, y: int) -> Event:
    return emitter.emit(
        event_type,
        {
            "x": x,
            "y": y,
            "button": "left",
            "delta_x": 0,
            "delta_y": 0,
            "capture": False,
        },
    )


def test_split_pane_matches_native_geometry_paint_and_inspection() -> None:
    split = SplitPane(WidgetConfig("split"))
    assert split.set_weights([1, 1])
    assert split.set_minima([2, 2])
    first = split.add_child(Rows("first", ["A"]))
    second = split.add_child(Rows("second", ["B"]))

    assert split.measure(Size(13, 2)) == Size(3, 1)
    split.arrange(Rect.from_xywh(0, 0, 13, 2))
    assert split.type_name == "SplitPane"
    assert split.style_role == "splitpane"
    assert split.style_parts == ("divider",)
    assert first.arranged_rect == Rect.from_xywh(0, 0, 6, 2)
    assert second.arranged_rect == Rect.from_xywh(7, 0, 6, 2)
    assert split.arranged_extents == (6, 6)
    assert split.divider_rects == (Rect.from_xywh(6, 0, 1, 2),)

    canvas = Canvas(Size(13, 2))
    painter = Painter(canvas, canvas.bounds)
    split.paint(painter)
    assert _canvas_rows(canvas) == ["A     |B     ", "      |      "]
    assert painter.dropped_writes == 0

    inspected = split.inspect()
    assert inspected["split"] == {
        "axis": "horizontal",
        "weights": [1, 1],
        "minima": [2, 2],
        "extents": [6, 6],
        "dividers": [{"x": 6, "y": 0, "width": 1, "height": 2}],
    }
    assert split.capture_persistence_field("weights") == [1, 1]
    split.restore_persistence_field("weights", [3, 2])
    assert split.weights == (3, 2)
    assert len(split.persistence_fields) == 1
    assert split.persistence_fields[0].key == "weights"
    assert split.persistence_fields[0].type == "array"


def test_split_pane_vertical_layout_and_configuration_bounds() -> None:
    split = SplitPane(WidgetConfig("vertical"), Axis.VERTICAL)
    assert split.set_weights([9, 1])
    assert split.set_minima([2, 4])
    top = split.add_child(Rows("top", ["TOP"]))
    bottom = split.add_child(Rows("bottom", ["BOTTOM"]))
    split.measure(Size(7, 11))
    split.arrange(Rect.from_xywh(0, 0, 7, 11))
    assert top.arranged_rect == Rect.from_xywh(0, 0, 7, 6)
    assert bottom.arranged_rect == Rect.from_xywh(0, 7, 7, 4)
    assert split.divider_rects == (Rect.from_xywh(0, 6, 7, 1),)

    canvas = Canvas(Size(7, 11))
    split.paint(Painter(canvas, canvas.bounds))
    assert _canvas_rows(canvas)[6] == "-------"

    assert MAX_SPLIT_CHILDREN == 4096
    assert split.properties.property_names == (
        "axis",
        "loading",
        "minima",
        "spinner",
        "weights",
    )
    assert split.properties.config_values() == {
        "axis": "vertical",
        "loading": False,
        "minima": [2, 4],
        "spinner": "dots",
        "weights": [9, 1],
    }
    assert split.axis_property.invalidation is InvalidationClass.MEASURE
    assert split.set_axis(Axis.HORIZONTAL)
    assert split.axis is Axis.HORIZONTAL
    with pytest.raises(TypeError, match="Axis"):
        split.set_axis("vertical")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match=r"\[1, 1000000\]"):
        split.set_weights([0, 1])
    with pytest.raises(TypeError, match="integer"):
        split.set_weights([True, 1])
    with pytest.raises(ValueError, match=r"\[1, 1000000\]"):
        split.set_minima([1, 1_000_001])
    with pytest.raises(ValueError, match="4096"):
        split.set_weights([1] * 4097)
    with pytest.raises(PropertyError, match=r"\[1, 1000000\]"):
        split.properties.assign_config("minima", [0])


def test_split_pane_requires_regions_and_persists_resized_weights() -> None:
    for count_children in (0, 1):
        invalid = SplitPane(WidgetConfig(f"invalid-{count_children}"))
        if count_children:
            invalid.add_child(Rows("only", ["A"]))
        with pytest.raises(ValueError, match="at least two"):
            invalid.measure(Size(8, 2))
        with pytest.raises(ValueError, match="at least two"):
            invalid.arrange(Rect.from_xywh(0, 0, 8, 2))

    split = SplitPane(WidgetConfig("resizing"))
    split.set_minima([2, 3, 2])
    for identifier in ("first", "second", "third"):
        split.add_child(Rows(identifier, [identifier[0].upper()]))
    assert not split.resize_divider(0, 1)
    split.measure(Size(20, 2))
    split.arrange(Rect.from_xywh(0, 0, 20, 2))
    assert split.arranged_extents == (6, 6, 6)
    assert split.resize_divider(0, 3)
    assert split.weights == (9, 3, 6)
    assert split.weights_property.value_json() == [9, 3, 6]
    split.measure(Size(20, 2))
    split.arrange(Rect.from_xywh(0, 0, 20, 2))
    assert split.arranged_extents == (9, 3, 6)
    assert not split.resize_divider(0, 20)
    assert not split.resize_divider(3, 1)
    assert split.weights == (9, 3, 6)


def test_split_pane_pointer_drag_captures_and_cleans_up_on_unmount() -> None:
    clock = VirtualClock()
    sequence = count(1)
    emitter = EventEmitter(lambda: next(sequence), clock, "split-drag")
    commands = CommandRegistry(emitter)
    router = EventRouter(emitter, commands)
    queue = RuntimeQueue()
    tree = WidgetTree(WidgetTreeConfig(queue, router=router))

    split = SplitPane(WidgetConfig("split"))
    split.set_minima([2, 3])
    split.add_child(Rows("first", ["A"]))
    split.add_child(Rows("second", ["B"]))
    tree.mount_root(split)
    queue.drain()
    split.measure(Size(13, 2))
    split.arrange(Rect.from_xywh(0, 0, 13, 2))

    pressed = router.dispatch_input(_mouse(emitter, "input.mouse.pressed", 6, 0))
    assert pressed.handled and router.pointer_capture is split
    moved = router.dispatch_input(_mouse(emitter, "input.mouse.moved", 9, 8))
    released = router.dispatch_input(_mouse(emitter, "input.mouse.released", 9, 8))
    assert moved.handled and released.handled
    assert router.pointer_capture is None
    split.measure(Size(13, 2))
    split.arrange(Rect.from_xywh(0, 0, 13, 2))
    assert split.children[0].arranged_rect == Rect.from_xywh(0, 0, 9, 2)
    assert split.children[1].arranged_rect == Rect.from_xywh(10, 0, 3, 2)
    assert split.weights == (9, 3)

    router.dispatch_input(_mouse(emitter, "input.mouse.pressed", 9, 0))
    assert router.pointer_capture is split
    detached = tree.unmount("split")
    queue.drain()
    assert detached is split and router.pointer_capture is None


def test_split_pane_shutdown_exhausts_capture_and_handler_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = VirtualClock()
    sequence = count(1)
    emitter = EventEmitter(lambda: next(sequence), clock, "split-hostile")
    commands = CommandRegistry(emitter)
    router = EventRouter(emitter, commands)
    queue = RuntimeQueue()
    tree = WidgetTree(WidgetTreeConfig(queue, router=router))
    split = SplitPane(WidgetConfig("split"))
    split.add_child(Rows("first", ["A"]))
    split.add_child(Rows("second", ["B"]))
    tree.mount_root(split)
    queue.drain()
    split.measure(Size(13, 2))
    split.arrange(Rect.from_xywh(0, 0, 13, 2))
    pressed = router.dispatch_input(_mouse(emitter, "input.mouse.pressed", 6, 0))
    assert pressed.handled and router.pointer_capture is split

    handlers = tuple(split._router_handlers)
    release_capture = router.release_pointer_capture
    remove_handler = router.remove_handler
    calls: list[str] = []

    def preserve_for_widget_cleanup(_root: object) -> None:
        return None

    def hostile_release() -> None:
        calls.append("release")
        release_capture()
        raise RuntimeError("pointer capture release failed")

    def hostile_remove(identifier: int) -> bool:
        calls.append(f"handler:{identifier}")
        remove_handler(identifier)
        raise ValueError(f"handler {identifier} cleanup failed")

    monkeypatch.setattr(router, "notify_unmounted", preserve_for_widget_cleanup)
    monkeypatch.setattr(router, "release_pointer_capture", hostile_release)
    monkeypatch.setattr(router, "remove_handler", hostile_remove)
    with pytest.raises(BaseExceptionGroup, match="widget shutdown cleanup failed"):
        tree.shutdown_unmount_all()

    assert calls == ["release", *(f"handler:{identifier}" for identifier in handlers)]
    assert router.pointer_capture is None
    assert router._handlers == []
    assert split._router_handlers == []
    assert split._router is None
    assert split._dragging_divider is None
    assert split._drag_start_coordinate == 0
    assert split.lifecycle is Lifecycle.DISPOSED
    assert all(child.lifecycle is Lifecycle.DISPOSED for child in split.children)
    assert tree.roots == ()


def test_split_pane_factory_schema_config_and_live_binding_are_staged() -> None:
    assert SPLIT_WIDGET_NAMES == ("split",)
    registrations = split_widget_registrations()
    assert tuple(item.name for item in registrations) == SPLIT_WIDGET_NAMES
    registration = registrations[0]
    assert registration.child_container and not registration.focusable
    schema = registration.config_schema_document
    assert schema is not None and "children" in schema["required"]
    assert schema["properties"]["children"] == {
        "type": "array",
        "minItems": 2,
        "maxItems": 4096,
    }
    assert schema["properties"]["slots"]["maxProperties"] == 0
    assert schema["properties"]["axis"]["x-avui-binding"] == "write"
    assert schema["properties"]["weights"]["x-avui-binding"] == "write"
    assert schema["properties"]["minima"]["x-avui-binding"] == "write"

    registry = WidgetRegistry()
    assert register_split_widgets(registry).ok
    created = registry.create("split", WidgetConfig("factory-split"))
    assert isinstance(created, SplitPane)
    assert created.properties.assign_config("axis", "vertical")
    assert created.properties.assign_config("weights", [3, 1])
    assert created.properties.assign_config("minima", [2, 4])
    assert created.axis is Axis.VERTICAL
    assert created.weights == (3, 1) and created.minima == (2, 4)
    assert not register_split_widgets(registry).ok

    endpoints = WidgetBindingRegistry()
    endpoints.register_widget(created.identifier, created)
    endpoints.expose(
        created.identifier,
        "weights",
        make_property_adapter(created.weights_property),
    )
    weights = endpoints.property(created.identifier, "weights")
    assert weights is not None and weights.type == "array"
    assert weights.assign([5, 2]) is PropertyAssignStatus.CHANGED
    assert created.weights == (5, 2)
    with pytest.raises(PropertyError, match=r"\[1, 1000000\]"):
        weights.assign([0, 2])
    assert created.weights == (5, 2)

    baseline = WidgetRegistry()
    assert register_baseline_widgets(baseline).ok
    assert baseline.names == BASELINE_WIDGET_NAMES
    assert "split" not in baseline.names


def test_factory_created_split_pane_persists_resize_in_real_pipeline() -> None:
    registry = WidgetRegistry()
    assert register_baseline_widgets(registry).ok
    assert register_split_widgets(registry).ok
    root = registry.create("split", WidgetConfig("panes"))
    left = registry.create("label", WidgetConfig("left-pane"))
    right = registry.create("label", WidgetConfig("right-pane"))
    assert isinstance(root, SplitPane)
    assert isinstance(left, Label) and isinstance(right, Label)
    left.set_text("LEFT")
    right.set_text("RIGHT")
    root.add_child(left)
    root.add_child(right)

    size = Size(17, 3)
    backend = HeadlessBackend(HeadlessConfig(size))
    backend.initialize()
    clock = VirtualClock()
    pipeline = FramePipeline(backend, clock)
    queue = RuntimeQueue()
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            pipeline=pipeline,
            layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
            style_engine=_light_style_engine(),
        )
    )
    tree.mount_root(root)
    queue.drain()

    first_metrics = pipeline.render_frame()
    assert first_metrics is not None and first_metrics.commit_succeeded
    assert _canvas_rows(backend.committed_canvas) == [
        "LEFT    │RIGHT   ",
        "        │        ",
        "        │        ",
    ]
    assert root.arranged_extents == (8, 8)

    assert root.resize_divider(0, 3)
    clock.advance_ms(34)
    second_metrics = pipeline.render_frame()
    assert second_metrics is not None and second_metrics.commit_succeeded
    assert root.weights == (11, 5)
    assert root.arranged_extents == (11, 5)
    assert _canvas_rows(backend.committed_canvas) == [
        "LEFT       │RIGHT",
        "           │     ",
        "           │     ",
    ]
