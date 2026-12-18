from __future__ import annotations

from dataclasses import dataclass, field

from avui.core import Availability, Enablement, Focus, Rect, Visibility
from avui.focus import (
    Direction,
    FocusManager,
    OutsidePressPolicy,
    ScopeConfig,
    TrapState,
)
from avui.runtime import Event, EventEmitter, VirtualClock


@dataclass
class Node:
    identifier: str
    focusable: bool = False
    tab_index: int = 0
    parent: Node | None = field(default=None, repr=False)
    children: list[Node] = field(default_factory=list, repr=False)
    mounted: bool = True
    visibility: Visibility = Visibility.VISIBLE
    enablement: Enablement = Enablement.ENABLED
    availability: Availability = Availability.AVAILABLE
    frame_rect: Rect = Rect()

    @property
    def address(self) -> str:
        return f"avui://app/test/view/main/widget/{self.identifier}"

    def add(self, child: Node) -> Node:
        child.parent = self
        self.children.append(child)
        return child

    def remove(self, identifier: str) -> None:
        for index, child in enumerate(self.children):
            if child.identifier == identifier:
                child.parent = None
                child._mark_unmounted()
                del self.children[index]
                return

    def _mark_unmounted(self) -> None:
        self.mounted = False
        for child in self.children:
            child._mark_unmounted()


class Harness:
    def __init__(self) -> None:
        clock = VirtualClock()
        self.seq = 0

        def next_seq() -> int:
            self.seq += 1
            return self.seq

        self.manager = FocusManager(EventEmitter(next_seq, clock, "focus-manager"))
        self.events: list[tuple[Event, Node | None]] = []
        self.diagnostics: list[str] = []
        self.veto = False

        def deliver(event: Event, node: object | None) -> bool:
            selected = node if isinstance(node, Node) else None
            self.events.append((event, selected))
            if event.type == "focus.request" and self.veto:
                self.veto = False
                return False
            return True

        self.manager.set_delivery(deliver)
        self.manager.set_diagnostic_sink(self.diagnostics.append)
        self.root = Node("root")
        self.a = self.root.add(Node("a", focusable=True))
        self.b = self.root.add(Node("b", focusable=True, tab_index=2))
        self.c = self.root.add(Node("c", focusable=True, tab_index=1))
        self.group = self.root.add(Node("group"))
        self.d = self.group.add(Node("d", focusable=True))

    def push(self) -> None:
        self.manager.push_scope(ScopeConfig("main", self.root))
        self.events.clear()

    def event_names(self) -> list[str]:
        return [
            event.type + (f"@{node.identifier}" if node is not None else "")
            for event, node in self.events
        ]


# Covers AVUI-LAY-019: traversal skips COLLAPSED, relocation skips HIDDEN.
def test_focus_eligibility_traversal_wrap_and_derived_state() -> None:
    harness = Harness()
    harness.push()
    manager = harness.manager
    assert [node.identifier for node in manager.traversal_order] == [
        "c",
        "b",
        "a",
        "d",
    ]
    assert manager.focused is harness.c
    assert manager.focus_next() and manager.focused is harness.b
    manager.focus_next()
    manager.focus_next()
    assert manager.focused is harness.d
    assert manager.focus_next() and manager.focused is harness.c
    assert manager.focus_previous() and manager.focused is harness.d

    assert manager.focus_state(harness.d) is Focus.FOCUSED
    assert manager.focus_state(harness.group) is Focus.FOCUS_WITHIN
    assert manager.focus_state(harness.root) is Focus.FOCUS_WITHIN
    assert manager.focus_state(harness.a) is Focus.UNFOCUSED

    harness.group.visibility = Visibility.COLLAPSED
    assert not manager.eligible(harness.d)
    harness.a.enablement = Enablement.DISABLED
    assert not manager.eligible(harness.a)
    harness.b.availability = Availability.UNAVAILABLE
    assert not manager.eligible(harness.b)


def test_delivery_and_diagnostic_can_detach_themselves_safely() -> None:
    harness = Harness()
    manager = harness.manager
    delivery_calls = 0

    def deliver(_event: Event, _node: object | None) -> bool:
        nonlocal delivery_calls
        manager.set_delivery(None)
        delivery_calls += 1
        return True

    manager.set_delivery(deliver)
    manager.push_scope(ScopeConfig("main", harness.root))
    assert delivery_calls == 1
    assert manager.focused is not None

    for node in (harness.a, harness.b, harness.c, harness.d):
        node.enablement = Enablement.DISABLED
    diagnostic_calls = 0

    def diagnose(_message: str) -> None:
        nonlocal diagnostic_calls
        manager.set_diagnostic_sink(None)
        diagnostic_calls += 1

    manager.set_diagnostic_sink(diagnose)
    manager.reevaluate("all-disabled")
    manager.reevaluate("still-disabled")
    assert diagnostic_calls == 1
    assert manager.focused is None


def test_focus_event_order_within_paths_and_cancellable_request() -> None:
    harness = Harness()
    harness.push()
    manager = harness.manager
    assert manager.request_focus(harness.a, "test")
    harness.events.clear()
    assert manager.request_focus(harness.d, "test")
    assert harness.event_names() == [
        "focus.request@d",
        "focus.out@a",
        "focus.within@group",
        "focus.in@d",
    ]
    assert harness.events[2][0].payload["entering"] is True

    harness.events.clear()
    harness.veto = True
    assert not manager.request_focus(harness.b, "veto")
    assert manager.focused is harness.d
    assert harness.event_names() == ["focus.request@b"]


def test_focus_relocation_uses_traversal_anchor_then_reports_exhaustion() -> None:
    # Owner decision 2026-09-28 ("traversal"): relocation follows the
    # tab-index traversal order, not declaration preorder. Tree order is
    # a(tab 0), b(tab 2), c(tab 1), group→d(tab 0); the traversal order
    # is c, b, a, d — so disabling the focused b relocates to a (the
    # next eligible in traversal order), hiding a moves to d, hiding the
    # group wraps to c, and hiding c exhausts the scope.
    harness = Harness()
    harness.push()
    manager = harness.manager
    assert manager.request_focus(harness.b, "test")
    harness.b.enablement = Enablement.DISABLED
    manager.reevaluate()
    assert manager.focused is harness.a
    harness.a.visibility = Visibility.HIDDEN
    manager.reevaluate()
    assert manager.focused is harness.d
    harness.group.visibility = Visibility.HIDDEN
    manager.reevaluate()
    assert manager.focused is harness.c
    harness.c.visibility = Visibility.HIDDEN
    manager.reevaluate()
    assert manager.focused is None
    assert len(harness.diagnostics) == 1
    assert "no eligible widget" in harness.diagnostics[0]


def test_scope_history_modal_trapping_nested_restore_and_outside_policies() -> None:
    harness = Harness()
    harness.push()
    manager = harness.manager
    assert manager.request_focus(harness.a, "test")
    dialog = Node("dialog")
    ok = dialog.add(Node("ok", focusable=True))
    manager.push_scope(ScopeConfig("dialog", dialog, modal=True))
    assert manager.trap_state is TrapState.TRAPPED
    assert manager.focused is ok
    assert [transition.to_state for transition in manager.transitions[-2:]] == [
        TrapState.TRAPPING,
        TrapState.TRAPPED,
    ]
    assert not manager.request_focus(harness.a, "escape")
    assert manager.trap_violations == 1
    assert manager.pop_scope("dismissed")
    assert manager.trap_state is TrapState.UNTRAPPED
    assert manager.focused is harness.a

    manager.push_scope(
        ScopeConfig(
            "dialog",
            dialog,
            modal=True,
            outside_press=OutsidePressPolicy.REJECT,
        )
    )
    assert manager.outside_pointer_press()
    assert manager.trap_state is TrapState.TRAPPED
    manager.pop_scope()
    notified: list[TrapState] = []
    manager.push_scope(
        ScopeConfig(
            "dialog",
            dialog,
            modal=True,
            outside_press=OutsidePressPolicy.DISMISS,
        )
    )
    manager.set_outside_dismiss_handler(
        "dialog", lambda: notified.append(manager.trap_state)
    )
    assert manager.outside_pointer_press()
    assert notified == [TrapState.UNTRAPPED]


def test_empty_modal_unwinds_and_spatial_navigation_is_opt_in() -> None:
    harness = Harness()
    harness.push()
    manager = harness.manager
    manager.push_scope(ScopeConfig("empty", Node("empty"), modal=True))
    assert manager.scope_depth == 1
    assert manager.trap_state is TrapState.UNTRAPPED
    assert any(event.type == "focus.trap.empty" for event, _node in harness.events)
    assert any(
        transition.to_state is TrapState.RESTORING
        for transition in manager.transitions
    )

    harness.a.frame_rect = Rect.from_xywh(0, 0, 5, 1)
    harness.b.frame_rect = Rect.from_xywh(10, 0, 5, 1)
    harness.c.frame_rect = Rect.from_xywh(0, 5, 5, 1)
    harness.d.frame_rect = Rect.from_xywh(10, 5, 5, 1)
    manager.pop_scope()
    manager.push_scope(ScopeConfig("main", harness.root, spatial_nav=True))
    assert manager.request_focus(harness.a, "test")
    assert manager.focus_spatial(Direction.RIGHT) and manager.focused is harness.b
    assert manager.focus_spatial(Direction.DOWN) and manager.focused is harness.d
    assert manager.focus_spatial(Direction.LEFT) and manager.focused is harness.c
    assert manager.focus_spatial(Direction.UP) and manager.focused is harness.a
    assert not manager.focus_spatial(Direction.UP)


def test_suspend_restore_and_unmount_notification_drop_stale_targets() -> None:
    harness = Harness()
    manager = harness.manager
    manager.push_scope(ScopeConfig("main", harness.root, harness.a))
    assert manager.focused is harness.a
    suspended = manager.suspend_scopes()
    assert manager.scope_depth == 0 and manager.focused is None
    harness.root.remove("a")
    manager.restore_scopes(suspended)
    assert manager.active_scope is not None
    assert manager.active_scope.default_target is None
    assert manager.focused is harness.c

    manager.notify_unmounted(harness.root)
    manager.reevaluate("widget-unmounted")
    assert manager.active_scope is not None and manager.active_scope.root is None
    assert manager.focused is None


def test_focus_oscillation_is_bounded_once_per_delivery_cycle() -> None:
    harness = Harness()
    harness.push()
    manager = harness.manager
    toggle = 0

    def oscillate(event: Event, _node: object | None) -> bool:
        nonlocal toggle
        if event.type == "focus.in":
            target = harness.a if toggle % 2 == 0 else harness.b
            toggle += 1
            manager.request_focus(target, "loop")
        return True

    manager.set_delivery(oscillate)
    manager.request_focus(harness.a, "start")
    assert harness.diagnostics
    assert "oscillation" in harness.diagnostics[0]
    assert "16" in harness.diagnostics[0]
