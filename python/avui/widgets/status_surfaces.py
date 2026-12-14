"""Native status and notification surfaces (AVUI-WID-007/027)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from enum import Enum
import math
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
from avui.core import Point, Rect, Size, Visibility
from avui.data import BindingEngine, ProviderManager, ProviderRefreshStatus
from avui.errors import ArgumentError
from avui.events import EventContext, EventRouter, PointerPolicy
from avui.layout import EllipsisPlacement, LayoutContext
from avui.render import Painter
from avui.runtime import Scheduler
from avui.tags import Provenance, Tag, TagAssignment
from avui.text import graphemes, sanitize, text_width
from avui.widget import (
    DENIED_MARKER,
    DEGRADED_MARKER,
    EMPTY_PLACEHOLDER,
    ERROR_MARKER,
    InvalidationClass,
    LOADING_PLACEHOLDER,
    PersistenceField,
    PresentationState,
    Property,
    PropertyDeclaration,
    PropertyError,
    Sensitivity,
    SPINNER_TICK_MS,
    STALE_MARKER,
    UNAVAILABLE_MARKER,
    Widget,
    WidgetConfig,
    WidgetTree,
)

from .dialog import Dialog, DialogCloseResult
from .spinner_catalog import DEFAULT_SPINNER_NAME, default_spinner_registry
from .text import display_width, ellipsize


MAX_STATUS_FIELDS = 32
MAX_STATUS_TEXT_BYTES = 4096
MAX_STATUS_FIELD_WIDTH = 4096
MAX_NOTIFICATIONS_VISIBLE = 32
MAX_NOTIFICATION_HISTORY = 128
MAX_NOTIFICATION_MESSAGE_BYTES = 4096
MAX_NOTIFICATION_TITLE_BYTES = 256
MAX_NOTIFICATION_DURATION_SECONDS = 3600.0
PREFERRED_NOTIFICATION_WIDTH = 48

_SOURCE = "avui.widgets.status_surfaces"


def _status_argument(message: str, parameter: str, source: str) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
    )


class StatusFieldWidth(str, Enum):
    AUTO = "auto"
    FIXED = "fixed"
    FLEX = "flex"


@dataclass(frozen=True, slots=True)
class StatusField:
    id: str
    text: str = ""
    align: str = "left"
    width_policy: StatusFieldWidth = StatusFieldWidth.AUTO
    width: int = 0
    state: PresentationState = PresentationState.NORMAL
    detail: str = ""


class NotificationSeverity(str, Enum):
    INFO = "info"
    SUCCESS = "success"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


class NotificationPostStatus(str, Enum):
    VISIBLE = "visible"
    OVERFLOWED = "overflowed"
    MUTED = "muted"
    REQUIRES_DIALOG = "requires-dialog"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class NotificationRequest:
    message: str
    severity: NotificationSeverity = NotificationSeverity.INFO
    assertive: bool = False
    requires_decision: bool = False
    # Optional single-line title prefix rendered before the message body.
    title: str = ""
    # None falls back to the center's duration property; 0 keeps the
    # notification until acknowledged; a positive value overrides the
    # center-level expiry in milliseconds.
    duration_ms: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.message, str):
            raise _status_argument(
                "notification message must be a string",
                "message",
                f"{_SOURCE}.NotificationRequest",
            )
        if not isinstance(self.severity, NotificationSeverity):
            raise _status_argument(
                "notification severity must be a NotificationSeverity",
                "severity",
                f"{_SOURCE}.NotificationRequest",
            )
        if type(self.assertive) is not bool:
            raise _status_argument(
                "notification flags must be booleans",
                "assertive",
                f"{_SOURCE}.NotificationRequest",
            )
        if type(self.requires_decision) is not bool:
            raise _status_argument(
                "notification flags must be booleans",
                "requires_decision",
                f"{_SOURCE}.NotificationRequest",
            )
        if not isinstance(self.title, str):
            raise _status_argument(
                "notification title must be a string",
                "title",
                f"{_SOURCE}.NotificationRequest",
            )
        if self.duration_ms is not None and (
            type(self.duration_ms) is not int or self.duration_ms < 0
        ):
            raise _status_argument(
                "notification duration_ms must be None or a non-negative int",
                "duration_ms",
                f"{_SOURCE}.NotificationRequest",
            )


@dataclass(frozen=True, slots=True)
class NotificationPostResult:
    status: NotificationPostStatus
    id: str = ""
    message: str = ""

    @property
    def accepted(self) -> bool:
        return self.status in {
            NotificationPostStatus.VISIBLE,
            NotificationPostStatus.OVERFLOWED,
            NotificationPostStatus.MUTED,
        }


def _bounded_safe_text(value: str, maximum: int) -> str:
    if not isinstance(value, str):
        raise _status_argument(
            "status surface text must be a string",
            "value",
            f"{_SOURCE}._bounded_safe_text",
        )
    value = sanitize(value).replace("\n", " ")
    used = 0
    output: list[str] = []
    for cluster in graphemes(value):
        encoded = len(cluster.encode("utf-8"))
        if used + encoded > maximum:
            break
        output.append(cluster)
        used += encoded
    return "".join(output)


def _status_config(config: WidgetConfig) -> WidgetConfig:
    if not isinstance(config, WidgetConfig):
        raise _status_argument(
            "StatusBar requires a WidgetConfig", "config", f"{_SOURCE}._status_config"
        )
    return replace(
        config,
        type_name="StatusBar" if config.type_name == "Widget" else config.type_name,
        style_role=config.style_role or "status",
        focusable=False,
        activation_command="",
    )


def _normalize_fields(value: list[Any]) -> list[Any]:
    if not isinstance(value, list):
        raise PropertyError("status-bar.fields: expected an array")
    if len(value) > MAX_STATUS_FIELDS:
        raise PropertyError("status-bar.fields: at most 32 fields are allowed")
    allowed = {"align", "detail", "id", "state", "text", "width"}
    seen: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for index, item in enumerate(value):
        path = f"status-bar.fields[{index}]"
        if not isinstance(item, Mapping):
            raise PropertyError(f"{path}: expected an object")
        unknown = next((key for key in item if key not in allowed), None)
        if unknown is not None:
            raise PropertyError(f"{path}: unknown member {unknown!r}")
        identifier = item.get("id")
        if not isinstance(identifier, str):
            raise PropertyError(f"{path}.id: expected a string")
        identifier = _bounded_safe_text(identifier, 128)
        if not identifier or identifier in seen:
            raise PropertyError(f"{path}.id: expected a unique non-empty ID")
        seen.add(identifier)

        def string_member(name: str, fallback: str = "") -> str:
            member = item.get(name, fallback)
            if not isinstance(member, str):
                raise PropertyError(f"{path}.{name}: expected a string")
            return member

        align = string_member("align", "left")
        if align not in {"left", "center", "right"}:
            raise PropertyError(f"{path}.align: expected left, center, or right")
        state = string_member("state", PresentationState.NORMAL.value)
        try:
            PresentationState(state)
        except ValueError as error:
            raise PropertyError(f"{path}.state: unknown presentation state") from error
        width = item.get("width", StatusFieldWidth.AUTO.value)
        if isinstance(width, str):
            if width not in {StatusFieldWidth.AUTO.value, StatusFieldWidth.FLEX.value}:
                raise PropertyError(
                    f"{path}.width: expected auto, flex, or a positive integer"
                )
        elif type(width) is int:
            if not 1 <= width <= MAX_STATUS_FIELD_WIDTH:
                raise PropertyError(f"{path}.width: fixed width is outside [1, 4096]")
        else:
            raise PropertyError(
                f"{path}.width: expected auto, flex, or a positive integer"
            )
        normalized.append(
            {
                "id": identifier,
                "text": _bounded_safe_text(
                    string_member("text"), MAX_STATUS_TEXT_BYTES
                ),
                "align": align,
                "width": width,
                "state": state,
                "detail": _bounded_safe_text(
                    string_member("detail"), MAX_STATUS_TEXT_BYTES
                ),
            }
        )
    return normalized


def _parse_fields(value: Sequence[object]) -> list[StatusField]:
    output: list[StatusField] = []
    for item in value:
        assert isinstance(item, Mapping)
        raw_width = item["width"]
        if type(raw_width) is int:
            width_policy = StatusFieldWidth.FIXED
            width = raw_width
        else:
            width_policy = StatusFieldWidth(str(raw_width))
            width = 0
        output.append(
            StatusField(
                id=str(item["id"]),
                text=str(item["text"]),
                align=str(item["align"]),
                width_policy=width_policy,
                width=width,
                state=PresentationState(str(item["state"])),
                detail=str(item["detail"]),
            )
        )
    return output


def _field_text(field: StatusField) -> str:
    if field.state is PresentationState.NORMAL:
        return field.text
    if field.state is PresentationState.EMPTY:
        return EMPTY_PLACEHOLDER
    if field.state is PresentationState.LOADING:
        return LOADING_PLACEHOLDER
    if field.state is PresentationState.STALE:
        return STALE_MARKER + (f" {field.text}" if field.text else "")
    if field.state is PresentationState.DEGRADED:
        return (
            DEGRADED_MARKER
            + (f" {field.text}" if field.text else "")
            + (f" {field.detail}" if field.detail else "")
        )
    if field.state is PresentationState.ERROR:
        detail = field.detail or field.text
        return ERROR_MARKER + (f" {detail}" if detail else "")
    if field.state is PresentationState.UNAVAILABLE:
        return UNAVAILABLE_MARKER
    return DENIED_MARKER


def _aligned(value: str, width: int, alignment: str) -> str:
    value = ellipsize(value, width, EllipsisPlacement.END)
    gap = max(0, width - display_width(value))
    if alignment == "right":
        return " " * gap + value
    if alignment == "center":
        left = gap // 2
        return " " * left + value + " " * (gap - left)
    return value + " " * gap


class StatusBar(Widget):
    """One-row, non-focusable contextual status field surface."""

    def __init__(self, config: WidgetConfig) -> None:
        super().__init__(_status_config(config))
        self._fields = Property(
            self.properties,
            "fields",
            PropertyDeclaration(
                list,
                [],
                normalize=_normalize_fields,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._specs: list[StatusField] = []
        self._tree_service: WidgetTree | None = None
        self._bindings: BindingEngine | None = None
        self._providers: ProviderManager | None = None
        self._commands: CommandRegistry | None = None
        self._command_handlers: list[int] = []
        self._animated_loading = Property(
            self.properties,
            "animated_loading",
            PropertyDeclaration(
                bool,
                False,
                invalidation=InvalidationClass.PAINT,
                config_eligible=True,
            ),
        )
        self._spinner = Property(
            self.properties,
            "spinner",
            PropertyDeclaration(
                str,
                DEFAULT_SPINNER_NAME,
                normalize=self._normalize_spinner,
                invalidation=InvalidationClass.PAINT,
                config_eligible=True,
            ),
        )
        self._suspended = False
        self._loading_phase = 0
        self._loading_scheduler: Scheduler | None = None
        self._loading_timer = 0
        self._fields.add_observer(self._fields_changed)
        self._animated_loading.add_observer(self._sync_loading_timer)

    def _fields_changed(self, _old: list[Any], value: list[Any]) -> None:
        self._specs = _parse_fields(value)
        self._update_loading_timer()

    @property
    def fields_property(self) -> Property[list[Any]]:
        return self._fields

    @property
    def fields(self) -> list[Any]:
        return deepcopy(self._fields.get())

    @property
    def field_specs(self) -> tuple[StatusField, ...]:
        return tuple(self._specs)

    def set_fields(self, value: list[Any]) -> bool:
        return self._fields.set(value)

    def set_field_text(self, identifier: str, value: str) -> bool:
        if not isinstance(identifier, str):
            raise _status_argument(
                "status field ID and text must be strings",
                "identifier",
                f"{_SOURCE}.StatusBar.set_field_text",
            )
        if not isinstance(value, str):
            raise _status_argument(
                "status field ID and text must be strings",
                "value",
                f"{_SOURCE}.StatusBar.set_field_text",
            )
        fields = self.fields
        for field in fields:
            assert isinstance(field, dict)
            if field["id"] == identifier:
                field["text"] = value
                return self._fields.set(fields)
        return False

    def set_field_presentation(
        self, identifier: str, state: PresentationState, detail: str = ""
    ) -> bool:
        if not isinstance(identifier, str):
            raise _status_argument(
                "status field ID and detail must be strings",
                "identifier",
                f"{_SOURCE}.StatusBar.set_field_presentation",
            )
        if not isinstance(detail, str):
            raise _status_argument(
                "status field ID and detail must be strings",
                "detail",
                f"{_SOURCE}.StatusBar.set_field_presentation",
            )
        if not isinstance(state, PresentationState):
            raise _status_argument(
                "status field state must be a PresentationState",
                "state",
                f"{_SOURCE}.StatusBar.set_field_presentation",
            )
        fields = self.fields
        for field in fields:
            assert isinstance(field, dict)
            if field["id"] == identifier:
                field["state"] = state.value
                field["detail"] = detail
                return self._fields.set(fields)
        return False

    @property
    def animated_loading(self) -> bool:
        return self._animated_loading.get()

    def set_animated_loading(self, value: bool) -> bool:
        return self._animated_loading.set(value)

    @property
    def spinner(self) -> str:
        return self._spinner.get()

    def set_spinner(self, value: str) -> bool:
        return self._spinner.set(value)

    @property
    def loading_phase(self) -> int:
        return self._loading_phase

    @property
    def loading_armed(self) -> bool:
        return self._loading_timer != 0

    def _normalize_spinner(self, value: str) -> str:
        if not isinstance(value, str) or not value:
            raise PropertyError("status-bar.spinner: expected a spinner name")
        if default_spinner_registry().lookup(value) is None:
            raise PropertyError(
                f"status-bar.spinner: no registered spinner named {value!r}"
            )
        return value

    def _field_frame(self, field: StatusField) -> str | None:
        """The spinner frame for one LOADING field (OBS-023), rendered
        before the field text; None keeps the static placeholder."""
        if (
            not self._animated_loading.get()
            or field.state is not PresentationState.LOADING
        ):
            return None
        registry = default_spinner_registry()
        spec = registry.lookup(self._spinner.get())
        if spec is None:
            return None
        scheduler = self.tree.scheduler if self.tree is not None else None
        if scheduler is not None and scheduler.reduced_motion:
            return spec.frames[0]
        return registry.frame_at(self._spinner.get(), self._loading_phase)

    def _sync_loading_timer(self, _old: bool, _new: bool) -> None:
        self._loading_phase = 0
        self._update_loading_timer()

    def _update_loading_timer(self) -> None:
        scheduler = self.tree.scheduler if self.tree is not None else None
        wanted = (
            self.mounted
            and not self._suspended
            and self._animated_loading.get()
            and any(
                field.state is PresentationState.LOADING
                for field in self._specs
            )
            and scheduler is not None
            and not scheduler.reduced_motion
            and default_spinner_registry().lookup(self._spinner.get())
            is not None
        )
        if wanted and self._loading_timer == 0:
            assert scheduler is not None
            reference = weakref.ref(self)

            def tick() -> None:
                owner = reference()
                if owner is not None:
                    owner._loading_tick()

            self._loading_scheduler = scheduler
            self._loading_timer = scheduler.call_every(
                SPINNER_TICK_MS, tick, self.widget_scope
            )
        elif not wanted:
            self._cancel_loading_timer()

    def _cancel_loading_timer(self) -> None:
        scheduler, self._loading_scheduler = self._loading_scheduler, None
        timer, self._loading_timer = self._loading_timer, 0
        if timer and scheduler is not None:
            scheduler.cancel(timer)

    def _loading_tick(self) -> None:
        scheduler = self.tree.scheduler if self.tree is not None else None
        if not self.mounted or scheduler is None:
            return
        registry = default_spinner_registry()
        spec = registry.lookup(self._spinner.get())
        if scheduler.reduced_motion or spec is None:
            # Self-heal: stop ticking and repaint the static markers.
            self._update_loading_timer()
            self.mark_content_paint_invalidated()
            return
        cycle = len(spec.frames) * spec.interval_frames
        self._loading_phase = (self._loading_phase + 1) % cycle
        self.mark_content_paint_invalidated()

    def resolved_widths(self, available: int) -> tuple[int, ...]:
        if type(available) is not int:
            raise _status_argument(
                "status width must be an integer",
                "available",
                f"{_SOURCE}.StatusBar.resolved_widths",
            )
        widths = [0] * len(self._specs)
        if available <= 0 or not self._specs:
            return tuple(widths)
        budget = max(0, available - len(self._specs) + 1)
        flex: list[int] = []
        for index, field in enumerate(self._specs):
            if field.width_policy is StatusFieldWidth.FIXED:
                widths[index] = field.width
            elif field.width_policy is StatusFieldWidth.FLEX:
                widths[index] = 1
                flex.append(index)
            else:
                widths[index] = max(
                    1, min(MAX_STATUS_FIELD_WIDTH, display_width(_field_text(field)))
                )
        used = sum(widths)
        if used < budget and flex:
            remaining = budget - used
            share, extra = divmod(remaining, len(flex))
            for index in flex:
                widths[index] += share + (1 if extra > 0 else 0)
                extra = max(0, extra - 1)
        elif used > budget:
            deficit = used - budget
            for kind in (
                StatusFieldWidth.FLEX,
                StatusFieldWidth.AUTO,
                StatusFieldWidth.FIXED,
            ):
                for index in range(len(widths) - 1, -1, -1):
                    if deficit <= 0:
                        break
                    if self._specs[index].width_policy is not kind:
                        continue
                    taken = min(widths[index], deficit)
                    widths[index] -= taken
                    deficit -= taken
        return tuple(widths)

    @property
    def style_parts(self) -> Sequence[str]:
        return (
            "field",
            "field-empty",
            "field-loading",
            "field-stale",
            "field-degraded",
            "field-error",
            "field-unavailable",
            "field-permission-denied",
            "separator",
        )

    def on_measure(self, _context: LayoutContext, available: Size) -> Size:
        if available.height <= 0 or not self._specs:
            return Size()
        widths = self.resolved_widths(available.width)
        return Size(min(available.width, sum(widths) + len(widths) - 1), 1)

    def on_paint(self, painter: Painter) -> None:
        content = self.content_rect
        if content.empty or not self._specs:
            return
        painter.fill(
            Rect(content.origin, Size(content.size.width, 1)), self.resolved_style()
        )
        widths = self.resolved_widths(content.size.width)
        x = content.origin.x
        for index, field in enumerate(self._specs):
            if widths[index] <= 0 or x >= content.right:
                continue
            width = min(widths[index], content.right - x)
            part = (
                "field"
                if field.state is PresentationState.NORMAL
                else f"field-{field.state.value}"
            )
            frame = self._field_frame(field)
            text = _field_text(field)
            if frame is not None:
                # OBS-023: the spinner frame precedes the field text; the
                # static widths above stay animation-free by design.
                text = f"{frame} {field.text or LOADING_PLACEHOLDER}"
            painter.write_text(
                Point(x, content.origin.y),
                _aligned(text, width, field.align),
                self.resolved_part_style(part),
            )
            x += width
            if index + 1 < len(self._specs) and x < content.right:
                painter.write_text(
                    Point(x, content.origin.y),
                    " ",
                    self.resolved_part_style("separator"),
                )
                x += 1

    def refresh_bound_providers(self) -> CommandResult:
        if self._bindings is None or self._providers is None:
            return CommandResult.failed("status bar has no binding/provider services")
        ids = self._bindings.provider_ids_bound_to_widget(self.identifier)
        accepted = skipped = failed = 0
        results: list[dict[str, str]] = []
        for provider_id in ids:
            try:
                result = self._providers.request_refresh(provider_id)
                status = result.status
                message = result.message
            except Exception as error:
                status = ProviderRefreshStatus.FAILED
                message = str(error)
            if status is ProviderRefreshStatus.ACCEPTED:
                accepted += 1
            elif status is ProviderRefreshStatus.SKIPPED:
                skipped += 1
            else:
                failed += 1
            results.append(
                {"id": provider_id, "status": status.value, "message": message}
            )
        if not ids:
            skipped = 1
        value = {
            "accepted": accepted,
            "skipped": skipped,
            "failed": failed,
            "providers": results,
        }
        return (
            CommandResult.completed(value)
            if failed == 0
            else CommandResult.failed("one or more status providers failed to refresh")
        )

    def _register_commands(self) -> None:
        if self._commands is None:
            return
        if not self._commands.is_registered("status.refresh"):
            self._commands.register_command("status.refresh", "Refresh status")
        selected = weakref.ref(self)

        def refresh(_context: CommandContext) -> CommandResult:
            owner = selected()
            return (
                CommandResult.failed("status bar was destroyed")
                if owner is None
                else owner.refresh_bound_providers()
            )

        self._command_handlers.append(
            self._commands.add_handler(
                "status.refresh",
                HandlerTier.WIDGET_LOCAL,
                self.identifier,
                None,
                refresh,
            )
        )

    def on_mount(self) -> None:
        owner = self.tree
        if owner is None:
            return
        self._tree_service = owner
        self._bindings = owner.binding_engine
        self._providers = owner.provider_manager
        self._commands = owner.command_registry
        self._register_commands()
        self._update_loading_timer()

    def on_suspend(self) -> None:
        self._suspended = True
        self._update_loading_timer()

    def on_resume(self) -> None:
        self._suspended = False
        self._update_loading_timer()

    def on_reduced_motion_changed(self, enabled: bool) -> None:
        del enabled
        self._update_loading_timer()

    def _detach_runtime_services(self) -> None:
        commands, self._commands = self._commands, None
        handlers = tuple(self._command_handlers)
        self._command_handlers.clear()
        self._providers = None
        self._bindings = None
        self._tree_service = None
        errors: list[BaseException] = []
        if commands is not None:
            for handler in handlers:
                try:
                    commands.remove_handler(handler)
                except BaseException as error:
                    errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("status bar runtime detach failed", errors)

    def on_unmount(self) -> None:
        self._detach_runtime_services()
        self._cancel_loading_timer()

    def on_dispose(self) -> None:
        errors: list[BaseException] = []
        try:
            self._detach_runtime_services()
        except BaseException as error:
            errors.append(error)
        try:
            self._cancel_loading_timer()
        except BaseException as error:
            errors.append(error)
        try:
            super().on_dispose()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("status bar disposal failed", errors)

    def inspect(self) -> dict[str, Any]:
        output = super().inspect()
        fields = [
            {
                "id": field.id,
                "text": field.text,
                "display": _field_text(field),
                "align": field.align,
                "width_policy": field.width_policy.value,
                "width": field.width,
                "presentation_state": field.state.value,
                "detail": field.detail,
            }
            for field in self._specs
        ]
        output["status_bar"] = {"field_count": len(fields), "fields": fields}
        accessibility_fields = deepcopy(fields)
        for record, field in zip(accessibility_fields, self._specs):
            semantic = _STATUS_FIELD_SEMANTIC_STATES.get(field.state)
            if semantic is not None:
                record[semantic] = True
            if field.state is PresentationState.LOADING:
                # OBS-023: announce "loading" plus the field text —
                # never the frame glyph; "display" stays the static text.
                record["announced"] = "loading" + (
                    f" {field.text}" if field.text else ""
                )
        output["accessibility"] = {
            "role": "status",
            "fields": accessibility_fields,
        }
        return output


_DEFAULT_SEVERITY_STYLES = {
    "info": "notification-info",
    "success": "notification-success",
    "warning": "notification-warning",
    "error": "notification-error",
    "critical": "notification-critical",
}

# Semantic projection of status-bar field presentation states
# (AVUI-A11Y-007): a field in an error state is exposed as invalid, a field
# still loading as busy, so the states never rely on color alone.
_STATUS_FIELD_SEMANTIC_STATES = {
    PresentationState.ERROR: "error",
    PresentationState.LOADING: "busy",
}


def _center_config(config: WidgetConfig) -> WidgetConfig:
    if not isinstance(config, WidgetConfig):
        raise _status_argument(
            "NotificationCenter requires a WidgetConfig",
            "config",
            f"{_SOURCE}._center_config",
        )
    return replace(
        config,
        type_name=(
            "NotificationCenter" if config.type_name == "Widget" else config.type_name
        ),
        style_role=config.style_role or "notification-center",
        focusable=False,
        activation_command="",
    )


def _normalize_max_visible(value: int) -> int:
    if not 1 <= value <= MAX_NOTIFICATIONS_VISIBLE:
        raise PropertyError(
            "notification-center.max_visible: expected a value in [1, 32]"
        )
    return value


def _normalize_duration(value: float) -> float:
    if (
        not math.isfinite(value)
        or not 0.0 <= value <= MAX_NOTIFICATION_DURATION_SECONDS
    ):
        raise PropertyError(
            "notification-center.duration: expected finite seconds in [0, 3600]"
        )
    return value


def _normalize_severity_styles(value: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise PropertyError("notification-center.severity_styles: expected an object")
    output = dict(_DEFAULT_SEVERITY_STYLES)
    for severity, raw_tag in value.items():
        try:
            NotificationSeverity(severity)
        except ValueError as error:
            raise PropertyError(
                f"notification-center.severity_styles: unknown severity {severity!r}"
            ) from error
        if not isinstance(raw_tag, str) or not raw_tag:
            raise PropertyError(
                f"notification-center.severity_styles.{severity}: "
                "expected a non-empty style tag"
            )
        try:
            output[severity] = Tag.parse(raw_tag).text
        except Exception as error:
            raise PropertyError(
                f"notification-center.severity_styles.{severity}: {error}"
            ) from error
    return output


def _normalize_position(value: str) -> str:
    if value not in {"top-left", "top-right", "bottom-left", "bottom-right"}:
        raise PropertyError(
            "notification-center.position: expected top-left, top-right, "
            "bottom-left, or bottom-right"
        )
    return value


def _normalize_muted(value: list[Any]) -> list[Any]:
    if not isinstance(value, list):
        raise PropertyError("notification-center.muted_severities: expected an array")
    output: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise PropertyError(
                "notification-center.muted_severities: unknown severity"
            )
        try:
            NotificationSeverity(item)
        except ValueError as error:
            raise PropertyError(
                "notification-center.muted_severities: unknown severity"
            ) from error
        if item not in output:
            output.append(item)
    return output


def _severity_marker(severity: NotificationSeverity) -> str:
    return {
        NotificationSeverity.INFO: "i",
        NotificationSeverity.SUCCESS: "+",
        NotificationSeverity.WARNING: "!",
        NotificationSeverity.ERROR: "x",
        NotificationSeverity.CRITICAL: "!!",
    }[severity]


@dataclass(slots=True)
class _NotificationRecord:
    id: str
    message: str
    severity: NotificationSeverity
    assertive: bool
    posted_ms: int
    ended_ms: int | None = None
    status: str = ""
    reason: str = ""
    title: str = ""
    duration_ms: int | None = None


@dataclass(slots=True)
class _ActiveNotification:
    record: _NotificationRecord
    timer: int = 0


class _NotificationCard(Widget):
    def __init__(
        self,
        owner: NotificationCenter,
        identifier: str,
        notification_id: str,
        message: str,
        severity: NotificationSeverity,
        assertive: bool,
        severity_style: str,
        actionable: bool,
        title: str = "",
    ) -> None:
        super().__init__(
            WidgetConfig(
                identifier,
                type_name="Notification",
                style_role="notification",
                tags=(TagAssignment(Tag.parse(severity_style), Provenance.CODE),),
            )
        )
        self._owner = weakref.ref(owner)
        self.notification_id = notification_id
        self.message = message
        self.severity = severity
        self.assertive = assertive
        self.actionable = actionable
        self.title = title
        self._router: EventRouter | None = None
        self._handler = 0

    def _text_prefix(self) -> str:
        marker = f"{_severity_marker(self.severity)} " if self.notification_id else ""
        title = f"{self.title}: " if self.title else ""
        return marker + title

    @property
    def preferred_width(self) -> int:
        return int(text_width(self._text_prefix() + self.message))

    @property
    def style_parts(self) -> Sequence[str]:
        return ("marker", "message")

    def on_measure(self, _context: LayoutContext, available: Size) -> Size:
        return Size(
            min(available.width, self.preferred_width),
            1 if available.height > 0 else 0,
        )

    def on_paint(self, painter: Painter) -> None:
        content = self.content_rect
        if content.empty:
            return
        painter.fill(content, self.resolved_style())
        prefix = self._text_prefix()
        if prefix:
            painter.write_text(
                content.origin, prefix, self.resolved_part_style("marker")
            )
        prefix_width = display_width(prefix)
        painter.write_text(
            Point(content.origin.x + prefix_width, content.origin.y),
            ellipsize(
                self.message,
                max(0, content.size.width - prefix_width),
                EllipsisPlacement.END,
            ),
            self.resolved_part_style("message"),
        )

    def on_mount(self) -> None:
        self._router = None if self.tree is None else self.tree.router
        if self._router is None or not self.actionable:
            return
        selected = weakref.ref(self)

        def released(context: EventContext) -> None:
            card = selected()
            payload = context.event.payload
            if (
                card is None
                or not isinstance(payload, Mapping)
                or payload.get("button") != "left"
            ):
                return
            owner = card._owner()
            if owner is not None:
                owner.acknowledge(card.notification_id, "pointer")
                context.mark_handled()

        self._handler = self._router.add_handler(self, "input.mouse.released", released)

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
            raise BaseExceptionGroup("notification card disposal failed", errors)

    def inspect(self) -> dict[str, Any]:
        output = super().inspect()
        output["notification"] = {
            "id": self.notification_id or None,
            "message": self.message,
            "severity": self.severity.value,
            "title": self.title or None,
            "actionable": self.actionable,
        }
        output["accessibility"] = {
            "role": "alert" if self.assertive else "status",
            "live": "assertive" if self.assertive else "polite",
            "message": self.message,
        }
        return output


class _NotificationLayer(Widget):
    def __init__(self, owner: NotificationCenter, identifier: str) -> None:
        super().__init__(
            WidgetConfig(
                identifier,
                type_name="NotificationLayer",
                style_role="notification-layer",
            )
        )
        self._owner = weakref.ref(owner)
        self.set_pointer_policy(PointerPolicy.CHILDREN_ONLY)

    def on_measure(self, _context: LayoutContext, available: Size) -> Size:
        return available

    def on_arrange(self, context: LayoutContext, content: Rect) -> None:
        owner = self._owner()
        if owner is not None:
            owner._arrange_layer(context, content)

    def inspect(self) -> dict[str, Any]:
        output = super().inspect()
        output["notification_layer"] = {
            "pointer_policy": "children-only",
            "modal": False,
            "focus_scope": False,
        }
        return output


class NotificationCenter(Widget):
    """Bounded, noninterfering timed notification overlay and history."""

    def __init__(self, config: WidgetConfig) -> None:
        super().__init__(_center_config(config))
        host = self.properties
        self._max_visible = Property(
            host,
            "max_visible",
            PropertyDeclaration(
                int,
                3,
                normalize=_normalize_max_visible,
                invalidation=InvalidationClass.ARRANGE,
                serializable=True,
                config_eligible=True,
            ),
        )
        self._duration = Property(
            host,
            "duration",
            PropertyDeclaration(
                float,
                5.0,
                normalize=_normalize_duration,
                invalidation=InvalidationClass.SEMANTICS,
                serializable=True,
                config_eligible=True,
            ),
        )
        self._severity_styles = Property(
            host,
            "severity_styles",
            PropertyDeclaration(
                dict,
                dict(_DEFAULT_SEVERITY_STYLES),
                normalize=_normalize_severity_styles,
                invalidation=InvalidationClass.STYLE,
                serializable=True,
                config_eligible=True,
            ),
        )
        self._position = Property(
            host,
            "position",
            PropertyDeclaration(
                str,
                "top-right",
                normalize=_normalize_position,
                invalidation=InvalidationClass.ARRANGE,
                serializable=True,
                config_eligible=True,
            ),
        )
        self._muted_severities = Property(
            host,
            "muted_severities",
            PropertyDeclaration(
                list,
                [],
                normalize=_normalize_muted,
                invalidation=InvalidationClass.SEMANTICS,
                serializable=True,
                config_eligible=True,
            ),
        )
        self._active: list[_ActiveNotification] = []
        self._history: list[_NotificationRecord] = []
        self._next_id = 0
        self._overflow_count = 0
        self._history_evicted = 0
        self._muted_count = 0
        self._decision_rejections = 0
        self._delivery_rejections = 0
        self._tree_service: WidgetTree | None = None
        self._scheduler: Scheduler | None = None
        self._commands: CommandRegistry | None = None
        self._command_handlers: list[int] = []
        self._layer: _NotificationLayer | None = None
        self._cards: list[_NotificationCard] = []
        self._rebuild_pending = False
        self._history_present_pending = False
        self._history_open = False

        self.set_visibility(Visibility.HIDDEN)
        self.declare_persistence_field(
            PersistenceField(
                "max_visible",
                "integer",
                3,
                Sensitivity.PUBLIC,
                "state-version-1 notification display policy",
            )
        )
        self.declare_persistence_field(
            PersistenceField(
                "duration",
                "number",
                5.0,
                Sensitivity.PUBLIC,
                "state-version-1 notification display policy",
            )
        )
        self.declare_persistence_field(
            PersistenceField(
                "severity_styles",
                "object",
                dict(_DEFAULT_SEVERITY_STYLES),
                Sensitivity.PUBLIC,
                "state-version-1 notification display policy",
            )
        )
        self.declare_persistence_field(
            PersistenceField(
                "position",
                "string",
                "top-right",
                Sensitivity.PUBLIC,
                "state-version-1 notification display policy",
            )
        )
        self.declare_persistence_field(
            PersistenceField(
                "muted_severities",
                "array",
                [],
                Sensitivity.PUBLIC,
                "state-version-1 notification display policy",
            )
        )
        self._max_visible.add_observer(lambda _old, _new: self._capacity_changed())
        self._duration.add_observer(lambda _old, _new: self._reschedule_expiry())
        self._severity_styles.add_observer(self._visual_policy_changed)
        self._position.add_observer(self._visual_policy_changed)
        self._muted_severities.add_observer(lambda _old, _new: self._muting_changed())

    @property
    def max_visible_property(self) -> Property[int]:
        return self._max_visible

    @property
    def duration_property(self) -> Property[float]:
        return self._duration

    @property
    def severity_styles_property(self) -> Property[dict[str, Any]]:
        return self._severity_styles

    @property
    def position_property(self) -> Property[str]:
        return self._position

    @property
    def muted_severities_property(self) -> Property[list[Any]]:
        return self._muted_severities

    @property
    def max_visible(self) -> int:
        return self._max_visible.get()

    def set_max_visible(self, value: int) -> bool:
        return self._max_visible.set(value)

    @property
    def duration(self) -> float:
        return self._duration.get()

    def set_duration(self, value: int | float) -> bool:
        if type(value) not in {int, float} or type(value) is bool:
            raise _status_argument(
                "notification duration must be a number",
                "value",
                f"{_SOURCE}.NotificationCenter.set_duration",
            )
        return self._duration.set(float(value))

    @property
    def severity_styles(self) -> dict[str, Any]:
        return deepcopy(self._severity_styles.get())

    def set_severity_styles(self, value: dict[str, Any]) -> bool:
        return self._severity_styles.set(value)

    @property
    def position(self) -> str:
        return self._position.get()

    def set_position(self, value: str) -> bool:
        return self._position.set(value)

    @property
    def muted_severities(self) -> list[Any]:
        return deepcopy(self._muted_severities.get())

    def set_muted_severities(self, value: list[Any]) -> bool:
        return self._muted_severities.set(value)

    @property
    def active_count(self) -> int:
        return len(self._active)

    @property
    def overflow_count(self) -> int:
        return self._overflow_count

    @property
    def history_count(self) -> int:
        return len(self._history)

    @property
    def overlay_root_id(self) -> str:
        return f"{self.identifier}/__notification_overlay"

    @property
    def history_dialog_id(self) -> str:
        return f"{self.identifier}/__notification_history"

    @property
    def active_ids(self) -> tuple[str, ...]:
        return tuple(entry.record.id for entry in self._active)

    @property
    def history(self) -> list[dict[str, Any]]:
        return [self._record_json(record) for record in self._history]

    def _muted(self, severity: NotificationSeverity) -> bool:
        return severity.value in self._muted_severities.get()

    def _severity_style(self, severity: NotificationSeverity) -> str:
        value = self._severity_styles.get()[severity.value]
        assert isinstance(value, str)
        return value

    def _append_history(self, record: _NotificationRecord) -> None:
        if len(self._history) == MAX_NOTIFICATION_HISTORY:
            del self._history[0]
            self._history_evicted += 1
        self._history.append(record)
        self._update_history_dialog()

    def _update_history(
        self, identifier: str, status: str, reason: str, ended_ms: int
    ) -> None:
        for record in self._history:
            if record.id == identifier:
                record.status = status
                record.reason = reason
                record.ended_ms = ended_ms
                break
        self._update_history_dialog()

    def _update_history_dialog(self) -> None:
        if not self._history_open or self._tree_service is None:
            return
        dialog = self._tree_service.find(self.history_dialog_id)
        if isinstance(dialog, Dialog):
            dialog.set_body(self.history_text())

    def _emit_posted(
        self, record: _NotificationRecord, status: NotificationPostStatus
    ) -> None:
        self.emit_event(
            "notification.posted",
            {
                "id": record.id,
                "severity": record.severity.value,
                "message": record.message,
                "assertive": record.assertive,
                "disposition": status.value,
            },
        )

    def _emit_ended(self, record: _NotificationRecord, event: str, reason: str) -> None:
        self.emit_event(
            event,
            {"id": record.id, "severity": record.severity.value, "reason": reason},
        )

    def _schedule_expiry(self, entry: _ActiveNotification) -> None:
        self._cancel_expiry(entry)
        if entry.record.duration_ms is not None:
            if entry.record.duration_ms <= 0 or self._scheduler is None:
                return
            delay = max(1, int(entry.record.duration_ms))
        else:
            if self.duration <= 0.0 or self._scheduler is None:
                return
            delay = max(1, int(self.duration * 1000.0))
        identifier = entry.record.id
        selected = weakref.ref(self)

        def expired() -> None:
            owner = selected()
            if owner is not None:
                owner._expire(identifier)

        entry.timer = self._scheduler.call_later(delay, expired, self.widget_scope)

    def _cancel_expiry(self, entry: _ActiveNotification) -> None:
        if entry.timer and self._scheduler is not None:
            self._scheduler.cancel(entry.timer)
        entry.timer = 0

    def _cancel_all_expiry(self) -> None:
        for entry in self._active:
            self._cancel_expiry(entry)

    def post(self, request: NotificationRequest) -> NotificationPostResult:
        if not isinstance(request, NotificationRequest):
            raise _status_argument(
                "notification post requires a NotificationRequest",
                "request",
                f"{_SOURCE}.NotificationCenter.post",
            )
        needs_timer = (
            request.duration_ms is not None and request.duration_ms > 0
        ) or (request.duration_ms is None and self.duration > 0.0)
        if (
            not self.mounted
            or self._tree_service is None
            or (needs_timer and self._scheduler is None)
        ):
            self._delivery_rejections += 1
            return NotificationPostResult(
                NotificationPostStatus.UNAVAILABLE,
                message="notification center is not attached to a timed runtime",
            )
        message = _bounded_safe_text(request.message, MAX_NOTIFICATION_MESSAGE_BYTES)
        title = _bounded_safe_text(request.title, MAX_NOTIFICATION_TITLE_BYTES)
        if not message:
            self._delivery_rejections += 1
            return NotificationPostResult(
                NotificationPostStatus.UNAVAILABLE,
                message="notification message is empty",
            )
        if request.requires_decision:
            self._decision_rejections += 1
            self._diagnose(
                f"notification-center {self.identifier!r} rejected a "
                "decision-bearing notification; use Dialog"
            )
            return NotificationPostResult(
                NotificationPostStatus.REQUIRES_DIALOG,
                message="decision-bearing notifications require an explicit dialog",
            )
        self._next_id += 1
        record = _NotificationRecord(
            f"n{self._next_id}",
            message,
            request.severity,
            request.assertive,
            self._scheduler.now_ms if self._scheduler is not None else 0,
            title=title,
            duration_ms=request.duration_ms,
        )
        if self._muted(record.severity):
            record.status = "muted"
            record.reason = "policy"
            self._muted_count += 1
            self._append_history(record)
            self._emit_posted(record, NotificationPostStatus.MUTED)
            return NotificationPostResult(
                NotificationPostStatus.MUTED,
                record.id,
                "notification recorded but muted by policy",
            )
        if len(self._active) >= self.max_visible:
            self._overflow_count += 1
            record.status = "overflowed"
            record.reason = "max-visible"
            if not self._schedule_visual_rebuild():
                self._overflow_count -= 1
                self._delivery_rejections += 1
                return NotificationPostResult(
                    NotificationPostStatus.UNAVAILABLE,
                    message="runtime queue rejected notification presentation",
                )
            self._append_history(record)
            self._emit_posted(record, NotificationPostStatus.OVERFLOWED)
            return NotificationPostResult(
                NotificationPostStatus.OVERFLOWED,
                record.id,
                "notification summarized by the overflow indicator",
            )
        record.status = "visible"
        entry = _ActiveNotification(record)
        self._active.append(entry)
        self._schedule_expiry(entry)
        if not self._schedule_visual_rebuild():
            self._cancel_expiry(entry)
            self._active.pop()
            self._delivery_rejections += 1
            return NotificationPostResult(
                NotificationPostStatus.UNAVAILABLE,
                message="runtime queue rejected notification presentation",
            )
        self._append_history(record)
        self._emit_posted(record, NotificationPostStatus.VISIBLE)
        return NotificationPostResult(
            NotificationPostStatus.VISIBLE, record.id, "notification is visible"
        )

    def _expire(self, identifier: str) -> None:
        index = next(
            (
                position
                for position, entry in enumerate(self._active)
                if entry.record.id == identifier
            ),
            None,
        )
        if index is None:
            return
        entry = self._active.pop(index)
        entry.timer = 0
        now = self._scheduler.now_ms if self._scheduler is not None else 0
        self._update_history(entry.record.id, "expired", "duration", now)
        self._emit_ended(entry.record, "notification.expired", "duration")
        self._hide_stale_visuals()
        self._schedule_visual_rebuild()

    def acknowledge(self, identifier: str, reason: str = "acknowledged") -> bool:
        if not isinstance(identifier, str):
            raise _status_argument(
                "notification ID and reason must be strings",
                "identifier",
                f"{_SOURCE}.NotificationCenter.acknowledge",
            )
        if not isinstance(reason, str):
            raise _status_argument(
                "notification ID and reason must be strings",
                "reason",
                f"{_SOURCE}.NotificationCenter.acknowledge",
            )
        index = next(
            (
                position
                for position, entry in enumerate(self._active)
                if entry.record.id == identifier
            ),
            None,
        )
        if index is None:
            return False
        entry = self._active.pop(index)
        self._cancel_expiry(entry)
        now = self._scheduler.now_ms if self._scheduler is not None else 0
        self._update_history(entry.record.id, "acknowledged", reason, now)
        self._emit_ended(entry.record, "notification.acknowledged", reason)
        self._hide_stale_visuals()
        self._schedule_visual_rebuild()
        return True

    def dismiss(self, identifier: str | None = None, reason: str = "dismissed") -> bool:
        if identifier is None:
            if not self._active:
                return False
            identifier = self._active[-1].record.id
        return self.acknowledge(identifier, reason)

    def dismiss_all(self, reason: str = "dismissed") -> int:
        ids = [entry.record.id for entry in self._active]
        dismissed = sum(1 for identifier in ids if self.acknowledge(identifier, reason))
        self._overflow_count = 0
        self._hide_stale_visuals()
        self._schedule_visual_rebuild()
        return dismissed

    def _capacity_changed(self) -> None:
        while len(self._active) > self.max_visible:
            entry = self._active.pop()
            self._cancel_expiry(entry)
            self._overflow_count += 1
            now = self._scheduler.now_ms if self._scheduler is not None else 0
            self._update_history(
                entry.record.id, "overflowed", "max-visible-changed", now
            )
        self._hide_stale_visuals()
        self._schedule_visual_rebuild()

    def _muting_changed(self) -> None:
        retained: list[_ActiveNotification] = []
        for entry in self._active:
            if not self._muted(entry.record.severity):
                retained.append(entry)
                continue
            self._cancel_expiry(entry)
            self._muted_count += 1
            now = self._scheduler.now_ms if self._scheduler is not None else 0
            self._update_history(entry.record.id, "acknowledged", "muted-policy", now)
            self._emit_ended(entry.record, "notification.acknowledged", "muted-policy")
        self._active = retained
        self._hide_stale_visuals()
        self._schedule_visual_rebuild()

    def _reschedule_expiry(self) -> None:
        for entry in self._active:
            self._schedule_expiry(entry)

    def _visual_policy_changed(self, _old: object, _new: object) -> None:
        self._schedule_visual_rebuild()

    def _schedule_visual_rebuild(self) -> bool:
        if self._tree_service is None or self._rebuild_pending:
            return self._tree_service is not None
        self._rebuild_pending = True
        selected = weakref.ref(self)

        def rebuild() -> None:
            owner = selected()
            if owner is not None:
                owner._rebuild_pending = False
                owner._rebuild_visual_now()

        queued = self._tree_service.defer_internal(
            rebuild, f"{self.overlay_root_id}:rebuild"
        )
        if not queued:
            self._rebuild_pending = False
            self._diagnose(
                f"notification-center {self.identifier!r} could not queue "
                "an overlay rebuild"
            )
        return queued

    def _hide_stale_visuals(self) -> None:
        active_ids = set(self.active_ids)
        for card in self._cards:
            if not card.notification_id or card.notification_id not in active_ids:
                card.set_visibility(Visibility.HIDDEN)
        if self._layer is not None and not self._active and not self._overflow_count:
            self._layer.set_visibility(Visibility.HIDDEN)

    def _rebuild_visual_now(self) -> None:
        owner = self._tree_service
        if owner is None or not self.mounted:
            return
        if (
            self._layer is not None
            and owner.find(self.overlay_root_id) is not self._layer
        ):
            self._layer = None
            self._cards.clear()
        if not self._active and not self._overflow_count:
            if self._layer is not None:
                root_id = self.overlay_root_id
                self._layer = None
                self._cards.clear()
                owner._retire_framework_owned(root_id)
            return
        if self._layer is None:
            self._layer = _NotificationLayer(self, self.overlay_root_id)
            owner.mount_owned_overlay_root(self, self._layer)
        old_ids = [card.identifier for card in self._cards]
        self._cards.clear()
        for identifier in old_ids:
            if owner.find(identifier) is not None:
                owner._retire_framework_owned(identifier)
        for entry in self._active:
            record = entry.record
            card = _NotificationCard(
                self,
                f"{self.overlay_root_id}/{record.id}",
                record.id,
                record.message,
                record.severity,
                record.assertive,
                self._severity_style(record.severity),
                True,
                record.title,
            )
            owner.mount(self._layer, card)
            self._cards.append(card)
        if self._overflow_count:
            summary = _NotificationCard(
                self,
                f"{self.overlay_root_id}/overflow",
                "",
                f"+{self._overflow_count} more",
                NotificationSeverity.INFO,
                False,
                self._severity_style(NotificationSeverity.INFO),
                False,
            )
            owner.mount(self._layer, summary)
            self._cards.append(summary)
        self._layer.set_visibility(Visibility.VISIBLE)
        self.mark_invalidated(InvalidationClass.ARRANGE)

    def _arrange_layer(self, context: LayoutContext, viewport: Rect) -> None:
        if not self._cards or viewport.empty:
            for card in self._cards:
                card.measure(Size())
                card.arrange(Rect(viewport.origin, Size()))
            return
        visible_count = min(len(self._cards), viewport.size.height)
        width = max(
            1,
            max(
                (card.preferred_width for card in self._cards[:visible_count]),
                default=1,
            ),
        )
        width = min(viewport.size.width, PREFERRED_NOTIFICATION_WIDTH, width)
        right = "right" in self.position
        bottom = "bottom" in self.position
        x = viewport.right - width if right else viewport.origin.x
        start_y = viewport.bottom - visible_count if bottom else viewport.origin.y
        for index, card in enumerate(self._cards):
            if index >= visible_count:
                card.measure(Size())
                card.arrange(Rect(Point(x, start_y), Size()))
            else:
                card._measure_layout(context, Size(width, 1))
                card._arrange_layout(
                    context, Rect(Point(x, start_y + index), Size(width, 1))
                )

    @staticmethod
    def _record_json(record: _NotificationRecord) -> dict[str, Any]:
        return {
            "id": record.id,
            "message": record.message,
            "severity": record.severity.value,
            "assertive": record.assertive,
            "posted_ms": record.posted_ms,
            "ended_ms": record.ended_ms,
            "status": record.status,
            "reason": record.reason,
            "title": record.title,
        }

    def history_text(self) -> str:
        if not self._history:
            return EMPTY_PLACEHOLDER
        rows = []
        for record in reversed(self._history):
            head = _severity_marker(record.severity)
            body = (
                f"{record.title}: {record.message}" if record.title else record.message
            )
            rows.append(f"{head} {body} [{record.status}]")
        if self._history_evicted:
            rows.append(f"+{self._history_evicted} older")
        return "\n".join(rows)

    def open_history(self) -> bool:
        owner = self._tree_service
        if owner is None or self._history_present_pending:
            return self._history_open or self._history_present_pending
        existing = owner.find(self.history_dialog_id)
        if isinstance(existing, Dialog):
            existing.set_body(self.history_text())
            if existing.is_open:
                self._history_open = True
            else:
                self._history_open = existing.open()
            return self._history_open
        self._history_present_pending = True
        selected = weakref.ref(self)

        def present() -> None:
            center = selected()
            if center is not None:
                center._history_present_pending = False
                center._present_history_now()

        queued = owner.defer_internal(present, f"{self.history_dialog_id}:present")
        if not queued:
            self._history_present_pending = False
            self._diagnose(
                f"notification-center {self.identifier!r} could not queue "
                "its history dialog"
            )
        return queued

    def _present_history_now(self) -> None:
        owner = self._tree_service
        if owner is None or not self.mounted or owner.find(self.history_dialog_id):
            return
        dialog = Dialog(
            WidgetConfig(
                self.history_dialog_id,
                type_name="Dialog",
                style_role="dialog",
            )
        )
        dialog.set_title("Notification history")
        dialog.set_body(self.history_text())
        dialog.set_modal(True)
        dialog.set_dismiss_policy("reject")
        dialog.set_actions([{"label": "Close", "role": "cancel"}])
        selected = weakref.ref(self)

        def closed(_result: DialogCloseResult) -> None:
            center = selected()
            if center is not None:
                center._history_open = False
                center._close_history_host()

        dialog.set_close_callback(closed)
        owner.mount_owned_overlay_root(self, dialog)
        self._history_open = True

    def _close_history_host(self) -> None:
        owner = self._tree_service
        if owner is None:
            return
        host_id = self.history_dialog_id
        selected = weakref.ref(self)

        def remove() -> None:
            center = selected()
            if (
                center is not None
                and center._tree_service is not None
                and center._tree_service.find(host_id) is not None
            ):
                center._tree_service._retire_framework_owned(host_id)

        if not owner.defer_internal(remove, f"{host_id}:close"):
            self._diagnose(
                f"notification-center {self.identifier!r} closed history but "
                "could not queue host removal"
            )

    def _handle_command(self, command: str, context: CommandContext) -> CommandResult:
        if command == "notifications.dismiss":
            raw_id = context.args.get("id")
            identifier = raw_id if isinstance(raw_id, str) else None
            return (
                CommandResult.completed()
                if self.dismiss(identifier, "command")
                else CommandResult.failed("notification is not visible")
            )
        if command == "notifications.dismiss_all":
            return CommandResult.completed({"dismissed": self.dismiss_all("command")})
        if command == "notifications.open_history":
            return (
                CommandResult.completed()
                if self.open_history()
                else CommandResult.failed("notification history could not open")
            )
        return CommandResult.failed("unknown notification command")

    def _register_commands(self) -> None:
        if self._commands is None:
            return
        if not self._commands.is_registered("notifications.dismiss"):
            self._commands.register_command(
                "notifications.dismiss",
                "Dismiss notification",
                (ArgField("id", ArgKind.STRING),),
            )
        for command, title in (
            ("notifications.dismiss_all", "Dismiss all notifications"),
            ("notifications.open_history", "Open notification history"),
        ):
            if not self._commands.is_registered(command):
                self._commands.register_command(command, title)
        selected = weakref.ref(self)
        for command in (
            "notifications.dismiss",
            "notifications.dismiss_all",
            "notifications.open_history",
        ):

            def handler(
                context: CommandContext, command_id: str = command
            ) -> CommandResult:
                center = selected()
                return (
                    CommandResult.failed("notification center was destroyed")
                    if center is None
                    else center._handle_command(command_id, context)
                )

            self._command_handlers.append(
                self._commands.add_handler(
                    command,
                    HandlerTier.WIDGET_LOCAL,
                    self.identifier,
                    None,
                    handler,
                )
            )

    def on_mount(self) -> None:
        owner = self.tree
        if owner is None:
            return
        self._tree_service = owner
        self._scheduler = owner.scheduler
        self._commands = owner.command_registry
        self._register_commands()

    def _detach_runtime_services(self) -> None:
        scheduler, self._scheduler = self._scheduler, None
        timers = tuple(entry.timer for entry in self._active if entry.timer)
        for entry in self._active:
            entry.timer = 0
        commands, self._commands = self._commands, None
        handlers = tuple(self._command_handlers)
        self._command_handlers.clear()
        self._cards.clear()
        self._layer = None
        self._tree_service = None
        self._rebuild_pending = False
        self._history_present_pending = False
        self._history_open = False
        errors: list[BaseException] = []
        if scheduler is not None:
            for timer in timers:
                try:
                    scheduler.cancel(timer)
                except BaseException as error:
                    errors.append(error)
        if commands is not None:
            for handler in handlers:
                try:
                    commands.remove_handler(handler)
                except BaseException as error:
                    errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup(
                "notification center runtime detach failed", errors
            )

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
            raise BaseExceptionGroup("notification center disposal failed", errors)

    def on_measure(self, _context: LayoutContext, _available: Size) -> Size:
        return Size()

    @property
    def style_parts(self) -> Sequence[str]:
        return (
            "notification",
            "info",
            "success",
            "warning",
            "error",
            "critical",
            "overflow",
        )

    def _diagnose(self, message: str) -> None:
        if self._tree_service is not None:
            self._tree_service.diagnose(message)

    def inspect(self) -> dict[str, Any]:
        output = super().inspect()
        notifications = [
            {
                "id": entry.record.id,
                "role": "alert" if entry.record.assertive else "status",
                "live": "assertive" if entry.record.assertive else "polite",
                "severity": entry.record.severity.value,
                "message": entry.record.message,
                "title": entry.record.title or None,
            }
            for entry in self._active
        ]
        output["notification_center"] = {
            "active": len(self._active),
            "max_visible": self.max_visible,
            "duration": self.duration,
            "position": self.position,
            "severity_styles": self.severity_styles,
            "muted_severities": self.muted_severities,
            "overflow": self._overflow_count,
            "history_count": len(self._history),
            "history_evicted": self._history_evicted,
            "muted_count": self._muted_count,
            "decision_rejections": self._decision_rejections,
            "delivery_rejections": self._delivery_rejections,
            "history_open": self._history_open,
            "overlay_mounted": self._layer is not None,
            "focus_stealing": False,
            "layout_resizing": False,
        }
        output["accessibility"] = {
            "role": "region",
            "focusable": False,
            "notifications": notifications,
        }
        return output


__all__ = [
    "MAX_NOTIFICATION_DURATION_SECONDS",
    "MAX_NOTIFICATION_HISTORY",
    "MAX_NOTIFICATION_MESSAGE_BYTES",
    "MAX_NOTIFICATIONS_VISIBLE",
    "MAX_NOTIFICATION_TITLE_BYTES",
    "MAX_STATUS_FIELDS",
    "MAX_STATUS_FIELD_WIDTH",
    "MAX_STATUS_TEXT_BYTES",
    "NotificationCenter",
    "NotificationPostResult",
    "NotificationPostStatus",
    "NotificationRequest",
    "NotificationSeverity",
    "PREFERRED_NOTIFICATION_WIDTH",
    "StatusBar",
    "StatusField",
    "StatusFieldWidth",
]
