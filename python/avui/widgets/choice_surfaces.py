"""Overlay-backed Select, Menu, and CommandPalette widgets (AVUI-WID-024/036)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace
from enum import Enum
import json
from typing import Any, cast
import weakref

from avui.commands import (
    CommandContext,
    CommandRegistry,
    CommandResult,
    CommandStatus,
    HandlerTier,
    valid_command_alias_id,
)
from avui.core import Point, Rect, Size, Visibility
from avui.data import KeyedListModel, StableKey
from avui.events import EventContext, EventRouter
from avui.focus import (
    FocusManager,
    OutsidePressPolicy,
    ScopeConfig,
)
from avui.layout import EllipsisPlacement, LayoutContext
from avui.render import Attr, Painter
from avui.runtime import Scheduler
from avui.text import graphemes, sanitize, text_width
from avui.widget import (
    DataWidget,
    EMPTY_PLACEHOLDER,
    InvalidationClass,
    PresentationState,
    Property,
    PropertyDeclaration,
    Widget,
    WidgetConfig,
    WidgetTree,
)

from .text import ellipsize


MAX_CHOICE_FILTER_BYTES = 1024
MAX_MENU_TYPEAHEAD_BYTES = 128
MAX_SUBMENU_ITEMS = 4096
MAX_MENU_DEPTH = 8
POPUP_WIDTH_SAMPLE = 1000
MAX_POPUP_ROWS = 12
MENU_TYPEAHEAD_RESET_MS = 1000
MAX_CHOICE_LABEL_BYTES = 64 * 1024
MAX_DISABLED_REASON_BYTES = 1024


class ChoiceSurfaceKind(str, Enum):
    SELECT = "select"
    MENU = "menu"
    COMMAND_PALETTE = "palette"


_TYPE_NAMES = {
    ChoiceSurfaceKind.SELECT: "Select",
    ChoiceSurfaceKind.MENU: "Menu",
    ChoiceSurfaceKind.COMMAND_PALETTE: "CommandPalette",
}
_STYLE_ROLES = {
    ChoiceSurfaceKind.SELECT: "combobox",
    ChoiceSurfaceKind.MENU: "menu",
    ChoiceSurfaceKind.COMMAND_PALETTE: "dialog",
}
_EVENT_NAMES = {
    ChoiceSurfaceKind.SELECT: "select.chosen",
    ChoiceSurfaceKind.MENU: "menu.invoked",
    ChoiceSurfaceKind.COMMAND_PALETTE: "palette.invoked",
}
_OPEN_COMMANDS = {
    ChoiceSurfaceKind.SELECT: "select.open",
    ChoiceSurfaceKind.MENU: "menu.invoke",
    ChoiceSurfaceKind.COMMAND_PALETTE: "palette.open",
}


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


def _safe_line(value: str, maximum: int) -> str:
    if not isinstance(value, str):
        raise TypeError("choice-surface text must be a string")
    return _bounded_text_bytes(sanitize(value).replace("\n", " "), maximum)


def _ascii_fold(value: str) -> str:
    return "".join(
        chr(ord(character) + 32) if "A" <= character <= "Z" else character
        for character in value
    )


def _key_token(key: StableKey) -> tuple[str, StableKey]:
    if type(key) is bool:
        return ("boolean", key)
    if type(key) in {int, float}:
        return ("number", key)
    return ("string", key)


def _key_text(key: StableKey) -> str:
    if isinstance(key, str):
        return key
    return json.dumps(key, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _choice_config(config: WidgetConfig, kind: ChoiceSurfaceKind) -> WidgetConfig:
    return replace(
        config,
        type_name=(
            _TYPE_NAMES[kind]
            if config.type_name == "Widget"
            else config.type_name
        ),
        style_role=config.style_role or _STYLE_ROLES[kind],
        focusable=True,
        activation_command=config.activation_command or _OPEN_COMMANDS[kind],
    )


def _payload(context: EventContext) -> Mapping[str, Any]:
    value = context.event.payload
    return value if isinstance(value, Mapping) else {}


def _payload_string(context: EventContext, name: str) -> str:
    value = _payload(context).get(name)
    return value if isinstance(value, str) else ""


def _payload_bool(context: EventContext, name: str) -> bool:
    value = _payload(context).get(name)
    return value if type(value) is bool else False


def _payload_int(context: EventContext, name: str) -> int:
    value = _payload(context).get(name)
    return value if type(value) is int else 0


def _accepted(result: CommandResult) -> bool:
    return result.status in {CommandStatus.COMPLETED, CommandStatus.PENDING}


def _command_failure(result: CommandResult) -> str:
    if result.error:
        return result.error
    return {
        CommandStatus.DISABLED: "command is disabled",
        CommandStatus.UNKNOWN: "command is unknown",
        CommandStatus.CANCELLED: "command was cancelled",
        CommandStatus.FAILED: "command failed",
    }.get(result.status, "")


@dataclass(slots=True)
class _ChoiceItem:
    key: StableKey
    label: str
    command: str = ""
    command_args: dict[str, Any] = field(default_factory=dict)
    separator: bool = False
    explicit_disabled: bool = False
    disabled_reason: str = ""
    children: list[_ChoiceItem] = field(default_factory=list)


class _ChoicePopupPanel(Widget):
    def __init__(self, identifier: str, owner: ChoiceSurface) -> None:
        super().__init__(
            WidgetConfig(
                identifier,
                type_name="ChoicePopupPanel",
                style_role="choice-popup",
                focusable=True,
            )
        )
        self._owner = weakref.ref(owner)
        self._router: EventRouter | None = None
        self._handlers: list[int] = []

    def on_measure(self, _context: LayoutContext, available: Size) -> Size:
        return available

    def on_paint(self, painter: Painter) -> None:
        owner = self._owner()
        if owner is not None:
            owner._paint_popup(painter, self.content_rect)

    def on_mount(self) -> None:
        owner = self._owner()
        self._router = None if self.tree is None else self.tree.router
        if owner is None or self._router is None:
            return
        selected = weakref.ref(owner)

        def key_input(context: EventContext) -> None:
            surface = selected()
            if surface is None:
                return
            key = _payload_string(context, "key")
            repeat = _payload_bool(context, "repeat")
            handled = True
            if key == "Up":
                surface.move_cursor(-1)
            elif key == "Down":
                surface.move_cursor(1)
            elif key == "Home":
                surface.move_cursor_edge(False)
            elif key == "End":
                surface.move_cursor_edge(True)
            elif key == "Right" and surface.kind is ChoiceSurfaceKind.MENU:
                surface.open_submenu()
            elif key == "Left" and surface.kind is ChoiceSurfaceKind.MENU:
                surface.close_submenu()
            elif key == "Enter":
                if not repeat:
                    surface._invoker_trace_id = context.event.trace_id
                    surface.choose_cursor()
            elif key == "Escape":
                if (
                    surface.kind is not ChoiceSurfaceKind.MENU
                    or not surface.close_submenu()
                ):
                    surface.dismiss_popup()
            elif key == "Backspace" and surface.kind is not ChoiceSurfaceKind.MENU:
                surface._erase_filter_cluster()
            else:
                handled = False
            if handled:
                context.mark_handled()

        def text_input(context: EventContext) -> None:
            surface = selected()
            if surface is None:
                return
            value = _payload_string(context, "text")
            changed = (
                surface._menu_typeahead(value)
                if surface.kind is ChoiceSurfaceKind.MENU
                else surface._append_filter(value)
            )
            if changed:
                context.mark_handled()

        def pointer_moved(context: EventContext) -> None:
            surface = selected()
            if surface is not None and surface._popup_pointer(
                Point(
                    _payload_int(context, "x"),
                    _payload_int(context, "y"),
                ),
                choose_item=False,
                hover_only=True,
            ):
                context.mark_handled()

        def pointer_pressed(context: EventContext) -> None:
            surface = selected()
            if surface is None:
                return
            surface._invoker_trace_id = context.event.trace_id
            if surface._popup_pointer(
                Point(
                    _payload_int(context, "x"),
                    _payload_int(context, "y"),
                ),
                choose_item=True,
                hover_only=False,
            ):
                context.mark_handled()

        for event_type, handler in (
            ("input.key.pressed", key_input),
            ("input.text", text_input),
            ("input.mouse.moved", pointer_moved),
            ("input.mouse.pressed", pointer_pressed),
        ):
            self._handlers.append(
                self._router.add_handler(self, event_type, handler)
            )

    def _detach(self) -> None:
        if self._router is not None:
            for handler in self._handlers:
                self._router.remove_handler(handler)
        self._handlers.clear()
        self._router = None

    def on_unmount(self) -> None:
        self._detach()

    def on_dispose(self) -> None:
        self._detach()


class _ChoicePopupLayer(Widget):
    def __init__(self, identifier: str, owner: ChoiceSurface) -> None:
        super().__init__(
            WidgetConfig(
                identifier,
                type_name="ChoicePopupLayer",
                style_role="choice-overlay",
            )
        )
        self._owner = weakref.ref(owner)
        self._panel = _ChoicePopupPanel(f"{identifier}/panel", owner)
        self.add_child(self._panel)

    @property
    def panel(self) -> _ChoicePopupPanel:
        return self._panel

    def on_measure(self, _context: LayoutContext, available: Size) -> Size:
        return available

    def on_arrange(self, context: LayoutContext, content: Rect) -> None:
        owner = self._owner()
        if owner is not None:
            owner._arrange_popup_panel(self._panel, context, content)


class ChoiceSurface(DataWidget):
    """Shared stable-key popup implementation for the three choice surfaces."""

    def __init__(
        self,
        config: WidgetConfig,
        model: KeyedListModel | None,
        kind: ChoiceSurfaceKind,
    ) -> None:
        if model is not None and not isinstance(model, KeyedListModel):
            raise TypeError("choice-surface.model must be a KeyedListModel")
        if not isinstance(kind, ChoiceSurfaceKind):
            raise TypeError("choice-surface kind must be a ChoiceSurfaceKind")
        super().__init__(_choice_config(config, kind))
        self._kind = kind
        self._owned_model = model is None
        self._model = (
            model
            if model is not None
            else KeyedListModel(f"{config.id}.model", "id")
        )
        self._items: list[_ChoiceItem] = []
        self._root_projection: list[int] = []
        self._separator_keys: list[StableKey] = []
        self._submenu_defs: list[dict[str, Any]] = []
        self._structure_error = ""
        self._cursor_key: StableKey | None = None
        self._selected_key: StableKey | None = None
        self._open_path: list[StableKey] = []
        self._scroll_rows: list[int] = [0]
        self._popup_open = False
        self._opening_pending = False
        self._invoker_view_id = ""
        self._invoker_scope_id = ""
        self._invoker_trace_id = ""
        self._typeahead = ""
        self._typeahead_timer: int | None = None
        self._scheduler: Scheduler | None = None
        self._commands: CommandRegistry | None = None
        self._router: EventRouter | None = None
        self._focus: FocusManager | None = None
        self._mounted_tree: WidgetTree | None = None
        self._command_handlers: list[int] = []
        self._router_handlers: list[int] = []

        host = self.properties
        self._placeholder = Property(
            host,
            "placeholder",
            PropertyDeclaration(
                str,
                "",
                normalize=lambda value: _safe_line(
                    value, MAX_CHOICE_LABEL_BYTES
                ),
                invalidation=InvalidationClass.PAINT,
                config_eligible=True,
            ),
        )
        self._filter = Property(
            host,
            "filter",
            PropertyDeclaration(
                str,
                "",
                normalize=lambda value: _safe_line(
                    value, MAX_CHOICE_FILTER_BYTES
                ),
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self.declare_interaction_dimension("cursor", ("none", "item"), "none")
        self.declare_interaction_dimension("open", ("closed", "open"), "closed")
        self._filter.add_observer(self._filter_changed)

        owner = weakref.ref(self)

        def model_changed(_model: object) -> None:
            surface = owner()
            if surface is not None:
                surface._rebuild_items()

        self._model_subscription = self._model.subscribe(model_changed)
        self._model_finalizer = weakref.finalize(
            self, self._model.unsubscribe, self._model_subscription
        )
        self._rebuild_items(diagnose_failure=False)

    @property
    def kind(self) -> ChoiceSurfaceKind:
        return self._kind

    @property
    def model(self) -> KeyedListModel:
        return self._model

    @property
    def owns_model(self) -> bool:
        return self._owned_model

    @property
    def placeholder_property(self) -> Property[str]:
        return self._placeholder

    @property
    def filter_property(self) -> Property[str]:
        return self._filter

    @property
    def placeholder(self) -> str:
        return self._placeholder.get()

    def set_placeholder(self, value: str) -> bool:
        return self._placeholder.set(value)

    @property
    def filter(self) -> str:
        return self._filter.get()

    def set_filter(self, value: str) -> bool:
        return self._filter.set(value)

    def clear_filter(self) -> bool:
        return self._filter.set("")

    @property
    def popup_open(self) -> bool:
        return self._popup_open

    @property
    def cursor_key(self) -> StableKey | None:
        return deepcopy(self._cursor_key)

    @property
    def selected_key(self) -> StableKey | None:
        return deepcopy(self._selected_key)

    @property
    def submenu_depth(self) -> int:
        return len(self._open_path)

    @property
    def visible_item_count(self) -> int:
        return len(self._root_projection)

    @property
    def structure_error(self) -> str:
        return self._structure_error

    @property
    def popup_root_id(self) -> str:
        return f"{self.identifier}/__choice_popup"

    @property
    def style_parts(self) -> Sequence[str]:
        return ("item", "separator", "disabled", "match")

    def _parse_item(
        self,
        record: object,
        where: str,
        separator_tokens: set[tuple[str, StableKey]],
    ) -> _ChoiceItem:
        if not isinstance(record, Mapping):
            raise ValueError(f"{where} must be an object")
        field = self._model.declared_key
        key = record.get(field)
        if type(key) not in {bool, int, float, str}:
            raise ValueError(f"{where} lacks usable key field {field!r}")
        if isinstance(key, float) and not (-float("inf") < key < float("inf")):
            raise ValueError(f"{where} lacks usable key field {field!r}")
        stable_key = cast(StableKey, deepcopy(key))
        label_value = record.get("label", _key_text(stable_key))
        if not isinstance(label_value, str):
            raise ValueError(f"{where} label must be a string")
        command = record.get("command", "")
        if not isinstance(command, str):
            raise ValueError(f"{where} command must be a string")
        if command and not valid_command_alias_id(command):
            raise ValueError(f"{where} command has an invalid ID")
        command_args = record.get("command_args", {})
        if not isinstance(command_args, Mapping):
            raise ValueError(f"{where} command_args must be an object")
        disabled = record.get("disabled", False)
        if type(disabled) is not bool:
            raise ValueError(f"{where} disabled must be a boolean")
        disabled_reason = record.get("disabled_reason", "")
        if not isinstance(disabled_reason, str):
            raise ValueError(f"{where} disabled_reason must be a string")
        return _ChoiceItem(
            stable_key,
            _safe_line(label_value, MAX_CHOICE_LABEL_BYTES),
            command,
            deepcopy(dict(command_args)),
            self._kind is ChoiceSurfaceKind.MENU
            and _key_token(stable_key) in separator_tokens,
            disabled,
            _safe_line(disabled_reason, MAX_DISABLED_REASON_BYTES),
        )

    def _build_items(self) -> list[_ChoiceItem]:
        all_items: dict[tuple[str, StableKey], _ChoiceItem] = {}
        roots: list[tuple[str, StableKey]] = []
        separators = {_key_token(key) for key in self._separator_keys}
        for index in range(self._model.size):
            item = self._parse_item(self._model.at(index), f"item {index}", separators)
            token = _key_token(item.key)
            if token in all_items:
                raise ValueError(f"duplicate menu/list key {_key_text(item.key)}")
            all_items[token] = item
            roots.append(token)

        if self._kind is not ChoiceSurfaceKind.MENU and self._submenu_defs:
            raise ValueError("submenus are supported only by menu")

        definitions: dict[
            tuple[str, StableKey], list[tuple[str, StableKey]]
        ] = {}
        submenu_count = 0
        for index, definition in enumerate(self._submenu_defs):
            if not isinstance(definition, Mapping) or set(definition) != {
                "parent",
                "items",
            }:
                raise ValueError(
                    f"submenu {index} must contain only scalar parent and array items"
                )
            parent = definition.get("parent")
            children = definition.get("items")
            if type(parent) not in {bool, int, float, str} or not isinstance(
                children, list
            ):
                raise ValueError(
                    f"submenu {index} must contain only scalar parent and array items"
                )
            if isinstance(parent, float) and not (
                -float("inf") < parent < float("inf")
            ):
                raise ValueError(
                    f"submenu {index} must contain only scalar parent and array items"
                )
            parent_key = cast(StableKey, parent)
            parent_token = _key_token(parent_key)
            if parent_token in definitions:
                raise ValueError(
                    f"duplicate submenu definition for parent {_key_text(parent_key)}"
                )
            child_tokens: list[tuple[str, StableKey]] = []
            for child_index, record in enumerate(children):
                submenu_count += 1
                if submenu_count > MAX_SUBMENU_ITEMS:
                    raise ValueError("submenu item count exceeds 4096")
                item = self._parse_item(
                    record,
                    f"submenu {index} item {child_index}",
                    separators,
                )
                token = _key_token(item.key)
                if token in all_items:
                    raise ValueError(
                        "duplicate key across menu structure: "
                        f"{_key_text(item.key)}"
                    )
                all_items[token] = item
                child_tokens.append(token)
            definitions[parent_token] = child_tokens

        reached: set[tuple[str, StableKey]] = set()
        visiting: set[tuple[str, StableKey]] = set()

        def expand(item: _ChoiceItem, depth: int) -> _ChoiceItem:
            token = _key_token(item.key)
            reached.add(token)
            children = definitions.get(token)
            if children is None:
                return item
            if depth + 1 >= MAX_MENU_DEPTH:
                raise ValueError(
                    f"submenu depth exceeds 8 at {_key_text(item.key)}"
                )
            if token in visiting:
                raise ValueError(f"submenu cycle at {_key_text(item.key)}")
            visiting.add(token)
            expanded: list[_ChoiceItem] = []
            for child_token in children:
                child = all_items.get(child_token)
                if child is None:
                    raise ValueError(
                        "submenu references missing item "
                        f"{_key_text(child_token[1])}"
                    )
                expanded.append(expand(deepcopy(child), depth + 1))
            visiting.remove(token)
            item.children = expanded
            return item

        output = [expand(deepcopy(all_items[token]), 0) for token in roots]
        for parent in definitions:
            if parent not in reached:
                raise ValueError(
                    "submenu parent is not reachable from the keyed root: "
                    f"{_key_text(parent[1])}"
                )
        return output

    def _rebuild_items(self, diagnose_failure: bool = True) -> None:
        previous = self._cursor_key
        try:
            next_items = self._build_items()
        except ValueError as error:
            self._structure_error = str(error)
            next_items = []
            if diagnose_failure:
                self._diagnose(
                    f"{self._kind.value} {self.identifier!r}: {error}"
                )
        else:
            self._structure_error = ""
        self._items = next_items

        valid_path: list[StableKey] = []
        level = self._items
        for key in self._open_path:
            found = next(
                (
                    item
                    for item in level
                    if _key_token(item.key) == _key_token(key) and item.children
                ),
                None,
            )
            if found is None:
                break
            valid_path.append(key)
            level = found.children
        self._open_path = valid_path
        self._scroll_rows = self._scroll_rows[: len(valid_path) + 1]
        self._scroll_rows.extend(
            [0] * (len(valid_path) + 1 - len(self._scroll_rows))
        )
        self._rebuild_projection()
        self._reconcile_cursor(previous)
        self._keep_cursor_visible()

        if self._model.size == 0:
            self.set_presentation_state(PresentationState.EMPTY)
        elif self.presentation_state is PresentationState.EMPTY:
            self.set_presentation_state(PresentationState.NORMAL)
        self.mark_invalidated(InvalidationClass.MEASURE)

    def _filter_changed(self, _old: str, _new: str) -> None:
        previous = self._cursor_key
        self._rebuild_projection()
        self._reconcile_cursor(previous)
        self._keep_cursor_visible()

    def _rebuild_projection(self) -> None:
        query = _ascii_fold(self.filter)
        self._root_projection = [
            index
            for index, item in enumerate(self._items)
            if self._kind is ChoiceSurfaceKind.MENU
            or not query
            or query in _ascii_fold(item.label)
        ]

    def _items_at_depth(self, depth: int) -> list[_ChoiceItem] | None:
        level = self._items
        if depth == 0:
            return level
        for at in range(depth):
            if at >= len(self._open_path):
                return None
            token = _key_token(self._open_path[at])
            found = next(
                (item for item in level if _key_token(item.key) == token),
                None,
            )
            if found is None:
                return None
            level = found.children
        return level

    def _indices_at_depth(self, depth: int) -> list[int]:
        if depth == 0:
            return list(self._root_projection)
        level = self._items_at_depth(depth)
        return [] if level is None else list(range(len(level)))

    def _item_at(self, depth: int, projected_row: int) -> _ChoiceItem | None:
        level = self._items_at_depth(depth)
        indices = self._indices_at_depth(depth)
        if level is None or not 0 <= projected_row < len(indices):
            return None
        return level[indices[projected_row]]

    def _current_item(self) -> _ChoiceItem | None:
        if self._cursor_key is None:
            return None
        level = self._items_at_depth(len(self._open_path))
        if level is None:
            return None
        token = _key_token(self._cursor_key)
        return next(
            (item for item in level if _key_token(item.key) == token), None
        )

    def _current_projected_row(self) -> int | None:
        if self._cursor_key is None:
            return None
        depth = len(self._open_path)
        level = self._items_at_depth(depth)
        if level is None:
            return None
        token = _key_token(self._cursor_key)
        for row, index in enumerate(self._indices_at_depth(depth)):
            if _key_token(level[index].key) == token:
                return row
        return None

    def _command_context(self) -> CommandContext:
        return CommandContext(
            target=self,
            view_id=self._invoker_view_id,
            scope_id=self._invoker_scope_id,
            trace_id=self._invoker_trace_id,
        )

    def _command_enabled(self, item: _ChoiceItem) -> bool:
        if not item.command:
            return True
        return self._commands is not None and self._commands.is_enabled(
            item.command, self._command_context()
        )

    def _selectable(self, item: _ChoiceItem) -> tuple[bool, str]:
        if item.separator:
            return False, "separator"
        if item.explicit_disabled:
            return False, item.disabled_reason or "disabled"
        if not self._command_enabled(item):
            return (
                False,
                item.disabled_reason
                or (
                    "command registry unavailable"
                    if self._commands is None
                    else "command unavailable"
                ),
            )
        return True, ""

    def _reconcile_cursor(self, previous: StableKey | None) -> None:
        depth = len(self._open_path)
        level = self._items_at_depth(depth)
        if previous is not None and level is not None:
            token = _key_token(previous)
            for index in self._indices_at_depth(depth):
                item = level[index]
                if _key_token(item.key) == token and self._selectable(item)[0]:
                    self._cursor_key = previous
                    self.set_interaction("cursor", "item")
                    return
        self._reset_to_first_selectable()

    def _reset_to_first_selectable(self) -> None:
        self._cursor_key = None
        depth = len(self._open_path)
        level = self._items_at_depth(depth)
        if level is not None:
            for index in self._indices_at_depth(depth):
                if self._selectable(level[index])[0]:
                    self._cursor_key = deepcopy(level[index].key)
                    break
        self.set_interaction(
            "cursor", "item" if self._cursor_key is not None else "none"
        )

    def _keep_cursor_visible(self) -> None:
        depth = len(self._open_path)
        while len(self._scroll_rows) <= depth:
            self._scroll_rows.append(0)
        row = self._current_projected_row()
        if row is None:
            self._scroll_rows[depth] = 0
        elif row < self._scroll_rows[depth]:
            self._scroll_rows[depth] = row
        elif row >= self._scroll_rows[depth] + MAX_POPUP_ROWS:
            self._scroll_rows[depth] = row - MAX_POPUP_ROWS + 1

    def move_cursor(self, delta: int) -> bool:
        if type(delta) is not int or delta == 0:
            return False
        depth = len(self._open_path)
        indices = self._indices_at_depth(depth)
        level = self._items_at_depth(depth)
        if level is None or not indices:
            return False
        current = -1
        if self._cursor_key is not None:
            token = _key_token(self._cursor_key)
            current = next(
                (
                    row
                    for row, index in enumerate(indices)
                    if _key_token(level[index].key) == token
                ),
                -1,
            )
        step = -1 if delta < 0 else 1
        candidate = current
        if candidate < 0:
            candidate = -1 if step > 0 else len(indices)
        for _attempt in indices:
            candidate = (candidate + step) % len(indices)
            item = level[indices[candidate]]
            if self._selectable(item)[0]:
                self._cursor_key = deepcopy(item.key)
                self.set_interaction("cursor", "item")
                self._keep_cursor_visible()
                self.mark_invalidated(InvalidationClass.PAINT)
                return True
        return False

    def move_cursor_edge(self, end: bool) -> bool:
        if type(end) is not bool:
            raise TypeError("choice cursor edge flag must be a boolean")
        depth = len(self._open_path)
        indices = self._indices_at_depth(depth)
        level = self._items_at_depth(depth)
        if level is None:
            return False
        candidates = reversed(indices) if end else iter(indices)
        for index in candidates:
            item = level[index]
            if self._selectable(item)[0]:
                self._cursor_key = deepcopy(item.key)
                self.set_interaction("cursor", "item")
                self._keep_cursor_visible()
                self.mark_invalidated(InvalidationClass.PAINT)
                return True
        return False

    def _set_cursor_at(
        self, depth: int, projected_row: int, pointer_hover: bool
    ) -> bool:
        pointed = self._item_at(depth, projected_row)
        if pointed is None or pointed.separator:
            return False
        if depth < len(self._open_path):
            self._open_path = self._open_path[:depth]
            self._scroll_rows = self._scroll_rows[: depth + 1]
        self._cursor_key = deepcopy(pointed.key)
        self.set_interaction("cursor", "item")
        self._keep_cursor_visible()
        if pointer_hover and self._kind is ChoiceSurfaceKind.MENU:
            selected = self._current_item()
            if (
                selected is not None
                and selected.children
                and self._selectable(selected)[0]
            ):
                self.open_submenu()
        self.mark_invalidated(InvalidationClass.PAINT)
        return True

    def open_submenu(self) -> bool:
        if self._kind is not ChoiceSurfaceKind.MENU:
            return False
        item = self._current_item()
        if (
            item is None
            or not item.children
            or not self._selectable(item)[0]
            or len(self._open_path) >= MAX_MENU_DEPTH - 1
        ):
            return False
        self._open_path.append(deepcopy(item.key))
        self._scroll_rows = self._scroll_rows[: len(self._open_path)]
        self._scroll_rows.extend(
            [0] * (len(self._open_path) + 1 - len(self._scroll_rows))
        )
        self._reset_to_first_selectable()
        self._keep_cursor_visible()
        self.mark_invalidated(InvalidationClass.ARRANGE)
        return True

    def close_submenu(self) -> bool:
        if self._kind is not ChoiceSurfaceKind.MENU or not self._open_path:
            return False
        parent = self._open_path.pop()
        self._scroll_rows = self._scroll_rows[: len(self._open_path) + 1]
        self._cursor_key = parent
        self.set_interaction("cursor", "item")
        self._keep_cursor_visible()
        self.mark_invalidated(InvalidationClass.ARRANGE)
        return True

    def _choose(self, item: _ChoiceItem) -> bool:
        selectable, reason = self._selectable(item)
        if not selectable:
            self._diagnose(
                f"{self._kind.value} {self.identifier!r} did not invoke "
                f"disabled item {item.label!r}: {reason}"
            )
            return False
        result = CommandResult.completed()
        if item.command:
            if self._commands is None:
                return False
            result = self._commands.invoke(
                item.command, item.command_args, self._command_context()
            )
            if not _accepted(result):
                self._diagnose(
                    f"{self._kind.value} {self.identifier!r} kept its popup "
                    f"open: {_command_failure(result)}"
                )
                return False
        previous = deepcopy(self._selected_key)
        if self._kind is ChoiceSurfaceKind.SELECT:
            self._selected_key = deepcopy(item.key)
        self.emit_event(
            _EVENT_NAMES[self._kind],
            {
                "key": deepcopy(item.key),
                "command": item.command or None,
                "previous": previous,
                "correlation": result.correlation_id,
            },
        )
        self.dismiss_popup()
        self.mark_invalidated(InvalidationClass.PAINT)
        return True

    def choose_cursor(self) -> bool:
        item = self._current_item()
        if item is None:
            return False
        if self._kind is ChoiceSurfaceKind.MENU and item.children:
            return self.open_submenu()
        return self._choose(item)

    def open_popup(self) -> bool:
        if self._popup_open or self._opening_pending:
            return False
        if self._mounted_tree is None or self._focus is None:
            self._diagnose(
                f"{self._kind.value} {self.identifier!r} cannot open without "
                "mounted overlay/focus services"
            )
            return False
        active = self._focus.active_scope
        if active is not None:
            self._invoker_scope_id = active.id
        if self._router is not None and self._router.dispatch_depth != 0:
            self._opening_pending = True
            selected = weakref.ref(self)

            def deferred_open() -> None:
                surface = selected()
                if surface is not None:
                    surface._opening_pending = False
                    surface.open_popup()

            queued = self._mounted_tree.defer_internal(
                deferred_open, f"{self.popup_root_id}:open"
            )
            if not queued:
                self._opening_pending = False
            return queued

        stale = self._mounted_tree.find(self.popup_root_id)
        if stale is not None and self._mounted_tree.unmount(self.popup_root_id) is None:
            self._diagnose(
                f"{self._kind.value} {self.identifier!r} could not recover its "
                "stale popup overlay"
            )
            return False
        self._open_path.clear()
        self._scroll_rows = [0]
        self._reconcile_cursor(self._cursor_key)
        self._keep_cursor_visible()

        layer = _ChoicePopupLayer(self.popup_root_id, self)
        panel = layer.panel
        try:
            self._mounted_tree.mount_owned_overlay_root(self, layer)
        except Exception as error:
            self._diagnose(
                f"{self._kind.value} {self.identifier!r} could not mount its "
                f"popup: {error}"
            )
            return False

        self._popup_open = True
        self.set_interaction("open", "open")
        self._focus.push_scope(
            ScopeConfig(
                self.popup_root_id,
                panel,
                panel,
                modal=True,
                outside_press=OutsidePressPolicy.DISMISS,
            ),
            "choice-popup-opened",
        )
        active = self._focus.active_scope
        if active is None or active.id != self.popup_root_id:
            self._remove_popup_visual()
            self._popup_open = False
            self.set_interaction("open", "closed")
            return False
        selected = weakref.ref(self)

        def outside_dismissed() -> None:
            surface = selected()
            if surface is not None:
                surface._outside_dismissed()

        self._focus.set_outside_dismiss_handler(
            self.popup_root_id, outside_dismissed
        )
        self.mark_invalidated(InvalidationClass.FULL)
        return True

    def _remove_popup_visual(self) -> None:
        owner_tree = self._mounted_tree
        if owner_tree is None or owner_tree.find(self.popup_root_id) is None:
            return
        if self._router is not None and self._router.dispatch_depth != 0:
            layer = owner_tree.find(self.popup_root_id)
            if layer is not None:
                layer.set_visibility(Visibility.HIDDEN)
            root_id = self.popup_root_id

            def remove() -> None:
                if owner_tree.find(root_id) is not None:
                    owner_tree.unmount(root_id)

            if not owner_tree.defer_internal(remove, f"{root_id}:close"):
                self._diagnose(
                    f"{self._kind.value} {self.identifier!r} hid its popup but "
                    "could not queue overlay removal; the next open or owner "
                    "unmount will recover it"
                )
        else:
            owner_tree.unmount(self.popup_root_id)

    def dismiss_popup(self) -> bool:
        if not self._popup_open:
            return False
        if self._focus is not None:
            active = self._focus.active_scope
            if active is not None and active.id == self.popup_root_id:
                self._focus.pop_scope("choice-popup-dismissed")
        self._remove_popup_visual()
        self._popup_open = False
        self._open_path.clear()
        self._scroll_rows = [0]
        self.set_interaction("open", "closed")
        self.mark_invalidated(InvalidationClass.FULL)
        return True

    def _outside_dismissed(self) -> None:
        if not self._popup_open:
            return
        self._remove_popup_visual()
        self._popup_open = False
        self._open_path.clear()
        self._scroll_rows = [0]
        self.set_interaction("open", "closed")
        self.mark_invalidated(InvalidationClass.FULL)

    def _append_filter(self, value: str) -> bool:
        if self._kind is ChoiceSurfaceKind.MENU or not value:
            return False
        self.set_filter(self.filter + _safe_line(value, MAX_CHOICE_FILTER_BYTES))
        return True

    def _erase_filter_cluster(self) -> bool:
        clusters = graphemes(self.filter)
        if not clusters:
            return False
        return self.set_filter("".join(clusters[:-1]))

    def _menu_typeahead(self, value: str) -> bool:
        if self._kind is not ChoiceSurfaceKind.MENU or not value:
            return False
        self._typeahead += _safe_line(value, MAX_MENU_TYPEAHEAD_BYTES)
        while len(self._typeahead.encode("utf-8")) > MAX_MENU_TYPEAHEAD_BYTES:
            clusters = graphemes(self._typeahead)
            self._typeahead = "".join(clusters[1:])
        query = _ascii_fold(self._typeahead)
        depth = len(self._open_path)
        level = self._items_at_depth(depth)
        if level is not None:
            for index in self._indices_at_depth(depth):
                item = level[index]
                if self._selectable(item)[0] and _ascii_fold(item.label).startswith(
                    query
                ):
                    self._cursor_key = deepcopy(item.key)
                    self.set_interaction("cursor", "item")
                    self._keep_cursor_visible()
                    self.mark_invalidated(InvalidationClass.PAINT)
                    break
        if self._scheduler is not None:
            if self._typeahead_timer is not None:
                self._scheduler.cancel(self._typeahead_timer)
            selected = weakref.ref(self)

            def reset() -> None:
                surface = selected()
                if surface is not None:
                    surface._reset_typeahead()

            self._typeahead_timer = self._scheduler.call_later(
                MENU_TYPEAHEAD_RESET_MS, reset, self.widget_scope
            )
        return True

    def _reset_typeahead(self) -> None:
        self._typeahead = ""
        self._typeahead_timer = None

    def _validate_structure_with(
        self,
        separators: list[StableKey],
        submenus: list[dict[str, Any]],
    ) -> tuple[bool, str]:
        previous_separators = self._separator_keys
        previous_submenus = self._submenu_defs
        self._separator_keys = separators
        self._submenu_defs = submenus
        try:
            self._build_items()
        except ValueError as error:
            return False, str(error)
        finally:
            self._separator_keys = previous_separators
            self._submenu_defs = previous_submenus
        return True, ""

    def _diagnose(self, message: str) -> None:
        if self._mounted_tree is not None:
            self._mounted_tree.diagnose(message)

    def _popup_header_rows(self) -> int:
        return 0 if self._kind is ChoiceSurfaceKind.MENU else 1

    def _popup_row_count(self, depth: int) -> int:
        return min(MAX_POPUP_ROWS, max(1, len(self._indices_at_depth(depth))))

    def _popup_column_widths(self, available: int) -> list[int]:
        columns = len(self._open_path) + 1
        desired = [12] * columns
        for depth in range(columns):
            level = self._items_at_depth(depth)
            indices = self._indices_at_depth(depth)
            for index in indices[:POPUP_WIDTH_SAMPLE]:
                if level is None:
                    break
                item = level[index]
                width = min(40, text_width(item.label) + 4)
                if item.children:
                    width = min(40, width + 2)
                enabled, reason = self._selectable(item)
                if not enabled and not item.separator:
                    width = min(40, width + 3 + min(20, text_width(reason)))
                desired[depth] = max(desired[depth], width)
        if columns == 1 and self._popup_header_rows() != 0:
            desired[0] = max(desired[0], min(40, text_width(self.filter) + 4))
        gaps = columns - 1
        if sum(desired) + gaps <= available:
            return desired
        share = max(1, (available - gaps) // columns)
        desired = [share] * columns
        used = share * columns + gaps
        index = 0
        while used < available and index < len(desired):
            desired[index] += 1
            used += 1
            index += 1
        return desired

    def _popup_rect(self, viewport: Rect) -> Rect:
        if viewport.empty:
            return Rect(viewport.origin, Size())
        widths = self._popup_column_widths(viewport.size.width)
        width = min(viewport.size.width, max(1, sum(widths) + len(widths) - 1))
        rows = max(
            (self._popup_row_count(depth) for depth in range(len(widths))),
            default=1,
        )
        height = min(
            viewport.size.height,
            max(1, rows + self._popup_header_rows()),
        )
        x = self.content_rect.origin.x
        y = self.content_rect.bottom
        if self._kind is ChoiceSurfaceKind.COMMAND_PALETTE:
            x = viewport.origin.x + (viewport.size.width - width) // 2
            y = viewport.origin.y + viewport.size.height // 4
        elif y + height > viewport.bottom:
            y = self.content_rect.origin.y - height
        x = max(viewport.origin.x, min(x, viewport.right - width))
        y = max(viewport.origin.y, min(y, viewport.bottom - height))
        return Rect.from_xywh(x, y, width, height)

    def _arrange_popup_panel(
        self, panel: Widget, context: LayoutContext, viewport: Rect
    ) -> None:
        panel._measure_layout(context, viewport.size)
        panel._arrange_layout(context, self._popup_rect(viewport))

    def _paint_popup(self, painter: Painter, panel: Rect) -> None:
        if panel.empty:
            return
        painter.fill(panel, self.resolved_style())
        widths = self._popup_column_widths(panel.size.width)
        x = panel.origin.x
        if self._popup_header_rows() != 0:
            shown = self.filter or self.placeholder
            painter.write_text(
                panel.origin,
                ellipsize(
                    f"/ {shown}", panel.size.width, EllipsisPlacement.END
                ),
                self.resolved_part_style("match"),
            )

        for depth, column_width in enumerate(widths):
            level = self._items_at_depth(depth)
            indices = self._indices_at_depth(depth)
            scroll = self._scroll_rows[depth] if depth < len(self._scroll_rows) else 0
            top = panel.origin.y + self._popup_header_rows()
            available_rows = panel.size.height - self._popup_header_rows()
            if not indices:
                painter.write_text(
                    Point(x, top),
                    ellipsize(
                        EMPTY_PLACEHOLDER,
                        column_width,
                        EllipsisPlacement.END,
                    ),
                    self.resolved_part_style("item"),
                )
            for row in range(available_rows):
                projected = scroll + row
                if level is None or projected >= len(indices):
                    break
                item = level[indices[projected]]
                style = self.resolved_part_style("item")
                cursor = (
                    depth == len(self._open_path)
                    and self._cursor_key is not None
                    and _key_token(item.key) == _key_token(self._cursor_key)
                )
                if cursor:
                    style = replace(
                        style,
                        attrs=style.attrs | Attr.REVERSE | Attr.UNDERLINE,
                    )
                enabled, reason = self._selectable(item)
                if not enabled and not item.separator:
                    unavailable = self.resolved_part_style("disabled")
                    unavailable = replace(
                        unavailable, attrs=unavailable.attrs | Attr.DIM
                    )
                    style = style.merge(unavailable)
                if item.separator:
                    text_value = "-" * max(1, column_width)
                    style = style.merge(self.resolved_part_style("separator"))
                else:
                    text_value = ("> " if cursor else "  ") + item.label
                    if item.children:
                        text_value += " >"
                    if not enabled:
                        text_value += f" ({reason})"
                if (
                    self.filter
                    and self._kind is not ChoiceSurfaceKind.MENU
                    and _ascii_fold(self.filter) in _ascii_fold(item.label)
                ):
                    match = self.resolved_part_style("match")
                    match = replace(match, attrs=match.attrs | Attr.BOLD)
                    style = style.merge(match)
                painter.fill(
                    Rect.from_xywh(x, top + row, column_width, 1), style
                )
                painter.write_text(
                    Point(x, top + row),
                    ellipsize(
                        text_value, column_width, EllipsisPlacement.END
                    ),
                    style,
                )
            x += column_width
            if depth + 1 < len(widths) and x < panel.right:
                for y in range(panel.origin.y, panel.bottom):
                    painter.write_text(
                        Point(x, y),
                        "|",
                        self.resolved_part_style("separator"),
                    )
                x += 1

    def _popup_pointer(
        self, point: Point, *, choose_item: bool, hover_only: bool
    ) -> bool:
        if not self._popup_open or self._mounted_tree is None:
            return False
        panel_widget = self._mounted_tree.find(f"{self.popup_root_id}/panel")
        if panel_widget is None or not panel_widget.content_rect.contains_point(point):
            return False
        panel = panel_widget.content_rect
        if point.y < panel.origin.y + self._popup_header_rows():
            return True
        widths = self._popup_column_widths(panel.size.width)
        x = panel.origin.x
        depth = len(widths)
        for index, width in enumerate(widths):
            if x <= point.x < x + width:
                depth = index
                break
            x += width + 1
        if depth >= len(widths):
            return True
        scroll = self._scroll_rows[depth] if depth < len(self._scroll_rows) else 0
        row = scroll + point.y - panel.origin.y - self._popup_header_rows()
        if not self._set_cursor_at(depth, row, hover_only):
            return True
        if choose_item:
            item = self._current_item()
            if item is not None:
                if self._kind is ChoiceSurfaceKind.MENU and item.children:
                    self.open_submenu()
                else:
                    self._choose(item)
        return True

    def paint_content(self, painter: Painter) -> None:
        content = self.content_rect
        if content.empty:
            return
        painter.fill(content, self.resolved_style())
        label = self.placeholder
        if self._kind is ChoiceSurfaceKind.SELECT and self._selected_key is not None:
            token = _key_token(self._selected_key)
            selected = next(
                (item for item in self._items if _key_token(item.key) == token),
                None,
            )
            if selected is not None:
                label = selected.label
        if not label:
            label = {
                ChoiceSurfaceKind.SELECT: "(select)",
                ChoiceSurfaceKind.MENU: "Menu",
                ChoiceSurfaceKind.COMMAND_PALETTE: "Command palette",
            }[self._kind]
        text_value = (
            f"> {label}"
            if self._kind is ChoiceSurfaceKind.COMMAND_PALETTE
            else f"{label} v"
        )
        painter.write_text(
            content.origin,
            ellipsize(text_value, content.size.width, EllipsisPlacement.END),
            self.resolved_style(),
        )

    def on_measure(self, _context: LayoutContext, available: Size) -> Size:
        return available

    def on_enter_presentation_state(self, state: PresentationState) -> None:
        if state is PresentationState.EMPTY:
            self._cursor_key = None
            self._open_path.clear()
            self._scroll_rows = [0]
            self.set_interaction("cursor", "none")

    def _register_commands(self) -> None:
        if self._commands is None:
            return
        command_id = _OPEN_COMMANDS[self._kind]
        if not self._commands.is_registered(command_id):
            self._commands.register_command(
                command_id, f"Open {self._kind.value}"
            )
        selected = weakref.ref(self)

        def enabled(_context: CommandContext) -> bool:
            surface = selected()
            return surface is not None and surface.mounted

        def open_handler(context: CommandContext) -> CommandResult:
            surface = selected()
            if surface is None:
                return CommandResult.failed("choice surface was destroyed")
            surface._invoker_view_id = context.view_id
            surface._invoker_scope_id = context.scope_id
            surface._invoker_trace_id = context.trace_id
            surface.open_popup()
            return CommandResult.completed(
                {"open": surface._popup_open or surface._opening_pending}
            )

        self._command_handlers.append(
            self._commands.add_handler(
                command_id,
                HandlerTier.WIDGET_LOCAL,
                self.identifier,
                enabled,
                open_handler,
            )
        )

    def _register_trigger_handlers(self) -> None:
        if self._router is None:
            return
        selected = weakref.ref(self)

        def key_input(context: EventContext) -> None:
            surface = selected()
            if surface is None:
                return
            key = _payload_string(context, "key")
            repeat = _payload_bool(context, "repeat")
            if not repeat and key in {"Enter", "Space", "Down"}:
                context.dispatch_command(_OPEN_COMMANDS[surface._kind])
                context.mark_handled()

        def text_input(context: EventContext) -> None:
            surface = selected()
            if surface is None:
                return
            value = _payload_string(context, "text")
            if not value:
                return
            surface.open_popup()
            if surface._kind is ChoiceSurfaceKind.MENU:
                surface._menu_typeahead(value)
            else:
                surface._append_filter(value)
            context.mark_handled()

        for event_type, handler in (
            ("input.key.pressed", key_input),
            ("input.text", text_input),
        ):
            self._router_handlers.append(
                self._router.add_handler(self, event_type, handler)
            )

    def on_mount(self) -> None:
        owner = self.tree
        if owner is None:
            return
        self._mounted_tree = owner
        self._scheduler = owner.scheduler
        self._commands = owner.command_registry
        self._router = owner.router
        self._focus = owner.focus_manager
        self._register_commands()
        self._register_trigger_handlers()
        self._rebuild_items()

    def _detach_runtime_services(self) -> None:
        if self._scheduler is not None and self._typeahead_timer is not None:
            self._scheduler.cancel(self._typeahead_timer)
        if self._commands is not None:
            for handler in self._command_handlers:
                self._commands.remove_handler(handler)
        if self._router is not None:
            for handler in self._router_handlers:
                self._router.remove_handler(handler)
        self._command_handlers.clear()
        self._router_handlers.clear()
        self._reset_typeahead()
        self._scheduler = None
        self._commands = None
        self._router = None
        self._focus = None
        self._mounted_tree = None

    def on_unmount(self) -> None:
        self._popup_open = False
        self._opening_pending = False
        self.set_interaction("open", "closed")
        self._detach_runtime_services()

    def on_dispose(self) -> None:
        self._detach_runtime_services()
        if self._model_finalizer.alive:
            self._model_finalizer()
        self._model_subscription = 0

    def inspect(self) -> dict[str, Any]:
        output = super().inspect()
        accessible_items: list[dict[str, Any]] = []
        depths = len(self._open_path) + 1 if self._popup_open else 1
        for depth in range(depths):
            level = self._items_at_depth(depth)
            indices = self._indices_at_depth(depth)
            scroll = self._scroll_rows[depth] if depth < len(self._scroll_rows) else 0
            for row in range(scroll, min(len(indices), scroll + MAX_POPUP_ROWS)):
                if level is None:
                    break
                item = level[indices[row]]
                enabled, reason = self._selectable(item)
                accessible_items.append(
                    {
                        "role": (
                            "separator"
                            if item.separator
                            else (
                                "menuitem"
                                if self._kind is ChoiceSurfaceKind.MENU
                                else "option"
                            )
                        ),
                        "key": deepcopy(item.key),
                        "label": item.label,
                        "depth": depth,
                        "enabled": enabled,
                        "disabled_reason": (
                            None if enabled or item.separator else reason
                        ),
                        "has_submenu": bool(item.children),
                        "cursor": (
                            self._cursor_key is not None
                            and _key_token(item.key) == _key_token(self._cursor_key)
                            and depth == len(self._open_path)
                        ),
                    }
                )
        output["choice"] = {
            "kind": self._kind.value,
            "open": self._popup_open,
            "filter": self.filter,
            "visible_items": len(self._root_projection),
            "cursor_key": deepcopy(self._cursor_key),
            "selected_key": deepcopy(self._selected_key),
            "submenu_depth": len(self._open_path),
            "structure_error": self._structure_error or None,
        }
        output["accessibility"] = {
            "role": _STYLE_ROLES[self._kind],
            "expanded": self._popup_open,
            "invoker": self.address,
            "popup_role": {
                ChoiceSurfaceKind.SELECT: "listbox",
                ChoiceSurfaceKind.MENU: "menu",
                ChoiceSurfaceKind.COMMAND_PALETTE: "dialog",
            }[self._kind],
            "outside_press": "dismiss",
            "set_size": len(self._root_projection),
            "items": accessible_items,
        }
        return output


class Select(ChoiceSurface):
    def __init__(
        self, config: WidgetConfig, model: KeyedListModel | None = None
    ) -> None:
        super().__init__(config, model, ChoiceSurfaceKind.SELECT)


class Menu(ChoiceSurface):
    def __init__(
        self, config: WidgetConfig, model: KeyedListModel | None = None
    ) -> None:
        super().__init__(config, model, ChoiceSurfaceKind.MENU)

    @property
    def separators(self) -> tuple[StableKey, ...]:
        return tuple(deepcopy(self._separator_keys))

    def set_separators(self, keys: Sequence[StableKey]) -> bool:
        if isinstance(keys, (str, bytes, bytearray)) or not isinstance(
            keys, Sequence
        ):
            raise TypeError("menu separators must be a stable-key sequence")
        normalized: list[StableKey] = []
        unique: set[tuple[str, StableKey]] = set()
        for key in keys:
            if type(key) not in {bool, int, float, str}:
                self._structure_error = (
                    "separator keys must be unique scalar values"
                )
                return False
            if isinstance(key, float) and not (-float("inf") < key < float("inf")):
                self._structure_error = (
                    "separator keys must be unique scalar values"
                )
                return False
            stable_key = deepcopy(key)
            token = _key_token(stable_key)
            if token in unique:
                self._structure_error = (
                    "separator keys must be unique scalar values"
                )
                return False
            unique.add(token)
            normalized.append(stable_key)
        valid, error = self._validate_structure_with(
            normalized, self._submenu_defs
        )
        if not valid:
            self._structure_error = error
            return False
        self._separator_keys = normalized
        self._rebuild_items()
        return True

    @property
    def submenus(self) -> list[dict[str, Any]]:
        return deepcopy(self._submenu_defs)

    def set_submenus(self, definitions: object) -> bool:
        if not isinstance(definitions, list):
            self._structure_error = "submenus must be an array"
            return False
        normalized = deepcopy(definitions)
        if not all(isinstance(item, dict) for item in normalized):
            self._structure_error = (
                "submenu definitions must be objects"
            )
            return False
        typed = cast(list[dict[str, Any]], normalized)
        valid, error = self._validate_structure_with(
            self._separator_keys, typed
        )
        if not valid:
            self._structure_error = error
            return False
        self._submenu_defs = typed
        self._rebuild_items()
        return True


class CommandPalette(ChoiceSurface):
    def __init__(
        self, config: WidgetConfig, model: KeyedListModel | None = None
    ) -> None:
        super().__init__(config, model, ChoiceSurfaceKind.COMMAND_PALETTE)


__all__ = [
    "ChoiceSurface",
    "ChoiceSurfaceKind",
    "CommandPalette",
    "MAX_CHOICE_FILTER_BYTES",
    "MAX_CHOICE_LABEL_BYTES",
    "MAX_DISABLED_REASON_BYTES",
    "MAX_MENU_DEPTH",
    "MAX_MENU_TYPEAHEAD_BYTES",
    "MAX_POPUP_ROWS",
    "MAX_SUBMENU_ITEMS",
    "MENU_TYPEAHEAD_RESET_MS",
    "Menu",
    "POPUP_WIDTH_SAMPLE",
    "Select",
]
