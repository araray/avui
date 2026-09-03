"""Registry-backed agent approval modal (AVUI-AGT-003/009…012)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from enum import Enum
import json
from typing import Any
import weakref

from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandRegistry,
    CommandResult,
    CommandStatus,
    HandlerTier,
    KeyBinding,
    KeymapLayer,
)
from avui.control import (
    ApprovalRecord,
    ApprovalRegistry,
    ApprovalScope,
    ApprovalState,
    ApprovalVerdict,
)
from avui.core import Visibility
from avui.errors import ArgumentError
from avui.input import make_chord
from avui.runtime import Scheduler
from avui.text import sanitize
from avui.widget import InvalidationClass, WidgetConfig, WidgetError

from .agent_diff_view import AgentDiffView
from .button import Button
from .containers import Flex, Stack
from .dialog import Dialog, DialogCloseResult
from .text_view import TextView

MAX_APPROVAL_PREVIEW_TITLE_BYTES = 4_096
MAX_APPROVAL_PREVIEW_BYTES = 16 * 1024 * 1024
APPROVAL_PRESENTER_RETRY_MS = 50


class ApprovalPreviewKind(str, Enum):
    TEXT = "text"
    UNIFIED_DIFF = "unified-diff"


def _bounded_preview_text(
    value: object, field: str, maximum: int, *, empty: bool = False
) -> str:
    source = "avui.widgets.agent_approval._bounded_preview_text"
    if not isinstance(value, str) or (not empty and not value):
        raise ArgumentError(
            f"approval preview {field} must be bounded text",
            parameter=field,
            source=source,
            context={"maximum": maximum},
        )
    try:
        encoded = value.encode("utf-8")
    except UnicodeError as error:
        raise ArgumentError(
            f"approval preview {field} must be valid Unicode",
            parameter=field,
            source=source,
        ) from error
    if b"\0" in encoded or len(encoded) > maximum:
        raise ArgumentError(
            f"approval preview {field} must be bounded text",
            parameter=field,
            source=source,
            context={"maximum": maximum},
        )
    return value


@dataclass(frozen=True, slots=True)
class ApprovalPreview:
    kind: ApprovalPreviewKind
    title: str
    content: str

    def __post_init__(self) -> None:
        if not isinstance(self.kind, ApprovalPreviewKind):
            raise ArgumentError(
                "approval preview kind must be an ApprovalPreviewKind",
                parameter="kind",
                source="avui.widgets.agent_approval.ApprovalPreview",
            )
        _bounded_preview_text(
            self.title, "title", MAX_APPROVAL_PREVIEW_TITLE_BYTES, empty=True
        )
        _bounded_preview_text(self.content, "content", MAX_APPROVAL_PREVIEW_BYTES)


class ApprovalPreviewService(ABC):
    """Resolve canonical proposal references without granting authority."""

    @abstractmethod
    def resolve(self, canonical_reference: str) -> ApprovalPreview | None:
        raise NotImplementedError


def _internal_config(identifier: str, type_name: str, role: str) -> WidgetConfig:
    return WidgetConfig(identifier, type_name=type_name, style_role=role)


def _approval_config(config: WidgetConfig) -> WidgetConfig:
    if not isinstance(config, WidgetConfig):
        raise ArgumentError(
            "AgentApproval requires a WidgetConfig",
            parameter="config",
            source="avui.widgets.AgentApproval.__init__",
        )
    return replace(
        config,
        type_name=(
            "AgentApproval" if config.type_name in {"", "Widget"} else config.type_name
        ),
        style_role=config.style_role or "agent-approval",
        focusable=False,
        activation_command="",
    )


class AgentApproval(Dialog):
    """Single modal presenter for one authoritative ApprovalRegistry."""

    def __init__(self, config: WidgetConfig) -> None:
        super().__init__(_approval_config(config))
        self.set_auto_open(False)
        self.set_modal(True)
        self.set_dismiss_policy("reject")
        self.set_title("Approval required")
        self.set_actions(
            [
                {
                    "label": "Allow",
                    "command": "approval.allow",
                    "args": {},
                    "role": "default",
                    "variant": "primary",
                },
                {
                    "label": "Deny",
                    "command": "approval.deny",
                    "args": {},
                    "role": "cancel",
                    "variant": "danger",
                },
            ]
        )

        prefix = f"{self.identifier}/__approval"
        content = Stack(
            _internal_config(f"{prefix}/content", "Stack", "approval-content")
        )
        content.set_gap(1)

        self._summary_view = TextView(
            _internal_config(f"{prefix}/summary", "TextView", "approval-summary")
        )
        self._summary_view.set_selectable(True)
        content.add_child(self._summary_view)

        controls = Flex(
            _internal_config(f"{prefix}/controls", "Flex", "approval-controls")
        )
        controls.set_gap(2)
        self._scope_button = Button(
            _internal_config(f"{prefix}/scope", "Button", "approval-scope")
        )
        self._scope_button.set_text("Scope: once")
        self._scope_button.set_command("approval.cycle_scope")
        controls.add_child(self._scope_button)
        self._details_button = Button(
            _internal_config(f"{prefix}/details", "Button", "approval-details")
        )
        self._details_button.set_text("Hide details")
        self._details_button.set_command("approval.toggle_details")
        controls.add_child(self._details_button)
        content.add_child(controls)

        self._preview_view = TextView(
            _internal_config(f"{prefix}/preview", "TextView", "approval-preview")
        )
        self._preview_view.set_selectable(True)
        content.add_child(self._preview_view)
        self._diff_view = AgentDiffView(
            _internal_config(f"{prefix}/diff", "AgentDiffView", "approval-diff")
        )
        self._diff_view.set_visibility(Visibility.COLLAPSED)
        content.add_child(self._diff_view)
        self.set_body_widget(content)

        self._approval_tree: Any = None
        self._approvals: ApprovalRegistry | None = None
        self._previews: ApprovalPreviewService | None = None
        self._approval_commands: CommandRegistry | None = None
        self._approval_router: Any = None
        self._approval_focus: Any = None
        self._approval_scheduler: Scheduler | None = None
        self._transition_observer = 0
        self._approval_handlers: list[int] = []
        self._approval_keybindings: list[int] = []
        self._tick_timer = 0
        self._presenter_claimed = False
        self._details_expanded = True
        self._preview_is_diff = False
        self._selected_scope = ApprovalScope.ONCE
        self._current_approval_id = ""
        self._summary_text = ""
        self._remaining_seconds = 0
        self.set_close_callback(self._closed_while_presented)

    @property
    def current_approval_id(self) -> str:
        return self._current_approval_id

    @property
    def selected_scope(self) -> ApprovalScope:
        return self._selected_scope

    @property
    def details_expanded(self) -> bool:
        return self._details_expanded

    @property
    def remaining_seconds(self) -> int:
        return self._remaining_seconds

    @property
    def summary_text(self) -> str:
        return self._summary_text

    @property
    def preview_text(self) -> str:
        return self._preview_view.export_text

    @property
    def diff_view(self) -> AgentDiffView:
        return self._diff_view

    @property
    def scope_button(self) -> Button:
        return self._scope_button

    @property
    def details_button(self) -> Button:
        return self._details_button

    def _default_accept_command(self) -> str:
        return "approval.allow"

    def _default_cancel_command(self) -> str:
        return "approval.deny"

    def _closed_while_presented(self, _result: DialogCloseResult) -> None:
        approvals = self._approvals
        if approvals is None or not self._current_approval_id:
            return
        record = approvals.find(self._current_approval_id)
        if record is not None and record.state is ApprovalState.PRESENTED:
            try:
                approvals.decide_operator(
                    self._current_approval_id, ApprovalVerdict.DENY
                )
            except BaseException as error:
                self._diagnose_approval(
                    f"approval dismissal failed closed: {type(error).__name__}"
                )

    def _approval_presented(self) -> bool:
        approvals = self._approvals
        if approvals is None or not self._current_approval_id:
            return False
        record = approvals.find(self._current_approval_id)
        return record is not None and record.state is ApprovalState.PRESENTED

    def _available_scopes(self) -> tuple[ApprovalScope, ...]:
        scopes = [ApprovalScope.ONCE, ApprovalScope.SESSION, ApprovalScope.SCOPED]
        if self._approvals is not None and self._approvals.remembered_allowed:
            scopes.append(ApprovalScope.REMEMBERED)
        return tuple(scopes)

    def _register_approval_commands(self) -> None:
        commands = self._approval_commands
        if commands is None:
            return
        if not commands.is_registered("approval.allow"):
            commands.register_command(
                "approval.allow",
                "Allow presented approval",
                (ArgField("scope", ArgKind.STRING),),
            )
        for identifier, title in (
            ("approval.deny", "Deny presented approval"),
            ("approval.cycle_scope", "Cycle approval grant scope"),
            ("approval.toggle_details", "Toggle approval details"),
            ("diff.hunk.next", "Select next diff hunk"),
            ("diff.hunk.previous", "Select previous diff hunk"),
        ):
            if not commands.is_registered(identifier):
                commands.register_command(identifier, title)
        owner = weakref.ref(self)

        def enabled(_context: CommandContext) -> bool:
            selected = owner()
            return selected is not None and selected._approval_presented()

        def disabled(_context: CommandContext) -> str:
            return "no approval is PRESENTED"

        for identifier in (
            "approval.allow",
            "approval.deny",
            "approval.cycle_scope",
            "approval.toggle_details",
            "diff.hunk.next",
            "diff.hunk.previous",
        ):

            def invoke(
                context: CommandContext, command_id: str = identifier
            ) -> CommandResult:
                selected = owner()
                return (
                    CommandResult.failed("agent approval presenter was destroyed")
                    if selected is None
                    else selected._handle_approval_command(command_id, context)
                )

            self._approval_handlers.append(
                commands.add_handler(
                    identifier,
                    HandlerTier.VIEW_SCOPE,
                    self.overlay_root_id,
                    enabled,
                    invoke,
                    disabled,
                )
            )

    def _register_keybindings(self) -> None:
        router = self._approval_router
        if router is None:
            return
        owner = weakref.ref(self)
        for chord, command in (
            (make_chord("Enter"), "approval.allow"),
            (make_chord("Esc"), "approval.deny"),
            (make_chord("S", ("ctrl",)), "approval.cycle_scope"),
            (make_chord("D", ("ctrl",)), "approval.toggle_details"),
            (make_chord("]"), "diff.hunk.next"),
            (make_chord("["), "diff.hunk.previous"),
        ):

            def invoke_binding(context: Any, command_id: str = command) -> bool:
                selected = owner()
                if selected is None or selected._approval_commands is None:
                    return False
                result = selected._approval_commands.invoke(
                    command_id,
                    {},
                    CommandContext(
                        target=context.focused,
                        view_id=context.view_id,
                        scope_id=context.scope_id,
                    ),
                )
                return result.status in {
                    CommandStatus.COMPLETED,
                    CommandStatus.PENDING,
                }

            registration = router.keymap.add_binding_tracked(
                KeyBinding(
                    KeymapLayer.MODAL_SCOPE,
                    chord,
                    scope=self.overlay_root_id,
                    action=invoke_binding,
                    provenance="avui:agent-approval",
                )
            )
            if registration is None:
                self._diagnose_approval(
                    f"agent-approval key binding conflict for {chord.canonical}"
                )
            else:
                self._approval_keybindings.append(registration)

    def _handle_approval_command(
        self, command: str, context: CommandContext
    ) -> CommandResult:
        approvals = self._approvals
        if approvals is None or not self._approval_presented():
            return CommandResult.failed("no approval is PRESENTED")
        if command == "approval.allow":
            scope = self._selected_scope
            if "scope" in context.args:
                try:
                    scope = ApprovalScope(context.args["scope"])
                except (TypeError, ValueError):
                    return CommandResult.failed("approval scope is unknown")
                if (
                    scope is ApprovalScope.REMEMBERED
                    and not approvals.remembered_allowed
                ):
                    return CommandResult.failed(
                        "approval scope is not permitted by the trust stance"
                    )
            approvals.decide_operator(
                self._current_approval_id, ApprovalVerdict.ALLOW, scope
            )
            return CommandResult.completed(
                {"verdict": ApprovalVerdict.ALLOW.value, "scope": scope.value}
            )
        if command == "approval.deny":
            approvals.decide_operator(self._current_approval_id, ApprovalVerdict.DENY)
            return CommandResult.completed({"verdict": ApprovalVerdict.DENY.value})
        if command == "approval.cycle_scope":
            scopes = self._available_scopes()
            try:
                index = (scopes.index(self._selected_scope) + 1) % len(scopes)
            except ValueError:
                index = 0
            self._selected_scope = scopes[index]
            self._scope_button.set_text(f"Scope: {self._selected_scope.value}")
            self.mark_invalidated(InvalidationClass.SEMANTICS)
            return CommandResult.completed({"scope": self._selected_scope.value})
        if command == "approval.toggle_details":
            self._set_details_expanded(not self._details_expanded)
            return CommandResult.completed({"expanded": self._details_expanded})
        if command == "diff.hunk.next":
            if (
                self._details_expanded
                and self._preview_is_diff
                and self._diff_view.next_hunk()
            ):
                return CommandResult.completed()
            return CommandResult.failed("no next preview hunk")
        if command == "diff.hunk.previous":
            if (
                self._details_expanded
                and self._preview_is_diff
                and self._diff_view.previous_hunk()
            ):
                return CommandResult.completed()
            return CommandResult.failed("no previous preview hunk")
        return CommandResult.failed("unknown approval command")

    def _schedule_reconcile(self) -> None:
        tree = self._approval_tree
        if tree is None:
            return
        owner = weakref.ref(self)

        def reconcile() -> None:
            selected = owner()
            if selected is not None:
                selected._reconcile()

        if not tree.defer_internal(reconcile, f"{self.identifier}:approval-reconcile"):
            self._diagnose_approval("agent-approval could not queue reconciliation")

    def _eligible_to_present(self) -> bool:
        focus = self._approval_focus
        active = None if focus is None else focus.active_scope
        return active is not None and not active.modal

    def _reconcile(self) -> None:
        approvals = self._approvals
        if approvals is None or not self._presenter_claimed:
            return
        if self._current_approval_id:
            current = approvals.find(self._current_approval_id)
            if current is None or current.terminal:
                if self.is_open:
                    self.dismiss("" if current is None else current.request.trace_id)
                self._clear_record()
            elif current.state is ApprovalState.PRESENTED:
                self._update_countdown(current)
                if not self.is_open:
                    self.open(current.request.trace_id)
                self._arm_tick(1_000)
                return

        pending = approvals.pending_identifiers
        if not pending:
            self._cancel_tick()
            return
        candidate = approvals.find(pending[0])
        if candidate is None:
            self._schedule_reconcile()
            return
        if candidate.state is ApprovalState.REQUESTED:
            if not self._eligible_to_present():
                self._arm_tick(APPROVAL_PRESENTER_RETRY_MS)
                return
            self._select_record(approvals.present(candidate.request.identifier))
        elif candidate.state is ApprovalState.PRESENTED:
            self._select_record(candidate)

    def _select_record(self, record: ApprovalRecord) -> None:
        self._current_approval_id = record.request.identifier
        self._selected_scope = ApprovalScope.ONCE
        self._details_expanded = True
        self._render_record(record)
        self._set_details_expanded(True)
        self._arm_tick(
            1_000 if self.open(record.request.trace_id) else APPROVAL_PRESENTER_RETRY_MS
        )

    def _clear_record(self) -> None:
        self._cancel_tick()
        self._current_approval_id = ""
        self._selected_scope = ApprovalScope.ONCE
        self._remaining_seconds = 0
        self._summary_text = ""
        self._preview_is_diff = False
        self._summary_view.set_text("")
        self._preview_view.set_text("")
        self._diff_view.model.clear()
        self._scope_button.set_text("Scope: once")

    def _render_record(self, record: ApprovalRecord) -> None:
        self._update_countdown(record)
        self._render_preview(record)

    @staticmethod
    def _format_origin(record: ApprovalRecord) -> str:
        origin = record.request.origin
        version = f" {origin.version}" if origin.version else ""
        transport = f", transport={origin.transport}" if origin.transport else ""
        return (
            f"{origin.kind.value}: {origin.name}{version} "
            f"(adapter={origin.adapter}{transport}, origin={origin.transport_origin})"
        )

    def _update_countdown(self, record: ApprovalRecord) -> None:
        now = (
            record.updated_ms
            if self._approval_scheduler is None
            else self._approval_scheduler.now_ms
        )
        deadline = record.created_ms + record.request.timeout_ms
        self._remaining_seconds = max(0, (deadline - now + 999) // 1_000)
        request = record.request
        rows = [
            f"[{request.risk.value.upper()} RISK]",
            f"Capability: {sanitize(request.capability)}",
            f"Operation: {sanitize(request.operation)}",
            f"Target: {sanitize(request.target)}",
            f"Consequences: {sanitize(request.consequences)}",
            f"Origin: {sanitize(self._format_origin(record))}",
            f"Data leaving this process: {'yes' if request.data_leaving else 'no'}",
            (
                f"Timeout: {self._remaining_seconds}s "
                f"(default {request.timeout_default.value})"
            ),
            f"Grant scope: {self._selected_scope.value}",
            "Arguments (redacted before presentation):",
            json.dumps(request.arguments, ensure_ascii=False, indent=2),
        ]
        argv = request.arguments.get("argv")
        if isinstance(argv, list):
            rows.append(
                "Exact argv (redacted values remain marked): "
                + json.dumps(argv, ensure_ascii=False, separators=(",", ":"))
            )
        if request.preview_ref:
            rows.append(f"Preview reference: {sanitize(request.preview_ref)}")
        self._summary_text = "\n".join(rows)
        self._summary_view.set_text(self._summary_text)
        self.set_title(f"Approval required · {request.risk.value} risk")
        self._scope_button.set_text(f"Scope: {self._selected_scope.value}")

    def _render_preview(self, record: ApprovalRecord) -> None:
        self._preview_is_diff = False
        self._diff_view.model.clear()
        reference = record.request.preview_ref
        if not reference:
            self._preview_view.set_text(
                "No mutation preview was supplied for this request."
            )
            self._set_details_expanded(self._details_expanded)
            return
        if self._previews is None:
            self._preview_view.set_text(
                "Preview unavailable: no trusted preview resolver is attached."
            )
            self._set_details_expanded(self._details_expanded)
            return
        try:
            preview = self._previews.resolve(reference)
            if preview is None:
                self._preview_view.set_text(
                    "Preview unavailable: the referenced proposal is not retained."
                )
            elif not isinstance(preview, ApprovalPreview):
                raise WidgetError(
                    "approval preview resolver returned an invalid value"
                )
            elif preview.kind is ApprovalPreviewKind.UNIFIED_DIFF:
                try:
                    self._diff_view.model.load_unified(
                        preview.content, reference, record.request.trace_id
                    )
                except (TypeError, ValueError):
                    self._preview_view.set_text(
                        "Preview unavailable: malformed unified diff."
                    )
                else:
                    self._preview_is_diff = True
                    self._preview_view.set_text(
                        preview.title or "Proposed file mutation"
                    )
            else:
                self._preview_view.set_text(
                    f"{preview.title or 'Preview'}\n{preview.content}"
                )
        except BaseException as error:
            self._diagnose_approval(
                "approval preview resolution failed: " + type(error).__name__
            )
            self._preview_view.set_text(
                "Preview unavailable: resolver rejected the referenced proposal."
            )
        self._set_details_expanded(self._details_expanded)

    def _set_details_expanded(self, expanded: bool) -> None:
        self._details_expanded = expanded
        self._details_button.set_text("Hide details" if expanded else "Show details")
        self._preview_view.set_visibility(
            Visibility.VISIBLE
            if expanded and not self._preview_is_diff
            else Visibility.COLLAPSED
        )
        self._diff_view.set_visibility(
            Visibility.VISIBLE
            if expanded and self._preview_is_diff
            else Visibility.COLLAPSED
        )
        self.mark_invalidated(InvalidationClass.MEASURE)

    def _arm_tick(self, delay_ms: int) -> None:
        scheduler = self._approval_scheduler
        if scheduler is None or self._tick_timer:
            return
        owner = weakref.ref(self)

        def tick() -> None:
            selected = owner()
            if selected is not None:
                selected._tick_timer = 0
                selected._schedule_reconcile()

        self._tick_timer = scheduler.call_later(delay_ms, tick, self.widget_scope)

    def _cancel_tick(self) -> None:
        if self._approval_scheduler is not None and self._tick_timer:
            self._approval_scheduler.cancel(self._tick_timer)
        self._tick_timer = 0

    def _diagnose_approval(self, message: str) -> None:
        if self._approval_tree is not None:
            self._approval_tree.diagnose(message)

    def on_mount(self) -> None:
        super().on_mount()
        tree = self.tree
        self._approval_tree = tree
        if tree is None:
            return
        self._approvals = tree.approval_registry
        self._previews = tree.approval_preview_service
        self._approval_commands = tree.command_registry
        self._approval_router = tree.router
        self._approval_focus = tree.focus_manager
        self._approval_scheduler = tree.scheduler
        if any(
            service is None
            for service in (
                self._approvals,
                self._approval_commands,
                self._approval_focus,
                self._approval_scheduler,
            )
        ):
            self._diagnose_approval(
                "agent-approval is inert: approval, command, focus, and "
                "scheduler services are required"
            )
            return
        assert self._approvals is not None
        self._presenter_claimed = self._approvals.claim_presenter(self.identifier)
        if not self._presenter_claimed:
            self._diagnose_approval(
                "agent-approval is inert: another presenter owns the approval queue"
            )
            return
        owner = weakref.ref(self)

        def transitioned(_record: ApprovalRecord) -> None:
            selected = owner()
            if selected is not None:
                selected._schedule_reconcile()

        self._transition_observer = self._approvals.add_transition_observer(
            transitioned
        )
        self._register_approval_commands()
        self._register_keybindings()
        self._schedule_reconcile()

    def on_ready(self) -> None:
        super().on_ready()
        self._schedule_reconcile()

    def _detach_approval_services(self) -> None:
        self._cancel_tick()
        errors: list[BaseException] = []
        commands, self._approval_commands = self._approval_commands, None
        handlers = tuple(self._approval_handlers)
        self._approval_handlers.clear()
        if commands is not None:
            for handler in handlers:
                try:
                    commands.remove_handler(handler)
                except BaseException as error:
                    errors.append(error)
        router, self._approval_router = self._approval_router, None
        bindings = tuple(self._approval_keybindings)
        self._approval_keybindings.clear()
        if router is not None:
            for binding in bindings:
                try:
                    router.keymap.remove_binding(binding)
                except BaseException as error:
                    errors.append(error)
        approvals, self._approvals = self._approvals, None
        if approvals is not None and self._transition_observer:
            try:
                approvals.remove_transition_observer(self._transition_observer)
            except BaseException as error:
                errors.append(error)
        self._transition_observer = 0
        if approvals is not None and self._presenter_claimed:
            try:
                approvals.release_presenter(self.identifier)
            except BaseException as error:
                errors.append(error)
        self._presenter_claimed = False
        self._previews = None
        self._approval_focus = None
        self._approval_scheduler = None
        self._approval_tree = None
        self._current_approval_id = ""
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("agent approval runtime detach failed", errors)

    def on_unmount(self) -> None:
        errors: list[BaseException] = []
        try:
            self._detach_approval_services()
        except BaseException as error:
            errors.append(error)
        try:
            super().on_unmount()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("agent approval unmount failed", errors)

    def on_dispose(self) -> None:
        errors: list[BaseException] = []
        try:
            self._detach_approval_services()
        except BaseException as error:
            errors.append(error)
        try:
            super().on_dispose()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("agent approval disposal failed", errors)

    def inspect(self) -> dict[str, object]:
        output = super().inspect()
        output["approval"] = {
            "current": self._current_approval_id or None,
            "presented": self._approval_presented(),
            "scope": self._selected_scope.value,
            "remembered_scope_offered": (
                self._approvals is not None and self._approvals.remembered_allowed
            ),
            "details_expanded": self._details_expanded,
            "preview_kind": (
                ApprovalPreviewKind.UNIFIED_DIFF.value
                if self._preview_is_diff
                else ApprovalPreviewKind.TEXT.value
            ),
            "remaining_seconds": self._remaining_seconds,
            "presenter_claimed": self._presenter_claimed,
        }
        output["accessibility"] = {
            "role": "alertdialog",
            "name": self.title,
            "modal": True,
            "risk_expressed_as_text": True,
        }
        return output


__all__ = [
    "APPROVAL_PRESENTER_RETRY_MS",
    "MAX_APPROVAL_PREVIEW_BYTES",
    "MAX_APPROVAL_PREVIEW_TITLE_BYTES",
    "AgentApproval",
    "ApprovalPreview",
    "ApprovalPreviewKind",
    "ApprovalPreviewService",
]
