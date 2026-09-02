"""Overlay-backed Select, Menu, and CommandPalette widgets (AVUI-WID-024/036)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace
from enum import Enum
import json
import math
from typing import Any, cast
import weakref

from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandRegistry,
    CommandResult,
    CommandStatus,
    HandlerTier,
    valid_command_alias_id,
)
from avui.core import Point, Rect, Size, Visibility
from avui.data import KeyedListModel, StableKey
from avui.errors import ArgumentError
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
MAX_PALETTE_ARGUMENT_FIELDS = 64
MAX_PALETTE_ARGUMENT_VALUE_BYTES = 16 * 1024
MAX_PALETTE_ARGUMENT_TOTAL_BYTES = 64 * 1024
_MAX_SUBMENU_JSON_BYTES = 64 * 1024 * 1024

CommandPaletteInvoker = Callable[[str, dict[str, Any], CommandContext], CommandResult]


class _NonFiniteJsonNumber(Exception):
    pass


def _choice_argument(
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


def _utf8_size(
    value: str,
    parameter: str,
    source: str,
    *,
    address: str | None = None,
) -> int:
    try:
        return len(value.encode("utf-8"))
    except UnicodeEncodeError as error:
        raise _choice_argument(
            f"{parameter} must contain valid Unicode text",
            parameter,
            source,
            address=address,
        ) from error


def _safe_failure_digest(error: BaseException) -> str:
    try:
        selected = (str(error) or type(error).__name__).replace("\x00", "?")
        encoded = selected.encode("utf-8")
    except BaseException:
        return "choice-surface callback failed: internal"
    if len(encoded) <= MAX_DISABLED_REASON_BYTES:
        return selected
    marker = "…"
    prefix_limit = MAX_DISABLED_REASON_BYTES - len(marker.encode("utf-8"))
    return encoded[:prefix_limit].decode("utf-8", errors="ignore").rstrip() + marker


def _exact_json_shape(value: object, active: set[int] | None = None) -> bool:
    if value is None or type(value) in {bool, int, str}:
        return True
    if type(value) is float:
        return math.isfinite(value)
    if not isinstance(value, (list, dict)):
        return False
    selected_active = set() if active is None else active
    identity = id(value)
    if identity in selected_active:
        return False
    selected_active.add(identity)
    try:
        if isinstance(value, list):
            return all(_exact_json_shape(item, selected_active) for item in value)
        return all(
            isinstance(key, str) and _exact_json_shape(item, selected_active)
            for key, item in value.items()
        )
    finally:
        selected_active.remove(identity)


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
        raise _choice_argument(
            "choice-surface text must be a string",
            "value",
            "avui.widgets.choice_surfaces._safe_line",
        )
    _utf8_size(value, "value", "avui.widgets.choice_surfaces._safe_line")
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
            _TYPE_NAMES[kind] if config.type_name == "Widget" else config.type_name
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


def _argument_text(value: Any, kind: ArgKind) -> str:
    if kind is ArgKind.STRING and isinstance(value, str):
        return value
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )


def _parse_argument_value(field: ArgField, text: str) -> tuple[bool, Any, str]:
    if field.kind is ArgKind.STRING:
        return True, text, ""

    def reject_constant(_value: str) -> None:
        raise _NonFiniteJsonNumber("non-finite JSON number")

    try:
        value = json.loads(text, parse_constant=reject_constant)
    except (TypeError, ValueError, json.JSONDecodeError, _NonFiniteJsonNumber):
        return (
            False,
            None,
            f"argument {field.name!r} must be valid {field.kind.value}",
        )
    valid = (
        field.kind is ArgKind.ANY
        or (field.kind is ArgKind.INTEGER and type(value) is int)
        or (
            field.kind is ArgKind.NUMBER
            and type(value) in {int, float}
            and math.isfinite(float(value))
        )
        or (field.kind is ArgKind.BOOLEAN and type(value) is bool)
        or (field.kind is ArgKind.OBJECT and isinstance(value, dict))
        or (field.kind is ArgKind.ARRAY and isinstance(value, list))
    )
    if not valid:
        return (
            False,
            None,
            f"argument {field.name!r} expected {field.kind.value}",
        )
    return True, value, ""


@dataclass(slots=True)
class _ChoiceItem:
    key: StableKey
    label: str
    command: str = ""
    command_args: dict[str, Any] = field(default_factory=dict)
    argument_schema: tuple[ArgField, ...] = ()
    separator: bool = False
    explicit_disabled: bool = False
    disabled_reason: str = ""
    children: list[_ChoiceItem] = field(default_factory=list)


@dataclass(slots=True)
class _ArgumentInput:
    field: ArgField
    text: str = ""
    present: bool = False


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

    @property
    def redacts_text_input(self) -> bool:
        owner = self._owner()
        return owner is not None and owner._active_argument_sensitive()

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
            if surface._argument_item is not None:
                if key in {"Up", "Shift+Tab"}:
                    surface._move_argument_field(-1)
                elif key in {"Down", "Tab"}:
                    surface._move_argument_field(1)
                elif key == "Home":
                    surface._argument_index = 0
                    surface._argument_error = ""
                    surface.mark_invalidated(InvalidationClass.PAINT)
                elif key == "End":
                    surface._argument_index = max(0, len(surface._argument_inputs) - 1)
                    surface._argument_error = ""
                    surface.mark_invalidated(InvalidationClass.PAINT)
                elif key == "Space":
                    handled = surface._toggle_argument_boolean()
                elif key == "Enter":
                    if not repeat:
                        surface._invoker_trace_id = context.event.trace_id
                        surface._submit_argument_entry()
                elif key == "Escape":
                    surface._clear_argument_entry()
                elif key == "Backspace":
                    surface._erase_argument_cluster()
                else:
                    handled = False
            elif key == "Up":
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
                    context.dispatch_command("overlay.dismiss")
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
                surface._append_argument_text(value)
                if surface._argument_item is not None
                else surface._menu_typeahead(value)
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
            self._handlers.append(self._router.add_handler(self, event_type, handler))

    def _detach(self) -> None:
        router, self._router = self._router, None
        handlers = tuple(self._handlers)
        self._handlers.clear()
        errors: list[BaseException] = []
        if router is not None:
            for handler in handlers:
                try:
                    router.remove_handler(handler)
                except BaseException as error:
                    errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("choice popup panel detach failed", errors)

    def on_unmount(self) -> None:
        self._detach()

    def on_dispose(self) -> None:
        errors: list[BaseException] = []
        try:
            self._detach()
        except BaseException as error:
            errors.append(error)
        try:
            super().on_dispose()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("choice popup panel disposal failed", errors)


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
        public_source = f"avui.widgets.{type(self).__name__}"
        if not isinstance(config, WidgetConfig):
            raise _choice_argument(
                "choice-surface config must be a WidgetConfig",
                "config",
                public_source,
            )
        if model is not None and not isinstance(model, KeyedListModel):
            raise _choice_argument(
                "choice-surface model must be a KeyedListModel",
                "model",
                public_source,
            )
        if not isinstance(kind, ChoiceSurfaceKind):
            raise _choice_argument(
                "choice-surface kind must be a ChoiceSurfaceKind",
                "kind",
                public_source,
            )
        super().__init__(_choice_config(config, kind))
        self._kind = kind
        self._owned_model = model is None
        self._model = (
            model if model is not None else KeyedListModel(f"{config.id}.model", "id")
        )
        self._items: list[_ChoiceItem] = []
        self._root_projection: list[int] = []
        self._model_pre_filtered = False
        self._model_refresh: Callable[[], None] | None = None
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
        self._argument_item: _ChoiceItem | None = None
        self._argument_inputs: list[_ArgumentInput] = []
        self._argument_index = 0
        self._argument_error = ""
        self._typeahead = ""
        self._typeahead_timer: int | None = None
        self._scheduler: Scheduler | None = None
        self._commands: CommandRegistry | None = None
        self._command_invoker: CommandPaletteInvoker | None = None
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
                normalize=lambda value: _safe_line(value, MAX_CHOICE_LABEL_BYTES),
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
                normalize=lambda value: _safe_line(value, MAX_CHOICE_FILTER_BYTES),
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
        if not isinstance(value, str):
            raise self._public_argument_failure(
                "set_placeholder",
                "value",
                "choice-surface placeholder must be a string",
            )
        _utf8_size(
            value,
            "value",
            f"{type(self).__module__}.{type(self).__qualname__}.set_placeholder",
            address=self.address,
        )
        return self._placeholder.set(value)

    @property
    def filter(self) -> str:
        return self._filter.get()

    def set_filter(self, value: str) -> bool:
        if not isinstance(value, str):
            raise self._public_argument_failure(
                "set_filter",
                "value",
                "choice-surface filter must be a string",
            )
        _utf8_size(
            value,
            "value",
            f"{type(self).__module__}.{type(self).__qualname__}.set_filter",
            address=self.address,
        )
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
        source = "avui.widgets.choice_surfaces.ChoiceSurface._parse_item"

        def invalid(
            message: str,
            parameter: str = "model",
            *,
            context: Mapping[str, object] | None = None,
        ) -> ArgumentError:
            return _choice_argument(
                message,
                parameter,
                source,
                address=self.address,
                context=context,
            )

        if not isinstance(record, Mapping):
            raise invalid(f"{where} must be an object")
        field = self._model.declared_key
        key = record.get(field)
        if type(key) not in {bool, int, float, str}:
            raise invalid(f"{where} lacks usable key field {field!r}")
        if isinstance(key, float) and not (-float("inf") < key < float("inf")):
            raise invalid(f"{where} lacks usable key field {field!r}")
        stable_key = cast(StableKey, deepcopy(key))
        label_value = record.get("label", _key_text(stable_key))
        if not isinstance(label_value, str):
            raise invalid(f"{where} label must be a string", "model.label")
        command = record.get("command", "")
        if not isinstance(command, str):
            raise invalid(f"{where} command must be a string", "model.command")
        if command and not valid_command_alias_id(command):
            raise invalid(f"{where} command has an invalid ID", "model.command")
        command_args = record.get("command_args", {})
        if not isinstance(command_args, Mapping):
            raise invalid(
                f"{where} command_args must be an object", "model.command_args"
            )
        command_args_object = dict(command_args)
        if not _exact_json_shape(command_args_object):
            raise invalid(
                f"{where} command_args must contain exact JSON values",
                "model.command_args",
            )
        try:
            encoded_command_args = json.dumps(
                command_args_object,
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
            decoded_command_args = json.loads(encoded_command_args)
        except (TypeError, ValueError, UnicodeError) as error:
            raise invalid(
                f"{where} command_args must contain exact JSON values",
                "model.command_args",
            ) from error
        if (
            not isinstance(decoded_command_args, dict)
            or len(encoded_command_args) > MAX_PALETTE_ARGUMENT_TOTAL_BYTES
        ):
            raise invalid(
                f"{where} command_args exceeds its bounded object contract",
                "model.command_args",
                context={"maximum_bytes": MAX_PALETTE_ARGUMENT_TOTAL_BYTES},
            )
        schema_value = record.get("argument_schema", ())
        if (
            isinstance(schema_value, (str, bytes, bytearray))
            or not isinstance(schema_value, Sequence)
            or len(schema_value) > MAX_PALETTE_ARGUMENT_FIELDS
        ):
            raise invalid(
                f"{where} argument_schema must contain at most 64 fields",
                "model.argument_schema",
                context={"maximum_items": MAX_PALETTE_ARGUMENT_FIELDS},
            )
        argument_schema: list[ArgField] = []
        names: set[str] = set()
        for index, schema_field in enumerate(schema_value):
            if not isinstance(schema_field, Mapping):
                raise invalid(
                    f"{where} argument_schema field {index} is malformed",
                    "model.argument_schema",
                )
            name = schema_field.get("name")
            kind_value = schema_field.get("kind")
            required = schema_field.get("required", False)
            sensitive = schema_field.get("sensitive", False)
            if (
                not isinstance(name, str)
                or not name
                or not isinstance(kind_value, str)
                or type(required) is not bool
                or type(sensitive) is not bool
            ):
                raise invalid(
                    f"{where} argument_schema field {index} is malformed",
                    "model.argument_schema",
                )
            try:
                kind = ArgKind(kind_value)
            except ValueError as error:
                raise invalid(
                    f"{where} argument_schema field {name!r} has unknown kind",
                    "model.argument_schema",
                ) from error
            if name in names:
                raise invalid(
                    f"{where} argument_schema has duplicate field {name!r}",
                    "model.argument_schema",
                )
            names.add(name)
            argument_schema.append(ArgField(name, kind, required, sensitive))
        if argument_schema and not command:
            raise invalid(
                f"{where} argument_schema requires a command",
                "model.argument_schema",
            )
        disabled = record.get("disabled", False)
        if type(disabled) is not bool:
            raise invalid(f"{where} disabled must be a boolean", "model.disabled")
        disabled_reason = record.get("disabled_reason", "")
        if not isinstance(disabled_reason, str):
            raise invalid(
                f"{where} disabled_reason must be a string",
                "model.disabled_reason",
            )
        return _ChoiceItem(
            key=stable_key,
            label=_safe_line(label_value, MAX_CHOICE_LABEL_BYTES),
            command=command,
            command_args=cast(dict[str, Any], decoded_command_args),
            argument_schema=tuple(argument_schema),
            separator=(
                self._kind is ChoiceSurfaceKind.MENU
                and _key_token(stable_key) in separator_tokens
            ),
            explicit_disabled=disabled,
            disabled_reason=_safe_line(disabled_reason, MAX_DISABLED_REASON_BYTES),
        )

    def _build_items(self) -> list[_ChoiceItem]:
        source = "avui.widgets.choice_surfaces.ChoiceSurface._build_items"

        def invalid(
            message: str,
            parameter: str,
            *,
            context: Mapping[str, object] | None = None,
        ) -> ArgumentError:
            return _choice_argument(
                message,
                parameter,
                source,
                address=self.address,
                context=context,
            )

        all_items: dict[tuple[str, StableKey], _ChoiceItem] = {}
        roots: list[tuple[str, StableKey]] = []
        separators = {_key_token(key) for key in self._separator_keys}
        for index in range(self._model.size):
            item = self._parse_item(self._model.at(index), f"item {index}", separators)
            token = _key_token(item.key)
            if token in all_items:
                raise invalid(
                    f"duplicate menu/list key {_key_text(item.key)}",
                    "model",
                    context={"index": index},
                )
            all_items[token] = item
            roots.append(token)

        if self._kind is not ChoiceSurfaceKind.MENU and self._submenu_defs:
            raise invalid("submenus are supported only by menu", "submenus")

        definitions: dict[tuple[str, StableKey], list[tuple[str, StableKey]]] = {}
        submenu_count = 0
        for index, definition in enumerate(self._submenu_defs):
            if not isinstance(definition, Mapping) or set(definition) != {
                "parent",
                "items",
            }:
                raise invalid(
                    f"submenu {index} must contain only scalar parent and array items",
                    "submenus",
                    context={"index": index},
                )
            parent = definition.get("parent")
            children = definition.get("items")
            if type(parent) not in {bool, int, float, str} or not isinstance(
                children, list
            ):
                raise invalid(
                    f"submenu {index} must contain only scalar parent and array items",
                    "submenus",
                    context={"index": index},
                )
            if isinstance(parent, float) and not (
                -float("inf") < parent < float("inf")
            ):
                raise invalid(
                    f"submenu {index} must contain only scalar parent and array items",
                    "submenus",
                    context={"index": index},
                )
            parent_key = cast(StableKey, parent)
            parent_token = _key_token(parent_key)
            if parent_token in definitions:
                raise invalid(
                    f"duplicate submenu definition for parent {_key_text(parent_key)}",
                    "submenus",
                    context={"index": index},
                )
            child_tokens: list[tuple[str, StableKey]] = []
            for child_index, record in enumerate(children):
                submenu_count += 1
                if submenu_count > MAX_SUBMENU_ITEMS:
                    raise invalid(
                        "submenu item count exceeds 4096",
                        "submenus",
                        context={"maximum_items": MAX_SUBMENU_ITEMS},
                    )
                item = self._parse_item(
                    record,
                    f"submenu {index} item {child_index}",
                    separators,
                )
                token = _key_token(item.key)
                if token in all_items:
                    raise invalid(
                        f"duplicate key across menu structure: {_key_text(item.key)}",
                        "submenus",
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
                raise invalid(
                    f"submenu depth exceeds 8 at {_key_text(item.key)}",
                    "submenus",
                    context={"maximum_depth": MAX_MENU_DEPTH},
                )
            if token in visiting:
                raise invalid(f"submenu cycle at {_key_text(item.key)}", "submenus")
            visiting.add(token)
            expanded: list[_ChoiceItem] = []
            for child_token in children:
                child = all_items.get(child_token)
                if child is None:
                    raise invalid(
                        f"submenu references missing item {_key_text(child_token[1])}",
                        "submenus",
                    )
                expanded.append(expand(deepcopy(child), depth + 1))
            visiting.remove(token)
            item.children = expanded
            return item

        output = [expand(deepcopy(all_items[token]), 0) for token in roots]
        for parent in definitions:
            if parent not in reached:
                raise invalid(
                    "submenu parent is not reachable from the keyed root: "
                    f"{_key_text(parent[1])}",
                    "submenus",
                )
        return output

    def _rebuild_items(self, diagnose_failure: bool = True) -> None:
        if self._argument_item is not None:
            self._clear_argument_entry()
        previous = self._cursor_key
        try:
            next_items = self._build_items()
        except ValueError as error:
            self._structure_error = str(error)
            next_items = []
            if diagnose_failure:
                self._diagnose(f"{self._kind.value} {self.identifier!r}: {error}")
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
        self._scroll_rows.extend([0] * (len(valid_path) + 1 - len(self._scroll_rows)))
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
            or (
                self._kind is ChoiceSurfaceKind.COMMAND_PALETTE
                and self._model_pre_filtered
            )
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
        return next((item for item in level if _key_token(item.key) == token), None)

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

    def _selectable(self, item: _ChoiceItem) -> tuple[bool, str]:
        if item.separator:
            return False, "separator"
        if item.explicit_disabled:
            return False, item.disabled_reason or "disabled"
        enablement = (
            self._commands.query_enablement(item.command, self._command_context())
            if item.command and self._commands is not None
            else None
        )
        if item.command and (enablement is None or not enablement.enabled):
            if item.disabled_reason:
                return False, item.disabled_reason
            if enablement is None:
                return False, "command registry unavailable"
            return False, enablement.reason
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
        if type(delta) is not int:
            raise self._public_argument_failure(
                "move_cursor",
                "delta",
                "choice cursor delta must be an integer",
            )
        if delta == 0:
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
            raise self._public_argument_failure(
                "move_cursor_edge",
                "end",
                "choice cursor edge flag must be a boolean",
            )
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

    def _invoke_item(self, item: _ChoiceItem, arguments: dict[str, Any]) -> bool:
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
            valid, validation_error = self._commands.validate_invocation(
                item.command, arguments
            )
            if not valid:
                self._argument_error = _safe_line(
                    validation_error, MAX_DISABLED_REASON_BYTES
                )
                self._diagnose(
                    f"{self._kind.value} {self.identifier!r} kept its popup "
                    f"open: {self._argument_error}"
                )
                self.mark_invalidated(InvalidationClass.PAINT)
                return False
            context = self._command_context()
            if self._command_invoker is None:
                result = self._commands.invoke(item.command, arguments, context)
            else:
                try:
                    result = self._command_invoker(
                        item.command,
                        arguments,
                        context,
                    )
                except Exception as error:
                    self._diagnose(
                        f"{self._kind.value} {self.identifier!r} kept its popup "
                        "open: command invoker failed: "
                        f"{_safe_failure_digest(error)}"
                    )
                    return False
            if not isinstance(result, CommandResult):
                self._diagnose(
                    f"{self._kind.value} {self.identifier!r} kept its popup "
                    "open: command invoker returned a non-result"
                )
                return False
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

    def _choose(self, item: _ChoiceItem) -> bool:
        if self._kind is ChoiceSurfaceKind.COMMAND_PALETTE and item.argument_schema:
            return self._begin_argument_entry(item)
        return self._invoke_item(item, deepcopy(item.command_args))

    def _begin_argument_entry(self, item: _ChoiceItem) -> bool:
        if (
            self._kind is not ChoiceSurfaceKind.COMMAND_PALETTE
            or not item.argument_schema
        ):
            return False
        inputs: list[_ArgumentInput] = []
        total = 0
        for schema_field in item.argument_schema:
            value = item.command_args.get(schema_field.name)
            present = schema_field.name in item.command_args
            text = _argument_text(value, schema_field.kind) if present else ""
            total += len(text.encode("utf-8"))
            if (
                len(text.encode("utf-8")) > MAX_PALETTE_ARGUMENT_VALUE_BYTES
                or total > MAX_PALETTE_ARGUMENT_TOTAL_BYTES
            ):
                self._diagnose(
                    f"{self._kind.value} {self.identifier!r} rejected "
                    "oversized prefilled arguments"
                )
                return False
            inputs.append(_ArgumentInput(schema_field, text, present))
        self._argument_item = deepcopy(item)
        self._argument_inputs = inputs
        self._argument_index = 0
        self._argument_error = ""
        self.mark_invalidated(InvalidationClass.MEASURE)
        return True

    def _clear_argument_entry(self) -> None:
        self._argument_item = None
        self._argument_inputs.clear()
        self._argument_index = 0
        self._argument_error = ""
        self.mark_invalidated(InvalidationClass.MEASURE)

    def _append_argument_text(self, value: str) -> bool:
        if (
            self._argument_item is None
            or self._argument_index >= len(self._argument_inputs)
            or not value
        ):
            return False
        selected = self._argument_inputs[self._argument_index]
        if selected.field.kind is ArgKind.BOOLEAN and value == " ":
            return True
        value = _safe_line(value, MAX_PALETTE_ARGUMENT_VALUE_BYTES)
        field_bytes = len(selected.text.encode("utf-8")) + len(value.encode("utf-8"))
        total = sum(
            len(item.text.encode("utf-8")) for item in self._argument_inputs
        ) + len(value.encode("utf-8"))
        if (
            field_bytes > MAX_PALETTE_ARGUMENT_VALUE_BYTES
            or total > MAX_PALETTE_ARGUMENT_TOTAL_BYTES
        ):
            self._argument_error = "argument input exceeds its bounded size"
            self.mark_invalidated(InvalidationClass.PAINT)
            return True
        selected.text += value
        selected.present = True
        self._argument_error = ""
        self.mark_invalidated(InvalidationClass.PAINT)
        return True

    def _erase_argument_cluster(self) -> bool:
        if self._argument_item is None or self._argument_index >= len(
            self._argument_inputs
        ):
            return False
        selected = self._argument_inputs[self._argument_index]
        clusters = graphemes(selected.text)
        if clusters:
            selected.text = "".join(clusters[:-1])
            selected.present = True
        else:
            selected.present = False
        self._argument_error = ""
        self.mark_invalidated(InvalidationClass.PAINT)
        return True

    def _move_argument_field(self, delta: int) -> bool:
        if self._argument_item is None or not self._argument_inputs or not delta:
            return False
        step = -1 if delta < 0 else 1
        self._argument_index = (self._argument_index + step) % len(
            self._argument_inputs
        )
        self._argument_error = ""
        self.mark_invalidated(InvalidationClass.PAINT)
        return True

    def _toggle_argument_boolean(self) -> bool:
        if self._argument_item is None or self._argument_index >= len(
            self._argument_inputs
        ):
            return False
        selected = self._argument_inputs[self._argument_index]
        if selected.field.kind is not ArgKind.BOOLEAN:
            return False
        selected.text = (
            "false"
            if selected.present and _ascii_fold(selected.text) == "true"
            else "true"
        )
        selected.present = True
        self._argument_error = ""
        self.mark_invalidated(InvalidationClass.PAINT)
        return True

    def _active_argument_sensitive(self) -> bool:
        return (
            self._argument_item is not None
            and self._argument_index < len(self._argument_inputs)
            and self._argument_inputs[self._argument_index].field.sensitive
        )

    def _build_argument_values(self) -> tuple[dict[str, Any] | None, str]:
        if self._argument_item is None:
            return None, "no command argument form is open"
        output = deepcopy(self._argument_item.command_args)
        for selected in self._argument_inputs:
            if not selected.present:
                if selected.field.required and selected.field.name not in output:
                    return None, f"argument {selected.field.name!r} is required"
                continue
            valid, value, error = _parse_argument_value(selected.field, selected.text)
            if not valid:
                return None, error
            output[selected.field.name] = value
        return output, ""

    def _submit_argument_entry(self) -> bool:
        if self._argument_item is None:
            return False
        values, error = self._build_argument_values()
        if values is None:
            self._argument_error = _safe_line(error, MAX_DISABLED_REASON_BYTES)
            self.mark_invalidated(InvalidationClass.PAINT)
            return False
        item = deepcopy(self._argument_item)
        return self._invoke_item(item, values)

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
        model_refresh = self._model_refresh
        if (
            self._kind is ChoiceSurfaceKind.COMMAND_PALETTE
            and model_refresh is not None
        ):
            try:
                model_refresh()
            except Exception as error:
                self._diagnose(
                    f"{self._kind.value} {self.identifier!r} could not "
                    f"refresh its model: {_safe_failure_digest(error)}"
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
        if stale is not None and not self._mounted_tree._retire_framework_owned(
            self.popup_root_id
        ):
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
                f"popup: {_safe_failure_digest(error)}"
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

        self._focus.set_outside_dismiss_handler(self.popup_root_id, outside_dismissed)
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
                    owner_tree._retire_framework_owned(root_id)

            if not owner_tree.defer_internal(remove, f"{root_id}:close"):
                self._diagnose(
                    f"{self._kind.value} {self.identifier!r} hid its popup but "
                    "could not queue overlay removal; the next open or owner "
                    "unmount will recover it"
                )
        else:
            owner_tree._retire_framework_owned(self.popup_root_id)

    def dismiss_popup(self) -> bool:
        if not self._popup_open:
            return False
        if self._focus is not None:
            active = self._focus.active_scope
            if active is not None and active.id == self.popup_root_id:
                self._focus.pop_scope("choice-popup-dismissed")
        self._remove_popup_visual()
        self._popup_open = False
        self._clear_argument_entry()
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
        self._clear_argument_entry()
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
        if self._argument_item is not None:
            return min(
                MAX_POPUP_ROWS,
                max(1, len(self._argument_inputs) + 1),
            )
        return min(MAX_POPUP_ROWS, max(1, len(self._indices_at_depth(depth))))

    def _popup_column_widths(self, available: int) -> list[int]:
        if self._argument_item is not None:
            return [max(1, min(60, available))]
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

    def _argument_scroll_row(self, visible_rows: int) -> int:
        if (
            visible_rows <= 0
            or len(self._argument_inputs) <= visible_rows
            or self._argument_index < visible_rows
        ):
            return 0
        return min(
            self._argument_index - visible_rows + 1,
            len(self._argument_inputs) - visible_rows,
        )

    def _paint_argument_form(self, painter: Painter, panel: Rect) -> None:
        if self._argument_item is None or panel.empty:
            return
        painter.write_text(
            panel.origin,
            ellipsize(
                f"Arguments · {self._argument_item.command}",
                panel.size.width,
                EllipsisPlacement.END,
            ),
            self.resolved_part_style("match"),
        )
        if panel.size.height <= 1:
            return
        body_rows = panel.size.height - 1
        visible_fields = max(0, body_rows - 1)
        first = self._argument_scroll_row(visible_fields)
        for row in range(visible_fields):
            index = first + row
            if index >= len(self._argument_inputs):
                break
            selected = self._argument_inputs[index]
            shown = (
                "<unset>"
                if not selected.present
                else "[REDACTED]"
                if selected.field.sensitive
                else selected.text
            )
            required = "*" if selected.field.required else ""
            line = (
                ("> " if index == self._argument_index else "  ")
                + selected.field.name
                + required
                + f" [{selected.field.kind.value}]: {shown}"
            )
            style = self.resolved_part_style("item")
            if index == self._argument_index:
                style = replace(
                    style,
                    attrs=style.attrs | Attr.REVERSE | Attr.UNDERLINE,
                )
            painter.write_text(
                Point(panel.origin.x, panel.origin.y + 1 + row),
                ellipsize(line, panel.size.width, EllipsisPlacement.END),
                style,
            )
        footer = (
            f"Error: {self._argument_error}"
            if self._argument_error
            else "Enter: run  Tab: next  Esc: back"
        )
        painter.write_text(
            Point(panel.origin.x, panel.bottom - 1),
            ellipsize(footer, panel.size.width, EllipsisPlacement.END),
            self.resolved_part_style("disabled" if self._argument_error else "match"),
        )

    def _paint_popup(self, painter: Painter, panel: Rect) -> None:
        if panel.empty:
            return
        painter.fill(panel, self.resolved_style())
        if self._argument_item is not None:
            self._paint_argument_form(painter, panel)
            return
        widths = self._popup_column_widths(panel.size.width)
        x = panel.origin.x
        if self._popup_header_rows() != 0:
            shown = self.filter or self.placeholder
            painter.write_text(
                panel.origin,
                ellipsize(f"/ {shown}", panel.size.width, EllipsisPlacement.END),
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
                painter.fill(Rect.from_xywh(x, top + row, column_width, 1), style)
                painter.write_text(
                    Point(x, top + row),
                    ellipsize(text_value, column_width, EllipsisPlacement.END),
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
        if self._argument_item is not None:
            if point.y <= panel.origin.y or not self._argument_inputs:
                return True
            body_rows = max(0, panel.size.height - self._popup_header_rows())
            visible_fields = max(0, body_rows - 1)
            row = point.y - panel.origin.y - 1
            if row < visible_fields:
                field = self._argument_scroll_row(visible_fields) + row
                if field < len(self._argument_inputs):
                    self._argument_index = field
                    self._argument_error = ""
                    self.mark_invalidated(InvalidationClass.PAINT)
            return True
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
            self._commands.register_command(command_id, f"Open {self._kind.value}")
        if not self._commands.is_registered("overlay.dismiss"):
            self._commands.register_command(
                "overlay.dismiss", "Dismiss topmost overlay"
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

        def dismiss_enabled(_context: CommandContext) -> bool:
            surface = selected()
            return surface is not None and surface.popup_open

        def dismiss_handler(_context: CommandContext) -> CommandResult:
            surface = selected()
            if surface is None:
                return CommandResult.failed("choice surface was destroyed")
            return (
                CommandResult.completed()
                if surface.dismiss_popup()
                else CommandResult.failed("choice surface popup is closed")
            )

        self._command_handlers.append(
            self._commands.add_handler(
                "overlay.dismiss",
                HandlerTier.VIEW_SCOPE,
                self.popup_root_id,
                dismiss_enabled,
                dismiss_handler,
                lambda _context: "topmost choice surface is not open",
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
        scheduler, self._scheduler = self._scheduler, None
        typeahead_timer, self._typeahead_timer = self._typeahead_timer, None
        commands, self._commands = self._commands, None
        router, self._router = self._router, None
        command_handlers = tuple(self._command_handlers)
        router_handlers = tuple(self._router_handlers)
        self._command_handlers.clear()
        self._router_handlers.clear()
        self._reset_typeahead()
        self._model_refresh = None
        self._focus = None
        self._mounted_tree = None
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
            raise BaseExceptionGroup("choice surface runtime detach failed", errors)

    def on_unmount(self) -> None:
        self._popup_open = False
        self._opening_pending = False
        errors: list[BaseException] = []
        try:
            self._clear_argument_entry()
        except BaseException as error:
            errors.append(error)
        try:
            self.set_interaction("open", "closed")
        except BaseException as error:
            errors.append(error)
        try:
            self._detach_runtime_services()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("choice surface unmount failed", errors)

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
            raise BaseExceptionGroup("choice surface disposal failed", errors)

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
            "model_pre_filtered": self._model_pre_filtered,
            "cursor_key": deepcopy(self._cursor_key),
            "selected_key": deepcopy(self._selected_key),
            "submenu_depth": len(self._open_path),
            "structure_error": self._structure_error or None,
        }
        argument_fields = [
            {
                "name": item.field.name,
                "kind": item.field.kind.value,
                "required": item.field.required,
                "sensitive": item.field.sensitive,
                "present": item.present,
                "value": (
                    None
                    if not item.present
                    else "[REDACTED]"
                    if item.field.sensitive
                    else item.text
                ),
                "active": index == self._argument_index,
            }
            for index, item in enumerate(self._argument_inputs)
        ]
        choice_inspection = cast(dict[str, Any], output["choice"])
        choice_inspection["argument_entry"] = {
            "active": self._argument_item is not None,
            "command": (
                None if self._argument_item is None else self._argument_item.command
            ),
            "field_index": (
                None if self._argument_item is None else self._argument_index
            ),
            "error": self._argument_error or None,
            "fields": deepcopy(argument_fields),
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
            "argument_form": (
                None
                if self._argument_item is None
                else {
                    "role": "form",
                    "fields": argument_fields,
                    "error": self._argument_error or None,
                }
            ),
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
        if isinstance(keys, (str, bytes, bytearray)) or not isinstance(keys, Sequence):
            raise self._public_argument_failure(
                "set_separators",
                "keys",
                "menu separators must be a stable-key sequence",
            )
        if len(keys) > MAX_SUBMENU_ITEMS:
            self._structure_error = "separator key count exceeds 4096"
            return False
        normalized: list[StableKey] = []
        unique: set[tuple[str, StableKey]] = set()
        for index, key in enumerate(keys):
            if type(key) not in {bool, int, float, str}:
                self._structure_error = "separator keys must be unique scalar values"
                return False
            if isinstance(key, float) and not (-float("inf") < key < float("inf")):
                self._structure_error = "separator keys must be unique scalar values"
                return False
            if isinstance(key, str):
                _utf8_size(
                    key,
                    f"keys[{index}]",
                    "avui.widgets.choice_surfaces.Menu.set_separators",
                    address=self.address,
                )
            stable_key = deepcopy(key)
            token = _key_token(stable_key)
            if token in unique:
                self._structure_error = "separator keys must be unique scalar values"
                return False
            unique.add(token)
            normalized.append(stable_key)
        valid, error = self._validate_structure_with(normalized, self._submenu_defs)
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
        if len(definitions) > MAX_SUBMENU_ITEMS:
            self._structure_error = "submenu definition count exceeds 4096"
            return False
        if not _exact_json_shape(definitions):
            self._structure_error = "submenu definitions must contain exact JSON"
            return False
        try:
            encoded = json.dumps(
                definitions,
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
            ).encode("utf-8")
            normalized = json.loads(encoded)
        except (TypeError, ValueError, UnicodeError):
            self._structure_error = "submenu definitions must contain exact JSON"
            return False
        if len(encoded) > _MAX_SUBMENU_JSON_BYTES:
            self._structure_error = "submenu definitions exceed the bounded byte size"
            return False
        if not all(isinstance(item, dict) for item in normalized):
            self._structure_error = "submenu definitions must be objects"
            return False
        typed = cast(list[dict[str, Any]], normalized)
        valid, error = self._validate_structure_with(self._separator_keys, typed)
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

    @property
    def argument_entry_open(self) -> bool:
        return self._argument_item is not None

    @property
    def argument_field_index(self) -> int:
        return self._argument_index

    @property
    def argument_error(self) -> str:
        return self._argument_error

    @property
    def model_pre_filtered(self) -> bool:
        return self._model_pre_filtered

    def set_model_pre_filtered(self, value: bool) -> bool:
        if type(value) is not bool:
            raise self._public_argument_failure(
                "set_model_pre_filtered",
                "value",
                "palette pre-filtered mode must be a boolean",
            )
        if self._model_pre_filtered == value:
            return False
        self._model_pre_filtered = value
        self._rebuild_projection()
        self._reconcile_cursor(self._cursor_key)
        self._keep_cursor_visible()
        self.mark_invalidated(InvalidationClass.MEASURE)
        return True

    def set_model_refresh(self, refresh: Callable[[], None] | None) -> None:
        if refresh is not None and not callable(refresh):
            raise self._public_argument_failure(
                "set_model_refresh",
                "refresh",
                "palette model refresh must be callable or None",
            )
        self._model_refresh = refresh

    def set_command_invoker(self, invoker: CommandPaletteInvoker | None) -> None:
        if invoker is not None and not callable(invoker):
            raise self._public_argument_failure(
                "set_command_invoker",
                "invoker",
                "palette command invoker must be callable or None",
            )
        self._command_invoker = invoker

    def set_argument_value(self, name: str, value: str) -> bool:
        if not isinstance(name, str) or not isinstance(value, str):
            parameter = "name" if not isinstance(name, str) else "value"
            raise self._public_argument_failure(
                "set_argument_value",
                parameter,
                "palette argument name and value must be strings",
            )
        source = "avui.widgets.choice_surfaces.CommandPalette.set_argument_value"
        _utf8_size(name, "name", source, address=self.address)
        _utf8_size(value, "value", source, address=self.address)
        if self._argument_item is None:
            return False
        selected = next(
            (
                (index, item)
                for index, item in enumerate(self._argument_inputs)
                if item.field.name == name
            ),
            None,
        )
        if selected is None:
            return False
        index, item = selected
        encoded = len(value.encode("utf-8"))
        total = encoded + sum(
            len(current.text.encode("utf-8"))
            for current in self._argument_inputs
            if current is not item
        )
        if (
            encoded > MAX_PALETTE_ARGUMENT_VALUE_BYTES
            or total > MAX_PALETTE_ARGUMENT_TOTAL_BYTES
        ):
            return False
        item.text = _safe_line(value, MAX_PALETTE_ARGUMENT_VALUE_BYTES)
        item.present = True
        self._argument_index = index
        self._argument_error = ""
        self.mark_invalidated(InvalidationClass.PAINT)
        return True

    def submit_arguments(self) -> bool:
        return self._submit_argument_entry()

    def cancel_argument_entry(self) -> bool:
        if self._argument_item is None:
            return False
        self._clear_argument_entry()
        return True


__all__ = [
    "ChoiceSurface",
    "ChoiceSurfaceKind",
    "CommandPalette",
    "CommandPaletteInvoker",
    "MAX_CHOICE_FILTER_BYTES",
    "MAX_CHOICE_LABEL_BYTES",
    "MAX_DISABLED_REASON_BYTES",
    "MAX_PALETTE_ARGUMENT_FIELDS",
    "MAX_PALETTE_ARGUMENT_TOTAL_BYTES",
    "MAX_PALETTE_ARGUMENT_VALUE_BYTES",
    "MAX_MENU_DEPTH",
    "MAX_MENU_TYPEAHEAD_BYTES",
    "MAX_POPUP_ROWS",
    "MAX_SUBMENU_ITEMS",
    "MENU_TYPEAHEAD_RESET_MS",
    "Menu",
    "POPUP_WIDTH_SAMPLE",
    "Select",
]
