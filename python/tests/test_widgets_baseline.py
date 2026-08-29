"""Baseline Label and core container widget truth tables."""

from __future__ import annotations

import math

import pytest

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Point, Rect, Size
from avui.layout import (
    Axis,
    DockEdge,
    EllipsisPlacement,
    LayoutContext,
    LayoutEngine,
    LayoutEngineConfig,
    Length,
)
from avui.render import Canvas, FramePipeline, Painter, RunOp
from avui.runtime import RuntimeQueue, Scheduler, VirtualClock
from avui.widget import PropertyError, Widget, WidgetConfig, WidgetRegistry, WidgetTree
from avui.widget import WidgetTreeConfig
from avui.widgets import (
    BASELINE_WIDGET_NAMES,
    Dock,
    Label,
    LabelAlign,
    MarqueeMode,
    Overlay,
    ScrollView,
    Stack,
    baseline_widget_registrations,
    cell_window,
    ellipsize,
    register_baseline_widgets,
    truncate_graphemes,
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


def canvas_row(canvas: Canvas, y: int) -> str:
    return "".join(
        canvas.cell(Point(x, y)).grapheme for x in range(canvas.size.width)
    )


def paint_label(label: Label, width: int) -> str:
    label.measure(Size(width, 1))
    label.arrange(Rect.from_xywh(0, 0, width, 1))
    canvas = Canvas(Size(width, 1))
    label.paint(Painter(canvas, canvas.bounds))
    return canvas_row(canvas, 0)


def test_text_fitting_is_grapheme_and_cell_safe() -> None:
    combining = "a\u0301b"
    assert truncate_graphemes(combining, 1) == "a\u0301"
    assert ellipsize("abcdef", 4, EllipsisPlacement.END) == "abc…"
    assert ellipsize("abcdef", 4, EllipsisPlacement.START) == "…def"
    assert ellipsize("abcdef", 5, EllipsisPlacement.MIDDLE) == "ab…ef"
    assert ellipsize("界x", 1, None) == ""
    assert ellipsize("界x", 2, None) == "界"
    assert cell_window("界x", 1, 2) == " x"
    assert cell_window("界x", 0, 1) == " "


def test_label_paints_ellipsis_alignment_newline_and_cluster_limit() -> None:
    label = Label(WidgetConfig("label"))
    assert label.type_name == "Label"
    assert label.style_role == "label"
    label.set_text("abcdef")
    assert paint_label(label, 4) == "abc…"
    label.set_ellipsis(EllipsisPlacement.START)
    assert paint_label(label, 4) == "…def"
    label.set_ellipsis(EllipsisPlacement.MIDDLE)
    assert paint_label(label, 5) == "ab…ef"

    label.set_text("hi")
    label.set_align(LabelAlign.CENTER)
    assert paint_label(label, 6) == "  hi  "
    label.set_align(LabelAlign.RIGHT)
    assert paint_label(label, 6) == "    hi"

    label.set_align(LabelAlign.LEFT)
    label.set_text("first\nsecond")
    assert paint_label(label, 8) == "first…  "
    label.set_text("a\u0301b")
    label.set_max_length(1)
    assert paint_label(label, 2) == "a\u0301 "


def test_label_property_contract_validation_config_and_inspection() -> None:
    label = Label(WidgetConfig("label"))
    assert label.properties.property_names == (
        "align",
        "ellipsis",
        "marquee",
        "marquee_gap",
        "marquee_mode",
        "marquee_speed",
        "max_length",
        "selectable",
        "text",
    )
    assert not label.focusable
    label.set_selectable(True)
    assert label.focusable
    label.properties.assign_config("align", "right")
    label.properties.assign_config("ellipsis", "none")
    label.properties.assign_config("marquee_mode", "bounce")
    assert label.align is LabelAlign.RIGHT
    assert not label.ellipsis_enabled
    assert label.marquee_mode is MarqueeMode.BOUNCE

    with pytest.raises(PropertyError, match="negative"):
        label.set_max_length(-1)
    with pytest.raises(PropertyError, match="finite"):
        label.set_marquee_speed(math.inf)
    with pytest.raises(PropertyError, match="negative"):
        label.set_marquee_gap(-1)
    with pytest.raises(PropertyError, match="unknown"):
        label.properties.assign_config("align", "justify")

    label.set_text("full accessible name")
    label.set_max_length(4)
    inspected = label.inspect()
    assert inspected["accessible_name"] == "full accessible name"
    detail = inspected["label"]
    assert isinstance(detail, dict)
    assert detail["max_length"] == 4
    assert detail["selectable"] is True


def test_label_marquee_is_queue_driven_and_tracks_lifecycle() -> None:
    clock = VirtualClock()
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    tree = WidgetTree(WidgetTreeConfig(queue, scheduler=scheduler))
    label = Label(WidgetConfig("ticker"))
    label.set_text("abcdef")
    label.set_marquee(True)
    label.set_marquee_speed(2.2)
    tree.mount_root(label)
    label.measure(Size(3, 1))
    label.arrange(Rect.from_xywh(0, 0, 3, 1))

    assert label.marquee_offset == 0
    queue.drain()
    assert label.marquee_armed
    assert label.marquee_interval_ms == 333
    assert scheduler.pending_count == 1
    clock.advance(label.marquee_interval_ms)
    assert scheduler.run_due() == 1
    assert label.marquee_offset == 0
    queue.drain()
    assert label.marquee_offset == 1
    assert paint_label(label, 3) == "bcd"

    tree.suspend_all()
    queue.drain()
    assert not label.marquee_armed
    assert scheduler.pending_count == 0
    tree.resume_all()
    queue.drain()
    assert label.marquee_armed

    detached = tree.unmount("ticker")
    assert detached is label
    queue.drain()
    assert scheduler.pending_count == 0
    assert tree.dispose(label)


def test_label_reduced_motion_uses_static_end_ellipsis() -> None:
    clock = VirtualClock()
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    scheduler.set_reduced_motion(True)
    tree = WidgetTree(WidgetTreeConfig(queue, scheduler=scheduler))
    label = Label(WidgetConfig("still"))
    label.set_text("abcdef")
    label.set_marquee(True)
    label.set_ellipsis(None)
    tree.mount_root(label)
    queue.drain()
    assert not label.marquee_armed
    assert scheduler.pending_count == 0
    assert paint_label(label, 4) == "abc…"


def test_stack_dock_and_overlay_delegate_geometry() -> None:
    stack = Stack(WidgetConfig("stack"), Axis.HORIZONTAL)
    stack.set_gap(1)
    stack.set_track(0, Length.cells(3))
    stack.set_track(1, Length.fill())
    left = stack.add_child(Rows("left", ["L"]))
    right = stack.add_child(Rows("right", ["R"]))
    stack.measure(Size(10, 2))
    stack.arrange(Rect.from_xywh(0, 0, 10, 2))
    assert stack.type_name == "Stack" and stack.style_role == "stack"
    assert left.arranged_rect == Rect.from_xywh(0, 0, 3, 2)
    assert right.arranged_rect == Rect.from_xywh(4, 0, 6, 2)

    dock = Dock(WidgetConfig("dock"))
    dock.set_edge(0, DockEdge.TOP)
    dock.set_edge(1, DockEdge.FILL)
    dock.set_extent(0, Length.cells(1))
    bar = dock.add_child(Rows("bar", ["B"]))
    body = dock.add_child(Rows("body", ["X"]))
    dock.measure(Size(8, 4))
    dock.arrange(Rect.from_xywh(0, 0, 8, 4))
    assert bar.arranged_rect == Rect.from_xywh(0, 0, 8, 1)
    assert body.arranged_rect == Rect.from_xywh(0, 1, 8, 3)

    overlay = Overlay(WidgetConfig("overlay"))
    overlay.set_placement(0, Point(2, 1), Size(4, 2))
    panel = overlay.add_child(Rows("panel", ["PPPP", "PPPP"]))
    overlay.measure(Size(8, 4))
    overlay.arrange(Rect.from_xywh(0, 0, 8, 4))
    assert panel.arranged_rect == Rect.from_xywh(2, 1, 4, 2)


def test_container_setters_validate_and_fill_sparse_policy_entries() -> None:
    stack = Stack(WidgetConfig("stack"))
    stack.set_tracks(
        (track for track in (Length.cells(1), Length.auto()))  # type: ignore[arg-type]
    )
    assert stack.tracks == (Length.cells(1), Length.auto())
    stack.set_track(2, Length.fill())
    assert stack.tracks == (Length.cells(1), Length.auto(), Length.fill())
    with pytest.raises(ValueError, match="non-negative"):
        stack.set_gap(-1)
    with pytest.raises(TypeError, match="Length"):
        stack.set_tracks([Length.auto(), "bad"])  # type: ignore[list-item]

    dock = Dock(WidgetConfig("dock"))
    dock.set_edge(2, DockEdge.FILL)
    dock.set_extent(2, Length.cells(4))
    assert dock.edges == (DockEdge.TOP, DockEdge.TOP, DockEdge.FILL)
    assert dock.extents == (Length.auto(), Length.auto(), Length.cells(4))

    overlay = Overlay(WidgetConfig("overlay"))
    overlay.set_placement(1, Point(1, 2), Size(3, 4))
    assert overlay.placements[0].size == Size()
    assert overlay.placements[1].origin == Point(1, 2)


def test_scroll_view_retains_request_clamps_and_clips_paint() -> None:
    scroll = ScrollView(WidgetConfig("scroll"))
    scroll.set_scroll_axes(False, True)
    rows = scroll.add_child(Rows("rows", ["AAAA", "BBBB", "CCCC", "DDDD", "EEEE"]))
    scroll.scroll_to(0, 2)
    assert scroll.requested_offset_y == 2
    assert scroll.offset_y == 0
    scroll.measure(Size(4, 2))
    scroll.arrange(Rect.from_xywh(0, 0, 4, 2))
    assert scroll.type_name == "Scroll-view"
    assert rows.arranged_rect == Rect.from_xywh(0, -2, 4, 5)
    assert scroll.offset_y == 2
    assert scroll.viewport == Size(4, 2)
    assert scroll.content_extent == Size(4, 5)

    canvas = Canvas(Size(4, 2))
    painter = Painter(canvas, canvas.bounds)
    scroll.paint(painter)
    assert canvas_row(canvas, 0) == "CCCC"
    assert canvas_row(canvas, 1) == "DDDD"
    assert painter.dropped_writes == 12
    detail = scroll.inspect()["scroll"]
    assert isinstance(detail, dict)
    assert detail["offset_y"] == 2
    assert detail["viewport"] == {"width": 4, "height": 2}

    scroll.scroll_to(0, 99)
    scroll.arrange(Rect.from_xywh(0, 0, 4, 2))
    assert scroll.requested_offset_y == 99
    assert scroll.offset_y == 3


def test_scroll_view_gives_extra_visible_children_zero_extent() -> None:
    scroll = ScrollView(WidgetConfig("scroll"))
    first = scroll.add_child(Rows("first", ["A", "B"]))
    extra = scroll.add_child(Rows("extra", ["X"]))
    scroll.measure(Size(4, 2))
    scroll.arrange(Rect.from_xywh(0, 0, 4, 2))
    assert first.arranged_rect == Rect.from_xywh(0, 0, 4, 2)
    assert extra.arranged_rect == Rect.from_xywh(0, 0, 0, 0)


def test_native_label_and_stack_reach_the_real_frame_pipeline() -> None:
    backend = HeadlessBackend(HeadlessConfig(Size(8, 2)))
    backend.initialize()
    clock = VirtualClock()
    pipeline = FramePipeline(backend, clock)
    engine = LayoutEngine(LayoutEngineConfig(min_size=None))
    queue = RuntimeQueue()
    tree = WidgetTree(
        WidgetTreeConfig(queue, pipeline=pipeline, layout_engine=engine)
    )
    root = Stack(WidgetConfig("root"))
    label = Label(WidgetConfig("message"))
    label.set_text("hello")
    root.add_child(label)
    tree.mount_root(root)
    queue.drain()

    metrics = pipeline.render_frame()
    assert metrics is not None and metrics.commit_succeeded
    assert root.arranged_rect == Rect.from_xywh(0, 0, 8, 2)
    assert label.arranged_rect == Rect.from_xywh(0, 0, 8, 1)
    operation = backend.recorded_frames[-1].ops[0]
    assert isinstance(operation, RunOp)
    assert "".join(cell.grapheme for cell in operation.cells[:5]) == "hello"


def test_baseline_registry_metadata_factories_and_atomic_preflight() -> None:
    registrations = baseline_widget_registrations()
    assert tuple(item.name for item in registrations) == BASELINE_WIDGET_NAMES
    assert all(item.origin == "core" and item.state_version == 1 for item in registrations)
    assert all(item.config_schema_document is not None for item in registrations)
    by_name = {item.name: item for item in registrations}
    assert by_name["button"].focusable is True
    assert by_name["label"].focusable is False
    assert by_name["dock"].child_container is True

    registry = WidgetRegistry()
    result = register_baseline_widgets(registry)
    assert result.ok and registry.names == BASELINE_WIDGET_NAMES
    assert isinstance(registry.create("label", WidgetConfig("label")), Label)
    created_scroll = registry.create("scroll-view", WidgetConfig("scroll"))
    assert isinstance(created_scroll, ScrollView)
    assert created_scroll.type_name == "Scroll-view"

    duplicate = register_baseline_widgets(registry)
    assert not duplicate.ok
    assert len(registry) == len(BASELINE_WIDGET_NAMES)

    occupied = WidgetRegistry()
    existing = by_name["label"]
    assert occupied.add(existing).ok
    refused = register_baseline_widgets(occupied)
    assert not refused.ok
    assert occupied.names == ("label",)
