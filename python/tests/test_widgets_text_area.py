"""Native TextArea editing, navigation, rendering, and lifecycle contracts."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
import time

import pytest

from avui import ArgumentError
from avui.backend import CapabilityProfile
from avui.commands import (
    CommandContext,
    CommandRegistry,
    CommandResult,
    CommandStatus,
    HandlerTier,
)
from avui.core import Availability, Enablement, Lifecycle, Point, Rect, Size
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.render import Attr, Canvas, Color, CursorShape, Painter
from avui.runtime import Event, EventEmitter, RuntimeQueue, VirtualClock
from avui.style import (
    ClassRule,
    ColorRef,
    StyleEngine,
    StylePatch,
    Theme,
    compile_theme,
)
from avui.tags import TypeRegistry
from avui.widget import (
    DataWidget,
    PropertyError,
    WidgetConfig,
    WidgetError,
    WidgetRegistry,
    WidgetTree,
    WidgetTreeConfig,
)
from avui.widgets import (
    MAX_TEXT_HIGHLIGHT_RULES,
    MAX_TEXT_SEARCH_BYTES,
    TextAlign,
    TextArea,
    TextBuffer,
    TextBufferConfig,
    TextHighlightRule,
    TextLocation,
    TextWrap,
    register_baseline_widgets,
)


def test_unmount_attempts_every_handler_and_still_finalizes_buffer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = harness()
    area = runtime.mount(TextArea(WidgetConfig("area")))
    command_handlers = tuple(area._command_handlers)
    router_handlers = tuple(area._router_handlers)
    remove_command = runtime.commands.remove_handler
    remove_router = runtime.router.remove_handler

    def hostile_command(identifier: int) -> bool:
        remove_command(identifier)
        raise RuntimeError(f"command {identifier} cleanup failed")

    def hostile_router(identifier: int) -> bool:
        remove_router(identifier)
        raise ValueError(f"router {identifier} cleanup failed")

    monkeypatch.setattr(runtime.commands, "remove_handler", hostile_command)
    monkeypatch.setattr(runtime.router, "remove_handler", hostile_router)
    with pytest.raises(BaseExceptionGroup, match="widget shutdown cleanup failed"):
        runtime.tree.shutdown_unmount_all()

    assert all(
        entry.id not in command_handlers
        for _command, entry in runtime.commands._handlers
    )
    assert all(entry.id not in router_handlers for entry in runtime.router._handlers)
    assert area._command_handlers == []
    assert area._router_handlers == []
    assert area._commands is None
    assert area._router is None
    assert area._clipboard is None
    assert area._buffer_observer == 0
    assert area.lifecycle is Lifecycle.DISPOSED


class Clipboard:
    def __init__(self) -> None:
        self.value = ""
        self.write_ok = True
        self.read_ok = True
        self.raise_write = False
        self.raise_read = False
        self.writes = 0
        self.reads = 0

    def write(self, text: str) -> bool:
        if self.raise_write:
            raise RuntimeError("clipboard write fault")
        if not self.write_ok:
            return False
        self.value = text
        self.writes += 1
        return True

    def read(self) -> str | None:
        if self.raise_read:
            raise RuntimeError("clipboard read fault")
        self.reads += 1
        return self.value if self.read_ok else None


@dataclass(slots=True)
class Harness:
    tree: WidgetTree
    queue: RuntimeQueue
    emitter: EventEmitter
    commands: CommandRegistry
    focus: FocusManager
    router: EventRouter
    clipboard: Clipboard
    widget_events: list[Event]
    diagnostics: list[str]

    def mount(self, area: TextArea, width: int = 8, height: int = 3) -> TextArea:
        self.tree.mount_root(area)
        area.measure(Size(width, height))
        area.arrange(Rect.from_xywh(0, 0, width, height))
        self.queue.drain()
        self.focus.push_scope(ScopeConfig("main", area))
        assert self.focus.focused is area
        return area

    def key(self, key: str) -> Event:
        return self.emitter.emit("input.key.pressed", {"key": key, "repeat": False})

    def text(self, value: str) -> Event:
        return self.emitter.emit("input.text", {"text": value})

    def paste(self, value: str) -> Event:
        return self.emitter.emit(
            "input.paste",
            {
                "text": value,
                "size": len(value.encode()),
                "truncated": False,
            },
        )

    def mouse(self, event_type: str, x: int, y: int, delta_y: int = 0) -> Event:
        return self.emitter.emit(
            event_type,
            {
                "x": x,
                "y": y,
                "button": "left",
                "delta_x": 0,
                "delta_y": delta_y,
                "capture": False,
            },
        )


def harness(style_engine: StyleEngine | None = None) -> Harness:
    clock = VirtualClock()
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "text-area-test")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    queue = RuntimeQueue()
    clipboard = Clipboard()
    events: list[Event] = []
    diagnostics: list[str] = []
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            style_engine=style_engine,
            command_registry=commands,
            focus_manager=focus,
            router=router,
            event_sink=events.append,
            diagnostic_sink=diagnostics.append,
            clipboard_service=clipboard,
        )
    )
    return Harness(
        tree,
        queue,
        emitter,
        commands,
        focus,
        router,
        clipboard,
        events,
        diagnostics,
    )


def paint(area: TextArea, width: int, height: int) -> tuple[list[str], Canvas]:
    area.measure(Size(width, height))
    area.arrange(Rect.from_xywh(0, 0, width, height))
    canvas = Canvas(Size(width, height))
    area.paint(Painter(canvas, canvas.bounds))
    rows = [
        "".join(canvas.cell(Point(x, y)).grapheme for x in range(width))
        for y in range(height)
    ]
    return rows, canvas


def highlight_engine() -> StyleEngine:
    types = TypeRegistry()
    assert types.register_type("TextArea")
    theme = Theme(name="text-area-test", version="1")
    theme.class_rules.append(
        ClassRule(
            "text-view",
            parts=(
                (
                    "highlight-first",
                    StylePatch(fg=ColorRef(color=Color.named(1))),
                ),
                (
                    "highlight-second",
                    StylePatch(fg=ColorRef(color=Color.named(4))),
                ),
            ),
        )
    )
    compiled = compile_theme(theme, types)
    assert compiled.theme is not None, compiled.diagnostics
    return StyleEngine(compiled.theme, CapabilityProfile())


def test_multiline_edits_are_grapheme_safe_and_preserve_unaffected_ids() -> None:
    area = TextArea(WidgetConfig("unicode"))
    assert not isinstance(area, DataWidget)
    assert area.properties.property_names == (
        "align",
        "line_numbers",
        "selectable",
        "wrap",
    )
    area.set_text("a\u0301b\n🙂c\nlast")
    last_id = area.buffer.back.id
    area.set_cursor(TextLocation(area.buffer.line(0).id, 1))
    assert area.insert("界\nX")
    assert area.value == "a\u0301界\nXb\n🙂c\nlast"
    assert area.cursor.grapheme == 1
    assert area.buffer.back.id == last_id

    assert area.erase_backward()
    assert area.value == "a\u0301界\nb\n🙂c\nlast"
    assert area.erase_backward()
    assert area.value == "a\u0301界b\n🙂c\nlast"
    assert area.cursor == TextLocation(area.buffer.line(0).id, 2)
    anchor = area.capture_persistence_field("scroll_anchor")
    area.restore_persistence_field("scroll_anchor", anchor)
    assert area.capture_persistence_field("scroll_anchor") == anchor


def test_keyboard_text_and_changed_events_converge_on_semantic_commands() -> None:
    runtime = harness()
    area = runtime.mount(TextArea(WidgetConfig("area")))
    runtime.router.dispatch_input(runtime.text("a\u0301🙂"))
    runtime.router.dispatch_input(runtime.key("Enter"))
    runtime.router.dispatch_input(runtime.text("next"))
    assert area.value == "a\u0301🙂\nnext"
    assert area.pseudo_state("editing")
    assert [event.type for event in runtime.widget_events] == [
        "text.changed",
        "text.changed",
        "text.changed",
    ]
    assert runtime.widget_events[-1].payload["value"] == "a\u0301🙂\nnext"
    assert runtime.widget_events[-1].payload["cursor"] == {
        "line_id": area.cursor.line_id,
        "grapheme": 4,
    }

    runtime.router.dispatch_input(runtime.key("Home"))
    runtime.router.dispatch_input(runtime.key("Backspace"))
    assert area.value == "a\u0301🙂next"
    assert runtime.commands.is_registered("text.move_line")
    assert runtime.commands.is_registered("view.toggle_wrap")


def test_visual_line_and_page_movement_keep_preferred_display_cell() -> None:
    runtime = harness()
    area = TextArea(WidgetConfig("movement"))
    area.set_wrap(TextWrap.CHAR)
    area.set_text("abcdef\nxy\n123456")
    runtime.mount(area, 3, 3)
    area.move_document_edge(False)
    area.move_horizontal(2)
    assert area.cursor.grapheme == 2
    assert area.move_vertical(1)
    assert area.cursor == TextLocation(area.buffer.line(0).id, 5)
    assert area.move_vertical(1)
    assert area.cursor == TextLocation(area.buffer.line(1).id, 2)
    assert area.move_vertical(1)
    assert area.cursor == TextLocation(area.buffer.line(2).id, 2)
    assert area.move_page(-1)
    assert area.cursor.line_id == area.buffer.line(0).id
    assert area.move_horizontal(2**31 - 1)
    assert area.cursor.line_id == area.buffer.back.id


def test_pointer_selection_cut_and_multiline_clipboard_paste_are_exact() -> None:
    runtime = harness()
    area = TextArea(WidgetConfig("selection"))
    area.set_wrap(TextWrap.NONE)
    area.set_text("abc\ndef")
    runtime.mount(area, 3, 2)
    interrupts: list[str] = []
    assert runtime.commands.register_command("app.interrupt", "Interrupt")
    runtime.commands.add_handler(
        "app.interrupt",
        HandlerTier.APPLICATION,
        "",
        None,
        lambda _context: interrupts.append("interrupt") or CommandResult.completed(),
    )
    runtime.router.dispatch_input(runtime.mouse("input.mouse.pressed", 0, 0))
    runtime.router.dispatch_input(runtime.mouse("input.mouse.moved", 2, 1))
    runtime.router.dispatch_input(runtime.mouse("input.mouse.released", 2, 1))
    assert area.has_selection and area.selected_text == "abc\nde"
    runtime.router.dispatch_input(runtime.key("Ctrl+C"))
    assert runtime.clipboard.value == "abc\nde"
    assert not area.has_selection
    runtime.router.dispatch_input(runtime.key("Ctrl+C"))
    assert interrupts == ["interrupt"]
    runtime.router.dispatch_input(runtime.mouse("input.mouse.pressed", 0, 0))
    runtime.router.dispatch_input(runtime.mouse("input.mouse.moved", 2, 1))
    runtime.router.dispatch_input(runtime.mouse("input.mouse.released", 2, 1))
    runtime.router.dispatch_input(runtime.key("Ctrl+X"))
    assert runtime.clipboard.value == "abc\nde"
    assert area.value == "f"
    runtime.clipboard.value = "一\n二"
    runtime.router.dispatch_input(runtime.key("Ctrl+V"))
    assert area.value == "一\n二f"
    assert runtime.clipboard.reads == 1


def test_wrap_numbers_alignment_highlights_and_selection_paint_exactly() -> None:
    area = TextArea(WidgetConfig("golden"))
    area.set_line_numbers(True)
    area.set_text("alpha beta\ngamma")
    assert paint(area, 8, 3)[0] == ["1 alpha ", "  beta  ", "2 gamma "]

    area.set_line_numbers(False)
    area.set_wrap(TextWrap.NONE)
    area.set_align(TextAlign.RIGHT)
    area.set_text("xy")
    area.select_all()
    rows, canvas = paint(area, 6, 1)
    assert rows == ["    xy"]
    assert canvas.cell(Point(4, 0)).style.attrs & Attr.REVERSE
    assert canvas.cell(Point(5, 0)).style.attrs & Attr.REVERSE

    runtime = harness(highlight_engine())
    highlighted = TextArea(WidgetConfig("highlighted"))
    highlighted.set_highlights(
        (
            TextHighlightRule("first", "bc"),
            TextHighlightRule("second", "c"),
        )
    )
    highlighted.set_text("abc")
    runtime.mount(highlighted, 3, 1)
    _, styled = paint(highlighted, 3, 1)
    assert styled.cell(Point(1, 0)).style.fg == Color.named(1)
    assert styled.cell(Point(2, 0)).style.fg == Color.named(4)
    assert styled.cell(Point(1, 0)).style.attrs & Attr.UNDERLINE


def test_search_selects_matches_wraps_and_exports_current_text(tmp_path: Path) -> None:
    runtime = harness()
    area = TextArea(WidgetConfig("search"))
    area.set_text("alpha\nbeta alpha\nALPHA\nÄ\nä")
    runtime.mount(area)
    context = CommandContext(target=area)
    result = runtime.commands.invoke("view.search", {"query": "alpha"}, context)
    assert result.status is CommandStatus.COMPLETED
    assert result.value == {"match_count": 3, "truncated": False}
    assert area.selected_text == "alpha"
    runtime.router.dispatch_input(runtime.key("F3"))
    assert area.cursor.line_id == area.buffer.line(1).id
    runtime.router.dispatch_input(runtime.key("Shift+F3"))
    assert area.cursor.line_id == area.buffer.line(0).id
    assert area.search("ä") and area.search_match_count == 1

    destination = tmp_path / "area.json"
    result = runtime.commands.invoke(
        "model.export",
        {
            "format": "json",
            "destination": str(destination),
            "scope": "export-all",
        },
        context,
    )
    assert result.status is CommandStatus.PENDING
    deadline = time.monotonic() + 15
    while runtime.commands.pending_count and time.monotonic() < deadline:
        runtime.queue.drain()
        time.sleep(0.001)
    assert runtime.commands.pending_count == 0
    assert destination.read_text() == '["alpha\\nbeta alpha\\nALPHA\\nÄ\\nä"]\n'
    assert area.inspect()["accessibility"] == {
        "role": "textbox",
        "multiline": True,
        "read_only": False,
        "value": area.value,
        "description": "1 matches for ä",
    }
    assert runtime.widget_events[-1].type == "view.searched"


def test_focused_cursor_tracks_wrapped_visual_position_and_availability() -> None:
    runtime = harness()
    area = TextArea(WidgetConfig("cursor"))
    area.set_wrap(TextWrap.CHAR)
    area.set_text("abcdef")
    runtime.mount(area, 3, 2)
    area.set_cursor(TextLocation(area.buffer.line(0).id, 5))
    cursor = area.cursor_request()
    assert cursor is not None
    assert cursor.at == Point(2, 1)
    assert cursor.shape is CursorShape.BAR
    area.set_enablement(Enablement.DISABLED)
    assert area.cursor_request() is None
    area.set_enablement(Enablement.ENABLED)
    area.set_availability(Availability.UNAVAILABLE)
    assert area.cursor_request() is None


def test_editing_invalidates_only_touched_or_evicted_wrap_entries() -> None:
    buffer = TextBuffer(TextBufferConfig(max_lines=3))
    buffer.set_text("alpha beta\ngamma delta\nthird")
    area = TextArea(WidgetConfig("cache"), buffer)
    paint(area, 6, 4)
    before = area.inspect()["text_area"]["wrap_cache"]
    area.set_cursor(TextLocation(buffer.line(0).id, 1))
    assert area.insert("!")
    paint(area, 6, 4)
    after = area.inspect()["text_area"]["wrap_cache"]
    assert after["layout_invalidations"] == before["layout_invalidations"]
    assert after["line_invalidations"] > before["line_invalidations"]
    assert buffer.line(1).bytes == "gamma delta"

    buffer.append_bytes("\nfourth")
    paint(area, 6, 4)
    assert area.inspect()["text_area"]["wrap_cache"]["entries"] <= 3


def test_disabled_unavailable_clipboard_faults_and_detach_fail_closed() -> None:
    runtime = harness()
    buffer = TextBuffer()
    area = runtime.mount(TextArea(WidgetConfig("failures"), buffer))
    area.set_text("safe")
    area.set_enablement(Enablement.DISABLED)
    assert not area.insert("x") and area.value == "safe"
    assert runtime.diagnostics[-1] == "text-area.edit: widget is disabled"
    area.set_enablement(Enablement.ENABLED)
    area.set_availability(Availability.UNAVAILABLE)
    assert not area.insert("x")
    area.set_availability(Availability.AVAILABLE)
    area.select_all()
    runtime.clipboard.raise_write = True
    assert not area.copy_selection()
    runtime.clipboard.raise_write = False
    runtime.clipboard.raise_read = True
    area.clear_selection()
    assert not area.paste_clipboard()

    context = CommandContext(target=area)
    detached = runtime.tree.unmount("failures")
    assert detached is area
    runtime.queue.drain()
    assert not runtime.commands.is_enabled("text.insert", context)
    assert not runtime.router.dispatch_input(runtime.key("Enter")).handled
    assert runtime.tree.dispose(area)
    assert buffer.observer_count == 0


def test_hostile_and_overlong_paste_uses_bounded_buffer_policy() -> None:
    buffer = TextBuffer(TextBufferConfig(max_line_bytes=32))
    area = TextArea(WidgetConfig("bounded"), buffer)
    assert area.insert("safe\x1b]52;c;secret\x07" + "x" * 100)
    assert "secret" not in area.value
    assert "[line truncated]" in area.value
    assert buffer.truncated_lines == 1
    assert "\x1b" not in area.value


def test_boundary_scroll_wrap_and_selection_commands_are_complete() -> None:
    runtime = harness()
    area = TextArea(WidgetConfig("commands"))
    area.set_text("one\ntwo\nthree")
    runtime.mount(area, 3, 1)
    context = CommandContext(target=area)
    assert (
        runtime.commands.invoke(
            "text.move_boundary",
            {"scope": "document", "edge": "end"},
            context,
        ).status
        is CommandStatus.COMPLETED
    )
    assert area.cursor.line_id == area.buffer.back.id
    invalid = runtime.commands.invoke(
        "text.move_boundary",
        {"scope": "word", "edge": "end"},
        context,
    )
    assert invalid.status is CommandStatus.FAILED
    assert (
        runtime.commands.invoke("text.select", {"mode": "all"}, context).status
        is CommandStatus.COMPLETED
    )
    assert area.selected_text == area.value
    assert (
        runtime.commands.invoke("view.toggle_wrap", None, context).status
        is CommandStatus.COMPLETED
    )
    assert area.wrap is TextWrap.NONE
    assert runtime.commands.is_enabled("view.scroll_horizontal", context)
    assert (
        runtime.commands.invoke(
            "view.scroll_document", {"edge": "start"}, context
        ).status
        is CommandStatus.COMPLETED
    )
    assert area.scroll_line_id == area.buffer.line(0).id


def test_scroll_to_command_enforces_position_contract() -> None:
    runtime = harness()
    area = TextArea(WidgetConfig("scroll-to"))
    area.set_wrap(TextWrap.NONE)
    area.set_text("first-long\nsecond-long\nthird-long")
    runtime.mount(area, 5, 1)
    context = CommandContext(target=area)
    assert runtime.commands.is_enabled("view.scroll_to", context)

    result = runtime.commands.invoke(
        "view.scroll_to", {"offset": {"row": 2, "column": 4}}, context
    )
    assert result.status is CommandStatus.COMPLETED
    assert area.scroll_line == 2 and area.horizontal_scroll == 4

    second_anchor = {"lineId": area.buffer.line(1).id, "wrapRow": 0}
    result = runtime.commands.invoke(
        "view.scroll_to", {"anchor": second_anchor, "column": 1}, context
    )
    assert result.status is CommandStatus.COMPLETED
    assert result.value["anchor"] == second_anchor
    assert area.scroll_line == 1 and area.horizontal_scroll == 1

    assert (
        runtime.commands.invoke(
            "view.scroll_to", {"offset": {"row": -1}}, context
        ).status
        is CommandStatus.FAILED
    )
    assert (
        runtime.commands.invoke("view.scroll_to", {"anchor": None}, context).status
        is CommandStatus.FAILED
    )
    area.set_text("")
    assert not runtime.commands.is_enabled("view.scroll_to", context)


def test_external_eviction_clamps_cursor_selection_and_cache_to_retained_ids() -> None:
    buffer = TextBuffer(TextBufferConfig(max_lines=2))
    buffer.set_text("first\nsecond")
    area = TextArea(WidgetConfig("external"), buffer)
    paint(area, 8, 2)
    area.select_all()
    old_cursor = area.cursor.line_id
    buffer.append_bytes("\nthird")
    assert buffer.find_line(old_cursor) is not None
    buffer.append_bytes("\nfourth")
    assert buffer.find_line(old_cursor) is None
    assert area.cursor.line_id == buffer.line(0).id
    assert not area.has_selection
    inspected = area.inspect()["text_area"]
    assert inspected["wrap_cache"]["entries"] <= buffer.size
    assert inspected["scroll_anchor"]["line_id"] in {
        buffer.line(index).id for index in range(buffer.size)
    }


def test_public_validation_registry_metadata_and_non_color_styles_are_closed() -> None:
    area = TextArea(WidgetConfig("validation"))
    with pytest.raises(ArgumentError):
        area.set_wrap("word")  # type: ignore[arg-type]
    with pytest.raises(PropertyError, match="none, char, or word"):
        area.properties.assign_config("wrap", "soft")
    with pytest.raises(WidgetError, match=str(MAX_TEXT_HIGHLIGHT_RULES)):
        area.set_highlights(
            tuple(
                TextHighlightRule(f"rule-{index}", "x")
                for index in range(MAX_TEXT_HIGHLIGHT_RULES + 1)
            )
        )
    with pytest.raises(WidgetError, match="unique ASCII"):
        area.set_highlights((TextHighlightRule("bad name", "x"),))

    registry = WidgetRegistry()
    assert register_baseline_widgets(registry).ok
    metadata = registry.lookup("text-area")
    assert metadata is not None and metadata.focusable
    created = registry.create("text-area", WidgetConfig("created"))
    assert isinstance(created, TextArea)

    area.set_text("match")
    assert area.search("at")
    _, canvas = paint(area, 5, 1)
    assert canvas.cell(Point(1, 0)).style.attrs & Attr.UNDERLINE
    assert canvas.cell(Point(1, 0)).style.attrs & Attr.REVERSE


def test_argument_boundary_is_structured_bounded_and_atomic() -> None:
    with pytest.raises(ArgumentError) as config:
        TextArea(object())  # type: ignore[arg-type]
    assert config.value.context == {
        "parameter": "config",
        "source": "avui.widgets.TextArea",
    }
    with pytest.raises(ArgumentError) as buffer:
        TextArea(WidgetConfig("bad-buffer"), object())  # type: ignore[arg-type]
    assert buffer.value.context == {
        "parameter": "buffer",
        "source": "avui.widgets.TextArea",
    }

    area = TextArea(WidgetConfig("argument-boundary"))
    area.set_wrap(TextWrap.NONE)
    area.set_text("first-long\nsecond-long")
    area.scroll_to_line(1, 3)
    original_anchor = area.scroll_anchor
    original_column = area.horizontal_scroll
    with pytest.raises(ArgumentError) as column:
        area.scroll_to_line(0, 1_000_001)
    assert column.value.context == {
        "address": "avui://app/avui/view/main/widget/argument-boundary",
        "parameter": "column",
        "source": "avui.widgets.text_area.TextArea.scroll_to_line",
    }
    assert area.scroll_anchor == original_anchor
    assert area.horizontal_scroll == original_column

    with pytest.raises(ArgumentError) as search:
        area.search("\ud800")
    assert search.value.context == {
        "address": "avui://app/avui/view/main/widget/argument-boundary",
        "maximum_scan_bytes": 4_096,
        "parameter": "query",
        "source": "avui.widgets.text_area.TextArea.search",
    }
    area.search("x" * 10_000)
    assert len(area.search_query.encode("utf-8")) == MAX_TEXT_SEARCH_BYTES

    with pytest.raises(ArgumentError) as insertion:
        area.insert(object())  # type: ignore[arg-type]
    assert insertion.value.context["parameter"] == "value"
    with pytest.raises(ArgumentError):
        area.set_text(object())  # type: ignore[arg-type]
    with pytest.raises(ArgumentError):
        area.set_cursor(object())  # type: ignore[arg-type]
    with pytest.raises(WidgetError, match="invalid scroll anchor"):
        area.restore_persistence_field(
            "scroll_anchor", {"line_id": 2**64, "wrap_row": 0}
        )


def test_highlight_input_is_owned_bounded_and_contains_hostile_iteration() -> None:
    class HostileRules(Sequence[TextHighlightRule]):
        def __getitem__(self, index: int) -> TextHighlightRule:
            del index
            raise RuntimeError("hostile sequence")

        def __len__(self) -> int:
            return 1

    area = TextArea(WidgetConfig("highlight-boundary"))
    with pytest.raises(ArgumentError, match="could not be read safely"):
        area.set_highlights(HostileRules())
    with pytest.raises(WidgetError, match="ASCII identifier"):
        area.set_highlights((TextHighlightRule("x" * 257, "needle"),))
    hostile_rule = TextHighlightRule("match", "needle")
    object.__setattr__(hostile_rule, "needle", "\ud800")
    with pytest.raises(ArgumentError) as needle:
        area.set_highlights((hostile_rule,))
    assert needle.value.context == {
        "address": "avui://app/avui/view/main/widget/highlight-boundary",
        "maximum_scan_bytes": 4_096,
        "parameter": "rules",
        "source": "avui.widgets.text_area.TextArea.set_highlights",
    }
