"""Native Button baseline widget (AVUI-WID-013/014)."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
from enum import Enum
import json
from threading import Lock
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
from avui.errors import ArgumentError, WidgetError
from avui.events import EventContext, EventRouter
from avui.layout import EllipsisPlacement, LayoutContext
from avui.render import Attr, Painter
from avui.runtime import Event, Lane, Message, PostResult, RuntimeQueue, Scheduler
from avui.style import GlyphSet
from avui.tags import Provenance
from avui.text import graphemes
from avui.widget import (
    ConfirmationRequest,
    InvalidationClass,
    ModalConfirmationService,
    Property,
    PropertyDeclaration,
    PropertyError,
    PropertyTransaction,
    Widget,
    WidgetConfig,
)

from .text import display_width, ellipsize


class ButtonVariant(str, Enum):
    DEFAULT = "default"
    PRIMARY = "primary"
    DANGER = "danger"


BUTTON_CONFIRMATION_DELIVERY_POLL_MS = 50

_SOURCE = "avui.widgets.button"


def _button_argument(message: str, parameter: str, source: str) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
    )


class _ConfirmationMailbox:
    def __init__(self) -> None:
        self._resolution: tuple[bool, bool] | None = None
        self._lock = Lock()

    def publish(self, resolution: bool, valid: bool) -> bool:
        with self._lock:
            if self._resolution is not None:
                return False
            self._resolution = resolution, valid
            return True

    def ready(self) -> bool:
        with self._lock:
            return self._resolution is not None

    def take(self) -> tuple[bool, bool] | None:
        with self._lock:
            resolution = self._resolution
            self._resolution = None
            return resolution


@dataclass(frozen=True, slots=True)
class _MnemonicText:
    text: str
    offset: int | None


@dataclass(frozen=True, slots=True)
class _DeferredActivation:
    command: str
    args: dict[str, Any]
    view_id: str
    scope_id: str
    trace_id: str


def _button_config(config: WidgetConfig) -> WidgetConfig:
    if not isinstance(config, WidgetConfig):
        raise _button_argument(
            "Button requires a WidgetConfig", "config", f"{_SOURCE}._button_config"
        )
    return replace(
        config,
        type_name="Button" if config.type_name == "Widget" else config.type_name,
        style_role=config.style_role or "button",
        focusable=True,
        activation_command="widget.activate",
    )


def _normalize_bound_command(value: str) -> str:
    if value.startswith("command:"):
        value = value[8:]
    if value and (
        (
            not valid_command_id(value)
            and not valid_command_alias_id(value)
        )
        or value == "widget.activate"
    ):
        raise PropertyError(
            "button.command: expected a registered semantic command or "
            "declarative command alias other than widget.activate"
        )
    return value


def _json_object(value: dict[Any, Any]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise PropertyError("button.command_args: expected a JSON object")
    if any(not isinstance(key, str) for key in value):
        raise PropertyError("button.command_args: expected string object keys")
    try:
        encoded = json.dumps(value, allow_nan=False, separators=(",", ":"))
        copied = json.loads(encoded)
    except (TypeError, ValueError) as error:
        raise PropertyError(
            "button.command_args: expected an exact JSON object"
        ) from error
    if not isinstance(copied, dict):
        raise PropertyError("button.command_args: expected a JSON object")
    return copied


class Button(Widget):
    def __init__(self, config: WidgetConfig) -> None:
        super().__init__(_button_config(config))
        host = self.properties
        self._text = Property(
            host,
            "text",
            PropertyDeclaration(
                str,
                "",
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
                normalize=_normalize_bound_command,
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._command_args: Property[dict[Any, Any]] = Property(
            host,
            "command_args",
            PropertyDeclaration(
                dict,
                {},
                normalize=_json_object,
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._variant = Property(
            host,
            "variant",
            PropertyDeclaration(
                str,
                ButtonVariant.DEFAULT.value,
                normalize=self._normalize_variant,
                invalidation=InvalidationClass.STYLE,
                config_eligible=True,
            ),
        )
        self._confirm = Property(
            host,
            "confirm",
            PropertyDeclaration(
                str,
                "",
                invalidation=InvalidationClass.SEMANTICS,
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
        self._busy = Property(
            host,
            "busy",
            PropertyDeclaration(
                bool,
                False,
                invalidation=InvalidationClass.STYLE,
            ),
        )

        self._variant_value = ButtonVariant.DEFAULT
        self._requested_busy = False
        self._runtime_busy = False
        self._confirmation_pending = False
        self._confirmation_generation = 0
        self._confirmation_mailbox: _ConfirmationMailbox | None = None
        self._deferred_activation: _DeferredActivation | None = None
        self._active_command = ""
        self._active_correlation = ""

        self._commands: CommandRegistry | None = None
        self._router: EventRouter | None = None
        self._confirmations: ModalConfirmationService | None = None
        self._runtime_queue: RuntimeQueue | None = None
        self._runtime_scheduler: Scheduler | None = None
        self._confirmation_watchdog = 0
        self._confirmation_counter_lock = Lock()
        self._confirmation_resolution_rejected = 0
        self._confirmation_resolution_recovered = 0
        self._warning_scheduler: Scheduler | None = None
        self._warning_timer = 0
        self._command_handler = 0
        self._command_observer = 0
        self._router_handlers: list[int] = []

        self.declare_interaction_dimension(
            "pressed", ("released", "pressed"), "released"
        )
        self.declare_interaction_dimension("busy", ("idle", "busy"), "idle")
        self.assign_tag("variant:default", Provenance.CODE)
        self._variant.add_observer(self._sync_variant_tag)
        self._disabled.add_observer(
            lambda _old, _new: self._sync_busy_state()
        )
        self._busy.add_observer(self._sync_busy_projection)

    @staticmethod
    def _normalize_variant(value: str) -> str:
        if value not in {variant.value for variant in ButtonVariant}:
            raise PropertyError(
                "button.variant: expected default, primary, or danger"
            )
        return value

    @staticmethod
    def _derive_mnemonic(source: str) -> _MnemonicText:
        output: list[str] = []
        output_length = 0
        offset: int | None = None
        index = 0
        while index < len(source):
            if source[index] != "&":
                output.append(source[index])
                output_length += 1
                index += 1
                continue
            if index + 1 < len(source) and source[index + 1] == "&":
                output.append("&")
                output_length += 1
                index += 2
                continue
            if index + 1 < len(source) and offset is None:
                offset = output_length
                index += 1
                continue
            output.append("&")
            output_length += 1
            index += 1
        return _MnemonicText("".join(output), offset)

    @property
    def text_property(self) -> Property[str]:
        return self._text

    @property
    def command_property(self) -> Property[str]:
        return self._command

    @property
    def command_args_property(self) -> Property[dict[Any, Any]]:
        return self._command_args

    @property
    def variant_property(self) -> Property[str]:
        return self._variant

    @property
    def confirm_property(self) -> Property[str]:
        return self._confirm

    @property
    def disabled_property(self) -> Property[bool]:
        return self._disabled

    @property
    def busy_property(self) -> Property[bool]:
        return self._busy

    @property
    def text(self) -> str:
        return self._text.get()

    def set_text(self, value: str) -> bool:
        return self._text.set(value)

    @property
    def command(self) -> str:
        return self._command.get()

    @property
    def command_args(self) -> dict[str, Any]:
        return _json_object(self._command_args.get())

    def set_command(
        self, command: str, args: Mapping[str, Any] | None = None
    ) -> None:
        if not isinstance(command, str):
            raise _button_argument(
                "button command must be a string",
                "command",
                f"{_SOURCE}.Button.set_command",
            )
        selected = {} if args is None else dict(args)
        normalized_args = _json_object(selected)
        normalized_command = _normalize_bound_command(command)
        with PropertyTransaction(self.properties):
            self._command_args.set(normalized_args)
            self._command.set(normalized_command)

    @property
    def variant(self) -> ButtonVariant:
        return self._variant_value

    def set_variant(self, variant: ButtonVariant) -> bool:
        if not isinstance(variant, ButtonVariant):
            raise _button_argument(
                "button variant must be a ButtonVariant",
                "variant",
                f"{_SOURCE}.Button.set_variant",
            )
        return self._variant.set(variant.value)

    @property
    def confirm(self) -> str:
        return self._confirm.get()

    def set_confirm(self, prompt: str) -> bool:
        return self._confirm.set(prompt)

    def clear_confirm(self) -> bool:
        return self._confirm.set("")

    @property
    def disabled(self) -> bool:
        return self._disabled.get()

    def set_disabled(self, disabled: bool) -> bool:
        return self._disabled.set(disabled)

    @property
    def busy(self) -> bool:
        return self._busy.get()

    def set_busy(self, busy: bool) -> None:
        if type(busy) is not bool:
            raise _button_argument(
                "button busy state must be a boolean",
                "busy",
                f"{_SOURCE}.Button.set_busy",
            )
        self._requested_busy = busy
        self._sync_busy_state()

    @property
    def confirmation_pending(self) -> bool:
        return self._confirmation_pending

    @property
    def active_correlation(self) -> str:
        return self._active_correlation

    @property
    def display_text(self) -> str:
        return self._derive_mnemonic(self.text).text

    @property
    def accessible_name(self) -> str:
        return self.display_text

    @property
    def style_parts(self) -> tuple[str, ...]:
        return ("label", "mnemonic")

    def _sync_variant_tag(self, old: str, new: str) -> None:
        self.unassign_tag(f"variant:{old}", Provenance.CODE)
        self.assign_tag(f"variant:{new}", Provenance.CODE)
        self._variant_value = ButtonVariant(new)

    def _sync_busy_projection(self, _old: bool, busy: bool) -> None:
        self.set_interaction("busy", "busy" if busy else "idle")
        self.set_enablement(
            Enablement.DISABLED
            if self.disabled or busy
            else Enablement.ENABLED
        )

    def _sync_busy_state(self) -> None:
        self._busy.set(
            self._requested_busy
            or self._runtime_busy
            or self._confirmation_pending
        )
        self.set_enablement(
            Enablement.DISABLED
            if self.disabled or self.busy
            else Enablement.ENABLED
        )

    def _activation_reason(self) -> str | None:
        if self.busy:
            return f"button {self.identifier!r} is busy"
        if self.disabled or self.enablement is Enablement.DISABLED:
            return f"button {self.identifier!r} is disabled"
        if self.availability is not Availability.AVAILABLE:
            return (
                f"button {self.identifier!r} is "
                f"{self.availability.value.lower()}"
            )
        if not self.command:
            return f"button {self.identifier!r} has no command"
        if self._commands is None:
            return f"button {self.identifier!r} has no command registry"
        return None

    def _handle_activation(self, context: CommandContext) -> CommandResult:
        reason = self._activation_reason()
        if reason is not None:
            return CommandResult.failed(reason)
        activation = _DeferredActivation(
            self.command,
            self.command_args,
            context.view_id,
            context.scope_id,
            context.trace_id,
        )
        if self.confirm:
            if (
                self._confirmations is None
                or self._runtime_queue is None
                or self._runtime_scheduler is None
            ):
                return CommandResult.failed(
                    f"button {self.identifier!r} requires a modal "
                    "confirmation service and scheduler"
                )
            self._confirmation_pending = True
            self._deferred_activation = activation
            self._sync_busy_state()
            self._confirmation_generation += 1
            generation = self._confirmation_generation
            mailbox = _ConfirmationMailbox()
            self._confirmation_mailbox = mailbox
            owner = weakref.ref(self)
            owner_id = self.identifier
            queue = self._runtime_queue

            def resolved(confirmed: bool) -> None:
                valid_resolution = type(confirmed) is bool
                if not mailbox.publish(
                    confirmed if valid_resolution else False,
                    valid_resolution,
                ):
                    return

                def deliver() -> None:
                    button = owner()
                    if button is not None:
                        button._consume_confirmation_resolution(
                            generation, mailbox, recovered=False
                        )

                posted = queue.post(
                    Message(
                        Lane.INPUT,
                        deliver,
                        coalesce_key=f"button.confirm:{owner_id}",
                    )
                )
                if posted is PostResult.REJECTED:
                    button = owner()
                    if button is not None:
                        with button._confirmation_counter_lock:
                            button._confirmation_resolution_rejected += 1

            try:
                accepted = self._confirmations.request(
                    ConfirmationRequest(
                        self.identifier,
                        self.confirm,
                        activation.command,
                        activation.args,
                    ),
                    resolved,
                )
                if type(accepted) is not bool:
                    raise WidgetError(
                        "modal confirmation request must return a boolean",
                        source=f"{_SOURCE}.Button._handle_activation",
                    )
            except Exception as error:
                self._confirmation_generation += 1
                self._confirmation_pending = False
                self._confirmation_mailbox = None
                self._deferred_activation = None
                self._sync_busy_state()
                return CommandResult.failed(f"modal confirmation failed: {error}")
            if not accepted:
                self._confirmation_generation += 1
                self._confirmation_pending = False
                self._confirmation_mailbox = None
                self._deferred_activation = None
                self._sync_busy_state()
                return CommandResult.failed(
                    "modal confirmation service rejected button "
                    f"{self.identifier!r}"
                )
            self._arm_confirmation_watchdog(generation, mailbox)
            return CommandResult.completed({"confirmation": "pending"})

        result = self._dispatch_bound(activation)
        if result.status in {CommandStatus.COMPLETED, CommandStatus.PENDING}:
            return CommandResult.completed(
                {
                    "command": activation.command,
                    "async": result.status is CommandStatus.PENDING,
                }
            )
        return CommandResult.failed(
            result.error or "button command dispatch failed"
        )

    def _dispatch_bound(self, activation: _DeferredActivation) -> CommandResult:
        assert self._commands is not None
        result = self._commands.invoke(
            activation.command,
            activation.args,
            CommandContext(
                target=self,
                view_id=activation.view_id,
                scope_id=activation.scope_id,
                trace_id=activation.trace_id,
            ),
        )
        if result.status is CommandStatus.PENDING:
            self._active_command = activation.command
            self._active_correlation = result.correlation_id
            self._runtime_busy = True
            self._sync_busy_state()
            self._arm_busy_warning()
        else:
            self._runtime_busy = False
            self._sync_busy_state()

        if result.status in {CommandStatus.COMPLETED, CommandStatus.PENDING}:
            self.emit_event(
                "widget.activated",
                {
                    "command": activation.command,
                    "args": deepcopy(activation.args),
                    "correlation": result.correlation_id,
                },
            )
        elif self.tree is not None:
            self.tree.diagnose(
                f"button {self.identifier!r} failed to dispatch command "
                f"{activation.command!r}: {result.error or 'unavailable'}"
            )
        return result

    def _consume_confirmation_resolution(
        self,
        generation: int,
        mailbox: _ConfirmationMailbox,
        *,
        recovered: bool,
    ) -> None:
        if (
            not self._confirmation_pending
            or generation != self._confirmation_generation
            or self._confirmation_mailbox is not mailbox
        ):
            return
        outcome = mailbox.take()
        if outcome is None:
            return
        resolution, valid = outcome
        if not valid and self.tree is not None:
            self.tree.diagnose(
                "modal confirmation service returned a non-boolean resolution"
            )
        if recovered:
            with self._confirmation_counter_lock:
                self._confirmation_resolution_recovered += 1
        self._resolve_confirmation(resolution)

    def _arm_confirmation_watchdog(
        self, generation: int, mailbox: _ConfirmationMailbox
    ) -> None:
        self._cancel_confirmation_watchdog()
        scheduler = self._runtime_scheduler
        if scheduler is None:
            return
        owner = weakref.ref(self)

        def recover() -> None:
            button = owner()
            if (
                button is not None
                and button._confirmation_pending
                and button._confirmation_generation == generation
                and mailbox.ready()
            ):
                button._consume_confirmation_resolution(
                    generation, mailbox, recovered=True
                )

        self._confirmation_watchdog = scheduler.call_every(
            BUTTON_CONFIRMATION_DELIVERY_POLL_MS,
            recover,
            self.widget_scope,
        )

    def _cancel_confirmation_watchdog(self) -> None:
        if self._confirmation_watchdog and self._runtime_scheduler is not None:
            self._runtime_scheduler.cancel(self._confirmation_watchdog)
        self._confirmation_watchdog = 0

    def _resolve_confirmation(self, confirmed: bool) -> None:
        if not self._confirmation_pending:
            return
        self._cancel_confirmation_watchdog()
        self._confirmation_pending = False
        self._confirmation_mailbox = None
        activation = self._deferred_activation
        self._deferred_activation = None
        if not confirmed or not self.mounted or activation is None:
            self._sync_busy_state()
            return
        self._dispatch_bound(activation)

    def _observe_command_event(self, event: Event) -> None:
        payload = event.payload if isinstance(event.payload, Mapping) else {}
        if (
            not self._active_correlation
            or payload.get("correlation") != self._active_correlation
            or payload.get("command") != self._active_command
            or event.type
            not in {
                "command.completed",
                "command.failed",
                "command.cancelled",
            }
        ):
            return
        self._active_correlation = ""
        self._active_command = ""
        self._runtime_busy = False
        self._cancel_busy_warning()
        self._sync_busy_state()

    def _arm_busy_warning(self) -> None:
        self._cancel_busy_warning()
        owner = self.tree
        if (
            owner is None
            or owner.scheduler is None
            or owner.command_warning_ms <= 0
        ):
            return
        self._warning_scheduler = owner.scheduler
        command = self._active_command
        correlation = self._active_correlation
        button = weakref.ref(self)

        def warn() -> None:
            selected = button()
            if selected is None:
                return
            if (
                selected._active_command != command
                or selected._active_correlation != correlation
                or selected.tree is None
            ):
                return
            selected.tree.diagnose(
                f"button command {command!r} exceeded busy warning threshold "
                f"for widget {selected.identifier!r}"
            )
            selected._warning_timer = 0
            selected._warning_scheduler = None

        self._warning_timer = owner.scheduler.call_later(
            owner.command_warning_ms,
            warn,
            self.widget_scope,
        )

    def _cancel_busy_warning(self) -> None:
        if self._warning_timer and self._warning_scheduler is not None:
            self._warning_scheduler.cancel(self._warning_timer)
        self._warning_timer = 0
        self._warning_scheduler = None

    def on_mount(self) -> None:
        owner = self.tree
        if owner is None:
            return
        self._commands = owner.command_registry
        self._router = owner.router
        self._confirmations = owner.confirmation_service
        self._runtime_queue = owner.queue
        self._runtime_scheduler = owner.scheduler

        button = weakref.ref(self)
        if self._commands is not None:
            if not self._commands.is_registered("widget.activate"):
                self._commands.register_command(
                    "widget.activate", "Activate widget"
                )

            def activate(context: CommandContext) -> CommandResult:
                selected = button()
                return (
                    CommandResult.failed(
                        "button was destroyed before activation"
                    )
                    if selected is None
                    else selected._handle_activation(context)
                )

            self._command_handler = self._commands.add_handler(
                "widget.activate",
                HandlerTier.WIDGET_LOCAL,
                self.identifier,
                None,
                activate,
            )

            def observe(event: Event) -> None:
                selected = button()
                if selected is not None:
                    selected._observe_command_event(event)

            self._command_observer = self._commands.add_observer(observe)

        if self._router is not None:
            def pressed(_context: EventContext) -> None:
                selected = button()
                if selected is not None and selected._activation_reason() is None:
                    selected.set_interaction("pressed", "pressed")

            def released(_context: EventContext) -> None:
                selected = button()
                if selected is not None:
                    selected.set_interaction("pressed", "released")

            self._router_handlers.append(
                self._router.add_handler(
                    self, "input.mouse.pressed", pressed
                )
            )
            self._router_handlers.append(
                self._router.add_handler(
                    self, "input.mouse.released", released
                )
            )
        self._sync_busy_state()

    def _detach_runtime_services(self) -> None:
        had_runtime_state = bool(
            self._warning_timer
            or self._confirmation_watchdog
            or self._confirmation_pending
            or self._router_handlers
            or self._command_handler
            or self._command_observer
            or self._active_command
            or self._active_correlation
            or self._runtime_busy
            or self._commands is not None
            or self._router is not None
            or self._confirmations is not None
            or self._runtime_queue is not None
            or self._runtime_scheduler is not None
        )
        warning_scheduler, self._warning_scheduler = (
            self._warning_scheduler,
            None,
        )
        warning_timer, self._warning_timer = self._warning_timer, 0
        runtime_scheduler, self._runtime_scheduler = (
            self._runtime_scheduler,
            None,
        )
        confirmation_watchdog, self._confirmation_watchdog = (
            self._confirmation_watchdog,
            0,
        )
        confirmations, self._confirmations = self._confirmations, None
        confirmation_pending = self._confirmation_pending
        self._confirmation_pending = False
        self._confirmation_generation += 1
        self._confirmation_mailbox = None
        self._deferred_activation = None
        router, self._router = self._router, None
        router_handlers = tuple(self._router_handlers)
        self._router_handlers.clear()
        commands, self._commands = self._commands, None
        command_handler, self._command_handler = self._command_handler, 0
        command_observer, self._command_observer = self._command_observer, 0
        self._active_command = ""
        self._active_correlation = ""
        self._runtime_busy = False
        self._runtime_queue = None
        errors: list[BaseException] = []
        if warning_scheduler is not None and warning_timer:
            try:
                warning_scheduler.cancel(warning_timer)
            except BaseException as error:
                errors.append(error)
        if runtime_scheduler is not None and confirmation_watchdog:
            try:
                runtime_scheduler.cancel(confirmation_watchdog)
            except BaseException as error:
                errors.append(error)
        if confirmation_pending and confirmations is not None:
            try:
                confirmations.cancel(self.identifier)
            except BaseException as error:
                errors.append(error)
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
        if commands is not None and command_observer:
            try:
                commands.remove_observer(command_observer)
            except BaseException as error:
                errors.append(error)
        if had_runtime_state:
            try:
                self._sync_busy_state()
            except BaseException as error:
                errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("button runtime detach failed", errors)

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
            raise BaseExceptionGroup("button disposal failed", errors)

    def activate(self, trace_id: str = "") -> CommandResult:
        if self._commands is None:
            return CommandResult.failed("button has no mounted command registry")
        return self._commands.invoke(
            "widget.activate",
            None,
            CommandContext(target=self, trace_id=trace_id),
        )

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        del context
        width = display_width(self.display_text) + 2
        if (
            self.busy
            or self.disabled
            or self.availability is not Availability.AVAILABLE
        ):
            width += 2
        return Size(min(width, available.width), 1 if available.height else 0)

    def on_paint(self, painter: Painter) -> None:
        content = self.content_rect
        if content.size.width <= 0 or content.size.height <= 0:
            return
        painter.fill(content, self.resolved_style())
        glyphs = GlyphSet.ascii()
        if self.tree is not None and self.tree.style_engine is not None:
            glyphs = self.tree.style_engine.glyphs()
        marker = ""
        if self.availability is not Availability.AVAILABLE:
            marker = glyphs.unavailable_mark + " "
        elif self.busy:
            marker = glyphs.busy_mark + " "
        elif self.disabled or self.enablement is Enablement.DISABLED:
            marker = glyphs.disabled_mark + " "

        mnemonic = self._derive_mnemonic(self.text)
        full = f"[{marker}{mnemonic.text}]"
        rendered = ellipsize(full, content.size.width, EllipsisPlacement.END)
        painter.write_text(
            content.origin, rendered, self.resolved_part_style("label")
        )
        if mnemonic.offset is None:
            return
        cell = 0
        codepoint = 0
        selected_cluster: str | None = None
        for cluster in graphemes(mnemonic.text):
            if codepoint == mnemonic.offset:
                selected_cluster = cluster
                break
            codepoint += len(cluster)
            cell += display_width(cluster)
        if selected_cluster is None:
            return
        x = content.origin.x + 1 + display_width(marker) + cell
        if x >= content.origin.x + content.size.width - 1:
            return
        style = self.resolved_part_style("mnemonic")
        style = replace(style, attrs=style.attrs | Attr.UNDERLINE)
        painter.write_text(Point(x, content.origin.y), selected_cluster, style)

    def inspect(self) -> dict[str, Any]:
        output = super().inspect()
        with self._confirmation_counter_lock:
            confirmation_resolution_rejected = (
                self._confirmation_resolution_rejected
            )
            confirmation_resolution_recovered = (
                self._confirmation_resolution_recovered
            )
        output["accessibility"] = {
            "role": "button",
            "name": self.accessible_name,
            "enabled": self.enablement is Enablement.ENABLED,
        }
        output["button"] = {
            "text": self.text,
            "command": self.command,
            "command_args": self.command_args,
            "variant": self.variant.value,
            "confirm": self.confirm or None,
            "disabled": self.disabled,
            "busy": self.busy,
            "confirmation_pending": self._confirmation_pending,
            "confirmation_resolution_rejected": confirmation_resolution_rejected,
            "confirmation_resolution_recovered": confirmation_resolution_recovered,
            "active_correlation": self._active_correlation,
        }
        return output
