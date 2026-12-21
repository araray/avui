"""Native keyed, virtualized ListView (AVUI-WID-017/028..031)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import replace
from enum import Enum
from functools import cmp_to_key
import json
from typing import Any, cast
import weakref

from ._item_renderers import item_renderer
from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandRegistry,
    CommandResult,
    HandlerTier,
)
from avui.commands import valid_command_id
from avui.core import Point, Rect, Size
from avui.core.persistence import JsonValue
from avui.data import IncrementalParserSanitizer, JsonObject, KeyedListModel, StableKey
from avui.errors import ArgumentError
from avui.events import EventContext, EventRouter
from avui.layout import EllipsisPlacement, LayoutContext
from avui.render import Attr, Painter
from avui.runtime import Scheduler
from avui.text import graphemes, text_width
from avui.text._unicode import scalar_text
from avui.widget import (
    DataWidget,
    InvalidationClass,
    ItemRendererRegistry,
    PersistenceField,
    PresentationState,
    Property,
    PropertyDeclaration,
    PropertyError,
    Sensitivity,
    WidgetConfig,
    WidgetError,
)

from ._bounded_regex import BoundedRegex, RegexCompileError
from .text import ellipsize
from .virtualization import (
    EVICTION_MARKER_TEXT,
    EvictionMarker,
    KeyedCursor,
    KeyedScrollAnchor,
    SelectionSet,
    VisibleRange,
    compute_visible_range,
)


MAX_LIST_FILTER_BYTES = 1024
MAX_LIST_TYPEAHEAD_BYTES = 128
MAX_RENDERED_ITEM_BYTES = 64 * 1024
MAX_LIST_INDEX_ROWS = 100_000
MAX_LIST_INDEX_TEXT_BYTES = 16 * 1024 * 1024
MAX_LIST_DIAGNOSTIC_BYTES = 4096
MAX_ITEM_RENDERER_NAME_BYTES = 128
MAX_ITEM_RENDERERS = 1024
LIST_TYPEAHEAD_RESET_MS = 1000
_WHEEL_ROWS = 3
_TEXT_CHUNK_CHARACTERS = 1024
_MAX_UNSIGNED_64 = (1 << 64) - 1


class ListSelectionMode(str, Enum):
    NONE = "none"
    SINGLE = "single"
    MULTI = "multi"


class ListSortMode(str, Enum):
    NONE = "none"
    ASC = "asc"
    DESC = "desc"
    NATURAL = "natural"


class ListFilterMode(str, Enum):
    REGEX = "regex"
    SUBSTRING = "substring"
    FUZZY = "fuzzy"


class ListFilterCase(str, Enum):
    SMART = "smart"
    SENSITIVE = "sensitive"
    INSENSITIVE = "insensitive"


def _bounded_text_bytes(value: str, maximum: int) -> str:
    used = 0
    output: list[str] = []
    for cluster in graphemes(value):
        encoded = len(cluster.encode("utf-8"))
        if used + encoded > maximum:
            break
        output.append(cluster)
        used += encoded
    return "".join(output)


def _list_argument(
    message: str,
    parameter: str,
    source: str,
    *,
    address: str | None = None,
    context: dict[str, object] | None = None,
) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
        address=address,
        context=context,
    )


def _saturating_counter(value: int) -> int:
    return min(_MAX_UNSIGNED_64, value + 1)


def _safe_line(
    value: str,
    maximum: int,
    *,
    parameter: str,
    source: str,
    address: str | None = None,
) -> tuple[str, bool]:
    """Sanitize one bounded line without scanning or copying an oversized input."""

    if type(value) is not str:
        raise _list_argument(
            "list-view text must be a string",
            parameter,
            source,
            address=address,
        )
    sanitizer = IncrementalParserSanitizer()
    fragments: list[str] = []
    input_bytes = 0
    truncated = False
    for offset in range(0, len(value), _TEXT_CHUNK_CHARACTERS):
        fragment = scalar_text(value[offset : offset + _TEXT_CHUNK_CHARACTERS])
        encoded = fragment.encode("utf-8")
        remaining = maximum - input_bytes
        if len(encoded) > remaining:
            accepted: list[str] = []
            for character in fragment:
                encoded_character = character.encode("utf-8")
                if len(encoded_character) > remaining:
                    break
                accepted.append(character)
                remaining -= len(encoded_character)
            fragment = "".join(accepted)
            encoded = fragment.encode("utf-8")
            truncated = True
        input_bytes += len(encoded)
        if fragment:
            fragments.append(sanitizer.feed(fragment))
        if truncated or input_bytes == maximum:
            truncated = truncated or offset + _TEXT_CHUNK_CHARACTERS < len(value)
            break
    tail = sanitizer.finish()
    if tail:
        fragments.append(tail)
    safe = "".join(fragments).replace("\n", " ").replace("\r", " ")
    bounded = _bounded_text_bytes(safe, maximum)
    return bounded, truncated or len(bounded.encode("utf-8")) < len(safe.encode("utf-8"))


def _ascii_fold(value: str) -> str:
    return "".join(
        chr(ord(character) + 32) if "A" <= character <= "Z" else character
        for character in value
    )


def _ascii_fold_regex(value: str) -> str:
    output: list[str] = []
    escaped = False
    for character in value:
        if escaped:
            output.append(character)
            escaped = False
        elif character == "\\":
            output.append(character)
            escaped = True
        else:
            output.append(_ascii_fold(character))
    return "".join(output)


def _has_ascii_upper(value: str) -> bool:
    return any("A" <= character <= "Z" for character in value)


def _fuzzy_match(text: str, query: str, sensitive: bool) -> bool:
    haystack = text if sensitive else _ascii_fold(text)
    wanted = query if sensitive else _ascii_fold(query)
    position = 0
    for character in haystack:
        if position < len(wanted) and character == wanted[position]:
            position += 1
    return position == len(wanted)


def _natural_less(left: str, right: str) -> bool:
    left_at = 0
    right_at = 0
    while left_at < len(left) and right_at < len(right):
        left_digit = "0" <= left[left_at] <= "9"
        right_digit = "0" <= right[right_at] <= "9"
        if left_digit and right_digit:
            left_end = left_at
            right_end = right_at
            while left_end < len(left) and "0" <= left[left_end] <= "9":
                left_end += 1
            while right_end < len(right) and "0" <= right[right_end] <= "9":
                right_end += 1
            left_significant = left_at
            right_significant = right_at
            while left_significant + 1 < left_end and left[left_significant] == "0":
                left_significant += 1
            while right_significant + 1 < right_end and right[right_significant] == "0":
                right_significant += 1
            left_length = left_end - left_significant
            right_length = right_end - right_significant
            if left_length != right_length:
                return left_length < right_length
            left_number = left[left_significant:left_end]
            right_number = right[right_significant:right_end]
            if left_number != right_number:
                return left_number < right_number
            if left_end - left_at != right_end - right_at:
                return left_end - left_at < right_end - right_at
            left_at = left_end
            right_at = right_end
            continue
        if left[left_at] != right[right_at]:
            return ord(left[left_at]) < ord(right[right_at])
        left_at += 1
        right_at += 1
    return len(left) < len(right)


def _json_text(value: object) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def _list_config(config: WidgetConfig) -> WidgetConfig:
    if not isinstance(config, WidgetConfig):
        raise _list_argument(
            "ListView requires a WidgetConfig",
            "config",
            "avui.widgets.ListView",
        )
    return replace(
        config,
        type_name="ListView" if config.type_name == "Widget" else config.type_name,
        style_role=config.style_role or "listbox",
        focusable=True,
    )


def _payload(context: EventContext, name: str) -> object:
    payload = context.event.payload
    return payload.get(name) if isinstance(payload, Mapping) else None


def _payload_string(context: EventContext, name: str) -> str:
    value = _payload(context, name)
    return value if isinstance(value, str) else ""


def _payload_int(context: EventContext, name: str) -> int:
    value = _payload(context, name)
    return value if type(value) is int else 0


def _normalize_enum(
    value: str,
    enum_type: type[Enum],
    property_name: str,
    spellings: str,
) -> str:
    try:
        enum_type(value)
    except ValueError as error:
        raise PropertyError(
            f"list-view.{property_name}: expected {spellings}"
        ) from error
    return value


class ListView(DataWidget):
    """Virtualized view over an ordered stable-key model."""

    def __init__(
        self, config: WidgetConfig, model: KeyedListModel | None = None
    ) -> None:
        if model is not None and not isinstance(model, KeyedListModel):
            raise _list_argument(
                "list-view.model must be a KeyedListModel",
                "model",
                "avui.widgets.ListView",
            )
        super().__init__(_list_config(config))
        self._owned_model = model is None
        self._model = (
            model if model is not None else KeyedListModel(f"{config.id}.model", "id")
        )
        self._indices: list[int] = []
        self._cursor = KeyedCursor()
        self._hidden_cursor_key: StableKey | None = None
        self._scroll = KeyedScrollAnchor()
        self._eviction_marker = EvictionMarker()
        self._seen_dropped = self._model.buffer.dropped
        self._pre_update_at_tail = False
        self._selection = SelectionSet()
        self._selection_mode_value = ListSelectionMode.SINGLE
        self._sort_value = ListSortMode.NONE
        self._filter_mode_value = ListFilterMode.SUBSTRING
        self._filter_case_value = ListFilterCase.SMART
        self._filter_error = ""
        self._renderer_failed = False
        self._truncated_filter_inputs = 0
        self._truncated_empty_text_inputs = 0
        self._truncated_typeahead_inputs = 0
        self._truncated_rendered_items = 0
        self._typeahead_resets = 0
        self._renderer_failures = 0
        self._index_rejections = 0
        self._truncated_diagnostics = 0
        self._typeahead = ""
        self._typeahead_timer: int | None = None
        self._scheduler: Scheduler | None = None
        self._renderers: ItemRendererRegistry | None = None
        self._commands: CommandRegistry | None = None
        self._router: EventRouter | None = None
        from ._model_export import WidgetExportController

        self._export_controller = WidgetExportController()
        self._command_handlers: list[int] = []
        self._router_handlers: list[int] = []

        host = self.properties
        self._selection_mode = Property(
            host,
            "selection",
            PropertyDeclaration(
                str,
                ListSelectionMode.SINGLE.value,
                normalize=lambda value: _normalize_enum(
                    value,
                    ListSelectionMode,
                    "selection",
                    "none, single, or multi",
                ),
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._sort = Property(
            host,
            "sort",
            PropertyDeclaration(
                str,
                ListSortMode.NONE.value,
                normalize=lambda value: _normalize_enum(
                    value,
                    ListSortMode,
                    "sort",
                    "none, asc, desc, or natural",
                ),
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._filter = Property(
            host,
            "filter",
            PropertyDeclaration(
                str,
                "",
                normalize=self._normalize_filter,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._filter_mode = Property(
            host,
            "filter_mode",
            PropertyDeclaration(
                str,
                ListFilterMode.SUBSTRING.value,
                normalize=lambda value: _normalize_enum(
                    value,
                    ListFilterMode,
                    "filter_mode",
                    "regex, substring, or fuzzy",
                ),
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._filter_case = Property(
            host,
            "filter_case",
            PropertyDeclaration(
                str,
                ListFilterCase.SMART.value,
                normalize=lambda value: _normalize_enum(
                    value,
                    ListFilterCase,
                    "filter_case",
                    "smart, sensitive, or insensitive",
                ),
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._show_count = Property(
            host,
            "show_count",
            PropertyDeclaration(
                bool,
                False,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._empty_text = Property(
            host,
            "empty_text",
            PropertyDeclaration(
                str,
                "(empty)",
                normalize=self._normalize_empty_text,
                invalidation=InvalidationClass.PAINT,
                config_eligible=True,
            ),
        )
        self._item_renderer = Property(
            host,
            "item_renderer",
            PropertyDeclaration(
                str,
                "",
                normalize=self._normalize_item_renderer,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )

        self.declare_interaction_dimension("cursor", ("none", "present"), "none")
        self.declare_interaction_dimension("selected", ("none", "some"), "none")
        self.declare_persistence_field(
            PersistenceField("cursor_key", "object", None, Sensitivity.PUBLIC)
        )
        self.declare_persistence_field(
            PersistenceField("selection_keys", "array", [], Sensitivity.PUBLIC)
        )

        self._selection_mode.add_observer(self._selection_mode_changed)
        self._sort.add_observer(self._sort_changed)
        self._filter.add_observer(self._filter_changed)
        self._filter_mode.add_observer(self._filter_mode_changed)
        self._filter_case.add_observer(self._filter_case_changed)
        self._show_count.add_observer(self._show_count_changed)
        self._empty_text.add_observer(self._empty_text_changed)
        self._item_renderer.add_observer(self._item_renderer_changed)

        owner = weakref.ref(self)

        def model_changed(_model: object) -> None:
            selected = owner()
            if selected is not None:
                selected._note_model_change()

        self._model_subscription = self._model.subscribe(model_changed)
        self._model_finalizer = weakref.finalize(
            self, self._model.unsubscribe, self._model_subscription
        )
        DataWidget.set_empty_text(self, self._empty_text.get())
        self._rebuild_index()

    def _normalize_filter(self, value: str) -> str:
        selected, truncated = _safe_line(
            value,
            MAX_LIST_FILTER_BYTES,
            parameter="value",
            source="avui.widgets.ListView.set_filter",
            address=self.address,
        )
        if truncated:
            self._truncated_filter_inputs = _saturating_counter(
                self._truncated_filter_inputs
            )
        return selected

    def _normalize_empty_text(self, value: str) -> str:
        selected, truncated = _safe_line(
            value,
            256,
            parameter="text",
            source="avui.widgets.ListView.set_empty_text",
            address=self.address,
        )
        if truncated:
            self._truncated_empty_text_inputs = _saturating_counter(
                self._truncated_empty_text_inputs
            )
        return selected

    def _normalize_item_renderer(self, value: str) -> str:
        if len(value) > MAX_ITEM_RENDERER_NAME_BYTES:
            raise self._public_argument_failure(
                "set_item_renderer",
                "name",
                "list item renderer name exceeds 128 bytes",
            )
        if value and not valid_command_id(value):
            raise PropertyError(
                "list-view.item_renderer: expected a registered namespaced renderer"
            )
        return value

    @property
    def selection_mode_property(self) -> Property[str]:
        return self._selection_mode

    @property
    def sort_property(self) -> Property[str]:
        return self._sort

    @property
    def filter_property(self) -> Property[str]:
        return self._filter

    @property
    def filter_mode_property(self) -> Property[str]:
        return self._filter_mode

    @property
    def filter_case_property(self) -> Property[str]:
        return self._filter_case

    @property
    def show_count_property(self) -> Property[bool]:
        return self._show_count

    @property
    def empty_text_property(self) -> Property[str]:
        return self._empty_text

    @property
    def item_renderer_property(self) -> Property[str]:
        return self._item_renderer

    @property
    def model(self) -> KeyedListModel:
        return self._model

    @property
    def owns_model(self) -> bool:
        return self._owned_model

    @property
    def selection_mode(self) -> ListSelectionMode:
        return self._selection_mode_value

    def set_selection_mode(self, mode: ListSelectionMode) -> bool:
        if not isinstance(mode, ListSelectionMode):
            raise self._public_argument_failure(
                "set_selection_mode",
                "mode",
                "list selection mode must be a ListSelectionMode",
            )
        return self._selection_mode.set(mode.value)

    @property
    def sort_mode(self) -> ListSortMode:
        return self._sort_value

    def set_sort_mode(self, mode: ListSortMode) -> bool:
        if not isinstance(mode, ListSortMode):
            raise self._public_argument_failure(
                "set_sort_mode",
                "mode",
                "list sort mode must be a ListSortMode",
            )
        return self._sort.set(mode.value)

    @property
    def filter(self) -> str:
        return self._filter.get()

    def set_filter(self, value: str) -> bool:
        return self._filter.set(value)

    def clear_filter(self) -> bool:
        return self._filter.set("")

    @property
    def filter_mode(self) -> ListFilterMode:
        return self._filter_mode_value

    def set_filter_mode(self, mode: ListFilterMode) -> bool:
        if not isinstance(mode, ListFilterMode):
            raise self._public_argument_failure(
                "set_filter_mode",
                "mode",
                "list filter mode must be a ListFilterMode",
            )
        return self._filter_mode.set(mode.value)

    @property
    def filter_case(self) -> ListFilterCase:
        return self._filter_case_value

    def set_filter_case(self, mode: ListFilterCase) -> bool:
        if not isinstance(mode, ListFilterCase):
            raise self._public_argument_failure(
                "set_filter_case",
                "mode",
                "list filter case must be a ListFilterCase",
            )
        return self._filter_case.set(mode.value)

    @property
    def show_count(self) -> bool:
        return self._show_count.get()

    def set_show_count(self, value: bool) -> bool:
        return self._show_count.set(value)

    @property
    def empty_text(self) -> str:
        return self._empty_text.get()

    def set_empty_text(self, text: str) -> bool:
        return self._empty_text.set(text)

    @property
    def item_renderer(self) -> str:
        return self._item_renderer.get()

    def set_item_renderer(self, name: str) -> bool:
        return self._item_renderer.set(name)

    @property
    def visible_item_count(self) -> int:
        return len(self._indices)

    @property
    def index_vector(self) -> tuple[int, ...]:
        return tuple(self._indices)

    @property
    def cursor_key(self) -> StableKey | None:
        return self._cursor.key

    @property
    def cursor_identity(self) -> StableKey | None:
        key = (
            self._hidden_cursor_key
            if self._hidden_cursor_key is not None
            else self._cursor.key
        )
        return deepcopy(key)

    @property
    def cursor_row(self) -> int:
        return self._cursor.row

    @property
    def selection(self) -> SelectionSet:
        return self._selection

    @property
    def scroll_row(self) -> int:
        return self._scroll.row

    @property
    def scroll_anchor(self) -> StableKey | None:
        return self._scroll.key

    def capture_persistence_field(self, key: str) -> JsonValue:
        if key == "cursor_key":
            cursor = self.cursor_identity
            return None if cursor is None else {"key": cursor}
        if key == "selection_keys":
            return list(self._selection.keys)
        return super().capture_persistence_field(key)

    def restore_persistence_field(self, key: str, value: JsonValue) -> None:
        if key == "cursor_key":
            if value is None:
                return
            if not isinstance(value, dict) or "key" not in value:
                raise WidgetError(
                    "list-view.persistence: cursor key must be {key: ...} or null"
                )
            restored = value["key"]
            if type(restored) in {bool, int, float, str}:
                stable = cast(StableKey, restored)
                if self._model.contains_key(stable):
                    self._hidden_cursor_key = deepcopy(stable)
                    self._reconcile_identity()
            return
        if key == "selection_keys":
            if not isinstance(value, list):
                raise WidgetError(
                    "list-view.persistence: selection keys must be an array"
                )
            if len(value) > SelectionSet.MAX_SELECTIONS:
                raise WidgetError(
                    "list-view.persistence: selection key bound exceeded"
                )
            self._selection.clear()
            for item in value:
                if type(item) in {bool, int, float, str}:
                    stable = cast(StableKey, item)
                    if self._model.contains_key(stable):
                        self._selection.select(stable)
            self.set_interaction(
                "selected", "none" if self._selection.empty else "some"
            )
            self.mark_invalidated(InvalidationClass.PAINT)
            return
        super().restore_persistence_field(key, value)

    @property
    def filter_error(self) -> str:
        return self._filter_error

    @property
    def style_parts(self) -> Sequence[str]:
        return ("cursor", "selected", "match", "count", "eviction")

    def _selection_mode_changed(self, _old: str, value: str) -> None:
        self._selection_mode_value = ListSelectionMode(value)
        if self._selection_mode_value is ListSelectionMode.NONE:
            self.clear_selection()
        elif (
            self._selection_mode_value is ListSelectionMode.SINGLE
            and self._selection.size > 1
        ):
            first = self._selection.keys[0]
            self._selection.clear()
            self._selection.select(first)
            self._announce_selection()

    def _sort_changed(self, _old: str, value: str) -> None:
        self._sort_value = ListSortMode(value)
        self._rebuild_index()

    def _filter_changed(self, _old: str, _value: str) -> None:
        self._rebuild_index(announce_filter=True)

    def _filter_mode_changed(self, _old: str, value: str) -> None:
        self._filter_mode_value = ListFilterMode(value)
        self._rebuild_index(announce_filter=True)

    def _filter_case_changed(self, _old: str, value: str) -> None:
        self._filter_case_value = ListFilterCase(value)
        self._rebuild_index(announce_filter=True)

    def _show_count_changed(self, _old: bool, _value: bool) -> None:
        self._keep_cursor_visible()

    def _empty_text_changed(self, _old: str, value: str) -> None:
        DataWidget.set_empty_text(self, value)

    def _item_renderer_changed(self, _old: str, _value: str) -> None:
        self._rebuild_index()

    def _record_at(self, row: int) -> JsonObject:
        return self._model.at(self._indices[row])

    def _key_at(self, row: int) -> StableKey:
        record = self._record_at(row)
        return cast(StableKey, deepcopy(record[self._model.declared_key]))

    def _find_visible_key(self, key: StableKey) -> int | None:
        model_index = self._model.find(key)
        if model_index is None:
            return None
        try:
            return self._indices.index(model_index)
        except ValueError:
            return None

    @staticmethod
    def _default_record_text(record: JsonObject) -> str:
        for field in ("label", "value", "name", "text"):
            if field in record:
                return _json_text(record[field])
        return _json_text(record)

    def _render_record(self, record: JsonObject) -> tuple[str, str]:
        if not self.item_renderer:
            rendered, truncated = _safe_line(
                self._default_record_text(record),
                MAX_RENDERED_ITEM_BYTES,
                parameter="record",
                source="avui.widgets.ListView._render_record",
                address=self.address,
            )
            if truncated:
                self._truncated_rendered_items = _saturating_counter(
                    self._truncated_rendered_items
                )
            return (rendered, "")
        renderer = item_renderer(self._renderers, self.item_renderer)
        if renderer is None:
            self._renderer_failures = _saturating_counter(self._renderer_failures)
            return (
                "(renderer error)",
                f"renderer {self.item_renderer!r} is not registered",
            )
        try:
            rendered = renderer(cast(dict[str, Any], deepcopy(record)))
            if type(rendered) is not str:
                self._renderer_failures = _saturating_counter(
                    self._renderer_failures
                )
                return (
                    "(renderer error)",
                    f"renderer {self.item_renderer!r} must return a string",
                )
        except BaseException:
            self._renderer_failures = _saturating_counter(self._renderer_failures)
            return (
                "(renderer error)",
                f"renderer {self.item_renderer!r} failed",
            )
        selected, truncated = _safe_line(
            rendered,
            MAX_RENDERED_ITEM_BYTES,
            parameter="renderer result",
            source="avui.widgets.ListView._render_record",
            address=self.address,
        )
        if truncated:
            self._truncated_rendered_items = _saturating_counter(
                self._truncated_rendered_items
            )
        return (selected, "")

    def _case_sensitive(self) -> bool:
        return self._filter_case_value is ListFilterCase.SENSITIVE or (
            self._filter_case_value is ListFilterCase.SMART
            and _has_ascii_upper(self.filter)
        )

    def _record_matches(
        self, value: str, regex: BoundedRegex | None
    ) -> tuple[bool, str]:
        if not self.filter:
            return (True, "")
        sensitive = self._case_sensitive()
        if self._filter_mode_value is ListFilterMode.REGEX:
            assert regex is not None
            subject = value if sensitive else _ascii_fold(value)
            result = regex.search(subject)
            if result.budget_exceeded:
                return (False, "filter pattern exceeded the per-item budget")
            return (result.matched, "")
        if self._filter_mode_value is ListFilterMode.FUZZY:
            return (_fuzzy_match(value, self.filter, sensitive), "")
        if sensitive:
            return (self.filter in value, "")
        return (_ascii_fold(self.filter) in _ascii_fold(value), "")

    def _set_filter_error(self, message: str) -> None:
        selected, truncated = _safe_line(
            message,
            MAX_LIST_DIAGNOSTIC_BYTES,
            parameter="message",
            source="avui.widgets.ListView._set_filter_error",
            address=self.address,
        )
        self._filter_error = selected
        if truncated:
            self._truncated_diagnostics = _saturating_counter(
                self._truncated_diagnostics
            )

    def _at_tail(self) -> bool:
        if not self._indices:
            return True
        viewport = max(
            1,
            self.content_rect.size.height - (1 if self.show_count else 0),
        )
        return self._scroll.row + viewport >= len(self._indices)

    def _note_scrolled(self) -> None:
        self._eviction_marker.observe_scroll(at_tail=self._at_tail())

    def _note_model_change(self) -> None:
        # Tail-pinning is judged against the pre-update view (a viewport at
        # the newest record stays pinned across the eviction), with the
        # post-update view as the fallback.
        self._pre_update_at_tail = self._at_tail()
        self._rebuild_index()

    def _reconcile_identity(self) -> None:
        previous_anchor = self._scroll.key
        seen_dropped = self._seen_dropped
        dropped = self._model.buffer.dropped
        self._seen_dropped = dropped
        self._selection.prune(self._model.contains_key)
        desired_cursor = (
            self._hidden_cursor_key
            if self._hidden_cursor_key is not None
            else self._cursor.key
        )
        if desired_cursor is not None and not self._model.contains_key(desired_cursor):
            desired_cursor = None
            self._hidden_cursor_key = None
        desired_row = (
            None if desired_cursor is None else self._find_visible_key(desired_cursor)
        )
        if desired_row is not None:
            self._cursor.scroll_to(desired_row, len(self._indices), self._key_at)
            self._hidden_cursor_key = None
        else:
            if desired_cursor is not None:
                self._hidden_cursor_key = deepcopy(desired_cursor)
            self._cursor.reanchor(
                len(self._indices), self._key_at, self._find_visible_key
            )
        self._scroll.reanchor(len(self._indices), self._key_at, self._find_visible_key)
        if self._indices and self._cursor.key is None:
            self._cursor.scroll_to(0, len(self._indices), self._key_at)
        if self._indices and self._scroll.key is None:
            self._scroll.scroll_to(0, len(self._indices), self._key_at)
        evicted_anchor: StableKey | None = None
        if (
            previous_anchor is not None
            and self._indices
            and not self._model.contains_key(previous_anchor)
            and dropped > seen_dropped
        ):
            evicted_anchor = previous_anchor
        if self._eviction_marker.active:
            anchor = self._eviction_marker.anchor_key
            if anchor is not None and self._model.contains_key(anchor):
                self._eviction_marker.clear()
        self._eviction_marker.observe_update(
            evicted_anchor=evicted_anchor,
            dropped_delta=dropped - seen_dropped,
            at_tail=self._pre_update_at_tail or self._at_tail(),
            model_empty=not self._indices,
        )
        self.set_interaction(
            "cursor", "present" if self._cursor.key is not None else "none"
        )
        self.set_interaction("selected", "none" if self._selection.empty else "some")
        self._keep_cursor_visible()

    def _rebuild_index(self, announce_filter: bool = False) -> None:
        next_indices: list[int] = []
        self._filter_error = ""
        self._renderer_failed = False
        regex: BoundedRegex | None = None
        if self._model.size > MAX_LIST_INDEX_ROWS:
            self._index_rejections = _saturating_counter(self._index_rejections)
            self._set_filter_error(
                "list-view index row ceiling exceeded "
                f"({self._model.size}/{MAX_LIST_INDEX_ROWS})"
            )
        elif self.filter and self._filter_mode_value is ListFilterMode.REGEX:
            pattern = (
                self.filter
                if self._case_sensitive()
                else _ascii_fold_regex(self.filter)
            )
            try:
                regex = BoundedRegex(pattern)
            except RegexCompileError as compile_error:
                self._set_filter_error(
                    f"invalid filter at {compile_error.position}: "
                    f"{compile_error.message}"
                )
        if (
            not self._filter_error
            and self.item_renderer
            and self.mounted
            and item_renderer(self._renderers, self.item_renderer) is None
        ):
            self._set_filter_error(
                f"renderer {self.item_renderer!r} is not registered"
            )
            self._renderer_failed = True
            self._renderer_failures = _saturating_counter(self._renderer_failures)

        needs_rendered_index = (
            bool(self.filter) or self._sort_value is not ListSortMode.NONE
        )
        if not self._filter_error and not needs_rendered_index:
            next_indices = list(range(self._model.size))
        elif not self._filter_error:
            projected: list[tuple[int, str]] = []
            projected_bytes = 0
            for index in range(self._model.size):
                text, render_error = self._render_record(self._model.at(index))
                if render_error:
                    self._renderer_failed = True
                    self._set_filter_error(render_error)
                    break
                matched, match_error = self._record_matches(text, regex)
                if match_error:
                    self._set_filter_error(match_error)
                    break
                if matched:
                    if self._sort_value is ListSortMode.NONE:
                        next_indices.append(index)
                        continue
                    text_bytes = len(text.encode("utf-8"))
                    if text_bytes > MAX_LIST_INDEX_TEXT_BYTES - projected_bytes:
                        self._index_rejections = _saturating_counter(
                            self._index_rejections
                        )
                        self._set_filter_error(
                            "list-view sort projection exceeds its "
                            f"{MAX_LIST_INDEX_TEXT_BYTES}-byte ceiling"
                        )
                        break
                    projected_bytes += text_bytes
                    projected.append((index, text))

        if not self._filter_error and self._sort_value is not ListSortMode.NONE:

            def compare(left: tuple[int, str], right: tuple[int, str]) -> int:
                left_value = left[1]
                right_value = right[1]
                if self._sort_value is ListSortMode.NATURAL:
                    if _natural_less(left_value, right_value):
                        return -1
                    if _natural_less(right_value, left_value):
                        return 1
                    return 0
                if left_value == right_value:
                    return 0
                ascending = left_value < right_value
                if self._sort_value is ListSortMode.DESC:
                    ascending = not ascending
                return -1 if ascending else 1

            projected.sort(key=cmp_to_key(compare))
            next_indices = [index for index, _text in projected]

        self._indices = [] if self._filter_error else next_indices
        self._reconcile_identity()
        if self._filter_error:
            self.set_presentation_state(PresentationState.ERROR, self._filter_error)
        elif not self._indices:
            self.set_presentation_state(PresentationState.EMPTY)
        else:
            self.set_presentation_state(PresentationState.NORMAL)
        if announce_filter:
            self._announce_filter()
        self.mark_invalidated(InvalidationClass.MEASURE)

    @property
    def visible_range(self) -> VisibleRange:
        rows = max(
            0,
            self.content_rect.size.height
            - (1 if self.show_count else 0)
            - (1 if self._eviction_marker.active else 0),
        )
        return compute_visible_range(len(self._indices), self._scroll.row, rows)

    def _keep_cursor_visible(self) -> None:
        if not self._indices or self._cursor.key is None:
            return
        # A preselected row has no viewport yet. Deferring the scroll to
        # arrange avoids treating an unmounted list as a one-row window.
        if not self.content_rect.size.height:
            return
        viewport = max(
            1,
            self.content_rect.size.height
            - (1 if self.show_count else 0)
            - (1 if self._eviction_marker.active else 0),
        )
        before = self._scroll.row
        cursor_row = self._cursor.row
        if cursor_row < before:
            self._scroll.scroll_to(cursor_row, len(self._indices), self._key_at)
        elif cursor_row >= before + viewport:
            self._scroll.scroll_to(
                cursor_row - viewport + 1,
                len(self._indices),
                self._key_at,
            )
        if self._scroll.row != before:
            self._note_scrolled()

    def move_cursor(self, delta: int) -> bool:
        if type(delta) is not int:
            raise self._public_argument_failure(
                "move_cursor",
                "delta",
                "list cursor delta must be an integer",
            )
        if not self._indices or delta == 0:
            return False
        before = self._cursor.row
        self._cursor.scroll_by(delta, len(self._indices), self._key_at)
        self._hidden_cursor_key = None
        self._keep_cursor_visible()
        self.set_interaction("cursor", "present")
        self.mark_invalidated(InvalidationClass.PAINT)
        return self._cursor.row != before

    def move_cursor_edge(self, end: bool) -> bool:
        if type(end) is not bool:
            raise self._public_argument_failure(
                "move_cursor_edge",
                "end",
                "list cursor edge flag must be a boolean",
            )
        if not self._indices:
            return False
        before = self._cursor.row
        self._cursor.scroll_to(
            len(self._indices) - 1 if end else 0,
            len(self._indices),
            self._key_at,
        )
        self._hidden_cursor_key = None
        self._keep_cursor_visible()
        self.mark_invalidated(InvalidationClass.PAINT)
        return self._cursor.row != before

    def move_cursor_page(self, pages: int) -> bool:
        if type(pages) is not int:
            raise self._public_argument_failure(
                "move_cursor_page",
                "pages",
                "list cursor page delta must be an integer",
            )
        page = max(
            1,
            self.content_rect.size.height - (2 if self.show_count else 1),
        )
        return self.move_cursor(pages * page)

    def _announce_selection(self) -> None:
        self.set_interaction("selected", "none" if self._selection.empty else "some")
        if self.mounted:
            self.emit_event(
                "list.selection_changed",
                {
                    "keys": list(self._selection.keys),
                    "count": self._selection.size,
                    "mode": self._selection_mode.get(),
                },
            )
        self.mark_invalidated(InvalidationClass.SEMANTICS)

    def toggle_selection(self) -> bool:
        key = self._cursor.key
        if self._selection_mode_value is ListSelectionMode.NONE or key is None:
            return False
        if self._selection_mode_value is ListSelectionMode.SINGLE:
            unchanged = self._selection.size == 1 and self._selection.contains(key)
            self._selection.clear()
            self._selection.select(key)
            if unchanged:
                return False
        else:
            was_selected = self._selection.contains(key)
            now_selected = self._selection.toggle(key)
            if not was_selected and not now_selected:
                self._diagnose("list-view.select: selection bound reached")
                return False
        self._announce_selection()
        return True

    def select_all(self) -> bool:
        if self._selection_mode_value is ListSelectionMode.NONE or not self._indices:
            return False
        self._selection.clear()
        if self._selection_mode_value is ListSelectionMode.SINGLE:
            key = self._cursor.key
            if key is None:
                return False
            self._selection.select(key)
        else:
            for row in range(len(self._indices)):
                if not self._selection.select(self._key_at(row)):
                    break
        self._announce_selection()
        return True

    def clear_selection(self) -> bool:
        if self._selection.empty:
            return False
        self._selection.clear()
        self._announce_selection()
        return True

    def replace_selection(self, keys: Sequence[object]) -> bool:
        if isinstance(keys, (str, bytes)) or not isinstance(keys, Sequence):
            raise self._public_argument_failure(
                "replace_selection",
                "keys",
                "list selection replacement must be a sequence",
            )
        try:
            key_count = len(keys)
        except BaseException as error:
            raise self._public_argument_failure(
                "replace_selection",
                "keys",
                "list selection replacement length could not be read",
            ) from error
        if key_count > SelectionSet.MAX_SELECTIONS:
            raise WidgetError("list-view.selection: selection bound exceeded")
        try:
            owned_keys = tuple(keys[index] for index in range(key_count))
        except BaseException as error:
            raise self._public_argument_failure(
                "replace_selection",
                "keys",
                "list selection replacement could not be consumed",
            ) from error
        if self._selection_mode_value is ListSelectionMode.NONE and owned_keys:
            raise WidgetError("list-view.selection: selection is disabled")
        if (
            self._selection_mode_value is ListSelectionMode.SINGLE
            and len(owned_keys) > 1
        ):
            raise WidgetError("list-view.selection: single mode accepts one key")
        selected = SelectionSet()
        for key in owned_keys:
            if not self._model.contains_key(key):
                raise WidgetError("list-view.selection: key is unavailable")
            if not selected.select(key):
                raise WidgetError("list-view.selection: duplicate key")
        if self._selection.keys == selected.keys:
            return False
        self._selection.clear()
        for key in selected.keys:
            self._selection.select(key)
        self._announce_selection()
        return True

    def activate_cursor(self) -> bool:
        key = self._cursor.key
        if key is None or not self.mounted:
            return False
        return self.emit_event(
            "list.item_activated",
            {
                "key": key,
                "record": self._record_at(self._cursor.row),
                "position": self._cursor.row + 1,
                "set_size": len(self._indices),
            },
        )

    def click_row(self, row: int) -> bool:
        if type(row) is not int:
            raise self._public_argument_failure(
                "click_row",
                "row",
                "list click row must be an integer",
            )
        if not 0 <= row < len(self._indices):
            return False
        self._cursor.scroll_to(row, len(self._indices), self._key_at)
        self._hidden_cursor_key = None
        self._keep_cursor_visible()
        if self._selection_mode_value is not ListSelectionMode.NONE:
            self.toggle_selection()
        self.mark_invalidated(InvalidationClass.PAINT)
        return True

    def scroll_to(self, row: int) -> None:
        if type(row) is not int or row < 0:
            raise self._public_argument_failure(
                "scroll_to",
                "row",
                "list scroll row must be a non-negative integer",
            )
        self._scroll.scroll_to(row, len(self._indices), self._key_at)
        self._note_scrolled()
        self.mark_invalidated(InvalidationClass.PAINT)

    def scroll_to_anchor(self, anchor: StableKey) -> bool:
        row = self._find_visible_key(anchor)
        if row is None:
            return False
        self.scroll_to(row)
        return True

    def scroll_rows(self, delta: int) -> bool:
        if type(delta) is not int:
            raise self._public_argument_failure(
                "scroll_rows",
                "delta",
                "list scroll delta must be an integer",
            )
        if not self._indices or delta == 0:
            return False
        before = self._scroll.row
        self._scroll.scroll_by(delta, len(self._indices), self._key_at)
        self._note_scrolled()
        self.mark_invalidated(InvalidationClass.PAINT)
        return self._scroll.row != before

    def _reset_typeahead(self) -> None:
        self._typeahead = ""
        self._typeahead_timer = None

    def type_ahead(self, inserted: str) -> bool:
        value, truncated = _safe_line(
            inserted,
            MAX_LIST_TYPEAHEAD_BYTES,
            parameter="inserted",
            source="avui.widgets.ListView.type_ahead",
            address=self.address,
        )
        if truncated:
            self._truncated_typeahead_inputs = _saturating_counter(
                self._truncated_typeahead_inputs
            )
        if not value or not self._indices:
            return False
        if len((self._typeahead + value).encode("utf-8")) > MAX_LIST_TYPEAHEAD_BYTES:
            self._typeahead = ""
            self._typeahead_resets = _saturating_counter(self._typeahead_resets)
        self._typeahead += value
        if self._scheduler is not None:
            if self._typeahead_timer is not None:
                self._scheduler.cancel(self._typeahead_timer)
            owner = weakref.ref(self)

            def reset() -> None:
                selected = owner()
                if selected is not None:
                    selected._reset_typeahead()

            self._typeahead_timer = self._scheduler.call_later(
                LIST_TYPEAHEAD_RESET_MS, reset, self.widget_scope
            )
        query = _ascii_fold(self._typeahead)
        for step in range(1, len(self._indices) + 1):
            row = (self._cursor.row + step) % len(self._indices)
            rendered, _error = self._render_record(self._record_at(row))
            if _ascii_fold(rendered).startswith(query):
                self._cursor.scroll_to(row, len(self._indices), self._key_at)
                self._hidden_cursor_key = None
                self._keep_cursor_visible()
                self.mark_invalidated(InvalidationClass.PAINT)
                return True
        return False

    def _announce_filter(self) -> None:
        if self.mounted:
            self.emit_event(
                "list.filter_changed",
                {
                    "filter": self.filter,
                    "mode": self._filter_mode.get(),
                    "case": self._filter_case.get(),
                    "matched": len(self._indices),
                    "total": self._model.size,
                    "error": self._filter_error or None,
                },
            )

    def _diagnose(self, message: str) -> None:
        if self.tree is not None:
            self.tree.diagnose(message)

    def paint_content(self, painter: Painter) -> None:
        content = self.content_rect
        if content.empty:
            return
        painter.fill(content, self.resolved_style())
        visible = self.visible_range
        marker_offset = 1 if self._eviction_marker.active else 0
        if marker_offset:
            marker_style = self.resolved_part_style("eviction")
            marker_style = replace(marker_style, attrs=marker_style.attrs | Attr.DIM)
            painter.write_text(
                Point(content.origin.x, content.origin.y),
                ellipsize(
                    EVICTION_MARKER_TEXT, content.size.width, EllipsisPlacement.END
                ),
                marker_style,
            )
        for row in range(visible.first, visible.end):
            y = content.origin.y + marker_offset + row - visible.first
            full, _error = self._render_record(self._record_at(row))
            fitted = ellipsize(full, content.size.width, EllipsisPlacement.END)
            style = self.resolved_style()
            if self._selection.contains(self._key_at(row)):
                selected = self.resolved_part_style("selected")
                selected = replace(selected, attrs=selected.attrs | Attr.REVERSE)
                style = style.merge(selected)
            if self._cursor.key is not None and row == self._cursor.row:
                cursor = self.resolved_part_style("cursor")
                cursor = replace(cursor, attrs=cursor.attrs | Attr.UNDERLINE)
                style = style.merge(cursor)
            painter.write_text(Point(content.origin.x, y), fitted, style)

            if self.filter and self._filter_mode_value is ListFilterMode.SUBSTRING:
                sensitive = self._case_sensitive()
                haystack = full if sensitive else _ascii_fold(full)
                needle = self.filter if sensitive else _ascii_fold(self.filter)
                found = haystack.find(needle)
                if found >= 0:
                    before = full[:found]
                    match = full[found : found + len(needle)]
                    cell = text_width(before)
                    if (
                        cell < content.size.width
                        and cell + text_width(match) <= content.size.width
                    ):
                        match_style = self.resolved_part_style("match")
                        match_style = replace(
                            match_style,
                            attrs=match_style.attrs | Attr.UNDERLINE,
                        )
                        painter.write_text(
                            Point(content.origin.x + cell, y),
                            match,
                            style.merge(match_style),
                        )
            elif self.filter:
                match_style = self.resolved_part_style("match")
                match_style = replace(
                    match_style, attrs=match_style.attrs | Attr.UNDERLINE
                )
                painter.write_text(
                    Point(content.origin.x, y),
                    fitted,
                    style.merge(match_style),
                )
        if self.show_count and content.size.height > 0:
            count = f"{len(self._indices)}/{self._model.size}"
            if self._model.buffer.dropped:
                count += f" · {self._model.buffer.dropped} dropped"
            if self._model.malformed_count:
                count += f" · {self._model.malformed_count} malformed"
            count_style = self.resolved_part_style("count")
            count_style = replace(count_style, attrs=count_style.attrs | Attr.DIM)
            painter.write_text(
                Point(content.origin.x, content.bottom - 1),
                ellipsize(count, content.size.width, EllipsisPlacement.END),
                count_style,
            )

    def on_enter_presentation_state(self, state: PresentationState) -> None:
        if state is not PresentationState.EMPTY:
            return
        self._cursor.scroll_to(0, 0, None)
        self._scroll.scroll_to(0, 0, None)
        self.set_interaction("cursor", "none")
        if self._model.size == 0:
            self._hidden_cursor_key = None
            self._selection.clear()
            self.set_interaction("selected", "none")

    def on_measure(self, _context: LayoutContext, available: Size) -> Size:
        return available

    def on_arrange(self, _context: LayoutContext, _content: Rect) -> None:
        self._keep_cursor_visible()

    def _register_commands(self) -> None:
        if self._commands is None:
            return
        from avui.persistence.export import ExportDataset, ExportScope

        from ._model_export import MODEL_EXPORT_COMMAND_SCHEMA

        commands = self._commands
        definitions = (
            (
                "list.cursor_move",
                "Move list cursor",
                (ArgField("delta", ArgKind.INTEGER, required=True),),
            ),
            (
                "list.cursor_next",
                "Move list cursor forward",
                (ArgField("count", ArgKind.INTEGER),),
            ),
            (
                "list.cursor_prev",
                "Move list cursor backward",
                (ArgField("count", ArgKind.INTEGER),),
            ),
            (
                "list.cursor_home",
                "Move list cursor to first item",
                (ArgField("count", ArgKind.INTEGER),),
            ),
            (
                "list.cursor_end",
                "Move list cursor to last item",
                (ArgField("count", ArgKind.INTEGER),),
            ),
            (
                "list.cursor_page",
                "Move list cursor by pages",
                (ArgField("delta", ArgKind.INTEGER, required=True),),
            ),
            (
                "list.cursor_edge",
                "Move list cursor to edge",
                (ArgField("edge", ArgKind.STRING, required=True),),
            ),
            ("list.select_toggle", "Toggle list selection", ()),
            ("list.select_all", "Select all list items", ()),
            ("list.select_clear", "Clear list selection", ()),
            (
                "list.filter",
                "Filter list",
                (ArgField("query", ArgKind.STRING, required=True),),
            ),
            ("list.filter_clear", "Clear list filter", ()),
            ("list.sort_cycle", "Cycle list sorting", ()),
            ("model.export", "Export model content", MODEL_EXPORT_COMMAND_SCHEMA),
        )
        for command_id, title, schema in definitions:
            if not commands.is_registered(command_id):
                commands.register_command(command_id, title, schema)

        owner = weakref.ref(self)

        def add(
            command_id: str,
            handler: Callable[[ListView, CommandContext], CommandResult],
            enabled: Callable[[ListView, CommandContext], bool] | None = None,
        ) -> None:
            def guarded_enabled(context: CommandContext) -> bool:
                selected = owner()
                return selected is not None and (
                    enabled is None or enabled(selected, context)
                )

            def guarded_handler(context: CommandContext) -> CommandResult:
                selected = owner()
                if selected is None:
                    return CommandResult.failed("list view was destroyed")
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
            "list.cursor_move",
            lambda selected, context: selected._cursor_command(
                int(context.args.get("delta", 0))
            ),
            lambda selected, _context: selected.visible_item_count > 0,
        )

        def cursor_count(
            context: CommandContext, command: str
        ) -> int | CommandResult:
            count = int(context.args.get("count", 1))
            if count < 0:
                return CommandResult.failed(
                    f"list-view.{command}: count must be an unsigned integer"
                )
            return count

        def next_handler(
            selected: ListView, context: CommandContext
        ) -> CommandResult:
            count = cursor_count(context, "cursor_next")
            if isinstance(count, CommandResult):
                return count
            return selected._cursor_command(count)

        def previous_handler(
            selected: ListView, context: CommandContext
        ) -> CommandResult:
            count = cursor_count(context, "cursor_prev")
            if isinstance(count, CommandResult):
                return count
            return selected._cursor_command(-count)

        def home_handler(
            selected: ListView, context: CommandContext
        ) -> CommandResult:
            count = cursor_count(context, "cursor_home")
            if isinstance(count, CommandResult):
                return count
            selected.move_cursor_edge(False)
            return CommandResult.completed()

        def end_handler(
            selected: ListView, context: CommandContext
        ) -> CommandResult:
            count = cursor_count(context, "cursor_end")
            if isinstance(count, CommandResult):
                return count
            selected.move_cursor_edge(True)
            return CommandResult.completed()

        def has_items(selected: ListView, _context: CommandContext) -> bool:
            return selected.visible_item_count > 0

        add("list.cursor_next", next_handler, has_items)
        add("list.cursor_prev", previous_handler, has_items)
        add("list.cursor_home", home_handler, has_items)
        add("list.cursor_end", end_handler, has_items)
        add(
            "list.cursor_page",
            lambda selected, context: selected._page_command(
                int(context.args.get("delta", 0))
            ),
            has_items,
        )

        def edge_handler(selected: ListView, context: CommandContext) -> CommandResult:
            edge = context.args.get("edge")
            if edge not in {"start", "end"}:
                return CommandResult.failed(
                    "list-view.cursor_edge: edge must be start or end"
                )
            selected.move_cursor_edge(edge == "end")
            return CommandResult.completed()

        add("list.cursor_edge", edge_handler, has_items)
        add(
            "list.select_toggle",
            lambda selected, _context: (
                CommandResult.completed()
                if selected.toggle_selection()
                else CommandResult.failed("list-view.select: selection unchanged")
            ),
            lambda selected, _context: (
                selected.selection_mode is not ListSelectionMode.NONE
                and selected.cursor_key is not None
            ),
        )
        add(
            "list.select_all",
            lambda selected, _context: (
                CommandResult.completed()
                if selected.select_all()
                else CommandResult.failed("list-view.select_all: selection disabled")
            ),
            lambda selected, _context: (
                selected.selection_mode is not ListSelectionMode.NONE
                and selected.visible_item_count > 0
            ),
        )
        add(
            "list.select_clear",
            lambda selected, _context: selected._clear_command(),
        )

        def filter_handler(
            selected: ListView, context: CommandContext
        ) -> CommandResult:
            selected.set_filter(str(context.args.get("query", "")))
            if selected.filter_error:
                return CommandResult.failed(selected.filter_error)
            return CommandResult.completed({"matched": selected.visible_item_count})

        add("list.filter", filter_handler)
        add(
            "list.filter_clear",
            lambda selected, _context: selected._filter_clear_command(),
        )

        def sort_handler(selected: ListView, _context: CommandContext) -> CommandResult:
            next_mode = {
                ListSortMode.NONE: ListSortMode.ASC,
                ListSortMode.ASC: ListSortMode.DESC,
                ListSortMode.DESC: ListSortMode.NATURAL,
                ListSortMode.NATURAL: ListSortMode.NONE,
            }[selected.sort_mode]
            selected.set_sort_mode(next_mode)
            return CommandResult.completed({"sort": next_mode.value})

        add("list.sort_cycle", sort_handler)
        add(
            "model.export",
            lambda selected, context: selected._export_controller.start(
                context,
                selected.address,
                lambda scope: ExportDataset(
                    tuple(
                        selected._model.at(index)
                        for index in (
                            selected._indices
                            if scope is ExportScope.WHAT_I_SEE
                            else range(selected._model.size)
                        )
                    )
                ),
            ),
            lambda selected, _context: selected._export_controller.available,
        )

    def _cursor_command(self, delta: int) -> CommandResult:
        self.move_cursor(delta)
        return CommandResult.completed()

    def _page_command(self, delta: int) -> CommandResult:
        self.move_cursor_page(delta)
        return CommandResult.completed()

    def _clear_command(self) -> CommandResult:
        self.clear_selection()
        return CommandResult.completed()

    def _filter_clear_command(self) -> CommandResult:
        self.clear_filter()
        return CommandResult.completed({"matched": len(self._indices)})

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
            if key == "Up":
                command = ("list.cursor_move", {"delta": -1})
            elif key == "Down":
                command = ("list.cursor_move", {"delta": 1})
            elif key == "PageUp":
                command = ("list.cursor_page", {"delta": -1})
            elif key == "PageDown":
                command = ("list.cursor_page", {"delta": 1})
            elif key == "Home":
                command = ("list.cursor_edge", {"edge": "start"})
            elif key == "End":
                command = ("list.cursor_edge", {"edge": "end"})
            elif key == "Space":
                command = ("list.select_toggle", None)
            elif key == "Ctrl+A":
                command = ("list.select_all", None)
            elif key == "Enter":
                selected.activate_cursor()
                context.mark_handled()
                return
            if command is not None:
                context.dispatch_command(command[0], command[1])
                context.mark_handled()

        def text_input(context: EventContext) -> None:
            selected = owner()
            if selected is not None and selected.type_ahead(
                _payload_string(context, "text")
            ):
                context.mark_handled()

        def wheel_input(context: EventContext) -> None:
            selected = owner()
            if selected is None:
                return
            delta = _payload_int(context, "delta_y")
            if delta:
                selected.scroll_rows(-delta * _WHEEL_ROWS)
                context.mark_handled()

        def pointer_pressed(context: EventContext) -> None:
            selected = owner()
            if selected is None:
                return
            y = _payload_int(context, "y") - selected.content_rect.origin.y
            viewport = selected.content_rect.size.height - (
                1 if selected.show_count else 0
            )
            row = selected._scroll.row + y
            if 0 <= y < viewport and row < len(selected._indices):
                selected.click_row(row)
                context.mark_handled()

        for event_type, handler in (
            ("input.key.pressed", key_input),
            ("input.text", text_input),
            ("input.mouse.wheel", wheel_input),
            ("input.mouse.pressed", pointer_pressed),
        ):
            self._router_handlers.append(router.add_handler(self, event_type, handler))

    def on_mount(self) -> None:
        owner = self.tree
        if owner is None:
            return
        self._scheduler = owner.scheduler
        self._renderers = owner.item_renderer_registry
        self._commands = owner.command_registry
        self._router = owner.router
        if self._commands is not None:
            self._export_controller.attach(
                owner.queue,
                self._commands,
                owner.export_service,
                owner.operator_audit,
                owner.scheduler,
                self.widget_scope,
                "list-view",
            )
        self._register_commands()
        self._register_input_handlers()
        self._rebuild_index()

    def _detach_runtime_services(self) -> None:
        self._export_controller.detach("list view was unmounted")
        scheduler, self._scheduler = self._scheduler, None
        typeahead_timer, self._typeahead_timer = self._typeahead_timer, None
        commands, self._commands = self._commands, None
        router, self._router = self._router, None
        command_handlers = tuple(self._command_handlers)
        router_handlers = tuple(self._router_handlers)
        self._command_handlers.clear()
        self._router_handlers.clear()
        self._renderers = None
        self._reset_typeahead()
        errors: list[BaseException] = []
        if scheduler is not None and typeahead_timer is not None:
            try:
                scheduler.cancel(typeahead_timer)
            except BaseException as error:
                errors.append(error)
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
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("list view runtime detach failed", errors)

    def on_unmount(self) -> None:
        self._detach_runtime_services()

    def on_dispose(self) -> None:
        errors: list[BaseException] = []
        try:
            self._detach_runtime_services()
        except BaseException as error:
            errors.append(error)
        try:
            if self._model_finalizer.alive:
                self._model_finalizer()
        except BaseException as error:
            errors.append(error)
        self._model_subscription = 0
        try:
            super().on_dispose()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("list view disposal failed", errors)

    def inspect(self) -> dict[str, Any]:
        output = super().inspect()
        visible = self.visible_range
        options: list[dict[str, object]] = []
        for row in range(visible.first, visible.end):
            key = self._key_at(row)
            label, _error = self._render_record(self._record_at(row))
            options.append(
                {
                    "key": key,
                    "label": label,
                    "position_in_set": row + 1,
                    "set_size": len(self._indices),
                    "selected": self._selection.contains(key),
                    "cursor": self._cursor.key is not None and row == self._cursor.row,
                }
            )
        output["accessibility"] = {
            "role": "listbox",
            "set_size": len(self._indices),
            "options": options,
            "description": (
                None
                if not self.filter
                else f"{len(self._indices)} of {self._model.size} items"
            ),
        }
        output["list_view"] = {
            "model": self._model.id,
            "row_key": self._model.declared_key,
            "model_size": self._model.size,
            "visible_size": len(self._indices),
            "model_counters": {
                "capacity": self._model.buffer.capacity,
                "eviction": self._model.buffer.policy.value,
                "dropped": self._model.buffer.dropped,
                "ingested": self._model.buffer.ingested,
                "summarized": self._model.buffer.summarized,
                "malformed": self._model.malformed_count,
                "key_collisions": self._model.key_collisions,
            },
            "selection_mode": self._selection_mode.get(),
            "sort": self._sort.get(),
            "filter": self.filter,
            "filter_mode": self._filter_mode.get(),
            "filter_case": self._filter_case.get(),
            "filter_error": self._filter_error or None,
            "show_count": self.show_count,
            "empty_text": self.empty_text,
            "item_renderer": self.item_renderer,
            "renderer_failed": self._renderer_failed,
            "cursor_key": self.cursor_identity,
            "cursor_visible_key": self._cursor.key,
            "cursor_row": self._cursor.row,
            "selection_keys": list(self._selection.keys),
            "scroll_key": self._scroll.key,
            "scroll_row": self._scroll.row,
            "eviction_marker": {
                "active": self._eviction_marker.active,
                "text": EVICTION_MARKER_TEXT,
                "anchor_key": self._eviction_marker.anchor_key,
                "events": self._eviction_marker.events,
                "under_scroll": self._eviction_marker.under_scroll,
            },
            "visible_range": {
                "first": visible.first,
                "count": visible.count,
                "overscan_first": visible.overscan_first,
                "overscan_count": visible.overscan_count,
            },
            "typeahead": self._typeahead,
            "resource_counters": {
                "truncated_filter_inputs": self._truncated_filter_inputs,
                "truncated_empty_text_inputs": self._truncated_empty_text_inputs,
                "truncated_typeahead_inputs": self._truncated_typeahead_inputs,
                "truncated_rendered_items": self._truncated_rendered_items,
                "typeahead_resets": self._typeahead_resets,
                "renderer_failures": self._renderer_failures,
                "index_rejections": self._index_rejections,
                "truncated_diagnostics": self._truncated_diagnostics,
                "renderer_registry_rejected": (
                    0 if self._renderers is None else self._renderers.rejected
                ),
            },
            "bounds": {
                "max_filter_bytes": MAX_LIST_FILTER_BYTES,
                "max_typeahead_bytes": MAX_LIST_TYPEAHEAD_BYTES,
                "max_rendered_item_bytes": MAX_RENDERED_ITEM_BYTES,
                "max_index_rows": MAX_LIST_INDEX_ROWS,
                "max_index_text_bytes": MAX_LIST_INDEX_TEXT_BYTES,
                "max_diagnostic_bytes": MAX_LIST_DIAGNOSTIC_BYTES,
                "max_selection_keys": SelectionSet.MAX_SELECTIONS,
                "max_item_renderer_name_bytes": MAX_ITEM_RENDERER_NAME_BYTES,
                "max_item_renderers": MAX_ITEM_RENDERERS,
            },
        }
        return output
