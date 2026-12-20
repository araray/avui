"""Native TextView follow, search, selection, style, and lifecycle contracts."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import time
from typing import cast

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
from avui.core import Point, Rect, Size
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.render import Attr, Canvas, Color, Painter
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
    PresentationState,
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
    MAX_TEXT_SEARCH_MATCHES,
    TextAlign,
    TextBuffer,
    TextBufferConfig,
    TextDecorationSpan,
    TextHighlightRule,
    TextLineDecoration,
    TextLocation,
    TextSearchMatch,
    TextView,
    TextWrap,
    register_baseline_widgets,
)


class Clipboard:
    def __init__(self) -> None:
        self.value = ""
        self.write_ok = True
        self.raise_write = False
        self.writes = 0

    def write(self, text: str) -> bool:
        if self.raise_write:
            raise RuntimeError("clipboard fault")
        if not self.write_ok:
            return False
        self.value = text
        self.writes += 1
        return True

    def read(self) -> str | None:
        return self.value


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

    def mount(self, view: TextView, width: int = 8, height: int = 3) -> TextView:
        self.tree.mount_root(view)
        view.measure(Size(width, height))
        view.arrange(Rect.from_xywh(0, 0, width, height))
        self.queue.drain()
        self.focus.push_scope(ScopeConfig("main", view))
        assert self.focus.focused is view
        return view

    def key(self, key: str) -> Event:
        return self.emitter.emit("input.key.pressed", {"key": key, "repeat": False})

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

    emitter = EventEmitter(next_sequence, clock, "text-view-test")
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


def paint(view: TextView, width: int, height: int) -> tuple[list[str], Canvas]:
    view.measure(Size(width, height))
    view.arrange(Rect.from_xywh(0, 0, width, height))
    canvas = Canvas(Size(width, height))
    view.paint(Painter(canvas, canvas.bounds))
    rows = [
        "".join(canvas.cell(Point(x, y)).grapheme for x in range(width))
        for y in range(height)
    ]
    return rows, canvas


def highlight_engine() -> StyleEngine:
    types = TypeRegistry()
    assert types.register_type("TextView")
    theme = Theme(name="text-view-test", version="1")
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


def test_properties_word_wrap_line_numbers_alignment_and_horizontal_scroll() -> None:
    view = TextView(WidgetConfig("golden"))
    assert view.properties.property_names == (
        "align",
        "animated_loading",
        "follow",
        "line_numbers",
        "parse_ansi",
        "selectable",
        "spinner",
        "wrap",
    )
    view.set_line_numbers(True)
    view.set_text("alpha beta\ngamma")
    assert paint(view, 8, 3)[0] == ["1 alpha ", "  beta  ", "2 gamma "]

    view.set_line_numbers(False)
    view.set_wrap(TextWrap.NONE)
    view.set_align(TextAlign.RIGHT)
    view.set_text("xy")
    assert paint(view, 6, 1)[0] == ["    xy"]
    assert view.scroll_horizontal(1)
    assert paint(view, 6, 1)[0] == ["y     "]
    view.set_wrap(TextWrap.CHAR)
    assert view.horizontal_scroll == 0
    anchor = view.capture_persistence_field("scroll_anchor")
    view.restore_persistence_field("scroll_anchor", anchor)
    assert view.capture_persistence_field("scroll_anchor") == anchor
    view.restore_persistence_field("follow", True)
    assert view.following


def test_bulk_write_follows_once_after_decoding(monkeypatch: pytest.MonkeyPatch) -> None:
    view = TextView(WidgetConfig("tail"))
    view.set_follow(True)
    updates: list[str] = []
    scroll = view._scroll_to_bottom

    def counted() -> None:
        updates.append(view.export_text)
        scroll()

    monkeypatch.setattr(view, "_scroll_to_bottom", counted)
    view.set_text("ação")
    view.append_bytes("!" * 5000 + "\nfinal")
    assert updates == ["ação", "ação" + "!" * 5000 + "\nfinal"]
    view.set_follow(False)
    view.append_bytes(" paused")
    assert len(updates) == 2


def test_follow_pauses_on_user_scroll_and_resumes_at_bottom() -> None:
    runtime = harness()
    view = TextView(WidgetConfig("view"))
    view.set_text("one\ntwo\nthree")
    view.set_follow(True)
    runtime.mount(view, 8, 2)
    assert paint(view, 8, 2)[0] == ["two     ", "three   "]

    runtime.router.dispatch_input(runtime.mouse("input.mouse.wheel", 0, 0, delta_y=1))
    assert not view.following
    assert runtime.widget_events[-1].type == "view.follow_paused"
    paused_line = view.scroll_line_id

    view.append_bytes("\nfour")
    assert view.scroll_line_id == paused_line
    runtime.router.dispatch_input(runtime.key("End"))
    assert view.following
    assert runtime.widget_events[-1].type == "view.follow_resumed"
    assert paint(view, 8, 2)[0] == ["three   ", "four    "]


def test_search_commands_wrap_and_accessibility_use_grapheme_locations() -> None:
    runtime = harness()
    view = TextView(WidgetConfig("view"))
    view.set_text("alpha\nbeta alpha\nALPHA\nÄ\nä")
    runtime.mount(view, 8, 2)
    result = runtime.commands.invoke(
        "view.search",
        {"query": "alpha"},
        CommandContext(target=view),
    )
    assert result.status is CommandStatus.COMPLETED
    assert result.value == {"match_count": 3, "truncated": False}
    assert view.current_match_index == 0

    runtime.router.dispatch_input(runtime.key("F3"))
    assert view.current_match_index == 1
    runtime.router.dispatch_input(runtime.key("Shift+F3"))
    assert view.current_match_index == 0
    assert view.inspect()["accessibility"] == {
        "role": "log",
        "read_only": True,
        "value": "alpha\nbeta alpha\nALPHA\nÄ\nä",
        "description": "3 matches for alpha",
    }
    assert runtime.widget_events[-1].type == "view.searched"

    assert view.search("ä")
    assert view.search_match_count == 1
    view.set_wrap(TextWrap.CHAR)
    view.set_text("abcdeMATCH")
    paint(view, 5, 2)
    assert view.search("MATCH", True)
    assert view.scroll_wrap_row == 1


def test_search_query_and_match_collection_are_hard_bounded() -> None:
    view = TextView(WidgetConfig("bounded-search"))
    query = "x\n" + "🙂" * 400
    view.search(query)
    assert "\n" not in view.search_query
    assert len(view.search_query.encode()) <= MAX_TEXT_SEARCH_BYTES

    view.set_text("a" * 60_000 + "\n" + "a" * 60_000)
    assert view.search("a")
    inspected = view.inspect()["text_view"]
    assert inspected["search_match_count"] == MAX_TEXT_SEARCH_MATCHES
    assert inspected["search_truncated"] is True


def test_sgr_opt_in_styles_safe_text_and_osc_never_survives() -> None:
    view = TextView(WidgetConfig("ansi"))
    view.set_parse_ansi(True)
    view.set_text("a\x1b[31mb\x1b[0mc\x1b]52;c;secret\x07")
    rows, canvas = paint(view, 3, 1)
    assert rows == ["abc"]
    assert canvas.cell(Point(0, 0)).style.fg is None
    assert canvas.cell(Point(1, 0)).style.fg == Color.named(1)
    assert canvas.cell(Point(2, 0)).style.fg is None
    assert view.export_text == "abc"
    assert "secret" not in view.buffer.line(0).bytes


def test_wrapped_rows_share_source_segmentation_for_one_paint(monkeypatch: pytest.MonkeyPatch) -> None:
    from avui.widgets import text_view as module

    seen = []
    original = module.grapheme_clusters

    def count(text: str):
        seen.append(text)
        return original(text)

    monkeypatch.setattr(module, "grapheme_clusters", count)
    view = TextView(WidgetConfig("wrap-source"))
    view.set_wrap(TextWrap.CHAR)
    view.set_parse_ansi(True)
    view.set_text("1234\x1b[31m5678界!\x1b[0m\nlast")
    rows, canvas = paint(view, 4, 4)
    assert seen == ["12345678界!", "last"]
    assert rows[0:2] == ["1234", "5678"] and rows[-1] == "last"
    assert canvas.cell(Point(0, 1)).style.fg == Color.named(1)
    assert canvas.cell(Point(0, 2)).grapheme == "界"
    assert canvas.cell(Point(2, 2)).style.fg == Color.named(1)
    assert canvas.cell(Point(0, 3)).style.fg is None


def test_ordered_highlights_merge_later_rule_on_overlap() -> None:
    runtime = harness(highlight_engine())
    view = TextView(WidgetConfig("highlighted"))
    assert view.set_highlights(
        (
            TextHighlightRule("first", "bc"),
            TextHighlightRule("second", "c"),
        )
    )
    view.set_text("abc")
    runtime.mount(view, 3, 1)
    _, canvas = paint(view, 3, 1)
    assert canvas.cell(Point(1, 0)).style.fg == Color.named(1)
    assert canvas.cell(Point(2, 0)).style.fg == Color.named(4)
    assert view.style_parts == (
        "line-number",
        "match",
        "selection",
        "highlight-first",
        "highlight-second",
    )


def test_pointer_drag_selects_across_lines_and_clipboard_faults_fail_closed() -> None:
    runtime = harness()
    view = TextView(WidgetConfig("view"))
    view.set_wrap(TextWrap.NONE)
    view.set_text("abc\ndef")
    runtime.mount(view, 3, 2)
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
    assert view.has_selection
    assert view.selected_text == "abc\nde"
    runtime.router.dispatch_input(runtime.key("Ctrl+C"))
    assert runtime.clipboard.value == "abc\nde"
    assert runtime.clipboard.writes == 1
    assert not view.has_selection
    runtime.router.dispatch_input(runtime.key("Ctrl+C"))
    assert interrupts == ["interrupt"]

    runtime.router.dispatch_input(runtime.mouse("input.mouse.pressed", 0, 0))
    runtime.router.dispatch_input(runtime.mouse("input.mouse.moved", 2, 1))
    runtime.router.dispatch_input(runtime.mouse("input.mouse.released", 2, 1))
    runtime.clipboard.raise_write = True
    assert not view.copy_selection()
    assert runtime.diagnostics[-1] == "text-view.copy: clipboard write failed"
    view.set_selectable(False)
    assert not view.has_selection and view.selected_text == ""


def test_commands_export_toggle_wrap_navigation_and_detach_cleanly(
    tmp_path: Path,
) -> None:
    runtime = harness()
    view = TextView(WidgetConfig("view"))
    view.set_text("hello\nworld")
    runtime.mount(view, 5, 1)
    context = CommandContext(target=view)

    destination = tmp_path / "view.txt"
    result = runtime.commands.invoke(
        "model.export",
        {
            "format": "text",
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
    assert destination.read_text() == "value\nhello world\n"
    assert (
        runtime.commands.invoke("view.toggle_wrap", None, context).status
        is CommandStatus.COMPLETED
    )
    assert view.wrap is TextWrap.NONE
    runtime.router.dispatch_input(runtime.key("Right"))
    assert view.horizontal_scroll == 1
    runtime.router.dispatch_input(runtime.key("Home"))
    assert view.scroll_line_id == view.buffer.line(0).id
    runtime.router.dispatch_input(runtime.key("PageDown"))
    assert view.scroll_line_id == view.buffer.line(1).id
    assert view.following
    follow = runtime.commands.invoke("view.follow_toggle", None, context)
    assert follow.status is CommandStatus.COMPLETED
    assert follow.value == {"following": False}
    assert not view.following

    detached = runtime.tree.unmount("view")
    assert detached is view
    runtime.queue.drain()
    assert not runtime.commands.is_enabled("view.toggle_wrap", context)
    assert not runtime.router.dispatch_input(runtime.key("Ctrl+W")).handled


def test_scroll_to_command_enforces_position_contract() -> None:
    runtime = harness()
    view = TextView(WidgetConfig("scroll-to"))
    view.set_wrap(TextWrap.NONE)
    view.set_text("first-long\nsecond-long\nthird-long")
    runtime.mount(view, 5, 1)
    context = CommandContext(target=view)
    assert runtime.commands.is_enabled("view.scroll_to", context)

    result = runtime.commands.invoke(
        "view.scroll_to", {"offset": {"row": 1, "column": 3}}, context
    )
    assert result.status is CommandStatus.COMPLETED
    assert result.value["offset"] == {"row": 1, "column": 3}
    assert view.scroll_line == 1 and view.horizontal_scroll == 3

    first_anchor = {"lineId": view.buffer.line(0).id, "wrapRow": 0}
    result = runtime.commands.invoke(
        "view.scroll_to", {"anchor": first_anchor, "column": 2}, context
    )
    assert result.status is CommandStatus.COMPLETED
    assert view.scroll_line == 0 and view.horizontal_scroll == 2

    assert (
        runtime.commands.invoke(
            "view.scroll_to",
            {"offset": {"row": 0, "column": 1_000_001}},
            context,
        ).status
        is CommandStatus.FAILED
    )
    assert (
        runtime.commands.invoke(
            "view.scroll_to",
            {"offset": {"row": 0}, "anchor": first_anchor},
            context,
        ).status
        is CommandStatus.FAILED
    )
    view.set_text("")
    assert not runtime.commands.is_enabled("view.scroll_to", context)


def test_presentation_states_are_distinct_and_empty_clears_selection() -> None:
    view = TextView(WidgetConfig("presentation"))
    view.set_text("last good")
    view._selection_anchor = TextLocation(view.buffer.line(0).id, 0)
    view._selection_cursor = TextLocation(view.buffer.line(0).id, 4)
    assert view.has_selection
    view.set_presentation_state(PresentationState.EMPTY)
    assert not view.has_selection
    assert paint(view, 10, 1)[0] == ["(empty)   "]
    view.set_presentation_state(PresentationState.LOADING)
    assert paint(view, 10, 1)[0] == ["loading…  "]
    view.set_presentation_state(PresentationState.PERMISSION_DENIED)
    assert paint(view, 10, 1)[0] == ["(denied)  "]


# Covers AVUI-REN-016: wrap-cache hit and invalidation counters
# surface through inspect() and stay bounded by the line cap.
def test_wrap_cache_invalidates_only_mutated_layout_or_evicted_lines() -> None:
    buffer = TextBuffer(TextBufferConfig(max_lines=3))
    buffer.set_text("alpha beta\ngamma delta\nthird")
    view = TextView(WidgetConfig("cache"), buffer)
    paint(view, 6, 6)
    before = view.inspect()["text_view"]["wrap_cache"]
    paint(view, 6, 6)
    hit = view.inspect()["text_view"]["wrap_cache"]
    assert hit["hits"] > before["hits"]

    view.append_bytes("!")
    paint(view, 6, 6)
    mutation = view.inspect()["text_view"]["wrap_cache"]
    assert mutation["layout_invalidations"] == hit["layout_invalidations"]
    assert mutation["line_invalidations"] > hit["line_invalidations"]

    view.append_bytes("\nfour")
    evicted = view.inspect()["text_view"]["wrap_cache"]
    assert evicted["entries"] <= buffer.config.max_lines
    assert evicted["line_invalidations"] > mutation["line_invalidations"]

    paint(view, 7, 6)
    resized = view.inspect()["text_view"]["wrap_cache"]
    assert resized["layout_invalidations"] > mutation["layout_invalidations"]


def test_highlight_property_and_public_type_failures_are_closed() -> None:
    view = TextView(WidgetConfig("validation"))
    with pytest.raises(WidgetError, match="ASCII identifier"):
        view.set_highlights((TextHighlightRule("bad name", "x"),))
    with pytest.raises(WidgetError, match="must not be empty"):
        view.set_highlights((TextHighlightRule("empty", "\x1b[31m"),))
    with pytest.raises(WidgetError, match="unique"):
        view.set_highlights(
            (
                TextHighlightRule("same", "x"),
                TextHighlightRule("same", "y"),
            )
        )
    with pytest.raises(WidgetError, match=str(MAX_TEXT_HIGHLIGHT_RULES)):
        view.set_highlights(
            tuple(
                TextHighlightRule(f"rule-{index}", "x")
                for index in range(MAX_TEXT_HIGHLIGHT_RULES + 1)
            )
        )
    with pytest.raises(PropertyError, match="none, char, or word"):
        view.properties.assign_config("wrap", "soft")
    with pytest.raises(ArgumentError):
        TextLocation(0, -1)


def test_text_view_argument_boundary_is_structured_bounded_and_atomic() -> None:
    with pytest.raises(ArgumentError) as location:
        TextLocation(-1, 0)
    assert location.value.context == {
        "maximum": 2**64 - 1,
        "minimum": 0,
        "parameter": "line_id",
        "source": "avui.widgets.TextLocation",
    }
    with pytest.raises(ArgumentError):
        TextHighlightRule("match", "needle", case_sensitive=1)  # type: ignore[arg-type]
    with pytest.raises(ArgumentError):
        TextDecorationSpan(2, 1, "match")
    with pytest.raises(ArgumentError):
        TextLineDecoration(0, "line", cast(tuple[TextDecorationSpan, ...], []))
    with pytest.raises(ArgumentError):
        TextSearchMatch(0, 2, 1)
    with pytest.raises(ArgumentError):
        TextView(cast(WidgetConfig, object()))

    view = TextView(WidgetConfig("argument-boundary"))
    view.set_text("first\nsecond")
    original_anchor = view.scroll_anchor
    with pytest.raises(ArgumentError) as column:
        view.scroll_to_line(1, 1_000_001)
    assert column.value.context == {
        "address": "avui://app/avui/view/main/widget/argument-boundary",
        "parameter": "column",
        "source": "avui.widgets.text_view.TextView.scroll_to_line",
    }
    assert view.scroll_anchor == original_anchor

    with pytest.raises(ArgumentError) as search:
        view.search("\ud800")
    assert search.value.context == {
        "address": "avui://app/avui/view/main/widget/argument-boundary",
        "maximum_scan_bytes": 4_096,
        "parameter": "query",
        "source": "avui.widgets.text_view.TextView.search",
    }
    view.search("x" * 10_000)
    assert len(view.search_query.encode("utf-8")) == MAX_TEXT_SEARCH_BYTES

    with pytest.raises(ArgumentError) as selection:
        view.set_selection(cast(TextLocation, object()), TextLocation())
    assert selection.value.context == {
        "address": "avui://app/avui/view/main/widget/argument-boundary",
        "parameter": "start",
        "source": "avui.widgets.text_view.TextView.set_selection",
    }


def test_buffer_observer_registry_metadata_and_disposal_are_complete() -> None:
    buffer = TextBuffer()
    view = TextView(WidgetConfig("view"), buffer)
    assert buffer.observer_count == 1
    runtime = harness()
    runtime.mount(view)

    registry = WidgetRegistry()
    assert register_baseline_widgets(registry).ok
    metadata = registry.lookup("text-view")
    assert metadata is not None and metadata.focusable
    created = registry.create("text-view", WidgetConfig("created"))
    assert isinstance(created, TextView)

    detached = runtime.tree.unmount("view")
    assert detached is view
    runtime.queue.drain()
    assert runtime.tree.dispose(view)
    assert buffer.observer_count == 0


def test_search_and_selection_styles_remain_non_color_distinct() -> None:
    runtime = harness()
    view = TextView(WidgetConfig("styles"))
    view.set_text("match")
    runtime.mount(view, 5, 1)
    assert view.search("at")
    _, canvas = paint(view, 5, 1)
    assert canvas.cell(Point(1, 0)).style.attrs & Attr.UNDERLINE
    assert canvas.cell(Point(1, 0)).style.attrs & Attr.REVERSE

    view._selection_anchor = TextLocation(view.buffer.line(0).id, 0)
    view._selection_cursor = TextLocation(view.buffer.line(0).id, 1)
    _, selected = paint(view, 5, 1)
    assert selected.cell(Point(0, 0)).style.attrs & Attr.REVERSE
