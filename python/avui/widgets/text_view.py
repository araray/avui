"""Read-only bounded multiline text and log view (AVUI-WID-015)."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any
import weakref

from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandRegistry,
    CommandResult,
    HandlerTier,
)
from avui.core import Point, Rect, Size
from avui.core.persistence import JsonValue
from avui.events import EventContext, EventRouter
from avui._messages import Argument, translate
from avui.errors import ArgumentError
from avui.layout import LayoutContext
from avui.render import Attr, Painter, Style, sanitize_sgr
from avui.text import (
    grapheme_clusters,
    grapheme_count,
    grapheme_width,
    graphemes,
    sanitize,
    text_width as display_width,
)
from avui.widget import (
    ClipboardService,
    DataWidget,
    InvalidationClass,
    PersistenceField,
    PresentationState,
    Property,
    PropertyDeclaration,
    PropertyError,
    Sensitivity,
    WidgetConfig,
    WidgetError,
)

from .text_buffer import (
    DEFAULT_TEXT_LINE_BYTES,
    TextAlign,
    TextBuffer,
    TextBufferChange,
    TextBufferChangeKind,
    TextWrap,
    TextWrapCache,
    WrappedTextRow,
)

MAX_TEXT_SEARCH_BYTES = 1024
MAX_TEXT_SEARCH_MATCHES = 100_000
MAX_TEXT_HIGHLIGHT_RULES = 64
MAX_TEXT_LINE_DECORATIONS = 100_000
MAX_TEXT_DECORATION_SPANS_PER_LINE = 256
_MAX_SCROLL_STEPS = 1_000_000
_WHEEL_ROWS = 3
_MAX_SIGNED_64 = 2**63 - 1
_MAX_UNSIGNED_64 = 2**64 - 1
_MAX_UNSIGNED_32 = 2**32 - 1
_MAX_SCROLL_COLUMN = 1_000_000
_MAX_TEXT_STYLE_PART_BYTES = 256
_MAX_TEXT_QUERY_SCAN_BYTES = 4 * MAX_TEXT_SEARCH_BYTES
_DECORATION_DEATH_KINDS = frozenset(
    {
        TextBufferChangeKind.RESET,
        TextBufferChangeKind.LINE_ERASED,
        TextBufferChangeKind.LINES_EVICTED,
    }
)


def _text_view_argument(
    message: str,
    parameter: str,
    source: str,
    *,
    address: str | None = None,
    context: Mapping[str, object] | None = None,
) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
        address=address,
        context=context,
    )


def _valid_style_part(name: str) -> bool:
    return (
        bool(name)
        and len(name) <= _MAX_TEXT_STYLE_PART_BYTES
        and all(
            character.isascii() and (character.isalnum() or character in "-_")
            for character in name
        )
    )


def _bounded_nonnegative(
    value: int,
    parameter: str,
    source: str,
    maximum: int,
) -> None:
    if type(value) is not int or not 0 <= value <= maximum:
        raise _text_view_argument(
            f"{parameter} is outside its supported integer range",
            parameter,
            source,
            context={"minimum": 0, "maximum": maximum},
        )


def _signed_64(
    value: int,
    parameter: str,
    source: str,
    address: str,
) -> int:
    if type(value) is not int or not -(2**63) <= value < 2**63:
        raise _text_view_argument(
            f"{parameter} must be a signed 64-bit integer",
            parameter,
            source,
            address=address,
            context={"minimum": -(2**63), "maximum": _MAX_SIGNED_64},
        )
    return value


def _parse_scroll_to(args: Mapping[str, Any]) -> tuple[int | None, Any, int]:
    source = "avui.widgets.text_view._parse_scroll_to"
    has_offset = "offset" in args
    has_anchor = "anchor" in args
    if has_offset == has_anchor:
        raise _text_view_argument(
            "exactly one offset or anchor is required",
            "offset/anchor",
            source,
        )
    if has_offset:
        if "column" in args:
            raise _text_view_argument(
                "column belongs inside offset when offset is used",
                "column",
                source,
            )
        offset = args["offset"]
        if (
            not isinstance(offset, dict)
            or "row" not in offset
            or not set(offset) <= {"row", "column"}
        ):
            raise _text_view_argument(
                "offset must be {row, column?} with no other fields",
                "offset",
                source,
            )
        row = offset["row"]
        column = offset.get("column", 0)
        if type(row) is not int or not 0 <= row <= _MAX_SIGNED_64:
            raise _text_view_argument(
                "offset.row is outside its supported integer range",
                "offset.row",
                source,
                context={"minimum": 0, "maximum": _MAX_SIGNED_64},
            )
        if type(column) is not int or not 0 <= column <= _MAX_SCROLL_COLUMN:
            raise _text_view_argument(
                "offset.column is outside its supported integer range",
                "offset.column",
                source,
                context={"minimum": 0, "maximum": _MAX_SCROLL_COLUMN},
            )
        return row, None, column
    anchor = args["anchor"]
    if anchor is None:
        raise _text_view_argument(
            "anchor must be a non-null exact JSON value",
            "anchor",
            source,
        )
    column = args.get("column", 0)
    if type(column) is not int or not 0 <= column <= _MAX_SCROLL_COLUMN:
        raise _text_view_argument(
            "column is outside its supported integer range",
            "column",
            source,
            context={"minimum": 0, "maximum": _MAX_SCROLL_COLUMN},
        )
    return None, anchor, column


def _payload_value(context: EventContext, key: str) -> Any:
    payload = context.event.payload
    return payload.get(key) if isinstance(payload, Mapping) else None


def _payload_string(context: EventContext, key: str) -> str:
    value = _payload_value(context, key)
    return value if isinstance(value, str) else ""


def _payload_int(context: EventContext, key: str) -> int:
    value = _payload_value(context, key)
    return value if type(value) is int else 0


def _ascii_fold(data: bytes) -> bytes:
    return bytes(value + 32 if 0x41 <= value <= 0x5A else value for value in data)


def _find_occurrences(
    text: str,
    needle: str,
    case_sensitive: bool,
    limit: int,
) -> tuple[tuple[int, int], ...]:
    if not needle or limit <= 0:
        return ()
    haystack = text.encode("utf-8")
    wanted = needle.encode("utf-8")
    if not case_sensitive:
        haystack = _ascii_fold(haystack)
        wanted = _ascii_fold(wanted)
    output: list[tuple[int, int]] = []
    offset = 0
    while offset <= len(haystack) and len(output) < limit:
        found = haystack.find(wanted, offset)
        if found < 0:
            break
        output.append((found, found + len(wanted)))
        offset = found + max(1, len(wanted))
    return tuple(output)


def _grapheme_at_byte(offsets: tuple[int, ...], byte: int) -> int:
    return bisect_left(offsets, byte)


def _bounded_text_bytes(value: str, maximum: int) -> str:
    used = 0
    output: list[str] = []
    for cluster in graphemes(value):
        width = len(cluster.encode("utf-8"))
        if used + width > maximum:
            break
        output.append(cluster)
        used += width
    return "".join(output)


def _one_line(
    value: str,
    *,
    parameter: str = "value",
    source: str = "avui.widgets.text_view._one_line",
    address: str | None = None,
) -> str:
    if not isinstance(value, str):
        raise _text_view_argument(
            "text view query text must be a string",
            parameter,
            source,
            address=address,
        )
    prefix: list[str] = []
    used = 0
    try:
        for character in value:
            encoded = character.encode("utf-8")
            if used + len(encoded) > _MAX_TEXT_QUERY_SCAN_BYTES:
                break
            prefix.append(character)
            used += len(encoded)
    except UnicodeEncodeError as error:
        raise _text_view_argument(
            "text view query text must contain valid Unicode",
            parameter,
            source,
            address=address,
            context={"maximum_scan_bytes": _MAX_TEXT_QUERY_SCAN_BYTES},
        ) from error
    flattened = sanitize("".join(prefix)).replace("\n", " ")
    return _bounded_text_bytes(flattened, MAX_TEXT_SEARCH_BYTES)


def _normalize_wrap(value: str) -> str:
    try:
        TextWrap(value)
    except ValueError as error:
        raise PropertyError("text-view.wrap: expected none, char, or word") from error
    return value


def _normalize_align(value: str) -> str:
    try:
        TextAlign(value)
    except ValueError as error:
        raise PropertyError(
            "text-view.align: expected left, center, or right"
        ) from error
    return value


def _view_config(config: WidgetConfig) -> WidgetConfig:
    if not isinstance(config, WidgetConfig):
        raise _text_view_argument(
            "TextView requires a WidgetConfig",
            "config",
            "avui.widgets.TextView",
        )
    return replace(
        config,
        type_name="TextView" if config.type_name == "Widget" else config.type_name,
        style_role=config.style_role or "text-view",
        focusable=True,
    )


@dataclass(frozen=True, slots=True)
class TextLocation:
    line_id: int = 0
    grapheme: int = 0

    def __post_init__(self) -> None:
        source = "avui.widgets.TextLocation"
        _bounded_nonnegative(self.line_id, "line_id", source, _MAX_UNSIGNED_64)
        _bounded_nonnegative(self.grapheme, "grapheme", source, _MAX_SIGNED_64)


@dataclass(frozen=True, slots=True)
class TextHighlightRule:
    name: str
    needle: str
    case_sensitive: bool = True

    def __post_init__(self) -> None:
        source = "avui.widgets.TextHighlightRule"
        if not isinstance(self.name, str) or not isinstance(self.needle, str):
            parameter = "name" if not isinstance(self.name, str) else "needle"
            raise _text_view_argument(
                "text highlight name and needle must be strings",
                parameter,
                source,
            )
        _one_line(self.needle, parameter="needle", source=source)
        if type(self.case_sensitive) is not bool:
            raise _text_view_argument(
                "text highlight case sensitivity must be a boolean",
                "case_sensitive",
                source,
            )


@dataclass(frozen=True, slots=True)
class TextDecorationSpan:
    grapheme_start: int
    grapheme_end: int
    style_part: str

    def __post_init__(self) -> None:
        source = "avui.widgets.TextDecorationSpan"
        _bounded_nonnegative(
            self.grapheme_start, "grapheme_start", source, _MAX_SIGNED_64
        )
        _bounded_nonnegative(self.grapheme_end, "grapheme_end", source, _MAX_SIGNED_64)
        if self.grapheme_start >= self.grapheme_end:
            raise _text_view_argument(
                "decoration span must be a non-empty ordered range",
                "grapheme_start/grapheme_end",
                source,
            )
        if not isinstance(self.style_part, str):
            raise _text_view_argument(
                "decoration span style part must be a string",
                "style_part",
                source,
            )


@dataclass(frozen=True, slots=True)
class TextLineDecoration:
    line_id: int
    line_class: str
    spans: tuple[TextDecorationSpan, ...] = ()

    def __post_init__(self) -> None:
        source = "avui.widgets.TextLineDecoration"
        _bounded_nonnegative(self.line_id, "line_id", source, _MAX_UNSIGNED_64)
        if not isinstance(self.line_class, str):
            raise _text_view_argument(
                "line decoration class must be a string",
                "line_class",
                source,
            )
        if not isinstance(self.spans, tuple) or any(
            not isinstance(span, TextDecorationSpan) for span in self.spans
        ):
            raise _text_view_argument(
                "line decoration spans must be a tuple of typed spans",
                "spans",
                source,
            )
        if len(self.spans) > MAX_TEXT_DECORATION_SPANS_PER_LINE:
            raise _text_view_argument(
                "line decoration spans exceed the per-line bound",
                "spans",
                source,
                context={"maximum_items": MAX_TEXT_DECORATION_SPANS_PER_LINE},
            )


@dataclass(frozen=True, slots=True)
class TextSearchMatch:
    line_id: int = 0
    grapheme_start: int = 0
    grapheme_end: int = 0

    def __post_init__(self) -> None:
        source = "avui.widgets.TextSearchMatch"
        _bounded_nonnegative(self.line_id, "line_id", source, _MAX_UNSIGNED_64)
        _bounded_nonnegative(
            self.grapheme_start,
            "grapheme_start",
            source,
            _MAX_SIGNED_64,
        )
        _bounded_nonnegative(
            self.grapheme_end,
            "grapheme_end",
            source,
            _MAX_SIGNED_64,
        )
        if self.grapheme_end < self.grapheme_start:
            raise _text_view_argument(
                "text search match grapheme range must be ordered",
                "grapheme_start/grapheme_end",
                source,
            )


@dataclass(frozen=True, slots=True)
class _Anchor:
    line_id: int
    wrap_row: int = 0


@dataclass(frozen=True, slots=True)
class _VisibleRow:
    line_index: int
    wrap_index: int
    row: WrappedTextRow


class TextView(DataWidget):
    """Virtualized read-only view over a bounded :class:`TextBuffer`."""

    def __init__(self, config: WidgetConfig, buffer: TextBuffer | None = None) -> None:
        if buffer is not None and not isinstance(buffer, TextBuffer):
            raise _text_view_argument(
                "text-view.buffer must be a TextBuffer",
                "buffer",
                "avui.widgets.TextView",
            )
        super().__init__(_view_config(config))
        self._buffer = TextBuffer() if buffer is None else buffer
        self._wrap_cache = TextWrapCache()
        self._defer_follow = False

        host = self.properties
        self._wrap = Property(
            host,
            "wrap",
            PropertyDeclaration(
                str,
                TextWrap.WORD.value,
                normalize=_normalize_wrap,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._align = Property(
            host,
            "align",
            PropertyDeclaration(
                str,
                TextAlign.LEFT.value,
                normalize=_normalize_align,
                invalidation=InvalidationClass.PAINT,
                config_eligible=True,
            ),
        )
        self._follow = Property(
            host,
            "follow",
            PropertyDeclaration(
                bool,
                False,
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._line_numbers = Property(
            host,
            "line_numbers",
            PropertyDeclaration(
                bool,
                False,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._parse_ansi = Property(
            host,
            "parse_ansi",
            PropertyDeclaration(
                bool,
                False,
                invalidation=InvalidationClass.PAINT,
                config_eligible=True,
            ),
        )
        self._selectable = Property(
            host,
            "selectable",
            PropertyDeclaration(
                bool,
                True,
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )

        self._wrap_value = TextWrap.WORD
        self._align_value = TextAlign.LEFT
        self._highlights: tuple[TextHighlightRule, ...] = ()
        self._line_decorations: dict[int, TextLineDecoration] = {}
        self._top_line_id = self._buffer.line(0).id
        self._top_wrap_row = 0
        self._horizontal_scroll = 0

        self._search_query = ""
        self._search_case_sensitive = False
        self._search_matches: tuple[TextSearchMatch, ...] = ()
        self._search_by_line: dict[int, tuple[tuple[int, TextSearchMatch], ...]] = {}
        self._current_match: int | None = None
        self._search_revision = self._buffer.revision
        self._search_truncated = False

        self._selection_anchor: TextLocation | None = None
        self._selection_cursor: TextLocation | None = None
        self._pointer_selecting = False

        self._commands: CommandRegistry | None = None
        self._router: EventRouter | None = None
        self._clipboard: ClipboardService | None = None
        from ._model_export import WidgetExportController

        self._export_controller = WidgetExportController()
        self._command_handlers: list[int] = []
        self._router_handlers: list[int] = []

        self.declare_interaction_dimension(
            "following", ("paused", "following"), "paused"
        )
        self.declare_interaction_dimension("selecting", ("idle", "selecting"), "idle")
        self.declare_persistence_field(
            PersistenceField(
                "scroll_anchor",
                "object",
                {"line_id": self._top_line_id, "wrap_row": 0},
                Sensitivity.PUBLIC,
            )
        )
        self.declare_persistence_field(
            PersistenceField("follow", "boolean", False, Sensitivity.PUBLIC)
        )

        self._wrap.add_observer(self._wrap_changed)
        self._align.add_observer(self._align_changed)
        self._follow.add_observer(self._follow_changed)
        self._line_numbers.add_observer(self._line_numbers_changed)
        self._selectable.add_observer(self._selectable_changed)

        owner = weakref.ref(self)

        def buffer_changed(change: TextBufferChange) -> None:
            selected = owner()
            if selected is not None:
                selected._note_buffer_change(change)

        self._buffer_observer = self._buffer.add_observer(buffer_changed)
        self._buffer_finalizer = weakref.finalize(
            self, self._buffer.remove_observer, self._buffer_observer
        )

    @property
    def wrap_property(self) -> Property[str]:
        return self._wrap

    @property
    def align_property(self) -> Property[str]:
        return self._align

    @property
    def follow_property(self) -> Property[bool]:
        return self._follow

    @property
    def line_numbers_property(self) -> Property[bool]:
        return self._line_numbers

    @property
    def parse_ansi_property(self) -> Property[bool]:
        return self._parse_ansi

    @property
    def selectable_property(self) -> Property[bool]:
        return self._selectable

    @property
    def wrap(self) -> TextWrap:
        return self._wrap_value

    def set_wrap(self, value: TextWrap) -> bool:
        if not isinstance(value, TextWrap):
            raise self._public_argument_failure(
                "set_wrap",
                "value",
                "text view wrap must be a TextWrap",
            )
        return self._wrap.set(value.value)

    @property
    def align(self) -> TextAlign:
        return self._align_value

    def set_align(self, value: TextAlign) -> bool:
        if not isinstance(value, TextAlign):
            raise self._public_argument_failure(
                "set_align",
                "value",
                "text view alignment must be a TextAlign",
            )
        return self._align.set(value.value)

    @property
    def following(self) -> bool:
        return self._follow.get()

    def set_follow(self, value: bool) -> bool:
        return self._follow.set(value)

    @property
    def line_numbers(self) -> bool:
        return self._line_numbers.get()

    def set_line_numbers(self, value: bool) -> bool:
        return self._line_numbers.set(value)

    @property
    def parse_ansi(self) -> bool:
        return self._parse_ansi.get()

    def set_parse_ansi(self, value: bool) -> bool:
        return self._parse_ansi.set(value)

    @property
    def selectable(self) -> bool:
        return self._selectable.get()

    def set_selectable(self, value: bool) -> bool:
        return self._selectable.set(value)

    @property
    def buffer(self) -> TextBuffer:
        return self._buffer

    def set_text(self, value: str | bytes) -> None:
        self._write_buffer(value, replace=True)

    def append_bytes(self, value: str | bytes) -> None:
        self._write_buffer(value, replace=False)

    def _write_buffer(self, value: str | bytes, *, replace: bool) -> None:
        # Keep every invalidation but compute the final wrap only once.
        previous = self._defer_follow
        revision = self._buffer.revision
        self._defer_follow = True
        try:
            if replace:
                self._buffer.set_text(value)
            else:
                self._buffer.append_bytes(value)
        finally:
            self._defer_follow = previous
        if not previous and self.following and self._buffer.revision != revision:
            self._scroll_to_bottom()

    def finish_stream(self) -> None:
        self._buffer.finish_stream()

    @property
    def export_text(self) -> str:
        return self._buffer.text

    @property
    def highlights(self) -> tuple[TextHighlightRule, ...]:
        return self._highlights

    @property
    def scroll_line_id(self) -> int:
        return self._top_line_id

    @property
    def scroll_wrap_row(self) -> int:
        return self._top_wrap_row

    @property
    def horizontal_scroll(self) -> int:
        return self._horizontal_scroll

    @property
    def scroll_line(self) -> int:
        return self._line_index(self._top_line_id) or 0

    @property
    def scroll_anchor(self) -> dict[str, int]:
        return {"lineId": self._top_line_id, "wrapRow": self._top_wrap_row}

    def capture_persistence_field(self, key: str) -> JsonValue:
        if key == "scroll_anchor":
            return {
                "line_id": self._top_line_id,
                "wrap_row": self._top_wrap_row,
            }
        return super().capture_persistence_field(key)

    def restore_persistence_field(self, key: str, value: JsonValue) -> None:
        if key == "scroll_anchor":
            if not isinstance(value, dict):
                raise WidgetError(
                    translate(
                        "widget.persistence.invalid_scroll_anchor",
                        widget=Argument.text("text-view"),
                    )
                )
            line_id = value.get("line_id")
            wrap_row = value.get("wrap_row")
            if (
                not isinstance(line_id, int)
                or isinstance(line_id, bool)
                or not isinstance(wrap_row, int)
                or isinstance(wrap_row, bool)
                or line_id < 0
                or wrap_row < 0
            ):
                raise WidgetError(
                    translate(
                        "widget.persistence.invalid_scroll_anchor",
                        widget=Argument.text("text-view"),
                    )
                )
            anchor = self._normalized_anchor(_Anchor(line_id, wrap_row))
            self._top_line_id = anchor.line_id
            self._top_wrap_row = anchor.wrap_row
            self.mark_invalidated(InvalidationClass.PAINT)
            return
        super().restore_persistence_field(key, value)

    @property
    def search_query(self) -> str:
        return self._search_query

    @property
    def current_match_index(self) -> int | None:
        self._ensure_search_current()
        return self._current_match

    def _wrap_changed(self, _old: str, value: str) -> None:
        self._wrap_value = TextWrap(value)
        if self._wrap_value is not TextWrap.NONE:
            self._horizontal_scroll = 0
        self._prepare_wrap_cache()
        anchor = self._normalized_anchor(_Anchor(self._top_line_id, self._top_wrap_row))
        self._top_line_id = anchor.line_id
        self._top_wrap_row = anchor.wrap_row

    def _align_changed(self, _old: str, value: str) -> None:
        self._align_value = TextAlign(value)

    def _follow_changed(self, previous: bool, value: bool) -> None:
        self.set_interaction("following", "following" if value else "paused")
        if value:
            self._scroll_to_bottom()
        if self.mounted and previous != value:
            self.emit_event(
                "view.follow_resumed" if value else "view.follow_paused",
                {
                    "line_id": self._top_line_id,
                    "wrap_row": self._top_wrap_row,
                },
            )

    def _line_numbers_changed(self, _old: bool, _value: bool) -> None:
        self._prepare_wrap_cache()
        if self.following:
            self._scroll_to_bottom()

    def _selectable_changed(self, _old: bool, value: bool) -> None:
        if not value:
            self.clear_selection()

    @staticmethod
    def _valid_highlight_name(name: str) -> bool:
        return _valid_style_part(name)

    def set_highlights(self, rules: Sequence[TextHighlightRule]) -> bool:
        if isinstance(rules, (str, bytes)) or not isinstance(rules, Sequence):
            raise self._public_argument_failure(
                "set_highlights",
                "rules",
                "text view highlights must be a sequence of TextHighlightRule values",
            )
        typed_rules: list[TextHighlightRule] = []
        try:
            for index, rule in enumerate(rules):
                if index >= MAX_TEXT_HIGHLIGHT_RULES:
                    raise WidgetError(
                        "text-view.highlight: at most "
                        f"{MAX_TEXT_HIGHLIGHT_RULES} rules are allowed"
                    )
                if not isinstance(rule, TextHighlightRule):
                    raise self._public_argument_failure(
                        "set_highlights",
                        "rules",
                        "text view highlights must contain TextHighlightRule values",
                    )
                typed_rules.append(rule)
        except (ArgumentError, WidgetError):
            raise
        except Exception as error:
            raise self._public_argument_failure(
                "set_highlights",
                "rules",
                "text view highlights could not be read safely",
            ) from error
        names: set[str] = set()
        normalized: list[TextHighlightRule] = []
        for rule in typed_rules:
            if not self._valid_highlight_name(rule.name):
                raise WidgetError(
                    "text-view.highlight: name must use ASCII identifier characters"
                )
            needle = _one_line(
                rule.needle,
                parameter="rules",
                source="avui.widgets.text_view.TextView.set_highlights",
                address=self.address,
            )
            if not needle:
                raise WidgetError("text-view.highlight: needle must not be empty")
            if rule.name in names:
                raise WidgetError("text-view.highlight: names must be unique")
            names.add(rule.name)
            normalized.append(TextHighlightRule(rule.name, needle, rule.case_sensitive))
        selected = tuple(normalized)
        if selected == self._highlights:
            return False
        self._highlights = selected
        self.mark_invalidated(InvalidationClass.STYLE)
        return True

    @property
    def line_decorations(self) -> Mapping[int, TextLineDecoration]:
        return dict(self._line_decorations)

    def set_line_decorations(self, decorations: Sequence[TextLineDecoration]) -> bool:
        if isinstance(decorations, (str, bytes)) or not isinstance(
            decorations, Sequence
        ):
            raise self._public_argument_failure(
                "set_line_decorations",
                "decorations",
                "text line decorations must be a sequence of typed values",
            )
        typed_decorations: list[TextLineDecoration] = []
        try:
            for index, item in enumerate(decorations):
                if index >= MAX_TEXT_LINE_DECORATIONS:
                    raise WidgetError(
                        "text-view.decorations: at most "
                        f"{MAX_TEXT_LINE_DECORATIONS} lines are allowed"
                    )
                if not isinstance(item, TextLineDecoration):
                    raise self._public_argument_failure(
                        "set_line_decorations",
                        "decorations",
                        "text line decorations must contain typed values",
                    )
                typed_decorations.append(item)
        except (ArgumentError, WidgetError):
            raise
        except Exception as error:
            raise self._public_argument_failure(
                "set_line_decorations",
                "decorations",
                "text line decorations could not be read safely",
            ) from error
        selected: dict[int, TextLineDecoration] = {}
        for decoration in typed_decorations:
            line = self._buffer.find_line(decoration.line_id)
            if line is None or not self._valid_highlight_name(decoration.line_class):
                raise WidgetError(
                    "text-view.decorations: requires a retained line and valid class"
                )
            if len(decoration.spans) > MAX_TEXT_DECORATION_SPANS_PER_LINE:
                raise WidgetError("text-view.decorations: too many spans on one line")
            count = grapheme_count(self._buffer.plain_line(line))
            for span in decoration.spans:
                if (
                    not self._valid_highlight_name(span.style_part)
                    or span.grapheme_end > count
                ):
                    raise WidgetError(
                        "text-view.decorations: span exceeds the retained line"
                    )
            if decoration.line_id in selected:
                raise WidgetError(
                    "text-view.decorations: line identities must be unique"
                )
            selected[decoration.line_id] = decoration
        if selected == self._line_decorations:
            return False
        self._line_decorations = selected
        self.mark_invalidated(InvalidationClass.STYLE)
        return True

    def clear_line_decorations(self) -> bool:
        if not self._line_decorations:
            return False
        self._line_decorations.clear()
        self.mark_invalidated(InvalidationClass.STYLE)
        return True

    def _line_index(self, line_id: int) -> int | None:
        return self._buffer.find_line(line_id)

    def _gutter_width(self) -> int:
        return len(str(self._buffer.size)) + 1 if self.line_numbers else 0

    def _text_width(self) -> int:
        return max(0, self.content_rect.size.width - self._gutter_width())

    def _prepare_wrap_cache(self) -> None:
        self._wrap_cache.set_layout(self._wrap_value, self._text_width())

    def _wrapped_rows(self, index: int) -> tuple[WrappedTextRow, ...]:
        line = self._buffer.line(index)
        if type(self._buffer) is TextBuffer:
            return self._wrap_cache.rows(line)
        return self._wrap_cache.rows(line, self._buffer.plain_line(index))

    def _normalized_anchor(self, anchor: _Anchor) -> _Anchor:
        self._prepare_wrap_cache()
        index = self._line_index(anchor.line_id)
        if index is None:
            index = 0
            anchor = _Anchor(self._buffer.line(0).id)
        rows = self._wrapped_rows(index)
        return _Anchor(anchor.line_id, min(anchor.wrap_row, len(rows) - 1))

    def _step_anchor(self, anchor: _Anchor, direction: int) -> tuple[_Anchor, bool]:
        anchor = self._normalized_anchor(anchor)
        index = self._line_index(anchor.line_id)
        assert index is not None
        if direction > 0:
            rows = self._wrapped_rows(index)
            if anchor.wrap_row + 1 < len(rows):
                return _Anchor(anchor.line_id, anchor.wrap_row + 1), True
            if index + 1 >= self._buffer.size:
                return anchor, False
            return _Anchor(self._buffer.line(index + 1).id), True
        if anchor.wrap_row > 0:
            return _Anchor(anchor.line_id, anchor.wrap_row - 1), True
        if index == 0:
            return anchor, False
        previous = index - 1
        rows = self._wrapped_rows(previous)
        return _Anchor(self._buffer.line(previous).id, len(rows) - 1), True

    def _visible_rows(self) -> tuple[_VisibleRow, ...]:
        height = max(0, self.content_rect.size.height)
        if height == 0 or self._text_width() == 0:
            return ()
        output: list[_VisibleRow] = []
        anchor = self._normalized_anchor(_Anchor(self._top_line_id, self._top_wrap_row))
        while len(output) < height:
            index = self._line_index(anchor.line_id)
            if index is None:
                break
            rows = self._wrapped_rows(index)
            if anchor.wrap_row < len(rows):
                output.append(
                    _VisibleRow(index, anchor.wrap_row, rows[anchor.wrap_row])
                )
            anchor, moved = self._step_anchor(anchor, 1)
            if not moved:
                break
        return tuple(output)

    def _at_bottom(self) -> bool:
        rows = self._visible_rows()
        if not rows:
            return True
        last = rows[-1]
        if last.line_index + 1 != self._buffer.size:
            return False
        wrapped = self._wrapped_rows(last.line_index)
        return last.wrap_index + 1 >= len(wrapped)

    def _scroll_to_bottom(self) -> None:
        self._prepare_wrap_cache()
        last = self._buffer.size - 1
        rows = self._wrapped_rows(last)
        anchor = _Anchor(self._buffer.line(last).id, len(rows) - 1)
        height = max(1, self.content_rect.size.height)
        for _ in range(min(height - 1, _MAX_SCROLL_STEPS)):
            anchor, moved = self._step_anchor(anchor, -1)
            if not moved:
                break
        self._top_line_id = anchor.line_id
        self._top_wrap_row = anchor.wrap_row

    def scroll_rows(self, delta: int, user: bool = True) -> bool:
        delta = _signed_64(
            delta,
            "delta",
            "avui.widgets.text_view.TextView.scroll_rows",
            self.address,
        )
        if type(user) is not bool:
            raise self._public_argument_failure(
                "scroll_rows",
                "user",
                "text view user scroll flag must be a boolean",
            )
        requested = abs(delta)
        if requested > _MAX_SCROLL_STEPS:
            return self.scroll_document(delta > 0, user)
        anchor = _Anchor(self._top_line_id, self._top_wrap_row)
        moved = False
        direction = -1 if delta < 0 else 1
        for _ in range(requested):
            anchor, stepped = self._step_anchor(anchor, direction)
            if not stepped:
                break
            moved = True
        if not moved:
            if user and delta > 0 and self._at_bottom():
                self.set_follow(True)
            return False
        self._top_line_id = anchor.line_id
        self._top_wrap_row = anchor.wrap_row
        if user and delta < 0:
            self.set_follow(False)
        elif user and delta > 0 and self._at_bottom():
            self.set_follow(True)
        self.mark_invalidated(InvalidationClass.PAINT)
        return True

    def scroll_pages(self, pages: int, user: bool = True) -> bool:
        pages = _signed_64(
            pages,
            "pages",
            "avui.widgets.text_view.TextView.scroll_pages",
            self.address,
        )
        if type(user) is not bool:
            raise self._public_argument_failure(
                "scroll_pages",
                "user",
                "text view user scroll flag must be a boolean",
            )
        page = max(1, self.content_rect.size.height - 1)
        delta = pages * page
        if delta > _MAX_SIGNED_64:
            delta = _MAX_SIGNED_64
        elif delta < -(2**63):
            delta = -(2**63)
        return self.scroll_rows(delta, user)

    def scroll_document(self, end: bool, user: bool = True) -> bool:
        if type(end) is not bool or type(user) is not bool:
            parameter = "end" if type(end) is not bool else "user"
            raise self._public_argument_failure(
                "scroll_document",
                parameter,
                "text view document scroll flags must be booleans",
            )
        before = _Anchor(self._top_line_id, self._top_wrap_row)
        if end:
            self._scroll_to_bottom()
            if user:
                self.set_follow(True)
        else:
            self._top_line_id = self._buffer.line(0).id
            self._top_wrap_row = 0
            if user:
                self.set_follow(False)
        moved = before != _Anchor(self._top_line_id, self._top_wrap_row)
        if moved:
            self.mark_invalidated(InvalidationClass.PAINT)
        return moved

    def scroll_horizontal(self, cells: int) -> bool:
        cells = _signed_64(
            cells,
            "cells",
            "avui.widgets.text_view.TextView.scroll_horizontal",
            self.address,
        )
        if self._wrap_value is not TextWrap.NONE or cells == 0:
            return False
        current = self._horizontal_scroll
        next_value = min(max(current + cells, 0), _MAX_UNSIGNED_32)
        if next_value == current:
            return False
        self._horizontal_scroll = next_value
        self.mark_invalidated(InvalidationClass.PAINT)
        return True

    def scroll_to_line(self, line: int, column: int = 0) -> None:
        if type(line) is not int or not 0 <= line <= _MAX_SIGNED_64:
            raise self._public_argument_failure(
                "scroll_to_line",
                "line",
                "text-view scroll line is outside its supported range",
            )
        if type(column) is not int or not 0 <= column <= _MAX_SCROLL_COLUMN:
            raise self._public_argument_failure(
                "scroll_to_line",
                "column",
                "text-view scroll column is outside its supported range",
            )
        selected = min(line, self._buffer.size - 1)
        self._top_line_id = self._buffer.line(selected).id
        self._top_wrap_row = 0
        self.scroll_horizontal(column - self._horizontal_scroll)
        if self._wrap_value is not TextWrap.NONE:
            self._horizontal_scroll = 0
        if self._follow.get():
            self.set_follow(False)
        self.mark_invalidated(InvalidationClass.PAINT)

    def scroll_to_anchor(self, anchor: object, column: int = 0) -> bool:
        if type(column) is not int or not 0 <= column <= _MAX_SCROLL_COLUMN:
            raise self._public_argument_failure(
                "scroll_to_anchor",
                "column",
                "text-view scroll column is outside its supported range",
            )
        if (
            type(anchor) is not dict
            or set(anchor) != {"lineId", "wrapRow"}
            or type(anchor["lineId"]) is not int
            or anchor["lineId"] < 0
            or anchor["lineId"] >= 2**64
            or type(anchor["wrapRow"]) is not int
            or not 0 <= anchor["wrapRow"] <= _MAX_SIGNED_64
        ):
            return False
        if self._line_index(anchor["lineId"]) is None:
            return False
        normalized = self._normalized_anchor(
            _Anchor(anchor["lineId"], anchor["wrapRow"])
        )
        self._top_line_id = normalized.line_id
        self._top_wrap_row = normalized.wrap_row
        self.scroll_horizontal(column - self._horizontal_scroll)
        if self._wrap_value is not TextWrap.NONE:
            self._horizontal_scroll = 0
        if self._follow.get():
            self.set_follow(False)
        self.mark_invalidated(InvalidationClass.PAINT)
        return True

    def _scrollable_content(self) -> bool:
        viewport = max(0, self.content_rect.size.height)
        self._prepare_wrap_cache()
        rows = 0
        width = self._text_width()
        for index in range(self._buffer.size):
            rows += len(self._wrapped_rows(index))
            if rows > viewport or (
                self._wrap_value is TextWrap.NONE and display_width(self._buffer.plain_line(index)) > width
            ):
                return True
        return False

    def _selection_is_retained(self) -> bool:
        return (
            self._selection_anchor is None
            or self._selection_cursor is None
            or (
                self._line_index(self._selection_anchor.line_id) is not None
                and self._line_index(self._selection_cursor.line_id) is not None
            )
        )

    def _note_buffer_change(self, change: TextBufferChange) -> None:
        if change.kind is TextBufferChangeKind.RESET:
            self._wrap_cache.clear()
            self._top_line_id = self._buffer.line(0).id
            self._top_wrap_row = 0
            self._horizontal_scroll = 0
            self.clear_selection()
        elif change.kind is TextBufferChangeKind.LINE_MUTATED:
            self._wrap_cache.invalidate_line(change.line_id)
        elif change.kind is TextBufferChangeKind.LINE_ERASED:
            self._wrap_cache.invalidate_line(change.line_id)
            anchor = self._normalized_anchor(
                _Anchor(self._top_line_id, self._top_wrap_row)
            )
            self._top_line_id = anchor.line_id
            self._top_wrap_row = anchor.wrap_row
        elif change.kind is TextBufferChangeKind.LINES_EVICTED:
            self._wrap_cache.retain_lines(
                {self._buffer.line(index).id for index in range(self._buffer.size)}
            )
            anchor = self._normalized_anchor(
                _Anchor(self._top_line_id, self._top_wrap_row)
            )
            self._top_line_id = anchor.line_id
            self._top_wrap_row = anchor.wrap_row
        if change.kind in _DECORATION_DEATH_KINDS:
            self._line_decorations = {
                line_id: decoration
                for line_id, decoration in self._line_decorations.items()
                if self._buffer.find_line(line_id) is not None
            }
        if not self._selection_is_retained():
            self.clear_selection()
        self._search_revision = -1
        if not self._defer_follow and self.following:
            self._scroll_to_bottom()
        self.mark_invalidated(InvalidationClass.MEASURE)

    def _rebuild_search(self) -> None:
        matches: list[TextSearchMatch] = []
        by_line: dict[int, list[tuple[int, TextSearchMatch]]] = {}
        self._search_truncated = False
        if self._search_query:
            for line_index in range(self._buffer.size):
                line_text = self._buffer.plain_line(line_index)
                clusters = grapheme_clusters(line_text)
                offsets = tuple(cluster.byte_offset for cluster in clusters)
                remaining = MAX_TEXT_SEARCH_MATCHES - len(matches)
                for begin, end in _find_occurrences(
                    line_text,
                    self._search_query,
                    self._search_case_sensitive,
                    remaining,
                ):
                    match = TextSearchMatch(
                        self._buffer.line(line_index).id,
                        _grapheme_at_byte(offsets, begin),
                        _grapheme_at_byte(offsets, end),
                    )
                    match_index = len(matches)
                    matches.append(match)
                    by_line.setdefault(match.line_id, []).append((match_index, match))
                if len(matches) == MAX_TEXT_SEARCH_MATCHES:
                    self._search_truncated = True
                    break
        self._search_matches = tuple(matches)
        self._search_by_line = {
            line_id: tuple(values) for line_id, values in by_line.items()
        }
        self._search_revision = self._buffer.revision
        if not matches:
            self._current_match = None
        elif self._current_match is None or self._current_match >= len(matches):
            self._current_match = 0

    def _ensure_search_current(self) -> None:
        if self._search_revision != self._buffer.revision:
            self._rebuild_search()

    @property
    def search_match_count(self) -> int:
        self._ensure_search_current()
        return len(self._search_matches)

    def _jump_to_match(self, index: int) -> bool:
        self._ensure_search_current()
        if not 0 <= index < len(self._search_matches):
            return False
        self._current_match = index
        match = self._search_matches[index]
        line = self._line_index(match.line_id)
        if line is None:
            self._rebuild_search()
            return False
        self._prepare_wrap_cache()
        rows = self._wrapped_rows(line)
        wrap_row = len(rows) - 1
        for row_index, row in enumerate(rows):
            if row.grapheme_start <= match.grapheme_start < row.grapheme_end:
                wrap_row = row_index
                break
        self._top_line_id = match.line_id
        self._top_wrap_row = wrap_row
        self.set_follow(False)
        self.mark_invalidated(InvalidationClass.PAINT)
        return True

    def _announce_search(self) -> None:
        if not self.mounted:
            return
        self.emit_event(
            "view.searched",
            {
                "query": self._search_query,
                "match_count": len(self._search_matches),
                "current": (
                    None if self._current_match is None else self._current_match + 1
                ),
                "truncated": self._search_truncated,
            },
        )

    def search(self, query: str, case_sensitive: bool = False) -> bool:
        if not isinstance(query, str):
            raise self._public_argument_failure(
                "search",
                "query",
                "text view search query must be a string",
            )
        if type(case_sensitive) is not bool:
            raise self._public_argument_failure(
                "search",
                "case_sensitive",
                "text view search case flag must be a boolean",
            )
        self._search_query = _one_line(
            query,
            parameter="query",
            source="avui.widgets.text_view.TextView.search",
            address=self.address,
        )
        self._search_case_sensitive = case_sensitive
        self._current_match = None
        self._rebuild_search()
        found = bool(self._search_matches)
        if found:
            self._jump_to_match(0)
        self._announce_search()
        self.mark_invalidated(InvalidationClass.SEMANTICS)
        return found

    def search_next(self) -> bool:
        self._ensure_search_current()
        if not self._search_matches:
            self._announce_search()
            return False
        next_match = (
            0
            if self._current_match is None
            else (self._current_match + 1) % len(self._search_matches)
        )
        jumped = self._jump_to_match(next_match)
        self._announce_search()
        return jumped

    def search_previous(self) -> bool:
        self._ensure_search_current()
        if not self._search_matches:
            self._announce_search()
            return False
        previous = (
            len(self._search_matches) - 1
            if self._current_match is None or self._current_match == 0
            else self._current_match - 1
        )
        jumped = self._jump_to_match(previous)
        self._announce_search()
        return jumped

    def _location_less(self, left: TextLocation, right: TextLocation) -> bool:
        left_line = self._line_index(left.line_id)
        right_line = self._line_index(right.line_id)
        if left_line is None or right_line is None:
            return left.line_id < right.line_id
        return left_line < right_line or (
            left_line == right_line and left.grapheme < right.grapheme
        )

    @property
    def has_selection(self) -> bool:
        return (
            self.selectable
            and self._selection_anchor is not None
            and self._selection_cursor is not None
            and self._selection_anchor != self._selection_cursor
            and self._line_index(self._selection_anchor.line_id) is not None
            and self._line_index(self._selection_cursor.line_id) is not None
        )

    @property
    def selection(self) -> tuple[TextLocation, TextLocation]:
        if self._selection_anchor is None or self._selection_cursor is None:
            first = TextLocation(self._buffer.line(0).id)
            return first, first
        if self._location_less(self._selection_cursor, self._selection_anchor):
            return self._selection_cursor, self._selection_anchor
        return self._selection_anchor, self._selection_cursor

    def set_selection(self, start: TextLocation, end: TextLocation) -> bool:
        if not isinstance(start, TextLocation) or not isinstance(end, TextLocation):
            parameter = "start" if not isinstance(start, TextLocation) else "end"
            raise self._public_argument_failure(
                "set_selection",
                parameter,
                "text view selection requires TextLocation values",
            )
        if not self.selectable:
            raise WidgetError("text-view.selection: selection is disabled")
        start_line = self._line_index(start.line_id)
        end_line = self._line_index(end.line_id)
        if (
            start_line is None
            or end_line is None
            or start.grapheme > grapheme_count(self._buffer.plain_line(start_line))
            or end.grapheme > grapheme_count(self._buffer.plain_line(end_line))
            or self._location_less(end, start)
        ):
            raise WidgetError("text-view.selection: range is invalid or unavailable")
        if start == end:
            changed = self.has_selection
            self.clear_selection()
            return changed
        if self._selection_anchor == start and self._selection_cursor == end:
            return False
        self._selection_anchor = start
        self._selection_cursor = end
        self._pointer_selecting = False
        self.set_interaction("selecting", "selecting")
        self.mark_invalidated(InvalidationClass.PAINT)
        return True

    def clear_selection(self) -> None:
        self._selection_anchor = None
        self._selection_cursor = None
        self._pointer_selecting = False
        self.set_interaction("selecting", "idle")
        self.mark_invalidated(InvalidationClass.PAINT)

    def _line_slice(self, line: int, begin: int, end: int) -> str:
        parts = graphemes(self._buffer.plain_line(line))
        return "".join(parts[min(begin, len(parts)) : min(end, len(parts))])

    @property
    def selected_text(self) -> str:
        if not self.has_selection:
            return ""
        start, end = self.selection
        first = self._line_index(start.line_id)
        last = self._line_index(end.line_id)
        assert first is not None and last is not None
        output: list[str] = []
        for line in range(first, last + 1):
            count = grapheme_count(self._buffer.plain_line(line))
            begin = start.grapheme if line == first else 0
            finish = end.grapheme if line == last else count
            output.append(self._line_slice(line, begin, finish))
        return "\n".join(output)

    def copy_selection(self) -> bool:
        if not self.has_selection or self._clipboard is None:
            detail = (
                "clipboard is unavailable"
                if self._clipboard is None
                else "selection is empty"
            )
            self._diagnose(self._command_error("copy", detail))
            return False
        try:
            copied = self._clipboard.write(self.selected_text)
        except Exception:
            copied = False
        if type(copied) is not bool or not copied:
            self._diagnose(self._command_error("copy", "clipboard write failed"))
            return False
        return True

    def _row_text_x(self, row: _VisibleRow) -> int:
        left = self.content_rect.origin.x + self._gutter_width()
        if self._wrap_value is TextWrap.NONE and self._horizontal_scroll:
            return left
        available = self._text_width()
        used = min(display_width(row.row.text), available)
        if self._align_value is TextAlign.CENTER:
            return left + (available - used) // 2
        if self._align_value is TextAlign.RIGHT:
            return left + available - used
        return left

    def _location_at(self, point: Point) -> TextLocation | None:
        if not self.selectable or not self.content_rect.contains_point(point):
            return None
        rows = self._visible_rows()
        row_index = point.y - self.content_rect.origin.y
        if not 0 <= row_index < len(rows):
            return None
        row = rows[row_index]
        parts = graphemes(self._buffer.plain_line(row.line_index))
        clicked = point.x - self._row_text_x(row)
        if self._wrap_value is TextWrap.NONE:
            clicked += self._horizontal_scroll
        if clicked <= 0:
            return TextLocation(
                self._buffer.line(row.line_index).id,
                row.row.grapheme_start,
            )
        cell = 0
        for index in range(row.row.grapheme_start, row.row.grapheme_end):
            width = max(1, grapheme_width(parts[index]))
            if clicked < cell + width:
                return TextLocation(
                    self._buffer.line(row.line_index).id,
                    index + 1 if clicked - cell >= (width + 1) // 2 else index,
                )
            cell += width
        return TextLocation(
            self._buffer.line(row.line_index).id,
            row.row.grapheme_end,
        )

    def _line_base_style(self, line_id: int) -> Style:
        """Allow a projection to style a line before highlighting and selection."""
        return self.resolved_style()

    def _line_paint(self, line_index: int) -> tuple[tuple[str, ...], list[Style]]:
        source = self._buffer.line(line_index)
        base = self._line_base_style(source.id)
        decoration = self._line_decorations.get(source.id)
        if decoration is not None:
            base = base.merge(self.resolved_part_style(f"line-{decoration.line_class}"))
        styled = sanitize_sgr(source.bytes, base) if self.parse_ansi else None
        value = (
            styled.text
            if styled is not None
            else self._buffer.plain_line(line_index)
        )
        clusters = grapheme_clusters(value)
        parts = graphemes(value)
        offsets = tuple(cluster.byte_offset for cluster in clusters)
        styles = [base for _ in parts]

        if styled is not None:
            for span in styled.spans:
                begin = _grapheme_at_byte(offsets, span.byte_offset)
                end = _grapheme_at_byte(offsets, span.byte_offset + span.byte_length)
                for index in range(begin, min(end, len(styles))):
                    styles[index] = span.style

        for rule in self._highlights:
            rule_style = self.resolved_part_style(f"highlight-{rule.name}")
            for begin_byte, end_byte in _find_occurrences(
                value,
                rule.needle,
                rule.case_sensitive,
                DEFAULT_TEXT_LINE_BYTES + 1,
            ):
                begin = _grapheme_at_byte(offsets, begin_byte)
                end = _grapheme_at_byte(offsets, end_byte)
                for index in range(begin, min(end, len(styles))):
                    styles[index] = styles[index].merge(rule_style)

        if decoration is not None:
            for decoration_span in decoration.spans:
                span_style = self.resolved_part_style(
                    f"span-{decoration_span.style_part}"
                )
                for index in range(
                    decoration_span.grapheme_start,
                    min(decoration_span.grapheme_end, len(styles)),
                ):
                    styles[index] = styles[index].merge(span_style)

        self._ensure_search_current()
        match_style = self.resolved_part_style("match")
        match_style = replace(match_style, attrs=match_style.attrs | Attr.UNDERLINE)
        for match_index, match in self._search_by_line.get(source.id, ()):
            effective = match_style
            if self._current_match == match_index:
                effective = replace(effective, attrs=effective.attrs | Attr.REVERSE)
            for index in range(
                match.grapheme_start,
                min(match.grapheme_end, len(styles)),
            ):
                styles[index] = styles[index].merge(effective)

        if self.has_selection:
            selection_start, selection_end = self.selection
            first = self._line_index(selection_start.line_id)
            last = self._line_index(selection_end.line_id)
            assert first is not None and last is not None
            if first <= line_index <= last:
                begin = selection_start.grapheme if line_index == first else 0
                finish = (
                    selection_end.grapheme if line_index == last else len(parts)
                )
                selected = self.resolved_part_style("selection")
                selected = replace(selected, attrs=selected.attrs | Attr.REVERSE)
                for index in range(begin, min(finish, len(styles))):
                    styles[index] = styles[index].merge(selected)
        return parts, styles

    def _paint_row(
        self, painter: Painter, row: _VisibleRow, y: int, parts: tuple[str, ...], styles: list[Style],
    ) -> None:
        if self.line_numbers and row.wrap_index == 0:
            number = str(row.line_index + 1)
            gutter = self._gutter_width()
            origin = Point(
                self.content_rect.origin.x + max(0, gutter - 1 - len(number)),
                y,
            )
            line_style = self.resolved_part_style("line-number")
            line_style = replace(line_style, attrs=line_style.attrs | Attr.DIM)
            painter.write_text(origin, number, line_style)

        x = self._row_text_x(row)
        row_cell = 0
        skip = self._horizontal_scroll if self._wrap_value is TextWrap.NONE else 0
        right = self.content_rect.right
        for index in range(row.row.grapheme_start, row.row.grapheme_end):
            width = max(1, grapheme_width(parts[index]))
            if row_cell + width <= skip:
                row_cell += width
                continue
            if row_cell < skip:
                row_cell += width
                continue
            draw_x = x + row_cell - skip
            if draw_x + width > right:
                break
            painter.write_text(Point(draw_x, y), parts[index], styles[index])
            row_cell += width

    def paint_content(self, painter: Painter) -> None:
        content = self.content_rect
        if content.empty:
            return
        painter.fill(content, self.resolved_style())
        line_index = -1
        parts: tuple[str, ...] = ()
        styles: list[Style] = []
        for row_index, row in enumerate(self._visible_rows()):
            # A wrapped source line keeps the same graphemes and style spans
            # for consecutive rows in this paint, including when scrolled.
            if row.line_index != line_index:
                line_index = row.line_index
                parts, styles = self._line_paint(line_index)
            self._paint_row(painter, row, content.origin.y + row_index, parts, styles)

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        del context
        return available

    def on_arrange(self, context: LayoutContext, content: Rect) -> None:
        del context, content
        self._prepare_wrap_cache()
        anchor = self._normalized_anchor(_Anchor(self._top_line_id, self._top_wrap_row))
        self._top_line_id = anchor.line_id
        self._top_wrap_row = anchor.wrap_row
        if self.following:
            self._scroll_to_bottom()

    @property
    def style_parts(self) -> tuple[str, ...]:
        dynamic = {
            f"line-{decoration.line_class}"
            for decoration in self._line_decorations.values()
        }
        dynamic.update(
            f"span-{span.style_part}"
            for decoration in self._line_decorations.values()
            for span in decoration.spans
        )
        return (
            "line-number",
            "match",
            "selection",
            *(f"highlight-{rule.name}" for rule in self._highlights),
            *sorted(dynamic),
        )

    def on_enter_presentation_state(self, state: PresentationState) -> None:
        if state is PresentationState.EMPTY:
            self.clear_selection()

    @staticmethod
    def _command_error(action: str, detail: str) -> str:
        return f"text-view.{action}: {detail}"

    def _diagnose(self, message: str) -> None:
        if self.tree is not None:
            self.tree.diagnose(message)

    def _register_commands(self) -> None:
        if self._commands is None:
            return
        from avui.persistence.export import ExportDataset

        from ._model_export import MODEL_EXPORT_COMMAND_SCHEMA

        commands = self._commands
        definitions = (
            (
                "view.scroll_line",
                "Scroll text by rows",
                (ArgField("delta", ArgKind.INTEGER, required=True),),
            ),
            (
                "view.scroll_to",
                "Scroll text to a position",
                (
                    ArgField("offset", ArgKind.OBJECT),
                    ArgField("anchor", ArgKind.ANY),
                    ArgField("column", ArgKind.INTEGER),
                ),
            ),
            (
                "view.scroll_page",
                "Scroll text by pages",
                (ArgField("delta", ArgKind.INTEGER, required=True),),
            ),
            (
                "view.scroll_document",
                "Scroll to document edge",
                (ArgField("edge", ArgKind.STRING, required=True),),
            ),
            (
                "view.scroll_horizontal",
                "Scroll text horizontally",
                (ArgField("delta", ArgKind.INTEGER, required=True),),
            ),
            (
                "view.search",
                "Search text",
                (
                    ArgField("query", ArgKind.STRING, required=True),
                    ArgField("case_sensitive", ArgKind.BOOLEAN),
                ),
            ),
            ("view.search_next", "Next text match", ()),
            ("view.search_prev", "Previous text match", ()),
            ("view.toggle_wrap", "Cycle text wrapping", ()),
            ("view.follow_toggle", "Toggle text following", ()),
            ("model.export", "Export model content", MODEL_EXPORT_COMMAND_SCHEMA),
            ("text.copy", "Copy text", ()),
        )
        for command_id, title, schema in definitions:
            if not commands.is_registered(command_id):
                commands.register_command(command_id, title, schema)

        owner = weakref.ref(self)

        def add(
            command_id: str,
            handler: Callable[[TextView, CommandContext], CommandResult],
            enabled: Callable[[TextView, CommandContext], bool] | None = None,
        ) -> None:
            def guarded_enabled(context: CommandContext) -> bool:
                selected = owner()
                return selected is not None and (
                    enabled is None or enabled(selected, context)
                )

            def guarded_handler(context: CommandContext) -> CommandResult:
                selected = owner()
                if selected is None:
                    return CommandResult.failed("text view was destroyed")
                return handler(selected, context)

            self._command_handlers.append(
                commands.add_handler(
                    command_id,
                    HandlerTier.WIDGET_LOCAL,
                    self.identifier,
                    guarded_enabled if enabled is not None else None,
                    guarded_handler,
                )
            )

        add(
            "view.scroll_line",
            lambda selected, context: selected._scroll_command(
                "rows", int(context.args.get("delta", 0))
            ),
        )

        def scroll_to_handler(
            selected: TextView, context: CommandContext
        ) -> CommandResult:
            try:
                row, anchor, column = _parse_scroll_to(context.args)
            except ValueError as error:
                return CommandResult.failed(
                    selected._command_error("scroll_to", str(error))
                )
            if row is not None:
                selected.scroll_to_line(row, column)
            elif not selected.scroll_to_anchor(anchor, column):
                return CommandResult.failed(
                    selected._command_error(
                        "scroll_to", "anchor is unavailable for this text view"
                    )
                )
            return CommandResult.completed(
                {
                    "offset": {
                        "row": selected.scroll_line,
                        "column": selected.horizontal_scroll,
                    },
                    "anchor": selected.scroll_anchor,
                }
            )

        add(
            "view.scroll_to",
            scroll_to_handler,
            lambda selected, _context: selected._scrollable_content(),
        )
        add(
            "view.scroll_page",
            lambda selected, context: selected._scroll_command(
                "pages", int(context.args.get("delta", 0))
            ),
        )

        def document_handler(
            selected: TextView, context: CommandContext
        ) -> CommandResult:
            edge = context.args.get("edge")
            if edge not in {"start", "end"}:
                return CommandResult.failed(
                    selected._command_error(
                        "scroll_document", "edge must be start or end"
                    )
                )
            selected.scroll_document(edge == "end")
            return CommandResult.completed()

        add("view.scroll_document", document_handler)
        add(
            "view.scroll_horizontal",
            lambda selected, context: selected._scroll_command(
                "horizontal", int(context.args.get("delta", 0))
            ),
            lambda selected, _context: selected.wrap is TextWrap.NONE,
        )

        def search_handler(
            selected: TextView, context: CommandContext
        ) -> CommandResult:
            selected.search(
                str(context.args.get("query", "")),
                bool(context.args.get("case_sensitive", False)),
            )
            return CommandResult.completed(
                {
                    "match_count": selected.search_match_count,
                    "truncated": selected._search_truncated,
                }
            )

        add("view.search", search_handler)
        add(
            "view.search_next",
            lambda selected, _context: (
                CommandResult.completed()
                if selected.search_next()
                else CommandResult.failed(
                    selected._command_error("search_next", "no matches")
                )
            ),
        )
        add(
            "view.search_prev",
            lambda selected, _context: (
                CommandResult.completed()
                if selected.search_previous()
                else CommandResult.failed(
                    selected._command_error("search_prev", "no matches")
                )
            ),
        )

        def toggle_wrap(selected: TextView, _context: CommandContext) -> CommandResult:
            next_wrap = {
                TextWrap.NONE: TextWrap.CHAR,
                TextWrap.CHAR: TextWrap.WORD,
                TextWrap.WORD: TextWrap.NONE,
            }[selected.wrap]
            selected.set_wrap(next_wrap)
            return CommandResult.completed({"wrap": next_wrap.value})

        add("view.toggle_wrap", toggle_wrap)

        def toggle_follow(
            selected: TextView, _context: CommandContext
        ) -> CommandResult:
            selected.set_follow(not selected.following)
            return CommandResult.completed({"following": selected.following})

        add("view.follow_toggle", toggle_follow)
        add(
            "model.export",
            lambda selected, context: selected._export_controller.start(
                context,
                selected.address,
                lambda _scope: ExportDataset((selected.export_text,)),
            ),
            lambda selected, _context: selected._export_controller.available,
        )
        add(
            "text.copy",
            lambda selected, _context: (
                CommandResult.completed()
                if selected.copy_selection()
                else CommandResult.failed(
                    selected._command_error("copy", "copy failed")
                )
            ),
            lambda selected, _context: (
                selected.has_selection and selected._clipboard is not None
            ),
        )

    def _scroll_command(self, kind: str, delta: int) -> CommandResult:
        if kind == "rows":
            self.scroll_rows(delta)
        elif kind == "pages":
            self.scroll_pages(delta)
        elif kind == "horizontal":
            self.scroll_horizontal(delta)
        else:
            raise AssertionError("unknown text view scroll command")
        return CommandResult.completed()

    def _register_input_handlers(self) -> None:
        if self._router is None:
            return
        router = self._router
        owner = weakref.ref(self)

        def key_input(context: EventContext) -> None:
            selected = owner()
            if selected is None:
                return
            key = _payload_string(context, "key")
            command: tuple[str, dict[str, Any] | None] | None = None
            clear_copy_selection = False
            if key == "Up":
                command = "view.scroll_line", {"delta": -1}
            elif key == "Down":
                command = "view.scroll_line", {"delta": 1}
            elif key == "PageUp":
                command = "view.scroll_page", {"delta": -1}
            elif key == "PageDown":
                command = "view.scroll_page", {"delta": 1}
            elif key in {"Home", "Ctrl+Home"}:
                command = "view.scroll_document", {"edge": "start"}
            elif key in {"End", "Ctrl+End"}:
                command = "view.scroll_document", {"edge": "end"}
            elif key == "Left":
                command = "view.scroll_horizontal", {"delta": -1}
            elif key == "Right":
                command = "view.scroll_horizontal", {"delta": 1}
            elif key == "F3":
                command = "view.search_next", None
            elif key == "Shift+F3":
                command = "view.search_prev", None
            elif key == "Ctrl+W":
                command = "view.toggle_wrap", None
            elif key == "Ctrl+C":
                if selected.has_selection:
                    command = "text.copy", None
                    clear_copy_selection = True
            if command is not None:
                context.dispatch_command(command[0], command[1])
                if clear_copy_selection:
                    selected.clear_selection()
                context.mark_handled()

        def wheel_input(context: EventContext) -> None:
            selected = owner()
            if selected is None:
                return
            delta = _payload_int(context, "delta_y")
            if delta:
                selected.scroll_rows(
                    min(max(-delta * _WHEEL_ROWS, -(2**63)), _MAX_SIGNED_64)
                )
                context.mark_handled()

        def pointer_pressed(context: EventContext) -> None:
            selected = owner()
            if selected is None or not selected.selectable:
                return
            location = selected._location_at(
                Point(_payload_int(context, "x"), _payload_int(context, "y"))
            )
            if location is not None:
                selected._selection_anchor = location
                selected._selection_cursor = location
                selected._pointer_selecting = True
                selected.set_interaction("selecting", "selecting")
                context.mark_handled()

        def pointer_moved(context: EventContext) -> None:
            selected = owner()
            if selected is None or not selected._pointer_selecting:
                return
            location = selected._location_at(
                Point(_payload_int(context, "x"), _payload_int(context, "y"))
            )
            if location is not None:
                selected._selection_cursor = location
                selected.mark_invalidated(InvalidationClass.PAINT)
                context.mark_handled()

        def pointer_released(context: EventContext) -> None:
            selected = owner()
            if selected is not None and selected._pointer_selecting:
                selected._pointer_selecting = False
                selected.set_interaction(
                    "selecting",
                    "selecting" if selected.has_selection else "idle",
                )
                context.mark_handled()

        for event_type, handler in (
            ("input.key.pressed", key_input),
            ("input.mouse.wheel", wheel_input),
            ("input.mouse.pressed", pointer_pressed),
            ("input.mouse.moved", pointer_moved),
            ("input.mouse.released", pointer_released),
        ):
            self._router_handlers.append(router.add_handler(self, event_type, handler))

    def on_mount(self) -> None:
        owner = self.tree
        if owner is None:
            return
        self._commands = owner.command_registry
        self._router = owner.router
        self._clipboard = owner.clipboard_service
        if self._commands is not None:
            self._export_controller.attach(
                owner.queue,
                self._commands,
                owner.export_service,
                owner.operator_audit,
                owner.scheduler,
                self.widget_scope,
                "text-view",
            )
        self._register_commands()
        self._register_input_handlers()
        self.set_interaction("following", "following" if self.following else "paused")

    def _detach_runtime_services(self) -> None:
        self._export_controller.detach("text view was unmounted")
        commands, self._commands = self._commands, None
        router, self._router = self._router, None
        command_handlers = tuple(self._command_handlers)
        router_handlers = tuple(self._router_handlers)
        self._command_handlers.clear()
        self._router_handlers.clear()
        self._clipboard = None
        self._pointer_selecting = False
        errors: list[BaseException] = []
        if commands is not None:
            for handler in command_handlers:
                try:
                    commands.remove_handler(handler)
                except BaseException as error:
                    errors.append(error)
        if router is not None:
            for handler in router_handlers:
                try:
                    router.remove_handler(handler)
                except BaseException as error:
                    errors.append(error)
        try:
            self.set_interaction(
                "selecting", "selecting" if self.has_selection else "idle"
            )
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("text view runtime detach failed", errors)

    def on_unmount(self) -> None:
        self._detach_runtime_services()

    def on_dispose(self) -> None:
        errors: list[BaseException] = []
        try:
            self._detach_runtime_services()
        except BaseException as error:
            errors.append(error)
        try:
            if self._buffer_finalizer.alive:
                self._buffer_finalizer()
        except BaseException as error:
            errors.append(error)
        self._buffer_observer = 0
        try:
            super().on_dispose()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("text view disposal failed", errors)

    def inspect(self) -> dict[str, Any]:
        self._ensure_search_current()
        output = super().inspect()
        start, end = self.selection
        stats = self._wrap_cache.stats
        output["accessibility"] = {
            "role": "log",
            "read_only": True,
            "value": self._buffer.text,
            "description": (
                None
                if not self._search_query
                else f"{len(self._search_matches)} matches for {self._search_query}"
            ),
        }
        output["text_view"] = {
            "wrap": self._wrap.get(),
            "align": self._align.get(),
            "following": self.following,
            "line_numbers": self.line_numbers,
            "parse_ansi": self.parse_ansi,
            "selectable": self.selectable,
            "line_count": self._buffer.size,
            "buffer_revision": self._buffer.revision,
            "dropped_lines": self._buffer.dropped_lines,
            "truncated_lines": self._buffer.truncated_lines,
            "replacement_codepoints": self._buffer.replacement_codepoints,
            "nul_codepoints": self._buffer.nul_codepoints,
            "line_decorations": len(self._line_decorations),
            "decoration_spans": sum(
                len(decoration.spans) for decoration in self._line_decorations.values()
            ),
            "scroll_anchor": {
                "line_id": self._top_line_id,
                "wrap_row": self._top_wrap_row,
            },
            "horizontal_scroll": self._horizontal_scroll,
            "search_query": self._search_query,
            "search_match_count": len(self._search_matches),
            "search_current": (
                None if self._current_match is None else self._current_match + 1
            ),
            "search_truncated": self._search_truncated,
            "selection_start": {
                "line_id": start.line_id,
                "grapheme": start.grapheme,
            },
            "selection_end": {
                "line_id": end.line_id,
                "grapheme": end.grapheme,
            },
            "wrap_cache": {
                "entries": self._wrap_cache.entry_count,
                "hits": stats.hits,
                "misses": stats.misses,
                "line_invalidations": stats.line_invalidations,
                "layout_invalidations": stats.layout_invalidations,
            },
        }
        return output


__all__ = [
    "MAX_TEXT_HIGHLIGHT_RULES",
    "MAX_TEXT_SEARCH_BYTES",
    "MAX_TEXT_SEARCH_MATCHES",
    "TextHighlightRule",
    "TextLocation",
    "TextSearchMatch",
    "TextView",
]
