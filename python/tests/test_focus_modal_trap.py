"""Modal focus-trap semantics (AVUI-FOC-009, both directions of the seam).

While a modal scope is topmost: key events are consumed by the scope's
subtree with no fall-through below MODAL_SCOPE; outside pointer presses
follow the scope's OutsidePressPolicy; focus auto-enters the scope on
push; trap violations are counted and diagnosable; EVT-009 emergency
chords still fire; no binding may bypass the trap."""

from __future__ import annotations

from dataclasses import dataclass, field, fields

from avui.commands import (
    CommandRegistry,
    CommandResult,
    HandlerTier,
    KeyBinding,
    KeyContext,
    Keymap,
    KeymapLayer,
)
from avui.core import Availability, Enablement, Rect, Visibility
from avui.events import EventRouter, PointerPolicy
from avui.focus import FocusManager, OutsidePressPolicy, ScopeConfig, TrapState
from avui.input import parse_key_chord
from avui.runtime import Event, EventEmitter, EventEmitterOrigin, VirtualClock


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
    def __init__(self) -> None:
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
        self.router = EventRouter(self.emitter, self.commands)
        self.journal: list[Event] = []
        self.diagnostics: list[str] = []
        self.focus_events: list[tuple[Event, Node | None]] = []
        self.commands.set_event_sink(self.journal.append)
        self.router.set_journal(self.journal.append)
        self.router.set_diagnostic_sink(self.diagnostics.append)
        self.router.set_focus_manager(self.focus)
        self.router.set_view_id_provider(lambda: "main")
        self.focus.set_delivery(self._record_focus_event)
        self.focus.set_diagnostic_sink(self.diagnostics.append)

        # root ── panel ── editor(f)   ── dialog ── ok(f), cancel(f)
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
        self.dialog = self.root.add(
            Node("dialog", "Dialog", frame_rect=Rect.from_xywh(10, 2, 10, 5))
        )
        self.ok = self.dialog.add(
            Node("ok", "Button", focusable=True, frame_rect=Rect.from_xywh(11, 3, 4, 1))
        )
        self.cancel = self.dialog.add(
            Node(
                "cancel",
                "Button",
                focusable=True,
                frame_rect=Rect.from_xywh(11, 4, 4, 1),
            )
        )
        self.router.set_roots((self.root,))
        self.focus.push_scope(ScopeConfig("main", self.root))
        self.journal.clear()
        self.focus_events.clear()

    def _record_focus_event(self, event: Event, node: object | None) -> bool:
        selected = node if isinstance(node, Node) else None
        self.focus_events.append((event, selected))
        return True

    def key(self, chord: str) -> Event:
        return self.emitter.emit(
            "input.key.pressed",
            {"key": chord, "text": None, "repeat": False},
        )

    def mouse(self, event_type: str, x: int, y: int) -> Event:
        return self.emitter.emit(
            event_type,
            {"x": x, "y": y, "button": "left", "delta_x": 0, "delta_y": 0},
        )

    def register(self, *command_ids: str) -> dict[str, list[str]]:
        calls: dict[str, list[str]] = {name: [] for name in command_ids}
        for command_id in command_ids:
            assert self.commands.register_command(command_id, "Test")
            self.commands.add_handler(
                command_id,
                HandlerTier.APPLICATION,
                "",
                None,
                lambda context, selected=command_id: calls[selected].append(
                    context.scope_id
                )
                or CommandResult.completed(),
            )
        return calls

    def push_modal(
        self,
        *,
        policy: OutsidePressPolicy = OutsidePressPolicy.REJECT,
        default: Node | None = None,
    ) -> None:
        self.focus.push_scope(
            ScopeConfig(
                "dialog",
                self.dialog,
                default,
                modal=True,
                outside_press=policy,
            ),
            "dialog-opened",
        )


def test_push_auto_enters_focus_and_engages_the_trap() -> None:
    harness = Harness()
    harness.push_modal(default=harness.cancel)
    assert harness.focus.trap_state is TrapState.TRAPPED
    assert harness.focus.focused is harness.cancel  # declared default
    assert harness.focus.trapping_scope is not None
    assert harness.focus.trapping_scope.id == "dialog"
    assert harness.focus.trapping_scope.root is harness.dialog
    assert [transition.to_state for transition in harness.focus.transitions] == [
        TrapState.TRAPPING,
        TrapState.TRAPPED,
    ]
    assert any(
        event.type == "focus.scope.pushed"
        and event.payload["scope"] == "dialog"
        and event.payload["modal"] is True
        for event, _node in harness.focus_events
    )
    # Auto-entry lands inside the scope's subtree (first eligible without a
    # declared default).
    harness.focus.pop_scope()
    harness.push_modal()
    assert harness.focus.trap_state is TrapState.TRAPPED
    assert harness.focus.focused is harness.ok


def test_trapped_keys_stay_inside_the_subtree() -> None:
    harness = Harness()
    seen: list[str] = []
    harness.router.add_handler(
        harness.root, "input.key.pressed", lambda _c: seen.append("root")
    )
    harness.router.add_handler(
        harness.dialog, "input.key.pressed", lambda _c: seen.append("dialog")
    )
    # Untrapped, focus inside the dialog subtree: the walk over
    # [root, dialog, ok] reaches both outside and inside handlers.
    assert harness.focus.request_focus(harness.ok, "test")
    final = harness.router.dispatch_input(harness.key("F9"))
    assert seen == ["dialog", "root"]
    assert not final.handled

    seen.clear()
    harness.push_modal()
    assert harness.focus.focused is harness.ok
    final = harness.router.dispatch_input(harness.key("F9"))
    # Trapped: the chain is clipped at the dialog root — root never sees the
    # key, and the trap consumes what the subtree declines.
    assert seen == ["dialog"]
    assert final.handled
    assert any(event.type == "input.key.unhandled" for event in harness.journal)
    assert harness.journal[-1].handled

    seen.clear()
    assert harness.focus.pop_scope()
    assert harness.focus.focused is harness.ok
    final = harness.router.dispatch_input(harness.key("F9"))
    assert seen == ["dialog", "root"]
    assert not final.handled


def test_nested_traps_clip_at_the_topmost_modal_root() -> None:
    harness = Harness()
    inner = harness.dialog.add(Node("inner", "Dialog"))
    inner_ok = inner.add(Node("inner-ok", "Button", focusable=True))
    seen: list[str] = []
    harness.router.add_handler(
        harness.dialog, "input.key.pressed", lambda _c: seen.append("dialog")
    )
    harness.push_modal()
    harness.focus.push_scope(
        ScopeConfig("inner", inner, modal=True), "inner-opened"
    )
    assert harness.focus.trap_state is TrapState.TRAPPED
    assert harness.focus.focused is inner_ok
    assert harness.focus.trapping_scope.id == "inner"

    harness.router.dispatch_input(harness.key("F9"))
    assert seen == []  # clipped at the inner root: outer dialog never sees it

    assert harness.focus.pop_scope()
    assert harness.focus.trapping_scope.id == "dialog"
    seen.clear()
    harness.router.dispatch_input(harness.key("F9"))
    assert seen == ["dialog"]


def test_no_fallthrough_below_modal_scope_layer() -> None:
    harness = Harness()
    calls = harness.register("view.save", "app.save", "fw.save", "modal.act")
    for layer, command in (
        (KeymapLayer.VIEW, "view.save"),
        (KeymapLayer.APPLICATION, "app.save"),
        (KeymapLayer.FRAMEWORK, "fw.save"),
    ):
        assert harness.router.keymap.add_binding(
            KeyBinding(
                layer,
                parse_key_chord("F5"),
                scope="main" if layer is KeymapLayer.VIEW else "",
                command=command,
                provenance="test",
            )
        )
    harness.push_modal()

    # Trapped: every below-MODAL_SCOPE layer is dead; the trap consumes.
    final = harness.router.dispatch_input(harness.key("F5"))
    assert final.handled
    assert calls == {
        "view.save": [],
        "app.save": [],
        "fw.save": [],
        "modal.act": [],
    }

    # The scope's own MODAL_SCOPE binding is the one lane that still fires.
    assert harness.router.keymap.add_binding(
        KeyBinding(
            KeymapLayer.MODAL_SCOPE,
            parse_key_chord("F6"),
            scope="dialog",
            command="modal.act",
            provenance="test",
        )
    )
    final = harness.router.dispatch_input(harness.key("F6"))
    assert final.handled
    assert calls["modal.act"] == ["dialog"]

    harness.focus.pop_scope()
    harness.focus.request_focus(harness.editor, "test")
    final = harness.router.dispatch_input(harness.key("F5"))
    assert final.handled
    assert calls["view.save"] == ["main"]  # most-specific layer wins again


def test_keymap_effective_gates_on_the_trapped_flag() -> None:
    keymap = Keymap()
    assert keymap.add_binding(
        KeyBinding(
            KeymapLayer.VIEW,
            parse_key_chord("F5"),
            scope="main",
            command="view.save",
            provenance="test",
        )
    )
    assert keymap.add_binding(
        KeyBinding(
            KeymapLayer.MODAL_SCOPE,
            parse_key_chord("F5"),
            scope="dialog",
            command="modal.act",
            provenance="test",
        )
    )
    chord = parse_key_chord("F5")
    untrapped = KeyContext("main", "dialog", None, trapped=False)
    trapped = KeyContext("main", "dialog", None, trapped=True)
    assert keymap.effective(chord, untrapped).command == "modal.act"
    assert keymap.effective(chord, trapped).command == "modal.act"

    keymap_no_modal = Keymap()
    assert keymap_no_modal.add_binding(
        KeyBinding(
            KeymapLayer.VIEW,
            parse_key_chord("F7"),
            scope="main",
            command="view.save",
            provenance="test",
        )
    )
    assert (
        keymap_no_modal.effective(parse_key_chord("F7"), untrapped).command
        == "view.save"
    )
    # No layer at or above MODAL_SCOPE matches: the trap consumes (None).
    assert keymap_no_modal.effective(parse_key_chord("F7"), trapped) is None

    # Layers above MODAL_SCOPE stay live under the trap (USER_OVERRIDE).
    assert keymap.add_binding(
        KeyBinding(
            KeymapLayer.USER_OVERRIDE,
            parse_key_chord("F8"),
            command="user.act",
            provenance="test",
        )
    )
    assert keymap.effective(parse_key_chord("F8"), trapped).command == "user.act"

    # Emergency chords stay effective regardless of the trap (AVUI-EVT-009).
    assert (
        keymap.effective(parse_key_chord("F10"), trapped).command == "app.quit"
    )


def test_emergency_chords_still_fire_under_the_trap() -> None:
    harness = Harness()
    calls = harness.register("app.quit", "app.diagnostics_dump")
    harness.router.add_handler(
        harness.ok,
        "*",
        lambda _context: (_ for _ in ()).throw(RuntimeError("misbehaving")),
    )
    harness.push_modal()

    final = harness.router.dispatch_input(harness.key("F10"))
    assert final.handled
    assert calls["app.quit"] == ["dialog"]

    final = harness.router.dispatch_input(harness.key("F12"))
    assert final.handled
    assert calls["app.diagnostics_dump"] == ["dialog"]
    assert not any("misbehaving" in line for line in harness.diagnostics)


def test_outside_press_follows_the_declared_policy() -> None:
    harness = Harness()
    harness.push_modal(policy=OutsidePressPolicy.REJECT)
    final = harness.router.dispatch_input(
        harness.mouse("input.mouse.pressed", 3, 3)
    )
    assert final.handled
    assert harness.focus.trap_state is TrapState.TRAPPED
    assert harness.focus.trap_violations == 1
    assert harness.focus.focused is harness.ok

    notified: list[TrapState] = []
    harness.focus.pop_scope()
    harness.push_modal(policy=OutsidePressPolicy.DISMISS)
    harness.focus.set_outside_dismiss_handler(
        "dialog", lambda: notified.append(harness.focus.trap_state)
    )
    final = harness.router.dispatch_input(
        harness.mouse("input.mouse.pressed", 3, 3)
    )
    assert final.handled
    assert notified == [TrapState.UNTRAPPED]
    assert harness.focus.trap_state is TrapState.UNTRAPPED
    assert harness.focus.scope_depth == 1


def test_trap_violations_are_counted_and_diagnosable() -> None:
    harness = Harness()
    harness.push_modal()
    harness.diagnostics.clear()

    # Focus request outside the trap: counted, rejected, event + diagnostic.
    assert not harness.focus.request_focus(harness.editor, "escape-attempt")
    assert harness.focus.trap_violations == 1
    assert harness.focus.focused is harness.ok
    violations = [
        event
        for event, _node in harness.focus_events
        if event.type == "focus.trap.violation"
    ]
    assert len(violations) == 1
    assert violations[-1].payload["scope"] == "dialog"
    assert violations[-1].payload["cause"] == "focus-request-outside-trap"
    assert violations[-1].payload["reason"] == "escape-attempt"
    assert len(harness.diagnostics) == 1
    assert "AVUI-FOC-009" in harness.diagnostics[0]
    assert "focus-request-outside-trap" in harness.diagnostics[0]

    # A key event aimed outside the trapping subtree is consumed and
    # reported with its own cause — no lane bypasses the trap.
    final = harness.router.dispatch(harness.key("F9"), harness.editor)
    assert final.handled
    assert harness.focus.trap_violations == 2
    violations = [
        event
        for event, _node in harness.focus_events
        if event.type == "focus.trap.violation"
    ]
    assert len(violations) == 2
    assert violations[-1].payload["cause"] == "key-dispatch-outside-trap"
    assert violations[-1].payload["target"] == harness.editor.address
    assert len(harness.diagnostics) == 2
    assert "key-dispatch-outside-trap" in harness.diagnostics[1]

    # Pointer-press rejections carry their own cause and diagnostic too.
    harness.router.dispatch_input(
        harness.mouse("input.mouse.pressed", 3, 3)
    )
    assert harness.focus.trap_violations == 3
    violations = [
        event
        for event, _node in harness.focus_events
        if event.type == "focus.trap.violation"
    ]
    assert violations[-1].payload["cause"] == "pointer-press-outside-trap"
    assert "pointer-press-outside-trap" in harness.diagnostics[2]


def test_no_binding_bypass_lane_exists() -> None:
    # textual's priority bindings are the counter-example (DESIGN 15 row
    # 27b): no binding field may carve a lane around the modal trap, and
    # the reserved emergency chords can never be shadowed into one.
    names = {entry.name for entry in fields(KeyBinding)}
    assert "priority" not in names
    assert "bypass" not in names
    assert "trap" not in names

    keymap = Keymap()
    assert (
        keymap.add_binding_tracked(
            KeyBinding(
                KeymapLayer.USER_OVERRIDE,
                parse_key_chord("F10"),
                command="user.quit",
                provenance="test",
            )
        )
        is None
    )
    assert keymap.conflicts == ()
