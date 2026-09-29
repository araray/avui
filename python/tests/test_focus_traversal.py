from __future__ import annotations

from dataclasses import dataclass, field

from avui.core import Availability, Enablement, Visibility, Rect

def test_plain_tab_traverses_framework_wide() -> None:
    """AVUI-FOC-003: plain Tab/Shift+Tab are framework defaults (owner
    decision 2026-09-28 "implement"), shadowable by user bindings."""

    from avui.commands.keymap import KeyContext, Keymap
    from avui.input.keys import parse_key_chord

    keymap = Keymap()
    for chord_text, command in (
        ("Tab", "focus.next"),
        ("Shift+Tab", "focus.previous"),
    ):
        binding = keymap.effective(parse_key_chord(chord_text), KeyContext())
        assert binding is not None, chord_text
        assert binding.command == command, chord_text


def test_relocation_uses_traversal_order_with_wrap() -> None:
    """AVUI-FOC-004 per the owner decision: disabling the focused widget
    relocates to the next eligible in TRAVERSAL order (tab-index aware,
    wrapping), not declaration preorder."""

    from avui.focus.manager import FocusManager, ScopeConfig
    from avui.runtime import Event, EventEmitter, VirtualClock

    @dataclass
    class Node:
        identifier: str
        focusable: bool = True
        tab_index: int = 0
        parent: "Node | None" = field(default=None, repr=False)
        children: list["Node"] = field(default_factory=list, repr=False)
        mounted: bool = True
        visibility: Visibility = Visibility.VISIBLE
        enablement: Enablement = Enablement.ENABLED
        availability: Availability = Availability.AVAILABLE
        frame_rect: Rect = Rect()

        @property
        def address(self) -> str:
            return f"avui://app/test/view/main/widget/{self.identifier}"

    clock = VirtualClock()
    counter = iter(range(1, 10**6))
    emitter = EventEmitter(lambda: next(counter), clock, "test")
    a = Node("a", tab_index=3)
    b = Node("b", tab_index=2)
    c = Node("c", tab_index=1)
    root = Node("root", focusable=False)
    for child in (a, b, c):
        child.parent = root
        root.children.append(child)

    manager = FocusManager(emitter)
    manager.push_scope(ScopeConfig(id="test", root=root))
    assert manager.request_focus(a, "test")
    a.enablement = Enablement.DISABLED
    manager.reevaluate("test-disable")
    # Declaration preorder after `a` would land `b`; traversal order
    # (c=1, b=2, a=3) wraps to `c`.
    assert manager.focused is c
