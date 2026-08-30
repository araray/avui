"""Native Button rendering, commands, confirmation, and lifecycle contracts."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest

from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandRegistry,
    CommandResult,
    CommandStatus,
    HandlerTier,
)
from avui.core import Enablement, Point, Rect, Size
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.render import Attr, Canvas, Painter
from avui.runtime import (
    Event,
    EventEmitter,
    Lane,
    Message,
    PostResult,
    RuntimeQueue,
    Scheduler,
    VirtualClock,
    lane_capacity,
)
from avui.widget import (
    ConfirmationRequest,
    PropertyError,
    WidgetConfig,
    WidgetRegistry,
    WidgetTree,
    WidgetTreeConfig,
)
from avui.widgets import Button, ButtonVariant, register_baseline_widgets


class Confirmations:
    def __init__(self, accepted: bool = True) -> None:
        self.accepted = accepted
        self.requests: list[ConfirmationRequest] = []
        self._resolutions: dict[str, Callable[[bool], None]] = {}
        self.cancelled: list[str] = []

    def request(
        self,
        request: ConfirmationRequest,
        resolution: Callable[[bool], None],
    ) -> bool:
        self.requests.append(request)
        if self.accepted:
            self._resolutions[request.owner_id] = resolution
        return self.accepted

    def cancel(self, owner_id: str) -> bool:
        self.cancelled.append(owner_id)
        return self._resolutions.pop(owner_id, None) is not None

    def resolve(self, owner_id: str, confirmed: bool) -> None:
        self._resolutions.pop(owner_id)(confirmed)


@dataclass(slots=True)
class Harness:
    button: Button
    tree: WidgetTree
    queue: RuntimeQueue
    clock: VirtualClock
    scheduler: Scheduler
    emitter: EventEmitter
    commands: CommandRegistry
    focus: FocusManager
    router: EventRouter
    journal: list[Event]
    diagnostics: list[str]

    def key(self, key: str, *, repeat: bool = False) -> Event:
        return self.emitter.emit(
            "input.key.pressed",
            {"key": key, "text": None, "repeat": repeat},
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


def mounted_button(
    *,
    confirmations: Confirmations | None = None,
    warning_ms: int = 250,
) -> Harness:
    clock = VirtualClock()
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "button-test")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    journal: list[Event] = []
    router.set_journal(journal.append)
    diagnostics: list[str] = []
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            router=router,
            confirmation_service=confirmations,
            command_warning_ms=warning_ms,
            diagnostic_sink=diagnostics.append,
        )
    )
    button = Button(WidgetConfig("save"))
    tree.mount_root(button)
    button.measure(Size(20, 1))
    button.arrange(Rect.from_xywh(0, 0, 20, 1))
    focus.push_scope(ScopeConfig("main", button))
    queue.drain()
    journal.clear()
    return Harness(
        button,
        tree,
        queue,
        clock,
        scheduler,
        emitter,
        commands,
        focus,
        router,
        journal,
        diagnostics,
    )


def paint_button(button: Button, width: int) -> tuple[str, Canvas]:
    button.measure(Size(width, 1))
    button.arrange(Rect.from_xywh(0, 0, width, 1))
    canvas = Canvas(Size(width, 1))
    button.paint(Painter(canvas, canvas.bounds))
    row = "".join(canvas.cell(Point(x, 0)).grapheme for x in range(width))
    return row, canvas


def register_save(
    harness: Harness,
    handler: Callable[[CommandContext], CommandResult],
) -> None:
    assert harness.commands.register_command(
        "app.save",
        "Save",
        (ArgField("count", ArgKind.INTEGER, required=True),),
    )
    harness.commands.add_handler(
        "app.save", HandlerTier.APPLICATION, "", None, handler
    )
    harness.button.set_command("app.save", {"count": 3})


def test_mnemonic_rendering_variant_and_accessibility() -> None:
    button = Button(WidgetConfig("save"))
    button.set_text("&Save && close")
    row, canvas = paint_button(button, 20)
    assert row == "[Save & close]      "
    assert canvas.cell(Point(1, 0)).style.attrs & Attr.UNDERLINE
    assert button.display_text == "Save & close"
    assert button.accessible_name == "Save & close"
    assert button.style_parts == ("label", "mnemonic")
    assert button.type_name == "Button"
    assert button.style_role == "button"
    assert button.focusable and button.activation_command == "widget.activate"

    button.set_variant(ButtonVariant.DANGER)
    assert button.variant is ButtonVariant.DANGER
    inspected = button.inspect()
    assert inspected["accessibility"] == {
        "role": "button",
        "name": "Save & close",
        "enabled": True,
    }
    assert inspected["button"]["variant"] == "danger"

    button.set_disabled(True)
    assert paint_button(button, 20)[0] == "[! Save & close]    "
    assert button.enablement is Enablement.DISABLED


def test_properties_json_validation_and_registry_metadata() -> None:
    button = Button(WidgetConfig("button"))
    assert button.properties.property_names == (
        "busy",
        "command",
        "command_args",
        "confirm",
        "disabled",
        "text",
        "variant",
    )
    button.properties.assign_config("text", "Run")
    button.properties.assign_config("command", "command:app.run")
    button.properties.assign_config("command_args", {"nested": [1, True, None]})
    assert button.command == "app.run"
    assert button.command_args == {"nested": [1, True, None]}
    with pytest.raises(PropertyError, match="not declaratively configurable"):
        button.properties.assign_config("busy", True)
    with pytest.raises(PropertyError, match="widget.activate"):
        button.set_command("widget.activate")
    with pytest.raises(PropertyError, match="string object keys"):
        button.command_args_property.set({1: "not exact JSON"})
    with pytest.raises(PropertyError, match="primary"):
        button.properties.assign_config("variant", "secondary")

    registry = WidgetRegistry()
    assert register_baseline_widgets(registry).ok
    registration = registry.lookup("button")
    assert registration is not None
    assert registration.type_name == "Button"
    assert registration.focusable and not registration.child_container
    assert isinstance(registry.create("button", WidgetConfig("created")), Button)


def test_keyboard_pointer_and_programmatic_activation_converge_once() -> None:
    harness = mounted_button()
    calls: list[tuple[dict[str, Any], str]] = []

    def save(context: CommandContext) -> CommandResult:
        calls.append((context.args, context.target.identifier))
        return CommandResult.completed({"saved": True})

    register_save(harness, save)
    assert harness.router.dispatch_input(harness.key("Enter")).handled
    assert harness.router.dispatch_input(
        harness.key("Space", repeat=True)
    ).handled
    assert len(calls) == 1

    harness.router.dispatch_input(
        harness.mouse("input.mouse.pressed", 2, 0)
    )
    assert harness.button.interaction("pressed") == "pressed"
    harness.router.dispatch_input(
        harness.mouse("input.mouse.released", 2, 0)
    )
    assert harness.button.interaction("pressed") == "released"
    assert len(calls) == 2

    harness.router.dispatch_input(
        harness.mouse("input.mouse.pressed", 2, 0)
    )
    harness.router.dispatch_input(
        harness.mouse("input.mouse.released", 30, 3)
    )
    assert len(calls) == 2
    assert harness.button.activate().status is CommandStatus.COMPLETED
    assert calls == [({"count": 3}, "save")] * 3
    activated = [event for event in harness.journal if event.type == "widget.activated"]
    assert len(activated) == 3
    assert activated[-1].payload["args"] == {"count": 3}

    harness.button.set_disabled(True)
    failed = harness.button.activate()
    assert failed.status is CommandStatus.FAILED
    assert "disabled" in failed.error
    assert len(calls) == 3


def test_async_command_projects_busy_warns_and_clears_on_completion() -> None:
    harness = mounted_button(warning_ms=250)
    register_save(harness, lambda _context: CommandResult.pending())
    assert harness.router.dispatch_input(harness.key("Enter")).handled
    correlation = harness.button.active_correlation
    assert correlation
    assert harness.button.busy
    assert harness.button.enablement is Enablement.DISABLED
    assert harness.button.pseudo_state("busy")
    assert harness.commands.pending_count == 1
    assert harness.scheduler.pending_count == 1

    harness.clock.advance(250)
    assert harness.scheduler.run_due() == 1
    harness.queue.drain()
    warnings = [
        item
        for item in harness.diagnostics
        if "exceeded busy warning threshold" in item
    ]
    assert len(warnings) == 1

    assert harness.commands.complete(correlation, CommandResult.completed())
    assert not harness.button.busy
    assert harness.button.active_correlation == ""
    assert harness.button.enablement is Enablement.ENABLED
    assert harness.commands.pending_count == 0
    assert harness.scheduler.pending_count == 0


def test_confirmation_accept_reject_service_failure_and_unmount_cancel() -> None:
    confirmations = Confirmations()
    harness = mounted_button(confirmations=confirmations)
    calls: list[int] = []
    register_save(
        harness,
        lambda context: calls.append(context.args["count"])
        or CommandResult.completed(),
    )
    harness.button.set_confirm("Save changes?")

    assert harness.button.activate().status is CommandStatus.COMPLETED
    assert harness.button.confirmation_pending and harness.button.busy
    assert confirmations.requests[-1] == ConfirmationRequest(
        "save", "Save changes?", "app.save", {"count": 3}
    )
    confirmations.resolve("save", False)
    assert harness.button.confirmation_pending
    harness.queue.drain()
    assert not harness.button.confirmation_pending
    assert not harness.button.busy and calls == []

    harness.button.activate()
    confirmations.resolve("save", True)
    harness.queue.drain()
    assert calls == [3]
    assert not harness.button.busy

    harness.button.activate()
    assert harness.tree.unmount("save") is harness.button
    harness.queue.drain()
    assert confirmations.cancelled == ["save"]
    assert not harness.button.confirmation_pending

    no_service = mounted_button()
    register_save(no_service, lambda _context: CommandResult.completed())
    no_service.button.set_confirm("Proceed?")
    failed = no_service.button.activate()
    assert failed.status is CommandStatus.FAILED
    assert "confirmation service" in failed.error


def test_evicted_confirmation_resolution_recovers_without_timing_out_decision() -> None:
    confirmations = Confirmations()
    harness = mounted_button(confirmations=confirmations)
    calls = 0

    def run(_context: CommandContext) -> CommandResult:
        nonlocal calls
        calls += 1
        return CommandResult.completed()

    register_save(harness, run)
    harness.button.set_confirm("Save changes?")
    assert harness.button.activate().status is CommandStatus.COMPLETED
    confirmations.resolve("save", True)
    for index in range(lane_capacity(Lane.INPUT)):
        assert harness.queue.post(
            Message(
                Lane.INPUT,
                lambda: None,
                coalesce_key=f"evict-button-confirmation:{index}",
            )
        ) is not PostResult.REJECTED

    harness.clock.advance_ms(50)
    harness.scheduler.run_due()
    harness.queue.drain()

    assert calls == 1
    assert not harness.button.busy
    assert harness.scheduler.pending_count == 0
    state = harness.button.inspect()["button"]
    assert state["confirmation_resolution_rejected"] == 0
    assert state["confirmation_resolution_recovered"] == 1


def test_confirmation_request_defensively_copies_exact_json() -> None:
    args = {"items": [1, 2]}
    request = ConfirmationRequest("owner", "Proceed?", "app.run", args)
    args["items"].append(3)
    assert request.args == {"items": [1, 2]}
    with pytest.raises(ValueError, match="keys"):
        ConfirmationRequest("owner", "Proceed?", "app.run", {1: "bad"})  # type: ignore[dict-item]
    with pytest.raises(ValueError, match="exact JSON"):
        ConfirmationRequest("owner", "Proceed?", "app.run", {"bad": float("nan")})
