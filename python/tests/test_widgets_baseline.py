"""Baseline Label and core container widget truth tables."""

from __future__ import annotations

import math

import pytest

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Lifecycle, Point, Rect, Size
from avui.data import MergePolicy
from avui.events import hit_test
from avui.layout import (
    Axis,
    DockEdge,
    EllipsisPlacement,
    LayoutContext,
    LayoutEngine,
    LayoutEngineConfig,
    Length,
)
from avui.render import (
    Attr,
    Canvas,
    Cursor,
    CursorShape,
    FramePipeline,
    OverlayOptions,
    Painter,
    RunOp,
)
from avui.runtime import RuntimeQueue, Scheduler, VirtualClock
from avui.widget import PropertyError, Widget, WidgetConfig, WidgetRegistry, WidgetTree
from avui.widget import WidgetTreeConfig
from avui.widgets import (
    BASELINE_WIDGET_NAMES,
    Button,
    Dock,
    Label,
    LabelAlign,
    ListView,
    MarqueeMode,
    Overlay,
    ProgressBar,
    ScrollView,
    Stack,
    Table,
    TextArea,
    TextInput,
    TextView,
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


class CapabilityRows(Rows):
    def __init__(
        self,
        identifier: str,
        rows: list[str],
        cursor: Cursor,
        title: str,
    ) -> None:
        super().__init__(identifier, rows)
        self._cursor_request = cursor
        self._title_request = title

    def cursor_request(self) -> Cursor | None:
        return self._cursor_request

    def title_request(self) -> str | None:
        return self._title_request


def canvas_row(canvas: Canvas, y: int) -> str:
    return "".join(canvas.cell(Point(x, y)).grapheme for x in range(canvas.size.width))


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


def test_animated_widgets_clear_timer_ownership_before_failed_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = VirtualClock()
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    tree = WidgetTree(WidgetTreeConfig(queue, scheduler=scheduler))
    label = Label(WidgetConfig("ticker"))
    label.set_text("abcdef")
    label.set_marquee(True)
    bar = ProgressBar(WidgetConfig("working"))
    bar.set_indeterminate(True)
    tree.mount_root(label)
    tree.mount_root(bar)
    queue.drain()
    label_timer = label._marquee_timer
    bar_timer = bar._animation_timer
    assert label_timer and bar_timer
    cancel = scheduler.cancel
    calls: list[int] = []

    def hostile_cancel(identifier: int) -> bool:
        calls.append(identifier)
        cancel(identifier)
        raise RuntimeError(f"timer {identifier} cleanup failed")

    monkeypatch.setattr(scheduler, "cancel", hostile_cancel)
    with pytest.raises(BaseExceptionGroup, match="widget shutdown cleanup failed"):
        tree.shutdown_unmount_all()

    assert calls == [bar_timer, label_timer]
    assert scheduler._timers == {}
    assert label._marquee_timer == 0
    assert label._marquee_scheduler is None
    assert bar._animation_timer == 0
    assert bar._animation_scheduler is None
    assert label.lifecycle is Lifecycle.DISPOSED
    assert bar.lifecycle is Lifecycle.DISPOSED
    assert tree.roots == ()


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
    scheduler.set_reduced_motion(False)
    assert label.marquee_armed and scheduler.pending_count == 1
    scheduler.set_reduced_motion(True)
    assert not label.marquee_armed and scheduler.pending_count == 0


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


# Covers AVUI-LAY-017: ScrollView clamps offsets to its own viewport.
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
    tree = WidgetTree(WidgetTreeConfig(queue, pipeline=pipeline, layout_engine=engine))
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


def test_all_baseline_factories_reach_one_real_pipeline_golden() -> None:
    registry = WidgetRegistry()
    assert register_baseline_widgets(registry).ok
    created = {
        name: registry.create(name, WidgetConfig(f"catalog-{name}"))
        for name in BASELINE_WIDGET_NAMES
    }

    root = created["stack"]
    dock = created["dock"]
    label = created["label"]
    list_view = created["list-view"]
    overlay = created["overlay"]
    progress = created["progress-bar"]
    scroll = created["scroll-view"]
    table = created["table"]
    text_area = created["text-area"]
    text_input = created["text-input"]
    text_view = created["text-view"]
    button = created["button"]
    assert isinstance(root, Stack)
    assert isinstance(dock, Dock)
    assert isinstance(label, Label)
    assert isinstance(list_view, ListView)
    assert isinstance(overlay, Overlay)
    assert isinstance(progress, ProgressBar)
    assert isinstance(scroll, ScrollView)
    assert isinstance(table, Table)
    assert isinstance(text_area, TextArea)
    assert isinstance(text_input, TextInput)
    assert isinstance(text_view, TextView)
    assert isinstance(button, Button)

    text_view.set_text("Log ready")
    dock.add_child(text_view)
    button.set_text("&Run")
    overlay.add_child(button)
    label.set_text("Scroll container")
    scroll.add_child(label)
    progress.set_label("Load")
    progress.set_value(65)
    assert list_view.model.upsert({"id": "alpha", "text": "Alpha item"})
    table.header_property.set(False)
    outcome = table.model.apply_merge([{"id": "row-1"}], MergePolicy.REPLACE)
    assert outcome.applied == 1 and outcome.malformed == 0
    text_area.set_text("Edit me")
    text_input.set_value("query")

    for child in (
        dock,
        overlay,
        scroll,
        progress,
        list_view,
        table,
        text_area,
        text_input,
    ):
        root.add_child(child)
    for index in range(len(root.children)):
        root.set_track(index, Length.cells(1))

    size = Size(32, 8)
    backend = HeadlessBackend(HeadlessConfig(size))
    backend.initialize()
    clock = VirtualClock()
    pipeline = FramePipeline(backend, clock)
    queue = RuntimeQueue()
    diagnostics: list[str] = []
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            pipeline=pipeline,
            layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
            diagnostic_sink=diagnostics.append,
        )
    )
    tree.mount_root(root)
    queue.drain()

    metrics = pipeline.render_frame()
    assert metrics is not None and metrics.commit_succeeded
    assert metrics.layout_passes == 2 and not metrics.layout_oscillated
    assert metrics.painter_dropped == 0
    assert tree.mounted_count == len(BASELINE_WIDGET_NAMES)
    assert (
        tuple(
            sorted(
                widget.identifier.removeprefix("catalog-") for widget in tree.preorder()
            )
        )
        == BASELINE_WIDGET_NAMES
    )
    assert diagnostics == []
    assert tuple(
        canvas_row(backend.committed_canvas, y) for y in range(size.height)
    ) == (
        "Log ready                       ",
        "[Run]                           ",
        "Scroll container                ",
        "############Load 65#------------",
        "Alpha item                      ",
        "row-1                           ",
        "Edit me                         ",
        "query                           ",
    )
    assert pipeline.render_frame() is None

    tree.note_frame_committed()
    queue.drain()
    assert tree.close() == (root,)
    queue.drain()
    clock.advance(34)
    cleanup = pipeline.render_frame()
    assert cleanup is not None and cleanup.commit_succeeded
    assert all(
        canvas_row(backend.committed_canvas, y) == " " * size.width
        for y in range(size.height)
    )
    assert tree.dispose(root)


def test_widget_tree_overlay_integration_composes_routes_and_restores() -> None:
    size = Size(12, 3)
    backend = HeadlessBackend(HeadlessConfig(size))
    backend.initialize()
    clock = VirtualClock()
    pipeline = FramePipeline(backend, clock)
    queue = RuntimeQueue()
    router_roots: list[tuple[Widget, ...]] = []
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            pipeline=pipeline,
            layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
            router_roots_sink=lambda roots: router_roots.append(tuple(roots)),
        )
    )
    base_cursor = Cursor(Point(3, 0), CursorShape.BAR)
    overlay_cursor = Cursor(Point(1, 0), CursorShape.UNDERLINE)
    base = CapabilityRows("base", ["base"], base_cursor, "base-title")
    overlay = CapabilityRows("dialog", ["OV"], overlay_cursor, "overlay-title")
    tree.mount_root(base)
    tree.mount_owned_overlay_root(base, overlay, OverlayOptions(modal=True))
    queue.drain()

    metrics = pipeline.render_frame()
    assert metrics is not None and metrics.commit_succeeded
    assert pipeline.overlay_count == 1
    assert canvas_row(backend.committed_canvas, 0) == "OVse        "
    assert not backend.committed_canvas.cell(Point(0, 0)).style.attrs & Attr.DIM
    assert backend.committed_canvas.cell(Point(2, 0)).style.attrs & Attr.DIM
    assert backend.recorded_frames[-1].cursor == overlay_cursor
    assert backend.current_title == "overlay-title"
    assert tuple(root.identifier for root in router_roots[-1]) == (
        "base",
        "dialog",
    )
    assert hit_test(router_roots[-1], Point(1, 0)).target is overlay

    assert tree.unmount("dialog") is overlay
    queue.drain()
    clock.advance(34)
    restored = pipeline.render_frame()
    assert restored is not None and restored.commit_succeeded
    assert restored.damage_rects == 1
    assert restored.damaged_area == size.width * size.height
    assert pipeline.overlay_count == 0
    assert canvas_row(backend.committed_canvas, 0) == "base        "
    assert backend.recorded_frames[-1].cursor == base_cursor
    assert backend.current_title == "base-title"
    assert tuple(root.identifier for root in router_roots[-1]) == ("base",)
    assert hit_test(router_roots[-1], Point(1, 0)).target is base

    assert tree.dispose(overlay)
    assert tree.close() == (base,)
    queue.drain()
    assert tree.dispose(base)


def test_baseline_registry_metadata_factories_and_atomic_preflight() -> None:
    registrations = baseline_widget_registrations()
    assert tuple(item.name for item in registrations) == BASELINE_WIDGET_NAMES
    assert all(
        item.origin == "core" and item.state_version == 1 for item in registrations
    )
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
