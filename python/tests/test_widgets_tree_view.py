"""TreeView runtime parity and staged integration (AVUI-WID-022/028..031)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.commands import CommandRegistry
from avui.core import Lifecycle, Point, Rect, Size
from avui.data import (
    ModelError,
    TreeModel,
    WidgetBindingRegistry,
    make_property_adapter,
)
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.layout import LayoutEngine, LayoutEngineConfig
from avui.render import Attr, Canvas, FramePipeline, Painter
from avui.runtime import Event, EventEmitter, RuntimeQueue, VirtualClock
from avui.widget import (
    PropertyAssignStatus,
    PropertyError,
    Widget,
    WidgetConfig,
    WidgetRegistry,
)
from avui.widget import WidgetTree, WidgetTreeConfig
from avui.widgets import (
    BASELINE_WIDGET_NAMES,
    MAX_BRANCH_MESSAGE_BYTES,
    MAX_TREE_LABEL_BYTES,
    TREE_WIDGET_NAMES,
    TreeBranchState,
    TreeView,
    register_baseline_widgets,
    register_tree_widgets,
    tree_widget_registrations,
)


def add(
    model: TreeModel,
    key: object,
    label: str,
    parent: object = None,
    *,
    has_children: object = None,
) -> None:
    node: dict[str, object] = {"id": key, "label": label}
    if has_children is not None:
        node["has_children"] = has_children
    assert model.add_node(node, parent)


def paint_rows(widget: Widget, size: Size) -> tuple[str, ...]:
    widget.measure(size)
    widget.arrange(Rect.from_xywh(0, 0, size.width, size.height))
    canvas = Canvas(size)
    widget.paint(Painter(canvas, canvas.bounds))
    return tuple(
        "".join(canvas.cell(Point(x, y)).grapheme for x in range(size.width))
        for y in range(size.height)
    )


@dataclass(slots=True)
class Harness:
    view: TreeView
    tree: WidgetTree
    queue: RuntimeQueue
    emitter: EventEmitter
    commands: CommandRegistry
    focus: FocusManager
    router: EventRouter
    widget_events: list[Event]
    diagnostics: list[str]

    def key(self, value: str) -> Event:
        return self.emitter.emit(
            "input.key.pressed",
            {"key": value, "text": None, "repeat": False},
        )

    def mouse(self, x: int, y: int) -> Event:
        return self.emitter.emit(
            "input.mouse.pressed",
            {
                "x": x,
                "y": y,
                "button": "left",
                "delta_x": 0,
                "delta_y": 0,
                "capture": False,
            },
        )


def fixture_model() -> TreeModel:
    model = TreeModel("nodes", "id")
    add(model, "root", "root")
    add(model, "alpha", "alpha", "root")
    add(model, "beta", "beta", "root")
    add(model, "other", "other")
    return model


def mounted(model: TreeModel, width: int = 24, height: int = 4) -> Harness:
    clock = VirtualClock()
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "tree-test")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    widget_events: list[Event] = []
    diagnostics: list[str] = []
    queue = RuntimeQueue()
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            command_registry=commands,
            focus_manager=focus,
            router=router,
            event_sink=widget_events.append,
            diagnostic_sink=diagnostics.append,
        )
    )
    view = TreeView(WidgetConfig("tree"), model)
    tree.mount_root(view)
    view.measure(Size(width, height))
    view.arrange(Rect.from_xywh(0, 0, width, height))
    focus.push_scope(ScopeConfig("main", view))
    queue.drain()
    assert focus.request_focus(view, "test") or focus.focused is view
    return Harness(
        view,
        tree,
        queue,
        emitter,
        commands,
        focus,
        router,
        widget_events,
        diagnostics,
    )


def test_shutdown_exhausts_handlers_and_model_cleanup_after_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = fixture_model()
    runtime = mounted(source)
    view = runtime.view
    command_handlers = tuple(view._command_handlers)
    router_handlers = tuple(view._router_handlers)
    remove_command = runtime.commands.remove_handler
    remove_router = runtime.router.remove_handler
    calls: list[str] = []

    def hostile_command(identifier: int) -> bool:
        calls.append(f"command:{identifier}")
        remove_command(identifier)
        raise RuntimeError(f"command {identifier} cleanup failed")

    def hostile_router(identifier: int) -> bool:
        calls.append(f"router:{identifier}")
        remove_router(identifier)
        raise ValueError(f"router {identifier} cleanup failed")

    monkeypatch.setattr(runtime.commands, "remove_handler", hostile_command)
    monkeypatch.setattr(runtime.router, "remove_handler", hostile_router)
    with pytest.raises(BaseExceptionGroup, match="widget shutdown cleanup failed"):
        runtime.tree.shutdown_unmount_all()

    assert calls == [
        *(f"command:{identifier}" for identifier in command_handlers),
        *(f"router:{identifier}" for identifier in router_handlers),
    ]
    assert runtime.commands._handlers == []
    assert runtime.router._handlers == []
    assert view._command_handlers == []
    assert view._router_handlers == []
    assert view._commands is None
    assert view._router is None
    assert view._model_subscription == 0
    assert source._observers == []
    assert view.lifecycle is Lifecycle.DISPOSED


def test_ascii_golden_expansion_cursor_and_selection_are_exact() -> None:
    model = TreeModel("nodes", "id")
    add(model, "root", "root")
    add(model, "a", "alpha", "root")
    add(model, "b", "beta", "root")
    view = TreeView(WidgetConfig("golden"), model)
    view.set_connectors("ascii")
    assert view.expand("root")
    assert view.toggle_selection()
    assert paint_rows(view, Size(16, 3)) == (
        "- root          ",
        "|-  alpha       ",
        "+-  beta        ",
    )

    canvas = Canvas(Size(16, 3))
    view.paint(Painter(canvas, canvas.bounds))
    attrs = canvas.cell(Point(0, 0)).style.attrs
    assert attrs & Attr.REVERSE
    assert attrs & Attr.UNDERLINE
    assert view.style_parts == (
        "connector",
        "disclosure",
        "cursor",
        "selected",
        "branch-loading",
        "branch-error",
    )


def test_keyboard_commands_and_disclosure_pointer_converge() -> None:
    harness = mounted(fixture_model())
    view = harness.view
    assert view.cursor_key == "root"

    harness.router.dispatch_input(harness.key("Right"))
    assert view.is_expanded("root")
    assert harness.widget_events[-1].type == "tree.node_expanded"
    harness.router.dispatch_input(harness.key("Right"))
    assert view.cursor_key == "alpha"
    harness.router.dispatch_input(harness.key("Space"))
    assert view.selection.contains("alpha")
    assert harness.widget_events[-1].type == "tree.selection_changed"
    harness.router.dispatch_input(harness.key("Left"))
    assert view.cursor_key == "root"

    assert view.move_cursor_edge(True)
    assert view.cursor_key == "other"
    harness.router.dispatch_input(harness.mouse(0, 0))
    assert not view.is_expanded("root")
    assert view.cursor_key == "other"
    assert harness.widget_events[-1].type == "tree.node_collapsed"


def test_stable_keys_survive_moves_and_removed_keys_are_pruned() -> None:
    model = fixture_model()
    harness = mounted(model)
    view = harness.view
    assert view.expand("root")
    assert view.move_cursor(1)
    assert view.cursor_key == "alpha"
    assert view.toggle_selection()

    assert model.move_node("alpha")
    assert view.cursor_key == "alpha"
    assert view.selection.contains("alpha")
    assert view.visible_node_count == 4

    assert model.remove_node("alpha") == 1
    assert not view.selection.contains("alpha")
    assert view.cursor_key is not None and view.cursor_key != "alpha"


def test_lazy_loading_error_retry_completion_and_empty_leaf_are_scoped() -> None:
    model = TreeModel("remote", "id")
    add(model, "remote", "remote", has_children=True)
    add(model, "local", "local")
    view = TreeView(WidgetConfig("lazy"), model)
    view.set_lazy(True)
    view.set_connectors("ascii")

    assert view.expand("remote")
    assert view.branch_state("remote") is TreeBranchState.LOADING
    assert view.presentation_state.value == "normal"
    rows = paint_rows(view, Size(28, 2))
    assert "loading" in rows[0] and "local" in rows[1]

    assert view.fail_branch_load("remote", "network down\nretry")
    assert view.branch_state("remote") is TreeBranchState.ERROR
    assert view.branch_error("remote") == "network down retry"
    rows = paint_rows(view, Size(34, 2))
    assert "(error)" in rows[0] and "local" in rows[1]

    assert view.expand("remote")
    assert view.branch_state("remote") is TreeBranchState.LOADING
    assert view.complete_branch_load(
        "remote", [{"id": "child", "label": "loaded child"}]
    )
    assert view.branch_state("remote") is TreeBranchState.READY
    assert model.contains("child")
    assert view.visible_node_count == 3
    assert "loaded child" in paint_rows(view, Size(34, 3))[1]
    assert not view.fail_branch_load("remote", "late failure")

    add(model, "empty", "empty remote", has_children=True)
    assert view.expand("empty")
    assert view.complete_branch_load("empty", [])
    assert not view.is_expanded("empty")
    assert view.branch_state("empty") is TreeBranchState.READY
    assert not view.complete_branch_load("empty", [])


def test_invalid_lazy_completion_is_atomic_and_remains_retryable() -> None:
    model = TreeModel("remote", "id")
    add(model, "remote", "remote", has_children=True)
    view = TreeView(WidgetConfig("lazy-invalid"), model)
    view.set_lazy(True)
    assert view.expand("remote")
    before = model.version

    with pytest.raises(ModelError, match="duplicate"):
        view.complete_branch_load("remote", [{"id": "same"}, {"id": "same"}])
    assert model.version == before and model.children_of("remote") == ()
    assert view.branch_state("remote") is TreeBranchState.LOADING
    assert view.fail_branch_load("remote", "still failed")


def test_branch_failure_emits_one_sanitized_retryable_event() -> None:
    model = fixture_model()
    add(model, "remote", "remote", has_children=True)
    harness = mounted(model)
    harness.view.set_lazy(True)
    assert harness.view.expand("remote")
    assert harness.view.fail_branch_load("remote", "offline\nnow")
    failed = harness.widget_events[-1]
    assert failed.type == "tree.branch_error"
    assert failed.payload == {
        "key": "remote",
        "message": "offline now",
        "retryable": True,
    }
    assert harness.view.presentation_state.value == "normal"
    assert model.contains("other")


def test_external_children_resolve_a_pending_branch_without_global_state() -> None:
    model = TreeModel("external", "id")
    add(model, "remote", "remote", has_children=True)
    view = TreeView(WidgetConfig("external-view"), model)
    view.set_lazy(True)
    assert view.expand("remote")
    assert model.add_children("remote", [{"id": "child", "label": "arrived"}])
    assert view.branch_state("remote") is TreeBranchState.READY
    assert view.is_expanded("remote")
    assert view.visible_node_count == 2


def test_accessibility_uses_hierarchy_and_viewport_positions() -> None:
    harness = mounted(fixture_model(), 18, 2)
    view = harness.view
    assert view.expand("root")
    assert view.move_cursor_edge(True)
    inspected = view.inspect()
    assert inspected["accessibility"] == {
        "role": "tree",
        "set_size": 4,
        "items": [
            {
                "role": "treeitem",
                "key": "beta",
                "label": "beta",
                "level": 2,
                "position_in_set": 2,
                "set_size": 2,
                "selected": False,
                "cursor": False,
            },
            {
                "role": "treeitem",
                "key": "other",
                "label": "other",
                "level": 1,
                "position_in_set": 2,
                "set_size": 2,
                "selected": False,
                "cursor": True,
            },
        ],
    }
    assert tuple(field.key for field in view.persistence_fields) == (
        "expanded_keys",
        "selection_keys",
    )
    assert view.toggle_selection()
    assert view.capture_persistence_field("expanded_keys") == ["root"]
    assert view.capture_persistence_field("selection_keys") == ["other"]
    view.restore_persistence_field("expanded_keys", [])
    assert not view.is_expanded("root")
    view.restore_persistence_field("expanded_keys", ["root"])
    assert view.is_expanded("root")
    tree_view = inspected["tree_view"]
    assert tree_view["visible_range"] == {
        "first": 2,
        "count": 2,
        "overscan_first": 0,
        "overscan_count": 4,
    }


def test_large_projection_paint_and_accessibility_stay_viewport_bounded() -> None:
    model = TreeModel("large", "id")
    add(model, "root", "root")
    assert model.add_children(
        "root",
        [{"id": index, "label": f"row-{index}"} for index in range(100_000)],
    )
    view = TreeView(WidgetConfig("large-tree"), model)
    assert view.expand("root")
    assert view.visible_node_count == 100_001
    assert len(paint_rows(view, Size(18, 5))) == 5
    assert view.visible_range.count == 5
    assert view.visible_range.overscan_count == 7
    inspected = view.inspect()
    assert len(inspected["accessibility"]["items"]) == 5
    assert inspected["accessibility"]["set_size"] == 100_001


def test_properties_owned_model_labels_and_malformed_lazy_hint_are_total() -> None:
    view = TreeView(WidgetConfig("owned"), "slug")
    assert view.owns_model
    assert view.model.node_key_field == "slug"
    assert view.properties.property_names == (
        "animated_loading",
        "connectors",
        "indent",
        "lazy",
        "spinner",
    )
    with pytest.raises(PropertyError, match=r"\[1, 16\]"):
        view.set_indent(0)
    with pytest.raises(PropertyError, match=r"\[1, 16\]"):
        view.set_indent(17)
    with pytest.raises(PropertyError, match="expected auto"):
        view.set_connectors("sparkly")
    assert view.set_indent(16)
    assert view.set_connectors("double")
    assert view.indent == 16 and view.connectors == "double"
    assert view.inspect()["tree_view"]["effective_connectors"] == "ascii"

    malformed = TreeModel("malformed", "id")
    add(malformed, "leaf", "leaf", has_children="yes")
    guarded = TreeView(WidgetConfig("guarded"), malformed)
    guarded.set_lazy(True)
    assert not guarded.expand("leaf")
    assert paint_rows(guarded, Size(12, 1)) == ("  leaf      ",)


def test_labels_and_branch_messages_obey_grapheme_safe_byte_bounds() -> None:
    model = TreeModel("bounded", "id")
    add(model, "remote", "é" * (MAX_TREE_LABEL_BYTES // 2 + 4), has_children=True)
    view = TreeView(WidgetConfig("bounded-view"), model)
    view.set_lazy(True)
    assert view.expand("remote")
    assert view.fail_branch_load("remote", "é" * (MAX_BRANCH_MESSAGE_BYTES // 2 + 4))
    assert len(view.branch_error("remote").encode("utf-8")) == (
        MAX_BRANCH_MESSAGE_BYTES
    )
    paint_rows(view, Size(24, 1))
    label = view.inspect()["accessibility"]["items"][0]["label"]
    assert len(label.encode("utf-8")) == MAX_TREE_LABEL_BYTES


def test_staged_factory_schema_conflicts_and_baseline_are_independent() -> None:
    assert TREE_WIDGET_NAMES == ("tree-view",)
    registrations = tree_widget_registrations()
    assert len(registrations) == 1
    registration = registrations[0]
    assert registration.name == "tree-view"
    assert registration.focusable and not registration.child_container
    assert registration.origin == "core" and registration.state_version == 1
    assert registration.config_schema_document is not None

    registry = WidgetRegistry()
    assert register_tree_widgets(registry).ok
    created = registry.create("tree-view", WidgetConfig("created"))
    assert isinstance(created, TreeView) and created.owns_model
    refused = register_tree_widgets(registry)
    assert not refused.ok and registry.names == TREE_WIDGET_NAMES

    baseline = WidgetRegistry()
    assert register_baseline_widgets(baseline).ok
    assert baseline.names == BASELINE_WIDGET_NAMES
    assert "tree-view" not in baseline.names


@pytest.mark.parametrize(
    ("property_name", "assigned", "expected_type"),
    [
        ("lazy", True, "bool"),
        ("indent", 4, "int"),
        ("connectors", "ascii", "string"),
    ],
)
def test_tree_properties_use_live_widget_binding_adapters(
    property_name: str,
    assigned: Any,
    expected_type: str,
) -> None:
    view = TreeView(WidgetConfig(f"bound-{property_name}"))
    property = view.properties.find(property_name)
    assert property is not None
    adapter = make_property_adapter(property)
    widgets = WidgetBindingRegistry()
    widgets.register_widget(view.identifier, view)
    widgets.expose(view.identifier, property_name, adapter)
    resolved = widgets.property(view.identifier, property_name)
    assert resolved is not None and resolved.type == expected_type
    assert resolved.assign(assigned) is PropertyAssignStatus.CHANGED
    assert resolved.current() == assigned


def test_tree_factory_reaches_one_real_pipeline_frame_and_cleans_up() -> None:
    registry = WidgetRegistry()
    assert register_tree_widgets(registry).ok
    created = registry.create("tree-view", WidgetConfig("pipeline-tree"))
    assert isinstance(created, TreeView)
    add(created.model, "root", "root")
    add(created.model, "alpha", "alpha", "root")
    add(created.model, "beta", "beta", "root")
    created.set_connectors("ascii")
    assert created.expand("root")

    size = Size(16, 3)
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
    tree.mount_root(created)
    queue.drain()
    metrics = pipeline.render_frame()
    assert metrics is not None and metrics.commit_succeeded
    assert tuple(
        "".join(
            backend.committed_canvas.cell(Point(x, y)).grapheme
            for x in range(size.width)
        )
        for y in range(size.height)
    ) == (
        "- root          ",
        "|-  alpha       ",
        "+-  beta        ",
    )
    assert pipeline.render_frame() is None
    assert tree.unmount(created.identifier) is created
    assert tree.dispose(created)
    before = created.visible_node_count
    assert created.model.add_node({"id": "after", "label": "after"})
    assert created.visible_node_count == before


def test_preselected_child_keeps_its_parent_visible_when_first_arranged() -> None:
    model = TreeModel("nodes", "id")
    add(model, "root", "root")
    add(model, "child", "child", "root")
    view = TreeView(WidgetConfig("roster"), model)
    assert view.expand("root")
    assert view.move_cursor(1)
    assert "root" in paint_rows(view, Size(32, 3))[0]
    assert view.cursor_key == "child"
