"""Native grapheme-safe multiline TextArea control (AVUI-WID-015)."""

from __future__ import annotations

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
from avui.core import Availability, Enablement, Point, Rect, Size
from avui.core.persistence import JsonValue
from avui._messages import Argument, translate
from avui.errors import ArgumentError
from avui.events import EventContext, EventRouter
from avui.layout import LayoutContext
from avui.render import Attr, Cursor, CursorShape, Painter, Style
from avui.text import (
    grapheme_clusters,
    grapheme_count,
    grapheme_width,
    graphemes,
    text_width as display_width,
)
from avui.widget import (
    ClipboardService,
    InvalidationClass,
    PersistenceField,
    Property,
    PropertyDeclaration,
    PropertyError,
    Sensitivity,
    Widget,
    WidgetConfig,
    WidgetError,
)

from .text_buffer import (
    DEFAULT_TEXT_LINE_BYTES,
    TextAlign,
    TextBuffer,
    TextBufferChange,
    TextBufferChangeKind,
    TextBufferPoint,
    TextWrap,
    TextWrapCache,
    WrappedTextRow,
)
from .text_view import (
    MAX_TEXT_HIGHLIGHT_RULES,
    MAX_TEXT_SEARCH_MATCHES,
    TextHighlightRule,
    TextLocation,
    TextSearchMatch,
    _find_occurrences,
    _grapheme_at_byte,
    _one_line,
    _parse_scroll_to,
)

_MAX_NAVIGATION_STEPS = 1_000_000
_WHEEL_ROWS = 3
_MAX_SIGNED_32 = 2**31 - 1
_MIN_SIGNED_32 = -(2**31)
_MAX_SIGNED_64 = 2**63 - 1
_MIN_SIGNED_64 = -(2**63)
_MAX_UNSIGNED_32 = 2**32 - 1
_MAX_UNSIGNED_64 = 2**64 - 1
_MAX_SCROLL_COLUMN = 1_000_000
_MAX_TEXT_STYLE_PART_BYTES = 256


def _text_area_argument(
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


def _signed(
    value: int,
    parameter: str,
    minimum: int,
    maximum: int,
    *,
    source: str,
    address: str | None = None,
) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise _text_area_argument(
            f"{parameter} must be an integer in range {minimum}..{maximum}",
            parameter,
            source,
            address=address,
            context={"minimum": minimum, "maximum": maximum},
        )
    return value


def _payload_value(context: EventContext, key: str) -> Any:
    payload = context.event.payload
    return payload.get(key) if isinstance(payload, Mapping) else None


def _payload_string(context: EventContext, key: str) -> str:
    value = _payload_value(context, key)
    return value if isinstance(value, str) else ""


def _payload_int(context: EventContext, key: str) -> int:
    value = _payload_value(context, key)
    return value if type(value) is int else 0


def _normalize_wrap(value: str) -> str:
    try:
        TextWrap(value)
    except ValueError as error:
        raise PropertyError("text-area.wrap: expected none, char, or word") from error
    return value


def _normalize_align(value: str) -> str:
    try:
        TextAlign(value)
    except ValueError as error:
        raise PropertyError(
            "text-area.align: expected left, center, or right"
        ) from error
    return value


def _area_config(config: WidgetConfig) -> WidgetConfig:
    if not isinstance(config, WidgetConfig):
        raise _text_area_argument(
            "TextArea requires a WidgetConfig",
            "config",
            "avui.widgets.TextArea",
        )
    return replace(
        config,
        type_name="TextArea" if config.type_name == "Widget" else config.type_name,
        style_role=config.style_role or "text-view",
        focusable=True,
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


class TextArea(Widget):
    """Editable multiline text backed by a bounded :class:`TextBuffer`."""

    def __init__(self, config: WidgetConfig, buffer: TextBuffer | None = None) -> None:
        if buffer is not None and not isinstance(buffer, TextBuffer):
            raise _text_area_argument(
                "text-area.buffer must be a TextBuffer",
                "buffer",
                "avui.widgets.TextArea",
            )
        super().__init__(_area_config(config))
        self._buffer = TextBuffer() if buffer is None else buffer
        self._wrap_cache = TextWrapCache()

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

        first = self._buffer.line(0).id
        self._wrap_value = TextWrap.WORD
        self._align_value = TextAlign.LEFT
        self._cursor = TextLocation(first)
        self._selection_anchor: TextLocation | None = None
        self._preferred_cell: int | None = None
        self._highlights: tuple[TextHighlightRule, ...] = ()
        self._top_line_id = first
        self._top_wrap_row = 0
        self._horizontal_scroll = 0
        self._pointer_selecting = False
        self._applying_edit = False

        self._search_query = ""
        self._search_case_sensitive = False
        self._search_matches: tuple[TextSearchMatch, ...] = ()
        self._search_by_line: dict[int, tuple[tuple[int, TextSearchMatch], ...]] = {}
        self._current_match: int | None = None
        self._search_revision = self._buffer.revision
        self._search_truncated = False

        self._commands: CommandRegistry | None = None
        self._router: EventRouter | None = None
        self._clipboard: ClipboardService | None = None
        from ._model_export import WidgetExportController

        self._export_controller = WidgetExportController()
        self._command_handlers: list[int] = []
        self._router_handlers: list[int] = []

        self.declare_interaction_dimension("editing", ("idle", "editing"), "idle")
        self.declare_interaction_dimension("selecting", ("idle", "selecting"), "idle")
        self.declare_persistence_field(
            PersistenceField(
                "scroll_anchor",
                "object",
                {"line_id": first, "wrap_row": 0},
                Sensitivity.PUBLIC,
            )
        )

        self._wrap.add_observer(self._wrap_changed)
        self._align.add_observer(self._align_changed)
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

    @staticmethod
    def _command_error(action: str, detail: str) -> str:
        return f"text-area.{action}: {detail}"

    @property
    def wrap_property(self) -> Property[str]:
        return self._wrap

    @property
    def align_property(self) -> Property[str]:
        return self._align

    @property
    def line_numbers_property(self) -> Property[bool]:
        return self._line_numbers

    @property
    def selectable_property(self) -> Property[bool]:
        return self._selectable

    @property
    def wrap(self) -> TextWrap:
        return self._wrap_value

    def set_wrap(self, value: TextWrap) -> bool:
        if not isinstance(value, TextWrap):
            raise self._public_argument_failure(
                "set_wrap", "value", "text area wrap must be a TextWrap"
            )
        return self._wrap.set(value.value)

    @property
    def align(self) -> TextAlign:
        return self._align_value

    def set_align(self, value: TextAlign) -> bool:
        if not isinstance(value, TextAlign):
            raise self._public_argument_failure(
                "set_align", "value", "text area alignment must be a TextAlign"
            )
        return self._align.set(value.value)

    @property
    def line_numbers(self) -> bool:
        return self._line_numbers.get()

    def set_line_numbers(self, value: bool) -> bool:
        return self._line_numbers.set(value)

    @property
    def selectable(self) -> bool:
        return self._selectable.get()

    def set_selectable(self, value: bool) -> bool:
        return self._selectable.set(value)

    @property
    def buffer(self) -> TextBuffer:
        return self._buffer

    @property
    def value(self) -> str:
        return self._buffer.text

    @property
    def cursor(self) -> TextLocation:
        return self._cursor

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

    def capture_persistence_field(self, key: str) -> JsonValue:
        if key == "scroll_anchor":
            return {
                "line_id": self._top_line_id,
                "wrap_row": self._top_wrap_row,
            }
        return super().capture_persistence_field(key)

    def restore_persistence_field(self, key: str, value: JsonValue) -> None:
        if key == "scroll_anchor":
            if type(value) is not dict or set(value) != {"line_id", "wrap_row"}:
                raise WidgetError(
                    translate(
                        "widget.persistence.invalid_scroll_anchor",
                        widget=Argument.text("text-area"),
                    )
                )
            line_id = value.get("line_id")
            wrap_row = value.get("wrap_row")
            if (
                not isinstance(line_id, int)
                or isinstance(line_id, bool)
                or not isinstance(wrap_row, int)
                or isinstance(wrap_row, bool)
                or not 0 <= line_id <= _MAX_UNSIGNED_64
                or not 0 <= wrap_row <= _MAX_SIGNED_64
            ):
                raise WidgetError(
                    translate(
                        "widget.persistence.invalid_scroll_anchor",
                        widget=Argument.text("text-area"),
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
        self._ensure_cursor_visible()

    def _align_changed(self, _old: str, value: str) -> None:
        self._align_value = TextAlign(value)

    def _line_numbers_changed(self, _old: bool, _value: bool) -> None:
        self._prepare_wrap_cache()
        self._ensure_cursor_visible()

    def _selectable_changed(self, _old: bool, value: bool) -> None:
        if not value:
            self.clear_selection()

    @staticmethod
    def _valid_highlight_name(name: str) -> bool:
        return (
            bool(name)
            and len(name) <= _MAX_TEXT_STYLE_PART_BYTES
            and all(
                character.isascii() and (character.isalnum() or character in "-_")
                for character in name
            )
        )

    def set_highlights(self, rules: Sequence[TextHighlightRule]) -> bool:
        if isinstance(rules, (str, bytes)) or not isinstance(rules, Sequence):
            raise self._public_argument_failure(
                "set_highlights",
                "rules",
                "text area highlights must be a sequence of TextHighlightRule values",
            )
        typed_rules: list[TextHighlightRule] = []
        try:
            for index, rule in enumerate(rules):
                if index >= MAX_TEXT_HIGHLIGHT_RULES:
                    raise WidgetError(
                        "text-area.highlight: at most "
                        f"{MAX_TEXT_HIGHLIGHT_RULES} rules are allowed"
                    )
                if not isinstance(rule, TextHighlightRule):
                    raise self._public_argument_failure(
                        "set_highlights",
                        "rules",
                        "text area highlights must contain TextHighlightRule values",
                    )
                typed_rules.append(rule)
        except (ArgumentError, WidgetError):
            raise
        except Exception as error:
            raise self._public_argument_failure(
                "set_highlights",
                "rules",
                "text area highlights could not be read safely",
            ) from error
        names: set[str] = set()
        normalized: list[TextHighlightRule] = []
        for rule in typed_rules:
            needle = _one_line(
                rule.needle,
                parameter="rules",
                source="avui.widgets.text_area.TextArea.set_highlights",
                address=self.address,
            )
            if (
                not self._valid_highlight_name(rule.name)
                or not needle
                or rule.name in names
            ):
                raise WidgetError(
                    "text-area.highlight: rules need unique ASCII identifier names "
                    "and non-empty needles"
                )
            names.add(rule.name)
            normalized.append(TextHighlightRule(rule.name, needle, rule.case_sensitive))
        selected = tuple(normalized)
        if selected == self._highlights:
            return False
        self._highlights = selected
        self.mark_invalidated(InvalidationClass.STYLE)
        return True

    def _line_index(self, line_id: int) -> int | None:
        return self._buffer.find_line(line_id)

    def _location_less(self, left: TextLocation, right: TextLocation) -> bool:
        left_line = self._line_index(left.line_id)
        right_line = self._line_index(right.line_id)
        if left_line is None or right_line is None:
            return left.line_id < right.line_id
        return left_line < right_line or (
            left_line == right_line and left.grapheme < right.grapheme
        )

    def _gutter_width(self) -> int:
        return len(str(self._buffer.size)) + 1 if self.line_numbers else 0

    def _text_width(self) -> int:
        return max(0, self.content_rect.size.width - self._gutter_width())

    def _prepare_wrap_cache(self) -> None:
        self._wrap_cache.set_layout(self._wrap_value, self._text_width())

    def _normalized_anchor(self, anchor: _Anchor) -> _Anchor:
        self._prepare_wrap_cache()
        line = self._line_index(anchor.line_id)
        if line is None:
            line = 0
            anchor = _Anchor(self._buffer.line(0).id)
        rows = self._wrap_cache.rows(
            self._buffer.line(line), self._buffer.plain_line(line)
        )
        return _Anchor(anchor.line_id, min(anchor.wrap_row, len(rows) - 1))

    def _step_anchor(self, anchor: _Anchor, direction: int) -> tuple[_Anchor, bool]:
        anchor = self._normalized_anchor(anchor)
        line = self._line_index(anchor.line_id)
        assert line is not None
        if direction > 0:
            rows = self._wrap_cache.rows(
                self._buffer.line(line), self._buffer.plain_line(line)
            )
            if anchor.wrap_row + 1 < len(rows):
                return _Anchor(anchor.line_id, anchor.wrap_row + 1), True
            if line + 1 >= self._buffer.size:
                return anchor, False
            return _Anchor(self._buffer.line(line + 1).id), True
        if anchor.wrap_row > 0:
            return _Anchor(anchor.line_id, anchor.wrap_row - 1), True
        if line == 0:
            return anchor, False
        previous = line - 1
        rows = self._wrap_cache.rows(
            self._buffer.line(previous), self._buffer.plain_line(previous)
        )
        return _Anchor(self._buffer.line(previous).id, len(rows) - 1), True

    def _anchor_less(self, left: _Anchor, right: _Anchor) -> bool:
        left = self._normalized_anchor(left)
        right = self._normalized_anchor(right)
        left_line = self._line_index(left.line_id)
        right_line = self._line_index(right.line_id)
        assert left_line is not None and right_line is not None
        return left_line < right_line or (
            left_line == right_line and left.wrap_row < right.wrap_row
        )

    def _cursor_anchor(self) -> _Anchor:
        line = self._line_index(self._cursor.line_id)
        assert line is not None
        rows = self._wrap_cache.rows(
            self._buffer.line(line), self._buffer.plain_line(line)
        )
        for index, row in enumerate(rows):
            if self._cursor.grapheme < row.grapheme_end or index + 1 == len(rows):
                return _Anchor(self._cursor.line_id, index)
        return _Anchor(self._cursor.line_id)

    def _cursor_row_cell(self) -> int:
        line = self._line_index(self._cursor.line_id)
        assert line is not None
        value = self._buffer.plain_line(line)
        parts = graphemes(value)
        anchor = self._cursor_anchor()
        rows = self._wrap_cache.rows(self._buffer.line(line), value)
        return sum(
            max(1, grapheme_width(parts[index]))
            for index in range(
                rows[anchor.wrap_row].grapheme_start,
                min(self._cursor.grapheme, len(parts)),
            )
        )

    def _location_on_row(self, requested: _Anchor, target_cell: int) -> TextLocation:
        target_cell = _signed(
            target_cell,
            "target_cell",
            0,
            _MAX_SIGNED_64,
            source="avui.widgets.text_area.TextArea._location_on_row",
            address=self.address,
        )
        anchor = self._normalized_anchor(requested)
        line = self._line_index(anchor.line_id)
        assert line is not None
        parts = graphemes(self._buffer.plain_line(line))
        rows = self._wrap_cache.rows(
            self._buffer.line(line), self._buffer.plain_line(line)
        )
        row = rows[anchor.wrap_row]
        cell = 0
        for index in range(row.grapheme_start, min(row.grapheme_end, len(parts))):
            width = max(1, grapheme_width(parts[index]))
            if target_cell < cell + width:
                return TextLocation(
                    anchor.line_id,
                    index + 1 if target_cell - cell >= (width + 1) // 2 else index,
                )
            cell += width
        return TextLocation(anchor.line_id, row.grapheme_end)

    def _visible_rows(self) -> tuple[_VisibleRow, ...]:
        height = max(0, self.content_rect.size.height)
        if height == 0 or self._text_width() == 0:
            return ()
        output: list[_VisibleRow] = []
        anchor = self._normalized_anchor(_Anchor(self._top_line_id, self._top_wrap_row))
        while len(output) < height:
            line = self._line_index(anchor.line_id)
            if line is None:
                break
            rows = self._wrap_cache.rows(
                self._buffer.line(line), self._buffer.plain_line(line)
            )
            output.append(_VisibleRow(line, anchor.wrap_row, rows[anchor.wrap_row]))
            anchor, moved = self._step_anchor(anchor, 1)
            if not moved:
                break
        return tuple(output)

    def _row_text_x(self, row: _VisibleRow) -> int:
        left = self.content_rect.origin.x + self._gutter_width()
        if self._wrap_value is TextWrap.NONE and self._horizontal_scroll:
            return left
        available = self._text_width()
        used = min(
            sum(max(1, grapheme_width(part)) for part in graphemes(row.row.text)),
            available,
        )
        if self._align_value is TextAlign.CENTER:
            return left + (available - used) // 2
        if self._align_value is TextAlign.RIGHT:
            return left + available - used
        return left

    def _location_at(self, point: Point) -> TextLocation | None:
        if not self.content_rect.contains_point(point):
            return None
        rows = self._visible_rows()
        row_index = point.y - self.content_rect.origin.y
        if not 0 <= row_index < len(rows):
            return None
        row = rows[row_index]
        clicked = point.x - self._row_text_x(row)
        if self._wrap_value is TextWrap.NONE:
            clicked += self._horizontal_scroll
        return self._location_on_row(
            _Anchor(self._buffer.line(row.line_index).id, row.wrap_index),
            max(0, clicked),
        )

    def _clamp_cursor(self) -> None:
        line = self._line_index(self._cursor.line_id)
        if line is None:
            line = 0
            self._cursor = TextLocation(self._buffer.line(0).id)
        else:
            self._cursor = TextLocation(
                self._cursor.line_id,
                min(
                    self._cursor.grapheme,
                    grapheme_count(self._buffer.plain_line(line)),
                ),
            )
        if (
            self._selection_anchor is not None
            and self._line_index(self._selection_anchor.line_id) is None
        ):
            self._selection_anchor = None

    def _ensure_cursor_visible(self) -> None:
        if self.content_rect.empty or self._text_width() == 0:
            return
        self._prepare_wrap_cache()
        self._clamp_cursor()
        top = self._normalized_anchor(_Anchor(self._top_line_id, self._top_wrap_row))
        cursor_row = self._cursor_anchor()
        rows = self._visible_rows()
        if self._anchor_less(cursor_row, top):
            top = cursor_row
        elif not rows or self._anchor_less(
            _Anchor(
                self._buffer.line(rows[-1].line_index).id,
                rows[-1].wrap_index,
            ),
            cursor_row,
        ):
            top = cursor_row
            height = max(1, self.content_rect.size.height)
            for _ in range(1, height):
                top, moved = self._step_anchor(top, -1)
                if not moved:
                    break
        self._top_line_id = top.line_id
        self._top_wrap_row = top.wrap_row

        if self._wrap_value is TextWrap.NONE:
            cell = self._cursor_row_cell()
            width = self._text_width()
            if cell < self._horizontal_scroll:
                self._horizontal_scroll = cell
            elif width and cell >= self._horizontal_scroll + width:
                self._horizontal_scroll = cell - width + 1

    def set_cursor(
        self, location: TextLocation, extend_selection: bool = False
    ) -> None:
        if not isinstance(location, TextLocation):
            raise self._public_argument_failure(
                "set_cursor", "location", "text area cursor must be a TextLocation"
            )
        if type(extend_selection) is not bool:
            raise self._public_argument_failure(
                "set_cursor",
                "extend_selection",
                "text area selection extension must be a boolean",
            )
        line = self._line_index(location.line_id)
        if line is None:
            return
        location = TextLocation(
            location.line_id,
            min(location.grapheme, grapheme_count(self._buffer.plain_line(line))),
        )
        previous = self._cursor
        if extend_selection and self.selectable:
            if self._selection_anchor is None:
                self._selection_anchor = previous
        else:
            self._selection_anchor = None
        self._cursor = location
        self._preferred_cell = None
        self._ensure_cursor_visible()
        self.set_interaction("selecting", "selecting" if self.has_selection else "idle")
        self.mark_invalidated(InvalidationClass.PAINT)

    @property
    def has_selection(self) -> bool:
        return (
            self.selectable
            and self._selection_anchor is not None
            and self._selection_anchor != self._cursor
            and self._line_index(self._selection_anchor.line_id) is not None
        )

    @property
    def selection(self) -> tuple[TextLocation, TextLocation]:
        if self._selection_anchor is None:
            return self._cursor, self._cursor
        if self._location_less(self._cursor, self._selection_anchor):
            return self._cursor, self._selection_anchor
        return self._selection_anchor, self._cursor

    def select_all(self) -> None:
        if not self.selectable:
            return
        self._selection_anchor = TextLocation(self._buffer.line(0).id)
        last = self._buffer.size - 1
        self._cursor = TextLocation(
            self._buffer.line(last).id,
            grapheme_count(self._buffer.plain_line(last)),
        )
        self._preferred_cell = None
        self._ensure_cursor_visible()
        self.set_interaction("selecting", "selecting")
        self.mark_invalidated(InvalidationClass.PAINT)

    def clear_selection(self) -> None:
        self._selection_anchor = None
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
            output.append(
                self._line_slice(
                    line,
                    start.grapheme if line == first else 0,
                    end.grapheme if line == last else count,
                )
            )
        return "\n".join(output)

    def set_text(self, value: str | bytes) -> None:
        if not isinstance(value, (str, bytes)):
            raise self._public_argument_failure(
                "set_text", "value", "text area text must be a string or bytes"
            )
        self._on_text_will_change()
        self._applying_edit = True
        try:
            self._buffer.set_text(value)
        except BaseException:
            self._on_text_change_cancelled()
            raise
        finally:
            self._applying_edit = False
        self._cursor = TextLocation(self._buffer.line(0).id)
        self._selection_anchor = None
        self._preferred_cell = None
        self._top_line_id = self._cursor.line_id
        self._top_wrap_row = 0
        self._horizontal_scroll = 0
        self._ensure_cursor_visible()
        self._on_text_did_change()

    def _on_text_will_change(self) -> None:
        pass

    def _on_text_did_change(self) -> None:
        pass

    def _on_text_change_cancelled(self) -> None:
        pass

    def _editable_reason(self) -> str | None:
        if self.enablement is Enablement.DISABLED:
            return self._command_error("edit", "widget is disabled")
        if self.availability is not Availability.AVAILABLE:
            return self._command_error("edit", "widget is unavailable")
        return None

    def _replace_selection(self, replacement: str | bytes) -> bool:
        reason = self._editable_reason()
        if reason is not None:
            self._diagnose(reason)
            return False
        if replacement in ("", b"") and not self.has_selection:
            return False
        start, end = (
            self.selection if self.has_selection else (self._cursor, self._cursor)
        )
        self._on_text_will_change()
        self._applying_edit = True
        try:
            result = self._buffer.replace(
                TextBufferPoint(start.line_id, start.grapheme),
                TextBufferPoint(end.line_id, end.grapheme),
                replacement,
            )
        except (IndexError, OverflowError, TypeError, ValueError) as error:
            self._on_text_change_cancelled()
            self._diagnose(self._command_error("edit", str(error)))
            return False
        finally:
            self._applying_edit = False
        self._cursor = TextLocation(result.line_id, result.grapheme)
        self._selection_anchor = None
        self._preferred_cell = None
        self._clamp_cursor()
        self._ensure_cursor_visible()
        self.set_interaction("editing", "editing")
        self.set_interaction("selecting", "idle")
        self._announce_changed()
        self._on_text_did_change()
        return True

    def insert(self, value: str | bytes) -> bool:
        if not isinstance(value, (str, bytes)):
            raise self._public_argument_failure(
                "insert", "value", "text area insertion must be text or bytes"
            )
        return self._replace_selection(value)

    def erase_backward(self) -> bool:
        if self.has_selection:
            return self._replace_selection("")
        line = self._line_index(self._cursor.line_id)
        assert line is not None
        if self._cursor.grapheme > 0:
            self._selection_anchor = TextLocation(
                self._cursor.line_id, self._cursor.grapheme - 1
            )
        elif line > 0:
            previous = line - 1
            self._selection_anchor = TextLocation(
                self._buffer.line(previous).id,
                grapheme_count(self._buffer.plain_line(previous)),
            )
        else:
            return False
        return self._replace_selection("")

    def erase_forward(self) -> bool:
        if self.has_selection:
            return self._replace_selection("")
        line = self._line_index(self._cursor.line_id)
        assert line is not None
        count = grapheme_count(self._buffer.plain_line(line))
        if self._cursor.grapheme < count:
            self._selection_anchor = TextLocation(
                self._cursor.line_id, self._cursor.grapheme + 1
            )
        elif line + 1 < self._buffer.size:
            self._selection_anchor = TextLocation(self._buffer.line(line + 1).id)
        else:
            return False
        return self._replace_selection("")

    def move_horizontal(self, delta: int, extend_selection: bool = False) -> bool:
        delta = _signed(
            delta,
            "delta",
            _MIN_SIGNED_32,
            _MAX_SIGNED_32,
            source="avui.widgets.text_area.TextArea.move_horizontal",
            address=self.address,
        )
        if type(extend_selection) is not bool:
            raise self._public_argument_failure(
                "move_horizontal",
                "extend_selection",
                "text area selection extension must be a boolean",
            )
        if delta == 0:
            return False
        requested = abs(delta)
        if requested > _MAX_NAVIGATION_STEPS:
            return self.move_document_edge(delta > 0, extend_selection)
        location = self._cursor
        moved = False
        for _ in range(requested):
            line = self._line_index(location.line_id)
            assert line is not None
            count = grapheme_count(self._buffer.plain_line(line))
            if delta > 0:
                if location.grapheme < count:
                    location = TextLocation(location.line_id, location.grapheme + 1)
                elif line + 1 < self._buffer.size:
                    location = TextLocation(self._buffer.line(line + 1).id)
                else:
                    break
            elif location.grapheme > 0:
                location = TextLocation(location.line_id, location.grapheme - 1)
            elif line > 0:
                previous = line - 1
                location = TextLocation(
                    self._buffer.line(previous).id,
                    grapheme_count(self._buffer.plain_line(previous)),
                )
            else:
                break
            moved = True
        if moved:
            self.set_cursor(location, extend_selection)
        return moved

    def move_vertical(self, delta: int, extend_selection: bool = False) -> bool:
        delta = _signed(
            delta,
            "delta",
            _MIN_SIGNED_32,
            _MAX_SIGNED_32,
            source="avui.widgets.text_area.TextArea.move_vertical",
            address=self.address,
        )
        if type(extend_selection) is not bool:
            raise self._public_argument_failure(
                "move_vertical",
                "extend_selection",
                "text area selection extension must be a boolean",
            )
        if delta == 0:
            return False
        requested = abs(delta)
        if requested > _MAX_NAVIGATION_STEPS:
            return self.move_document_edge(delta > 0, extend_selection)
        self._prepare_wrap_cache()
        target = (
            self._preferred_cell
            if self._preferred_cell is not None
            else self._cursor_row_cell()
        )
        row = self._cursor_anchor()
        moved = False
        for _ in range(requested):
            row, stepped = self._step_anchor(row, 1 if delta > 0 else -1)
            if not stepped:
                break
            moved = True
        if moved:
            self.set_cursor(self._location_on_row(row, target), extend_selection)
            self._preferred_cell = target
        return moved

    def move_page(self, pages: int, extend_selection: bool = False) -> bool:
        pages = _signed(
            pages,
            "pages",
            _MIN_SIGNED_32,
            _MAX_SIGNED_32,
            source="avui.widgets.text_area.TextArea.move_page",
            address=self.address,
        )
        if type(extend_selection) is not bool:
            raise self._public_argument_failure(
                "move_page",
                "extend_selection",
                "text area selection extension must be a boolean",
            )
        rows = pages * max(1, self.content_rect.size.height - 1)
        rows = min(max(rows, _MIN_SIGNED_32), _MAX_SIGNED_32)
        return self.move_vertical(rows, extend_selection)

    def move_line_edge(self, end: bool, extend_selection: bool = False) -> bool:
        if type(end) is not bool:
            raise self._public_argument_failure(
                "move_line_edge", "end", "text area line edge must be a boolean"
            )
        if type(extend_selection) is not bool:
            raise self._public_argument_failure(
                "move_line_edge",
                "extend_selection",
                "text area selection extension must be a boolean",
            )
        line = self._line_index(self._cursor.line_id)
        assert line is not None
        self.set_cursor(
            TextLocation(
                self._cursor.line_id,
                grapheme_count(self._buffer.plain_line(line)) if end else 0,
            ),
            extend_selection,
        )
        return True

    def move_document_edge(self, end: bool, extend_selection: bool = False) -> bool:
        if type(end) is not bool:
            raise self._public_argument_failure(
                "move_document_edge",
                "end",
                "text area document edge must be a boolean",
            )
        if type(extend_selection) is not bool:
            raise self._public_argument_failure(
                "move_document_edge",
                "extend_selection",
                "text area selection extension must be a boolean",
            )
        line = self._buffer.size - 1 if end else 0
        self.set_cursor(
            TextLocation(
                self._buffer.line(line).id,
                grapheme_count(self._buffer.plain_line(line)) if end else 0,
            ),
            extend_selection,
        )
        return True

    def copy_selection(self) -> bool:
        if not self.has_selection or self._clipboard is None:
            self._diagnose(
                self._command_error(
                    "copy",
                    "clipboard is unavailable"
                    if self._clipboard is None
                    else "selection is empty",
                )
            )
            return False
        try:
            copied = self._clipboard.write(self.selected_text)
        except Exception:
            copied = False
        if type(copied) is not bool or not copied:
            self._diagnose(self._command_error("copy", "clipboard write failed"))
            return False
        return True

    def cut_selection(self) -> bool:
        reason = self._editable_reason()
        if reason is not None:
            self._diagnose(reason)
            return False
        if not self.copy_selection():
            return False
        return self._replace_selection("")

    def paste_clipboard(self) -> bool:
        if self._clipboard is None:
            self._diagnose(self._command_error("paste", "clipboard is unavailable"))
            return False
        try:
            value = self._clipboard.read()
        except Exception:
            value = None
        if not isinstance(value, str):
            self._diagnose(self._command_error("paste", "clipboard read failed"))
            return False
        return self._paste_text(
            value,
            bracketed=False,
            transport_truncated=False,
            source_bytes=len(value.encode("utf-8")),
        )

    def _paste_text(
        self,
        value: str,
        *,
        bracketed: bool,
        transport_truncated: bool,
        source_bytes: int,
    ) -> bool:
        del bracketed, transport_truncated, source_bytes
        return self.insert(value)

    def _use_direct_key_handler(self) -> bool:
        return True

    def _extra_marked_location(self, line_id: int, grapheme: int) -> bool:
        del line_id, grapheme
        return False

    def _extra_marked_style(self) -> Style:
        return self.resolved_style()

    def scroll_rows(self, delta: int) -> bool:
        delta = _signed(
            delta,
            "delta",
            _MIN_SIGNED_64,
            _MAX_SIGNED_64,
            source="avui.widgets.text_area.TextArea.scroll_rows",
            address=self.address,
        )
        if delta == 0:
            return False
        requested = abs(delta)
        if requested > _MAX_NAVIGATION_STEPS:
            return self.scroll_document(delta > 0)
        anchor = _Anchor(self._top_line_id, self._top_wrap_row)
        moved = False
        for _ in range(requested):
            anchor, stepped = self._step_anchor(anchor, 1 if delta > 0 else -1)
            if not stepped:
                break
            moved = True
        if moved:
            self._top_line_id = anchor.line_id
            self._top_wrap_row = anchor.wrap_row
            self.mark_invalidated(InvalidationClass.PAINT)
        return moved

    def scroll_pages(self, pages: int) -> bool:
        pages = _signed(
            pages,
            "pages",
            _MIN_SIGNED_64,
            _MAX_SIGNED_64,
            source="avui.widgets.text_area.TextArea.scroll_pages",
            address=self.address,
        )
        page = max(1, self.content_rect.size.height - 1)
        delta = pages * page
        if not _MIN_SIGNED_64 <= delta <= _MAX_SIGNED_64:
            return self.scroll_document(pages > 0)
        return self.scroll_rows(delta)

    def scroll_document(self, end: bool) -> bool:
        if type(end) is not bool:
            raise self._public_argument_failure(
                "scroll_document",
                "end",
                "text area document scroll edge must be a boolean",
            )
        self._prepare_wrap_cache()
        anchor = _Anchor(self._buffer.line(0).id)
        if end:
            last = self._buffer.size - 1
            rows = self._wrap_cache.rows(
                self._buffer.line(last), self._buffer.plain_line(last)
            )
            anchor = _Anchor(self._buffer.line(last).id, len(rows) - 1)
            for _ in range(1, max(0, self.content_rect.size.height)):
                anchor, moved = self._step_anchor(anchor, -1)
                if not moved:
                    break
        moved = (anchor.line_id, anchor.wrap_row) != (
            self._top_line_id,
            self._top_wrap_row,
        )
        self._top_line_id = anchor.line_id
        self._top_wrap_row = anchor.wrap_row
        if moved:
            self.mark_invalidated(InvalidationClass.PAINT)
        return moved

    def scroll_horizontal(self, cells: int) -> bool:
        cells = _signed(
            cells,
            "cells",
            _MIN_SIGNED_64,
            _MAX_SIGNED_64,
            source="avui.widgets.text_area.TextArea.scroll_horizontal",
            address=self.address,
        )
        if self._wrap_value is not TextWrap.NONE or cells == 0:
            return False
        next_value = min(max(self._horizontal_scroll + cells, 0), _MAX_UNSIGNED_32)
        if next_value == self._horizontal_scroll:
            return False
        self._horizontal_scroll = next_value
        self.mark_invalidated(InvalidationClass.PAINT)
        return True

    def scroll_to_line(self, line: int, column: int = 0) -> None:
        if type(line) is not int or not 0 <= line <= _MAX_SIGNED_64:
            raise self._public_argument_failure(
                "scroll_to_line",
                "line",
                "text-area scroll line is outside its supported range",
            )
        if type(column) is not int or not 0 <= column <= _MAX_SCROLL_COLUMN:
            raise self._public_argument_failure(
                "scroll_to_line",
                "column",
                "text-area scroll column is outside its supported range",
            )
        selected = min(line, self._buffer.size - 1)
        self._top_line_id = self._buffer.line(selected).id
        self._top_wrap_row = 0
        self.scroll_horizontal(column - self._horizontal_scroll)
        if self._wrap_value is not TextWrap.NONE:
            self._horizontal_scroll = 0
        self.mark_invalidated(InvalidationClass.PAINT)

    def scroll_to_anchor(self, anchor: object, column: int = 0) -> bool:
        if type(column) is not int or not 0 <= column <= _MAX_SCROLL_COLUMN:
            raise self._public_argument_failure(
                "scroll_to_anchor",
                "column",
                "text-area scroll column is outside its supported range",
            )
        if (
            type(anchor) is not dict
            or set(anchor) != {"lineId", "wrapRow"}
            or type(anchor["lineId"]) is not int
            or not 0 <= anchor["lineId"] <= _MAX_UNSIGNED_64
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
        self.mark_invalidated(InvalidationClass.PAINT)
        return True

    @property
    def scroll_line(self) -> int:
        return self._line_index(self._top_line_id) or 0

    @property
    def scroll_anchor(self) -> dict[str, int]:
        return {"lineId": self._top_line_id, "wrapRow": self._top_wrap_row}

    def _scrollable_content(self) -> bool:
        viewport = max(0, self.content_rect.size.height)
        self._prepare_wrap_cache()
        rows = 0
        width = self._text_width()
        for index in range(self._buffer.size):
            plain = self._buffer.plain_line(index)
            rows += len(self._wrap_cache.rows(self._buffer.line(index), plain))
            if rows > viewport or (
                self._wrap_value is TextWrap.NONE and display_width(plain) > width
            ):
                return True
        return False

    def _announce_changed(self) -> None:
        if not self.mounted:
            return
        self.emit_event(
            "text.changed",
            {
                "value": self.value,
                "cursor": {
                    "line_id": self._cursor.line_id,
                    "grapheme": self._cursor.grapheme,
                },
                "dropped_lines": self._buffer.dropped_lines,
                "truncated_lines": self._buffer.truncated_lines,
            },
        )

    def _note_buffer_change(self, change: TextBufferChange) -> None:
        if change.kind is TextBufferChangeKind.RESET:
            self._wrap_cache.clear()
            self._top_line_id = self._buffer.line(0).id
            self._top_wrap_row = 0
        elif change.kind in (
            TextBufferChangeKind.LINE_MUTATED,
            TextBufferChangeKind.LINE_ERASED,
        ):
            self._wrap_cache.invalidate_line(change.line_id)
        elif change.kind is TextBufferChangeKind.LINES_EVICTED:
            self._wrap_cache.retain_lines(
                {self._buffer.line(index).id for index in range(self._buffer.size)}
            )
        self._search_revision = -1
        if not self._applying_edit:
            self._clamp_cursor()
            anchor = self._normalized_anchor(
                _Anchor(self._top_line_id, self._top_wrap_row)
            )
            self._top_line_id = anchor.line_id
            self._top_wrap_row = anchor.wrap_row
            self._ensure_cursor_visible()
        self.mark_invalidated(InvalidationClass.MEASURE)

    def _rebuild_search(self) -> None:
        matches: list[TextSearchMatch] = []
        by_line: dict[int, list[tuple[int, TextSearchMatch]]] = {}
        self._search_truncated = False
        if self._search_query:
            for line in range(self._buffer.size):
                value = self._buffer.plain_line(line)
                offsets = tuple(
                    cluster.byte_offset for cluster in grapheme_clusters(value)
                )
                remaining = MAX_TEXT_SEARCH_MATCHES - len(matches)
                for begin, end in _find_occurrences(
                    value,
                    self._search_query,
                    self._search_case_sensitive,
                    remaining,
                ):
                    match = TextSearchMatch(
                        self._buffer.line(line).id,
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
        if self._line_index(match.line_id) is None:
            self._rebuild_search()
            return False
        self._selection_anchor = TextLocation(match.line_id, match.grapheme_start)
        self._cursor = TextLocation(match.line_id, match.grapheme_end)
        self._preferred_cell = None
        self._ensure_cursor_visible()
        self.set_interaction("selecting", "selecting")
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
                "search", "query", "text area search query must be a string"
            )
        if type(case_sensitive) is not bool:
            raise self._public_argument_failure(
                "search",
                "case_sensitive",
                "text area search case flag must be a boolean",
            )
        self._search_query = _one_line(
            query,
            parameter="query",
            source="avui.widgets.text_area.TextArea.search",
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

    def _paint_row(self, painter: Painter, row: _VisibleRow, y: int) -> None:
        source = self._buffer.line(row.line_index)
        value = self._buffer.plain_line(row.line_index)
        parts = graphemes(value)
        offsets = tuple(cluster.byte_offset for cluster in grapheme_clusters(value))
        base = self.resolved_style()
        styles = [base for _ in parts]

        for rule in self._highlights:
            rule_style = self.resolved_part_style(f"highlight-{rule.name}")
            rule_style = replace(rule_style, attrs=rule_style.attrs | Attr.UNDERLINE)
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
            if first <= row.line_index <= last:
                begin = selection_start.grapheme if row.line_index == first else 0
                finish = (
                    selection_end.grapheme if row.line_index == last else len(parts)
                )
                selected = self.resolved_part_style("selection")
                selected = replace(selected, attrs=selected.attrs | Attr.REVERSE)
                for index in range(begin, min(finish, len(styles))):
                    styles[index] = styles[index].merge(selected)

        marked = self._extra_marked_style()
        for index in range(
            row.row.grapheme_start, min(row.row.grapheme_end, len(styles))
        ):
            if self._extra_marked_location(source.id, index):
                styles[index] = styles[index].merge(marked)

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
            if row_cell + width <= skip or row_cell < skip:
                row_cell += width
                continue
            draw_x = x + row_cell - skip
            if draw_x + width > right:
                break
            painter.write_text(Point(draw_x, y), parts[index], styles[index])
            row_cell += width

    def on_paint(self, painter: Painter) -> None:
        content = self.content_rect
        if content.empty:
            return
        painter.fill(content, self.resolved_style())
        for row_index, row in enumerate(self._visible_rows()):
            self._paint_row(painter, row, content.origin.y + row_index)

    def on_cursor_request(self) -> Cursor | None:
        if (
            self.enablement is Enablement.DISABLED
            or self.availability is not Availability.AVAILABLE
            or self.content_rect.empty
        ):
            return None
        cursor_row = self._cursor_anchor()
        for index, row in enumerate(self._visible_rows()):
            if (
                self._buffer.line(row.line_index).id != cursor_row.line_id
                or row.wrap_index != cursor_row.wrap_row
            ):
                continue
            cell = self._cursor_row_cell()
            skip = self._horizontal_scroll if self._wrap_value is TextWrap.NONE else 0
            if cell < skip or cell - skip > self._text_width():
                return None
            x = min(
                self.content_rect.right - 1,
                self._row_text_x(row) + cell - skip,
            )
            return Cursor(
                Point(x, self.content_rect.origin.y + index),
                CursorShape.BAR,
                True,
                False,
            )
        return None

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        del context
        return available

    def on_arrange(self, context: LayoutContext, content: Rect) -> None:
        del context, content
        self._prepare_wrap_cache()
        self._ensure_cursor_visible()

    @property
    def style_parts(self) -> tuple[str, ...]:
        return (
            "line-number",
            "match",
            "selection",
            "cursor",
            *(f"highlight-{rule.name}" for rule in self._highlights),
        )

    def _diagnose(self, message: str) -> None:
        if self.tree is not None:
            self.tree.diagnose(message)

    @staticmethod
    def _operation_result(ok: bool, error: str) -> CommandResult:
        return CommandResult.completed() if ok else CommandResult.failed(error)

    def _register_commands(self) -> None:
        if self._commands is None:
            return
        from avui.persistence.export import ExportDataset

        from ._model_export import MODEL_EXPORT_COMMAND_SCHEMA

        commands = self._commands
        definitions = (
            (
                "text.insert",
                "Insert text",
                (ArgField("text", ArgKind.STRING, required=True, sensitive=True),),
            ),
            (
                "text.delete",
                "Delete text",
                (ArgField("direction", ArgKind.STRING, required=True),),
            ),
            (
                "text.move_cursor",
                "Move text cursor",
                (
                    ArgField("delta", ArgKind.INTEGER, required=True),
                    ArgField("extend", ArgKind.BOOLEAN),
                ),
            ),
            (
                "text.move_line",
                "Move text cursor by visual lines",
                (
                    ArgField("delta", ArgKind.INTEGER, required=True),
                    ArgField("extend", ArgKind.BOOLEAN),
                ),
            ),
            (
                "text.move_page",
                "Move text cursor by pages",
                (
                    ArgField("delta", ArgKind.INTEGER, required=True),
                    ArgField("extend", ArgKind.BOOLEAN),
                ),
            ),
            (
                "text.move_boundary",
                "Move text cursor to a boundary",
                (
                    ArgField("scope", ArgKind.STRING, required=True),
                    ArgField("edge", ArgKind.STRING, required=True),
                    ArgField("extend", ArgKind.BOOLEAN),
                ),
            ),
            (
                "text.select",
                "Select text",
                (ArgField("mode", ArgKind.STRING, required=True),),
            ),
            ("text.copy", "Copy text", ()),
            ("text.cut", "Cut text", ()),
            (
                "text.paste",
                "Paste text",
                (
                    ArgField("text", ArgKind.STRING, sensitive=True),
                    ArgField("bracketed", ArgKind.BOOLEAN),
                    ArgField("truncated", ArgKind.BOOLEAN),
                    ArgField("size", ArgKind.INTEGER),
                ),
            ),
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
            ("model.export", "Export model content", MODEL_EXPORT_COMMAND_SCHEMA),
        )
        for command_id, title, schema in definitions:
            if not commands.is_registered(command_id):
                commands.register_command(command_id, title, schema)

        owner = weakref.ref(self)

        def add(
            command_id: str,
            handler: Callable[[TextArea, CommandContext], CommandResult],
            enabled: Callable[[TextArea, CommandContext], bool] | None = None,
        ) -> None:
            def guarded_enabled(context: CommandContext) -> bool:
                selected = owner()
                return selected is not None and (
                    enabled is None or enabled(selected, context)
                )

            def guarded_handler(context: CommandContext) -> CommandResult:
                selected = owner()
                if selected is None:
                    return CommandResult.failed("text area was destroyed")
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

        def can_edit(selected: TextArea, _context: CommandContext) -> bool:
            return selected._editable_reason() is None

        def insert_handler(
            selected: TextArea, context: CommandContext
        ) -> CommandResult:
            return selected._operation_result(
                selected.insert(str(context.args.get("text", ""))),
                selected._command_error("insert", "edit rejected"),
            )

        def delete_handler(
            selected: TextArea, context: CommandContext
        ) -> CommandResult:
            direction = context.args.get("direction", "backward")
            if direction not in {"backward", "forward"}:
                return CommandResult.failed(
                    selected._command_error(
                        "delete", "direction must be backward or forward"
                    )
                )
            changed = (
                selected.erase_forward()
                if direction == "forward"
                else selected.erase_backward()
            )
            return selected._operation_result(
                changed,
                selected._command_error("delete", "nothing deleted"),
            )

        def move_cursor_handler(
            selected: TextArea, context: CommandContext
        ) -> CommandResult:
            requested = int(context.args.get("delta", 0))
            selected.move_horizontal(
                min(max(requested, _MIN_SIGNED_32), _MAX_SIGNED_32),
                bool(context.args.get("extend", False)),
            )
            return CommandResult.completed()

        def move_line_handler(
            selected: TextArea, context: CommandContext
        ) -> CommandResult:
            requested = int(context.args.get("delta", 0))
            selected.move_vertical(
                min(max(requested, _MIN_SIGNED_32), _MAX_SIGNED_32),
                bool(context.args.get("extend", False)),
            )
            return CommandResult.completed()

        def move_page_handler(
            selected: TextArea, context: CommandContext
        ) -> CommandResult:
            requested = int(context.args.get("delta", 0))
            selected.move_page(
                min(max(requested, _MIN_SIGNED_32), _MAX_SIGNED_32),
                bool(context.args.get("extend", False)),
            )
            return CommandResult.completed()

        def boundary_handler(
            selected: TextArea, context: CommandContext
        ) -> CommandResult:
            scope = context.args.get("scope")
            edge = context.args.get("edge")
            if scope not in {"line", "document"} or edge not in {"start", "end"}:
                return CommandResult.failed(
                    selected._command_error("move_boundary", "invalid scope or edge")
                )
            extend = bool(context.args.get("extend", False))
            if scope == "line":
                selected.move_line_edge(edge == "end", extend)
            else:
                selected.move_document_edge(edge == "end", extend)
            return CommandResult.completed()

        def select_handler(
            selected: TextArea, context: CommandContext
        ) -> CommandResult:
            mode = context.args.get("mode")
            if mode == "all":
                selected.select_all()
            elif mode == "none":
                selected.clear_selection()
            else:
                return CommandResult.failed(
                    selected._command_error("select", "mode must be all or none")
                )
            return CommandResult.completed()

        def can_copy(selected: TextArea, _context: CommandContext) -> bool:
            return selected.has_selection and selected._clipboard is not None

        def can_cut(selected: TextArea, context: CommandContext) -> bool:
            return can_edit(selected, context) and can_copy(selected, context)

        def paste_handler(selected: TextArea, context: CommandContext) -> CommandResult:
            changed = (
                selected._paste_text(
                    str(context.args["text"]),
                    bracketed=bool(context.args.get("bracketed", False)),
                    transport_truncated=bool(context.args.get("truncated", False)),
                    source_bytes=max(0, int(context.args.get("size", 0))),
                )
                if "text" in context.args
                else selected.paste_clipboard()
            )
            return selected._operation_result(
                changed,
                selected._command_error("paste", "paste failed"),
            )

        def can_paste(selected: TextArea, context: CommandContext) -> bool:
            return can_edit(selected, context) and (
                "text" in context.args or selected._clipboard is not None
            )

        add("text.insert", insert_handler, can_edit)
        add("text.delete", delete_handler, can_edit)
        add("text.move_cursor", move_cursor_handler)
        add("text.move_line", move_line_handler)
        add("text.move_page", move_page_handler)
        add("text.move_boundary", boundary_handler)
        add("text.select", select_handler)
        add(
            "text.copy",
            lambda selected, _context: selected._operation_result(
                selected.copy_selection(),
                selected._command_error("copy", "copy failed"),
            ),
            can_copy,
        )
        add(
            "text.cut",
            lambda selected, _context: selected._operation_result(
                selected.cut_selection(),
                selected._command_error("cut", "cut failed"),
            ),
            can_cut,
        )
        add("text.paste", paste_handler, can_paste)
        add(
            "view.scroll_line",
            lambda selected, context: selected._scroll_result(
                "rows", int(context.args.get("delta", 0))
            ),
        )

        def scroll_to_handler(
            selected: TextArea, context: CommandContext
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
                        "scroll_to", "anchor is unavailable for this text area"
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
            lambda selected, context: selected._scroll_result(
                "pages", int(context.args.get("delta", 0))
            ),
        )

        def document_handler(
            selected: TextArea, context: CommandContext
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
            lambda selected, context: selected._scroll_result(
                "horizontal", int(context.args.get("delta", 0))
            ),
            lambda selected, _context: selected.wrap is TextWrap.NONE,
        )

        def search_handler(
            selected: TextArea, context: CommandContext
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

        def toggle_wrap(selected: TextArea, _context: CommandContext) -> CommandResult:
            next_wrap = {
                TextWrap.NONE: TextWrap.CHAR,
                TextWrap.CHAR: TextWrap.WORD,
                TextWrap.WORD: TextWrap.NONE,
            }[selected.wrap]
            selected.set_wrap(next_wrap)
            return CommandResult.completed({"wrap": next_wrap.value})

        add("view.toggle_wrap", toggle_wrap)
        add(
            "model.export",
            lambda selected, context: selected._export_controller.start(
                context,
                selected.address,
                lambda _scope: ExportDataset((selected.value,)),
            ),
            lambda selected, _context: selected._export_controller.available,
        )

    def _scroll_result(self, kind: str, delta: int) -> CommandResult:
        if kind == "rows":
            self.scroll_rows(delta)
        elif kind == "pages":
            self.scroll_pages(delta)
        elif kind == "horizontal":
            self.scroll_horizontal(delta)
        else:
            raise AssertionError("unknown text area scroll command")
        return CommandResult.completed()

    def _register_input_handlers(self) -> None:
        if self._router is None:
            return
        router = self._router
        owner = weakref.ref(self)

        def text_input(context: EventContext) -> None:
            selected = owner()
            if selected is None:
                return
            context.dispatch_command(
                "text.insert", {"text": _payload_string(context, "text")}
            )
            context.mark_handled()

        def paste_input(context: EventContext) -> None:
            selected = owner()
            if selected is None:
                return
            context.dispatch_command(
                "text.paste",
                {
                    "text": _payload_string(context, "text"),
                    "bracketed": True,
                    "truncated": bool(context.event.payload.get("truncated", False)),
                    "size": int(context.event.payload.get("size", 0)),
                },
            )
            context.mark_handled()

        def key_input(context: EventContext) -> None:
            selected = owner()
            if selected is None:
                return
            if not selected._use_direct_key_handler():
                return
            key = _payload_string(context, "key")
            command: tuple[str, dict[str, Any] | None] | None = None
            clear_copy_selection = False
            if key in {"Left", "Shift+Left"}:
                command = (
                    "text.move_cursor",
                    {
                        "delta": -1,
                        "extend": key == "Shift+Left",
                    },
                )
            elif key in {"Right", "Shift+Right"}:
                command = (
                    "text.move_cursor",
                    {
                        "delta": 1,
                        "extend": key == "Shift+Right",
                    },
                )
            elif key in {"Up", "Shift+Up"}:
                command = (
                    "text.move_line",
                    {
                        "delta": -1,
                        "extend": key == "Shift+Up",
                    },
                )
            elif key in {"Down", "Shift+Down"}:
                command = (
                    "text.move_line",
                    {
                        "delta": 1,
                        "extend": key == "Shift+Down",
                    },
                )
            elif key in {"PageUp", "Shift+PageUp"}:
                command = (
                    "text.move_page",
                    {
                        "delta": -1,
                        "extend": key == "Shift+PageUp",
                    },
                )
            elif key in {"PageDown", "Shift+PageDown"}:
                command = (
                    "text.move_page",
                    {
                        "delta": 1,
                        "extend": key == "Shift+PageDown",
                    },
                )
            elif key in {"Home", "Shift+Home"}:
                command = (
                    "text.move_boundary",
                    {
                        "scope": "line",
                        "edge": "start",
                        "extend": key == "Shift+Home",
                    },
                )
            elif key in {"End", "Shift+End"}:
                command = (
                    "text.move_boundary",
                    {
                        "scope": "line",
                        "edge": "end",
                        "extend": key == "Shift+End",
                    },
                )
            elif key in {"Ctrl+Home", "Ctrl+Shift+Home"}:
                command = (
                    "text.move_boundary",
                    {
                        "scope": "document",
                        "edge": "start",
                        "extend": key == "Ctrl+Shift+Home",
                    },
                )
            elif key in {"Ctrl+End", "Ctrl+Shift+End"}:
                command = (
                    "text.move_boundary",
                    {
                        "scope": "document",
                        "edge": "end",
                        "extend": key == "Ctrl+Shift+End",
                    },
                )
            elif key == "Backspace":
                command = "text.delete", {"direction": "backward"}
            elif key == "Delete":
                command = "text.delete", {"direction": "forward"}
            elif key == "Enter":
                command = "text.insert", {"text": "\n"}
            elif key == "Ctrl+A":
                command = "text.select", {"mode": "all"}
            elif key == "Ctrl+C":
                if selected.has_selection:
                    command = "text.copy", None
                    clear_copy_selection = True
            elif key == "Ctrl+X":
                command = "text.cut", None
            elif key == "Ctrl+V":
                command = "text.paste", {}
            elif key == "F3":
                command = "view.search_next", None
            elif key == "Shift+F3":
                command = "view.search_prev", None
            elif key == "Ctrl+W":
                command = "view.toggle_wrap", None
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
                rows = min(
                    max(-delta * _WHEEL_ROWS, _MIN_SIGNED_64),
                    _MAX_SIGNED_64,
                )
                selected.scroll_rows(rows)
                context.mark_handled()

        def pointer_pressed(context: EventContext) -> None:
            selected = owner()
            if selected is None:
                return
            location = selected._location_at(
                Point(_payload_int(context, "x"), _payload_int(context, "y"))
            )
            if location is not None:
                selected.set_cursor(location)
                selected._selection_anchor = selected.cursor
                selected._pointer_selecting = selected.selectable
                selected.set_interaction("editing", "editing")
                context.mark_handled()

        def pointer_moved(context: EventContext) -> None:
            selected = owner()
            if selected is None or not selected._pointer_selecting:
                return
            location = selected._location_at(
                Point(_payload_int(context, "x"), _payload_int(context, "y"))
            )
            if location is not None:
                selected.set_cursor(location, True)
                context.mark_handled()

        def pointer_released(context: EventContext) -> None:
            selected = owner()
            if selected is not None and selected._pointer_selecting:
                selected._pointer_selecting = False
                if not selected.has_selection:
                    selected._selection_anchor = None
                    selected.set_interaction("selecting", "idle")
                context.mark_handled()

        def focus_in(_context: EventContext) -> None:
            selected = owner()
            if selected is not None:
                selected.set_interaction("editing", "editing")

        def focus_out(_context: EventContext) -> None:
            selected = owner()
            if selected is not None:
                selected._pointer_selecting = False
                selected.set_interaction("editing", "idle")

        for event_type, handler in (
            ("input.text", text_input),
            ("input.paste", paste_input),
            ("input.key.pressed", key_input),
            ("input.mouse.wheel", wheel_input),
            ("input.mouse.pressed", pointer_pressed),
            ("input.mouse.moved", pointer_moved),
            ("input.mouse.released", pointer_released),
            ("focus.in", focus_in),
            ("focus.out", focus_out),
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
                "text-area",
            )
        self._register_commands()
        self._register_input_handlers()

    def _detach_runtime_services(self) -> None:
        self._export_controller.detach("text area was unmounted")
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
            self.set_interaction("editing", "idle")
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("text area runtime detach failed", errors)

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
            raise BaseExceptionGroup("text area disposal failed", errors)

    def inspect(self) -> dict[str, Any]:
        self._ensure_search_current()
        output = super().inspect()
        start, end = self.selection
        stats = self._wrap_cache.stats
        output["accessibility"] = {
            "role": "textbox",
            "multiline": True,
            "read_only": False,
            "value": self.value,
            "description": (
                None
                if not self._search_query
                else f"{len(self._search_matches)} matches for {self._search_query}"
            ),
        }
        output["text_area"] = {
            "wrap": self._wrap.get(),
            "align": self._align.get(),
            "line_numbers": self.line_numbers,
            "selectable": self.selectable,
            "line_count": self._buffer.size,
            "buffer_revision": self._buffer.revision,
            "dropped_lines": self._buffer.dropped_lines,
            "truncated_lines": self._buffer.truncated_lines,
            "replacement_codepoints": self._buffer.replacement_codepoints,
            "nul_codepoints": self._buffer.nul_codepoints,
            "cursor": {
                "line_id": self._cursor.line_id,
                "grapheme": self._cursor.grapheme,
            },
            "selection_start": {
                "line_id": start.line_id,
                "grapheme": start.grapheme,
            },
            "selection_end": {
                "line_id": end.line_id,
                "grapheme": end.grapheme,
            },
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
            "wrap_cache": {
                "entries": self._wrap_cache.entry_count,
                "hits": stats.hits,
                "misses": stats.misses,
                "line_invalidations": stats.line_invalidations,
                "layout_invalidations": stats.layout_invalidations,
            },
        }
        return output


__all__ = ["TextArea"]
