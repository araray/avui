"""Native Frame widget, themed paint, factory, binding, and pipeline tests."""

from __future__ import annotations

import pytest

from avui.backend import (
    CapabilityProfile,
    HeadlessBackend,
    HeadlessConfig,
    UnicodeCapabilities,
)
from avui.core import Point, Rect, Size
from avui.data import WidgetBindingRegistry, make_property_adapter
from avui.layout import LayoutContext, LayoutEngine, LayoutEngineConfig
from avui.render import Canvas, FramePipeline, Painter
from avui.runtime import RuntimeQueue, VirtualClock
from avui.style import GlyphSet, GlyphSetKind, StyleEngine, Theme, compile_theme
from avui.widget import (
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
    FRAME_WIDGET_NAMES,
    MAX_FRAME_DECORATION_BYTES,
    MAX_FRAME_PADDING,
    Frame,
    Label,
    frame_widget_registrations,
    register_baseline_widgets,
    register_frame_widgets,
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
        name="frame-test",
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


def test_frame_decorates_and_insets_its_single_content_child() -> None:
    frame = Frame(WidgetConfig("frame"))
    assert frame.set_title("Title")
    assert frame.set_footer("Foot")
    assert frame.set_padding(1)
    content = frame.add_child(Rows("content", ["X"]))

    assert frame.measure(Size(12, 7)) == Size(9, 5)
    frame.arrange(Rect.from_xywh(0, 0, 12, 7))
    assert frame.type_name == "Frame"
    assert frame.style_role == "frame"
    assert frame.style_parts == ("border", "title", "footer")
    assert content.arranged_rect == Rect.from_xywh(2, 2, 8, 3)

    canvas = Canvas(Size(12, 7))
    painter = Painter(canvas, canvas.bounds)
    frame.paint(painter)
    assert _canvas_rows(canvas) == [
        "+ Title ---+",
        "|          |",
        "| X        |",
        "|          |",
        "|          |",
        "|          |",
        "+ Foot ----+",
    ]
    assert painter.dropped_writes == 0


def test_frame_preserves_collapsed_decoration_and_property_bounds() -> None:
    border = Frame(WidgetConfig("border"))
    border.arrange(Rect.from_xywh(0, 0, 4, 2))
    border_canvas = Canvas(Size(4, 2))
    border.paint(Painter(border_canvas, border_canvas.bounds))
    assert _canvas_rows(border_canvas) == ["+--+", "+--+"]

    dot = Frame(WidgetConfig("dot"))
    dot.arrange(Rect.from_xywh(0, 0, 1, 1))
    dot_canvas = Canvas(Size(1, 1))
    dot.paint(Painter(dot_canvas, dot_canvas.bounds))
    assert _canvas_rows(dot_canvas) == ["·"]

    assert MAX_FRAME_DECORATION_BYTES == 4096
    assert MAX_FRAME_PADDING == 4096
    assert dot.properties.property_names == (
        "footer",
        "loading",
        "padding",
        "spinner",
        "title",
    )
    assert dot.properties.config_values() == {
        "footer": "",
        "loading": False,
        "padding": 0,
        "spinner": "dots",
        "title": "",
    }
    assert dot.set_title("é" * 2048)
    with pytest.raises(PropertyError, match="4096-byte"):
        dot.set_title("é" * 2048 + "x")
    with pytest.raises(PropertyError, match=r"\[0, 4096\]"):
        dot.set_padding(-1)
    with pytest.raises(PropertyError, match=r"\[0, 4096\]"):
        dot.set_padding(4097)


def test_frame_runtime_layout_rejects_more_than_one_content_child() -> None:
    frame = Frame(WidgetConfig("frame"))
    frame.add_child(Rows("first", ["A"]))
    frame.add_child(Rows("second", ["B"]))
    with pytest.raises(ValueError, match="at most one"):
        frame.measure(Size(8, 3))
    with pytest.raises(ValueError, match="at most one"):
        frame.arrange(Rect.from_xywh(0, 0, 8, 3))


def test_frame_factory_schema_config_and_live_binding_are_staged() -> None:
    assert FRAME_WIDGET_NAMES == ("frame",)
    registrations = frame_widget_registrations()
    assert tuple(item.name for item in registrations) == FRAME_WIDGET_NAMES
    registration = registrations[0]
    assert registration.child_container
    assert not registration.focusable
    schema = registration.config_schema_document
    assert schema is not None
    assert "children" in schema["required"]
    children = schema["properties"]["children"]
    assert children["minItems"] == children["maxItems"] == 1
    assert schema["properties"]["slots"]["maxProperties"] == 0

    registry = WidgetRegistry()
    assert register_frame_widgets(registry).ok
    created = registry.create("frame", WidgetConfig("factory-frame"))
    assert isinstance(created, Frame)
    assert created.properties.assign_config("title", "Panel")
    assert created.properties.assign_config("footer", "ready")
    assert created.properties.assign_config("padding", 2)
    assert created.title == "Panel"
    assert created.footer == "ready"
    assert created.padding == 2
    assert created.content_rect == Rect()
    assert not register_frame_widgets(registry).ok

    endpoints = WidgetBindingRegistry()
    endpoints.register_widget(created.identifier, created)
    endpoints.expose(
        created.identifier,
        "title",
        make_property_adapter(created.title_property),
    )
    endpoints.expose(
        created.identifier,
        "padding",
        make_property_adapter(created.padding_property),
    )
    title = endpoints.property(created.identifier, "title")
    padding = endpoints.property(created.identifier, "padding")
    assert title is not None and title.type == "string"
    assert padding is not None and padding.type == "int"
    assert title.assign("Live") is PropertyAssignStatus.CHANGED
    assert padding.assign(1) is PropertyAssignStatus.CHANGED
    assert created.title == "Live" and created.padding == 1

    baseline = WidgetRegistry()
    assert register_baseline_widgets(baseline).ok
    assert baseline.names == BASELINE_WIDGET_NAMES
    assert "frame" not in baseline.names


def test_factory_created_themed_frame_reaches_real_pipeline_golden() -> None:
    registry = WidgetRegistry()
    assert register_baseline_widgets(registry).ok
    assert register_frame_widgets(registry).ok
    root = registry.create("frame", WidgetConfig("panel"))
    message = registry.create("label", WidgetConfig("message"))
    assert isinstance(root, Frame)
    assert isinstance(message, Label)
    root.properties.assign_config("title", "Status")
    root.properties.assign_config("footer", "ready")
    root.properties.assign_config("padding", 1)
    message.set_text("AVUI")
    root.add_child(message)

    size = Size(18, 5)
    backend = HeadlessBackend(HeadlessConfig(size))
    backend.initialize()
    pipeline = FramePipeline(backend, VirtualClock())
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

    metrics = pipeline.render_frame()
    assert metrics is not None and metrics.commit_succeeded
    assert message.arranged_rect == Rect.from_xywh(2, 2, 14, 1)
    assert _canvas_rows(backend.committed_canvas) == [
        "┌ Status ────────┐",
        "│                │",
        "│ AVUI           │",
        "│                │",
        "└ ready ─────────┘",
    ]
