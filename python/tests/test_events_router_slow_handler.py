"""Slow-handler development-mode reporting (AVUI-PERF-004).

The router measures every handler invocation against the injected virtual
clock and reports exceedances through the diagnostic sink when a positive
threshold is configured; reporting is off by default and never mutates
dispatch behavior.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from avui.commands import CommandRegistry
from avui.core import Availability, Enablement, Rect, Visibility
from avui.events import EventContext, EventRouter, PointerPolicy
from avui.runtime import (
    Event,
    EventEmitter,
    EventEmitterOrigin,
    EventPhase,
    VirtualClock,
)


@dataclass
class Node:
    identifier: str
    type_name: str = "Widget"
    focusable: bool = False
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
    def __init__(self, *, slow_handler_threshold_ms: int) -> None:
        self.clock = VirtualClock()
        self.seq = 0

        def next_seq() -> int:
            self.seq += 1
            return self.seq

        self.emitter = EventEmitter(
            next_seq, self.clock, "runtime", EventEmitterOrigin.APPLICATION
        )
        self.commands = CommandRegistry(self.emitter)
        self.router = EventRouter(
            self.emitter,
            self.commands,
            slow_handler_threshold_ms=slow_handler_threshold_ms,
        )
        self.diagnostics: list[str] = []
        self.router.set_diagnostic_sink(self.diagnostics.append)
        self.root = Node("root", "View")
        self.panel = self.root.add(Node("panel", "View"))
        self.router.set_roots((self.root,))

    def emit(self) -> Event:
        return self.emitter.emit("timer.fired", {"name": "tick"})


def test_slow_handler_reported_above_threshold_under_virtual_time() -> None:
    harness = Harness(slow_handler_threshold_ms=100)
    node = harness.panel
    observed: list[int] = []

    def handler(context: EventContext) -> None:
        del context
        observed.append(harness.clock.now_ms)
        harness.clock.advance(150)

    harness.router.add_handler(node, "timer.fired", handler)
    event = harness.emit()
    harness.router.dispatch(event, node)

    assert observed == [0]
    assert len(harness.diagnostics) == 1
    diagnostic = harness.diagnostics[0]
    assert "slow handler: dispatching timer.fired" in diagnostic
    assert "took 150 ms" in diagnostic
    assert "threshold 100 ms" in diagnostic
    assert "AVUI-PERF-004" in diagnostic


def test_fast_handler_within_threshold_is_silent() -> None:
    harness = Harness(slow_handler_threshold_ms=100)

    def handler(context: EventContext) -> None:
        del context
        harness.clock.advance(100)

    harness.router.add_handler(harness.panel, "timer.fired", handler)
    event = harness.emit()
    harness.router.dispatch(event, harness.panel)

    assert harness.diagnostics == []


def test_reporting_disabled_without_threshold() -> None:
    harness = Harness(slow_handler_threshold_ms=0)

    def handler(context: EventContext) -> None:
        del context
        harness.clock.advance(10_000)

    harness.router.add_handler(harness.panel, "timer.fired", handler)
    event = harness.emit()
    harness.router.dispatch(event, harness.panel)

    assert harness.diagnostics == []


def test_default_key_handler_reported_and_dispatch_unaffected() -> None:
    harness = Harness(slow_handler_threshold_ms=50)
    node = harness.panel
    harness.router.set_default_key_handler(
        node.type_name,
        lambda context: (harness.clock.advance(80), True)[1],
    )
    event = harness.emitter.emit(
        "input.key.pressed", {"key": "ctrl+a", "text": None, "repeat": False}
    )
    final = harness.router.dispatch(event, node)

    assert final.handled
    assert len(harness.diagnostics) == 1
    assert "slow handler: dispatching input.key.pressed" in harness.diagnostics[0]
    assert "took 80 ms" in harness.diagnostics[0]


def test_threshold_validation_rejects_negative() -> None:
    harness = Harness(slow_handler_threshold_ms=10)
    with pytest.raises(ValueError, match="non-negative"):
        EventRouter(
            harness.emitter, harness.commands, slow_handler_threshold_ms=-1
        )


def test_bubble_and_capture_handlers_each_reported() -> None:
    harness = Harness(slow_handler_threshold_ms=10)
    root = harness.root

    def handler(context: EventContext) -> None:
        del context
        harness.clock.advance(50)

    harness.router.add_handler(root, "timer.fired", handler, capture=True)
    harness.router.add_handler(root, "timer.fired", handler, capture=False)
    event = harness.emit()
    harness.router.dispatch(event, harness.panel)

    assert len(harness.diagnostics) == 2
    assert all("slow handler" in line for line in harness.diagnostics)


def test_handler_exception_path_still_measures() -> None:
    harness = Harness(slow_handler_threshold_ms=10)

    def handler(context: EventContext) -> None:
        del context
        harness.clock.advance(500)
        raise RuntimeError("boom")

    harness.router.add_handler(harness.panel, "timer.fired", handler)
    event = harness.emit()
    harness.router.dispatch(event, harness.panel)

    kinds = "\n".join(harness.diagnostics)
    assert "slow handler" in kinds
    assert "handler exception" in kinds


def test_event_phase_values_untouched_by_measurement() -> None:
    harness = Harness(slow_handler_threshold_ms=1)
    node = harness.panel

    def handler(context: EventContext) -> None:
        assert context.phase is EventPhase.TARGET
        harness.clock.advance(2)

    harness.router.add_handler(node, "timer.fired", handler)
    event = harness.emit()
    harness.router.dispatch(event, node)

    assert harness.diagnostics
