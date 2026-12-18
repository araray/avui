"""Dialog overlay, focus, action, and confirmation conformance tests.

Modal focus trap/restore and modal semantic state (AVUI-A11Y-005)."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.commands import (
    CommandContext,
    CommandRegistry,
    CommandResult,
    CommandStatus,
    HandlerTier,
)
from avui.core import Lifecycle, Point, Rect, Size, Visibility
from avui.data import WidgetBindingRegistry, make_property_adapter
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig, TrapState
from avui.layout import LayoutContext, LayoutEngine, LayoutEngineConfig
from avui.render import Canvas, FramePipeline, Painter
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
    DIALOG_WIDGET_NAMES,
    Button,
    Dialog,
    DialogConfirmationService,
    Stack,
    dialog_widget_registrations,
    register_baseline_widgets,
    register_dialog_widgets,
)


class TallBody(Widget):
    def __init__(self, identifier: str) -> None:
        super().__init__(
            WidgetConfig(
                identifier,
                type_name="TallBody",
                style_role="body-content",
                focusable=True,
            )
        )

    def on_measure(self, _context: LayoutContext, available: Size) -> Size:
        return Size(available.width, min(available.height, 20))

    def on_paint(self, painter: Painter) -> None:
        for row in range(self.content_rect.size.height):
            painter.write_text(
                Point(self.content_rect.origin.x, self.content_rect.origin.y + row),
                f"body-{row}",
                self.resolved_style(),
            )


@dataclass(slots=True)
class Harness:
    queue: RuntimeQueue
    clock: VirtualClock
    scheduler: Scheduler
    emitter: EventEmitter
    commands: CommandRegistry
    focus: FocusManager
    router: EventRouter
    confirmations: DialogConfirmationService
    tree: WidgetTree
    widget_events: list[Event]
    diagnostics: list[str]
    viewport: Size = Size(60, 16)
    base: Stack | None = None
    invoker: Button | None = None
    fallback: Button | None = None
    dialog: Dialog | None = None

    def key(self, value: str, *, repeat: bool = False) -> Event:
        return self.emitter.emit("input.key.pressed", {"key": value, "repeat": repeat})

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

    def arrange_all(self) -> None:
        for root in self.tree.roots:
            root.measure(self.viewport)
            root.arrange(Rect(Point(), self.viewport))

    def drain(self) -> None:
        for _pass in range(6):
            self.queue.drain()
        self.arrange_all()

    def mount_dialog(self, dialog: Dialog) -> Dialog:
        base = Stack(WidgetConfig("base"))
        invoker = Button(WidgetConfig("invoke"))
        invoker.set_text("Open")
        fallback = Button(WidgetConfig("fallback"))
        fallback.set_text("Fallback")
        base.add_child(invoker)
        base.add_child(fallback)
        base.add_child(dialog)
        self.base = base
        self.invoker = invoker
        self.fallback = fallback
        self.dialog = dialog
        self.tree.mount_root(base)
        self.arrange_all()
        self.queue.drain()
        self.focus.push_scope(ScopeConfig("main", base, invoker), "test-view")
        assert self.focus.request_focus(invoker, "test-invoker")
        self.tree.note_frame_committed()
        self.drain()
        assert dialog.is_open
        return dialog

    def paint_rows(self) -> tuple[str, ...]:
        canvas = Canvas(self.viewport)
        painter = Painter(canvas, canvas.bounds)
        for root in self.tree.roots:
            root.paint(painter)
        return tuple(
            "".join(
                canvas.cell(Point(x, y)).grapheme for x in range(self.viewport.width)
            )
            for y in range(self.viewport.height)
        )


@pytest.fixture
def harness() -> Harness:
    queue = RuntimeQueue()
    clock = VirtualClock()
    scheduler = Scheduler(clock, queue)
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "dialog-test")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    router.set_view_id_provider(lambda: "main")
    confirmations = DialogConfirmationService()
    widget_events: list[Event] = []
    diagnostics: list[str] = []
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            command_registry=commands,
            focus_manager=focus,
            router=router,
            confirmation_service=confirmations,
            event_sink=widget_events.append,
            diagnostic_sink=diagnostics.append,
        )
    )
    confirmations.attach(tree)
    result = Harness(
        queue,
        clock,
        scheduler,
        emitter,
        commands,
        focus,
        router,
        confirmations,
        tree,
        widget_events,
        diagnostics,
    )
    yield result
    confirmations.detach()


def test_shutdown_exhausts_every_dialog_layer_after_handler_failures(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dialog = Dialog(WidgetConfig("hostile"))
    dialog.set_actions(
        [
            {"label": "Cancel", "role": "cancel"},
            {"label": "OK", "role": "default"},
        ]
    )
    closed: list[object] = []
    dialog.set_close_callback(closed.append)
    harness.tree.mount_root(dialog)
    harness.queue.drain()
    harness.focus.push_scope(ScopeConfig("main", None), "hostile-test")
    assert dialog.open("open-trace")
    harness.drain()

    layer = harness.tree.find(dialog.overlay_root_id)
    panel = dialog._panel
    actions = tuple(dialog._action_widgets)
    assert layer is not None and panel is not None and actions
    layer_handler = layer._handler
    panel_handlers = tuple(panel._handlers)
    action_handlers = tuple(action._handler for action in actions)
    owner_handlers = tuple(dialog._command_handlers)
    assert layer_handler and panel_handlers and all(action_handlers) and owner_handlers

    dialog.set_modal(False)
    assert dialog._rebuild_pending
    remove_command = harness.commands.remove_handler
    remove_router = harness.router.remove_handler
    calls: list[str] = []

    def hostile_command(identifier: int) -> bool:
        calls.append(f"command:{identifier}")
        remove_command(identifier)
        raise RuntimeError(f"command {identifier} cleanup failed")

    def hostile_router(identifier: int) -> bool:
        calls.append(f"router:{identifier}")
        remove_router(identifier)
        raise ValueError(f"router {identifier} cleanup failed")

    monkeypatch.setattr(harness.commands, "remove_handler", hostile_command)
    monkeypatch.setattr(harness.router, "remove_handler", hostile_router)
    with pytest.raises(BaseExceptionGroup, match="widget shutdown cleanup failed"):
        harness.tree.shutdown_unmount_all()

    assert calls == [
        f"router:{layer_handler}",
        *(f"router:{identifier}" for identifier in panel_handlers),
        *(f"command:{identifier}" for identifier in action_handlers),
        *(f"command:{identifier}" for identifier in owner_handlers),
    ]
    assert harness.commands._handlers == []
    assert harness.router._handlers == []
    assert layer._handler == 0
    assert layer._router is None
    assert layer.lifecycle is Lifecycle.DISPOSED
    assert panel._handlers == []
    assert panel._router is None
    assert panel.lifecycle is Lifecycle.DISPOSED
    for action in actions:
        assert action._handler == 0
        assert action._commands is None
        assert action.lifecycle is Lifecycle.DISPOSED
    assert dialog._command_handlers == []
    assert dialog._commands is None
    assert dialog._router is None
    assert dialog._focus is None
    assert dialog._mounted_tree is None
    assert dialog._panel is None
    assert dialog._body_viewport is None
    assert dialog._action_widgets == []
    assert not dialog._open
    assert not dialog._opening_pending
    assert not dialog._auto_open_pending
    assert not dialog._rebuild_pending
    assert dialog._invoker_view_id == ""
    assert dialog._invoker_scope_id == ""
    assert dialog._invoker_trace_id == ""
    assert dialog._close_callback is None
    assert dialog.lifecycle is Lifecycle.DISPOSED
    assert closed == []
    assert harness.tree.roots == ()
    harness.queue.drain()
    assert harness.tree.roots == ()


def test_modal_default_action_tabs_invokes_and_restores(harness: Harness) -> None:
    assert harness.commands.register_command("app.save", "Save")
    saves = 0

    def save(_context: CommandContext) -> CommandResult:
        nonlocal saves
        saves += 1
        return CommandResult.completed({"saved": True})

    harness.commands.add_handler("app.save", HandlerTier.APPLICATION, "", None, save)
    dialog = Dialog(WidgetConfig("editor"))
    dialog.set_title("Save changes?")
    dialog.set_body("The default action is selected on entry.")
    dialog.set_actions(
        [
            {"label": "More", "role": "ordinary"},
            {"label": "Cancel", "role": "cancel"},
            {
                "label": "Save",
                "command": "app.save",
                "role": "default",
                "variant": "primary",
            },
        ]
    )
    harness.mount_dialog(dialog)

    assert harness.focus.trap_state is TrapState.TRAPPED
    assert harness.focus.focused is harness.tree.find(
        "editor/__dialog_overlay/panel/action/2"
    )
    harness.router.dispatch_input(harness.key("Tab"))
    assert harness.focus.focused is harness.tree.find(
        "editor/__dialog_overlay/panel/action/0"
    )
    harness.router.dispatch_input(harness.key("Shift+Tab"))
    assert harness.focus.focused is harness.tree.find(
        "editor/__dialog_overlay/panel/action/2"
    )

    harness.router.dispatch_input(harness.key("Enter"))
    assert saves == 1
    assert not dialog.is_open
    assert harness.focus.focused is harness.invoker
    assert harness.focus.trap_state is TrapState.UNTRAPPED
    harness.drain()
    assert len(harness.tree.roots) == 1
    assert [event.type for event in harness.widget_events] == [
        "dialog.opened",
        "dialog.closed",
    ]
    assert harness.widget_events[-1].payload["role"] == "default"
    assert harness.widget_events[-1].payload["command"] == "app.save"
    assert not dialog.persistence_fields


def test_failed_default_stays_open_then_escape_uses_cancel(harness: Harness) -> None:
    assert harness.commands.register_command("app.fail", "Fail")
    assert harness.commands.register_command("app.cancel", "Cancel")
    cancellations = 0
    harness.commands.add_handler(
        "app.fail",
        HandlerTier.APPLICATION,
        "",
        None,
        lambda _context: CommandResult.failed("expected failure"),
    )

    def cancel(_context: CommandContext) -> CommandResult:
        nonlocal cancellations
        cancellations += 1
        return CommandResult.completed()

    harness.commands.add_handler(
        "app.cancel", HandlerTier.APPLICATION, "", None, cancel
    )
    dialog = Dialog(WidgetConfig("failure"))
    dialog.set_actions(
        [
            {"label": "Cancel", "command": "app.cancel", "role": "cancel"},
            {"label": "Try", "command": "app.fail", "role": "default"},
        ]
    )
    harness.mount_dialog(dialog)

    harness.router.dispatch_input(harness.key("Enter"))
    assert dialog.is_open
    assert "expected failure" in harness.diagnostics[-1]
    harness.router.dispatch_input(harness.key("Esc"))
    assert cancellations == 1
    assert not dialog.is_open
    assert harness.widget_events[-1].payload["role"] == "cancel"


def test_modal_traverses_once_when_the_host_has_global_focus_commands(harness: Harness) -> None:
    assert harness.commands.register_command("focus.next", "Next focus")
    assert harness.commands.register_command("focus.previous", "Previous focus")

    def advance(_context: CommandContext) -> CommandResult:
        assert harness.focus.focus_next()
        return CommandResult.completed()

    def retreat(_context: CommandContext) -> CommandResult:
        assert harness.focus.focus_previous()
        return CommandResult.completed()

    harness.commands.add_handler("focus.next", HandlerTier.APPLICATION, "", None, advance)
    harness.commands.add_handler("focus.previous", HandlerTier.APPLICATION, "", None, retreat)
    dialog = Dialog(WidgetConfig("review"))
    dialog.set_actions(
        [
            {"label": "Back", "role": "default"},
            {"label": "Approve", "role": "ordinary"},
            {"label": "Deny", "role": "ordinary"},
        ]
    )
    decisions = []
    dialog.set_close_callback(decisions.append)
    harness.mount_dialog(dialog)

    approve = harness.tree.find("review/__dialog_overlay/panel/action/1")
    deny = harness.tree.find("review/__dialog_overlay/panel/action/2")
    harness.router.dispatch_input(harness.key("Tab"))
    assert harness.focus.focused is approve
    harness.router.dispatch_input(harness.key("Tab"))
    assert harness.focus.focused is deny
    harness.router.dispatch_input(harness.key("Shift+Tab"))
    assert harness.focus.focused is approve
    harness.router.dispatch_input(harness.key("Enter"))
    assert len(decisions) == 1 and decisions[0].action_index == 1


def test_pointer_and_outside_press_paths(harness: Harness) -> None:
    assert harness.commands.register_command("app.run", "Run")
    runs = 0

    def run(_context: CommandContext) -> CommandResult:
        nonlocal runs
        runs += 1
        return CommandResult.completed()

    harness.commands.add_handler("app.run", HandlerTier.APPLICATION, "", None, run)
    dialog = Dialog(WidgetConfig("pointer"))
    dialog.set_actions([{"label": "Run", "command": "app.run", "role": "ordinary"}])
    harness.mount_dialog(dialog)
    action = harness.tree.find("pointer/__dialog_overlay/panel/action/0")
    assert action is not None and not action.frame_rect.empty
    point = action.frame_rect.origin
    harness.router.dispatch_input(
        harness.mouse("input.mouse.pressed", point.x, point.y)
    )
    harness.router.dispatch_input(
        harness.mouse("input.mouse.released", point.x, point.y)
    )
    assert runs == 1 and not dialog.is_open

    harness.drain()
    dismissing = Dialog(WidgetConfig("dismissing"))
    dismissing.set_dismiss_policy("dismiss")
    dismissing.set_actions([{"label": "OK", "role": "default"}])
    assert harness.base is not None
    harness.tree.mount(harness.base, dismissing)
    harness.drain()
    assert dismissing.is_open and not dismissing.panel_rect.contains_point(Point())
    harness.router.dispatch_input(harness.mouse("input.mouse.pressed", 0, 0))
    assert not dismissing.is_open
    assert harness.widget_events[-1].payload["role"] == "dismiss"


def test_modal_reject_modeless_and_live_policy_rebuild(harness: Harness) -> None:
    rejecting = Dialog(WidgetConfig("rejecting"))
    rejecting.set_actions([{"label": "OK", "role": "default"}])
    harness.mount_dialog(rejecting)
    rejecting_layer = harness.tree.find(rejecting.overlay_root_id)
    rejecting_panel = rejecting._panel
    rejecting_actions = tuple(rejecting._action_widgets)
    assert rejecting_layer is not None and rejecting_panel is not None
    assert rejecting_actions
    before = harness.focus.trap_violations
    harness.router.dispatch_input(harness.mouse("input.mouse.pressed", 0, 0))
    assert rejecting.is_open
    assert harness.focus.trap_violations == before + 1
    assert rejecting.dismiss()
    harness.drain()
    assert rejecting_layer.lifecycle is Lifecycle.DISPOSED
    assert rejecting_panel.lifecycle is Lifecycle.DISPOSED
    assert all(action.lifecycle is Lifecycle.DISPOSED for action in rejecting_actions)

    modeless = Dialog(WidgetConfig("modeless"))
    modeless.set_modal(False)
    modeless.set_dismiss_policy("dismiss")
    modeless.set_actions(
        [
            {"label": "Cancel", "role": "cancel"},
            {"label": "OK", "role": "default"},
        ]
    )
    assert harness.base is not None
    harness.tree.mount(harness.base, modeless)
    harness.drain()
    assert harness.focus.trap_state is TrapState.UNTRAPPED
    assert harness.focus.active_scope is not None
    assert harness.focus.active_scope.id == modeless.overlay_root_id
    assert not modeless.inspect()["accessibility"]["background_inert"]

    modeless.set_modal(True)
    harness.drain()
    assert modeless.is_open and harness.focus.trap_state is TrapState.TRAPPED
    modeless.set_modal(False)
    harness.drain()
    assert modeless.is_open and harness.focus.trap_state is TrapState.UNTRAPPED
    assert sum(event.type == "dialog.opened" for event in harness.widget_events) == 2


def test_overlay_dismiss_command_honors_live_dialog_policy(harness: Harness) -> None:
    dialog = Dialog(WidgetConfig("overlay-command"))
    dialog.set_actions([{"label": "OK", "role": "default"}])
    harness.mount_dialog(dialog)
    context = CommandContext(
        target=dialog,
        view_id="main",
        scope_id=dialog.overlay_root_id,
    )

    rejected = harness.commands.query_enablement("overlay.dismiss", context)
    assert not rejected.enabled
    assert "not dismissible" in rejected.reason
    assert dialog.is_open

    dialog.set_dismiss_policy("dismiss")
    harness.drain()
    assert dialog.is_open
    assert harness.commands.is_enabled("overlay.dismiss", context)
    result = harness.commands.invoke("overlay.dismiss", None, context)
    assert result.status is CommandStatus.COMPLETED
    harness.drain()
    assert not dialog.is_open
    assert harness.widget_events[-1].payload["role"] == "dismiss"


def test_resize_scroll_widget_body_reparent_and_accessibility(
    harness: Harness,
) -> None:
    dialog = Dialog(WidgetConfig("small"))
    dialog.set_title("Constrained dialog")
    dialog.set_body("\n".join(f"line-{line}" for line in range(24)))
    dialog.set_actions([{"label": "OK", "role": "default"}])
    harness.mount_dialog(dialog)
    harness.viewport = Size(24, 6)
    harness.arrange_all()
    assert dialog.panel_rect.size.width <= harness.viewport.width
    assert dialog.panel_rect.size.height == harness.viewport.height
    assert dialog.action_row_rect.bottom == dialog.panel_rect.bottom
    assert dialog.body_row_count > dialog.body_viewport_rect.size.height
    harness.router.dispatch_input(harness.key("End"))
    harness.arrange_all()
    assert dialog.body_scroll_row > 0
    assert "[OK]" in harness.paint_rows()[dialog.action_row_rect.origin.y]

    assert dialog.dismiss()
    harness.drain()
    widget_dialog = Dialog(WidgetConfig("widget-body"))
    body = TallBody("dialog-body-content")
    widget_dialog.set_body_widget(body)
    widget_dialog.set_actions([{"label": "Cancel", "role": "cancel"}])
    assert harness.base is not None
    harness.tree.mount(harness.base, widget_dialog)
    harness.drain()
    assert body.parent is not None
    assert body.parent.identifier == "widget-body/__dialog_overlay/panel/body"
    assert body.parent.clips_children
    assert harness.tree.unmount("invoke") is harness.invoker
    harness.router.dispatch_input(harness.key("Esc"))
    assert harness.focus.focused is harness.fallback
    harness.drain()
    assert body.parent is widget_dialog
    inspected = widget_dialog.inspect()
    assert inspected["accessibility"]["role"] == "dialog"
    assert inspected["dialog"]["body_kind"] == "widget"


def test_action_assignment_is_atomic_and_saturated_close_recovers(
    harness: Harness,
) -> None:
    standalone = Dialog(WidgetConfig("atomic"))
    standalone.set_title("Atomic")
    standalone.set_actions([{"label": "OK", "role": "default"}])
    before = standalone.actions
    with pytest.raises(PropertyError, match="at most one default"):
        standalone.set_actions(
            [
                {"label": "One", "role": "default"},
                {"label": "Two", "role": "default"},
            ]
        )
    assert standalone.actions == before
    assert standalone.inspect()["accessibility"] == {
        "role": "dialog",
        "name": "Atomic",
        "modal": True,
        "background_inert": False,
        "focus_trapped": False,
    }

    dialog = Dialog(WidgetConfig("recover"))
    dialog.set_actions([{"label": "Cancel", "role": "cancel"}])
    harness.mount_dialog(dialog)
    for index in range(lane_capacity(Lane.INTERNAL)):
        assert (
            harness.queue.post(
                Message(
                    Lane.INTERNAL,
                    lambda: None,
                    coalesce_key=f"fill-dialog-{index}",
                )
            )
            is PostResult.ACCEPTED
        )
    harness.router.dispatch_input(harness.key("Esc"))
    assert not dialog.is_open
    stale = harness.tree.find(dialog.overlay_root_id)
    assert stale is not None and stale.visibility is Visibility.HIDDEN
    assert "next open or owner unmount" in harness.diagnostics[-1]
    while harness.queue.depth(Lane.INTERNAL):
        harness.queue.drain()
    assert dialog.open()
    harness.drain()
    recovered = harness.tree.find(dialog.overlay_root_id)
    assert stale.lifecycle is Lifecycle.DISPOSED
    assert recovered is not None and recovered.visibility is Visibility.VISIBLE


def test_real_button_confirmation_cancel_accept_and_unmount(harness: Harness) -> None:
    assert harness.commands.register_command("app.remove", "Remove")
    removals = 0

    def remove(_context: CommandContext) -> CommandResult:
        nonlocal removals
        removals += 1
        return CommandResult.completed()

    harness.commands.add_handler(
        "app.remove", HandlerTier.APPLICATION, "", None, remove
    )
    button = Button(WidgetConfig("remove"))
    button.set_text("Remove")
    button.set_command("app.remove")
    button.set_confirm("Really remove it?")
    harness.tree.mount_root(button)
    harness.arrange_all()
    harness.queue.drain()
    harness.focus.push_scope(ScopeConfig("main", button, button))
    assert harness.focus.request_focus(button, "test")

    harness.router.dispatch_input(harness.key("Enter"))
    assert button.busy
    harness.drain()
    confirmation = harness.tree.find("remove/__confirmation_dialog")
    assert isinstance(confirmation, Dialog) and confirmation.is_open
    harness.router.dispatch_input(harness.key("Esc"))
    harness.drain()
    assert confirmation.lifecycle is Lifecycle.DISPOSED
    assert removals == 0 and not button.busy
    assert harness.confirmations.pending_count == 0

    harness.router.dispatch_input(harness.key("Enter"))
    harness.drain()
    confirmation = harness.tree.find("remove/__confirmation_dialog")
    assert isinstance(confirmation, Dialog) and confirmation.is_open
    harness.router.dispatch_input(harness.key("Enter"))
    harness.drain()
    assert confirmation.lifecycle is Lifecycle.DISPOSED
    assert removals == 1 and not button.busy
    assert harness.confirmations.pending_count == 0

    harness.router.dispatch_input(harness.key("Enter"))
    harness.drain()
    assert harness.confirmations.pending_count == 1
    confirmation = harness.tree.find("remove/__confirmation_dialog")
    assert isinstance(confirmation, Dialog)
    assert harness.tree.unmount("remove") is button
    harness.queue.drain()
    assert harness.confirmations.pending_count == 0
    assert harness.tree.find("remove/__confirmation_dialog") is None
    assert confirmation.lifecycle is Lifecycle.DISPOSED
    assert removals == 1


def test_staged_factory_schema_binding_and_baseline_are_independent() -> None:
    assert DIALOG_WIDGET_NAMES == ("dialog",)
    registrations = dialog_widget_registrations()
    assert len(registrations) == 1
    registration = registrations[0]
    assert registration.name == "dialog"
    assert registration.type_name == "Dialog"
    assert not registration.focusable and not registration.child_container
    assert registration.origin == "core" and registration.state_version == 1
    assert registration.config_schema_document is not None
    body_schema = registration.config_schema_document["properties"]["body"]
    assert body_schema["type"] == ["string", "object"]

    registry = WidgetRegistry()
    assert register_dialog_widgets(registry).ok
    created = registry.create("dialog", WidgetConfig("created-dialog"))
    assert isinstance(created, Dialog)
    created.properties.assign_config("title", "Configured")
    created.properties.assign_config("modal", False)
    created.properties.assign_config("actions", [{"label": "Close", "role": "cancel"}])
    assert created.title == "Configured" and not created.modal
    assert created.action_specs[0].role.value == "cancel"
    refused = register_dialog_widgets(registry)
    assert not refused.ok and registry.names == DIALOG_WIDGET_NAMES

    baseline = WidgetRegistry()
    assert register_baseline_widgets(baseline).ok
    assert baseline.names == BASELINE_WIDGET_NAMES
    assert "dialog" not in baseline.names

    title = created.properties.find("title")
    assert title is not None and title.config_eligible
    adapter = make_property_adapter(title)
    widgets = WidgetBindingRegistry()
    widgets.register_widget(created.identifier, created)
    widgets.expose(created.identifier, "title", adapter)
    resolved = widgets.property(created.identifier, "title")
    assert resolved is not None and resolved.type == "string"
    assert resolved.assign("Bound title") is PropertyAssignStatus.CHANGED
    assert created.title == "Bound title"


def test_dialog_factory_opens_real_overlay_in_headless_pipeline() -> None:
    registry = WidgetRegistry()
    assert register_dialog_widgets(registry).ok
    created = registry.create("dialog", WidgetConfig("pipeline-dialog"))
    assert isinstance(created, Dialog)
    created.set_title("Pipeline dialog")
    created.set_body("Rendered through the real frame pipeline.")
    created.set_actions([{"label": "OK", "role": "default"}])

    size = Size(40, 8)
    backend = HeadlessBackend(HeadlessConfig(size))
    backend.initialize()
    clock = VirtualClock()
    pipeline = FramePipeline(backend, clock)
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "dialog-pipeline")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            pipeline=pipeline,
            layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
            scheduler=scheduler,
            command_registry=commands,
            focus_manager=focus,
            router=router,
        )
    )
    tree.mount_root(created)
    queue.drain()
    first = pipeline.render_frame()
    assert first is not None and first.commit_succeeded
    tree.note_frame_committed()
    queue.drain()
    queue.drain()
    clock.advance(50)
    opened = pipeline.render_frame()
    assert opened is not None and opened.commit_succeeded
    assert created.is_open and pipeline.overlay_count == 1
    rows = tuple(
        "".join(
            backend.committed_canvas.cell(Point(x, y)).grapheme
            for x in range(size.width)
        )
        for y in range(size.height)
    )
    assert any("Pipeline dialog" in row for row in rows)
    assert any("[OK]" in row for row in rows)
    assert created.dismiss()
    queue.drain()
    clock.advance(50)
    closed = pipeline.render_frame()
    assert closed is not None and closed.commit_succeeded
    assert pipeline.overlay_count == 0
    assert tree.unmount(created.identifier) is created
    assert tree.dispose(created)
