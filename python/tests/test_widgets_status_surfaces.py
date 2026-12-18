"""StatusBar and NotificationCenter conformance tests (AVUI-WID-027)."""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.commands import CommandContext, CommandRegistry, CommandStatus
from avui.core import Lifecycle, Point, Rect, Size
from avui.data import (
    BindingContext,
    BindingDeclaration,
    BindingEngine,
    ModelRegistry,
    PollResult,
    Provider,
    ProviderConfig,
    ProviderManager,
    TransformRegistry,
    WidgetBindingRegistry,
    make_property_adapter,
)
from avui.events import EventRouter, PointerPolicy
from avui.focus import FocusManager, ScopeConfig
from avui.layout import LayoutEngine, LayoutEngineConfig
from avui.render import Canvas, FramePipeline, Painter
from avui.runtime import (
    Application,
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
    PresentationState,
    PropertyAssignStatus,
    PropertyError,
    WidgetConfig,
    WidgetRegistry,
    WidgetTree,
    WidgetTreeConfig,
)
from avui.widgets import (
    BASELINE_WIDGET_NAMES,
    STATUS_SURFACE_WIDGET_NAMES,
    Button,
    Dialog,
    NotificationCenter,
    NotificationPostStatus,
    NotificationRequest,
    NotificationSeverity,
    Stack,
    StatusBar,
    register_baseline_widgets,
    register_status_surface_widgets,
    status_surface_widget_registrations,
)


class _ManualStatusProvider(Provider):
    def __init__(self, config: ProviderConfig, values: Sequence[object]) -> None:
        super().__init__(config)
        self._values = list(values)

    def poll(self) -> PollResult:
        return PollResult.good(self._values.pop(0))


class Harness:
    def __init__(self) -> None:
        self.queue = RuntimeQueue()
        self.clock = VirtualClock()
        self.scheduler = Scheduler(self.clock, self.queue)
        sequence = 0

        def next_sequence() -> int:
            nonlocal sequence
            sequence += 1
            return sequence

        self.emitter = EventEmitter(next_sequence, self.clock, "notification-test")
        self.commands = CommandRegistry(self.emitter)
        self.focus = FocusManager(self.emitter)
        self.router = EventRouter(self.emitter, self.commands)
        self.router.set_focus_manager(self.focus)
        self.events: list[Event] = []
        self.diagnostics: list[str] = []
        self.tree = WidgetTree(
            WidgetTreeConfig(
                self.queue,
                scheduler=self.scheduler,
                command_registry=self.commands,
                focus_manager=self.focus,
                router=self.router,
                event_sink=self.events.append,
                diagnostic_sink=self.diagnostics.append,
            )
        )
        self.root = Stack(WidgetConfig("root"))
        self.invoker = Button(WidgetConfig("invoker"))
        self.invoker.set_text("Invoker")
        self.center = NotificationCenter(WidgetConfig("notices"))
        self.root.add_child(self.invoker)
        self.root.add_child(self.center)
        self.tree.mount_root(self.root)
        self.drain()
        self.focus.push_scope(ScopeConfig("main", self.root, self.invoker), "test")
        assert self.focus.request_focus(self.invoker, "test")

    def drain(self) -> None:
        for _ in range(8):
            self.queue.drain()
        for root in self.tree.roots:
            root.measure(Size(60, 12))
            root.arrange(Rect(Point(), Size(60, 12)))

    def paint_rows(self) -> tuple[str, ...]:
        canvas = Canvas(Size(60, 12))
        painter = Painter(canvas, canvas.bounds)
        for root in self.tree.roots:
            root.paint(painter)
        return tuple(
            "".join(canvas.cell(Point(x, y)).grapheme for x in range(canvas.size.width))
            for y in range(canvas.size.height)
        )


def test_status_notification_shutdown_exhausts_all_owned_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queue = RuntimeQueue()
    clock = VirtualClock()
    scheduler = Scheduler(clock, queue)
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "status-hostile")
    commands = CommandRegistry(emitter)
    router = EventRouter(emitter, commands)
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            command_registry=commands,
            router=router,
        )
    )
    status = StatusBar(WidgetConfig("status"))
    center = NotificationCenter(WidgetConfig("notices"))
    center.set_duration(10)
    tree.mount_root(status)
    tree.mount_root(center)
    queue.drain()
    assert center.post(NotificationRequest("first")).status is NotificationPostStatus.VISIBLE
    assert center.post(NotificationRequest("second")).status is NotificationPostStatus.VISIBLE
    for _pass in range(4):
        queue.drain()

    cards = tuple(center._cards)
    card_handlers = tuple(card._handler for card in cards)
    timers = tuple(entry.timer for entry in center._active)
    center_handlers = tuple(center._command_handlers)
    status_handlers = tuple(status._command_handlers)
    assert cards and all(card_handlers) and all(timers)
    assert center_handlers and status_handlers
    cancel = scheduler.cancel
    remove_command = commands.remove_handler
    remove_router = router.remove_handler
    calls: list[str] = []

    def hostile_cancel(identifier: int) -> bool:
        calls.append(f"timer:{identifier}")
        cancel(identifier)
        raise RuntimeError(f"timer {identifier} cleanup failed")

    def hostile_command(identifier: int) -> bool:
        calls.append(f"command:{identifier}")
        remove_command(identifier)
        raise ValueError(f"command {identifier} cleanup failed")

    def hostile_router(identifier: int) -> bool:
        calls.append(f"router:{identifier}")
        remove_router(identifier)
        raise LookupError(f"router {identifier} cleanup failed")

    monkeypatch.setattr(scheduler, "cancel", hostile_cancel)
    monkeypatch.setattr(commands, "remove_handler", hostile_command)
    monkeypatch.setattr(router, "remove_handler", hostile_router)
    with pytest.raises(BaseExceptionGroup, match="widget shutdown cleanup failed"):
        tree.shutdown_unmount_all()

    assert calls == [
        *(f"router:{identifier}" for identifier in card_handlers),
        *(f"timer:{identifier}" for identifier in timers),
        *(f"command:{identifier}" for identifier in center_handlers),
        *(f"command:{identifier}" for identifier in status_handlers),
    ]
    assert scheduler._timers == {}
    assert commands._handlers == []
    assert router._handlers == []
    for card in cards:
        assert card._handler == 0
        assert card._router is None
        assert card.lifecycle is Lifecycle.DISPOSED
    assert all(entry.timer == 0 for entry in center._active)
    assert center._command_handlers == []
    assert center._cards == []
    assert center._layer is None
    assert center._scheduler is None
    assert center._commands is None
    assert center._tree_service is None
    assert not center._rebuild_pending
    assert not center._history_present_pending
    assert not center._history_open
    assert status._command_handlers == []
    assert status._commands is None
    assert status._providers is None
    assert status._bindings is None
    assert status._tree_service is None
    assert center.lifecycle is Lifecycle.DISPOSED
    assert status.lifecycle is Lifecycle.DISPOSED
    assert tree.roots == ()


def test_status_fields_normalize_atomically_present_and_render() -> None:
    status = StatusBar(WidgetConfig("status"))
    assert status.set_fields(
        [
            {"id": "mode", "text": "cached", "state": "stale"},
            {
                "id": "jobs",
                "text": "Running",
                "state": "degraded",
                "detail": "partial",
                "width": "flex",
                "align": "center",
            },
            {
                "id": "health",
                "text": "ignored",
                "state": "error",
                "detail": "last value",
                "width": 20,
                "align": "right",
            },
        ]
    )
    before = status.fields
    with pytest.raises(PropertyError, match="unique non-empty ID"):
        status.set_fields([{"id": "same"}, {"id": "same"}])
    assert status.fields == before
    assert [field.id for field in status.field_specs] == ["mode", "jobs", "health"]
    inspection = status.inspect()
    displays = [field["display"] for field in inspection["status_bar"]["fields"]]
    assert displays == [
        "(stale) cached",
        "(degraded) Running partial",
        "(error) last value",
    ]
    assert status.measure(Size(60, 2)) == Size(60, 1)
    status.arrange(Rect(Point(), Size(60, 1)))
    canvas = Canvas(Size(60, 1))
    status.paint(Painter(canvas, canvas.bounds))
    rendered = "".join(canvas.cell(Point(x, 0)).grapheme for x in range(60))
    assert "(stale) cached" in rendered
    assert "(degraded) Running part…" in rendered
    assert rendered.endswith("(error) last value")
    assert not status.focusable
    assert status.set_field_text("mode", "fresh cache")
    assert status.set_field_presentation("mode", PresentationState.NORMAL)
    assert status.field_specs[0].text == "fresh cache"


def test_status_refresh_traverses_binding_graph_to_provider() -> None:
    clock = VirtualClock()
    application = Application("status-refresh", clock)
    providers = ProviderManager(application)
    provider = _ManualStatusProvider(
        ProviderConfig("status-feed", run_on_start=False),
        [[{"id": "state", "text": "ready"}]],
    )
    providers.add(provider)
    models = ModelRegistry(application)
    widgets = WidgetBindingRegistry()
    status = StatusBar(WidgetConfig("status"))
    widgets.register_widget(status.identifier, status)
    fields = status.properties.find("fields")
    assert fields is not None
    widgets.expose(status.identifier, "fields", make_property_adapter(fields))
    bindings = BindingEngine(
        application,
        BindingContext(providers, models, widgets),
        TransformRegistry.with_builtins(),
    )
    bindings.add(
        BindingDeclaration(
            "status-source",
            "provider:status-feed",
            "widget:status.fields",
            type="array",
        )
    )
    emitter = EventEmitter(application.next_sequence, clock, "status-widget")
    commands = CommandRegistry(emitter)
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            scheduler=application.scheduler,
            command_registry=commands,
            binding_engine=bindings,
            provider_manager=providers,
        )
    )
    tree.mount_root(status)
    application.drain(4096)
    result = commands.invoke("status.refresh", context=CommandContext(target=status))
    assert result.status is CommandStatus.COMPLETED
    assert result.value == {
        "accepted": 1,
        "skipped": 0,
        "failed": 0,
        "providers": [
            {
                "id": "status-feed",
                "status": "accepted",
                "message": "provider 'status-feed' refreshed",
            }
        ],
    }
    application.drain(4096)
    assert provider.counters.polls == 1
    assert status.field_specs[0].text == "ready"


def test_notification_overlay_is_bounded_focus_neutral_and_expires() -> None:
    harness = Harness()
    harness.center.set_max_visible(2)
    harness.center.set_duration(1)
    focused = harness.focus.focused
    base_frame = harness.root.frame_rect
    first = harness.center.post(
        NotificationRequest("indexed", NotificationSeverity.SUCCESS)
    )
    second = harness.center.post(
        NotificationRequest(
            "needs attention", NotificationSeverity.WARNING, assertive=True
        )
    )
    third = harness.center.post(NotificationRequest("overflow"))
    assert [first.status, second.status, third.status] == [
        NotificationPostStatus.VISIBLE,
        NotificationPostStatus.VISIBLE,
        NotificationPostStatus.OVERFLOWED,
    ]
    harness.drain()
    layer = harness.tree.find(harness.center.overlay_root_id)
    assert layer is not None and layer.pointer_policy is PointerPolicy.CHILDREN_ONLY
    layer_cards = tuple(layer.children)
    assert len(layer.children) == 3
    assert harness.center.active_count == 2 and harness.center.overflow_count == 1
    assert harness.center.history_count == 3
    assert harness.focus.focused is focused and harness.root.frame_rect == base_frame
    assert any("+1 more" in row for row in harness.paint_rows())
    cards = [child.inspect() for child in layer.children]
    assert cards[0]["accessibility"]["role"] == "status"
    assert cards[1]["accessibility"]["role"] == "alert"
    posted = [event for event in harness.events if event.type == "notification.posted"]
    assert len(posted) == 3

    harness.clock.advance(1_000)
    assert harness.scheduler.run_due() == 2
    harness.drain()
    assert harness.center.active_count == 0
    assert harness.focus.focused is focused and harness.root.frame_rect == base_frame
    expired = [
        event for event in harness.events if event.type == "notification.expired"
    ]
    assert len(expired) == 2
    assert harness.center.dismiss_all() == 0
    harness.drain()
    assert harness.tree.find(harness.center.overlay_root_id) is None
    assert layer.lifecycle is Lifecycle.DISPOSED
    assert all(card.lifecycle is Lifecycle.DISPOSED for card in layer_cards)


def test_notification_policy_commands_history_dialog_and_restoration() -> None:
    harness = Harness()
    harness.center.set_duration(0)
    harness.center.set_muted_severities(["warning", "warning"])
    muted = harness.center.post(
        NotificationRequest("quiet", NotificationSeverity.WARNING)
    )
    assert muted.status is NotificationPostStatus.MUTED
    rejected = harness.center.post(
        NotificationRequest(
            "choose now",
            NotificationSeverity.CRITICAL,
            requires_decision=True,
        )
    )
    assert rejected.status is NotificationPostStatus.REQUIRES_DIALOG
    assert any("use Dialog" in message for message in harness.diagnostics)
    visible = harness.center.post(NotificationRequest("persistent"))
    harness.drain()
    dismiss = harness.commands.invoke(
        "notifications.dismiss",
        {"id": visible.id},
        CommandContext(target=harness.center),
    )
    assert dismiss.status is CommandStatus.COMPLETED
    acknowledged = [
        event for event in harness.events if event.type == "notification.acknowledged"
    ]
    assert len(acknowledged) == 1

    invoker = harness.focus.focused
    opened = harness.commands.invoke(
        "notifications.open_history",
        context=CommandContext(target=harness.center),
    )
    assert opened.status is CommandStatus.COMPLETED
    harness.drain()
    history = harness.tree.find(harness.center.history_dialog_id)
    assert isinstance(history, Dialog) and history.is_open
    history_visual = harness.tree.find(history.overlay_root_id)
    assert history_visual is not None
    assert "persistent [acknowledged]" in history.body
    assert harness.focus.focused is not invoker
    assert history.cancel()
    harness.drain()
    assert harness.tree.find(harness.center.history_dialog_id) is None
    assert history.lifecycle is Lifecycle.DISPOSED
    assert history_visual.lifecycle is Lifecycle.DISPOSED
    assert harness.focus.focused is invoker
    inspection = harness.center.inspect()["notification_center"]
    assert inspection["muted_count"] == 1
    assert inspection["decision_rejections"] == 1
    assert inspection["focus_stealing"] is False
    assert inspection["layout_resizing"] is False


def test_notification_queue_rejection_rolls_back_visible_delivery() -> None:
    harness = Harness()
    for index in range(lane_capacity(Lane.INTERNAL)):
        assert harness.queue.post(Message(Lane.INTERNAL, lambda: None)) in {
            PostResult.ACCEPTED,
            PostResult.COALESCED,
        }, index
    result = harness.center.post(NotificationRequest("cannot queue"))
    assert result.status is NotificationPostStatus.UNAVAILABLE
    assert harness.center.active_count == 0
    assert harness.center.history_count == 0
    assert harness.center.inspect()["notification_center"]["delivery_rejections"] == 1


def test_status_surface_factories_config_and_binding_are_staged() -> None:
    assert STATUS_SURFACE_WIDGET_NAMES == ("notification-center", "status-bar")
    registrations = status_surface_widget_registrations()
    assert [registration.name for registration in registrations] == list(
        STATUS_SURFACE_WIDGET_NAMES
    )
    assert all(
        not registration.focusable and not registration.child_container
        for registration in registrations
    )
    registry = WidgetRegistry()
    assert register_status_surface_widgets(registry).ok
    center = registry.create("notification-center", WidgetConfig("factory-center"))
    status = registry.create("status-bar", WidgetConfig("factory-status"))
    assert isinstance(center, NotificationCenter) and isinstance(status, StatusBar)
    center.properties.assign_config("duration", 0)
    center.properties.assign_config("max_visible", 4)
    status.properties.assign_config("fields", [{"id": "mode", "text": "idle"}])
    assert center.duration == 0.0 and center.max_visible == 4
    assert status.field_specs[0].text == "idle"
    assert not register_status_surface_widgets(registry).ok

    fields = status.properties.find("fields")
    assert fields is not None and fields.config_eligible
    adapter = make_property_adapter(fields)
    endpoints = WidgetBindingRegistry()
    endpoints.register_widget(status.identifier, status)
    endpoints.expose(status.identifier, "fields", adapter)
    resolved = endpoints.property(status.identifier, "fields")
    assert resolved is not None and resolved.type == "array"
    assert (
        resolved.assign([{"id": "mode", "text": "bound"}])
        is PropertyAssignStatus.CHANGED
    )
    assert status.field_specs[0].text == "bound"

    baseline = WidgetRegistry()
    assert register_baseline_widgets(baseline).ok
    assert baseline.names == BASELINE_WIDGET_NAMES
    assert all(name not in baseline.names for name in STATUS_SURFACE_WIDGET_NAMES)


def test_notification_factory_renders_through_real_headless_pipeline() -> None:
    registry = WidgetRegistry()
    assert register_status_surface_widgets(registry).ok
    created = registry.create("notification-center", WidgetConfig("pipeline-center"))
    assert isinstance(created, NotificationCenter)
    created.set_duration(0)
    root = Stack(WidgetConfig("pipeline-root"))
    root.add_child(created)

    size = Size(42, 8)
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

    emitter = EventEmitter(next_sequence, clock, "notification-pipeline")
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
    tree.mount_root(root)
    queue.drain()
    posted = created.post(
        NotificationRequest("Rendered notification", NotificationSeverity.SUCCESS)
    )
    assert posted.status is NotificationPostStatus.VISIBLE
    queue.drain()
    frame = pipeline.render_frame()
    assert frame is not None and frame.commit_succeeded
    assert pipeline.overlay_count == 1
    rows = tuple(
        "".join(
            backend.committed_canvas.cell(Point(x, y)).grapheme
            for x in range(size.width)
        )
        for y in range(size.height)
    )
    assert any("+ Rendered notification" in row for row in rows)
    assert created.dismiss_all() == 1
    queue.drain()
    clock.advance(50)
    closed = pipeline.render_frame()
    assert closed is not None and closed.commit_succeeded
    assert pipeline.overlay_count == 0
