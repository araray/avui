"""Native TextInput editing, privacy, command, and rendering contracts."""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any

import pytest

from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandRegistry,
    CommandResult,
    HandlerTier,
)
from avui.core import Enablement, Lifecycle, Point, Rect, Size
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.render import Attr, Canvas, CursorShape, Painter
from avui.runtime import Event, EventEmitter, RuntimeQueue, VirtualClock
from avui.text import GraphemeIndex
from avui.widget import (
    PropertyError,
    Sensitivity,
    TextValidatorRegistry,
    WidgetConfig,
    WidgetError,
    WidgetRegistry,
    WidgetTree,
    WidgetTreeConfig,
)
from avui.widgets import (
    Stack,
    TextInput,
    TextInputMode,
    register_baseline_widgets,
)


def test_unmount_attempts_every_runtime_handler_after_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = harness()
    input = runtime.mount(TextInput(WidgetConfig("input")))
    command_handlers = tuple(input._command_handlers)
    router_handlers = tuple(input._router_handlers)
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
    assert input._command_handlers == []
    assert input._router_handlers == []
    assert input._commands is None
    assert input._router is None
    assert input._validators is None
    assert input._clipboard is None
    assert input.lifecycle is Lifecycle.DISPOSED


class Clipboard:
    def __init__(self) -> None:
        self.value = ""
        self.write_ok = True
        self.read_ok = True
        self.writes = 0
        self.reads = 0

    def write(self, text: str) -> bool:
        if not self.write_ok:
            return False
        self.value = text
        self.writes += 1
        return True

    def read(self) -> str | None:
        self.reads += 1
        return self.value if self.read_ok else None


@dataclass(slots=True)
class Harness:
    tree: WidgetTree
    queue: RuntimeQueue
    clock: VirtualClock
    emitter: EventEmitter
    commands: CommandRegistry
    focus: FocusManager
    router: EventRouter
    validators: TextValidatorRegistry
    clipboard: Clipboard
    widget_events: list[Event]
    journal: list[Event]
    diagnostics: list[str]

    def mount(self, input: TextInput, width: int = 8) -> TextInput:
        self.tree.mount_root(input)
        input.measure(Size(width, 1))
        input.arrange(Rect.from_xywh(0, 0, width, 1))
        self.queue.drain()
        self.focus.push_scope(ScopeConfig("main", input))
        return input

    def text(self, value: str) -> Event:
        return self.emitter.emit("input.text", {"text": value})

    def paste(self, value: str) -> Event:
        return self.emitter.emit(
            "input.paste",
            {"text": value, "size": len(value.encode()), "truncated": False},
        )

    def key(self, value: str) -> Event:
        return self.emitter.emit(
            "input.key.pressed", {"key": value, "repeat": False}
        )

    def mouse(self, event_type: str, x: int) -> Event:
        return self.emitter.emit(
            event_type,
            {
                "x": x,
                "y": 0,
                "button": "left",
                "delta_x": 0,
                "delta_y": 0,
                "capture": False,
            },
        )


def harness() -> Harness:
    clock = VirtualClock()
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "text-input-test")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    journal: list[Event] = []
    router.set_journal(journal.append)
    widget_events: list[Event] = []
    diagnostics: list[str] = []
    validators = TextValidatorRegistry()
    clipboard = Clipboard()
    queue = RuntimeQueue()
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            router=router,
            event_sink=widget_events.append,
            diagnostic_sink=diagnostics.append,
            text_validator_registry=validators,
            clipboard_service=clipboard,
        )
    )
    return Harness(
        tree,
        queue,
        clock,
        emitter,
        commands,
        focus,
        router,
        validators,
        clipboard,
        widget_events,
        journal,
        diagnostics,
    )


def paint(input: TextInput, width: int) -> tuple[str, Canvas]:
    input.measure(Size(width, 1))
    input.arrange(Rect.from_xywh(0, 0, width, 1))
    canvas = Canvas(Size(width, 1))
    input.paint(Painter(canvas, canvas.bounds))
    row = "".join(canvas.cell(Point(x, 0)).grapheme for x in range(width))
    return row, canvas


def test_edits_bounds_properties_and_words_use_grapheme_domain() -> None:
    input = TextInput(WidgetConfig("unicode"))
    assert input.properties.property_names == (
        "max_length",
        "mode",
        "password",
        "placeholder",
        "read_only",
        "validate",
        "value",
    )
    input.set_value("a\u0301🙂b")
    assert input.inspect()["text_input"]["grapheme_length"] == 3
    input.move_end()
    assert input.erase_backward() and input.value == "a\u0301🙂"
    assert input.erase_backward() and input.value == "a\u0301"

    input.set_value("")
    input.set_max_length(3)
    assert input.insert("a\u0301🙂bZ")
    assert input.value == "a\u0301🙂b"
    assert input.cursor == GraphemeIndex(3)
    input.set_max_length(2)
    assert input.value == "a\u0301🙂"
    input.set_max_length(0)
    input.set_value("one\r\ntwo\nthree")
    assert input.value == "one two three"

    input.set_value("one  two")
    input.move_end()
    assert input.move_word_backward() and input.cursor == GraphemeIndex(5)
    assert input.move_word_backward() and input.cursor == GraphemeIndex(0)
    assert input.move_word_forward() and input.cursor == GraphemeIndex(5)
    with pytest.raises(PropertyError, match="non-negative"):
        input.set_max_length(-1)
    with pytest.raises(PropertyError, match="controlled"):
        input.properties.assign_config("mode", "hybrid")


def test_keyboard_commands_selection_clipboard_and_submit_converge() -> None:
    runtime = harness()
    input = runtime.mount(TextInput(WidgetConfig("input")))
    interrupts: list[str] = []
    assert runtime.commands.register_command("app.interrupt", "Interrupt")
    runtime.commands.add_handler(
        "app.interrupt",
        HandlerTier.APPLICATION,
        "",
        None,
        lambda _context: interrupts.append("interrupt") or CommandResult.completed(),
    )
    runtime.router.dispatch_input(runtime.text("a\u0301🙂b"))
    assert input.value == "a\u0301🙂b"
    assert input.pseudo_state("editing")

    runtime.router.dispatch_input(runtime.key("Left"))
    runtime.router.dispatch_input(runtime.key("Backspace"))
    assert input.value == "a\u0301b" and input.cursor == GraphemeIndex(1)
    runtime.router.dispatch_input(runtime.key("End"))
    runtime.router.dispatch_input(runtime.key("Shift+Home"))
    assert input.has_selection
    runtime.router.dispatch_input(runtime.key("Ctrl+C"))
    assert runtime.clipboard.value == "a\u0301b"
    assert not input.has_selection
    runtime.router.dispatch_input(runtime.key("Ctrl+C"))
    assert interrupts == ["interrupt"]
    runtime.router.dispatch_input(runtime.key("Ctrl+A"))
    runtime.router.dispatch_input(runtime.key("Ctrl+X"))
    assert input.value == ""
    runtime.router.dispatch_input(runtime.key("Ctrl+V"))
    assert input.value == "a\u0301b"
    runtime.router.dispatch_input(runtime.key("Home"))
    runtime.router.dispatch_input(runtime.key("Ctrl+Right"))
    assert input.cursor == GraphemeIndex(2)
    runtime.router.dispatch_input(runtime.key("Enter"))

    assert runtime.widget_events[-1].type == "text.submitted"
    assert runtime.widget_events[-1].payload["value"] == "a\u0301b"
    assert runtime.commands.is_registered("text.insert")
    assert runtime.commands.is_registered("text.submit")


def test_controlled_mode_emits_candidate_without_mutating_value() -> None:
    runtime = harness()
    input = TextInput(WidgetConfig("input"))
    input.set_value("a")
    input.move_end()
    input.set_mode(TextInputMode.CONTROLLED)
    runtime.mount(input)
    runtime.widget_events.clear()
    runtime.router.dispatch_input(runtime.text("🙂"))

    assert input.value == "a"
    changed = runtime.widget_events[-1]
    assert changed.type == "text.changed"
    assert changed.payload == {
        "value": "a🙂",
        "password": False,
        "controlled": True,
    }
    input.set_value("a🙂")
    assert input.value == "a🙂"


def test_paste_is_sanitized_and_bounded_without_rewriting_input_record() -> None:
    runtime = harness()
    input = TextInput(WidgetConfig("input"))
    input.set_max_length(3)
    runtime.mount(input)
    runtime.journal.clear()
    runtime.router.dispatch_input(runtime.paste("a\u0301🙂bZ\r\nignored"))
    assert input.value == "a\u0301🙂b"
    assert input.inspect()["text_input"]["grapheme_length"] == 3
    input_record = next(
        event for event in reversed(runtime.journal) if event.type == "input.paste"
    )
    assert input_record.payload["truncated"] is False


def test_pointer_selection_and_horizontal_scroll_keep_cursor_visible() -> None:
    runtime = harness()
    input = TextInput(WidgetConfig("input"))
    input.set_value("ab🙂cd")
    input.move_end()
    runtime.mount(input, width=3)
    assert input.scroll_cell == 4
    cursor = input.cursor_request()
    assert cursor is not None
    assert cursor.at == Point(2, 0) and cursor.shape is CursorShape.BAR

    runtime.router.dispatch_input(runtime.mouse("input.mouse.pressed", 0))
    assert input.cursor == GraphemeIndex(3)
    runtime.router.dispatch_input(runtime.mouse("input.mouse.moved", 2))
    runtime.router.dispatch_input(runtime.mouse("input.mouse.released", 2))
    assert input.selection == (GraphemeIndex(3), GraphemeIndex(5))


def test_validation_failures_are_safe_counted_and_accessible() -> None:
    runtime = harness()

    def throwing(candidate: str) -> str | None:
        raise RuntimeError("unsafe\nvalidator detail: " + candidate)

    assert runtime.validators.add("app.throwing", throwing)
    input = TextInput(WidgetConfig("input"))
    input.set_validator("app.throwing")
    runtime.mount(input)
    assert input.invalid and input.validation_failures == 1
    assert input.validation_message == (
        "validator 'app.throwing' failed: unsafe validator detail: "
    )

    runtime.router.dispatch_input(runtime.text("bad"))
    assert input.invalid and input.validation_failures == 2
    assert input.inspect()["accessibility"]["description"].endswith("bad")
    assert any(
        event.type == "text.validation_failed"
        for event in runtime.widget_events
    )
    input.set_password(True)
    assert input.validation_message == "value did not pass validation"
    assert input.inspect()["accessibility"]["description"] == (
        "value did not pass validation"
    )


def test_missing_or_malformed_validator_is_invalid_not_executable_code() -> None:
    runtime = harness()
    input = TextInput(WidgetConfig("input"))
    input.set_validator("app.missing")
    runtime.mount(input)
    assert input.invalid and input.validation_failures == 1
    assert "not registered" in input.validation_message

    other = TextValidatorRegistry()

    def malformed(_candidate: str) -> str | None:
        return 7  # type: ignore[return-value]

    assert other.add("app.malformed", malformed)
    second_runtime = harness()
    second_runtime.tree = WidgetTree(
        WidgetTreeConfig(
            second_runtime.queue,
            router=second_runtime.router,
            event_sink=second_runtime.widget_events.append,
            diagnostic_sink=second_runtime.diagnostics.append,
            text_validator_registry=other,
            clipboard_service=second_runtime.clipboard,
        )
    )
    second = TextInput(WidgetConfig("second"))
    second.set_validator("app.malformed")
    second_runtime.mount(second)
    assert second.invalid
    assert "non-string diagnostic" in second.validation_message


def test_password_never_leaks_to_records_inspection_or_clipboard() -> None:
    runtime = harness()
    secret = "swordfish"
    assert runtime.commands.register_command(
        "text.insert",
        "Insert text",
        (ArgField("text", ArgKind.STRING, required=True, sensitive=False),),
    )

    def reject(candidate: str) -> str | None:
        return "rejected value " + candidate

    assert runtime.validators.add("app.secret_check", reject)
    input = TextInput(WidgetConfig("input"))
    input.set_password(True)
    input.set_validator("app.secret_check")
    runtime.mount(input, width=12)
    runtime.widget_events.clear()
    runtime.journal.clear()
    runtime.router.dispatch_input(runtime.text(secret))

    assert input.value == secret
    assert input.validation_message == "value did not pass validation"
    assert paint(input, 12)[0] == "*********   "
    assert input.inspect()["accessibility"]["value"] is None
    assert input.inspect()["text_input"]["value"] is None
    input.select_all()
    assert not input.copy_selection() and runtime.clipboard.writes == 0
    with pytest.raises(WidgetError, match="never persisted"):
        input.declare_value_persistence(Sensitivity.SENSITIVE)

    input_record = next(
        event for event in reversed(runtime.journal) if event.type == "input.text"
    )
    assert input_record.payload["text"] == "[REDACTED]"
    invoked = next(
        event
        for event in runtime.journal
        if event.type == "command.invoked"
        and event.payload["command"] == "text.insert"
    )
    assert invoked.payload["args"]["text"] == "[REDACTED]"

    records: list[Any] = [input.inspect()]
    records.extend(event.to_json() for event in runtime.journal)
    records.extend(event.to_json() for event in runtime.widget_events)
    assert secret not in json.dumps(records, ensure_ascii=False)


def test_placeholder_selection_password_read_only_and_invalid_render_distinctly() -> None:
    placeholder = TextInput(WidgetConfig("placeholder"))
    placeholder.set_placeholder("hint")
    row, canvas = paint(placeholder, 6)
    assert row == "hint  "
    assert canvas.cell(Point(0, 0)).style.attrs & Attr.DIM

    selected = TextInput(WidgetConfig("selected"))
    selected.set_value("abc")
    selected.set_cursor(GraphemeIndex(1))
    selected.set_cursor(GraphemeIndex(3), True)
    row, canvas = paint(selected, 5)
    assert row == "abc  "
    assert not canvas.cell(Point(0, 0)).style.attrs & Attr.REVERSE
    assert canvas.cell(Point(1, 0)).style.attrs & Attr.REVERSE
    assert canvas.cell(Point(2, 0)).style.attrs & Attr.REVERSE

    password = TextInput(WidgetConfig("password"))
    password.set_value("a\u0301🙂")
    password.set_password(True)
    assert paint(password, 4)[0] == "**  "

    read_only = TextInput(WidgetConfig("read-only"))
    read_only.set_value("fixed")
    read_only.set_read_only(True)
    assert paint(read_only, 5)[1].cell(Point(0, 0)).style.attrs & Attr.DIM


def test_read_only_disabled_clipboard_failures_and_cursor_suppression() -> None:
    runtime = harness()
    input = TextInput(WidgetConfig("input"))
    input.set_value("fixed")
    input.move_end()
    input.set_read_only(True)
    runtime.mount(input)
    assert input.cursor_request() is None
    runtime.router.dispatch_input(runtime.text("!"))
    assert input.value == "fixed"

    input.set_read_only(False)
    assert input.cursor_request() is not None
    input.set_enablement(Enablement.DISABLED)
    assert not input.insert("!") and input.value == "fixed"
    assert input.cursor_request() is None
    assert runtime.diagnostics

    input.set_enablement(Enablement.ENABLED)
    input.select_all()
    runtime.clipboard.write_ok = False
    assert not input.copy_selection()
    runtime.clipboard.write_ok = True
    runtime.clipboard.read_ok = False
    assert not input.paste_clipboard()


def test_nested_focus_cursor_persistence_rules_registry_and_teardown() -> None:
    runtime = harness()
    root = Stack(WidgetConfig("root"))
    child = root.add_child(TextInput(WidgetConfig("child")))
    assert isinstance(child, TextInput)
    child.set_value("ab")
    child.move_end()
    runtime.tree.mount_root(root)
    root.measure(Size(5, 1))
    root.arrange(Rect.from_xywh(0, 0, 5, 1))
    runtime.queue.drain()
    runtime.focus.push_scope(ScopeConfig("nested", root))
    assert runtime.focus.request_focus(child, "test-nested")
    cursor = root.cursor_request()
    assert cursor is not None and cursor.at == Point(2, 0)

    child.declare_value_persistence(Sensitivity.SENSITIVE)
    assert child.persistence_fields[0].key == "value"
    with pytest.raises(WidgetError, match="already declared"):
        child.declare_value_persistence(Sensitivity.PUBLIC)
    with pytest.raises(PropertyError, match="persisted"):
        child.set_password(True)

    enabled = runtime.commands.is_enabled(
        "text.insert",
        CommandContext(target=child, scope_id="nested"),
    )
    assert enabled
    assert runtime.tree.unmount("root") is root
    runtime.queue.drain()
    assert not runtime.commands.is_enabled(
        "text.insert", CommandContext(target=child, scope_id="nested")
    )

    registry = WidgetRegistry()
    assert register_baseline_widgets(registry).ok
    registration = registry.lookup("text-input")
    assert registration is not None
    assert registration.type_name == "TextInput"
    assert registration.focusable and not registration.child_container
    assert isinstance(
        registry.create("text-input", WidgetConfig("created")), TextInput
    )
