"""Native Tabs lifecycle, focus, factory, binding, and pipeline tests."""

from __future__ import annotations

from itertools import count

import pytest

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.commands import CommandContext, CommandRegistry, CommandStatus
from avui.core import Point, Rect, Size, Visibility
from avui.data import WidgetBindingRegistry, make_property_adapter
from avui.events import EventRouter, hit_test
from avui.focus import FocusManager, ScopeConfig
from avui.layout import LayoutContext, LayoutEngine, LayoutEngineConfig
from avui.render import Canvas, FramePipeline, Painter
from avui.runtime import EventEmitter, RuntimeQueue, VirtualClock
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
    MAX_TAB_CHILDREN,
    TABS_WIDGET_NAMES,
    Label,
    ListView,
    ScrollView,
    Stack,
    Tabs,
    register_baseline_widgets,
    register_tabs_widgets,
    tabs_widget_registrations,
)


class Rows(Widget):
    def __init__(
        self,
        identifier: str,
        rows: list[str],
        *,
        focusable: bool = False,
    ) -> None:
        super().__init__(
            WidgetConfig(identifier, type_name="Rows", focusable=focusable)
        )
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


def test_tabs_measures_arranges_and_paints_only_the_active_page() -> None:
    tabs = Tabs(WidgetConfig("tabs"))
    first = tabs.add_child(Rows("first", ["AAAA"]))
    second = tabs.add_child(Rows("second", ["BBBBBB"]))

    assert tabs.measure(Size(8, 2)) == Size(4, 1)
    tabs.arrange(Rect.from_xywh(0, 0, 8, 2))
    assert tabs.type_name == "Tabs"
    assert tabs.style_role == "tabs"
    assert first.visibility is Visibility.VISIBLE
    assert second.visibility is Visibility.HIDDEN
    assert first.arranged_rect == Rect.from_xywh(0, 0, 8, 2)
    assert second.arranged_rect == Rect.from_xywh(0, 0, 0, 0)

    first_canvas = Canvas(Size(8, 2))
    first_painter = Painter(first_canvas, first_canvas.bounds)
    tabs.paint(first_painter)
    assert _canvas_rows(first_canvas) == ["AAAA    ", "        "]
    assert first_painter.dropped_writes == 0

    assert tabs.set_active_index(1)
    assert tabs.measure(Size(8, 2)) == Size(6, 1)
    tabs.arrange(Rect.from_xywh(0, 0, 8, 2))
    assert first.visibility is Visibility.HIDDEN
    assert second.visibility is Visibility.VISIBLE
    assert first.arranged_rect == Rect.from_xywh(0, 0, 0, 0)
    assert second.arranged_rect == Rect.from_xywh(0, 0, 8, 2)

    second_canvas = Canvas(Size(8, 2))
    tabs.paint(Painter(second_canvas, second_canvas.bounds))
    assert _canvas_rows(second_canvas) == ["BBBBBB  ", "        "]


def test_tabs_active_index_is_bounded_effective_and_wraps() -> None:
    tabs = Tabs(WidgetConfig("tabs"))
    assert MAX_TAB_CHILDREN == 4096
    assert tabs.properties.property_names == ("active_index", "loading", "spinner")
    assert tabs.properties.config_values() == {
        "active_index": 0,
        "loading": False,
        "spinner": "dots",
    }
    assert tabs.active_index_property.invalidation is InvalidationClass.MEASURE
    assert not tabs.activate_next()
    assert not tabs.activate_previous()

    assert tabs.set_active_index(3)
    assert tabs.active_index == 0
    children = [tabs.add_child(Rows(f"page-{index}", [str(index)])) for index in range(4)]
    assert tabs.active_index == 3
    assert [child.visibility for child in children] == [
        Visibility.HIDDEN,
        Visibility.HIDDEN,
        Visibility.HIDDEN,
        Visibility.VISIBLE,
    ]
    assert tabs.activate_next() and tabs.active_index == 0
    assert tabs.activate_previous() and tabs.active_index == 3

    with pytest.raises(PropertyError, match=r"\[0, 4095\]"):
        tabs.set_active_index(-1)
    with pytest.raises(PropertyError, match=r"\[0, 4095\]"):
        tabs.set_active_index(MAX_TAB_CHILDREN)
    with pytest.raises(PropertyError, match="child count"):
        tabs.set_active_index(4)
    with pytest.raises(PropertyError, match="expected int"):
        tabs.set_active_index(True)
    assert tabs.active_index == 3


def test_tabs_restores_each_pages_last_eligible_focus_target() -> None:
    sequence = count(1)
    clock = VirtualClock()
    emitter = EventEmitter(lambda: next(sequence), clock, "tabs-focus")
    focus = FocusManager(emitter)
    queue = RuntimeQueue()
    tree = WidgetTree(WidgetTreeConfig(queue, focus_manager=focus))

    tabs = Tabs(WidgetConfig("tabs"))
    first_page = Stack(WidgetConfig("page-one"))
    first_a = first_page.add_child(Rows("first-a", ["A"], focusable=True))
    first_b = first_page.add_child(Rows("first-b", ["B"], focusable=True))
    second_page = Stack(WidgetConfig("page-two"))
    second_a = second_page.add_child(Rows("second-a", ["C"], focusable=True))
    second_b = second_page.add_child(Rows("second-b", ["D"], focusable=True))
    tabs.add_child(first_page)
    tabs.add_child(second_page)
    tree.mount_root(tabs)
    queue.drain()
    tabs.measure(Size(8, 2))
    tabs.arrange(Rect.from_xywh(0, 0, 8, 2))

    focus.push_scope(ScopeConfig("main", tabs))
    assert focus.focused is first_a
    assert focus.request_focus(first_b, "test-page-one-history")
    assert tabs.set_active_index(1)
    assert focus.focused is second_a
    assert focus.request_focus(second_b, "test-page-two-history")
    assert tabs.set_active_index(0)
    assert focus.focused is first_b
    assert tabs.set_active_index(1)
    assert focus.focused is second_b

    tabs.measure(Size(8, 2))
    tabs.arrange(Rect.from_xywh(0, 0, 8, 2))
    assert tuple(node.identifier for node in focus.traversal_order) == (
        "second-a",
        "second-b",
    )
    hit = hit_test((tabs,), Point(0, 0))
    assert hit.target is second_a
    assert first_page.mounted and second_page.mounted
    assert first_page.visibility is Visibility.HIDDEN
    assert second_page.visibility is Visibility.VISIBLE


def test_tabs_view_commands_use_default_chords_and_disable_honestly() -> None:
    sequence = count(1)
    clock = VirtualClock()
    emitter = EventEmitter(lambda: next(sequence), clock, "tabs-commands")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    router.set_view_id_provider(lambda: "main")
    queue = RuntimeQueue()
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            command_registry=commands,
            focus_manager=focus,
            router=router,
        )
    )

    tabs = Tabs(WidgetConfig("tabs"))
    tabs.add_child(Rows("page-one", ["ONE"], focusable=True))
    tabs.add_child(Rows("page-two", ["TWO"], focusable=True))
    tree.mount_root(tabs)
    queue.drain()
    tabs.measure(Size(8, 2))
    tabs.arrange(Rect.from_xywh(0, 0, 8, 2))
    router.set_roots((tabs,))
    focus.push_scope(ScopeConfig("main", tabs))
    assert focus.focused is not None

    context = CommandContext(
        target=focus.focused,
        view_id="main",
        scope_id="main",
    )
    assert commands.is_enabled("view.next", context)
    switched = router.dispatch_input(
        emitter.emit(
            "input.key.pressed", {"key": "Ctrl+Tab", "repeat": False}
        )
    )
    assert switched.handled and tabs.active_index == 1
    assert focus.focused is not None and focus.focused.identifier == "page-two"

    returned = router.dispatch_input(
        emitter.emit(
            "input.key.pressed",
            {"key": "Ctrl+Shift+Tab", "repeat": False},
        )
    )
    assert returned.handled and tabs.active_index == 0
    assert focus.focused is not None and focus.focused.identifier == "page-one"
    direct = commands.invoke("view.next", None, context)
    assert direct.status is CommandStatus.COMPLETED
    assert direct.value == {"active_index": 1}
    assert tabs.set_active_index(0)

    second = tree.unmount("page-two")
    queue.drain()
    assert second is not None
    context.target = focus.focused
    disabled = commands.query_enablement("view.next", context)
    assert not disabled.enabled and "multiple views" in disabled.reason

    detached = tree.unmount("tabs")
    queue.drain()
    assert detached is tabs
    assert not commands.is_enabled("view.next", context)


def test_tabs_keeps_inactive_scroll_and_selection_state_mounted() -> None:
    tabs = Tabs(WidgetConfig("tabs"))
    scroll = ScrollView(WidgetConfig("scroll-page"))
    scroll.set_scroll_axes(False, True)
    scroll.scroll_to(0, 3)
    scroll.add_child(Rows("scroll-content", ["0", "1", "2", "3", "4"]))
    selection = ListView(WidgetConfig("selection-page"))
    assert selection.model.upsert({"id": "chosen", "text": "Chosen"})
    assert selection.toggle_selection()
    tabs.add_child(scroll)
    tabs.add_child(selection)

    queue = RuntimeQueue()
    tree = WidgetTree(WidgetTreeConfig(queue))
    tree.mount_root(tabs)
    queue.drain()
    assert tabs.set_active_index(1)
    assert tabs.set_active_index(0)

    assert scroll.mounted and selection.mounted
    assert scroll.requested_offset_y == 3
    assert selection.selection.contains("chosen")


def test_tabs_factory_schema_config_and_live_binding_are_staged() -> None:
    assert TABS_WIDGET_NAMES == ("tabs",)
    registrations = tabs_widget_registrations()
    assert tuple(item.name for item in registrations) == TABS_WIDGET_NAMES
    registration = registrations[0]
    assert registration.child_container
    assert not registration.focusable
    schema = registration.config_schema_document
    assert schema is not None
    assert "children" in schema["required"]
    assert schema["properties"]["children"] == {
        "type": "array",
        "minItems": 1,
        "maxItems": 4096,
    }
    assert schema["properties"]["slots"]["maxProperties"] == 0
    active_schema = schema["properties"]["active_index"]
    assert active_schema["default"] == 0
    assert active_schema["minimum"] == 0 and active_schema["maximum"] == 4095
    assert active_schema["x-avui-binding"] == "read-write"

    registry = WidgetRegistry()
    assert register_tabs_widgets(registry).ok
    created = registry.create("tabs", WidgetConfig("factory-tabs"))
    assert isinstance(created, Tabs)
    assert created.properties.assign_config("active_index", 1)
    created.add_child(Label(WidgetConfig("one")))
    created.add_child(Label(WidgetConfig("two")))
    assert created.active_index == 1
    assert not register_tabs_widgets(registry).ok

    endpoints = WidgetBindingRegistry()
    endpoints.register_widget(created.identifier, created)
    endpoints.expose(
        created.identifier,
        "active_index",
        make_property_adapter(created.active_index_property),
    )
    active = endpoints.property(created.identifier, "active_index")
    assert active is not None and active.type == "int"
    assert active.assign(0) is PropertyAssignStatus.CHANGED
    assert created.active_index == 0
    with pytest.raises(PropertyError, match="child count"):
        active.assign(2)
    assert created.active_index == 0

    baseline = WidgetRegistry()
    assert register_baseline_widgets(baseline).ok
    assert baseline.names == BASELINE_WIDGET_NAMES
    assert "tabs" not in baseline.names


def test_factory_created_tabs_switches_the_real_pipeline_atomically() -> None:
    registry = WidgetRegistry()
    assert register_baseline_widgets(registry).ok
    assert register_tabs_widgets(registry).ok
    root = registry.create("tabs", WidgetConfig("pages"))
    first = registry.create("label", WidgetConfig("first-page"))
    second = registry.create("label", WidgetConfig("second-page"))
    assert isinstance(root, Tabs)
    assert isinstance(first, Label)
    assert isinstance(second, Label)
    first.set_text("FIRST")
    second.set_text("SECOND")
    root.add_child(first)
    root.add_child(second)
    root.properties.assign_config("active_index", 1)

    size = Size(12, 2)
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
        )
    )
    tree.mount_root(root)
    queue.drain()

    first_metrics = pipeline.render_frame()
    assert first_metrics is not None and first_metrics.commit_succeeded
    assert _canvas_rows(backend.committed_canvas) == [
        "SECOND      ",
        "            ",
    ]
    assert first.arranged_rect == Rect.from_xywh(0, 0, 0, 0)
    assert second.arranged_rect == Rect.from_xywh(0, 0, 12, 2)

    assert root.set_active_index(0)
    clock.advance_ms(34)
    second_metrics = pipeline.render_frame()
    assert second_metrics is not None and second_metrics.commit_succeeded
    assert _canvas_rows(backend.committed_canvas) == [
        "FIRST       ",
        "            ",
    ]
    assert first.arranged_rect == Rect.from_xywh(0, 0, 12, 2)
    assert second.arranged_rect == Rect.from_xywh(0, 0, 0, 0)
    assert first.mounted and second.mounted and tree.mounted_count == 3
