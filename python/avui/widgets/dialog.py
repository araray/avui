"""Overlay-backed Dialog and Button confirmation service (AVUI-WID-025)."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace
from enum import Enum
import json
from typing import Any
import weakref

from avui.commands import (
    CommandContext,
    CommandRegistry,
    CommandResult,
    CommandStatus,
    HandlerTier,
    valid_command_alias_id,
)
from avui.core import Enablement, Focus, Point, Rect, Size, Visibility
from avui.errors import ArgumentError, AvuiError
from avui.events import EventContext, EventRouter
from avui.focus import FocusManager, OutsidePressPolicy, ScopeConfig
from avui.layout import EllipsisPlacement, LayoutContext
from avui.render import Attr, OverlayOptions, Painter, Style
from avui.tags import Provenance
from avui.text import graphemes, sanitize, text_width
from avui.widget import (
    ConfirmationRequest,
    ConfirmationResolution,
    InvalidationClass,
    Property,
    PropertyDeclaration,
    PropertyError,
    Widget,
    WidgetConfig,
    WidgetError,
    WidgetTree,
)

from .text import ellipsize


MAX_DIALOG_TEXT_BYTES = 64 * 1024
MAX_DIALOG_TITLE_BYTES = 4096
MAX_DIALOG_ACTIONS = 32
MAX_DIALOG_BODY_ROWS = 4096
PREFERRED_DIALOG_WIDTH = 72
PREFERRED_DIALOG_BODY_ROWS = 12
DIALOG_WHEEL_ROWS = 3

_CONTROL_COMMANDS = (
    "dialog.accept",
    "dialog.cancel",
    "dialog.dismiss",
)
_RECURSIVE_COMMANDS = {*_CONTROL_COMMANDS, "dialog.action"}

_SOURCE = "avui.widgets.dialog"


def _dialog_argument(message: str, parameter: str, source: str) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
    )


class DialogActionRole(str, Enum):
    ORDINARY = "ordinary"
    DEFAULT = "default"
    CANCEL = "cancel"


class DialogActionVariant(str, Enum):
    DEFAULT = "default"
    PRIMARY = "primary"
    DANGER = "danger"


@dataclass(frozen=True, slots=True)
class DialogAction:
    label: str
    command: str = ""
    args: dict[str, Any] = field(default_factory=dict)
    role: DialogActionRole = DialogActionRole.ORDINARY
    variant: DialogActionVariant = DialogActionVariant.DEFAULT

    def __post_init__(self) -> None:
        object.__setattr__(self, "args", deepcopy(self.args))


@dataclass(frozen=True, slots=True)
class DialogCloseResult:
    role: str
    action_index: int | None
    command: str
    correlation_id: str
    reason: str


DialogCloseCallback = Callable[[DialogCloseResult], None]


class DialogShowHandle:
    """Single-shot result carrier returned by ``Application.show_dialog``.

    The handle never blocks: ``completed`` flips when the dialog closes (or
    fails to present), ``result`` exposes the delivered close result for
    inspection, and :meth:`consume` hands the result over exactly once.
    A dialog whose result was already consumed by another consumer (an
    ``on_close`` callback or an awaited future) yields ``None``; a dialog
    that failed to present raises its typed error from the first
    :meth:`consume` call.
    """

    def __init__(self, correlation_id: str) -> None:
        if not isinstance(correlation_id, str) or not correlation_id:
            raise _dialog_argument(
                "dialog handle correlation ID must be a non-empty string",
                "correlation_id",
                f"{_SOURCE}.DialogShowHandle",
            )
        self._correlation_id = correlation_id
        self._result: DialogCloseResult | None = None
        self._consumed = False
        self._failure: AvuiError | None = None

    @property
    def correlation_id(self) -> str:
        return self._correlation_id

    @property
    def completed(self) -> bool:
        return self._result is not None or self._failure is not None

    @property
    def result(self) -> DialogCloseResult | None:
        return self._result

    @property
    def failure(self) -> AvuiError | None:
        return self._failure

    def consume(self) -> DialogCloseResult | None:
        """Return the close result exactly once, raising a recorded failure."""

        if self._consumed:
            return None
        self._consumed = True
        if self._failure is not None:
            raise self._failure
        return self._result

    def _deliver(self, result: DialogCloseResult) -> None:
        if self._result is None:
            self._result = result

    def _mark_consumed(self) -> None:
        self._consumed = True

    def _fail(self, error: AvuiError) -> None:
        if self._failure is None:
            self._failure = error


def _bounded_safe_text(value: str, maximum: int, *, single_line: bool) -> str:
    if not isinstance(value, str):
        raise _dialog_argument(
            "dialog text must be a string", "value", f"{_SOURCE}._bounded_safe_text"
        )
    output = sanitize(value)
    if single_line:
        output = output.replace("\n", " ")
    used = 0
    bounded: list[str] = []
    for cluster in graphemes(output):
        encoded = len(cluster.encode("utf-8"))
        if used + encoded > maximum:
            break
        bounded.append(cluster)
        used += encoded
    return "".join(bounded)


def _exact_json_object(value: object, path: str) -> dict[str, Any]:
    if not isinstance(value, Mapping) or any(not isinstance(key, str) for key in value):
        raise PropertyError(f"{path}: expected an object")
    try:
        copied = json.loads(
            json.dumps(dict(value), allow_nan=False, separators=(",", ":"))
        )
    except (TypeError, ValueError) as error:
        raise PropertyError(f"{path}: expected an exact JSON object") from error
    if not isinstance(copied, dict):
        raise PropertyError(f"{path}: expected an object")
    return copied


def _normalize_actions(value: list[Any]) -> list[Any]:
    if not isinstance(value, list):
        raise PropertyError("dialog.actions: expected an array")
    if len(value) > MAX_DIALOG_ACTIONS:
        raise PropertyError("dialog.actions: action count exceeds 32")

    normalized: list[dict[str, Any]] = []
    found_default = False
    found_cancel = False
    allowed = {"args", "command", "label", "role", "variant"}
    for index, source in enumerate(value):
        path = f"dialog.actions[{index}]"
        if not isinstance(source, Mapping):
            raise PropertyError(f"{path}: expected an object")
        unknown = next((key for key in source if key not in allowed), None)
        if unknown is not None:
            raise PropertyError(f"{path}.{unknown}: unknown member")

        label = source.get("label", "")
        command = source.get("command", "")
        role = source.get("role", DialogActionRole.ORDINARY.value)
        variant = source.get("variant", DialogActionVariant.DEFAULT.value)
        if not isinstance(label, str):
            raise PropertyError(f"{path}.label: expected a string")
        if not isinstance(command, str):
            raise PropertyError(f"{path}.command: expected a string")
        if command.startswith("command:"):
            command = command[8:]
        if command and (
            not valid_command_alias_id(command) or command in _RECURSIVE_COMMANDS
        ):
            raise PropertyError(f"{path}.command: invalid or recursive command ID")
        args = _exact_json_object(source.get("args", {}), f"{path}.args")
        if role not in {member.value for member in DialogActionRole}:
            raise PropertyError(f"{path}.role: expected ordinary, default, or cancel")
        if role == DialogActionRole.DEFAULT.value:
            if found_default:
                raise PropertyError(
                    "dialog.actions: at most one default action is allowed"
                )
            found_default = True
        if role == DialogActionRole.CANCEL.value:
            if found_cancel:
                raise PropertyError(
                    "dialog.actions: at most one cancel action is allowed"
                )
            found_cancel = True
        if variant not in {member.value for member in DialogActionVariant}:
            raise PropertyError(f"{path}.variant: expected default, primary, or danger")
        label = _bounded_safe_text(label, MAX_DIALOG_TITLE_BYTES, single_line=True)
        if not label:
            label = (
                "OK"
                if role == DialogActionRole.DEFAULT.value
                else (
                    "Cancel"
                    if role == DialogActionRole.CANCEL.value
                    else (command or "Action")
                )
            )
        normalized.append(
            {
                "label": label,
                "command": command,
                "args": args,
                "role": role,
                "variant": variant,
            }
        )
    return normalized


def _parse_actions(value: Sequence[object]) -> list[DialogAction]:
    output: list[DialogAction] = []
    for item in value:
        assert isinstance(item, Mapping)
        args = item["args"]
        assert isinstance(args, dict)
        output.append(
            DialogAction(
                str(item["label"]),
                str(item["command"]),
                args,
                DialogActionRole(str(item["role"])),
                DialogActionVariant(str(item["variant"])),
            )
        )
    return output


def _dialog_config(config: WidgetConfig) -> WidgetConfig:
    if not isinstance(config, WidgetConfig):
        raise _dialog_argument(
            "Dialog requires a WidgetConfig", "config", f"{_SOURCE}._dialog_config"
        )
    return replace(
        config,
        type_name="Dialog" if config.type_name == "Widget" else config.type_name,
        style_role=config.style_role or "dialog",
        focusable=False,
        activation_command="",
    )


def _event_payload(context: EventContext) -> Mapping[str, Any]:
    value = context.event.payload
    return value if isinstance(value, Mapping) else {}


def _event_string(context: EventContext, name: str) -> str:
    value = _event_payload(context).get(name)
    return value if isinstance(value, str) else ""


def _event_bool(context: EventContext, name: str) -> bool:
    value = _event_payload(context).get(name)
    return value if type(value) is bool else False


def _event_int(context: EventContext, name: str) -> int:
    value = _event_payload(context).get(name)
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
    }.get(result.status, "command failed")


def _wrap_dialog_text(value: str, width: int) -> list[str]:
    if width <= 0:
        return []
    output: list[str] = []
    for line in value.split("\n"):
        if len(output) >= MAX_DIALOG_BODY_ROWS:
            break
        if not line:
            output.append("")
            continue
        current: list[str] = []
        cells = 0
        for cluster in graphemes(line):
            cluster_width = max(1, text_width(cluster))
            if current and cells + cluster_width > width:
                output.append("".join(current))
                if len(output) >= MAX_DIALOG_BODY_ROWS:
                    break
                current = []
                cells = 0
            if cluster_width <= width:
                current.append(cluster)
                cells += cluster_width
        if len(output) >= MAX_DIALOG_BODY_ROWS:
            break
        if current:
            output.append("".join(current))
    if not output and value:
        output.append("")
    return output


def _longest_line_width(value: str) -> int:
    return min(
        PREFERRED_DIALOG_WIDTH,
        max((text_width(line) for line in value.split("\n")), default=0),
    )


def _style_with(style: Style, attribute: Attr) -> Style:
    return Style(style.fg, style.bg, style.attrs | attribute)


class _DialogActionWidget(Widget):
    def __init__(self, identifier: str, owner: Dialog, index: int) -> None:
        super().__init__(
            WidgetConfig(
                identifier,
                type_name="DialogAction",
                style_role="dialog-action",
                focusable=True,
                activation_command="dialog.action",
            )
        )
        self._owner = weakref.ref(owner)
        self._index = index
        self._commands: CommandRegistry | None = None
        self._handler = 0
        if index < len(owner.action_specs):
            self.assign_tag(
                f"variant:{owner.action_specs[index].variant.value}",
                Provenance.CODE,
            )

    def on_measure(self, _context: LayoutContext, available: Size) -> Size:
        owner = self._owner()
        width = 3
        if owner is not None and self._index < len(owner.action_specs):
            width = max(3, text_width(owner.action_specs[self._index].label) + 2)
        return Size(min(available.width, width), min(available.height, 1))

    def on_paint(self, painter: Painter) -> None:
        owner = self._owner()
        if (
            owner is None
            or self.content_rect.empty
            or self._index >= len(owner.action_specs)
        ):
            return
        action = owner.action_specs[self._index]
        style = self.resolved_style().merge(owner.resolved_part_style("action"))
        if action.role is DialogActionRole.DEFAULT:
            style = style.merge(owner.resolved_part_style("action-default"))
        elif action.role is DialogActionRole.CANCEL:
            style = style.merge(owner.resolved_part_style("action-cancel"))
        if action.variant is DialogActionVariant.PRIMARY:
            style = style.merge(owner.resolved_part_style("action-primary"))
        elif action.variant is DialogActionVariant.DANGER:
            style = style.merge(owner.resolved_part_style("action-danger"))
        if self.tree is not None and self.tree.focus_state(self) is Focus.FOCUSED:
            style = _style_with(style, Attr.REVERSE)
        if self.enablement is Enablement.DISABLED:
            style = _style_with(style, Attr.DIM)
        painter.fill(self.content_rect, style)
        painter.write_text(
            self.content_rect.origin,
            ellipsize(
                f"[{action.label}]",
                self.content_rect.size.width,
                EllipsisPlacement.END,
            ),
            style,
        )

    def inspect(self) -> dict[str, Any]:
        output = super().inspect()
        owner = self._owner()
        if owner is not None and self._index < len(owner.action_specs):
            action = owner.action_specs[self._index]
            output["accessibility"] = {
                "role": "button",
                "name": action.label,
                "action_role": action.role.value,
                "enabled": self.enablement is Enablement.ENABLED,
            }
        return output

    def on_mount(self) -> None:
        owner = self._owner()
        self._commands = None if self.tree is None else self.tree.command_registry
        if owner is None or self._commands is None:
            return
        if not self._commands.is_registered("dialog.action"):
            self._commands.register_command("dialog.action", "Invoke dialog action")
        selected = weakref.ref(self)

        def invoke(context: CommandContext) -> CommandResult:
            action_widget = selected()
            dialog = None if action_widget is None else action_widget._owner()
            if action_widget is None or dialog is None:
                return CommandResult.failed("dialog action was destroyed")
            return (
                CommandResult.completed()
                if dialog._activate_action(action_widget._index, context)
                else CommandResult.failed("dialog action was not accepted")
            )

        self._handler = self._commands.add_handler(
            "dialog.action",
            HandlerTier.WIDGET_LOCAL,
            self.identifier,
            None,
            invoke,
        )

    def _detach(self) -> None:
        commands, self._commands = self._commands, None
        handler, self._handler = self._handler, 0
        if commands is not None and handler:
            commands.remove_handler(handler)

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
            raise BaseExceptionGroup("dialog action disposal failed", errors)


class _DialogBodyViewport(Widget):
    def __init__(self, identifier: str, owner: Dialog) -> None:
        super().__init__(
            WidgetConfig(
                identifier,
                type_name="DialogBodyViewport",
                style_role="dialog-body",
            )
        )
        self._owner = weakref.ref(owner)

    def on_measure(self, _context: LayoutContext, available: Size) -> Size:
        return available

    def on_arrange(self, context: LayoutContext, content: Rect) -> None:
        owner = self._owner()
        if owner is not None:
            owner._arrange_body(context, content)

    def on_paint(self, painter: Painter) -> None:
        owner = self._owner()
        if owner is None:
            return
        painter.fill(self.content_rect, owner.resolved_part_style("body"))
        if owner.body_widget is None:
            owner._paint_text_body(painter, self.content_rect)

    def paint_children(self, painter: Painter) -> None:
        clipped = painter.sub_painter(self.content_rect)
        for child in self.children:
            child.paint(clipped)
        painter.absorb_dropped(clipped.dropped_writes)


class _DialogPanel(Widget):
    def __init__(self, identifier: str, owner: Dialog) -> None:
        super().__init__(
            WidgetConfig(
                identifier,
                type_name="DialogPanel",
                style_role="dialog-panel",
            )
        )
        self._owner = weakref.ref(owner)
        self._body = _DialogBodyViewport(f"{identifier}/body", owner)
        self.add_child(self._body)
        self._router: EventRouter | None = None
        self._handlers: list[int] = []

    @property
    def body_viewport(self) -> _DialogBodyViewport:
        return self._body

    def on_measure(self, _context: LayoutContext, available: Size) -> Size:
        return available

    def on_arrange(self, context: LayoutContext, _content: Rect) -> None:
        owner = self._owner()
        if owner is None:
            return
        self._body._measure_layout(context, owner.body_viewport_rect.size)
        self._body._arrange_layout(context, owner.body_viewport_rect)

        count = len(owner._action_widgets)
        if count == 0 or owner.action_row_rect.empty:
            for action in owner._action_widgets:
                action._measure_layout(context, Size())
                action._arrange_layout(
                    context, Rect(owner.action_row_rect.origin, Size())
                )
            return
        gaps = count - 1
        available = max(0, owner.action_row_rect.size.width - gaps)
        base, extra = divmod(available, count)
        x = owner.action_row_rect.origin.x
        for index, action in enumerate(owner._action_widgets):
            width = base + (1 if index < extra else 0)
            action.set_enablement(
                Enablement.ENABLED
                if owner._action_enabled(index, action)
                else Enablement.DISABLED
            )
            action._measure_layout(context, Size(width, 1))
            action._arrange_layout(
                context,
                Rect.from_xywh(x, owner.action_row_rect.origin.y, width, 1),
            )
            x += width + 1

    def on_paint(self, painter: Painter) -> None:
        owner = self._owner()
        if owner is None or self.content_rect.empty:
            return
        panel = self.content_rect
        painter.fill(panel, owner.resolved_style())
        if owner.body_viewport_rect.origin.y > panel.origin.y:
            title = Rect.from_xywh(panel.origin.x, panel.origin.y, panel.size.width, 1)
            style = owner.resolved_part_style("title")
            painter.fill(title, style)
            inset = 1 if title.size.width > 1 else 0
            painter.write_text(
                Point(title.origin.x + inset, title.origin.y),
                ellipsize(
                    owner.title,
                    max(0, title.size.width - 2),
                    EllipsisPlacement.END,
                ),
                style,
            )
        if not owner.action_row_rect.empty:
            painter.fill(
                owner.action_row_rect,
                owner.resolved_part_style("action-row"),
            )

    def on_mount(self) -> None:
        owner = self._owner()
        self._router = None if self.tree is None else self.tree.router
        if owner is None or self._router is None:
            return
        selected = weakref.ref(self)

        def key_input(context: EventContext) -> None:
            # Global traversal or a focused action may already have consumed the key.
            if context.handled:
                return
            panel = selected()
            dialog = None if panel is None else panel._owner()
            if dialog is None:
                return
            key = _event_string(context, "key")
            repeat = _event_bool(context, "repeat")
            handled = True
            if key == "Esc":
                if not repeat:
                    context.dispatch_command(
                        "overlay.dismiss"
                        if dialog.dismiss_policy == "dismiss"
                        else dialog._default_cancel_command()
                    )
            elif key == "Enter":
                if not repeat:
                    context.dispatch_command(dialog._default_accept_command())
            elif key == "Tab":
                if dialog._focus is not None:
                    dialog._focus.focus_next("dialog-tab")
            elif key == "Shift+Tab":
                if dialog._focus is not None:
                    dialog._focus.focus_previous("dialog-shift-tab")
            elif key == "PageUp":
                dialog._scroll_body(-max(1, dialog.body_viewport_rect.size.height))
            elif key == "PageDown":
                dialog._scroll_body(max(1, dialog.body_viewport_rect.size.height))
            elif key in {"Home", "Ctrl+Home"}:
                dialog._scroll_body_edge(False)
            elif key in {"End", "Ctrl+End"}:
                dialog._scroll_body_edge(True)
            else:
                handled = False
            if handled:
                context.mark_handled()

        def wheel(context: EventContext) -> None:
            panel = selected()
            dialog = None if panel is None else panel._owner()
            delta = _event_int(context, "delta_y")
            if dialog is not None and delta:
                dialog._scroll_body(-delta * DIALOG_WHEEL_ROWS)
                context.mark_handled()

        self._handlers.extend(
            (
                self._router.add_handler(self, "input.key.pressed", key_input),
                self._router.add_handler(self, "input.mouse.wheel", wheel),
            )
        )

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
            raise BaseExceptionGroup("dialog panel detach failed", errors)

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
            raise BaseExceptionGroup("dialog panel disposal failed", errors)


class _DialogLayer(Widget):
    def __init__(self, identifier: str, owner: Dialog) -> None:
        super().__init__(
            WidgetConfig(
                identifier,
                type_name="DialogLayer",
                style_role="dialog-overlay",
            )
        )
        self._owner = weakref.ref(owner)
        self._panel = _DialogPanel(f"{identifier}/panel", owner)
        self.add_child(self._panel)
        self._router: EventRouter | None = None
        self._handler = 0

    @property
    def panel(self) -> _DialogPanel:
        return self._panel

    def on_measure(self, _context: LayoutContext, available: Size) -> Size:
        return available

    def on_arrange(self, context: LayoutContext, content: Rect) -> None:
        owner = self._owner()
        if owner is not None:
            owner._arrange_panel(self._panel, context, content)

    def on_mount(self) -> None:
        owner = self._owner()
        self._router = None if self.tree is None else self.tree.router
        if owner is None or self._router is None:
            return
        selected = weakref.ref(self)

        def outside_press(context: EventContext) -> None:
            layer = selected()
            if layer is None:
                return
            dialog = layer._owner()
            if dialog is None or dialog.modal:
                return
            point = Point(
                _event_int(context, "x"),
                _event_int(context, "y"),
            )
            if layer._panel.frame_rect.contains_point(point):
                return
            if dialog.dismiss_policy == "dismiss":
                dialog.dismiss(context.event.trace_id)
            else:
                dialog._diagnose(
                    f"modeless dialog {dialog.identifier!r} rejected an "
                    "outside pointer press"
                )
            context.mark_handled()

        self._handler = self._router.add_handler(
            self, "input.mouse.pressed", outside_press
        )

    def _detach(self) -> None:
        router, self._router = self._router, None
        handler, self._handler = self._handler, 0
        if router is not None and handler:
            router.remove_handler(handler)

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
            raise BaseExceptionGroup("dialog layer disposal failed", errors)


class Dialog(Widget):
    """A modal or modeless dialog presented through an owned overlay root."""

    def __init__(self, config: WidgetConfig) -> None:
        super().__init__(_dialog_config(config))
        host = self.properties
        self._title = Property(
            host,
            "title",
            PropertyDeclaration(
                str,
                "",
                normalize=lambda value: _bounded_safe_text(
                    value, MAX_DIALOG_TITLE_BYTES, single_line=True
                ),
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._body = Property(
            host,
            "body",
            PropertyDeclaration(
                str,
                "",
                normalize=lambda value: _bounded_safe_text(
                    value, MAX_DIALOG_TEXT_BYTES, single_line=False
                ),
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._actions: Property[list[Any]] = Property(
            host,
            "actions",
            PropertyDeclaration(
                list,
                [],
                normalize=_normalize_actions,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._modal = Property(
            host,
            "modal",
            PropertyDeclaration(
                bool,
                True,
                invalidation=InvalidationClass.FULL,
                config_eligible=True,
            ),
        )
        self._dismiss_policy = Property(
            host,
            "dismiss_policy",
            PropertyDeclaration(
                str,
                "reject",
                normalize=self._normalize_dismiss_policy,
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._specs: list[DialogAction] = []
        self._body_widget: Widget | None = None
        self._panel: _DialogPanel | None = None
        self._body_viewport: _DialogBodyViewport | None = None
        self._action_widgets: list[_DialogActionWidget] = []
        self._body_rows: list[str] = []
        self._body_scroll = 0
        self._body_extent = 0
        self._panel_rect = Rect()
        self._body_rect = Rect()
        self._action_row_rect = Rect()
        self._open = False
        self._auto_open = True
        self._opening_pending = False
        self._auto_open_pending = False
        self._rebuild_pending = False
        self._invoker_view_id = ""
        self._invoker_scope_id = ""
        self._invoker_trace_id = ""
        self._commands: CommandRegistry | None = None
        self._router: EventRouter | None = None
        self._focus: FocusManager | None = None
        self._mounted_tree: WidgetTree | None = None
        self._command_handlers: list[int] = []
        self._close_callback: DialogCloseCallback | None = None

        self.set_visibility(Visibility.HIDDEN)
        self.declare_interaction_dimension("open", ("closed", "open"), "closed")
        self._actions.add_observer(self._actions_changed)
        self._modal.add_observer(lambda _old, _new: self._schedule_rebuild())
        self._dismiss_policy.add_observer(lambda _old, _new: self._schedule_rebuild())
        self._body.add_observer(self._body_changed)

    @staticmethod
    def _normalize_dismiss_policy(value: str) -> str:
        if value not in {"reject", "dismiss"}:
            raise PropertyError("dialog.dismiss_policy: expected reject or dismiss")
        return value

    def _actions_changed(self, _old: list[Any], value: list[Any]) -> None:
        self._specs = _parse_actions(value)
        self._body_scroll = 0
        self._schedule_rebuild()

    def _body_changed(self, _old: str, _new: str) -> None:
        self._body_scroll = 0

    @property
    def title_property(self) -> Property[str]:
        return self._title

    @property
    def body_property(self) -> Property[str]:
        return self._body

    @property
    def actions_property(self) -> Property[list[Any]]:
        return self._actions

    @property
    def modal_property(self) -> Property[bool]:
        return self._modal

    @property
    def dismiss_policy_property(self) -> Property[str]:
        return self._dismiss_policy

    @property
    def title(self) -> str:
        return self._title.get()

    def set_title(self, value: str) -> bool:
        return self._title.set(value)

    @property
    def body(self) -> str:
        return self._body.get()

    def set_body(self, value: str) -> bool:
        return self._body.set(value)

    @property
    def actions(self) -> list[Any]:
        return deepcopy(self._actions.get())

    @property
    def action_specs(self) -> tuple[DialogAction, ...]:
        return tuple(self._specs)

    def set_actions(self, value: list[Any]) -> bool:
        return self._actions.set(value)

    @property
    def modal(self) -> bool:
        return self._modal.get()

    def set_modal(self, value: bool) -> bool:
        return self._modal.set(value)

    @property
    def dismiss_policy(self) -> str:
        return self._dismiss_policy.get()

    def set_dismiss_policy(self, value: str) -> bool:
        return self._dismiss_policy.set(value)

    def set_body_widget(self, widget: Widget) -> Widget:
        if not isinstance(widget, Widget):
            raise _dialog_argument(
                "dialog body widget must be a Widget",
                "widget",
                f"{_SOURCE}.Dialog.set_body_widget",
            )
        if self.mounted or self._body_widget is not None or self.children:
            raise WidgetError(
                "dialog.body: widget subtree must be assigned exactly once before mount"
            )
        self._body_widget = widget
        return self.add_child(widget)

    @property
    def body_widget(self) -> Widget | None:
        return self._body_widget

    @property
    def is_open(self) -> bool:
        return self._open

    @property
    def auto_open(self) -> bool:
        return self._auto_open

    def set_auto_open(self, enabled: bool) -> bool:
        if type(enabled) is not bool:
            raise _dialog_argument(
                "dialog auto-open flag must be a boolean",
                "enabled",
                f"{_SOURCE}.Dialog.set_auto_open",
            )
        if enabled == self._auto_open:
            return False
        self._auto_open = enabled
        if not enabled:
            self._auto_open_pending = False
        return True

    @property
    def overlay_root_id(self) -> str:
        return f"{self.identifier}/__dialog_overlay"

    @property
    def body_scroll_row(self) -> int:
        return self._body_scroll

    @property
    def body_row_count(self) -> int:
        return self._body_extent

    @property
    def panel_rect(self) -> Rect:
        return self._panel_rect

    @property
    def body_viewport_rect(self) -> Rect:
        return self._body_rect

    @property
    def action_row_rect(self) -> Rect:
        return self._action_row_rect

    @property
    def style_parts(self) -> Sequence[str]:
        return (
            "title",
            "body",
            "action-row",
            "action",
            "action-default",
            "action-cancel",
            "action-primary",
            "action-danger",
        )

    def set_close_callback(self, callback: DialogCloseCallback | None) -> None:
        if callback is not None and not callable(callback):
            raise _dialog_argument(
                "dialog close callback must be callable or None",
                "callback",
                f"{_SOURCE}.Dialog.set_close_callback",
            )
        self._close_callback = callback

    def _diagnose(self, message: str) -> None:
        if self._mounted_tree is not None:
            self._mounted_tree.diagnose(message)

    def _default_accept_command(self) -> str:
        return "dialog.accept"

    def _default_cancel_command(self) -> str:
        return "dialog.cancel"

    def _schedule_open(self) -> None:
        if self._opening_pending or self._open or self._mounted_tree is None:
            return
        self._opening_pending = True
        selected = weakref.ref(self)

        def deferred_open() -> None:
            dialog = selected()
            if dialog is not None:
                dialog._opening_pending = False
                dialog.open(dialog._invoker_trace_id)

        if not self._mounted_tree.defer_internal(
            deferred_open, f"{self.overlay_root_id}:open"
        ):
            self._opening_pending = False
            self._diagnose(
                f"dialog {self.identifier!r} could not queue its open mutation"
            )

    def open(self, trace_id: str = "") -> bool:
        if not isinstance(trace_id, str):
            raise _dialog_argument(
                "dialog trace ID must be a string",
                "trace_id",
                f"{_SOURCE}.Dialog.open",
            )
        if self._open or self._opening_pending:
            return False
        if self._mounted_tree is None or self._focus is None:
            self._diagnose(
                f"dialog {self.identifier!r} cannot open without mounted "
                "overlay/focus services"
            )
            return False
        self._invoker_trace_id = trace_id
        active = self._focus.active_scope
        if active is not None:
            self._invoker_scope_id = active.id
        if self._router is not None and self._router.dispatch_depth:
            self._schedule_open()
            return self._opening_pending
        if not self._present_visual(announce=True):
            return False
        self._open = True
        self._auto_open_pending = False
        self.set_interaction("open", "open")
        self.mark_invalidated(InvalidationClass.FULL)
        return True

    @staticmethod
    def _preorder(root: Widget) -> list[Widget]:
        output = [root]
        for child in root.children:
            output.extend(Dialog._preorder(child))
        return output

    def _present_visual(self, *, announce: bool) -> bool:
        if self._mounted_tree is None or self._focus is None:
            return False
        stale = self._mounted_tree.find(self.overlay_root_id)
        if stale is not None:
            if (
                self._body_widget is not None
                and self._body_widget.mounted
                and self._body_widget.parent is not self
                and self.mounted
            ):
                self._mounted_tree.reparent(self._body_widget, self)
            if not self._mounted_tree._retire_framework_owned(
                self.overlay_root_id
            ):
                self._diagnose(
                    f"dialog {self.identifier!r} could not recover its stale overlay"
                )
                return False

        layer = _DialogLayer(self.overlay_root_id, self)
        panel = layer.panel
        viewport = panel.body_viewport
        try:
            self._mounted_tree.mount_owned_overlay_root(
                self,
                layer,
                OverlayOptions(modal=self.modal),
            )
            self._panel = panel
            self._body_viewport = viewport
            if self._body_widget is not None and self._body_widget.mounted:
                self._mounted_tree.reparent(self._body_widget, viewport)
            self._rebuild_action_widgets(panel)
        except Exception as error:
            self._panel = None
            self._body_viewport = None
            self._action_widgets.clear()
            if (
                self._body_widget is not None
                and self._body_widget.mounted
                and self._body_widget.parent is not self
                and self.mounted
            ):
                try:
                    self._mounted_tree.reparent(self._body_widget, self)
                except Exception:
                    self._diagnose(
                        f"dialog {self.identifier!r} could not recover its body "
                        "after an overlay construction failure"
                    )
                    self._body_widget = None
            if self._mounted_tree.find(self.overlay_root_id) is not None:
                self._mounted_tree._retire_framework_owned(self.overlay_root_id)
            self._diagnose(
                f"dialog {self.identifier!r} could not mount its overlay: {error}"
            )
            return False

        panel.set_focusable(False)
        default_target: Widget | None = None
        for index, action in enumerate(self._specs):
            if action.role is DialogActionRole.DEFAULT and self._action_enabled(
                index, self._action_widgets[index]
            ):
                default_target = self._action_widgets[index]
                break
        if default_target is None:
            default_target = next(
                (
                    candidate
                    for candidate in self._preorder(panel)
                    if candidate is not panel
                    and self._focus.eligible_in(candidate, panel)
                ),
                None,
            )
        if default_target is None:
            panel.set_focusable(True)
            default_target = panel

        self._focus.push_scope(
            ScopeConfig(
                self.overlay_root_id,
                panel,
                default_target,
                modal=self.modal,
                outside_press=(
                    OutsidePressPolicy.DISMISS
                    if self.dismiss_policy == "dismiss"
                    else OutsidePressPolicy.REJECT
                ),
            ),
            "dialog-opened",
        )
        active = self._focus.active_scope
        if active is None or active.id != self.overlay_root_id:
            self._remove_visual(scope_already_popped=True)
            self._diagnose(
                f"dialog {self.identifier!r} could not establish its focus scope"
            )
            return False
        selected = weakref.ref(self)

        def outside_dismissed() -> None:
            dialog = selected()
            if dialog is not None:
                dialog._outside_dismissed()

        self._focus.set_outside_dismiss_handler(self.overlay_root_id, outside_dismissed)
        if announce:
            self.emit_event(
                "dialog.opened",
                {
                    "modal": self.modal,
                    "dismiss_policy": self.dismiss_policy,
                    "title": self.title,
                },
            )
        return True

    def _rebuild_action_widgets(self, panel: _DialogPanel) -> None:
        assert self._mounted_tree is not None
        self._action_widgets.clear()
        for index in range(len(self._specs)):
            action = _DialogActionWidget(
                f"{self.overlay_root_id}/panel/action/{index}", self, index
            )
            self._mounted_tree.mount(panel, action)
            action.set_enablement(
                Enablement.ENABLED
                if self._action_enabled(index, action)
                else Enablement.DISABLED
            )
            self._action_widgets.append(action)

    def _schedule_rebuild(self) -> None:
        if not self._open or self._rebuild_pending or self._mounted_tree is None:
            return
        self._rebuild_pending = True
        selected = weakref.ref(self)

        def rebuild() -> None:
            dialog = selected()
            if dialog is not None:
                dialog._rebuild_pending = False
                dialog._rebuild_visual()

        if not self._mounted_tree.defer_internal(
            rebuild, f"{self.overlay_root_id}:rebuild"
        ):
            self._rebuild_pending = False
            self._diagnose(
                f"dialog {self.identifier!r} could not queue its visual rebuild"
            )

    def _rebuild_visual(self) -> None:
        if not self._open or self._mounted_tree is None:
            return
        self._remove_visual()
        if not self._present_visual(announce=False):
            self._open = False
            self.set_interaction("open", "closed")
            self._diagnose(
                f"dialog {self.identifier!r} closed because its updated "
                "visual could not be rebuilt"
            )
        self.mark_invalidated(InvalidationClass.FULL)

    def _remove_visual(self, *, scope_already_popped: bool = False) -> None:
        owner_tree = self._mounted_tree
        if owner_tree is None:
            self._panel = None
            self._body_viewport = None
            self._action_widgets.clear()
            return
        if not scope_already_popped and self._focus is not None:
            active = self._focus.active_scope
            if active is not None and active.id == self.overlay_root_id:
                self._focus.pop_scope("dialog-closed")

        layer = owner_tree.find(self.overlay_root_id)
        if layer is None:
            self._panel = None
            self._body_viewport = None
            self._action_widgets.clear()
            return
        deferred = self._router is not None and self._router.dispatch_depth != 0
        if deferred:
            layer.set_visibility(Visibility.HIDDEN)
            selected = weakref.ref(self)
            root_id = self.overlay_root_id

            def remove() -> None:
                dialog = selected()
                if dialog is None:
                    return
                if (
                    dialog._body_widget is not None
                    and dialog._body_widget.mounted
                    and dialog._body_widget.parent is not dialog
                    and dialog.mounted
                ):
                    owner_tree.reparent(dialog._body_widget, dialog)
                if owner_tree.find(root_id) is not None:
                    owner_tree._retire_framework_owned(root_id)

            if not owner_tree.defer_internal(remove, f"{root_id}:close"):
                self._diagnose(
                    f"dialog {self.identifier!r} hid its overlay but could "
                    "not queue removal; the next open or owner unmount will "
                    "recover it"
                )
        else:
            if (
                self._body_widget is not None
                and self._body_widget.mounted
                and self._body_widget.parent is not self
                and self.mounted
            ):
                owner_tree.reparent(self._body_widget, self)
            owner_tree._retire_framework_owned(self.overlay_root_id)
        self._panel = None
        self._body_viewport = None
        self._action_widgets.clear()

    def _close_with_role(
        self,
        role: str,
        action_index: int | None,
        command: str,
        correlation: str,
        reason: str,
        *,
        scope_already_popped: bool = False,
    ) -> bool:
        if not self._open:
            return False
        self._invoker_trace_id = ""
        self._remove_visual(scope_already_popped=scope_already_popped)
        self._open = False
        self._auto_open_pending = False
        self.set_interaction("open", "closed")
        self.mark_invalidated(InvalidationClass.FULL)
        result = DialogCloseResult(role, action_index, command, correlation, reason)
        self.emit_event(
            "dialog.closed",
            {
                "role": role,
                "action_index": action_index,
                "command": command or None,
                "correlation": correlation,
                "reason": reason,
            },
        )
        callback = self._close_callback
        if callback is not None:
            try:
                callback(result)
            except Exception as error:
                self._diagnose(
                    f"dialog {self.identifier!r} close callback failed: {error}"
                )
        return True

    def _outside_dismissed(self) -> None:
        self._close_with_role(
            "dismiss",
            None,
            "",
            "",
            "outside-press",
            scope_already_popped=True,
        )

    def _action_enabled(self, index: int, target: Widget | None = None) -> bool:
        if not 0 <= index < len(self._specs):
            return False
        action = self._specs[index]
        if not action.command:
            return True
        if self._commands is None:
            return False
        return self._commands.is_enabled(
            action.command,
            CommandContext(
                target=target or self,
                view_id=self._invoker_view_id,
                scope_id=(
                    self.overlay_root_id if self._open else self._invoker_scope_id
                ),
                trace_id=self._invoker_trace_id,
            ),
        )

    def _activate_action(self, index: int, incoming: CommandContext) -> bool:
        if not self._open or not 0 <= index < len(self._specs):
            return False
        action = self._specs[index]
        correlation = ""
        if action.command:
            if self._commands is None or not self._action_enabled(
                index,
                incoming.target if isinstance(incoming.target, Widget) else None,
            ):
                self._diagnose(
                    f"dialog {self.identifier!r} action {action.label!r} is disabled"
                )
                return False
            result = self._commands.invoke(
                action.command,
                action.args,
                CommandContext(
                    target=incoming.target or self,
                    view_id=incoming.view_id or self._invoker_view_id,
                    scope_id=incoming.scope_id or self.overlay_root_id,
                    trace_id=incoming.trace_id,
                ),
            )
            if not _accepted(result):
                self._diagnose(
                    f"dialog {self.identifier!r} action command "
                    f"{action.command!r} failed: {_command_failure(result)}"
                )
                return False
            correlation = result.correlation_id
        return self._close_with_role(
            action.role.value,
            index,
            action.command,
            correlation,
            "action",
        )

    def _handle_control(self, command: str, context: CommandContext) -> CommandResult:
        if not self._open:
            return CommandResult.failed("dialog is closed")
        if command == "overlay.dismiss" and self.dismiss_policy != "dismiss":
            return CommandResult.failed("dialog dismissal is rejected by policy")
        if command in {"dialog.dismiss", "overlay.dismiss"}:
            return (
                CommandResult.completed()
                if self._close_with_role("dismiss", None, "", "", "command")
                else CommandResult.failed("dialog could not dismiss")
            )
        desired = (
            DialogActionRole.DEFAULT
            if command == "dialog.accept"
            else DialogActionRole.CANCEL
        )
        for index, action in enumerate(self._specs):
            if action.role is desired:
                return (
                    CommandResult.completed()
                    if self._activate_action(index, context)
                    else CommandResult.failed("dialog action was not accepted")
                )
        return (
            CommandResult.completed()
            if self._close_with_role(desired.value, None, "", "", "command")
            else CommandResult.failed("dialog could not close")
        )

    def _control_context(self, trace_id: str) -> CommandContext:
        if not isinstance(trace_id, str):
            raise _dialog_argument(
                "dialog trace ID must be a string",
                "trace_id",
                f"{_SOURCE}.Dialog._control_context",
            )
        return CommandContext(
            target=self,
            view_id=self._invoker_view_id,
            scope_id=(self.overlay_root_id if self._open else self._invoker_scope_id),
            trace_id=trace_id,
        )

    def accept(self, trace_id: str = "") -> bool:
        return _accepted(
            self._handle_control("dialog.accept", self._control_context(trace_id))
        )

    def cancel(self, trace_id: str = "") -> bool:
        return _accepted(
            self._handle_control("dialog.cancel", self._control_context(trace_id))
        )

    def dismiss(self, trace_id: str = "") -> bool:
        return _accepted(
            self._handle_control("dialog.dismiss", self._control_context(trace_id))
        )

    def _register_commands(self) -> None:
        if self._commands is None:
            return
        for command, title in (
            ("dialog.accept", "Accept dialog"),
            ("dialog.cancel", "Cancel dialog"),
            ("dialog.dismiss", "Dismiss dialog"),
            ("dialog.action", "Invoke dialog action"),
            ("overlay.dismiss", "Dismiss topmost overlay"),
        ):
            if not self._commands.is_registered(command):
                self._commands.register_command(command, title)
        selected = weakref.ref(self)
        for command in _CONTROL_COMMANDS:

            def handler(
                context: CommandContext, command_id: str = command
            ) -> CommandResult:
                dialog = selected()
                return (
                    CommandResult.failed("dialog was destroyed")
                    if dialog is None
                    else dialog._handle_control(command_id, context)
                )

            self._command_handlers.extend(
                (
                    self._commands.add_handler(
                        command,
                        HandlerTier.WIDGET_LOCAL,
                        self.identifier,
                        None,
                        handler,
                    ),
                    self._commands.add_handler(
                        command,
                        HandlerTier.VIEW_SCOPE,
                        self.overlay_root_id,
                        None,
                        handler,
                    ),
                )
            )

        def overlay_enabled(_context: CommandContext) -> bool:
            dialog = selected()
            return (
                dialog is not None
                and dialog.is_open
                and dialog.dismiss_policy == "dismiss"
            )

        def overlay_handler(context: CommandContext) -> CommandResult:
            dialog = selected()
            return (
                CommandResult.failed("dialog was destroyed")
                if dialog is None
                else dialog._handle_control("overlay.dismiss", context)
            )

        self._command_handlers.append(
            self._commands.add_handler(
                "overlay.dismiss",
                HandlerTier.VIEW_SCOPE,
                self.overlay_root_id,
                overlay_enabled,
                overlay_handler,
                lambda _context: "topmost dialog is not dismissible by policy",
            )
        )

    def on_mount(self) -> None:
        owner = self.tree
        if owner is None:
            return
        self._mounted_tree = owner
        self._commands = owner.command_registry
        self._router = owner.router
        self._focus = owner.focus_manager
        self._register_commands()
        self._auto_open_pending = self._auto_open
        if (
            self._auto_open_pending
            and self._focus is not None
            and self._focus.active_scope is not None
        ):
            self._schedule_open()

    def on_ready(self) -> None:
        if self._auto_open_pending and not self._open:
            self._schedule_open()

    def _detach_runtime_services(self) -> None:
        commands, self._commands = self._commands, None
        command_handlers = tuple(self._command_handlers)
        self._command_handlers.clear()
        self._router = None
        self._focus = None
        self._mounted_tree = None
        self._panel = None
        self._body_viewport = None
        self._action_widgets.clear()
        self._open = False
        self._opening_pending = False
        self._auto_open_pending = False
        self._rebuild_pending = False
        self._invoker_view_id = ""
        self._invoker_scope_id = ""
        self._invoker_trace_id = ""
        errors: list[BaseException] = []
        if commands is not None:
            for handler in command_handlers:
                try:
                    commands.remove_handler(handler)
                except BaseException as error:
                    errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("dialog runtime detach failed", errors)

    def on_unmount(self) -> None:
        self._detach_runtime_services()

    def on_dispose(self) -> None:
        errors: list[BaseException] = []
        try:
            self._detach_runtime_services()
        except BaseException as error:
            errors.append(error)
        self._close_callback = None
        try:
            super().on_dispose()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("dialog disposal failed", errors)

    def on_measure(self, _context: LayoutContext, _available: Size) -> Size:
        return Size()

    def _arrange_panel(
        self, panel: _DialogPanel, context: LayoutContext, viewport: Rect
    ) -> None:
        if viewport.empty:
            self._panel_rect = Rect(viewport.origin, Size())
            self._body_rect = self._panel_rect
            self._action_row_rect = self._panel_rect
            panel._measure_layout(context, Size())
            panel._arrange_layout(context, self._panel_rect)
            return

        max_width = max(1, min(viewport.size.width, PREFERRED_DIALOG_WIDTH))
        preferred_content = max(text_width(self.title), _longest_line_width(self.body))
        action_width = sum(text_width(action.label) + 2 for action in self._specs)
        if self._specs:
            action_width += len(self._specs) - 1
        preferred_content = max(preferred_content, action_width)
        panel_width = min(
            max_width,
            max(min(20, max_width), preferred_content + 2),
        )
        inner_width = max(0, panel_width - 2)

        self._body_rows = _wrap_dialog_text(self.body, inner_width)
        body_preferred = len(self._body_rows)
        if self._body_widget is not None and self._body_widget.mounted:
            measured = self._body_widget._measure_layout(
                context, Size(inner_width, MAX_DIALOG_BODY_ROWS)
            )
            body_preferred = measured.height
        self._body_extent = max(0, body_preferred)

        action_height = 1 if self._specs else 0
        wanted_height = (
            1 + max(1, min(body_preferred, PREFERRED_DIALOG_BODY_ROWS)) + action_height
        )
        panel_height = max(1, min(viewport.size.height, wanted_height))
        self._panel_rect = Rect.from_xywh(
            viewport.origin.x + (viewport.size.width - panel_width) // 2,
            viewport.origin.y + (viewport.size.height - panel_height) // 2,
            panel_width,
            panel_height,
        )
        title_height = 1 if panel_height > action_height else 0
        body_height = max(0, panel_height - title_height - action_height)
        self._body_rect = Rect.from_xywh(
            self._panel_rect.origin.x + (1 if panel_width > 1 else 0),
            self._panel_rect.origin.y + title_height,
            max(0, panel_width - 2),
            body_height,
        )
        self._action_row_rect = (
            Rect(self._panel_rect.origin, Size())
            if not action_height
            else Rect.from_xywh(
                self._body_rect.origin.x,
                self._panel_rect.bottom - 1,
                self._body_rect.size.width,
                1,
            )
        )
        maximum = max(0, self._body_extent - body_height)
        self._body_scroll = min(self._body_scroll, maximum)
        panel._measure_layout(context, self._panel_rect.size)
        panel._arrange_layout(context, self._panel_rect)

    def _arrange_body(self, context: LayoutContext, content: Rect) -> None:
        if self._body_widget is None or not self._body_widget.mounted:
            return
        height = max(content.size.height, self._body_extent)
        self._body_widget._arrange_layout(
            context,
            Rect.from_xywh(
                content.origin.x,
                content.origin.y - self._body_scroll,
                content.size.width,
                height,
            ),
        )

    def _paint_text_body(self, painter: Painter, content: Rect) -> None:
        if content.empty:
            return
        style = self.resolved_part_style("body")
        for row in range(content.size.height):
            source = self._body_scroll + row
            if source >= len(self._body_rows):
                break
            painter.write_text(
                Point(content.origin.x, content.origin.y + row),
                ellipsize(self._body_rows[source], content.size.width, None),
                style,
            )

    def _scroll_body(self, delta: int) -> None:
        visible = max(0, self._body_rect.size.height)
        maximum = max(0, self._body_extent - visible)
        bounded = max(0, min(maximum, self._body_scroll + delta))
        if bounded != self._body_scroll:
            self._body_scroll = bounded
            self.mark_invalidated(InvalidationClass.ARRANGE)

    def _scroll_body_edge(self, end: bool) -> None:
        visible = max(0, self._body_rect.size.height)
        target = max(0, self._body_extent - visible) if end else 0
        if target != self._body_scroll:
            self._body_scroll = target
            self.mark_invalidated(InvalidationClass.ARRANGE)

    @staticmethod
    def _rect_json(rect: Rect) -> dict[str, int]:
        return {
            "x": rect.origin.x,
            "y": rect.origin.y,
            "width": rect.size.width,
            "height": rect.size.height,
        }

    def inspect(self) -> dict[str, Any]:
        output = super().inspect()
        output["dialog"] = {
            "open": self._open,
            "modal": self.modal,
            "dismiss_policy": self.dismiss_policy,
            "body_kind": "widget" if self._body_widget is not None else "text",
            "body_scroll": self._body_scroll,
            "body_rows": self._body_extent,
            "panel": self._rect_json(self._panel_rect),
            "body_viewport": self._rect_json(self._body_rect),
            "action_row": self._rect_json(self._action_row_rect),
            "actions": [
                {
                    "index": index,
                    "label": action.label,
                    "command": action.command or None,
                    "role": action.role.value,
                    "variant": action.variant.value,
                    "enabled": self._action_enabled(index),
                }
                for index, action in enumerate(self._specs)
            ],
        }
        output["accessibility"] = {
            "role": "dialog",
            "name": self.title,
            "modal": self.modal,
            "background_inert": self.modal and self._open,
            "focus_trapped": self.modal and self._open,
        }
        return output


@dataclass(slots=True)
class _PendingConfirmation:
    request: ConfirmationRequest
    resolution: ConfirmationResolution


@dataclass(slots=True)
class _ActiveConfirmation:
    owner_id: str
    host_id: str
    resolution: ConfirmationResolution


class DialogConfirmationService:
    """Bounded FIFO Dialog implementation of ``Button.confirm``."""

    def __init__(self) -> None:
        self._tree: WidgetTree | None = None
        self._pending: deque[_PendingConfirmation] = deque()
        self._active: _ActiveConfirmation | None = None
        self._present_pending = False

    def attach(self, tree: WidgetTree) -> None:
        if not isinstance(tree, WidgetTree):
            raise _dialog_argument(
                "dialog confirmation service requires a WidgetTree",
                "tree",
                f"{_SOURCE}.DialogConfirmationService.attach",
            )
        if self._tree is not None and self._tree is not tree:
            raise WidgetError(
                "dialog.confirmation: service is already attached to another tree"
            )
        self._tree = tree

    def detach(self) -> None:
        if self._tree is not None and self._active is not None:
            dialog = self._tree.find(self._active.host_id)
            if isinstance(dialog, Dialog):
                dialog.set_close_callback(None)
            if self._tree.find(self._active.host_id) is not None:
                self._tree._retire_framework_owned(self._active.host_id)
        self._pending.clear()
        self._active = None
        self._present_pending = False
        self._tree = None

    @property
    def pending_count(self) -> int:
        return len(self._pending) + (1 if self._active is not None else 0)

    def _owner_known(self, owner_id: str) -> bool:
        return (self._active is not None and self._active.owner_id == owner_id) or any(
            pending.request.owner_id == owner_id for pending in self._pending
        )

    def _diagnose(self, message: str) -> None:
        if self._tree is not None:
            self._tree.diagnose(message)

    def request(
        self,
        request: ConfirmationRequest,
        resolution: ConfirmationResolution,
    ) -> bool:
        if not isinstance(request, ConfirmationRequest):
            raise _dialog_argument(
                "dialog confirmation requires a ConfirmationRequest",
                "request",
                f"{_SOURCE}.DialogConfirmationService.request",
            )
        if not callable(resolution):
            raise _dialog_argument(
                "dialog confirmation resolution must be callable",
                "resolution",
                f"{_SOURCE}.DialogConfirmationService.request",
            )
        if (
            self._tree is None
            or self._tree.find(request.owner_id) is None
            or self._owner_known(request.owner_id)
            or self.pending_count >= 64
        ):
            return False
        prompt = _bounded_safe_text(
            request.prompt, MAX_DIALOG_TEXT_BYTES, single_line=False
        )
        bounded = ConfirmationRequest(
            request.owner_id,
            prompt or "Confirm?",
            request.command,
            request.args,
        )
        self._pending.append(_PendingConfirmation(bounded, resolution))
        if self._active is None and not self._present_pending:
            self._schedule_present()
            if not self._present_pending:
                self._pending.pop()
                return False
        return True

    def _schedule_present(self) -> None:
        if (
            self._tree is None
            or self._active is not None
            or not self._pending
            or self._present_pending
        ):
            return
        self._present_pending = True
        selected = weakref.ref(self)

        def present() -> None:
            service = selected()
            if service is not None:
                service._present_pending = False
                service._present_next()

        if not self._tree.defer_internal(present, "dialog.confirmation:present"):
            self._present_pending = False
            self._diagnose("dialog confirmation queue could not schedule presentation")

    def _present_next(self) -> None:
        if self._tree is None or self._active is not None:
            return
        while self._pending:
            pending = self._pending.popleft()
            owner = self._tree.find(pending.request.owner_id)
            if owner is None:
                continue
            host_id = f"{pending.request.owner_id}/__confirmation_dialog"
            if self._tree.find(host_id) is not None:
                self._tree._retire_framework_owned(host_id)
            dialog = Dialog(WidgetConfig(host_id))
            dialog.set_title("Confirm")
            dialog.set_body(pending.request.prompt)
            dialog.set_modal(True)
            dialog.set_dismiss_policy("reject")
            dialog.set_actions(
                [
                    {
                        "label": "Cancel",
                        "role": "cancel",
                        "variant": "default",
                    },
                    {
                        "label": "OK",
                        "role": "default",
                        "variant": "primary",
                    },
                ]
            )
            selected = weakref.ref(self)
            owner_id = pending.request.owner_id

            def closed(result: DialogCloseResult) -> None:
                service = selected()
                if (
                    service is not None
                    and service._active is not None
                    and service._active.owner_id == owner_id
                ):
                    service._finish_active(result.role == "default")

            dialog.set_close_callback(closed)
            self._active = _ActiveConfirmation(owner_id, host_id, pending.resolution)
            try:
                self._tree.mount_owned_overlay_root(owner, dialog)
                return
            except Exception as error:
                rejected = self._active.resolution
                self._active = None
                self._diagnose(
                    f"dialog confirmation for {owner_id!r} could not mount: {error}"
                )
                try:
                    rejected(False)
                except Exception:
                    self._diagnose("dialog confirmation rejection callback failed")

    def _finish_active(self, confirmed: bool) -> None:
        if self._tree is None or self._active is None:
            return
        finished = self._active
        self._active = None
        owner_tree = self._tree

        def cleanup() -> None:
            if owner_tree.find(finished.host_id) is not None:
                owner_tree._retire_framework_owned(finished.host_id)

        dispatching = (
            self._tree.router is not None and self._tree.router.dispatch_depth != 0
        )
        if dispatching:
            if not self._tree.defer_internal(cleanup, f"{finished.host_id}:remove"):
                self._diagnose(
                    "dialog confirmation host could not queue removal; a "
                    "later request or owner unmount will recover it"
                )
        else:
            cleanup()
        try:
            finished.resolution(confirmed)
        except Exception as error:
            self._diagnose(f"dialog confirmation resolution failed: {error}")
        self._schedule_present()

    def cancel(self, owner_id: str) -> bool:
        if not isinstance(owner_id, str):
            raise _dialog_argument(
                "dialog confirmation owner ID must be a string",
                "owner_id",
                f"{_SOURCE}.DialogConfirmationService.cancel",
            )
        for index, pending in enumerate(self._pending):
            if pending.request.owner_id == owner_id:
                del self._pending[index]
                return True
        if self._active is None or self._active.owner_id != owner_id:
            return False
        host_id = self._active.host_id
        self._active = None
        if self._tree is not None:
            dialog = self._tree.find(host_id)
            if isinstance(dialog, Dialog):
                dialog.set_close_callback(None)
                dialog.dismiss()
            owner_tree = self._tree

            def cleanup() -> None:
                if owner_tree.find(host_id) is not None:
                    owner_tree._retire_framework_owned(host_id)

            dispatching = (
                self._tree.router is not None and self._tree.router.dispatch_depth != 0
            )
            if dispatching:
                if not self._tree.defer_internal(cleanup, f"{host_id}:cancel"):
                    self._diagnose(
                        "cancelled dialog confirmation could not queue host removal"
                    )
            else:
                cleanup()
        self._schedule_present()
        return True
