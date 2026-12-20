"""Owned widget-tree lifecycle and runtime integration (AVUI-WID-003)."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, cast
from urllib.parse import quote
import weakref

from avui.commands import CommandRegistry
from avui.core import Focus, Lifecycle, Rect, Visibility
from avui.data import TransformRegistry
from avui.events import EventNode, EventRouter
from avui.focus import FocusManager
from avui.layout import LayoutEngine, LayoutNode
from avui.render import FramePipeline, OverlayOptions
from avui.runtime import (
    Event,
    Lane,
    Message,
    PostResult,
    RuntimeQueue,
    Scheduler,
    Scope,
    ScopeKind,
    WidgetWorkerFacility,
)
from avui.tags import Provenance, TagIndex

from .property import InvalidationClass, JsonValue
from .services import (
    ClipboardService,
    ItemRendererRegistry,
    ModalConfirmationService,
    TextValidatorRegistry,
)
from .widget import DuplicateIdError, Widget, WidgetError

if TYPE_CHECKING:
    from avui.control import ApprovalRegistry
    from avui.control.audit import AuditLog
    from avui.data import BindingEngine, ProviderManager
    from avui.persistence.export import ExportService
    from avui.style import StyleEngine
    from avui.widgets.agent_composer import (
        AgentCompletionRegistry,
        ComposerExternalEditorService,
        PromptTemplateRegistry,
    )
    from avui.widgets.canvas_widget import CanvasRendererRegistry
    from avui.widgets.agent_tool_inspector import ToolActionService
    from avui.widgets.agent_diff_view import DiffReviewActionService
    from avui.widgets.agent_graph import AgentTaskActionService
    from avui.widgets.agent_approval import ApprovalPreviewService
    from avui.input.completion import CompletionService


WidgetEventFactory = Callable[[str, JsonValue, str], Event]
WidgetEventSink = Callable[[Event], None]
FocusStateProvider = Callable[[Widget], Focus]
FocusedWidgetProvider = Callable[[], Widget | None]
FocusReevaluator = Callable[[str], None]
RouterRootsSink = Callable[[tuple[Widget, ...]], None]
DiagnosticSink = Callable[[str], None]
StateChangeSink = Callable[[], None]
InvalidationSink = Callable[[str, str], None]
WriterGuard = Callable[[str], None]
WIDGET_HOOK_RECOVERY_MS = 50
_WIDGET_HOOK_RECOVERY_BACKLOG = 512
HookDelivery = tuple[weakref.ReferenceType[Widget], str]


@dataclass(slots=True, eq=False)
class HookBatch:
    deliveries: list[HookDelivery]
    retired_roots: list[Widget] = field(default_factory=list)
    next: int = 0
    delivering: bool = False
    finalized: bool = False
    tracked: bool = False


@dataclass(frozen=True, slots=True)
class WidgetTreeConfig:
    queue: RuntimeQueue
    tag_index: TagIndex | None = None
    style_engine: StyleEngine | None = None
    pipeline: FramePipeline | None = None
    layout_engine: LayoutEngine | None = None
    parent_scope: Scope | None = None
    address_prefix: str = "avui://app/avui/view/main/widget/"
    event_factory: WidgetEventFactory | None = None
    event_sink: WidgetEventSink | None = None
    state_change_sink: StateChangeSink | None = None
    # Runtime diagnostics seam (AVUI-OBS-010): invoked on the writer with the
    # lowercase invalidation class and the mounted widget identifier. The
    # callback is diagnostic-only and must never mutate widget state.
    invalidation_sink: InvalidationSink | None = None
    focus_state: FocusStateProvider | None = None
    focused_widget: FocusedWidgetProvider | None = None
    focus_reevaluate: FocusReevaluator | None = None
    router_roots_sink: RouterRootsSink | None = None
    diagnostic_sink: DiagnosticSink | None = None
    writer_guard: WriterGuard | None = None
    scheduler: Scheduler | None = None
    transform_registry: TransformRegistry | None = None
    command_registry: CommandRegistry | None = None
    focus_manager: FocusManager | None = None
    router: EventRouter | None = None
    confirmation_service: ModalConfirmationService | None = None
    command_warning_ms: int = 5000
    text_validator_registry: TextValidatorRegistry | None = None
    clipboard_service: ClipboardService | None = None
    item_renderer_registry: ItemRendererRegistry | None = None
    canvas_renderer_registry: CanvasRendererRegistry | None = None
    widget_workers: WidgetWorkerFacility | None = None
    binding_engine: BindingEngine | None = None
    provider_manager: ProviderManager | None = None
    export_service: ExportService | None = None
    operator_audit: AuditLog | None = None
    agent_completion_registry: AgentCompletionRegistry | None = None
    prompt_template_registry: PromptTemplateRegistry | None = None
    composer_external_editor: ComposerExternalEditorService | None = None
    tool_action_service: ToolActionService | None = None
    diff_review_action_service: DiffReviewActionService | None = None
    agent_task_action_service: AgentTaskActionService | None = None
    completion_service: CompletionService | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.queue, RuntimeQueue):
            raise TypeError("widget tree requires a RuntimeQueue")
        if self.scheduler is not None and not isinstance(self.scheduler, Scheduler):
            raise TypeError("widget tree scheduler must be a Scheduler or None")
        if self.transform_registry is not None and not isinstance(
            self.transform_registry, TransformRegistry
        ):
            raise TypeError(
                "widget tree transform registry must be a TransformRegistry or None"
            )
        if self.command_registry is not None and not isinstance(
            self.command_registry, CommandRegistry
        ):
            raise TypeError(
                "widget tree command registry must be a CommandRegistry or None"
            )
        if self.focus_manager is not None and not isinstance(
            self.focus_manager, FocusManager
        ):
            raise TypeError("widget tree focus manager must be a FocusManager or None")
        if self.router is not None and not isinstance(self.router, EventRouter):
            raise TypeError("widget tree router must be an EventRouter or None")
        if self.widget_workers is not None and not isinstance(
            self.widget_workers, WidgetWorkerFacility
        ):
            raise TypeError(
                "widget tree workers must be a WidgetWorkerFacility or None"
            )
        if self.export_service is not None:
            from avui.persistence.export import ExportService

            if not isinstance(self.export_service, ExportService):
                raise TypeError("widget tree export service must be an ExportService")
        if self.operator_audit is not None:
            from avui.control.audit import AuditLog

            if not isinstance(self.operator_audit, AuditLog):
                raise TypeError("widget tree operator audit must be an AuditLog")
        if self.confirmation_service is not None and not isinstance(
            self.confirmation_service, ModalConfirmationService
        ):
            raise TypeError(
                "widget tree confirmation service must implement request/cancel"
            )
        if type(self.command_warning_ms) is not int or self.command_warning_ms < 0:
            raise ValueError("widget tree command warning must be non-negative ms")
        if self.text_validator_registry is not None and not isinstance(
            self.text_validator_registry, TextValidatorRegistry
        ):
            raise TypeError(
                "widget tree text validators must be a TextValidatorRegistry or None"
            )
        if self.clipboard_service is not None and not isinstance(
            self.clipboard_service, ClipboardService
        ):
            raise TypeError("widget tree clipboard service must implement read/write")
        if self.item_renderer_registry is not None and not isinstance(
            self.item_renderer_registry, ItemRendererRegistry
        ):
            raise TypeError(
                "widget tree item renderers must be an ItemRendererRegistry or None"
            )
        if self.canvas_renderer_registry is not None:
            from avui.widgets.canvas_widget import CanvasRendererRegistry

            if not isinstance(self.canvas_renderer_registry, CanvasRendererRegistry):
                raise TypeError(
                    "widget tree canvas renderers must be a "
                    "CanvasRendererRegistry or None"
                )
        if self.binding_engine is not None:
            from avui.data import BindingEngine

            if not isinstance(self.binding_engine, BindingEngine):
                raise TypeError(
                    "widget tree binding engine must be a BindingEngine or None"
                )
        if self.provider_manager is not None:
            from avui.data import ProviderManager

            if not isinstance(self.provider_manager, ProviderManager):
                raise TypeError(
                    "widget tree provider manager must be a ProviderManager or None"
                )
        if (
            self.agent_completion_registry is not None
            or self.prompt_template_registry is not None
            or self.composer_external_editor is not None
        ):
            from avui.widgets.agent_composer import (
                AgentCompletionRegistry,
                ComposerExternalEditorService,
                PromptTemplateRegistry,
            )

            if self.agent_completion_registry is not None and not isinstance(
                self.agent_completion_registry, AgentCompletionRegistry
            ):
                raise TypeError("widget tree completion registry must be typed or None")
            if self.prompt_template_registry is not None and not isinstance(
                self.prompt_template_registry, PromptTemplateRegistry
            ):
                raise TypeError(
                    "widget tree prompt template registry must be typed or None"
                )
            if self.composer_external_editor is not None and not isinstance(
                self.composer_external_editor, ComposerExternalEditorService
            ):
                raise TypeError(
                    "widget tree composer editor must own managed suspension"
                )
        if self.tool_action_service is not None:
            from avui.widgets.agent_tool_inspector import ToolActionService

            if not isinstance(self.tool_action_service, ToolActionService):
                raise TypeError(
                    "widget tree tool action service must own capability checks"
                )
        if self.diff_review_action_service is not None:
            from avui.widgets.agent_diff_view import DiffReviewActionService

            if not isinstance(self.diff_review_action_service, DiffReviewActionService):
                raise TypeError(
                    "widget tree diff action service must own approval routing"
                )
        if self.agent_task_action_service is not None:
            from avui.widgets.agent_graph import AgentTaskActionService

            if not isinstance(self.agent_task_action_service, AgentTaskActionService):
                raise TypeError(
                    "widget tree agent task action service must own capability routing"
                )
        if self.completion_service is not None:
            from avui.input.completion import CompletionService

            if not isinstance(self.completion_service, CompletionService):
                raise TypeError(
                    "widget tree completion service must be a CompletionService"
                )
        if (
            self.router is not None
            and self.command_registry is not None
            and self.router.commands is not self.command_registry
        ):
            raise ValueError(
                "widget tree router and command registry must share one service"
            )
        if (
            self.router is not None
            and self.focus_manager is not None
            and self.router.focus_manager is not None
            and self.router.focus_manager is not self.focus_manager
        ):
            raise ValueError(
                "widget tree router and focus manager must share one service"
            )
        if self.tag_index is not None and not isinstance(self.tag_index, TagIndex):
            raise TypeError("widget tree tag index must be a TagIndex or None")
        if self.pipeline is not None and not isinstance(self.pipeline, FramePipeline):
            raise TypeError("widget tree pipeline must be a FramePipeline or None")
        if self.layout_engine is not None and not isinstance(
            self.layout_engine, LayoutEngine
        ):
            raise TypeError("widget tree layout engine must be a LayoutEngine or None")
        if self.layout_engine is not None and self.pipeline is None:
            raise ValueError("widget tree layout engine requires a frame pipeline")
        if self.parent_scope is not None and not isinstance(self.parent_scope, Scope):
            raise TypeError("widget tree parent scope must be a Scope or None")
        if (
            not isinstance(self.address_prefix, str)
            or not self.address_prefix.startswith("avui://app/")
            or "/view/" not in self.address_prefix
            or not self.address_prefix.endswith("/widget/")
        ):
            raise ValueError(
                "widget tree address prefix must be a canonical "
                "avui://app/{app}/view/{view}/widget/ prefix"
            )
        for name in (
            "event_factory",
            "event_sink",
            "state_change_sink",
            "invalidation_sink",
            "focus_state",
            "focused_widget",
            "focus_reevaluate",
            "router_roots_sink",
            "diagnostic_sink",
            "writer_guard",
        ):
            callback = getattr(self, name)
            if callback is not None and not callable(callback):
                raise TypeError(f"widget tree {name} must be callable or None")


class WidgetTree:
    """Single-writer owner of mounted roots, IDs, hooks, and frame damage."""

    _HOOK_BATCH_SIZE = 64

    def __init__(self, config: WidgetTreeConfig) -> None:
        if not isinstance(config, WidgetTreeConfig):
            raise TypeError("WidgetTree requires a WidgetTreeConfig")
        self._config = config
        self._owned_view_scope = Scope(ScopeKind.VIEW, "widget-tree")
        self._parent_scope = config.parent_scope or self._owned_view_scope
        self._active_parent_scope = self._parent_scope
        self._active_address_prefix = config.address_prefix
        self._presentation_mode = False
        self._active_base_root = ""
        self._roots: list[Widget] = []
        self._overlay_roots: set[str] = set()
        self._overlay_owners: dict[str, str] = {}
        self._root_scopes: dict[str, Scope] = {}
        self._root_presentations: dict[str, str] = {}
        self._overlay_options: dict[str, OverlayOptions] = {}
        self._id_index: dict[str, tuple[Widget, Provenance]] = {}
        self._closed = False
        self._reduced_motion_observer = 0
        self._pipeline_style_engine: StyleEngine | None = None
        self._pipeline_previous_style_engine: StyleEngine | None = None
        self._pipeline_layout_owned = False
        self._pipeline_layout_relinquished = False
        self._pipeline_layout_root: LayoutNode | None = None
        self._pipeline_layout_engine: LayoutEngine | None = None
        self._pipeline_previous_layout_root: LayoutNode | None = None
        self._pipeline_previous_layout_engine: LayoutEngine | None = None
        self._router_roots_owned = False
        self._router_roots_relinquished = False
        self._router_roots: tuple[EventNode, ...] = ()
        self._router_previous_roots: tuple[EventNode, ...] = ()
        self._router_focus_manager: FocusManager | None = None
        self._router_diagnostic_sink: DiagnosticSink | None = None
        self._focus_delivery: Callable[[Event, object | None], bool] | None = None
        self._focus_diagnostic_sink: DiagnosticSink | None = None
        self._command_event_sink: WidgetEventSink | None = None
        self._active_hook_batches: list[HookBatch] = []
        self._pending_hook_batches: deque[HookBatch] = deque()
        self._hook_recovery_timer = 0
        self._hook_queue_rejected = 0
        self._hook_batches_recovered = 0
        self._approval_registry: ApprovalRegistry | None = None
        self._approval_preview_service: ApprovalPreviewService | None = None
        from avui.control.audit import AuditLog
        from avui.persistence.export import ExportService

        self._owned_export_service = (
            ExportService() if config.export_service is None else None
        )
        self._owned_operator_audit = (
            AuditLog() if config.operator_audit is None else None
        )
        if (
            self._owned_export_service is not None
            or self._owned_operator_audit is not None
        ):
            config = replace(
                config,
                export_service=config.export_service or self._owned_export_service,
                operator_audit=config.operator_audit or self._owned_operator_audit,
            )
            self._config = config
        try:
            if config.pipeline is not None and config.style_engine is not None:
                previous_style_engine = config.pipeline.style_engine
                if previous_style_engine is not config.style_engine:
                    self._pipeline_style_engine = config.style_engine
                    self._pipeline_previous_style_engine = previous_style_engine
                    config.pipeline.set_style_engine(config.style_engine)
            focus_manager = config.focus_manager or (
                config.router.focus_manager if config.router is not None else None
            )
            command_registry = config.command_registry or (
                config.router.commands if config.router is not None else None
            )
            if config.router is not None:
                if focus_manager is not None:
                    if config.router.focus_manager is None:
                        self._router_focus_manager = focus_manager
                    config.router.set_focus_manager(focus_manager)
                self._router_diagnostic_sink = self.diagnose
                config.router.set_diagnostic_sink(self._router_diagnostic_sink)
            if focus_manager is not None:
                self._focus_diagnostic_sink = self.diagnose
                focus_manager.set_diagnostic_sink(self._focus_diagnostic_sink)
                if config.router is not None:
                    router = config.router

                    def deliver_focus(event: Event, node: object | None) -> bool:
                        if isinstance(node, Widget) and event.type in {
                            "focus.in", "focus.out", "focus.within"
                        }:
                            node.mark_invalidated(InvalidationClass.STYLE)
                        routed = (
                            router.dispatch_direct(event)
                            if node is None
                            else router.dispatch(event, cast(EventNode, node))
                        )
                        return not routed.default_prevented

                    self._focus_delivery = deliver_focus
                    focus_manager.set_delivery(self._focus_delivery)
            if config.scheduler is not None:
                self._apply_reduced_motion(config.scheduler.reduced_motion)
                owner = weakref.ref(self)

                def reduced_motion_changed(enabled: bool) -> None:
                    tree = owner()
                    if tree is not None and not tree._closed:
                        tree._apply_reduced_motion(enabled)

                self._reduced_motion_observer = (
                    config.scheduler.add_reduced_motion_observer(reduced_motion_changed)
                )
            if command_registry is not None and config.router is not None:
                router = config.router

                def dispatch_command_event(event: Event) -> None:
                    router.dispatch_direct(event)

                self._command_event_sink = dispatch_command_event
                command_registry.set_event_sink(self._command_event_sink)
        except BaseException as construction_error:
            self._closed = True
            cleanup_errors = self._release_construction_ownership()
            if cleanup_errors:
                raise BaseExceptionGroup(
                    "widget tree construction cleanup failed",
                    [construction_error, *cleanup_errors],
                ) from None
            raise

    def _assert_writer(self, operation: str) -> None:
        guard = self._config.writer_guard
        if guard is not None:
            guard(operation)

    def _release_construction_ownership(self) -> list[BaseException]:
        errors: list[BaseException] = []
        config = self._config
        if config.scheduler is not None and self._reduced_motion_observer:
            observer = self._reduced_motion_observer
            self._reduced_motion_observer = 0
            try:
                config.scheduler.remove_reduced_motion_observer(observer)
            except BaseException as error:
                errors.append(error)
        errors.extend(self._detach_service_callbacks())
        errors.extend(self._restore_pipeline_style_engine())
        owned_export, self._owned_export_service = self._owned_export_service, None
        owned_audit, self._owned_operator_audit = self._owned_operator_audit, None
        if owned_export is not None:
            try:
                owned_export.close()
            except BaseException as error:
                errors.append(error)
        if owned_audit is not None:
            try:
                owned_audit.close()
            except BaseException as error:
                errors.append(error)
        self._config = WidgetTreeConfig(config.queue)
        self._parent_scope = self._owned_view_scope
        self._active_parent_scope = self._owned_view_scope
        self._active_address_prefix = self._config.address_prefix
        try:
            self._owned_view_scope.cancel()
            self._owned_view_scope.teardown()
        except BaseException as error:
            errors.append(error)
        return errors

    def _restore_pipeline_style_engine(self) -> list[BaseException]:
        installed, self._pipeline_style_engine = (
            self._pipeline_style_engine,
            None,
        )
        previous, self._pipeline_previous_style_engine = (
            self._pipeline_previous_style_engine,
            None,
        )
        pipeline = self._config.pipeline
        if pipeline is None or installed is None:
            return []
        try:
            pipeline.replace_style_engine_if(installed, previous)
        except BaseException as error:
            return [error]
        return []

    def _apply_reduced_motion(self, enabled: bool) -> None:
        if self._config.style_engine is not None:
            self._config.style_engine.set_reduced_motion(enabled)
        if self._config.pipeline is not None:
            self._config.pipeline.set_reduced_motion(enabled)
        for widget in self.preorder():
            widget.on_reduced_motion_changed(enabled)

    @property
    def queue(self) -> RuntimeQueue:
        return self._config.queue

    @property
    def widget_workers(self) -> WidgetWorkerFacility | None:
        return self._config.widget_workers

    @property
    def scheduler(self) -> Scheduler | None:
        return self._config.scheduler

    @property
    def transform_registry(self) -> TransformRegistry | None:
        return self._config.transform_registry

    @property
    def command_registry(self) -> CommandRegistry | None:
        if self._config.command_registry is not None:
            return self._config.command_registry
        return self._config.router.commands if self._config.router is not None else None

    @property
    def focus_manager(self) -> FocusManager | None:
        if self._config.focus_manager is not None:
            return self._config.focus_manager
        return (
            self._config.router.focus_manager
            if self._config.router is not None
            else None
        )

    @property
    def router(self) -> EventRouter | None:
        return self._config.router

    @property
    def confirmation_service(self) -> ModalConfirmationService | None:
        return self._config.confirmation_service

    @property
    def command_warning_ms(self) -> int:
        return self._config.command_warning_ms

    @property
    def text_validator_registry(self) -> TextValidatorRegistry | None:
        return self._config.text_validator_registry

    @property
    def clipboard_service(self) -> ClipboardService | None:
        return self._config.clipboard_service

    @property
    def item_renderer_registry(self) -> ItemRendererRegistry | None:
        return self._config.item_renderer_registry

    @property
    def canvas_renderer_registry(self) -> CanvasRendererRegistry | None:
        return self._config.canvas_renderer_registry

    @property
    def binding_engine(self) -> BindingEngine | None:
        return self._config.binding_engine

    @property
    def provider_manager(self) -> ProviderManager | None:
        return self._config.provider_manager

    @property
    def export_service(self) -> ExportService:
        selected = self._config.export_service
        assert selected is not None
        return selected

    @property
    def operator_audit(self) -> AuditLog:
        selected = self._config.operator_audit
        assert selected is not None
        return selected

    @property
    def agent_completion_registry(self) -> AgentCompletionRegistry | None:
        return self._config.agent_completion_registry

    @property
    def prompt_template_registry(self) -> PromptTemplateRegistry | None:
        return self._config.prompt_template_registry

    @property
    def composer_external_editor(self) -> ComposerExternalEditorService | None:
        return self._config.composer_external_editor

    @property
    def tool_action_service(self) -> ToolActionService | None:
        return self._config.tool_action_service

    @property
    def diff_review_action_service(self) -> DiffReviewActionService | None:
        return self._config.diff_review_action_service

    @property
    def agent_task_action_service(self) -> AgentTaskActionService | None:
        return self._config.agent_task_action_service

    @property
    def completion_service(self) -> CompletionService | None:
        return self._config.completion_service

    @property
    def approval_registry(self) -> ApprovalRegistry | None:
        return self._approval_registry

    @property
    def approval_preview_service(self) -> ApprovalPreviewService | None:
        return self._approval_preview_service

    def attach_approval_services(
        self,
        registry: ApprovalRegistry | None,
        previews: ApprovalPreviewService | None = None,
    ) -> None:
        self._assert_writer("attach widget-tree approval services")
        from avui.control import ApprovalRegistry
        from avui.widgets.agent_approval import ApprovalPreviewService

        if self._closed:
            raise WidgetError(
                "widget.tree: cannot attach approval services after close"
            )
        if registry is not None and not isinstance(registry, ApprovalRegistry):
            raise TypeError("widget tree approval registry must be typed or None")
        if previews is not None and not isinstance(previews, ApprovalPreviewService):
            raise TypeError("widget tree approval previews must be typed or None")
        self._approval_registry = registry
        self._approval_preview_service = previews

    @property
    def address_prefix(self) -> str:
        return self._active_address_prefix

    def widget_address(self, widget: Widget) -> str:
        """Return the stable view- or overlay-scoped address of a mounted widget."""

        if not isinstance(widget, Widget):
            raise TypeError("widget tree address target must be a Widget")
        if widget.tree is not self:
            raise WidgetError(
                "widget.tree: cannot address a widget owned by another tree"
            )
        prefix = widget._address_scope_prefix or self.address_prefix
        return prefix + quote(widget.identifier, safe="-._~")

    def _overlay_widget_prefix(self, identifier: str) -> str:
        app_address = self.address_prefix.split("/view/", 1)[0]
        return f"{app_address}/overlay/{quote(identifier, safe='-._~')}/widget/"

    @property
    def tag_index(self) -> TagIndex | None:
        return self._config.tag_index

    @property
    def style_engine(self) -> StyleEngine | None:
        return self._config.style_engine

    @property
    def pipeline(self) -> FramePipeline | None:
        return self._config.pipeline

    @property
    def roots(self) -> Sequence[Widget]:
        return tuple(self._roots)

    @property
    def base_roots(self) -> tuple[Widget, ...]:
        return tuple(
            root
            for root in self._roots
            if root.identifier not in self._overlay_roots
            and (
                not self._presentation_mode
                or root.identifier == self._active_base_root
            )
        )

    @property
    def overlay_roots(self) -> tuple[Widget, ...]:
        return tuple(
            root
            for root in self._roots
            if root.identifier in self._overlay_roots
            and (
                not self._presentation_mode
                or self._presentation_active(root.identifier)
            )
        )

    @property
    def mounted_count(self) -> int:
        return len(self._id_index)

    @property
    def focused_widget(self) -> Widget | None:
        if self.focus_manager is not None:
            focused = self.focus_manager.focused
            return focused if isinstance(focused, Widget) else None
        provider = self._config.focused_widget
        return None if provider is None else provider()

    def diagnose(self, message: str) -> None:
        if not isinstance(message, str):
            raise TypeError("widget diagnostic must be a string")
        if self._config.diagnostic_sink is not None:
            self._config.diagnostic_sink(message)

    @property
    def hook_queue_rejected(self) -> int:
        return self._hook_queue_rejected

    @property
    def hook_batches_recovered(self) -> int:
        return self._hook_batches_recovered

    def defer_internal(
        self, callback: Callable[[], None], coalesce_key: str = ""
    ) -> bool:
        if not callable(callback):
            raise TypeError("deferred widget mutation must be callable")
        if not isinstance(coalesce_key, str):
            raise TypeError("deferred widget coalesce key must be a string")
        tree = weakref.ref(self)

        def guarded() -> None:
            owner = tree()
            if owner is not None and not owner._closed:
                callback()

        return (
            self.queue.post(Message(Lane.INTERNAL, guarded, coalesce_key=coalesce_key))
            is not PostResult.REJECTED
        )

    @staticmethod
    def _collect_subtree(root: Widget) -> list[Widget]:
        output = [root]
        for child in root._children:
            output.extend(WidgetTree._collect_subtree(child))
        return output

    def _attach_recursive(
        self, widget: Widget, address_prefix: str, parent_scope: Scope
    ) -> None:
        widget._tree = self
        widget._address_scope_prefix = address_prefix
        widget._scope = parent_scope.create_child(
            ScopeKind.WIDGET, widget.identifier
        )
        for child in widget._children:
            self._attach_recursive(child, address_prefix, parent_scope)

    @staticmethod
    def _detach_recursive(widget: Widget) -> None:
        widget._tree = None
        for child in widget._children:
            WidgetTree._detach_recursive(child)

    def _register_subtree(self, root: Widget) -> None:
        subtree = self._collect_subtree(root)
        for widget in subtree:
            widget._lifecycle = Lifecycle.MOUNTED
            self._id_index[widget.identifier] = (widget, widget.id_provenance)
        if self.tag_index is not None:
            for widget in subtree:
                self.tag_index.types.register_type(widget.type_name)
            self.tag_index.notify_mounted(root)
        if self.style_engine is not None:
            # Materialize any scope chosen before mounting (STY-012): the
            # engine registry is the resolution authority once mounted.
            for widget in subtree:
                if widget.theme_scope() is not None:
                    self.style_engine.set_theme_scope(widget, widget.theme_scope())
            self.style_engine.invalidate_tree()

    def _unregister_subtree(
        self,
        root: Widget,
        *,
        hooks_now: bool = False,
        errors: list[BaseException] | None = None,
    ) -> HookBatch | None:
        subtree = self._collect_subtree(root)
        for widget in subtree:
            widget._lifecycle = Lifecycle.DISPOSING
        batch: HookBatch | None = None
        if hooks_now:
            for widget in subtree:
                try:
                    widget._run_hook("unmount")
                except BaseException as error:
                    if errors is not None:
                        errors.append(error)
        else:
            batch = self._prepare_hook_batch(
                [(widget, "unmount") for widget in subtree]
            )
        for widget in subtree:
            self._id_index.pop(widget.identifier, None)
        if self.tag_index is not None:
            self.tag_index.notify_unmounted(root)
        if self.style_engine is not None:
            # Destruction clears scope registrations idempotently (STY-012);
            # the wholesale cache drop below covers resolution.
            for widget in subtree:
                self.style_engine.release_theme_scope(widget)
            self.style_engine.invalidate_tree()
        return batch

    def mount_root(self, widget: Widget) -> Widget:
        return self._mount_at(None, widget, None)

    def mount_view_root(
        self,
        widget: Widget,
        view_scope: Scope,
        address_prefix: str,
        *,
        active: bool,
    ) -> Widget:
        if not isinstance(widget, Widget):
            raise TypeError("widget tree mount-view requires a Widget")
        if not isinstance(view_scope, Scope):
            raise TypeError("widget tree mount-view requires a View scope")
        if not isinstance(address_prefix, str):
            raise TypeError("widget tree mount-view prefix must be text")
        if (
            view_scope.kind is not ScopeKind.VIEW
            or view_scope.torn_down
            or view_scope.cancel_requested
            or not address_prefix.startswith("avui://app/")
            or "/view/" not in address_prefix
            or not address_prefix.endswith("/widget/")
        ):
            raise WidgetError(
                "widget.tree.mount-view: requires a live View scope and "
                "canonical prefix"
            )
        if (
            self._presentation_mode
            and active
            and self._active_base_root
            and self._active_base_root != widget.identifier
        ):
            raise WidgetError(
                "widget.tree.mount-view: an active presentation root already exists"
            )
        previous = (
            self._presentation_mode,
            self._active_base_root,
            self._active_parent_scope,
            self._active_address_prefix,
        )
        self._presentation_mode = True
        if active:
            self._active_base_root = widget.identifier
            self._active_parent_scope = view_scope
            self._active_address_prefix = address_prefix
        try:
            return self._mount_at(
                None,
                widget,
                None,
                root_scope=view_scope,
                root_address_prefix=address_prefix,
                presentation_root=widget.identifier,
            )
        except BaseException:
            (
                self._presentation_mode,
                self._active_base_root,
                self._active_parent_scope,
                self._active_address_prefix,
            ) = previous
            raise

    def mount_overlay_root(
        self, widget: Widget, options: OverlayOptions | None = None
    ) -> Widget:
        return self._mount_at(
            None,
            widget,
            options or OverlayOptions(),
            presentation_root=self._active_base_root or None,
        )

    def mount_owned_overlay_root(
        self,
        owner: Widget,
        widget: Widget,
        options: OverlayOptions | None = None,
    ) -> Widget:
        if owner.tree is not self or not owner.mounted:
            raise WidgetError(
                f"widget.tree.mount-overlay: owner {owner.identifier!r} is not "
                "mounted in this tree"
            )
        presentation = self._presentation_root_for(owner)
        mounted = self._mount_at(
            None,
            widget,
            options or OverlayOptions(),
            presentation_root=presentation or None,
        )
        self._overlay_owners[mounted.identifier] = owner.identifier
        return mounted

    def mount(self, parent: Widget, widget: Widget) -> Widget:
        if parent.tree is not self or not parent.mounted:
            raise WidgetError(
                f"widget.tree.mount: parent {parent.identifier!r} is not mounted "
                "in this tree (AVUI-WID-003)"
            )
        return self._mount_at(parent, widget, None)

    def _mount_at(
        self,
        parent: Widget | None,
        widget: Widget,
        overlay: OverlayOptions | None,
        *,
        root_scope: Scope | None = None,
        root_address_prefix: str | None = None,
        presentation_root: str | None = None,
    ) -> Widget:
        self._assert_writer("mount widget subtree")
        if self._closed:
            raise WidgetError("widget.tree.mount: tree is closed")
        if not isinstance(widget, Widget):
            raise TypeError("widget.tree.mount requires a Widget")
        incoming = self._collect_subtree(widget)
        if (
            widget.lifecycle is not Lifecycle.UNMOUNTED
            or widget.tree is not None
            or widget.parent is not None
        ):
            raise WidgetError(
                f"widget.tree.mount: widget {widget.identifier!r} in lifecycle "
                f"{widget.lifecycle.value} cannot be mounted (multi-mount "
                "forbidden, AVUI-WID-003)"
            )
        ancestor = parent
        while ancestor is not None:
            if ancestor is widget:
                raise WidgetError(
                    f"widget.tree.mount: cycle through {widget.identifier!r}"
                )
            ancestor = ancestor.parent

        incoming_claims: dict[str, Provenance] = {}
        for candidate in incoming:
            if (
                candidate.lifecycle is not Lifecycle.UNMOUNTED
                or candidate.tree is not None
            ):
                raise WidgetError(
                    f"widget.tree.mount: subtree widget {candidate.identifier!r} "
                    f"in lifecycle {candidate.lifecycle.value} cannot be mounted "
                    "(multi-mount forbidden, AVUI-WID-003)"
                )
            existing = self._id_index.get(candidate.identifier)
            if existing is not None:
                raise DuplicateIdError(
                    candidate.identifier,
                    existing[1],
                    candidate.id_provenance,
                )
            previous = incoming_claims.get(candidate.identifier)
            if previous is not None:
                raise DuplicateIdError(
                    candidate.identifier, previous, candidate.id_provenance
                )
            incoming_claims[candidate.identifier] = candidate.id_provenance

        completed: list[Widget] = []
        try:
            for candidate in incoming:
                was_created = candidate._created
                candidate._ensure_created()
                if not was_created and candidate._created:
                    completed.append(candidate)
        except Exception as error:
            for failed_member in incoming:
                failed_member._lifecycle = Lifecycle.DISPOSED
            for created in reversed(completed):
                try:
                    created.on_dispose()
                except Exception:
                    self.diagnose(
                        "widget.construction: cleanup failed for type "
                        f"{created.type_name!r} after construction failure"
                    )
            source = candidate.source_location or "<code>"
            raise WidgetError(
                f"widget.construction: on_create of type {candidate.type_name!r} "
                f"failed: {error} (source: {source})"
            ) from error

        parent_scope = root_scope
        if parent_scope is None and parent is not None:
            parent_scope = self._root_scopes.get(
                self._presentation_root_for(parent), self._active_parent_scope
            )
        if parent_scope is None and presentation_root is not None:
            parent_scope = self._root_scopes.get(
                presentation_root, self._active_parent_scope
            )
        if parent_scope is None:
            parent_scope = self._active_parent_scope
        address_prefix = (
            parent._address_scope_prefix
            if parent is not None
            else (
                self._overlay_widget_prefix(widget.identifier)
                if overlay is not None
                else root_address_prefix or self.address_prefix
            )
        )
        self._attach_recursive(widget, address_prefix, parent_scope)
        if parent is None:
            self._roots.append(widget)
            self._root_scopes[widget.identifier] = parent_scope
            presentation = presentation_root or (
                self._active_base_root if overlay is not None else widget.identifier
            )
            self._root_presentations[widget.identifier] = presentation
            if overlay is not None:
                self._overlay_roots.add(widget.identifier)
                self._overlay_options[widget.identifier] = overlay
        else:
            widget._parent = parent
            parent._children.append(widget)
            parent.on_children_changed()
        self._register_subtree(widget)

        hooks: list[tuple[Widget, str]] = [
            (candidate, "mount") for candidate in incoming
        ]
        hooks.extend(
            (candidate, "show")
            for candidate in incoming
            if self._is_effectively_visible(candidate)
            and (
                not self._presentation_mode
                or self._presentation_active(
                    self._presentation_root_for(candidate)
                )
            )
        )
        self._post_hooks(hooks)

        if self.pipeline is not None:
            if parent is None and (
                not self._presentation_mode
                or self._presentation_active(self._presentation_root_for(widget))
            ):
                if overlay is not None:
                    self.pipeline.mount_overlay_ref(widget.identifier, widget, overlay)
                else:
                    self.pipeline.mount_ref(widget.identifier, widget)
            else:
                self.pipeline.invalidate_all()
        self._sync_layout_root()
        if parent is None:
            self._sync_router_roots()
        return widget

    def unmount(self, identifier: str) -> Widget | None:
        return self._unmount(
            identifier,
            hooks_now=False,
            errors=None,
            dispose_owned=False,
        )

    def _retire_framework_owned(self, identifier: str) -> bool:
        """Unmount and retain an internal widget through asynchronous disposal."""

        if not isinstance(identifier, str):
            raise TypeError("widget tree unmount identifier must be a string")
        if identifier not in self._id_index:
            return False
        self._unmount(
            identifier,
            hooks_now=False,
            errors=None,
            dispose_owned=True,
        )
        return True

    def _unmount(
        self,
        identifier: str,
        *,
        hooks_now: bool,
        errors: list[BaseException] | None,
        dispose_owned: bool,
    ) -> Widget | None:
        self._assert_writer("unmount widget subtree")
        if not isinstance(identifier, str):
            raise TypeError("widget tree unmount identifier must be a string")
        claim = self._id_index.get(identifier)
        if claim is None:
            return None
        widget = claim[0]

        dependents = [
            root.identifier
            for root in reversed(self._roots)
            if self._overlay_owners.get(root.identifier) == identifier
        ]
        for overlay_id in dependents:
            self._unmount(
                overlay_id,
                hooks_now=hooks_now,
                errors=errors,
                dispose_owned=True,
            )

        focused = self.focused_widget
        held_focus = focused is not None and focused._within_subtree(widget)
        if self._config.router is not None:
            self._config.router.notify_unmounted(widget)
        if self.focus_manager is not None:
            self.focus_manager.notify_unmounted(widget)
        hook_batch = self._unregister_subtree(
            widget, hooks_now=hooks_now, errors=errors
        )

        if widget._parent is not None:
            parent = widget._parent
            parent._children.remove(widget)
            widget._parent = None
            parent.on_children_changed()
            if self.pipeline is not None:
                self.pipeline.invalidate_all()
        else:
            self._roots.remove(widget)
            if self.pipeline is not None:
                self.pipeline.unmount(identifier)
            self._overlay_roots.discard(identifier)
            self._overlay_owners.pop(identifier, None)
            self._overlay_options.pop(identifier, None)
            self._root_scopes.pop(identifier, None)
            self._root_presentations.pop(identifier, None)
            if self._active_base_root == identifier:
                self._active_base_root = ""
            self._sync_router_roots()
        self._detach_recursive(widget)
        self._sync_layout_root()
        if held_focus:
            self.reevaluate_focus("widget-unmounted")
        owned: Widget | None = widget
        if dispose_owned:
            if hooks_now:
                local_errors: list[BaseException] = []
                disposal_errors = errors if errors is not None else local_errors
                try:
                    self.dispose(widget)
                except BaseExceptionGroup as group:
                    disposal_errors.extend(group.exceptions)
                except BaseException as error:
                    disposal_errors.append(error)
                if local_errors:
                    try:
                        self.diagnose(
                            "widget.tree: "
                            f"{len(local_errors)} dependent-overlay cleanup "
                            "callback(s) failed"
                        )
                    except BaseException:
                        pass
                owned = None
            elif hook_batch is not None:
                hook_batch.retired_roots.append(widget)
                owned = None
        if hook_batch is not None:
            if hook_batch.deliveries:
                self._post_hook_batch(hook_batch)
            else:
                batch_cleanup_errors: list[BaseException] = []
                self._finalize_hook_batch(hook_batch, batch_cleanup_errors)
                if batch_cleanup_errors:
                    try:
                        self.diagnose(
                            "widget.tree: "
                            f"{len(batch_cleanup_errors)} dependent-overlay cleanup "
                            "callback(s) failed"
                        )
                    except BaseException:
                        pass
        return owned

    def shutdown_unmount_all(self) -> None:
        """Synchronously close every mounted lifecycle before scope teardown."""

        self._assert_writer("shutdown-unmount widget tree")
        errors: list[BaseException] = []
        if self._config.scheduler is not None and self._hook_recovery_timer:
            self._config.scheduler.cancel(self._hook_recovery_timer)
            self._hook_recovery_timer = 0

        # Application shutdown may already have discarded accepted Internal
        # messages. Retain batches in the tree until finalization so detached
        # unmount lifecycles can still complete before their scopes disappear.
        active_batches = tuple(self._active_hook_batches)
        self._pending_hook_batches.clear()
        for batch in active_batches:
            if batch.finalized:
                continue
            for reference, kind in batch.deliveries[batch.next :]:
                widget = reference()
                if widget is None:
                    continue
                if kind != "unmount":
                    widget._dropped_hooks += 1
                    continue
                try:
                    widget._run_hook(kind)
                except BaseException as error:
                    errors.append(error)
            batch.next = len(batch.deliveries)
            self._finalize_hook_batch(batch, errors)

        while self._roots:
            owned = self._unmount(
                self._roots[-1].identifier,
                hooks_now=True,
                errors=errors,
                dispose_owned=False,
            )
            if owned is None:
                continue
            try:
                self.dispose(owned)
            except BaseExceptionGroup as group:
                errors.extend(group.exceptions)
            except BaseException as error:
                errors.append(error)
        if errors:
            raise BaseExceptionGroup("widget shutdown cleanup failed", errors)

    def reparent(self, widget: Widget, new_parent: Widget | None) -> bool:
        self._assert_writer("reparent mounted widget")
        if widget.tree is not self or not widget.mounted:
            raise WidgetError(
                f"widget.tree.reparent: widget {widget.identifier!r} is not "
                "mounted in this tree (AVUI-WID-003)"
            )
        if new_parent is not None and (
            new_parent.tree is not self or not new_parent.mounted
        ):
            raise WidgetError(
                "widget.tree.reparent: new parent is not mounted in this tree "
                "(AVUI-WID-003)"
            )
        if new_parent is widget or (
            new_parent is not None and new_parent._within_subtree(widget)
        ):
            raise WidgetError(
                f"widget.tree.reparent: cycle through {widget.identifier!r}"
            )
        if widget.parent is new_parent:
            return False

        target_prefix = (
            self.address_prefix
            if new_parent is None
            else new_parent._address_scope_prefix
        )
        if (
            widget._address_scope_prefix != self.address_prefix
            and widget._address_scope_prefix != target_prefix
        ):
            raise WidgetError(
                "widget.tree.reparent: an overlay-owned subtree cannot escape "
                "its address lifetime (AVUI-CTL-005)"
            )

        before = self._effective_visibility(widget)
        was_root = widget.parent is None
        becomes_root = new_parent is None
        self._overlay_roots.discard(widget.identifier)
        self._overlay_owners.pop(widget.identifier, None)
        if self.tag_index is not None:
            self.tag_index.notify_unmounted(widget)

        old_parent = widget._parent
        if old_parent is None:
            self._roots.remove(widget)
        else:
            old_parent._children.remove(widget)
            old_parent.on_children_changed()
        widget._parent = new_parent
        if new_parent is None:
            self._roots.append(widget)
        else:
            new_parent._children.append(widget)
            new_parent.on_children_changed()

        if self.tag_index is not None:
            self.tag_index.notify_mounted(widget)
        if self.style_engine is not None:
            self.style_engine.invalidate_tree()
        if self.pipeline is not None:
            if was_root and not becomes_root:
                self.pipeline.unmount(widget.identifier)
                self.pipeline.invalidate_all()
            elif not was_root and becomes_root:
                self.pipeline.mount_ref(widget.identifier, widget)
            else:
                self.pipeline.invalidate_all()
        self._sync_layout_root()
        self._sync_router_roots()
        self._post_visibility_edges(before)
        self.reevaluate_focus("widget-reparented")
        return True

    def dispose(self, widget: Widget) -> bool:
        if not isinstance(widget, Widget):
            raise TypeError("widget tree dispose requires a Widget")
        subtree = self._collect_subtree(widget)
        mounted = next(
            (
                candidate
                for candidate in subtree
                if candidate.lifecycle is Lifecycle.MOUNTED
            ),
            None,
        )
        if mounted is not None:
            raise WidgetError(
                f"widget.tree.dispose: widget {mounted.identifier!r} is mounted; "
                "unmount first (AVUI-WID-003)"
            )
        disposable = [
            candidate
            for candidate in reversed(subtree)
            if candidate.lifecycle is not Lifecycle.DISPOSED
        ]
        if not disposable:
            return False
        errors: list[BaseException] = []
        for candidate in disposable:
            try:
                if candidate._created:
                    candidate.on_dispose()
            except BaseException as error:
                errors.append(error)
            scope, candidate._scope = candidate._scope, None
            if scope is not None:
                try:
                    scope.cancel()
                    scope.teardown()
                except BaseException as error:
                    errors.append(error)
            candidate._lifecycle = Lifecycle.DISPOSED
        if errors:
            raise BaseExceptionGroup("widget subtree disposal failed", errors)
        return True

    def find(self, identifier: str) -> Widget | None:
        if not isinstance(identifier, str):
            raise TypeError("widget lookup identifier must be a string")
        claim = self._id_index.get(identifier)
        return None if claim is None else claim[0]

    def preorder(self) -> tuple[Widget, ...]:
        output: list[Widget] = []
        for root in self._roots:
            output.extend(self._collect_subtree(root))
        return tuple(output)

    def note_frame_committed(self) -> None:
        self._assert_writer("commit mounted widget frame state")
        hooks: list[tuple[Widget, str]] = []
        widgets = self._presented_preorder() if self._presentation_mode else self.preorder()
        for widget in widgets:
            if widget.mounted and not widget._ready_fired:
                widget._ready_fired = True
                hooks.append((widget, "ready"))
        self._post_hooks(hooks)

    def suspend_all(self) -> None:
        self._assert_writer("suspend mounted widget tree")
        self._post_hooks([(widget, "suspend") for widget in self.preorder()])

    def resume_all(self) -> None:
        self._assert_writer("resume mounted widget tree")
        self._post_hooks([(widget, "resume") for widget in self.preorder()])

    def _run_hooks_now(self, kind: str) -> None:
        errors: list[BaseException] = []
        for widget in self.preorder():
            try:
                widget._run_hook(kind)
            except BaseException as error:
                errors.append(error)
        if errors:
            raise BaseExceptionGroup(
                f"widget {kind} hooks failed",
                errors,
            )

    def suspend_all_now(self) -> None:
        self._assert_writer("suspend mounted widget tree immediately")
        self._run_hooks_now("suspend")

    def resume_all_now(self) -> None:
        self._assert_writer("resume mounted widget tree immediately")
        self._run_hooks_now("resume")

    def _prepare_hook_batch(self, hooks: Sequence[tuple[Widget, str]]) -> HookBatch:
        deliveries: list[tuple[weakref.ReferenceType[Widget], str]] = []
        for widget, kind in hooks:
            disposing = widget.lifecycle in {Lifecycle.DISPOSING, Lifecycle.DISPOSED}
            if (disposing and kind != "unmount") or widget.tree is None:
                widget._dropped_hooks += 1
                continue
            deliveries.append((weakref.ref(widget), kind))
        return HookBatch(deliveries)

    def _post_hooks(self, hooks: Sequence[tuple[Widget, str]]) -> None:
        batch = self._prepare_hook_batch(hooks)
        if batch.deliveries:
            self._post_hook_batch(batch)

    def _track_hook_batch(self, batch: HookBatch) -> None:
        if batch.tracked or batch.finalized:
            return
        batch.tracked = True
        self._active_hook_batches.append(batch)

    def _untrack_hook_batch(self, batch: HookBatch) -> None:
        if not batch.tracked:
            return
        batch.tracked = False
        self._active_hook_batches = [
            candidate
            for candidate in self._active_hook_batches
            if candidate is not batch
        ]

    def _post_hook_batch(self, batch: HookBatch) -> None:
        self._track_hook_batch(batch)
        if self._try_post_hook_batch(batch):
            return
        self._hook_queue_rejected += 1
        if self.queue.shutdown_admission:
            self._drop_hook_batch(batch)
            return
        if self._config.scheduler is not None:
            if len(self._pending_hook_batches) >= _WIDGET_HOOK_RECOVERY_BACKLOG:
                self._drop_hook_batch(batch)
                return
            self._pending_hook_batches.append(batch)
            self._arm_hook_recovery()
            return
        self._drop_hook_batch(batch)

    def _try_post_hook_batch(self, batch: HookBatch) -> bool:
        tree = weakref.ref(self)

        def deliver() -> None:
            owner = tree()
            if owner is None or owner._closed:
                return
            start = batch.next
            end = min(start + owner._HOOK_BATCH_SIZE, len(batch.deliveries))
            batch.next = end
            batch.delivering = True
            if end < len(batch.deliveries):
                owner._post_hook_batch(batch)
            errors: list[BaseException] = []
            for reference, kind in batch.deliveries[start:end]:
                widget = reference()
                if widget is not None:
                    try:
                        widget._run_hook(kind)
                    except BaseException as error:
                        errors.append(error)
            batch.delivering = False
            if batch.next >= len(batch.deliveries):
                owner._finalize_hook_batch(batch, errors)
            if len(errors) == 1:
                raise errors[0]
            if errors:
                raise BaseExceptionGroup("widget lifecycle cleanup failed", errors)

        result = self.queue.post(Message(Lane.INTERNAL, deliver))
        return result in {PostResult.ACCEPTED, PostResult.COALESCED}

    def _arm_hook_recovery(self) -> None:
        scheduler = self._config.scheduler
        if (
            scheduler is None
            or self._hook_recovery_timer
            or not self._pending_hook_batches
        ):
            return
        tree = weakref.ref(self)

        def recover() -> None:
            owner = tree()
            if owner is not None and not owner._closed:
                owner._recover_hook_batch()

        self._hook_recovery_timer = scheduler.call_later(
            WIDGET_HOOK_RECOVERY_MS,
            recover,
            self._active_parent_scope,
        )

    def _recover_hook_batch(self) -> None:
        self._hook_recovery_timer = 0
        if not self._pending_hook_batches:
            return
        batch = self._pending_hook_batches.popleft()
        if self._try_post_hook_batch(batch):
            self._hook_batches_recovered += 1
        else:
            self._hook_queue_rejected += 1
            if self.queue.shutdown_admission:
                self._drop_hook_batch(batch)
            else:
                self._pending_hook_batches.appendleft(batch)
        self._arm_hook_recovery()

    def _finalize_hook_batch(
        self, batch: HookBatch, errors: list[BaseException]
    ) -> None:
        if batch.finalized:
            return
        batch.finalized = True
        for root in batch.retired_roots:
            try:
                self.dispose(root)
            except BaseExceptionGroup as group:
                errors.extend(group.exceptions)
            except BaseException as error:
                errors.append(error)
        batch.retired_roots.clear()
        self._untrack_hook_batch(batch)

    def _drop_hook_batch(
        self, batch: HookBatch, *, finalize_retired: bool = True
    ) -> None:
        for reference, _kind in batch.deliveries[batch.next :]:
            widget = reference()
            if widget is not None:
                widget._dropped_hooks += 1
        batch.next = len(batch.deliveries)
        if finalize_retired and not batch.delivering:
            errors: list[BaseException] = []
            self._finalize_hook_batch(batch, errors)
            if errors:
                try:
                    self.diagnose(
                        "widget.tree: "
                        f"{len(errors)} dependent-overlay cleanup callback(s) "
                        "failed"
                    )
                except BaseException:
                    pass

    @staticmethod
    def _is_effectively_visible(widget: Widget) -> bool:
        current: Widget | None = widget
        while current is not None:
            if not current.mounted or current.visibility is not Visibility.VISIBLE:
                return False
            current = current.parent
        return True

    def _effective_visibility(self, root: Widget) -> tuple[tuple[Widget, bool], ...]:
        return tuple(
            (widget, self._is_effectively_visible(widget))
            for widget in self._collect_subtree(root)
        )

    def _post_visibility_edges(self, before: Sequence[tuple[Widget, bool]]) -> None:
        hooks: list[tuple[Widget, str]] = []
        for widget, was_visible in before:
            now_visible = self._is_effectively_visible(widget)
            if now_visible != was_visible:
                hooks.append((widget, "show" if now_visible else "hide"))
        self._post_hooks(hooks)

    def focus_state(self, widget: Widget) -> Focus:
        if self.focus_manager is not None:
            return self.focus_manager.focus_state(widget)
        provider = self._config.focus_state
        if provider is None:
            return Focus.UNFOCUSED
        state = provider(widget)
        if not isinstance(state, Focus):
            raise TypeError("widget focus-state provider must return Focus")
        return state

    def reevaluate_focus(self, reason: str) -> None:
        self._assert_writer("reevaluate mounted widget focus")
        if self.focus_manager is not None:
            self.focus_manager.reevaluate(reason)
        elif self._config.focus_reevaluate is not None:
            self._config.focus_reevaluate(reason)

    def mark_invalidated(self, widget: Widget, invalidation: InvalidationClass) -> None:
        self._assert_writer("invalidate mounted widget state")
        if widget.tree is not self:
            return
        if self._config.state_change_sink is not None:
            self._config.state_change_sink()
        if self._config.invalidation_sink is not None:
            self._config.invalidation_sink(
                invalidation.value.lower(), widget.identifier
            )
        if invalidation is InvalidationClass.SEMANTICS:
            return
        if invalidation is InvalidationClass.STYLE:
            if self.style_engine is not None:
                self.style_engine.invalidate_state(widget)
            if self.pipeline is not None:
                self.pipeline.invalidate(widget.frame_rect)
            return
        if invalidation is InvalidationClass.PAINT:
            if self.pipeline is not None:
                self.pipeline.invalidate(widget.frame_rect)
            return
        if self.pipeline is not None:
            self.pipeline.invalidate_all()

    def mark_paint_invalidated(self, widget: Widget, rect: Rect) -> None:
        self._assert_writer("invalidate mounted widget paint")
        if widget.tree is not self:
            return
        if self._config.invalidation_sink is not None:
            self._config.invalidation_sink("paint", widget.identifier)
        if widget.mounted and self.pipeline is not None:
            self.pipeline.invalidate(rect)

    def emit_widget_event(self, widget: Widget, type: str, payload: JsonValue) -> bool:
        factory = self._config.event_factory
        router = self._config.router
        if factory is None and router is None:
            return False
        if factory is not None:
            event = factory(type, deepcopy(payload), widget.address)
        else:
            assert router is not None
            event = router.emitter.emit(type, deepcopy(payload), widget.address)
        if not isinstance(event, Event):
            raise TypeError("widget event factory must return an Event")
        if self._config.event_sink is not None:
            self._config.event_sink(event)
        elif router is not None:
            router.dispatch(event, widget)
        return True

    def _sync_layout_root(self) -> None:
        pipeline = self.pipeline
        layout_engine = self._config.layout_engine
        if self._closed or pipeline is None or layout_engine is None:
            return
        base = next(iter(self.base_roots), None)
        desired_root = None if base is None else base.layout_node()
        desired_engine = None if base is None else layout_engine
        if self._pipeline_layout_relinquished:
            return
        if not self._pipeline_layout_owned:
            previous_root = pipeline.layout_root
            previous_engine = pipeline.layout_engine
            if previous_root is desired_root and previous_engine is desired_engine:
                self._pipeline_layout_relinquished = True
                return
            self._pipeline_previous_layout_root = previous_root
            self._pipeline_previous_layout_engine = previous_engine
            try:
                pipeline.set_layout_root(desired_root, desired_engine)
            finally:
                if (
                    pipeline.layout_root is desired_root
                    and pipeline.layout_engine is desired_engine
                ):
                    self._pipeline_layout_owned = True
                    self._pipeline_layout_root = desired_root
                    self._pipeline_layout_engine = desired_engine
                elif (
                    pipeline.layout_root is not previous_root
                    or pipeline.layout_engine is not previous_engine
                ):
                    self._pipeline_layout_relinquished = True
            return

        current_root = self._pipeline_layout_root
        current_engine = self._pipeline_layout_engine
        if (
            pipeline.layout_root is not current_root
            or pipeline.layout_engine is not current_engine
        ):
            internally_cleared = (
                current_root is not None
                and pipeline.layout_root is None
                and pipeline.layout_engine is None
                and all(
                    root.layout_node() is not current_root
                    for root in self.base_roots
                )
            )
            if not internally_cleared:
                self._pipeline_layout_owned = False
                self._pipeline_layout_relinquished = True
                return
            current_root = None
            current_engine = None
        if current_root is desired_root and current_engine is desired_engine:
            self._pipeline_layout_root = desired_root
            self._pipeline_layout_engine = desired_engine
            return
        try:
            pipeline.replace_layout_root_if(
                current_root,
                current_engine,
                desired_root,
                desired_engine,
            )
        finally:
            if (
                pipeline.layout_root is desired_root
                and pipeline.layout_engine is desired_engine
            ):
                self._pipeline_layout_root = desired_root
                self._pipeline_layout_engine = desired_engine
            elif (
                pipeline.layout_root is not current_root
                or pipeline.layout_engine is not current_engine
            ):
                self._pipeline_layout_owned = False
                self._pipeline_layout_relinquished = True

    def _sync_router_roots(self) -> None:
        if self._closed:
            return
        base = list(self.base_roots)
        overlays = list(self.overlay_roots)
        roots = tuple(base + overlays)
        router = self._config.router
        if router is not None:
            if not self._router_roots_relinquished:
                if not self._router_roots_owned:
                    previous = router.roots
                    self._router_previous_roots = previous
                    try:
                        router.set_roots(roots)
                    finally:
                        if router.roots is roots:
                            self._router_roots_owned = True
                            self._router_roots = roots
                        elif router.roots is not previous:
                            self._router_roots_relinquished = True
                elif router.roots is not self._router_roots:
                    self._router_roots_owned = False
                    self._router_roots_relinquished = True
                else:
                    current = self._router_roots
                    try:
                        router.replace_roots_if(current, roots)
                    finally:
                        if router.roots is roots:
                            self._router_roots = roots
                        elif router.roots is not current:
                            self._router_roots_owned = False
                            self._router_roots_relinquished = True
        if self._config.router_roots_sink is not None:
            self._config.router_roots_sink(roots)

    def _presentation_active(self, root_id: str) -> bool:
        if not self._presentation_mode:
            return True
        return self._root_presentations.get(root_id) == self._active_base_root

    def _presentation_root_for(self, widget: Widget) -> str:
        root = widget
        while root.parent is not None:
            root = root.parent
        return self._root_presentations.get(root.identifier, root.identifier)

    def _presented_preorder(self) -> tuple[Widget, ...]:
        output: list[Widget] = []
        for root in (*self.base_roots, *self.overlay_roots):
            output.extend(self._collect_subtree(root))
        return tuple(output)

    def _post_presentation_edge(self, root: Widget, kind: str) -> None:
        self._post_hooks(
            [
                (widget, kind)
                for widget in self._collect_subtree(root)
                if self._is_effectively_visible(widget)
            ]
        )

    def activate_view_root(
        self, identifier: str, view_scope: Scope, address_prefix: str
    ) -> bool:
        self._assert_writer("activate mounted view root")
        if not self._presentation_mode:
            raise WidgetError(
                "widget.tree.activate-view: tree has no presentation roots"
            )
        if (
            not isinstance(view_scope, Scope)
            or view_scope.kind is not ScopeKind.VIEW
            or view_scope.torn_down
            or view_scope.cancel_requested
            or not isinstance(address_prefix, str)
            or not address_prefix.startswith("avui://app/")
            or "/view/" not in address_prefix
            or not address_prefix.endswith("/widget/")
        ):
            raise WidgetError(
                "widget.tree.activate-view: requires a live View scope and "
                "canonical prefix"
            )
        root = self.find(identifier)
        if (
            root is None
            or root.parent is not None
            or identifier in self._overlay_roots
            or self._root_presentations.get(identifier) != identifier
        ):
            raise WidgetError(
                f"widget.tree.activate-view: unknown View root {identifier!r}"
            )
        if self._active_base_root == identifier:
            self._active_parent_scope = view_scope
            self._active_address_prefix = address_prefix
            return False
        old_base = self.base_roots
        old_overlays = self.overlay_roots
        if self.pipeline is not None:
            for old in reversed(old_overlays):
                self.pipeline.unmount(old.identifier)
            for old in old_base:
                self.pipeline.unmount(old.identifier)
        for old in reversed(old_overlays):
            self._post_presentation_edge(old, "hide")
        for old in old_base:
            self._post_presentation_edge(old, "hide")
        self._active_base_root = identifier
        self._active_parent_scope = view_scope
        self._active_address_prefix = address_prefix
        if self.pipeline is not None:
            for active_root in self.base_roots:
                self.pipeline.mount_ref(active_root.identifier, active_root)
            for overlay in self.overlay_roots:
                self.pipeline.mount_overlay_ref(
                    overlay.identifier,
                    overlay,
                    self._overlay_options[overlay.identifier],
                )
            self.pipeline.invalidate_all()
        self._sync_layout_root()
        self._sync_router_roots()
        for active_root in self.base_roots:
            self._post_presentation_edge(active_root, "show")
        for overlay in self.overlay_roots:
            self._post_presentation_edge(overlay, "show")
        return True

    def _restore_structural_associations(self) -> list[BaseException]:
        errors: list[BaseException] = []
        router = self._config.router
        router_owned, self._router_roots_owned = self._router_roots_owned, False
        router_roots, self._router_roots = self._router_roots, ()
        previous_roots, self._router_previous_roots = (
            self._router_previous_roots,
            (),
        )
        self._router_roots_relinquished = True
        if router is not None and router_owned:
            try:
                router.replace_roots_if(router_roots, previous_roots)
            except BaseException as error:
                errors.append(error)

        pipeline = self._config.pipeline
        layout_owned, self._pipeline_layout_owned = (
            self._pipeline_layout_owned,
            False,
        )
        layout_root, self._pipeline_layout_root = (
            self._pipeline_layout_root,
            None,
        )
        layout_engine, self._pipeline_layout_engine = (
            self._pipeline_layout_engine,
            None,
        )
        previous_layout_root, self._pipeline_previous_layout_root = (
            self._pipeline_previous_layout_root,
            None,
        )
        previous_layout_engine, self._pipeline_previous_layout_engine = (
            self._pipeline_previous_layout_engine,
            None,
        )
        self._pipeline_layout_relinquished = True
        if pipeline is not None and layout_owned:
            try:
                pipeline.replace_layout_root_if(
                    layout_root,
                    layout_engine,
                    previous_layout_root,
                    previous_layout_engine,
                )
            except BaseException as error:
                errors.append(error)
        return errors

    def _detach_service_callbacks(self) -> list[BaseException]:
        errors: list[BaseException] = []
        router = self._config.router
        focus_manager = self._config.focus_manager or (
            router.focus_manager if router is not None else None
        )
        command_registry = self._config.command_registry or (
            router.commands if router is not None else None
        )

        router_diagnostic, self._router_diagnostic_sink = (
            self._router_diagnostic_sink,
            None,
        )
        if router is not None and router_diagnostic is not None:
            try:
                router.clear_diagnostic_sink_if(router_diagnostic)
            except BaseException as error:
                errors.append(error)

        focus_delivery, self._focus_delivery = self._focus_delivery, None
        if focus_manager is not None and focus_delivery is not None:
            try:
                focus_manager.clear_delivery_if(focus_delivery)
            except BaseException as error:
                errors.append(error)

        focus_diagnostic, self._focus_diagnostic_sink = (
            self._focus_diagnostic_sink,
            None,
        )
        if focus_manager is not None and focus_diagnostic is not None:
            try:
                focus_manager.clear_diagnostic_sink_if(focus_diagnostic)
            except BaseException as error:
                errors.append(error)

        command_sink, self._command_event_sink = self._command_event_sink, None
        if command_registry is not None and command_sink is not None:
            try:
                command_registry.clear_event_sink_if(command_sink)
            except BaseException as error:
                errors.append(error)

        router_focus, self._router_focus_manager = (
            self._router_focus_manager,
            None,
        )
        if router is not None and router_focus is not None:
            try:
                router.clear_focus_manager_if(router_focus)
            except BaseException as error:
                errors.append(error)
        return errors

    def close(self) -> tuple[Widget, ...]:
        """Detach all roots and external observers without draining the queue."""

        self._assert_writer("close mounted widget tree")
        if self._closed:
            return ()
        self._closed = True
        errors: list[BaseException] = []
        detached: list[Widget] = []
        config = self._config
        if config.scheduler is not None and self._reduced_motion_observer:
            observer = self._reduced_motion_observer
            self._reduced_motion_observer = 0
            try:
                config.scheduler.remove_reduced_motion_observer(observer)
            except BaseException as error:
                errors.append(error)
        errors.extend(self._restore_structural_associations())
        if config.router_roots_sink is not None:
            try:
                config.router_roots_sink(())
            except BaseException as error:
                errors.append(error)
        # Overlays are mounted after their owners. Detach in reverse mount
        # order so close() can return every root to the caller instead of
        # treating a still-mounted dependent overlay as framework-retired.
        for root in tuple(reversed(self._roots)):
            try:
                # close() is a terminal boundary: run unmount hooks now so
                # widget-owned operations cancel before the tree-owned
                # export and audit services close below.  Queuing these
                # hooks would make them inert when the batches are dropped.
                owned = self._unmount(
                    root.identifier,
                    hooks_now=True,
                    errors=errors,
                    dispose_owned=False,
                )
            except BaseException as error:
                errors.append(error)
                continue
            if owned is not None:
                detached.append(owned)
        detached.reverse()
        if config.scheduler is not None and self._hook_recovery_timer:
            recovery_timer = self._hook_recovery_timer
            self._hook_recovery_timer = 0
            try:
                config.scheduler.cancel(recovery_timer)
            except BaseException as error:
                errors.append(error)
        for batch in tuple(self._active_hook_batches):
            try:
                self._drop_hook_batch(batch, finalize_retired=False)
            except BaseException as error:
                errors.append(error)
        self._pending_hook_batches.clear()
        self._active_hook_batches.clear()
        errors.extend(self._detach_service_callbacks())
        errors.extend(self._restore_pipeline_style_engine())
        owned_export, self._owned_export_service = self._owned_export_service, None
        owned_audit, self._owned_operator_audit = self._owned_operator_audit, None
        if owned_export is not None:
            try:
                owned_export.close()
            except BaseException as error:
                errors.append(error)
        if owned_audit is not None:
            try:
                owned_audit.close()
            except BaseException as error:
                errors.append(error)
        self._config = WidgetTreeConfig(config.queue)
        self._parent_scope = self._owned_view_scope
        self._active_parent_scope = self._owned_view_scope
        self._active_address_prefix = self._config.address_prefix
        self._active_base_root = ""
        self._root_scopes.clear()
        self._root_presentations.clear()
        self._overlay_options.clear()
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("widget tree close failed", errors)
        return tuple(detached)
