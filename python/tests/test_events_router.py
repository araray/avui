from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.commands import (
    CommandRegistry,
    CommandResult,
    HandlerTier,
    KeyBinding,
    KeymapLayer,
)
from avui.core import Availability, Enablement, Rect, Size, Visibility
from avui.events import (
    EventContext,
    EventRouter,
    PointerPolicy,
    hit_test,
)
from avui.focus import FocusManager, ScopeConfig, TrapState
from avui.input import parse_key_chord
from avui.layout import LayoutEngine, LayoutEngineConfig
from avui.render import FramePipeline
from avui.runtime import (
    Event,
    EventEmitter,
    EventEmitterOrigin,
    EventPhase,
    Scheduler,
    VirtualClock,
)
from avui.runtime import RuntimeQueue
from avui.core import Point
from avui.widget import Widget, WidgetConfig, WidgetTree, WidgetTreeConfig


@dataclass
class Node:
    identifier: str
    type_name: str = "Widget"
    focusable: bool = False
    tab_index: int = 0
    parent: Node | None = field(default=None, repr=False)
    children: list[Node] = field(default_factory=list, repr=False)
    mounted: bool = True
    visibility: Visibility = Visibility.VISIBLE
    enablement: Enablement = Enablement.ENABLED
    availability: Availability = Availability.AVAILABLE
    frame_rect: Rect = Rect()
    pointer_policy: PointerPolicy = PointerPolicy.AUTO
    clips_children: bool = True
    activation_command: str = ""
    redacts_text_input: bool = False
    pointer_hovered: bool = False

    @property
    def address(self) -> str:
        return f"avui://app/test/view/main/widget/{self.identifier}"

    def add(self, child: Node) -> Node:
        child.parent = self
        self.children.append(child)
        return child

    def set_pointer_hovered(self, hovered: bool) -> bool:
        changed = self.pointer_hovered != hovered
        self.pointer_hovered = hovered
        return changed


class Harness:
    def __init__(self, *, max_depth: int = 16) -> None:
        self.clock = VirtualClock()
        self.seq = 0

        def next_seq() -> int:
            self.seq += 1
            return self.seq

        self.emitter = EventEmitter(
            next_seq,
            self.clock,
            "runtime",
            EventEmitterOrigin.APPLICATION,
        )
        self.commands = CommandRegistry(self.emitter)
        self.focus = FocusManager(self.emitter)
        self.router = EventRouter(self.emitter, self.commands, max_depth=max_depth)
        self.journal: list[Event] = []
        self.diagnostics: list[str] = []
        self.commands.set_event_sink(self.journal.append)
        self.router.set_journal(self.journal.append)
        self.router.set_diagnostic_sink(self.diagnostics.append)
        self.router.set_focus_manager(self.focus)
        self.router.set_view_id_provider(lambda: "main")

        self.root = Node("root", "View", frame_rect=Rect.from_xywh(0, 0, 40, 10))
        self.panel = self.root.add(
            Node("panel", "View", frame_rect=Rect.from_xywh(0, 0, 20, 10))
        )
        self.editor = self.panel.add(
            Node(
                "editor",
                "TextInput",
                focusable=True,
                frame_rect=Rect.from_xywh(2, 2, 10, 3),
            )
        )
        self.router.set_roots((self.root,))
        self.focus.push_scope(ScopeConfig("main", self.root))
        self.journal.clear()

    def key(self, chord: str, *, repeat: bool = False) -> Event:
        return self.emitter.emit(
            "input.key.pressed",
            {"key": chord, "text": None, "repeat": repeat},
        )

    def mouse(self, event_type: str, x: int, y: int) -> Event:
        return self.emitter.emit(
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


# Covers AVUI-PERF-003: targeted routing walks only the ancestor path.
def test_capture_target_bubble_stop_and_final_flags() -> None:
    harness = Harness()
    order: list[str] = []

    def record(label: str):
        def handler(context: EventContext) -> None:
            order.append(f"{label}/{context.phase.value}")

        return handler

    harness.router.add_handler(harness.root, "user.ping", record("root"), capture=True)
    harness.router.add_handler(
        harness.panel, "user.ping", record("panel-cap"), capture=True
    )
    harness.router.add_handler(harness.panel, "user.ping", record("panel-bub"))
    harness.router.add_handler(harness.editor, "user.ping", record("editor"))
    final = harness.router.dispatch(harness.emitter.emit("user.ping"), harness.editor)
    assert order == [
        "root/capture",
        "panel-cap/capture",
        "editor/target",
        "panel-bub/bubble",
    ]
    assert not final.handled and not final.default_prevented

    harness.router.add_handler(
        harness.editor,
        "user.flags",
        lambda context: (context.mark_handled(), context.prevent_default()),
    )
    final = harness.router.dispatch(harness.emitter.emit("user.flags"), harness.editor)
    assert final.handled and final.default_prevented
    assert harness.journal[-1] == final

    stopped: list[str] = []

    def stop(context: EventContext) -> None:
        stopped.append("panel")
        context.stop_propagation()

    harness.router.add_handler(harness.panel, "user.stop", stop, capture=True)
    harness.router.add_handler(
        harness.editor, "user.stop", lambda _context: stopped.append("editor")
    )
    harness.router.dispatch(harness.emitter.emit("user.stop"), harness.editor)
    assert stopped == ["panel"]


def test_handler_mutation_uses_a_stable_phase_snapshot() -> None:
    harness = Harness()
    try:
        harness.router.add_handler(harness.editor, "", lambda _context: None)
    except ValueError as error:
        assert "pattern must be non-empty" in str(error)
    else:
        raise AssertionError("empty event pattern was accepted")
    try:
        harness.router.add_handler(
            harness.editor, "user.ping", None  # type: ignore[arg-type]
        )
    except TypeError as error:
        assert "handler must be callable" in str(error)
    else:
        raise AssertionError("empty event handler was accepted")

    seen: list[str] = []
    second = 0
    mutated = False

    def first(_context: EventContext) -> None:
        nonlocal mutated
        seen.append("first")
        if not mutated:
            mutated = True
            assert harness.router.remove_handler(second)
            harness.router.add_handler(
                harness.editor,
                "user.ping",
                lambda _late_context: seen.append("late"),
            )

    harness.router.add_handler(harness.editor, "user.ping", first)
    second = harness.router.add_handler(
        harness.editor,
        "user.ping",
        lambda _context: seen.append("second"),
    )

    harness.router.dispatch(harness.emitter.emit("user.ping"), harness.editor)
    assert seen == ["first", "second"]
    seen.clear()
    harness.router.dispatch(harness.emitter.emit("user.ping"), harness.editor)
    assert seen == ["first", "late"]


def test_single_callback_slots_can_detach_themselves_safely() -> None:
    harness = Harness()
    try:
        harness.router.set_default_key_handler("", lambda _context: True)
    except ValueError as error:
        assert "type name must be non-empty" in str(error)
    else:
        raise AssertionError("empty default key handler type was accepted")

    default_calls = 0

    def default(_context: EventContext) -> bool:
        nonlocal default_calls
        harness.router.set_default_key_handler("TextInput", None)
        default_calls += 1
        return True

    harness.router.set_default_key_handler("TextInput", default)
    assert harness.router.dispatch(harness.key("F2"), harness.editor).handled
    assert not harness.router.dispatch(harness.key("F2"), harness.editor).handled
    assert default_calls == 1

    journal_calls = 0

    def journal(_event: Event) -> None:
        nonlocal journal_calls
        harness.router.set_journal(None)
        journal_calls += 1

    harness.router.set_journal(journal)
    harness.router.dispatch_direct(harness.emitter.emit("user.ping"))
    harness.router.dispatch_direct(harness.emitter.emit("user.ping"))
    assert journal_calls == 1

    diagnostic_calls = 0

    def diagnostic(_message: str) -> None:
        nonlocal diagnostic_calls
        harness.router.set_diagnostic_sink(None)
        diagnostic_calls += 1

    def fail(_context: EventContext) -> None:
        raise RuntimeError("boom")

    harness.router.set_diagnostic_sink(diagnostic)
    harness.router.add_handler(harness.editor, "user.boom", fail)
    harness.router.dispatch(harness.emitter.emit("user.boom"), harness.editor)
    assert diagnostic_calls == 1

    assert harness.commands.register_command("view.capture", "Capture view")
    view_ids: list[str] = []
    harness.commands.add_handler(
        "view.capture",
        HandlerTier.APPLICATION,
        "",
        None,
        lambda context: view_ids.append(context.view_id)
        or CommandResult.completed(),
    )
    harness.router.keymap.add_binding(
        KeyBinding(
            KeymapLayer.APPLICATION,
            parse_key_chord("F3"),
            command="view.capture",
            provenance="test",
        )
    )

    def view_id() -> str:
        harness.router.set_view_id_provider(None)
        return "main"

    harness.router.set_view_id_provider(view_id)
    harness.router.dispatch_input(harness.key("F3"))
    harness.router.dispatch_input(harness.key("F3"))
    assert view_ids == ["main", ""]


def test_keymap_default_unhandled_activation_repeat_and_emergency_order() -> None:
    harness = Harness()
    assert harness.commands.register_command("view.next", "Next")
    assert harness.commands.register_command("button.press", "Press")
    assert harness.commands.register_command("app.quit", "Quit")
    calls: list[str] = []
    for command_id in ("view.next", "button.press", "app.quit"):
        harness.commands.add_handler(
            command_id,
            HandlerTier.APPLICATION,
            "",
            None,
            lambda _context, selected=command_id: calls.append(selected)
            or CommandResult.completed(),
        )
    harness.router.keymap.add_binding(
        KeyBinding(
            KeymapLayer.APPLICATION,
            parse_key_chord("Ctrl+N"),
            command="view.next",
            provenance="test",
        )
    )
    harness.focus.request_focus(harness.editor, "test")
    assert harness.router.dispatch_input(harness.key("Ctrl+N")).handled
    assert calls == ["view.next"]

    def default(context: EventContext) -> bool:
        if context.event.payload["key"] == "Home":
            context.mark_handled()
            return True
        return False

    harness.router.set_default_key_handler("TextInput", default)
    assert harness.router.dispatch_input(harness.key("Home")).handled
    harness.journal.clear()
    assert not harness.router.dispatch_input(harness.key("F9")).handled
    assert any(event.type == "input.key.unhandled" for event in harness.journal)

    harness.editor.activation_command = "button.press"
    assert harness.router.dispatch_input(harness.key("Enter")).handled
    assert harness.router.dispatch_input(harness.key("Space", repeat=True)).handled
    assert calls.count("button.press") == 1

    harness.router.add_handler(
        harness.editor,
        "*",
        lambda _context: (_ for _ in ()).throw(RuntimeError("misbehaving")),
    )
    assert harness.router.dispatch_input(harness.key("F10")).handled
    assert calls[-1] == "app.quit"
    assert not any("misbehaving" in item for item in harness.diagnostics)


# Covers AVUI-RUN-011: a handler that recursively re-dispatches stays
# bounded and an exception in one handler is contained — user callbacks
# run without the router holding a lock across them.
def test_handler_exception_and_recursive_dispatch_are_contained() -> None:
    harness = Harness(max_depth=4)
    second: list[bool] = []
    harness.router.add_handler(
        harness.editor,
        "user.boom",
        lambda _context: (_ for _ in ()).throw(RuntimeError("kaboom")),
    )
    harness.router.add_handler(
        harness.editor, "user.boom", lambda _context: second.append(True)
    )
    harness.router.dispatch(harness.emitter.emit("user.boom"), harness.editor)
    assert second == [True]
    assert any(event.type == "widget.error" for event in harness.journal)
    assert any("kaboom" in item for item in harness.diagnostics)

    def recurse(_context: EventContext) -> None:
        harness.router.dispatch(harness.emitter.emit("user.spin"), harness.editor)

    harness.router.add_handler(harness.editor, "user.spin", recurse)
    harness.diagnostics.clear()
    harness.router.dispatch(harness.emitter.emit("user.spin"), harness.editor)
    assert harness.router.dispatch_depth == 0
    assert len(harness.diagnostics) == 1
    assert "4" in harness.diagnostics[0]


def test_hit_testing_respects_order_clipping_visibility_and_pointer_policy() -> None:
    harness = Harness()
    result = hit_test((harness.root,), Point(3, 3))
    assert result.target is harness.editor
    assert [node.identifier for node in result.chain] == ["root", "panel", "editor"]
    assert hit_test((harness.root,), Point(15, 8)).target is harness.panel

    harness.editor.frame_rect = Rect.from_xywh(2, 2, 0, 0)
    assert hit_test((harness.root,), Point(3, 3)).target is harness.panel
    harness.editor.frame_rect = Rect.from_xywh(2, 2, 10, 3)
    harness.panel.pointer_policy = PointerPolicy.NONE
    assert hit_test((harness.root,), Point(3, 3)).target is harness.root
    harness.panel.pointer_policy = PointerPolicy.CHILDREN_ONLY
    assert hit_test((harness.root,), Point(3, 3)).target is harness.editor
    assert hit_test((harness.root,), Point(15, 8)).target is harness.root
    harness.panel.pointer_policy = PointerPolicy.AUTO
    harness.panel.visibility = Visibility.HIDDEN
    assert hit_test((harness.root,), Point(3, 3)).target is harness.root

    overlay = Node("overlay", "Dialog", frame_rect=Rect.from_xywh(0, 0, 5, 5))
    assert hit_test((harness.root, overlay), Point(3, 3)).target is overlay


def test_pointer_capture_hover_cancel_and_click_activation_converge() -> None:
    harness = Harness()
    seen: list[str] = []
    harness.router.add_handler(
        harness.editor,
        "input.mouse.*",
        lambda context: seen.append(context.event.type),
    )
    harness.router.dispatch_input(harness.mouse("input.mouse.pressed", 3, 3))
    assert harness.router.pointer_capture is harness.editor
    harness.router.dispatch_input(harness.mouse("input.mouse.moved", 35, 9))
    assert seen == ["input.mouse.pressed", "input.mouse.moved"]
    assert not harness.editor.pointer_hovered and harness.root.pointer_hovered
    harness.router.dispatch_input(harness.mouse("input.mouse.released", 35, 9))
    assert harness.router.pointer_capture is None

    cancelled: list[bool] = []
    harness.router.add_handler(
        harness.editor,
        "input.mouse.released",
        lambda context: cancelled.append(
            bool(context.event.payload.get("capture_cancelled", False))
        ),
    )
    harness.editor.visibility = Visibility.VISIBLE
    harness.router.dispatch_input(harness.mouse("input.mouse.pressed", 3, 3))
    harness.editor.visibility = Visibility.HIDDEN
    harness.router.dispatch_input(harness.mouse("input.mouse.moved", 5, 5))
    assert harness.router.pointer_capture is None and cancelled == [True]

    harness.editor.visibility = Visibility.VISIBLE
    assert harness.commands.register_command("button.press", "Press")
    activations: list[str] = []
    harness.commands.add_handler(
        "button.press",
        HandlerTier.APPLICATION,
        "",
        None,
        lambda context: activations.append(context.trace_id)
        or CommandResult.completed(),
    )
    harness.editor.activation_command = "button.press"
    harness.router.dispatch_input(harness.mouse("input.mouse.pressed", 3, 3))
    harness.router.dispatch_input(harness.mouse("input.mouse.released", 3, 3))
    assert len(activations) == 1 and harness.focus.focused is harness.editor
    harness.router.dispatch_input(harness.mouse("input.mouse.pressed", 3, 3))
    harness.router.dispatch_input(harness.mouse("input.mouse.released", 30, 9))
    assert len(activations) == 1


def test_modal_outside_press_redaction_direct_phase_and_unmount_cleanup() -> None:
    harness = Harness()
    dialog = Node("dialog", "Dialog", frame_rect=Rect.from_xywh(10, 2, 10, 5))
    ok = dialog.add(
        Node("ok", "Button", focusable=True, frame_rect=Rect.from_xywh(11, 3, 4, 1))
    )
    harness.focus.push_scope(ScopeConfig("dialog", dialog, modal=True))
    assert harness.focus.trap_state is TrapState.TRAPPED
    final = harness.router.dispatch_input(
        harness.mouse("input.mouse.pressed", 3, 3)
    )
    assert final.handled and harness.focus.focused is ok
    assert harness.focus.trap_violations == 1

    harness.focus.pop_scope()
    harness.focus.request_focus(harness.editor, "test")
    harness.editor.redacts_text_input = True
    original = harness.emitter.emit("input.text", {"text": "secret"})
    routed = harness.router.dispatch_input(original)
    assert routed.payload["text"] == "secret"
    assert harness.journal[-1].payload["text"] == "[REDACTED]"
    direct = harness.router.dispatch_direct(harness.emitter.emit("widget.error"))
    assert direct.phase is EventPhase.DIRECT

    registration = harness.router.add_handler(
        harness.editor, "user.after", lambda _context: None
    )
    harness.router.dispatch_input(harness.mouse("input.mouse.pressed", 3, 3))
    harness.router.notify_unmounted(harness.panel)
    assert harness.router.pointer_capture is None
    assert harness.router.pointer_hover is None
    assert not harness.router.remove_handler(registration)


def test_widget_tree_wires_concrete_focus_router_commands_and_unmount() -> None:
    clock = VirtualClock()
    sequence = 0

    def next_seq() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(
        next_seq,
        clock,
        "runtime",
        EventEmitterOrigin.APPLICATION,
    )
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    journal: list[Event] = []
    router.set_journal(journal.append)
    diagnostics: list[str] = []
    tree = WidgetTree(
        WidgetTreeConfig(
            RuntimeQueue(),
            router=router,
            diagnostic_sink=diagnostics.append,
        )
    )
    root = tree.mount_root(Widget(WidgetConfig("root", type_name="View")))
    first = tree.mount(
        root,
        Widget(WidgetConfig("first", type_name="Button", focusable=True)),
    )
    second = tree.mount(
        root,
        Widget(WidgetConfig("second", type_name="Button", focusable=True)),
    )
    root.arrange(Rect.from_xywh(0, 0, 20, 2))
    first.arrange(Rect.from_xywh(0, 0, 10, 1))
    second.arrange(Rect.from_xywh(10, 0, 10, 1))
    focus.push_scope(ScopeConfig("main", root))
    assert tree.command_registry is commands
    assert tree.focus_manager is focus
    assert tree.focused_widget is first
    assert first.pseudo_state("focus")

    veto = router.add_handler(
        second,
        "focus.request",
        lambda context: context.prevent_default(),
    )
    assert not focus.request_focus(second, "test-veto")
    assert focus.focused is first
    assert router.remove_handler(veto)

    registration = router.add_handler(first, "user.after", lambda _context: None)
    assert tree.unmount("first") is first
    assert focus.focused is second
    assert tree.focused_widget is second
    assert not router.remove_handler(registration)

    assert commands.register_command("app.ping", "Ping")
    commands.add_handler(
        "app.ping",
        HandlerTier.APPLICATION,
        "",
        None,
        lambda _context: CommandResult.completed(),
    )
    commands.invoke("app.ping")
    assert [event.type for event in journal[-2:]] == [
        "command.invoked",
        "command.completed",
    ]
    journal.clear()
    assert second.emit_event("user.ping", {"source": "widget"})
    assert journal[-1].type == "user.ping"
    assert journal[-1].target == second.address
    assert not diagnostics


def test_widget_tree_close_detaches_only_its_shared_service_callbacks() -> None:
    clock = VirtualClock()
    emitter = EventEmitter(lambda: 1, clock, "runtime")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    queue = RuntimeQueue()
    tree = WidgetTree(WidgetTreeConfig(queue, router=router))

    assert router._diagnostic is not None
    assert focus._delivery is not None
    assert focus._diagnostic is not None
    assert commands._sink is not None
    tree.close()
    assert router._diagnostic is None
    assert focus._delivery is None
    assert focus._diagnostic is None
    assert commands._sink is None
    assert tree._config == WidgetTreeConfig(queue)
    assert tree._parent_scope is tree._owned_view_scope

    replacement_diagnostics: list[str] = []

    def replacement_delivery(_event: Event, _node: object | None) -> bool:
        return False

    def replacement_command(_event: Event) -> None:
        return None

    replacement = WidgetTree(WidgetTreeConfig(queue, router=router))
    router.set_diagnostic_sink(replacement_diagnostics.append)
    focus.set_delivery(replacement_delivery)
    focus.set_diagnostic_sink(replacement_diagnostics.append)
    commands.set_event_sink(replacement_command)
    router_diagnostic = router._diagnostic
    focus_diagnostic = focus._diagnostic

    replacement.close()
    assert router._diagnostic is router_diagnostic
    assert focus._delivery is replacement_delivery
    assert focus._diagnostic is focus_diagnostic
    assert commands._sink is replacement_command

    owned_focus = FocusManager(emitter)
    router.set_focus_manager(None)
    owned = WidgetTree(
        WidgetTreeConfig(queue, router=router, focus_manager=owned_focus)
    )
    replacement_focus = FocusManager(emitter)
    router.set_focus_manager(replacement_focus)
    owned.close()
    assert router.focus_manager is replacement_focus


def test_widget_tree_close_attempts_every_callback_detach_after_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    emitter = EventEmitter(lambda: 1, VirtualClock(), "runtime")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    queue = RuntimeQueue()
    tree = WidgetTree(WidgetTreeConfig(queue, router=router))
    calls: list[str] = []
    clear_router = router.clear_diagnostic_sink_if
    clear_delivery = focus.clear_delivery_if
    clear_focus = focus.clear_diagnostic_sink_if
    clear_command = commands.clear_event_sink_if

    def hostile_router(callback: object) -> bool:
        calls.append("router")
        clear_router(callback)  # type: ignore[arg-type]
        raise RuntimeError("router callback cleanup failed")

    def hostile_delivery(callback: object) -> bool:
        calls.append("delivery")
        clear_delivery(callback)  # type: ignore[arg-type]
        raise ValueError("focus delivery cleanup failed")

    def hostile_focus(callback: object) -> bool:
        calls.append("focus")
        clear_focus(callback)  # type: ignore[arg-type]
        raise LookupError("focus callback cleanup failed")

    def hostile_command(callback: object) -> bool:
        calls.append("command")
        clear_command(callback)  # type: ignore[arg-type]
        raise OSError("command callback cleanup failed")

    monkeypatch.setattr(router, "clear_diagnostic_sink_if", hostile_router)
    monkeypatch.setattr(focus, "clear_delivery_if", hostile_delivery)
    monkeypatch.setattr(focus, "clear_diagnostic_sink_if", hostile_focus)
    monkeypatch.setattr(commands, "clear_event_sink_if", hostile_command)

    with pytest.raises(BaseExceptionGroup) as caught:
        tree.close()

    assert [str(error) for error in caught.value.exceptions] == [
        "router callback cleanup failed",
        "focus delivery cleanup failed",
        "focus callback cleanup failed",
        "command callback cleanup failed",
    ]
    assert calls == ["router", "delivery", "focus", "command"]
    assert router._diagnostic is None
    assert focus._delivery is None
    assert focus._diagnostic is None
    assert commands._sink is None
    assert tree._closed
    assert tree._config == WidgetTreeConfig(queue)
    assert tree.close() == ()


def test_widget_tree_construction_unwinds_every_acquired_callback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = VirtualClock()
    emitter = EventEmitter(lambda: 1, clock, "runtime")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    calls: list[str] = []
    set_command = commands.set_event_sink
    remove_observer = scheduler.remove_reduced_motion_observer
    clear_router = router.clear_diagnostic_sink_if
    clear_delivery = focus.clear_delivery_if
    clear_focus = focus.clear_diagnostic_sink_if
    clear_command = commands.clear_event_sink_if
    clear_manager = router.clear_focus_manager_if

    def fail_command(callback: object) -> None:
        set_command(callback)  # type: ignore[arg-type]
        raise RuntimeError("late command setup failed")

    def hostile_observer(identifier: int) -> bool:
        calls.append("observer")
        remove_observer(identifier)
        raise LookupError("observer cleanup failed")

    def hostile_router(callback: object) -> bool:
        calls.append("router")
        clear_router(callback)  # type: ignore[arg-type]
        raise ValueError("router cleanup failed")

    def hostile_delivery(callback: object) -> bool:
        calls.append("delivery")
        clear_delivery(callback)  # type: ignore[arg-type]
        raise OSError("delivery cleanup failed")

    def hostile_focus(callback: object) -> bool:
        calls.append("focus")
        clear_focus(callback)  # type: ignore[arg-type]
        raise ArithmeticError("focus cleanup failed")

    def hostile_command(callback: object) -> bool:
        calls.append("command")
        clear_command(callback)  # type: ignore[arg-type]
        raise EOFError("command cleanup failed")

    def hostile_manager(manager: object) -> bool:
        calls.append("manager")
        clear_manager(manager)  # type: ignore[arg-type]
        raise ZeroDivisionError("manager cleanup failed")

    monkeypatch.setattr(commands, "set_event_sink", fail_command)
    monkeypatch.setattr(
        scheduler,
        "remove_reduced_motion_observer",
        hostile_observer,
    )
    monkeypatch.setattr(router, "clear_diagnostic_sink_if", hostile_router)
    monkeypatch.setattr(focus, "clear_delivery_if", hostile_delivery)
    monkeypatch.setattr(focus, "clear_diagnostic_sink_if", hostile_focus)
    monkeypatch.setattr(commands, "clear_event_sink_if", hostile_command)
    monkeypatch.setattr(router, "clear_focus_manager_if", hostile_manager)

    with pytest.raises(BaseExceptionGroup) as caught:
        WidgetTree(
            WidgetTreeConfig(
                queue,
                scheduler=scheduler,
                router=router,
                focus_manager=focus,
            )
        )

    assert [str(error) for error in caught.value.exceptions] == [
        "late command setup failed",
        "observer cleanup failed",
        "router cleanup failed",
        "delivery cleanup failed",
        "focus cleanup failed",
        "command cleanup failed",
        "manager cleanup failed",
    ]
    assert calls == [
        "observer",
        "router",
        "delivery",
        "focus",
        "command",
        "manager",
    ]
    assert scheduler._reduced_motion_observers == []
    assert router._diagnostic is None
    assert focus._delivery is None
    assert focus._diagnostic is None
    assert commands._sink is None
    assert router.focus_manager is None


def test_widget_tree_restores_structural_associations_and_preserves_replacements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = VirtualClock()
    emitter = EventEmitter(lambda: 1, clock, "runtime")
    commands = CommandRegistry(emitter)
    router = EventRouter(emitter, commands)
    external_router_root = Node("external-router")
    router.set_roots((external_router_root,))
    previous_router_roots = router.roots
    backend = HeadlessBackend(HeadlessConfig(Size(20, 5)))
    pipeline = FramePipeline(backend, clock)
    previous_layout_widget = Widget(WidgetConfig("external-layout"))
    previous_layout_root = previous_layout_widget.layout_node()
    previous_layout_engine = LayoutEngine(LayoutEngineConfig(min_size=None))
    pipeline.set_layout_root(previous_layout_root, previous_layout_engine)
    tree_layout_engine = LayoutEngine(LayoutEngineConfig(min_size=None))
    queue = RuntimeQueue()

    restored = WidgetTree(
        WidgetTreeConfig(
            queue,
            router=router,
            pipeline=pipeline,
            layout_engine=tree_layout_engine,
        )
    )
    restored_root = Widget(WidgetConfig("restored"))
    next_root = Widget(WidgetConfig("restored-next"))
    restored.mount_root(restored_root)
    restored.mount_root(next_root)
    assert router.roots == (restored_root, next_root)
    assert pipeline.layout_root is restored_root.layout_node()
    assert restored.unmount(restored_root.identifier) is restored_root
    assert router.roots == (next_root,)
    assert pipeline.layout_root is next_root.layout_node()
    restored.close()
    assert router.roots is previous_router_roots
    assert pipeline.layout_root is previous_layout_root
    assert pipeline.layout_engine is previous_layout_engine

    replacement_tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            router=router,
            pipeline=pipeline,
            layout_engine=tree_layout_engine,
        )
    )
    replacement_tree.mount_root(Widget(WidgetConfig("replacement-tree")))
    replacement_router_root = Node("replacement-router")
    router.set_roots((replacement_router_root,))
    replacement_router_roots = router.roots
    replacement_layout_widget = Widget(WidgetConfig("replacement-layout"))
    replacement_layout_root = replacement_layout_widget.layout_node()
    replacement_layout_engine = LayoutEngine(LayoutEngineConfig(min_size=None))
    pipeline.set_layout_root(replacement_layout_root, replacement_layout_engine)
    replacement_tree.close()
    assert router.roots is replacement_router_roots
    assert pipeline.layout_root is replacement_layout_root
    assert pipeline.layout_engine is replacement_layout_engine

    router.set_roots((external_router_root,))
    previous_router_roots = router.roots
    pipeline.set_layout_root(previous_layout_root, previous_layout_engine)
    hostile = WidgetTree(
        WidgetTreeConfig(
            queue,
            router=router,
            pipeline=pipeline,
            layout_engine=tree_layout_engine,
        )
    )
    hostile.mount_root(Widget(WidgetConfig("hostile")))
    replace_roots = router.replace_roots_if
    replace_layout = pipeline.replace_layout_root_if

    def hostile_roots(expected: object, replacement: object) -> bool:
        replace_roots(expected, replacement)  # type: ignore[arg-type]
        raise RuntimeError("router roots cleanup failed")

    def hostile_layout(
        expected_root: object,
        expected_engine: object,
        replacement_root: object,
        replacement_engine: object,
    ) -> bool:
        replace_layout(  # type: ignore[arg-type]
            expected_root,
            expected_engine,
            replacement_root,
            replacement_engine,
        )
        raise LookupError("layout root cleanup failed")

    monkeypatch.setattr(router, "replace_roots_if", hostile_roots)
    monkeypatch.setattr(pipeline, "replace_layout_root_if", hostile_layout)

    with pytest.raises(BaseExceptionGroup) as caught:
        hostile.close()

    assert [str(error) for error in caught.value.exceptions] == [
        "router roots cleanup failed",
        "layout root cleanup failed",
    ]
    assert router.roots is previous_router_roots
    assert pipeline.layout_root is previous_layout_root
    assert pipeline.layout_engine is previous_layout_engine
    assert hostile._closed


def test_dispatch_revalidates_mutated_payloads() -> None:
    harness = Harness()
    event = harness.emitter.emit("timer.fired", [])
    event.payload.append(object())
    with pytest.raises(ValueError):
        harness.router.dispatch(event, harness.editor)
