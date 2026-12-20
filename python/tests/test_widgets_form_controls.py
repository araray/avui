"""Checkbox, RadioGroup, and Toggle conformance (AVUI-WID-023)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandRegistry,
    CommandResult,
    CommandStatus,
    HandlerTier,
)
from avui.core import Availability, Enablement, Lifecycle, Point, Rect, Size
from avui.data import WidgetBindingRegistry, make_property_adapter
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.layout import LayoutEngine, LayoutEngineConfig, Length
from avui.render import Canvas, FramePipeline, Painter
from avui.runtime import Event, EventEmitter, RuntimeQueue, VirtualClock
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
    FORM_CONTROL_WIDGET_NAMES,
    MAX_FORM_LABEL_BYTES,
    MAX_RADIO_OPTIONS,
    MAX_RADIO_VALUE_BYTES,
    Checkbox,
    RadioGroup,
    RadioOption,
    Stack,
    Toggle,
    baseline_widget_registrations,
    form_control_widget_registrations,
    register_baseline_widgets,
    register_form_control_widgets,
)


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
    control: Widget
    tree: WidgetTree
    queue: RuntimeQueue
    emitter: EventEmitter
    commands: CommandRegistry
    focus: FocusManager
    router: EventRouter
    widget_events: list[Event]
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


def mounted(control: Widget, size: Size) -> Harness:
    clock = VirtualClock()
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "form-test")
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
    tree.mount_root(control)
    control.measure(size)
    control.arrange(Rect.from_xywh(0, 0, size.width, size.height))
    focus.push_scope(ScopeConfig("main", control))
    queue.drain()
    assert focus.request_focus(control, "test") or focus.focused is control
    return Harness(
        control,
        tree,
        queue,
        emitter,
        commands,
        focus,
        router,
        widget_events,
        diagnostics,
    )


def test_shutdown_exhausts_boolean_and_radio_handler_cleanup_after_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checkbox = Checkbox(WidgetConfig("checkbox"))
    runtime = mounted(checkbox, Size(16, 1))
    radio = RadioGroup(WidgetConfig("radio"))
    radio.set_options((RadioOption("a", "Alpha"), RadioOption("b", "Beta")))
    runtime.tree.mount_root(radio)
    radio.measure(Size(16, 2))
    radio.arrange(Rect.from_xywh(0, 1, 16, 2))
    runtime.queue.drain()
    radio._pointer_option = 1

    checkbox_handler = checkbox._command_handler
    radio_handler = radio._command_handler
    radio_router_handlers = tuple(radio._router_handlers)
    assert checkbox_handler and radio_handler and radio_router_handlers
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
        *(f"router:{identifier}" for identifier in radio_router_handlers),
        f"command:{radio_handler}",
        f"command:{checkbox_handler}",
    ]
    assert runtime.commands._handlers == []
    assert runtime.router._handlers == []
    assert checkbox._command_handler == 0
    assert checkbox._commands is None
    assert radio._router_handlers == []
    assert radio._command_handler == 0
    assert radio._commands is None
    assert radio._router is None
    assert radio._pointer_option is None
    assert checkbox.lifecycle is Lifecycle.DISPOSED
    assert radio.lifecycle is Lifecycle.DISPOSED
    assert runtime.tree.roots == ()


def test_boolean_controls_render_semantics_and_persistence_without_color() -> None:
    checkbox = Checkbox(WidgetConfig("terms"))
    checkbox.set_label("Accept terms")
    assert paint_rows(checkbox, Size(20, 1)) == ("[ ] Accept terms    ",)

    checkbox.set_checked(True)
    checkbox.set_invalid(True)
    assert checkbox.pseudo_state("checked")
    assert checkbox.pseudo_state("invalid")
    assert paint_rows(checkbox, Size(20, 1)) == ("![x] Accept terms   ",)

    checkbox.set_disabled(True)
    assert checkbox.enablement is Enablement.DISABLED
    assert paint_rows(checkbox, Size(20, 1)) == ("!-[x] Accept terms  ",)
    inspected = checkbox.inspect()
    assert inspected["accessibility"] == {
        "role": "checkbox",
        "name": "Accept terms",
        "checked": True,
        "invalid": True,
        "enabled": False,
    }
    assert checkbox.checked_property.serializable
    assert tuple(field.key for field in checkbox.persistence_fields) == ("checked",)
    assert checkbox.capture_persistence_field("checked") is True
    checkbox.restore_persistence_field("checked", False)
    assert not checkbox.checked
    assert checkbox.style_parts == ("box", "indicator", "label")

    toggle = Toggle(WidgetConfig("power"))
    toggle.set_label("Power")
    toggle.set_checked(True)
    assert paint_rows(toggle, Size(14, 1)) == ("<ON> Power    ",)
    assert toggle.inspect()["accessibility"]["role"] == "switch"
    assert toggle.style_role == "switch"
    assert toggle.type_name == "Toggle"


def test_boolean_properties_are_strict_bounded_and_configurable() -> None:
    checkbox = Checkbox(WidgetConfig("choice"))
    assert checkbox.properties.property_names == (
        "checked",
        "command",
        "disabled",
        "invalid",
        "label",
    )
    checkbox.properties.assign_config("checked", True)
    checkbox.properties.assign_config("label", "Choice")
    checkbox.properties.assign_config("command", "command:app.choose")
    checkbox.properties.assign_config("invalid", True)
    checkbox.properties.assign_config("disabled", True)
    assert checkbox.checked and checkbox.label == "Choice"
    assert checkbox.command == "app.choose"
    assert checkbox.invalid and checkbox.disabled

    with pytest.raises(PropertyError, match="64 KiB"):
        checkbox.set_label("é" * (MAX_FORM_LABEL_BYTES // 2 + 1))
    with pytest.raises(PropertyError, match="form activation"):
        checkbox.set_command("form.toggle")
    with pytest.raises(PropertyError, match="form activation"):
        checkbox.set_command("form.select_option")
    with pytest.raises(PropertyError, match="semantic command"):
        checkbox.set_command("Not a command")
    with pytest.raises(PropertyError, match="expected bool"):
        checkbox.properties.assign_config("checked", 1)


def test_vt_space_activates_a_control_but_paste_does_not() -> None:
    checkbox = Checkbox(WidgetConfig("choice"))
    harness = mounted(checkbox, Size(16, 1))
    harness.router.dispatch_input(harness.emitter.emit("input.text", {"text": " "}))
    assert checkbox.checked
    harness.router.dispatch_input(harness.emitter.emit("input.paste", {"text": " "}))
    assert checkbox.checked
    harness.router.dispatch_input(harness.key("Space"))
    assert not checkbox.checked


def test_boolean_activation_commits_only_after_bound_dispatch_accepts() -> None:
    checkbox = Checkbox(WidgetConfig("choice"))
    checkbox.set_label("Choice")
    checkbox.set_command("app.checked")
    harness = mounted(checkbox, Size(16, 1))
    assert harness.commands.register_command(
        "app.checked",
        "Checked",
        (ArgField("checked", ArgKind.BOOLEAN, required=True),),
    )
    accept = False
    calls: list[tuple[bool, str]] = []

    def checked(context: CommandContext) -> CommandResult:
        calls.append((context.args["checked"], context.trace_id))
        return CommandResult.completed() if accept else CommandResult.failed("rejected")

    harness.commands.add_handler(
        "app.checked", HandlerTier.APPLICATION, "", None, checked
    )

    harness.router.dispatch_input(harness.key("Space"))
    assert not checkbox.checked
    assert len(calls) == 1
    assert harness.diagnostics == [
        "checkbox 'choice' retained its prior value: rejected"
    ]
    assert harness.widget_events == []

    accept = True
    harness.router.dispatch_input(harness.key("Space"))
    assert checkbox.checked
    assert len(calls) == 2
    assert len(harness.widget_events) == 1
    event = harness.widget_events[0]
    assert event.type == "form.value_changed"
    assert event.payload["control"] == "checkbox"
    assert event.payload["previous"] is False
    assert event.payload["value"] is True
    assert event.payload["correlation"] == calls[-1][1]

    harness.router.dispatch_input(harness.key("Space", repeat=True))
    assert checkbox.checked and len(calls) == 2

    harness.router.dispatch_input(harness.mouse("input.mouse.pressed", 2, 0))
    harness.router.dispatch_input(harness.mouse("input.mouse.released", 2, 0))
    assert not checkbox.checked
    assert len(calls) == 3
    assert len(harness.widget_events) == 2


def test_boolean_pending_dispatch_commits_and_disabled_states_reject() -> None:
    toggle = Toggle(WidgetConfig("power"))
    toggle.set_command("app.power")
    harness = mounted(toggle, Size(12, 1))
    assert harness.commands.register_command(
        "app.power",
        "Power",
        (ArgField("checked", ArgKind.BOOLEAN, required=True),),
    )
    harness.commands.add_handler(
        "app.power",
        HandlerTier.APPLICATION,
        "",
        None,
        lambda _context: CommandResult.pending(),
    )

    result = toggle.activate("power-trace")
    assert result.status is CommandStatus.COMPLETED
    assert result.value == {
        "value": True,
        "async": True,
        "correlation": "power-trace",
    }
    assert toggle.checked
    assert harness.commands.pending_count == 1

    toggle.set_disabled(True)
    rejected = toggle.activate()
    assert rejected.status is CommandStatus.FAILED
    assert "disabled" in rejected.error
    assert toggle.checked

    toggle.set_disabled(False)
    toggle.set_availability(Availability.UNAVAILABLE)
    rejected = toggle.activate()
    assert rejected.status is CommandStatus.FAILED
    assert "not available" in rejected.error
    assert toggle.checked


def test_boolean_runtime_handler_detaches_on_unmount_and_dispose() -> None:
    checkbox = Checkbox(WidgetConfig("lifecycle"))
    harness = mounted(checkbox, Size(10, 1))
    assert checkbox.activate().status is CommandStatus.COMPLETED
    assert checkbox.checked

    assert harness.tree.unmount("lifecycle") is checkbox
    harness.queue.drain()
    result = checkbox.activate()
    assert result.status is CommandStatus.FAILED
    assert "mounted command registry" in result.error
    assert harness.tree.dispose(checkbox)
    assert not harness.tree.dispose(checkbox)


def test_radio_groups_own_independent_bounded_selection_models() -> None:
    options = (
        RadioOption("a", "Alpha"),
        RadioOption("b", "Beta"),
    )
    first = RadioGroup(WidgetConfig("first"))
    second = RadioGroup(WidgetConfig("second"))
    first.set_options(options)
    second.set_options(options)
    first.set_value("a")
    second.set_value("b")

    assert first.selection_model is not second.selection_model
    assert first.selection_model.value == "a"
    assert second.selection_model.value == "b"
    first.set_value("b")
    assert first.selection_model.cursor == 1
    assert second.value == "b"
    assert second.selection_model.cursor == 1

    with pytest.raises(PropertyError, match="duplicate value"):
        first.set_options((RadioOption("dup", "One"), RadioOption("dup", "Two")))
    assert first.radio_options == options

    oversized = tuple(
        RadioOption(f"v{index}", "Value") for index in range(MAX_RADIO_OPTIONS + 1)
    )
    with pytest.raises(PropertyError, match="1024-option"):
        first.set_options(oversized)
    assert first.value_property.serializable
    assert tuple(field.key for field in first.persistence_fields) == ("value",)


@pytest.mark.parametrize(
    ("options", "diagnostic"),
    [
        ({"value": "a", "label": "A"}, "expected list"),
        (["not-object"], "expected an object"),
        ([{"value": "a", "label": "A", 1: True}], "member names"),
        ([{"value": "a", "label": "A", "extra": True}], "unknown member"),
        ([{"value": 1, "label": "A"}], "must be strings"),
        ([{"value": "", "label": "A"}], "1..128 bytes"),
        ([{"value": "a", "label": "A", "disabled": 1}], "boolean"),
    ],
)
def test_radio_options_config_rejects_noncanonical_values_atomically(
    options: Any, diagnostic: str
) -> None:
    radio = RadioGroup(WidgetConfig("strict"))
    radio.set_options((RadioOption("kept", "Kept"),))
    with pytest.raises(PropertyError, match=diagnostic):
        radio.properties.assign_config("options", options)
    assert radio.radio_options == (RadioOption("kept", "Kept"),)


def test_radio_value_and_option_bounds_are_utf8_byte_exact() -> None:
    radio = RadioGroup(WidgetConfig("bounded"))
    valid_value = "é" * (MAX_RADIO_VALUE_BYTES // 2)
    radio.set_options((RadioOption(valid_value, "Valid"),))
    radio.set_value(valid_value)
    assert radio.value == valid_value

    with pytest.raises(PropertyError, match="1..128 bytes"):
        radio.set_options((RadioOption(valid_value + "é", "Too long"),))
    with pytest.raises(PropertyError, match="64 KiB"):
        radio.set_options(
            (
                RadioOption(
                    "large-label",
                    "é" * (MAX_FORM_LABEL_BYTES // 2 + 1),
                ),
            )
        )
    with pytest.raises(PropertyError, match="not a declared option"):
        radio.set_value("unknown")


def test_radio_option_replacement_retains_or_clears_value_atomically() -> None:
    radio = RadioGroup(WidgetConfig("replace"))
    radio.set_options((RadioOption("a", "Alpha"), RadioOption("b", "Beta")))
    radio.set_value("b")
    radio.set_options((RadioOption("b", "Renamed"), RadioOption("c", "Gamma")))
    assert radio.value == "b"
    assert radio.selection_model.cursor == 0

    radio.set_options((RadioOption("c", "Gamma"),))
    assert radio.value == ""
    assert radio.selection_model.value == ""
    assert radio.selection_model.cursor == 0
    assert not radio.pseudo_state("checked")


def test_radio_keyboard_pointer_and_rollback_share_one_selection() -> None:
    radio = RadioGroup(WidgetConfig("mode"))
    radio.set_label("Mode")
    radio.set_options(
        (
            RadioOption("a", "Alpha"),
            RadioOption("b", "Beta"),
            RadioOption("c", "Unavailable", True),
        )
    )
    radio.set_value("a")
    radio.set_command("app.choose")
    harness = mounted(radio, Size(24, 4))
    assert harness.commands.register_command(
        "app.choose",
        "Choose",
        (ArgField("value", ArgKind.STRING, required=True),),
    )
    accept = False
    requested: list[str] = []

    def choose(context: CommandContext) -> CommandResult:
        requested.append(context.args["value"])
        return CommandResult.completed() if accept else CommandResult.failed("not now")

    harness.commands.add_handler(
        "app.choose", HandlerTier.APPLICATION, "", None, choose
    )

    assert radio.selection_model.cursor == 0
    harness.router.dispatch_input(harness.key("Down"))
    assert radio.selection_model.cursor == 1
    assert radio.value == "a"

    harness.router.dispatch_input(harness.key("Space"))
    assert radio.value == "a"
    assert requested == ["b"]
    assert harness.diagnostics == [
        "radio-group 'mode' retained its prior value: not now"
    ]

    accept = True
    harness.router.dispatch_input(harness.key("Space"))
    assert radio.value == "b"
    assert radio.pseudo_state("checked")
    assert len(harness.widget_events) == 1
    assert harness.widget_events[0].payload["option_index"] == 1

    harness.router.dispatch_input(harness.key("Down"))
    assert radio.selection_model.cursor == 1
    harness.router.dispatch_input(harness.key("Up"))
    assert radio.selection_model.cursor == 0

    harness.router.dispatch_input(harness.mouse("input.mouse.pressed", 2, 1))
    harness.router.dispatch_input(harness.mouse("input.mouse.released", 2, 1))
    assert radio.value == "a"
    assert len(harness.widget_events) == 2

    inspected = radio.inspect()
    assert inspected["accessibility"]["role"] == "radiogroup"
    children = inspected["accessibility"]["children"]
    assert len(children) == 3
    assert children[0]["checked"] is True
    assert children[2]["disabled"] is True
    assert paint_rows(radio, Size(24, 4)) == (
        "Mode                    ",
        " >(*) Alpha             ",
        "  ( ) Beta              ",
        "- ( ) Unavailable       ",
    )

    radio.set_invalid(True)
    radio.set_disabled(True)
    assert paint_rows(radio, Size(24, 4))[1] == "!- (*) Alpha            "
    assert radio.inspect()["accessibility"]["children"][0]["disabled"] is True


def test_radio_empty_disabled_and_lifecycle_failures_preserve_value() -> None:
    radio = RadioGroup(WidgetConfig("empty"))
    harness = mounted(radio, Size(16, 1))
    assert paint_rows(radio, Size(16, 1)) == ("(no options)    ",)
    result = radio.activate()
    assert result.status is CommandStatus.FAILED
    assert "no enabled option" in result.error
    assert radio.value == ""

    radio.set_options((RadioOption("a", "Alpha"),))
    radio.set_disabled(True)
    result = radio.activate()
    assert result.status is CommandStatus.FAILED
    assert "disabled" in result.error

    assert harness.tree.unmount("empty") is radio
    harness.queue.drain()
    assert radio.activate().status is CommandStatus.FAILED
    assert harness.tree.dispose(radio)


def test_staged_form_controls_register_with_real_factories_and_schemas() -> None:
    assert FORM_CONTROL_WIDGET_NAMES == ("checkbox", "radio-group", "toggle")
    form_registrations = form_control_widget_registrations()
    assert tuple(item.name for item in form_registrations) == (
        "checkbox",
        "radio-group",
        "toggle",
    )
    assert all(
        item.focusable
        and not item.child_container
        and item.origin == "core"
        and item.state_version == 1
        and item.config_schema_document is not None
        for item in form_registrations
    )

    registry = WidgetRegistry()
    assert register_form_control_widgets(registry).ok
    assert registry.names == FORM_CONTROL_WIDGET_NAMES
    assert isinstance(registry.create("checkbox", WidgetConfig("c")), Checkbox)
    assert isinstance(registry.create("radio-group", WidgetConfig("r")), RadioGroup)
    assert isinstance(registry.create("toggle", WidgetConfig("t")), Toggle)

    baseline = WidgetRegistry()
    assert register_baseline_widgets(baseline).ok
    assert baseline.names == BASELINE_WIDGET_NAMES
    assert (
        tuple(item.name for item in baseline_widget_registrations())
        == BASELINE_WIDGET_NAMES
    )


def test_all_form_control_factories_reach_one_real_pipeline_frame() -> None:
    registry = WidgetRegistry()
    assert register_form_control_widgets(registry).ok
    checkbox = registry.create("checkbox", WidgetConfig("checkbox"))
    radio = registry.create("radio-group", WidgetConfig("radio"))
    toggle = registry.create("toggle", WidgetConfig("toggle"))
    assert isinstance(checkbox, Checkbox)
    assert isinstance(radio, RadioGroup)
    assert isinstance(toggle, Toggle)

    checkbox.set_label("Accept")
    checkbox.set_checked(True)
    radio.set_options((RadioOption("a", "Alpha"), RadioOption("b", "Beta")))
    radio.set_value("b")
    toggle.set_label("Power")
    toggle.set_checked(True)

    root = Stack(WidgetConfig("root"))
    root.add_child(checkbox)
    root.add_child(radio)
    root.add_child(toggle)
    root.set_track(0, Length.cells(1))
    root.set_track(1, Length.cells(2))
    root.set_track(2, Length.cells(1))

    size = Size(20, 4)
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
    tree.mount_root(root)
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
        "[x] Accept          ",
        "  ( ) Alpha         ",
        "  (*) Beta          ",
        "<ON> Power          ",
    )
    assert pipeline.render_frame() is None


def test_form_registration_preflights_conflicts_atomically() -> None:
    form = WidgetRegistry()
    existing = form_control_widget_registrations()[0]
    assert form.add(existing).ok
    refused = register_form_control_widgets(form)
    assert not refused.ok and "checkbox" in refused.diagnostic
    assert form.names == ("checkbox",)


@pytest.mark.parametrize(
    ("control", "property_name", "assigned", "expected_type"),
    [
        (Checkbox(WidgetConfig("bound-checkbox")), "checked", True, "bool"),
        (Toggle(WidgetConfig("bound-toggle")), "checked", True, "bool"),
        (
            RadioGroup(WidgetConfig("bound-radio")),
            "value",
            "b",
            "string",
        ),
    ],
)
def test_form_values_use_the_live_widget_binding_adapter(
    control: Widget,
    property_name: str,
    assigned: Any,
    expected_type: str,
) -> None:
    if isinstance(control, RadioGroup):
        control.set_options((RadioOption("a", "Alpha"), RadioOption("b", "Beta")))
    property = control.properties.find(property_name)
    assert property is not None
    adapter = make_property_adapter(property)
    widgets = WidgetBindingRegistry()
    widgets.register_widget(control.identifier, control)
    widgets.expose(control.identifier, property_name, adapter)
    resolved = widgets.property(control.identifier, property_name)
    assert resolved is not None and resolved.type == expected_type
    notifications = 0

    def changed() -> None:
        nonlocal notifications
        notifications += 1

    assert resolved.observe is not None
    assert resolved.unobserve is not None
    observer = resolved.observe(changed)
    assert resolved.assign(assigned) is PropertyAssignStatus.CHANGED
    assert resolved.current() == assigned
    assert notifications == 1
    assert resolved.unobserve(observer)


def test_form_command_aliases_dispatch_before_state_commit() -> None:
    checkbox = Checkbox(WidgetConfig("alias"))
    checkbox.set_command("choice/accept")
    harness = mounted(checkbox, Size(12, 1))
    assert harness.commands.register_command(
        "app.accept",
        "Accept",
        (ArgField("checked", ArgKind.BOOLEAN, required=True),),
    )
    assert harness.commands.register_alias("choice/accept", "app.accept")
    observed: list[tuple[bool, bool]] = []

    def accept(context: CommandContext) -> CommandResult:
        observed.append((context.args["checked"], checkbox.checked))
        return CommandResult.completed()

    harness.commands.add_handler(
        "app.accept", HandlerTier.APPLICATION, "", None, accept
    )
    assert checkbox.activate().status is CommandStatus.COMPLETED
    assert observed == [(True, False)]
    assert checkbox.checked


def test_all_constants_match_the_published_bounds() -> None:
    assert MAX_FORM_LABEL_BYTES == 64 * 1024
    assert MAX_RADIO_OPTIONS == 1024
    assert MAX_RADIO_VALUE_BYTES == 128
