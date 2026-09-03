"""Native Checkbox, RadioGroup, and Toggle controls (AVUI-WID-023)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from typing import Any
import weakref

from avui.commands import (
    CommandContext,
    CommandRegistry,
    CommandResult,
    CommandStatus,
    HandlerTier,
    valid_command_alias_id,
    valid_command_id,
)
from avui.core import Availability, Enablement, Point, Size
from avui.errors import ArgumentError
from avui.events import EventContext, EventRouter
from avui.layout import EllipsisPlacement, LayoutContext
from avui.render import Painter
from avui.widget import (
    InvalidationClass,
    PersistenceField,
    Property,
    PropertyDeclaration,
    PropertyError,
    Sensitivity,
    Widget,
    WidgetConfig,
)

from .text import display_width, ellipsize

MAX_RADIO_OPTIONS = 1024
MAX_FORM_LABEL_BYTES = 64 * 1024
MAX_RADIO_VALUE_BYTES = 128

_SOURCE = "avui.widgets.form_controls"


def _form_argument(message: str, parameter: str, source: str) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
    )


class BooleanControlKind(str, Enum):
    CHECKBOX = "checkbox"
    TOGGLE = "toggle"


def _bounded_utf8(value: str, bound: int, diagnostic: str) -> str:
    if len(value.encode("utf-8")) > bound:
        raise PropertyError(diagnostic)
    return value


def _bounded_label(value: str, property_name: str) -> str:
    return _bounded_utf8(
        value,
        MAX_FORM_LABEL_BYTES,
        f"{property_name}: label exceeds the 64 KiB bound",
    )


def _normalized_form_command(value: str, property_name: str) -> str:
    if value.startswith("command:"):
        value = value[8:]
    if value and (
        (not valid_command_id(value) and not valid_command_alias_id(value))
        or value in {"form.toggle", "form.select_option"}
    ):
        raise PropertyError(
            f"{property_name}: expected a registered semantic command or "
            "declarative alias other than a form activation command"
        )
    return value


def _accepted(result: CommandResult) -> bool:
    return result.status in {CommandStatus.COMPLETED, CommandStatus.PENDING}


def _result_error(result: CommandResult) -> str:
    if result.error:
        return result.error
    return {
        CommandStatus.DISABLED: "command is disabled",
        CommandStatus.UNKNOWN: "command is unknown",
        CommandStatus.CANCELLED: "command was cancelled",
        CommandStatus.FAILED: "command failed",
    }.get(result.status, "command failed")


def _boolean_control_config(
    config: WidgetConfig, kind: BooleanControlKind
) -> WidgetConfig:
    if not isinstance(config, WidgetConfig):
        raise _form_argument(
            "boolean form control requires a WidgetConfig",
            "config",
            f"{_SOURCE}._boolean_control_config",
        )
    checkbox = kind is BooleanControlKind.CHECKBOX
    return replace(
        config,
        type_name=("Checkbox" if checkbox else "Toggle")
        if config.type_name == "Widget"
        else config.type_name,
        style_role=config.style_role or ("checkbox" if checkbox else "switch"),
        focusable=True,
        activation_command="form.toggle",
    )


class BooleanControl(Widget):
    """Shared command-backed implementation for Checkbox and Toggle."""

    def __init__(self, config: WidgetConfig, kind: BooleanControlKind) -> None:
        if not isinstance(kind, BooleanControlKind):
            raise _form_argument(
                "boolean form control kind must be a BooleanControlKind",
                "kind",
                f"{_SOURCE}.BooleanControl.__init__",
            )
        super().__init__(_boolean_control_config(config, kind))
        self._kind = kind
        property_prefix = kind.value
        host = self.properties
        self._checked = Property(
            host,
            "checked",
            PropertyDeclaration(
                bool,
                False,
                invalidation=InvalidationClass.STYLE,
                serializable=True,
                config_eligible=True,
            ),
        )
        self._label = Property(
            host,
            "label",
            PropertyDeclaration(
                str,
                "",
                normalize=lambda value: _bounded_label(
                    value, f"{property_prefix}.label"
                ),
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._command = Property(
            host,
            "command",
            PropertyDeclaration(
                str,
                "",
                normalize=lambda value: _normalized_form_command(
                    value, f"{property_prefix}.command"
                ),
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._invalid = Property(
            host,
            "invalid",
            PropertyDeclaration(
                bool,
                False,
                invalidation=InvalidationClass.STYLE,
                config_eligible=True,
            ),
        )
        self._disabled = Property(
            host,
            "disabled",
            PropertyDeclaration(
                bool,
                False,
                invalidation=InvalidationClass.STYLE,
                config_eligible=True,
            ),
        )

        self._commands: CommandRegistry | None = None
        self._command_handler = 0

        self.declare_interaction_dimension(
            "checked", ("unchecked", "checked"), "unchecked"
        )
        self.declare_interaction_dimension("validity", ("valid", "invalid"), "valid")
        self._checked.add_observer(lambda _old, _new: self._sync_checked_state())
        self._invalid.add_observer(lambda _old, _new: self._sync_invalid_state())
        self._disabled.add_observer(lambda _old, _new: self._sync_disabled_state())
        self.declare_persistence_field(
            PersistenceField("checked", "boolean", False, Sensitivity.PUBLIC)
        )

    @property
    def kind(self) -> BooleanControlKind:
        return self._kind

    @property
    def checked_property(self) -> Property[bool]:
        return self._checked

    @property
    def label_property(self) -> Property[str]:
        return self._label

    @property
    def command_property(self) -> Property[str]:
        return self._command

    @property
    def invalid_property(self) -> Property[bool]:
        return self._invalid

    @property
    def disabled_property(self) -> Property[bool]:
        return self._disabled

    @property
    def checked(self) -> bool:
        return self._checked.get()

    def set_checked(self, value: bool) -> bool:
        return self._checked.set(value)

    @property
    def label(self) -> str:
        return self._label.get()

    def set_label(self, value: str) -> bool:
        return self._label.set(value)

    @property
    def command(self) -> str:
        return self._command.get()

    def set_command(self, value: str) -> bool:
        return self._command.set(value)

    @property
    def invalid(self) -> bool:
        return self._invalid.get()

    def set_invalid(self, value: bool) -> bool:
        return self._invalid.set(value)

    @property
    def disabled(self) -> bool:
        return self._disabled.get()

    def set_disabled(self, value: bool) -> bool:
        return self._disabled.set(value)

    @property
    def style_parts(self) -> tuple[str, ...]:
        return ("box", "indicator", "label")

    @property
    def _control_name(self) -> str:
        return self._kind.value

    @property
    def _semantic_role(self) -> str:
        return "checkbox" if self._kind is BooleanControlKind.CHECKBOX else "switch"

    def _sync_checked_state(self) -> None:
        self.set_interaction("checked", "checked" if self.checked else "unchecked")

    def _sync_invalid_state(self) -> None:
        self.set_interaction("validity", "invalid" if self.invalid else "valid")

    def _sync_disabled_state(self) -> None:
        self.set_enablement(
            Enablement.DISABLED if self.disabled else Enablement.ENABLED
        )

    def _indicator(self) -> str:
        if self._kind is BooleanControlKind.CHECKBOX:
            return "[x]" if self.checked else "[ ]"
        return "<ON>" if self.checked else "<off>"

    def _status_marker(self) -> str:
        marker = ""
        if self.availability is not Availability.AVAILABLE:
            marker += "?"
        if self.invalid:
            marker += "!"
        if self.disabled or self.enablement is Enablement.DISABLED:
            marker += "-"
        return marker

    def _dispatch_bound(
        self, next_value: bool, source_context: CommandContext
    ) -> CommandResult:
        if not self.command:
            return CommandResult.completed()
        if self._commands is None:
            return CommandResult.failed(f"{self._control_name} has no command registry")
        return self._commands.invoke(
            self.command,
            {"checked": next_value},
            CommandContext(
                target=self,
                view_id=source_context.view_id,
                scope_id=source_context.scope_id,
                trace_id=source_context.trace_id,
            ),
        )

    def _handle_toggle(self, context: CommandContext) -> CommandResult:
        if self.disabled or self.enablement is Enablement.DISABLED:
            return CommandResult.failed(
                f"{self._control_name} {self.identifier!r} is disabled"
            )
        if self.availability is not Availability.AVAILABLE:
            return CommandResult.failed(
                f"{self._control_name} {self.identifier!r} is not available"
            )

        previous = self.checked
        next_value = not previous
        bound = self._dispatch_bound(next_value, context)
        if not _accepted(bound):
            error = _result_error(bound)
            if self.tree is not None:
                self.tree.diagnose(
                    f"{self._control_name} {self.identifier!r} retained its "
                    f"prior value: {error}"
                )
            return CommandResult.failed(error)

        self._checked.set(next_value)
        self.emit_event(
            "form.value_changed",
            {
                "control": self._control_name,
                "previous": previous,
                "value": next_value,
                "command": self.command,
                "correlation": bound.correlation_id,
            },
        )
        return CommandResult.completed(
            {
                "value": next_value,
                "async": bound.status is CommandStatus.PENDING,
                "correlation": bound.correlation_id,
            }
        )

    def on_mount(self) -> None:
        owner = self.tree
        if owner is None:
            return
        self._commands = owner.command_registry
        if self._commands is not None:
            if not self._commands.is_registered("form.toggle"):
                self._commands.register_command("form.toggle", "Toggle form value")
            control = weakref.ref(self)

            def toggle(context: CommandContext) -> CommandResult:
                selected = control()
                return (
                    CommandResult.failed("form control was destroyed before activation")
                    if selected is None
                    else selected._handle_toggle(context)
                )

            self._command_handler = self._commands.add_handler(
                "form.toggle",
                HandlerTier.WIDGET_LOCAL,
                self.identifier,
                None,
                toggle,
            )
        self._sync_checked_state()
        self._sync_invalid_state()
        self._sync_disabled_state()

    def _detach_runtime_services(self) -> None:
        commands, self._commands = self._commands, None
        command_handler, self._command_handler = self._command_handler, 0
        if commands is not None and command_handler:
            commands.remove_handler(command_handler)

    def on_unmount(self) -> None:
        self._detach_runtime_services()

    def on_dispose(self) -> None:
        errors: list[BaseException] = []
        try:
            self._detach_runtime_services()
        except BaseException as error:
            errors.append(error)
        try:
            super().on_dispose()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("boolean control disposal failed", errors)

    def activate(self, trace_id: str = "") -> CommandResult:
        if self._commands is None:
            return CommandResult.failed(
                f"{self._control_name} has no mounted command registry"
            )
        return self._commands.invoke(
            "form.toggle",
            None,
            CommandContext(target=self, trace_id=trace_id),
        )

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        del context
        width = display_width(self._status_marker()) + display_width(self._indicator())
        if self.label:
            width += 1 + display_width(self.label)
        return Size(
            min(width, available.width),
            1 if available.height else 0,
        )

    def on_paint(self, painter: Painter) -> None:
        content = self.content_rect
        if content.size.width <= 0 or content.size.height <= 0:
            return
        painter.fill(content, self.resolved_style())
        prefix = self._status_marker() + self._indicator()
        rendered_prefix = ellipsize(prefix, content.size.width, EllipsisPlacement.END)
        painter.write_text(
            content.origin,
            rendered_prefix,
            self.resolved_part_style("indicator"),
        )
        used = display_width(rendered_prefix)
        if not self.label or used >= content.size.width:
            return
        separator = 1 if used + 1 <= content.size.width else 0
        rendered_label = ellipsize(
            self.label,
            content.size.width - used - separator,
            EllipsisPlacement.END,
        )
        painter.write_text(
            Point(
                content.origin.x + used + separator,
                content.origin.y,
            ),
            rendered_label,
            self.resolved_part_style("label"),
        )

    def inspect(self) -> dict[str, Any]:
        output = super().inspect()
        output[self._control_name] = {
            "checked": self.checked,
            "label": self.label,
            "command": self.command,
            "invalid": self.invalid,
            "disabled": self.disabled,
        }
        output["accessibility"] = {
            "role": self._semantic_role,
            "name": self.label,
            "checked": self.checked,
            "invalid": self.invalid,
            "enabled": self.enablement is Enablement.ENABLED,
        }
        return output


class Checkbox(BooleanControl):
    def __init__(self, config: WidgetConfig) -> None:
        super().__init__(config, BooleanControlKind.CHECKBOX)


class Toggle(BooleanControl):
    def __init__(self, config: WidgetConfig) -> None:
        super().__init__(config, BooleanControlKind.TOGGLE)


@dataclass(frozen=True, slots=True)
class RadioOption:
    value: str
    label: str
    disabled: bool = False


class RadioSelectionModel:
    """Read-only public projection of one RadioGroup's exclusive state."""

    def __init__(self) -> None:
        self._options: list[RadioOption] = []
        self._value = ""
        self._cursor: int | None = None

    @property
    def options(self) -> tuple[RadioOption, ...]:
        return tuple(self._options)

    @property
    def value(self) -> str:
        return self._value

    @property
    def cursor(self) -> int | None:
        return self._cursor

    def contains(self, value: str) -> bool:
        return any(option.value == value for option in self._options)

    def _replace_options(
        self, options: Sequence[RadioOption], retained_value: str
    ) -> None:
        self._options = list(options)
        self._value = retained_value if self.contains(retained_value) else ""
        self._cursor = None
        if self._value:
            self._cursor = next(
                (
                    index
                    for index, option in enumerate(self._options)
                    if option.value == self._value and not option.disabled
                ),
                None,
            )
        if self._cursor is None:
            self._cursor = next(
                (
                    index
                    for index, option in enumerate(self._options)
                    if not option.disabled
                ),
                None,
            )

    def _select(self, value: str) -> bool:
        selected = next(
            (
                (index, option)
                for index, option in enumerate(self._options)
                if option.value == value
            ),
            None,
        )
        if value and selected is None:
            return False
        if self._value == value:
            return False
        self._value = value
        if selected is not None and not selected[1].disabled:
            self._cursor = selected[0]
        return True

    def _set_cursor(self, index: int) -> bool:
        if (
            not 0 <= index < len(self._options)
            or self._options[index].disabled
            or self._cursor == index
        ):
            return False
        self._cursor = index
        return True

    def _move_cursor(self, delta: int) -> bool:
        if delta == 0 or not self._options:
            return False
        if self._cursor is None:
            indices = (
                range(len(self._options))
                if delta > 0
                else range(len(self._options) - 1, -1, -1)
            )
            for index in indices:
                if not self._options[index].disabled:
                    self._cursor = index
                    return True
            return False
        index = self._cursor + delta
        while 0 <= index < len(self._options):
            if not self._options[index].disabled:
                self._cursor = index
                return True
            index += delta
        return False

    def _cursor_option(self) -> RadioOption | None:
        return None if self._cursor is None else self._options[self._cursor]


def _parse_radio_options(value: list[Any]) -> list[RadioOption]:
    if len(value) > MAX_RADIO_OPTIONS:
        raise PropertyError("radio-group.options exceeds the 1024-option bound")
    options: list[RadioOption] = []
    values: set[str] = set()
    allowed = {"value", "label", "disabled"}
    for index, item in enumerate(value):
        if type(item) is not dict:
            raise PropertyError(f"radio-group.options[{index}]: expected an object")
        if any(not isinstance(member, str) for member in item):
            raise PropertyError(
                f"radio-group.options[{index}]: object member names must be strings"
            )
        unknown = sorted(set(item) - allowed)
        if unknown:
            raise PropertyError(
                f"radio-group.options[{index}]: unknown member {unknown[0]!r}"
            )
        option_value = item.get("value")
        label = item.get("label")
        if not isinstance(option_value, str) or not isinstance(label, str):
            raise PropertyError(
                f"radio-group.options[{index}]: value and label must be strings"
            )
        if (
            not option_value
            or len(option_value.encode("utf-8")) > MAX_RADIO_VALUE_BYTES
        ):
            raise PropertyError(
                f"radio-group.options[{index}]: value must contain 1..128 bytes"
            )
        label = _bounded_label(label, "radio-group.options.label")
        disabled = item.get("disabled", False)
        if type(disabled) is not bool:
            raise PropertyError(
                f"radio-group.options[{index}].disabled: expected a boolean"
            )
        if option_value in values:
            raise PropertyError(
                f"radio-group.options: duplicate value {option_value!r}"
            )
        values.add(option_value)
        options.append(RadioOption(option_value, label, disabled))
    return options


def _canonical_radio_options(
    values: Sequence[RadioOption],
) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for value in values:
        if not isinstance(value, RadioOption):
            raise _form_argument(
                "radio options must contain RadioOption values",
                "values",
                f"{_SOURCE}._canonical_radio_options",
            )
        output.append(
            {
                "value": value.value,
                "label": value.label,
                "disabled": value.disabled,
            }
        )
    return output


def _normalize_radio_options(value: list[Any]) -> list[Any]:
    return _canonical_radio_options(_parse_radio_options(value))


def _radio_config(config: WidgetConfig) -> WidgetConfig:
    if not isinstance(config, WidgetConfig):
        raise _form_argument(
            "RadioGroup requires a WidgetConfig",
            "config",
            f"{_SOURCE}._radio_config",
        )
    return replace(
        config,
        type_name="RadioGroup" if config.type_name == "Widget" else config.type_name,
        style_role=config.style_role or "radio",
        focusable=True,
        activation_command="form.select_option",
    )


class RadioGroup(Widget):
    def __init__(self, config: WidgetConfig) -> None:
        super().__init__(_radio_config(config))
        self._selection = RadioSelectionModel()
        host = self.properties
        self._label = Property(
            host,
            "label",
            PropertyDeclaration(
                str,
                "",
                normalize=lambda value: _bounded_label(value, "radio-group.label"),
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._options: Property[list[Any]] = Property(
            host,
            "options",
            PropertyDeclaration(
                list,
                [],
                normalize=_normalize_radio_options,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._value = Property(
            host,
            "value",
            PropertyDeclaration(
                str,
                "",
                normalize=self._normalize_value,
                invalidation=InvalidationClass.STYLE,
                serializable=True,
                config_eligible=True,
            ),
        )
        self._command = Property(
            host,
            "command",
            PropertyDeclaration(
                str,
                "",
                normalize=lambda value: _normalized_form_command(
                    value, "radio-group.command"
                ),
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._invalid = Property(
            host,
            "invalid",
            PropertyDeclaration(
                bool,
                False,
                invalidation=InvalidationClass.STYLE,
                config_eligible=True,
            ),
        )
        self._disabled = Property(
            host,
            "disabled",
            PropertyDeclaration(
                bool,
                False,
                invalidation=InvalidationClass.STYLE,
                config_eligible=True,
            ),
        )

        self._commands: CommandRegistry | None = None
        self._router: EventRouter | None = None
        self._command_handler = 0
        self._router_handlers: list[int] = []
        self._pointer_option: int | None = None

        self.declare_interaction_dimension(
            "checked", ("unchecked", "checked"), "unchecked"
        )
        self.declare_interaction_dimension("validity", ("valid", "invalid"), "valid")
        self._options.add_observer(self._options_changed)
        self._value.add_observer(self._value_changed)
        self._invalid.add_observer(lambda _old, _new: self._sync_invalid_state())
        self._disabled.add_observer(lambda _old, _new: self._sync_disabled_state())
        self.declare_persistence_field(
            PersistenceField("value", "string", "", Sensitivity.PUBLIC)
        )

    def _normalize_value(self, value: str) -> str:
        if len(value.encode("utf-8")) > MAX_RADIO_VALUE_BYTES:
            raise PropertyError("radio-group.value exceeds the 128-byte bound")
        if value and not self._selection.contains(value):
            raise PropertyError(f"radio-group.value {value!r} is not a declared option")
        return value

    @property
    def label_property(self) -> Property[str]:
        return self._label

    @property
    def options_property(self) -> Property[list[Any]]:
        return self._options

    @property
    def value_property(self) -> Property[str]:
        return self._value

    @property
    def command_property(self) -> Property[str]:
        return self._command

    @property
    def invalid_property(self) -> Property[bool]:
        return self._invalid

    @property
    def disabled_property(self) -> Property[bool]:
        return self._disabled

    @property
    def label(self) -> str:
        return self._label.get()

    def set_label(self, value: str) -> bool:
        return self._label.set(value)

    @property
    def radio_options(self) -> tuple[RadioOption, ...]:
        return self._selection.options

    def set_options(self, values: Sequence[RadioOption]) -> bool:
        if isinstance(values, (str, bytes, bytearray)):
            raise _form_argument(
                "radio options must be a sequence of RadioOption values",
                "values",
                f"{_SOURCE}.RadioGroup.set_options",
            )
        return self._options.set(_canonical_radio_options(values))

    @property
    def value(self) -> str:
        return self._value.get()

    def set_value(self, value: str) -> bool:
        return self._value.set(value)

    @property
    def command(self) -> str:
        return self._command.get()

    def set_command(self, value: str) -> bool:
        return self._command.set(value)

    @property
    def invalid(self) -> bool:
        return self._invalid.get()

    def set_invalid(self, value: bool) -> bool:
        return self._invalid.set(value)

    @property
    def disabled(self) -> bool:
        return self._disabled.get()

    def set_disabled(self, value: bool) -> bool:
        return self._disabled.set(value)

    @property
    def selection_model(self) -> RadioSelectionModel:
        return self._selection

    @property
    def style_parts(self) -> tuple[str, ...]:
        return ("box", "indicator", "label", "option")

    def _options_changed(self, _old: list[Any], new: list[Any]) -> None:
        self._selection._replace_options(_parse_radio_options(new), self.value)
        if self._selection.value != self.value:
            self._value.set(self._selection.value)
        self._sync_checked_state()

    def _value_changed(self, _old: str, new: str) -> None:
        self._selection._select(new)
        self._sync_checked_state()

    def _sync_checked_state(self) -> None:
        self.set_interaction("checked", "unchecked" if not self.value else "checked")

    def _sync_invalid_state(self) -> None:
        self.set_interaction("validity", "invalid" if self.invalid else "valid")

    def _sync_disabled_state(self) -> None:
        self.set_enablement(
            Enablement.DISABLED if self.disabled else Enablement.ENABLED
        )

    def _dispatch_bound(
        self, next_value: str, source_context: CommandContext
    ) -> CommandResult:
        if not self.command:
            return CommandResult.completed()
        if self._commands is None:
            return CommandResult.failed("radio-group has no command registry")
        return self._commands.invoke(
            self.command,
            {"value": next_value},
            CommandContext(
                target=self,
                view_id=source_context.view_id,
                scope_id=source_context.scope_id,
                trace_id=source_context.trace_id,
            ),
        )

    def _handle_select(self, context: CommandContext) -> CommandResult:
        if self.disabled or self.enablement is Enablement.DISABLED:
            return CommandResult.failed(f"radio-group {self.identifier!r} is disabled")
        if self.availability is not Availability.AVAILABLE:
            return CommandResult.failed(
                f"radio-group {self.identifier!r} is not available"
            )

        candidate = (
            self.radio_options[self._pointer_option]
            if self._pointer_option is not None
            and self._pointer_option < len(self.radio_options)
            else self._selection._cursor_option()
        )
        self._pointer_option = None
        if candidate is None or candidate.disabled:
            return CommandResult.failed(
                f"radio-group {self.identifier!r} has no enabled option to select"
            )
        if candidate.value == self.value:
            return CommandResult.completed({"value": candidate.value, "changed": False})

        previous = self.value
        next_value = candidate.value
        bound = self._dispatch_bound(next_value, context)
        if not _accepted(bound):
            error = _result_error(bound)
            if self.tree is not None:
                self.tree.diagnose(
                    f"radio-group {self.identifier!r} retained its prior value: {error}"
                )
            return CommandResult.failed(error)

        self._value.set(next_value)
        index = next(
            index
            for index, option in enumerate(self.radio_options)
            if option.value == next_value
        )
        self.emit_event(
            "form.value_changed",
            {
                "control": "radio",
                "previous": previous,
                "value": next_value,
                "option_index": index,
                "command": self.command,
                "correlation": bound.correlation_id,
            },
        )
        return CommandResult.completed(
            {
                "value": next_value,
                "changed": True,
                "async": bound.status is CommandStatus.PENDING,
                "correlation": bound.correlation_id,
            }
        )

    def _option_at(self, point: Point) -> int | None:
        content = self.content_rect
        if not content.contains_point(point):
            return None
        header = 1 if self.label else 0
        row = point.y - content.origin.y - header
        return row if 0 <= row < len(self.radio_options) else None

    def on_mount(self) -> None:
        owner = self.tree
        if owner is None:
            return
        self._commands = owner.command_registry
        self._router = owner.router
        group = weakref.ref(self)
        if self._commands is not None:
            if not self._commands.is_registered("form.select_option"):
                self._commands.register_command(
                    "form.select_option", "Select radio option"
                )

            def select(context: CommandContext) -> CommandResult:
                selected = group()
                return (
                    CommandResult.failed("radio-group was destroyed before activation")
                    if selected is None
                    else selected._handle_select(context)
                )

            self._command_handler = self._commands.add_handler(
                "form.select_option",
                HandlerTier.WIDGET_LOCAL,
                self.identifier,
                None,
                select,
            )

        if self._router is not None:

            def key_pressed(context: EventContext) -> None:
                selected = group()
                if selected is None or selected.disabled:
                    return
                payload = context.event.payload
                key = payload.get("key", "") if isinstance(payload, Mapping) else ""
                delta = 0
                if key in {"Down", "Right"}:
                    delta = 1
                elif key in {"Up", "Left"}:
                    delta = -1
                else:
                    return
                if selected._selection._move_cursor(delta):
                    selected.mark_invalidated(InvalidationClass.PAINT)
                context.mark_handled()

            def mouse_released(context: EventContext) -> None:
                selected = group()
                if selected is None:
                    return
                payload = context.event.payload
                x = payload.get("x", 0) if isinstance(payload, Mapping) else 0
                y = payload.get("y", 0) if isinstance(payload, Mapping) else 0
                point = Point(
                    x if type(x) is int else 0,
                    y if type(y) is int else 0,
                )
                selected._pointer_option = selected._option_at(point)
                if (
                    selected._pointer_option is not None
                    and selected._selection._set_cursor(selected._pointer_option)
                ):
                    selected.mark_invalidated(InvalidationClass.PAINT)

            self._router_handlers.extend(
                (
                    self._router.add_handler(self, "input.key.pressed", key_pressed),
                    self._router.add_handler(
                        self, "input.mouse.released", mouse_released
                    ),
                )
            )

        self._sync_checked_state()
        self._sync_invalid_state()
        self._sync_disabled_state()

    def _detach_runtime_services(self) -> None:
        router, self._router = self._router, None
        router_handlers = tuple(self._router_handlers)
        self._router_handlers.clear()
        commands, self._commands = self._commands, None
        command_handler, self._command_handler = self._command_handler, 0
        self._pointer_option = None
        errors: list[BaseException] = []
        if router is not None:
            for registration in router_handlers:
                try:
                    router.remove_handler(registration)
                except BaseException as error:
                    errors.append(error)
        if commands is not None and command_handler:
            try:
                commands.remove_handler(command_handler)
            except BaseException as error:
                errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("radio group runtime detach failed", errors)

    def on_unmount(self) -> None:
        self._detach_runtime_services()

    def on_dispose(self) -> None:
        errors: list[BaseException] = []
        try:
            self._detach_runtime_services()
        except BaseException as error:
            errors.append(error)
        try:
            super().on_dispose()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("radio group disposal failed", errors)

    def activate(self, trace_id: str = "") -> CommandResult:
        if self._commands is None:
            return CommandResult.failed("radio-group has no mounted command registry")
        return self._commands.invoke(
            "form.select_option",
            None,
            CommandContext(target=self, trace_id=trace_id),
        )

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        del context
        width = display_width(self.label)
        for option in self.radio_options:
            prefix_width = display_width(self._status_marker(option)) + 5
            width = max(width, prefix_width + display_width(option.label))
        rows = len(self.radio_options) or 1
        if self.label:
            rows += 1
        return Size(
            min(width, available.width),
            min(rows, available.height),
        )

    def _status_marker(self, option: RadioOption) -> str:
        marker = ""
        if self.availability is not Availability.AVAILABLE:
            marker += "?"
        if self.invalid:
            marker += "!"
        if self.disabled or self.enablement is Enablement.DISABLED or option.disabled:
            marker += "-"
        return marker or " "

    def on_paint(self, painter: Painter) -> None:
        content = self.content_rect
        if content.size.width <= 0 or content.size.height <= 0:
            return
        painter.fill(content, self.resolved_style())
        y = content.origin.y
        if self.label:
            painter.write_text(
                Point(content.origin.x, y),
                ellipsize(self.label, content.size.width, EllipsisPlacement.END),
                self.resolved_part_style("label"),
            )
            y += 1
        if not self.radio_options and y < content.bottom:
            painter.write_text(
                Point(content.origin.x, y),
                ellipsize("(no options)", content.size.width, EllipsisPlacement.END),
                self.resolved_part_style("option"),
            )
            return
        for index, option in enumerate(self.radio_options):
            if y >= content.bottom:
                break
            cursor = self.pseudo_state("focus") and self._selection.cursor == index
            checked = option.value == self.value
            prefix = (
                self._status_marker(option)
                + (">" if cursor else " ")
                + ("(*) " if checked else "( ) ")
            )
            visible_prefix = ellipsize(
                prefix, content.size.width, EllipsisPlacement.END
            )
            painter.write_text(
                Point(content.origin.x, y),
                visible_prefix,
                self.resolved_part_style("indicator"),
            )
            used = display_width(visible_prefix)
            if used < content.size.width:
                painter.write_text(
                    Point(content.origin.x + used, y),
                    ellipsize(
                        option.label,
                        content.size.width - used,
                        EllipsisPlacement.END,
                    ),
                    self.resolved_part_style("option"),
                )
            y += 1

    def inspect(self) -> dict[str, Any]:
        output = super().inspect()
        options = [
            {
                "role": "radio",
                "value": option.value,
                "label": option.label,
                "checked": option.value == self.value,
                "disabled": self.disabled or option.disabled,
                "cursor": self._selection.cursor == index,
            }
            for index, option in enumerate(self.radio_options)
        ]
        output["radio_group"] = {
            "label": self.label,
            "value": self.value,
            "command": self.command,
            "invalid": self.invalid,
            "disabled": self.disabled,
            "options": options,
        }
        output["accessibility"] = {
            "role": "radiogroup",
            "name": self.label,
            "value": self.value,
            "checked": bool(self.value),
            "invalid": self.invalid,
            "enabled": self.enablement is Enablement.ENABLED,
            "children": options,
        }
        return output


__all__ = [
    "MAX_FORM_LABEL_BYTES",
    "MAX_RADIO_OPTIONS",
    "MAX_RADIO_VALUE_BYTES",
    "BooleanControl",
    "BooleanControlKind",
    "Checkbox",
    "RadioGroup",
    "RadioOption",
    "RadioSelectionModel",
    "Toggle",
]
