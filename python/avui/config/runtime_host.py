"""Complete Python declarative runtime host."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
import itertools
import os
from pathlib import Path
import secrets
import time
from typing import NoReturn
from urllib.parse import quote
import weakref

from avui.errors import AvuiError, ConfigurationError
from avui.backend import (
    AnsiVtConfig,
    Backend,
    CapabilityProfile,
    ColorLevel,
    DiscoveryOptions,
)
from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandRegistry,
    CommandResult,
    HandlerTier,
    KeyBinding,
    KeymapLayer,
)
from avui.control import (
    ApprovalRegistry,
    ApprovalTimeoutRule,
    ApprovalVerdict,
    AuditLog,
    CapabilityPolicyEngine,
    ControlDispatcher,
    DEFAULT_REMEMBERED_POLICY_TTL_MS,
    MAX_REMEMBERED_POLICY_TTL_MS,
    MIN_REMEMBERED_POLICY_TTL_MS,
    RememberedPolicyRegistry,
    RuntimeControlObjectResolver,
    RuntimeSnapshotRecord,
    SessionRegistry,
    SnapshotControlHooks,
    SnapshotControlService,
    SnapshotRestoreResult,
)
from avui.core import PersistenceField, Sensitivity
from avui.core.persistence import JsonValue, exact_json_value
from avui.events import ChannelHub, EventRouter
from avui.focus import FocusManager, ScopeConfig, SuspendedStack
from avui.input import make_chord
from avui.layout import LayoutEngine, LayoutEngineConfig, OscillationDiagnostic
from avui.persistence import (
    ApplicationRecorder,
    AuditSegmentStore,
    AuditStorageConfig,
    AuditStorageError,
    DEFAULT_MAX_WIDGET_STATE_BYTES,
    MINIMUM_MAX_WIDGET_STATE_BYTES,
    MultiInstancePolicy,
    ExportService,
    PersistenceObject,
    RedactionResult,
    Redactor,
    RestoreDiagnostic,
    RestoreDiagnosticCode,
    RestorePlan,
    SnapshotEnvelope,
    SnapshotSaveCoalescer,
    SnapshotSection,
    SnapshotStorageConfig,
    SnapshotStore,
    WidgetStateCaptureObject,
    WriteResult,
    capture_snapshot_section,
    capture_declared_fields,
    capture_widget_state_section,
)
from avui.render import DisplayList, FramePipeline, PipelineConfig
from avui.runtime import (
    AppState,
    Application,
    ApplicationWorkers,
    Event,
    EventEmitter,
    EventPhase,
    InterruptController,
    InterruptHooks,
    InterruptPolicyConfig,
    LifecycleNotification,
    PostResult,
    QueueOverflowDiagnostic,
    RuntimeSession,
    RuntimeSessionConfig,
    RuntimeSuspensionHooks,
    ThreadExecutor,
)
from avui.style import CompiledTheme, StyleEngine
from avui.tags import SelectionError, SelectionManager, TagIndex
from avui.widget import (
    ClipboardService,
    ConfirmationRequest,
    InvalidationClass,
    ItemRendererRegistry,
    ModalConfirmationService,
    SemanticTree,
    TextValidatorRegistry,
    Widget,
    WidgetRegistry,
    WidgetTree,
    WidgetTreeConfig,
)
from avui.widgets import (
    AgentCompletionRegistry,
    AgentComposer,
    AgentTaskActionService,
    ApprovalPreview,
    ApprovalPreviewKind,
    ApprovalPreviewService,
    CallbackComposerExternalEditor,
    CanvasRendererRegistry,
    ComposerExternalEditorService,
    DialogConfirmationService,
    DiffReviewActionService,
    PromptTemplateRegistry,
    ReplAdapterRegistry,
    AgentTranscript,
    SplitPane,
    Tabs,
    ToolActionService,
)

from .binding_runtime import RuntimeBindingGraph, instantiate_binding_graph
from .command_runtime import (
    RuntimeCommandGraph,
    RuntimeCommandServices,
    instantiate_command_graph,
)
from .construction import ConstructionPlan
from .model_runtime import RuntimeModelGraph, instantiate_model_graph
from .plain_render import (
    PlainRenderError,
    compile_initial_theme,
    selected_theme_path,
)
from .persistence_runtime import (
    RuntimeRestoreState,
    WidgetStateRestorePolicy,
    prepare_agent_session_restore,
    prepare_runtime_restore,
)
from .provider_runtime import (
    RuntimeProviderGraph,
    RuntimeProviderServices,
    instantiate_provider_graph,
)
from .source import SourceDocument, SourceLimits
from .theme_runtime import (
    ThemeFileWatcher,
    ThemeFileWatcherConfig,
    ThemeLoadOptions,
    format_theme_diagnostic,
    load_theme_file,
)
from .transform_runtime import RuntimeTransformGraph, instantiate_transform_graph
from .widget_runtime import (
    RuntimeView,
    RuntimeWidgetForest,
    core_widget_registry,
    instantiate_widget_forest,
)


class RuntimeHostError(ConfigurationError):
    """The declarative graph cannot enter or complete a live session."""

    def __init__(
        self,
        object_path: str,
        detail: str,
        *,
        environment_error: bool = False,
    ) -> None:
        message = "config.runtime-host"
        if object_path:
            message += f" at {object_path}"
        super().__init__(f"{message}: {detail}")
        self.object_path = object_path
        self.environment_error = environment_error


class _ControlObjectApprovalPreviewService(ApprovalPreviewService):
    def __init__(self, resolver: RuntimeControlObjectResolver) -> None:
        self._resolver = resolver

    def resolve(self, canonical_reference: str) -> ApprovalPreview | None:
        selected = self._resolver.get(canonical_reference)
        if selected is None:
            return None
        for key in ("unified_diff", "diff"):
            content = selected.state.get(key)
            if isinstance(content, str):
                return ApprovalPreview(
                    ApprovalPreviewKind.UNIFIED_DIFF,
                    "Proposed mutation",
                    content,
                )
        for key in ("preview", "text"):
            content = selected.state.get(key)
            if isinstance(content, str):
                return ApprovalPreview(
                    ApprovalPreviewKind.TEXT,
                    f"Preview of {selected.address}",
                    content,
                )
        import json

        return ApprovalPreview(
            ApprovalPreviewKind.TEXT,
            f"Preview of {selected.address}",
            json.dumps(selected.state, ensure_ascii=False, indent=2),
        )


@dataclass(frozen=True, slots=True)
class RuntimeHostConfig:
    view_id: str | None = None
    target_fps: int | None = None
    theme: str | None = None
    watch_theme: bool = True
    theme_poll_interval_ms: int = 250
    theme_source_limits: SourceLimits = SourceLimits()
    theme_executor: ThreadExecutor | None = None
    force_ascii: bool = False
    colors: str = "auto"
    clipboard_write: str | None = None
    activate_providers: bool = True
    strict_paint: bool = False
    session: RuntimeSessionConfig = RuntimeSessionConfig()
    widget_registry: WidgetRegistry | None = None
    provider_services: RuntimeProviderServices | None = None
    interrupt_policy: InterruptPolicyConfig | None = None
    persistence_enabled: bool | None = None
    state_path: Path | None = None
    persistence_instance_id: str | None = None
    persistence_redactor: Redactor | None = None
    persistence_widget_state: bool | None = None
    persistence_max_widget_state_bytes: int | None = None
    agent_session_id_factory: Callable[[], str] | None = None
    confirmation_service: ModalConfirmationService | None = None
    interrupt_status_hint: Callable[[str], None] | None = None
    suspension_activity: Callable[[], object] | None = None
    text_validator_registry: TextValidatorRegistry | None = None
    clipboard_service: ClipboardService | None = None
    item_renderer_registry: ItemRendererRegistry | None = None
    canvas_renderer_registry: CanvasRendererRegistry | None = None
    agent_completion_registry: AgentCompletionRegistry | None = None
    repl_adapter_registry: ReplAdapterRegistry | None = None
    prompt_template_registry: PromptTemplateRegistry | None = None
    composer_editor_activity: Callable[[str], str | None] | None = None
    tool_action_service: ToolActionService | None = None
    diff_review_action_service: DiffReviewActionService | None = None
    agent_task_action_service: AgentTaskActionService | None = None
    approval_trusted: bool = False
    approval_remembered_allowed: bool = False
    approval_preview_service: ApprovalPreviewService | None = None
    recording: ApplicationRecorder | None = None

    def __post_init__(self) -> None:
        if self.view_id is not None and not isinstance(self.view_id, str):
            raise TypeError("runtime host view ID must be a string or None")
        if self.target_fps is not None and (
            type(self.target_fps) is not int or not 1 <= self.target_fps <= 120
        ):
            raise ValueError("runtime host target FPS must be in [1, 120]")
        if self.theme is not None and not isinstance(self.theme, str):
            raise TypeError("runtime host theme must be a string or None")
        if type(self.watch_theme) is not bool:
            raise TypeError("runtime host theme watch flag must be a boolean")
        if (
            type(self.theme_poll_interval_ms) is not int
            or self.theme_poll_interval_ms <= 0
        ):
            raise ValueError("runtime host theme poll interval must be positive")
        if not isinstance(self.theme_source_limits, SourceLimits):
            raise TypeError("runtime host theme source limits have the wrong type")
        if self.theme_executor is not None and not isinstance(
            self.theme_executor, ThreadExecutor
        ):
            raise TypeError("runtime host theme executor has the wrong type")
        if type(self.force_ascii) is not bool:
            raise TypeError("runtime host force_ascii must be a boolean")
        if self.colors not in {"auto", "truecolor", "256", "16", "8", "mono"}:
            raise ValueError("runtime host colors has an unknown value")
        if self.clipboard_write is not None and self.clipboard_write not in {
            "off",
            "bounded",
        }:
            raise ValueError(
                "runtime host clipboard_write has an unknown value"
            )
        if type(self.activate_providers) is not bool:
            raise TypeError("runtime host provider activation must be a boolean")
        if type(self.strict_paint) is not bool:
            raise TypeError("runtime host strict_paint must be a boolean")
        if (
            type(self.approval_trusted) is not bool
            or type(self.approval_remembered_allowed) is not bool
        ):
            raise TypeError("runtime host approval trust settings must be booleans")
        if self.approval_remembered_allowed and not self.approval_trusted:
            raise ValueError(
                "runtime host remembered approvals require trusted posture"
            )
        if self.approval_preview_service is not None and not isinstance(
            self.approval_preview_service, ApprovalPreviewService
        ):
            raise TypeError(
                "runtime host approval preview service must be typed or None"
            )
        if self.recording is not None and not isinstance(
            self.recording, ApplicationRecorder
        ):
            raise TypeError("runtime host recording must be an ApplicationRecorder")
        if not isinstance(self.session, RuntimeSessionConfig):
            raise TypeError("runtime host session config has the wrong type")
        if self.widget_registry is not None and not isinstance(
            self.widget_registry, WidgetRegistry
        ):
            raise TypeError("runtime host widget registry has the wrong type")
        if self.provider_services is not None and not isinstance(
            self.provider_services, RuntimeProviderServices
        ):
            raise TypeError("runtime host provider services have the wrong type")
        if self.interrupt_policy is not None and not isinstance(
            self.interrupt_policy, InterruptPolicyConfig
        ):
            raise TypeError(
                "runtime host interrupt policy must be an InterruptPolicyConfig"
            )
        if (
            self.persistence_enabled is not None
            and type(self.persistence_enabled) is not bool
        ):
            raise TypeError(
                "runtime host persistence enablement must be boolean or None"
            )
        if self.state_path is not None and not isinstance(self.state_path, Path):
            raise TypeError("runtime host state path must be a Path or None")
        if self.persistence_instance_id is not None and (
            not isinstance(self.persistence_instance_id, str)
            or not self.persistence_instance_id
        ):
            raise TypeError(
                "runtime host persistence instance ID must be non-empty text or None"
            )
        if self.persistence_redactor is not None and not callable(
            self.persistence_redactor
        ):
            raise TypeError(
                "runtime host persistence redactor must be callable or None"
            )
        if (
            self.persistence_widget_state is not None
            and type(self.persistence_widget_state) is not bool
        ):
            raise TypeError(
                "runtime host widget-state capture switch must be boolean or None"
            )
        if self.persistence_max_widget_state_bytes is not None and (
            type(self.persistence_max_widget_state_bytes) is not int
            or self.persistence_max_widget_state_bytes < MINIMUM_MAX_WIDGET_STATE_BYTES
        ):
            raise ValueError(
                "runtime host widget-state byte ceiling must be an integer of "
                f"at least {MINIMUM_MAX_WIDGET_STATE_BYTES}"
            )
        if self.agent_session_id_factory is not None and not callable(
            self.agent_session_id_factory
        ):
            raise TypeError(
                "runtime host agent session ID factory must be callable or None"
            )
        if self.confirmation_service is not None and not isinstance(
            self.confirmation_service, ModalConfirmationService
        ):
            raise TypeError(
                "runtime host confirmation service must implement request/cancel"
            )
        if self.interrupt_status_hint is not None and not callable(
            self.interrupt_status_hint
        ):
            raise TypeError("runtime host interrupt status hint must be callable")
        if self.suspension_activity is not None and not callable(
            self.suspension_activity
        ):
            raise TypeError("runtime host suspension activity must be callable")
        services: tuple[tuple[str, object | None, type[object]], ...] = (
            (
                "text validator registry",
                self.text_validator_registry,
                TextValidatorRegistry,
            ),
            ("clipboard service", self.clipboard_service, ClipboardService),
            (
                "item renderer registry",
                self.item_renderer_registry,
                ItemRendererRegistry,
            ),
            (
                "canvas renderer registry",
                self.canvas_renderer_registry,
                CanvasRendererRegistry,
            ),
            (
                "agent completion registry",
                self.agent_completion_registry,
                AgentCompletionRegistry,
            ),
            (
                "REPL adapter registry",
                self.repl_adapter_registry,
                ReplAdapterRegistry,
            ),
            (
                "prompt template registry",
                self.prompt_template_registry,
                PromptTemplateRegistry,
            ),
            ("tool action service", self.tool_action_service, ToolActionService),
            (
                "diff review action service",
                self.diff_review_action_service,
                DiffReviewActionService,
            ),
            (
                "agent task action service",
                self.agent_task_action_service,
                AgentTaskActionService,
            ),
        )
        for name, service, expected in services:
            if service is not None and not isinstance(service, expected):
                raise TypeError(f"runtime host {name} has the wrong type")
        if self.composer_editor_activity is not None and not callable(
            self.composer_editor_activity
        ):
            raise TypeError("runtime host composer editor activity must be callable")


def _fail(
    object_path: str,
    detail: str,
    *,
    environment_error: bool = False,
) -> NoReturn:
    raise RuntimeHostError(
        object_path,
        detail,
        environment_error=environment_error,
    )


def _application_value(plan: ConstructionPlan, member: str) -> str:
    application = plan.value.get("application")
    value = application.get(member) if isinstance(application, dict) else None
    if not isinstance(value, str) or not value:
        _fail(f"/application/{member}", "expected a non-empty string")
    return value


def _target_fps(plan: ConstructionPlan, override: int | None) -> int:
    if override is not None:
        return override
    settings = plan.value.get("effective_settings")
    if not isinstance(settings, dict):
        _fail("/effective_settings", "expected an object")
    value = settings.get("target_fps")
    if type(value) is not int or not 1 <= value <= 120:
        _fail(
            "/effective_settings/target_fps",
            "expected an integer in [1, 120]",
        )
    return value


def _clipboard_write(plan: ConstructionPlan, override: str | None) -> str:
    """Resolve the bounded clipboard-write setting (BCK-020, D19.6)."""

    if override is not None:
        return override
    settings = plan.value.get("effective_settings")
    if not isinstance(settings, dict):
        return "off"
    value = settings.get("clipboard_write", "off")
    if value not in ("off", "bounded"):
        _fail(
            "/effective_settings/clipboard_write",
            "expected 'off' or 'bounded'",
        )
    return "off" if value == "off" else "bounded"


def _interrupt_policy(
    plan: ConstructionPlan,
    override: InterruptPolicyConfig | None,
) -> InterruptPolicyConfig:
    if override is not None:
        return override
    settings = plan.value.get("effective_settings")
    if not isinstance(settings, dict):
        _fail("/effective_settings", "expected an object")
    selected = settings.get("interrupt")
    if selected is None:
        return InterruptPolicyConfig()
    if not isinstance(selected, dict):
        _fail("/effective_settings/interrupt", "expected an object")
    defaults = InterruptPolicyConfig()

    def boolean(name: str, fallback: bool) -> bool:
        value = selected.get(name, fallback)
        if type(value) is not bool:
            _fail(f"/effective_settings/interrupt/{name}", "expected a boolean")
        return value

    def text(name: str, fallback: str) -> str:
        value = selected.get(name, fallback)
        if not isinstance(value, str):
            _fail(f"/effective_settings/interrupt/{name}", "expected a string")
        return value

    window = selected.get("double_press_window_ms", defaults.double_press_window_ms)
    if type(window) is not int:
        _fail(
            "/effective_settings/interrupt/double_press_window_ms",
            "expected an integer",
        )
    try:
        return InterruptPolicyConfig(
            enabled=boolean("enabled", defaults.enabled),
            double_press_window_ms=window,
            idle_hint=text("idle_hint", defaults.idle_hint),
            confirmation_prompt=text(
                "confirmation_prompt", defaults.confirmation_prompt
            ),
            last_resort_shutdown_when_confirmation_unavailable=boolean(
                "last_resort_shutdown_when_confirmation_unavailable",
                defaults.last_resort_shutdown_when_confirmation_unavailable,
            ),
        )
    except (TypeError, ValueError) as error:
        _fail("/effective_settings/interrupt", str(error))


def _selected_view(forest: RuntimeWidgetForest, selected: str | None) -> RuntimeView:
    if not forest.views:
        _fail("/views", "constructed widget forest has no views")
    identifier = forest.views[0].id if selected is None else selected
    view = forest.find_view(identifier)
    if view is None:
        _fail("/runtime/view", f"unknown selected view {identifier!r}")
    if len(view.roots) != 1:
        _fail(
            f"/views/{identifier}/roots",
            "interactive view must contain exactly one root",
        )
    return view


def _color_level(spelling: str) -> ColorLevel | None:
    return {
        "auto": None,
        "truecolor": ColorLevel.TRUECOLOR,
        "256": ColorLevel.COLORS_256,
        "16": ColorLevel.COLORS_16,
        "8": ColorLevel.COLORS_8,
        "mono": ColorLevel.MONO,
    }[spelling]


_PERSISTENCE_INSTANCE_SEQUENCE = itertools.count(1)
_SNAPSHOT_SEQUENCE = itertools.count(1)


def _valid_agent_session_id(value: object) -> bool:
    if not isinstance(value, str) or not value or "\0" in value:
        return False
    try:
        return len(value.encode("utf-8")) <= 256
    except UnicodeError:
        return False


def _new_agent_session_id(factory: Callable[[], str] | None) -> str:
    identifier = "sess_" + secrets.token_urlsafe(24) if factory is None else factory()
    if not _valid_agent_session_id(identifier):
        _fail(
            "/runtime/agent-session/id",
            "session ID factory must return non-empty bounded UTF-8 text",
        )
    assert isinstance(identifier, str)
    return identifier


def _persistence_enabled(plan: ConstructionPlan, override: bool | None) -> bool:
    if override is not None:
        return override
    settings = plan.value.get("effective_settings")
    if not isinstance(settings, dict):
        return True
    selected = settings.get("persist", True)
    if type(selected) is not bool:
        _fail("/effective_settings/persist", "expected a boolean")
    return selected


def _approval_settings(plan: ConstructionPlan) -> dict[str, object] | None:
    settings = plan.value.get("effective_settings")
    if not isinstance(settings, dict):
        return None
    approvals = settings.get("approvals")
    if approvals is None:
        return None
    if not isinstance(approvals, dict):
        _fail("/effective_settings/approvals", "expected an object")
    return approvals


def _approval_policy_configured(
    plan: ConstructionPlan, config: RuntimeHostConfig
) -> bool:
    return config.approval_remembered_allowed or _approval_settings(plan) is not None


def _remembered_approvals_enabled(
    plan: ConstructionPlan, config: RuntimeHostConfig
) -> bool:
    approvals = _approval_settings(plan)
    remembered = None if approvals is None else approvals.get("remembered")
    if remembered is not None and type(remembered) is not bool:
        _fail("/effective_settings/approvals/remembered", "expected a boolean")
    return config.approval_trusted and (
        config.approval_remembered_allowed or remembered is True
    )


def _remembered_approval_ttl_ms(plan: ConstructionPlan) -> int:
    approvals = _approval_settings(plan)
    selected = (
        DEFAULT_REMEMBERED_POLICY_TTL_MS
        if approvals is None
        else approvals.get("remembered_ttl_ms", DEFAULT_REMEMBERED_POLICY_TTL_MS)
    )
    if type(selected) is not int:
        _fail("/effective_settings/approvals/remembered_ttl_ms", "expected an integer")
    if not MIN_REMEMBERED_POLICY_TTL_MS <= selected <= MAX_REMEMBERED_POLICY_TTL_MS:
        _fail(
            "/effective_settings/approvals/remembered_ttl_ms",
            "outside the supported range",
        )
    return selected


def _approval_timeout_rules(
    plan: ConstructionPlan, config: RuntimeHostConfig
) -> dict[str, ApprovalTimeoutRule]:
    approvals = _approval_settings(plan)
    timeouts = None if approvals is None else approvals.get("timeouts")
    if timeouts is None:
        return {}
    if not isinstance(timeouts, dict):
        _fail("/effective_settings/approvals/timeouts", "expected an object")
    result: dict[str, ApprovalTimeoutRule] = {}
    for request_class, value in timeouts.items():
        if request_class.startswith("x-"):
            continue
        object_path = f"/effective_settings/approvals/timeouts/{request_class}"
        if not isinstance(value, dict):
            _fail(object_path, "expected an object")
        timeout_ms = value.get("timeout_ms")
        on_timeout = value.get("on_timeout")
        if type(timeout_ms) is not int or not isinstance(on_timeout, str):
            _fail(object_path, "requires integer timeout_ms and string on_timeout")
        if on_timeout == "deny":
            default = ApprovalVerdict.DENY
        elif on_timeout == "allow":
            if not config.approval_trusted:
                _fail(f"{object_path}/on_timeout", "allow requires trusted posture")
            default = ApprovalVerdict.ALLOW
        else:
            _fail(f"{object_path}/on_timeout", "expected 'deny' or 'allow'")
        try:
            result[request_class] = ApprovalTimeoutRule(timeout_ms, default)
        except (TypeError, ValueError) as error:
            _fail(object_path, str(error))
    return result


def _agent_model_provider_refs(plan: ConstructionPlan) -> frozenset[str]:
    declarations = plan.value.get("declarations", {})
    if not isinstance(declarations, dict):
        _fail("/declarations", "expected an object")
    providers = declarations.get("providers", {})
    if not isinstance(providers, dict):
        _fail("/declarations/providers", "expected an object")
    return frozenset(f"provider:{identifier}" for identifier in providers)


def _declared_agent_model_settings(plan: ConstructionPlan) -> dict[str, JsonValue]:
    settings = plan.value.get("effective_settings", {})
    if not isinstance(settings, dict):
        _fail("/effective_settings", "expected an object")
    raw = settings.get("agent_model")
    if raw is None:
        return {"provider": None, "parameters": {}}
    if (
        not isinstance(raw, dict)
        or any(
            key not in {"provider", "parameters"} and not key.startswith("x-")
            for key in raw
        )
        or not isinstance(raw.get("provider"), str)
    ):
        _fail("/effective_settings/agent_model", "has an invalid shape")
    parameters = raw.get("parameters", {})
    if not isinstance(parameters, dict) or len(parameters) > 128:
        _fail(
            "/effective_settings/agent_model/parameters",
            "must be an object with at most 128 fields",
        )
    provider = raw["provider"]
    if provider not in _agent_model_provider_refs(plan):
        _fail(
            "/effective_settings/agent_model/provider",
            f"unknown configured provider {provider!r}",
        )
    selected = exact_json_value(parameters, context="agent model parameter defaults")
    assert isinstance(selected, dict)
    return {"provider": provider, "parameters": selected}


def _agent_parameter_matches(value: JsonValue, default: JsonValue) -> bool:
    if default is None:
        return True
    if type(default) is bool:
        return type(value) is bool
    if type(default) in {int, float}:
        return type(value) in {int, float}
    if isinstance(default, str):
        return isinstance(value, str)
    if isinstance(default, list):
        return isinstance(value, list)
    if isinstance(default, dict):
        return isinstance(value, dict) and all(
            key in default and _agent_parameter_matches(member, default[key])
            for key, member in value.items()
        )
    return False


def _normalize_agent_model_settings(
    plan: ConstructionPlan, value: object
) -> dict[str, JsonValue]:
    selected = exact_json_value(value, context="agent model settings")
    if (
        not isinstance(selected, dict)
        or set(selected) != {"provider", "parameters"}
        or not isinstance(selected["parameters"], dict)
        or len(selected["parameters"]) > 128
    ):
        raise ValueError("agent model settings have an invalid shape")
    default = _declared_agent_model_settings(plan)
    provider = selected["provider"]
    if provider is None:
        if default["provider"] is not None or selected["parameters"]:
            raise ValueError("agent model settings require a configured provider")
        return {"provider": None, "parameters": {}}
    if not isinstance(provider, str) or provider not in _agent_model_provider_refs(
        plan
    ):
        raise ValueError(
            f"agent model settings reference unknown provider {provider!r}"
        )
    defaults = default["parameters"]
    parameters = selected["parameters"]
    assert isinstance(defaults, dict)
    assert isinstance(parameters, dict)
    if not all(
        key in defaults and _agent_parameter_matches(member, defaults[key])
        for key, member in parameters.items()
    ):
        raise ValueError("agent model parameters do not match current configuration")
    merged = deepcopy(defaults)
    merged.update(deepcopy(parameters))
    return {"provider": provider, "parameters": merged}


def _persistence_storage_config(
    plan: ConstructionPlan,
    config: RuntimeHostConfig,
    document: SourceDocument,
    config_path: Path,
) -> SnapshotStorageConfig:
    declared = plan.value.get("persistence", {})
    if not isinstance(declared, dict):
        _fail("/persistence", "expected an object")
    state_path = config.state_path
    if state_path is None:
        spelling = declared.get("path")
        if spelling is not None:
            if not isinstance(spelling, str):
                _fail("/persistence/path", "expected a string")
            selected = Path(spelling)
            source = document.location_for("/persistence/path").file
            base = (
                Path(source).parent
                if source and not source.startswith("<")
                else config_path.resolve(strict=False).parent
            )
            state_path = selected if selected.is_absolute() else base / selected
    maximum = declared.get("max_size_bytes", 16 * 1024 * 1024)
    if type(maximum) is not int:
        _fail("/persistence/max_size_bytes", "expected an integer")
    multi_spelling = declared.get("multi_instance", "disable")
    if not isinstance(multi_spelling, str):
        _fail("/persistence/multi_instance", "expected a string")
    try:
        multi_instance = MultiInstancePolicy(multi_spelling)
    except ValueError as error:
        _fail(
            "/persistence/multi_instance",
            "expected 'disable' or 'per-instance'",
        )
        raise AssertionError("unreachable") from error
    instance_id = config.persistence_instance_id or (
        f"runtime-{os.getpid()}-{next(_PERSISTENCE_INSTANCE_SEQUENCE)}"
    )
    try:
        return SnapshotStorageConfig(
            _application_value(plan, "id"),
            instance_id,
            state_path,
            multi_instance,
            maximum,
        )
    except (TypeError, ValueError) as error:
        _fail("/persistence", str(error), environment_error=True)


def _persistence_write_interval_ms(plan: ConstructionPlan) -> int:
    declared = plan.value.get("persistence", {})
    if not isinstance(declared, dict):
        _fail("/persistence", "expected an object")
    value = declared.get("write_interval", 5.0)
    if type(value) not in {int, float}:
        _fail("/persistence/write_interval", "expected a number")
    milliseconds = float(value) * 1000.0
    if not 1000.0 <= milliseconds < 2**63:
        _fail("/persistence/write_interval", "outside the supported range")
    return int(milliseconds)


def _widget_state_policy(
    plan: ConstructionPlan, config: RuntimeHostConfig
) -> WidgetStateRestorePolicy:
    """Resolve the ``persistence.widget_state`` application switch."""

    declared = plan.value.get("persistence", {})
    if not isinstance(declared, dict):
        _fail("/persistence", "expected an object")
    spelling = declared.get("widget_state")
    if spelling is not None and spelling not in {"off", "capture"}:
        _fail("/persistence/widget_state", "expected 'off' or 'capture'")
    enabled = spelling == "capture" if spelling is not None else False
    if config.persistence_widget_state is not None:
        enabled = config.persistence_widget_state
    declared_ceiling = declared.get("max_widget_state_bytes")
    if declared_ceiling is not None:
        if type(declared_ceiling) is not int:
            _fail("/persistence/max_widget_state_bytes", "expected an integer")
        if declared_ceiling < MINIMUM_MAX_WIDGET_STATE_BYTES:
            _fail(
                "/persistence/max_widget_state_bytes",
                f"must be at least {MINIMUM_MAX_WIDGET_STATE_BYTES}",
            )
    maximum = (
        declared_ceiling
        if declared_ceiling is not None
        else DEFAULT_MAX_WIDGET_STATE_BYTES
    )
    if config.persistence_max_widget_state_bytes is not None:
        maximum = config.persistence_max_widget_state_bytes
    try:
        return WidgetStateRestorePolicy(enabled, maximum)
    except (TypeError, ValueError) as error:
        _fail("/persistence/widget_state", str(error))
        raise AssertionError("unreachable") from error


def _application_version(plan: ConstructionPlan) -> str:
    application = plan.value.get("application")
    if not isinstance(application, dict):
        _fail("/application", "expected an object")
    version = application.get("version", "0.0.0")
    if not isinstance(version, str) or not version:
        _fail("/application/version", "expected non-empty text")
    return version


def _exclude_sensitive(
    _context: object,
    _value: object,
) -> RedactionResult:
    return RedactionResult.exclude()


def make_terminal_backend(
    application: Application,
    colors: str = "auto",
    clipboard_write: str = "off",
) -> Backend:
    """Create the inert platform terminal backend for one application."""

    if not isinstance(application, Application):
        raise TypeError("terminal backend construction requires an Application")
    if clipboard_write not in ("off", "bounded"):
        _fail(
            "/runtime/backend",
            "clipboard_write must be 'off' or 'bounded'",
        )
    config = AnsiVtConfig(
        discovery=DiscoveryOptions(color_level_override=_color_level(colors)),
        clipboard_write=clipboard_write,
    )
    if os.name == "posix":
        from avui.backend import make_posix_terminal_backend

        return make_posix_terminal_backend(
            config,
            clock=application.clock,
            seq_source=application.next_sequence,
        )
    if os.name == "nt":
        from avui.backend import make_windows_terminal_backend

        return make_windows_terminal_backend(
            config,
            clock=application.clock,
            seq_source=application.next_sequence,
        )
    _fail(
        "/runtime/backend",
        f"interactive terminals are unsupported on platform {os.name!r}",
        environment_error=True,
    )


def _default_suspension_activity() -> None:
    if os.name == "nt":
        import subprocess

        command_interpreter = os.environ.get("COMSPEC")
        if not command_interpreter:
            _fail(
                "/runtime/suspension",
                "COMSPEC is unavailable; configure suspension_activity",
                environment_error=True,
            )
        try:
            subprocess.run([command_interpreter], check=False)
        except OSError as error:
            raise RuntimeHostError(
                "/runtime/suspension",
                f"failed to launch COMSPEC: {error}",
                environment_error=True,
            ) from error
        return
    if os.name == "posix":
        import signal

        if hasattr(signal, "SIGTSTP"):
            signal.raise_signal(signal.SIGTSTP)
            return
    _fail(
        "/runtime/suspension",
        f"process suspension is unavailable on platform {os.name!r}; "
        "configure suspension_activity",
        environment_error=True,
    )


class DeclarativeRuntimeHost:
    """Own a fully connected declarative graph and terminal session."""

    def __init__(
        self,
        plan: ConstructionPlan,
        document: SourceDocument,
        config_path: Path,
        config: RuntimeHostConfig | None = None,
        backend: Backend | None = None,
    ) -> None:
        self._closed = False
        try:
            self._initialize(plan, document, config_path, config, backend)
        except BaseException as construction_error:
            cleanup_errors = self._unwind_failed_construction()
            if cleanup_errors:
                raise BaseExceptionGroup(
                    "declarative runtime construction cleanup failed",
                    [construction_error, *cleanup_errors],
                ) from None
            raise

    def _initialize(
        self,
        plan: ConstructionPlan,
        document: SourceDocument,
        config_path: Path,
        config: RuntimeHostConfig | None = None,
        backend: Backend | None = None,
    ) -> None:
        if not isinstance(plan, ConstructionPlan):
            raise TypeError("runtime host requires a ConstructionPlan")
        if not isinstance(document, SourceDocument):
            raise TypeError("runtime host requires a SourceDocument")
        if not isinstance(config_path, Path):
            raise TypeError("runtime host config path must be a Path")
        self.plan = plan
        self.document = document
        self.config_path = config_path
        self.config = config or RuntimeHostConfig()
        if not isinstance(self.config, RuntimeHostConfig):
            raise TypeError("runtime host config has the wrong type")
        self.application = Application(_application_value(plan, "id"))
        self.workers = ApplicationWorkers(self.application)
        self.backend = backend or make_terminal_backend(
            self.application,
            self.config.colors,
            _clipboard_write(self.plan, self.config.clipboard_write),
        )
        if not isinstance(self.backend, Backend):
            raise TypeError("runtime host backend has the wrong type")
        self.diagnostics: list[str] = []
        self.control_snapshots: list[RuntimeSnapshotRecord] = []
        self._retained_snapshots: list[tuple[SnapshotEnvelope, str]] = []
        self._restore_generation = 0
        self.snapshot_control: SnapshotControlService | None = None
        self.persistence_store: SnapshotStore | None = None
        self.audit_store: AuditSegmentStore | None = None
        self.persistence_coalescer: SnapshotSaveCoalescer | None = None
        self._persistence_timer = 0
        self._last_persistence_fields: dict[str, object] | None = None
        self._last_agent_profile_fields: dict[str, object] | None = None
        self._shutdown_snapshot: SnapshotEnvelope | None = None
        self._persistence_tracking = False
        self._loaded_persistence_snapshot: SnapshotEnvelope | None = None
        self._retained_agent_session_fields: dict[str, object] = {}
        self._agent_session_id = ""
        self._agent_session_created_ms = 0
        self._agent_model_default = _declared_agent_model_settings(plan)
        self._agent_model_settings = deepcopy(self._agent_model_default)
        self.widget_registry = (
            core_widget_registry()
            if self.config.widget_registry is None
            else self.config.widget_registry
        )
        self._widget_state_policy = _widget_state_policy(plan, self.config)
        self._widget_state_section: SnapshotSection | None = None
        self._last_widget_state_fields: dict[str, object] | None = None
        self.persistence_state: RuntimeRestoreState = prepare_runtime_restore(
            plan,
            None,
            registry=self.widget_registry,
            widget_state=self._widget_state_policy,
        )
        self._initialize_persistence()
        self._initialize_agent_session()
        self._closed = False
        self._hooks: list[int] = []
        self._host_keymap_bindings: list[int] = []
        self._application_command_handlers: list[int] = []
        self._recording_subscriptions: list[int] = []
        self._lifecycle_observer = 0
        self._view_event_observer = 0
        self._queue_overflow_observer = 0
        self._router_view_id_provider: Callable[[], str] | None = None
        self._layout_oscillation_sink: (
            Callable[[OscillationDiagnostic], None] | None
        ) = None
        self._layout_collapse_sink: Callable[[str, int], None] | None = None
        self._host_focus_delivery: Callable[[Event, object | None], bool] | None = None
        self._host_command_event_sink: Callable[[Event], None] | None = None
        self._mounted_root_id = ""
        self._mounted_root_ids: dict[str, str] = {}
        self._confirmation_attached = False
        self._suspended_focus: SuspendedStack | None = None
        self._view_focus: dict[str, SuspendedStack] = {}
        self._widgets_suspended = False
        self.command_graph: RuntimeCommandGraph | None = None
        injected_provider_services = (
            self.config.provider_services or RuntimeProviderServices()
        )
        configured_channels = injected_provider_services.factories.channel_hub
        self.channels = (
            ChannelHub() if configured_channels is None else configured_channels
        )

        self.emitter = EventEmitter(
            self.application.next_sequence,
            self.application.clock,
            "runtime:declarative-host",
        )
        self.commands = CommandRegistry(self.emitter)
        self.focus = FocusManager(self.emitter)
        self.router = EventRouter(self.emitter, self.commands)
        self._queue_overflow_observer = self.application.queue.add_overflow_observer(
            self._publish_queue_overflow
        )

        def observe_lifecycle(note: LifecycleNotification) -> None:
            self._publish_direct(
                self.emitter.emit(
                    "app.lifecycle.changed",
                    {
                        "from": note.from_state.value,
                        "to": note.to_state.value,
                        "reason": note.reason,
                        "lifecycle_sequence": note.sequence,
                    },
                    (f"avui://app/{quote(self.application.app_id, safe='-._~')}"),
                )
            )

        self._lifecycle_observer = self.application.add_lifecycle_observer(
            observe_lifecycle
        )

        self.models: RuntimeModelGraph = instantiate_model_graph(plan, self.application)
        self.forest: RuntimeWidgetForest = instantiate_widget_forest(
            plan,
            registry=self.widget_registry,
            models=self.models.registry,
            builder_persistence=self.persistence_state.plan.builder_values,
        )
        self.view = _selected_view(self.forest, self.config.view_id)
        self._router_view_id_provider = lambda: self.view.id
        self.router.set_view_id_provider(self._router_view_id_provider)
        for declared_view in self.forest.views:
            self.application.views.add(declared_view.id)

        def observe_view_state(event: Event) -> None:
            self._publish_direct(event)

        self._view_event_observer = self.application.views.add_event_observer(
            observe_view_state
        )

        self.tags = TagIndex()
        for identifier in self.forest.widget_ids:
            widget = self.forest.find(identifier)
            if widget is None or not self.tags.types.register_type(widget.type_name):
                _fail("/widgets", f"cannot register widget type for {identifier!r}")
        self.transforms: RuntimeTransformGraph = instantiate_transform_graph(plan)
        factories = replace(
            injected_provider_services.factories,
            channel_hub=self.channels,
            tag_types=self.tags.types,
        )
        self.provider_services = RuntimeProviderServices(
            registry=injected_provider_services.registry,
            factories=factories,
        )
        self.providers: RuntimeProviderGraph = instantiate_provider_graph(
            plan, self.application, self.provider_services
        )

        async def run_provider_blocking(work: Callable[[], object]) -> object:
            return await self.workers.run_blocking(work)

        self.providers.manager._install_async_blocking_runner(run_provider_blocking)

        def observe_provider_state(event: Event) -> None:
            self._publish_direct(event)

        self.providers.manager.set_state_observer(observe_provider_state)
        self.bindings: RuntimeBindingGraph = instantiate_binding_graph(
            plan,
            self.application,
            self.models.registry,
            self.forest,
            self.providers.manager,
            self.transforms.registry,
        )
        if self.config.recording is not None:
            recorder = self.config.recording

            def record_provider_sample(sample: object) -> None:
                from avui.data import Sample

                if not isinstance(sample, Sample):
                    raise TypeError("provider manager delivered a non-Sample value")
                recorder.capture_provider(sample)

            for provider_id in self.providers.provider_order:
                self._recording_subscriptions.append(
                    self.providers.manager.subscribe(
                        provider_id,
                        record_provider_sample,
                    )
                )

        self.theme_path = selected_theme_path(
            document,
            config_path,
            self.config.theme,
        )
        self._initial_theme_fingerprint = 0
        if self.theme_path is not None:
            loaded_theme = load_theme_file(
                self.theme_path,
                self.tags.types,
                ThemeLoadOptions(
                    self.config.theme_source_limits,
                    self.config.force_ascii,
                ),
            )
            if not loaded_theme.ok or loaded_theme.theme is None:
                detail = next(
                    (
                        format_theme_diagnostic(item)
                        for item in loaded_theme.diagnostics
                        if item.severity.value == "error"
                    ),
                    "theme did not compile",
                )
                raise RuntimeHostError(
                    "/runtime/theme",
                    detail,
                    environment_error=loaded_theme.environment_error,
                )
            compiled_theme = loaded_theme.theme
            self._initial_theme_fingerprint = loaded_theme.source_fingerprint
        else:
            try:
                compiled_theme = compile_initial_theme(
                    document,
                    config_path,
                    self.config.theme,
                    self.config.force_ascii,
                    self.tags,
                )
            except PlainRenderError as error:
                raise RuntimeHostError(
                    "/runtime/theme",
                    str(error),
                    environment_error=error.environment_error,
                ) from error
        self.style_engine = StyleEngine(compiled_theme, CapabilityProfile())
        self.pipeline = FramePipeline(
            self.backend,
            self.application.clock,
            PipelineConfig(
                target_fps=_target_fps(plan, self.config.target_fps),
                strict_paint=self.config.strict_paint,
            ),
        )
        self.layout_engine = LayoutEngine(LayoutEngineConfig(min_size=None))
        self._layout_oscillation_sink = self._publish_layout_oscillation
        self.layout_engine.set_oscillation_sink(self._layout_oscillation_sink)
        self._layout_collapse_sink = self._publish_widget_collapsed
        self.layout_engine.set_collapse_sink(self._layout_collapse_sink)
        self.theme_watcher: ThemeFileWatcher | None = None
        view_scope = self.application.views.lifecycle_scope(self.view.id)
        address_prefix = (
            f"avui://app/{quote(self.application.app_id, safe='-._~')}"
            f"/view/{quote(self.view.id, safe='-._~')}/widget/"
        )
        self.confirmations: ModalConfirmationService = (
            self.config.confirmation_service or DialogConfirmationService()
        )
        self.composer_external_editor: ComposerExternalEditorService | None = None
        if self.config.composer_editor_activity is not None:
            self.composer_external_editor = CallbackComposerExternalEditor(
                self._edit_composer_draft
            )
        self.exports = ExportService()
        self.control_audit = self._initialize_control_audit()
        self.tree = WidgetTree(
            WidgetTreeConfig(
                self.application.queue,
                tag_index=self.tags,
                style_engine=self.style_engine,
                pipeline=self.pipeline,
                layout_engine=self.layout_engine,
                parent_scope=view_scope,
                address_prefix=address_prefix,
                event_sink=self._publish_widget_event,
                state_change_sink=self._note_persistence_change,
                scheduler=self.application.scheduler,
                transform_registry=self.transforms.registry,
                command_registry=self.commands,
                focus_manager=self.focus,
                router=self.router,
                writer_guard=self.application.writer_context.assert_current,
                confirmation_service=self.confirmations,
                text_validator_registry=self.config.text_validator_registry,
                clipboard_service=self.config.clipboard_service,
                item_renderer_registry=self.config.item_renderer_registry,
                canvas_renderer_registry=self.config.canvas_renderer_registry,
                widget_workers=self.application.widget_workers,
                binding_engine=self.bindings.engine,
                provider_manager=self.providers.manager,
                export_service=self.exports,
                operator_audit=self.control_audit,
                agent_completion_registry=self.config.agent_completion_registry,
                prompt_template_registry=self.config.prompt_template_registry,
                composer_external_editor=self.composer_external_editor,
                tool_action_service=self.config.tool_action_service,
                diff_review_action_service=self.config.diff_review_action_service,
                agent_task_action_service=self.config.agent_task_action_service,
                diagnostic_sink=self.diagnose,
            )
        )
        tree_reference = weakref.ref(self.tree)

        def note_committed_frame(frame: DisplayList) -> None:
            tree = tree_reference()
            if tree is not None:
                tree.note_frame_committed()
            recorder = self.config.recording
            if recorder is not None:
                # One tick per committed frame: the clock entry and the
                # semantic snapshot must carry the same value even when the
                # host clock advances while the snapshot is built.
                tick_ms = self.application.clock.now_ms
                capabilities = self.session.capabilities
                if capabilities is not None:
                    recorder.capture_capabilities(frame.seq, capabilities)
                if recorder.capture_frame(tick_ms, frame):
                    # Semantic snapshot at the frame boundary (AVUI-A11Y-004);
                    # skipped when the display stream hit its size bound so
                    # the streams stay aligned.
                    if tree is not None:
                        document = SemanticTree(tree).snapshot()
                        recorder.capture_semantic(frame.seq, tick_ms, document)

        self.pipeline.set_frame_observer(note_committed_frame)

        def selection_address(node: object) -> str:
            identifier = getattr(node, "identifier", None)
            widget = self.tree.find(identifier) if isinstance(identifier, str) else None
            if widget is not node:
                raise SelectionError(
                    "selection.registry: member is not mounted in the runtime tree"
                )
            assert widget is not None
            return widget.address

        self.selections = SelectionManager(
            self.application,
            self.tags,
            selection_address,
        )

        self.remembered_policy = RememberedPolicyRegistry(
            trusted=self.config.approval_trusted,
            enabled=_remembered_approvals_enabled(self.plan, self.config),
            default_ttl_ms=_remembered_approval_ttl_ms(self.plan),
            wall_time_ms=lambda: time.time_ns() // 1_000_000,
            change_sink=self._note_approval_policy_change,
            diagnostic_sink=self.diagnose,
        )
        loaded_snapshot = self._loaded_persistence_snapshot
        if loaded_snapshot is not None:
            session_section = loaded_snapshot.sections.get("agent-session")
            if session_section is not None:
                self.remembered_policy.restore(session_section)

        def publish_approval_event(event: Event) -> None:
            self._publish_direct(event)

        self.approvals = ApprovalRegistry(
            (f"avui://app/{quote(self.application.app_id, safe='-._~')}"),
            self.application.scheduler,
            self.emitter,
            publish_approval_event,
            audit=self.control_audit,
            trusted=self.config.approval_trusted,
            remembered_allowed=_remembered_approvals_enabled(self.plan, self.config),
            remembered_policy=self.remembered_policy,
        )
        self.control_sessions = SessionRegistry(
            (f"avui://app/{quote(self.application.app_id, safe='-._~')}"),
            self.application.scheduler,
            self.emitter,
            publish_approval_event,
            approvals=self.approvals,
            audit=self.control_audit,
        )
        self.snapshot_control = SnapshotControlService(
            self.application.queue,
            self.persistence_store,
            SnapshotControlHooks(
                self._capture_control_snapshot,
                self._snapshot_address,
                self._remember_snapshot,
                self._resolve_control_snapshot,
                self._restore_control_snapshot,
            ),
        )
        self.control_resolver = RuntimeControlObjectResolver(
            self.application,
            self.tree,
            self.view.id,
            providers=self.providers.manager,
            models=self.models.registry,
            bindings=self.bindings.engine,
            commands=self.commands,
            tags=self.tags,
            selections=self.selections,
            approvals=self.approvals,
            sessions=self.control_sessions,
            diagnostics=self.diagnostics,
            snapshots=self.control_snapshots,
            exports=self.exports,
            snapshot_control=self.snapshot_control,
        )
        self.approval_previews = (
            self.config.approval_preview_service
            or _ControlObjectApprovalPreviewService(self.control_resolver)
        )
        self.tree.attach_approval_services(self.approvals, self.approval_previews)
        self.control = ControlDispatcher(
            self.application.queue,
            self.application.scheduler,
            self.control_resolver,
            self.control_sessions,
            self.approvals,
            self.control_audit,
            CapabilityPolicyEngine(
                remembered=self.remembered_policy,
                timeout_rules=_approval_timeout_rules(self.plan, self.config),
            ),
        )
        if isinstance(self.confirmations, DialogConfirmationService):
            self.confirmations.attach(self.tree)
            self._confirmation_attached = True
        self._host_focus_delivery = self._publish_focus_event
        self.focus.set_delivery(self._host_focus_delivery)
        self._host_command_event_sink = self._publish_command_event
        self.commands.set_event_sink(self._host_command_event_sink)
        host_ref = weakref.ref(self)
        configured_stdio_sink = self.config.session.stdio_diagnostic_sink

        def record_stdio_diagnostic(message: str) -> None:
            host = host_ref()
            if host is not None:
                host.diagnose(message)
            if configured_stdio_sink is not None:
                configured_stdio_sink(message)

        configured_print_above_failure_sink = (
            self.config.session.print_above_failure_sink
        )

        def record_print_above_failure(failure: AvuiError) -> None:
            host = host_ref()
            if host is not None:
                host.diagnose(f"print-above failure {failure.code}: {failure.summary}")
            if configured_print_above_failure_sink is not None:
                configured_print_above_failure_sink(failure)

        self.session = RuntimeSession(
            self.application,
            self.backend,
            self.pipeline,
            self.config.session,
        )
        self.session.set_stdio_diagnostic_sink(record_stdio_diagnostic)
        self.session.print_above_lane.set_failure_sink(record_print_above_failure)

        def dispatch_input(event: Event) -> None:
            recorder = self.config.recording
            if recorder is not None:
                recorder.capture_input(event)
            self.router.dispatch_input(event)

        self.session.set_event_handler(dispatch_input)
        self.session.set_suspension_hooks(
            RuntimeSuspensionHooks(
                pause=self._pause_for_suspension,
                reacquired=self._reacquire_after_suspension,
                resume=self._resume_after_suspension,
            )
        )
        self.interrupts = InterruptController(
            self.application,
            _interrupt_policy(self.plan, self.config.interrupt_policy),
            InterruptHooks(
                status_hint=self._interrupt_status_hint,
                request_confirmation=self._request_interrupt_confirmation,
                request_shutdown=self._request_interrupt_shutdown,
                diagnostic=self.diagnose,
            ),
        )
        self._register_application_commands()
        self._install_profile_keybindings()
        self._install_lifecycle_hooks()
        if self.theme_path is not None and self.config.watch_theme:
            self.theme_watcher = ThemeFileWatcher(
                self.application.scheduler,
                self.application.queue,
                self.tags.types,
                ThemeFileWatcherConfig(
                    path=self.theme_path,
                    poll_interval_ms=self.config.theme_poll_interval_ms,
                    load=ThemeLoadOptions(
                        self.config.theme_source_limits,
                        self.config.force_ascii,
                    ),
                    executor=self.config.theme_executor,
                    apply=self._apply_reloaded_theme,
                    diagnostic=lambda diagnostic: self.diagnose(
                        format_theme_diagnostic(diagnostic)
                    ),
                    scope=self.application.root_scope,
                ),
            )

    def _detach_event_observers(self) -> list[BaseException]:
        errors: list[BaseException] = []
        application = getattr(self, "application", None)
        lifecycle_observer = getattr(self, "_lifecycle_observer", 0)
        self._lifecycle_observer = 0
        if isinstance(application, Application) and lifecycle_observer:
            try:
                application.remove_lifecycle_observer(lifecycle_observer)
            except BaseException as error:
                errors.append(error)
        queue_overflow_observer = getattr(self, "_queue_overflow_observer", 0)
        self._queue_overflow_observer = 0
        if isinstance(application, Application) and queue_overflow_observer:
            try:
                application.queue.remove_overflow_observer(queue_overflow_observer)
            except BaseException as error:
                errors.append(error)
        view_event_observer = getattr(self, "_view_event_observer", 0)
        self._view_event_observer = 0
        if isinstance(application, Application) and view_event_observer:
            try:
                application.views.remove_event_observer(view_event_observer)
            except BaseException as error:
                errors.append(error)
        return errors

    def _detach_host_callbacks(self) -> list[BaseException]:
        errors: list[BaseException] = []
        providers = getattr(self, "providers", None)
        recording_subscriptions = getattr(self, "_recording_subscriptions", None)
        if isinstance(providers, RuntimeProviderGraph) and isinstance(
            recording_subscriptions, list
        ):
            identifiers = tuple(recording_subscriptions)
            recording_subscriptions.clear()
            for identifier in identifiers:
                try:
                    providers.manager.unsubscribe(identifier)
                except BaseException as error:
                    errors.append(error)

        commands = getattr(self, "commands", None)
        handlers = getattr(self, "_application_command_handlers", None)
        if isinstance(commands, CommandRegistry) and isinstance(handlers, list):
            identifiers = tuple(reversed(handlers))
            handlers.clear()
            for identifier in identifiers:
                try:
                    commands.remove_handler(identifier)
                except BaseException as error:
                    errors.append(error)

        command_sink = getattr(self, "_host_command_event_sink", None)
        self._host_command_event_sink = None
        if isinstance(commands, CommandRegistry) and command_sink is not None:
            try:
                commands.clear_event_sink_if(command_sink)
            except BaseException as error:
                errors.append(error)

        focus = getattr(self, "focus", None)
        focus_delivery = getattr(self, "_host_focus_delivery", None)
        self._host_focus_delivery = None
        if isinstance(focus, FocusManager) and focus_delivery is not None:
            try:
                focus.clear_delivery_if(focus_delivery)
            except BaseException as error:
                errors.append(error)

        router = getattr(self, "router", None)
        view_id_provider = getattr(self, "_router_view_id_provider", None)
        self._router_view_id_provider = None
        if isinstance(router, EventRouter) and view_id_provider is not None:
            try:
                router.clear_view_id_provider_if(view_id_provider)
            except BaseException as error:
                errors.append(error)

        layout_engine = getattr(self, "layout_engine", None)
        oscillation_sink = getattr(self, "_layout_oscillation_sink", None)
        self._layout_oscillation_sink = None
        if isinstance(layout_engine, LayoutEngine) and oscillation_sink is not None:
            try:
                layout_engine.clear_oscillation_sink_if(oscillation_sink)
            except BaseException as error:
                errors.append(error)
        collapse_sink = getattr(self, "_layout_collapse_sink", None)
        self._layout_collapse_sink = None
        if isinstance(layout_engine, LayoutEngine) and collapse_sink is not None:
            try:
                layout_engine.clear_collapse_sink_if(collapse_sink)
            except BaseException as error:
                errors.append(error)
        return errors

    def _unwind_failed_construction(self) -> list[BaseException]:
        """Release only owners acquired before a constructor failure."""

        self._closed = True
        errors: list[BaseException] = []

        def attempt(callback: Callable[[], object]) -> None:
            try:
                callback()
            except BaseException as error:
                errors.append(error)

        errors.extend(self._detach_event_observers())
        errors.extend(self._detach_host_callbacks())

        watcher = getattr(self, "theme_watcher", None)
        if isinstance(watcher, ThemeFileWatcher):
            attempt(watcher.close)

        hooks = getattr(self, "_hooks", None)
        application = getattr(self, "application", None)
        if isinstance(hooks, list) and isinstance(application, Application):
            for identifier in hooks:
                try:
                    application.remove_step_hook(identifier)
                except BaseException as error:
                    errors.append(error)
            hooks.clear()

        command_graph = getattr(self, "command_graph", None)
        if isinstance(command_graph, RuntimeCommandGraph):
            self.command_graph = None
            attempt(command_graph.close)

        keymap_bindings = getattr(self, "_host_keymap_bindings", None)
        router = getattr(self, "router", None)
        if isinstance(keymap_bindings, list) and isinstance(router, EventRouter):
            for identifier in reversed(keymap_bindings):
                try:
                    router.keymap.remove_binding(identifier)
                except BaseException as error:
                    errors.append(error)
            keymap_bindings.clear()

        session = getattr(self, "session", None)
        if isinstance(session, RuntimeSession):
            attempt(session.close)

        interrupts = getattr(self, "interrupts", None)
        if isinstance(interrupts, InterruptController):
            attempt(interrupts.close)

        confirmations = getattr(self, "confirmations", None)
        if getattr(self, "_confirmation_attached", False) and isinstance(
            confirmations, DialogConfirmationService
        ):
            self._confirmation_attached = False
            attempt(confirmations.detach)

        control = getattr(self, "control", None)
        if isinstance(control, ControlDispatcher):
            attempt(control.close)
        snapshot_control = getattr(self, "snapshot_control", None)
        self.snapshot_control = None
        if isinstance(snapshot_control, SnapshotControlService):
            attempt(snapshot_control.close)

        approvals = getattr(self, "approvals", None)
        control_sessions = getattr(self, "control_sessions", None)
        if isinstance(control_sessions, SessionRegistry):
            attempt(control_sessions.close)
        if isinstance(approvals, ApprovalRegistry):
            attempt(approvals.close)
        tree = getattr(self, "tree", None)
        if isinstance(tree, WidgetTree):
            attempt(tree.close)
        exports = getattr(self, "exports", None)
        if isinstance(exports, ExportService):
            attempt(exports.close)
        control_audit = getattr(self, "control_audit", None)
        if isinstance(control_audit, AuditLog):
            attempt(control_audit.close)
        audit_store = getattr(self, "audit_store", None)
        self.audit_store = None
        if isinstance(audit_store, AuditSegmentStore):
            attempt(audit_store.close)

        bindings = getattr(self, "bindings", None)
        if isinstance(bindings, RuntimeBindingGraph):
            attempt(bindings.close)

        providers = getattr(self, "providers", None)
        if isinstance(providers, RuntimeProviderGraph):
            attempt(providers.close)

        workers = getattr(self, "workers", None)
        if isinstance(workers, ApplicationWorkers):
            attempt(workers.close)

        persistence_timer = getattr(self, "_persistence_timer", 0)
        self._persistence_timer = 0
        if persistence_timer and isinstance(application, Application):
            attempt(lambda: application.scheduler.cancel(persistence_timer))
        self.persistence_coalescer = None
        persistence_store = getattr(self, "persistence_store", None)
        self.persistence_store = None
        if isinstance(persistence_store, SnapshotStore):
            attempt(persistence_store.close)

        forest = getattr(self, "forest", None)
        if isinstance(forest, RuntimeWidgetForest):
            attempt(forest.close)

        composer_editor = getattr(self, "composer_external_editor", None)
        self.composer_external_editor = None
        if isinstance(composer_editor, CallbackComposerExternalEditor):
            attempt(composer_editor.close)

        models = getattr(self, "models", None)
        if isinstance(models, RuntimeModelGraph):
            attempt(models.close)

        if isinstance(application, Application):

            def shutdown_application() -> None:
                application.run_shutdown("runtime host construction failed")

            attempt(shutdown_application)

        if hasattr(self, "_suspended_focus"):
            self._suspended_focus = None
        if hasattr(self, "_widgets_suspended"):
            self._widgets_suspended = False
        return errors

    def diagnose(self, message: str) -> None:
        if isinstance(message, str) and len(self.diagnostics) < 256:
            self.diagnostics.append(message)

    def _initialize_persistence(self) -> None:
        approval_policy = _approval_policy_configured(self.plan, self.config)
        agent_profile = _application_value(self.plan, "profile") == "agent-repl"
        if (
            self.persistence_state.declarations.empty
            and not approval_policy
            and not agent_profile
            and not self._widget_state_policy.enabled
        ):
            return
        if not _persistence_enabled(self.plan, self.config.persistence_enabled):
            if _remembered_approvals_enabled(self.plan, self.config):
                _fail(
                    "/effective_settings/approvals/remembered",
                    "remembered approvals require persistence",
                )
            return
        try:
            store = SnapshotStore(
                _persistence_storage_config(
                    self.plan, self.config, self.document, self.config_path
                )
            )
        except (OSError, TypeError, ValueError) as error:
            _fail("/persistence", str(error), environment_error=True)
        self.persistence_store = store
        for diagnostic in store.diagnostics:
            self.diagnose(
                f"persistence storage [{diagnostic.code.value}]: {diagnostic.message}"
            )
        loaded = store.load()
        for diagnostic in loaded.diagnostics:
            self.diagnose(
                f"persistence load [{diagnostic.code.value}]: {diagnostic.message}"
            )
        selected_snapshot = loaded.snapshot
        agent_session = prepare_agent_session_restore(loaded.snapshot)
        if loaded.snapshot is not None:
            sections = {
                name: section
                for name, section in loaded.snapshot.sections.items()
                if name != "agent-session"
            }
            if agent_session.section is not None:
                sections["agent-session"] = agent_session.section
            selected_snapshot = SnapshotEnvelope(
                loaded.snapshot.snapshot_id,
                loaded.snapshot.app,
                loaded.snapshot.created_ms,
                loaded.snapshot.app_version,
                sections,
            )
            self._loaded_persistence_snapshot = selected_snapshot
            self._remember_snapshot(selected_snapshot)
            session = selected_snapshot.sections.get("agent-session")
            if session is not None:
                self._retained_agent_session_fields = dict(session.fields)
        self.persistence_state = prepare_runtime_restore(
            self.plan,
            selected_snapshot,
            registry=self.widget_registry,
            widget_state=self._widget_state_policy,
        )
        if agent_session.migration_diagnostics:
            self.persistence_state = replace(
                self.persistence_state,
                migration_diagnostics=(
                    *self.persistence_state.migration_diagnostics,
                    *agent_session.migration_diagnostics,
                ),
            )
        for migration_diagnostic in self.persistence_state.migration_diagnostics:
            self.diagnose(
                f"persistence migration [{migration_diagnostic.code.value}]: "
                f"{migration_diagnostic.message}"
            )
        self._diagnose_widget_state(self.persistence_state)
        for restore_diagnostic in self.persistence_state.plan.diagnostics:
            self.diagnose(
                f"persistence restore [{restore_diagnostic.code.value}]: "
                f"{restore_diagnostic.message}"
            )
        if store.active:

            def write_snapshot(snapshot: SnapshotEnvelope) -> WriteResult:
                result = store.write(snapshot)
                if result.written:
                    self._remember_snapshot(snapshot)
                return result

            self.persistence_coalescer = SnapshotSaveCoalescer(
                write_snapshot,
                interval_ms=_persistence_write_interval_ms(self.plan),
            )

    def _initialize_agent_session(self) -> None:
        if _application_value(self.plan, "profile") != "agent-repl":
            return
        now_ms = time.time_ns() // 1_000_000
        session = self._retained_agent_session_fields.get("session")
        if isinstance(session, dict):
            identifier = session.get("id")
            created_ms = session.get("created_ms")
            last_active_ms = session.get("last_active_ms")
            if (
                _valid_agent_session_id(identifier)
                and type(created_ms) is int
                and created_ms >= 0
                and type(last_active_ms) is int
                and last_active_ms >= created_ms
            ):
                assert isinstance(identifier, str)
                self._agent_session_id = identifier
                self._agent_session_created_ms = created_ms
                return
            self.diagnose("agent-session restore ignored an invalid session identity")
        self._agent_session_id = _new_agent_session_id(
            self.config.agent_session_id_factory
        )
        self._agent_session_created_ms = now_ms
        self._retained_agent_session_fields["session"] = {
            "id": self._agent_session_id,
            "created_ms": now_ms,
            "last_active_ms": now_ms,
        }

    def _initialize_control_audit(self) -> AuditLog:
        persistence_store = self.persistence_store
        if persistence_store is None or not persistence_store.active:
            return AuditLog()
        try:
            store = AuditSegmentStore(
                AuditStorageConfig(
                    self.application.app_id,
                    persistence_store.paths.directory,
                )
            )
            audit = AuditLog(
                initial_records=store.records,
                record_sink=store.append,
            )
        except (AuditStorageError, OSError, TypeError, ValueError) as error:
            self.diagnose(f"durable audit unavailable: {error}")
            return AuditLog()
        self.audit_store = store
        return audit

    def audit_inspection(self) -> dict[str, object]:
        """Return live and durable audit metadata without retained payloads."""

        store = self.audit_store
        return {
            "schema": "avui.audit/v1",
            "count": self.control_audit.count,
            "retained_bytes": self.control_audit.retained_bytes,
            "durable": store is not None,
            "directory": str(store.directory) if store is not None else None,
            "durable_count": store.count if store is not None else 0,
        }

    def _application_address(self) -> str:
        return f"avui://app/{quote(self.application.app_id, safe='-._~')}"

    def _selected_view_address(self) -> str:
        return f"{self._application_address()}/view/{quote(self.view.id, safe='-._~')}"

    def _view_widget_prefix(self, view_id: str) -> str:
        return (
            f"{self._application_address()}/view/{quote(view_id, safe='-._~')}/widget/"
        )

    def _snapshot_address(self, snapshot: SnapshotEnvelope) -> str:
        return (
            f"{self._application_address()}/snapshot/"
            f"{quote(snapshot.snapshot_id, safe='-._~')}"
        )

    def _remember_snapshot(
        self, snapshot: SnapshotEnvelope, scope: str | None = None
    ) -> None:
        selected_scope = self._application_address() if scope is None else scope
        record = RuntimeSnapshotRecord(
            snapshot.snapshot_id,
            snapshot.created_ms,
            len(snapshot.sections),
        )
        self.control_snapshots[:] = [
            item
            for item in self.control_snapshots
            if item.identifier != record.identifier
        ]
        self.control_snapshots.append(record)
        if len(self.control_snapshots) > 2:
            del self.control_snapshots[:-2]

        self._retained_snapshots[:] = [
            retained
            for retained in self._retained_snapshots
            if retained[0].snapshot_id != snapshot.snapshot_id
        ]
        self._retained_snapshots.append((snapshot, selected_scope))
        if len(self._retained_snapshots) > 2:
            del self._retained_snapshots[:-2]

    def _selected_view_widget_ids(self) -> set[str]:
        identifiers: set[str] = set()
        pending = list(self.tree.base_roots)
        while pending:
            widget = pending.pop()
            identifiers.add(widget.identifier)
            pending.extend(widget.children)
        return identifiers

    def _agent_transcript(self) -> AgentTranscript | None:
        matches = tuple(
            widget
            for identifier in self.forest.widget_ids
            if isinstance((widget := self.forest.find(identifier)), AgentTranscript)
        )
        if len(matches) > 1:
            self.diagnose(
                "agent-session found multiple transcripts; using the first "
                f"stable widget ID {matches[0].identifier!r}"
            )
        return matches[0] if matches else None

    def _agent_composer(self) -> AgentComposer | None:
        matches = tuple(
            widget
            for identifier in self.forest.widget_ids
            if isinstance((widget := self.forest.find(identifier)), AgentComposer)
        )
        if len(matches) > 1:
            self.diagnose(
                "agent-session found multiple composers; using the first "
                f"stable widget ID {matches[0].identifier!r}"
            )
        return matches[0] if matches else None

    def _agent_profile_fields_for_snapshot(self) -> dict[str, object]:
        if _application_value(self.plan, "profile") != "agent-repl":
            return {}
        fields: dict[str, object] = {}
        transcript = self._agent_transcript()
        redactor = self.config.persistence_redactor or _exclude_sensitive
        if transcript is not None:
            transcript_declarations = [
                PersistenceField(
                    "persist_content", "boolean", False, Sensitivity.INTERNAL
                ),
                PersistenceField("meta", "object", {}, Sensitivity.INTERNAL),
            ]
            transcript_values: dict[str, object] = {
                "persist_content": transcript.persist_content,
                "meta": transcript.model.persistence_metadata(),
            }
            if transcript.persist_content:
                transcript_declarations.append(
                    PersistenceField("content", "array", [], Sensitivity.SENSITIVE)
                )
                transcript_values["content"] = transcript.model.persistence_content()
            fields["transcript"] = capture_declared_fields(
                PersistenceObject(
                    "agent-session.transcript",
                    tuple(transcript_declarations),
                    transcript_values,
                ),
                redactor=redactor,
            )

        composer = self._agent_composer()
        if composer is not None:
            composer_declarations: list[PersistenceField] = []
            composer_values: dict[str, object] = {}
            if composer.persist_history:
                composer_declarations.append(
                    PersistenceField("history", "array", [], Sensitivity.SENSITIVE)
                )
                composer_values["history"] = list(composer.history)
            if composer.persist_draft:
                composer_declarations.append(
                    PersistenceField("draft", "string", None, Sensitivity.SENSITIVE)
                )
                composer_values["draft"] = composer.capture_persistence_field("draft")
            fields["composer"] = capture_declared_fields(
                PersistenceObject(
                    "agent-session.composer",
                    tuple(composer_declarations),
                    composer_values,
                ),
                redactor=redactor,
            )
        splits = [
            {"id": identifier, "weights": list(widget.weights)}
            for identifier in self.forest.widget_ids
            if isinstance((widget := self.forest.find(identifier)), SplitPane)
        ]
        internal_declarations = [
            PersistenceField("layout", "layout-state", {}, Sensitivity.INTERNAL),
            PersistenceField("model", "object", {}, Sensitivity.INTERNAL),
        ]
        internal_values: dict[str, object] = {
            "layout": {"active_view": self.view.id, "splits": splits},
            "model": deepcopy(self._agent_model_settings),
        }
        if transcript is not None:
            internal_declarations.append(
                PersistenceField("viewport", "object", {}, Sensitivity.INTERNAL)
            )
            internal_values["viewport"] = transcript.viewport_state()
        fields.update(
            capture_declared_fields(
                PersistenceObject(
                    "agent-session.profile",
                    tuple(internal_declarations),
                    internal_values,
                ),
                redactor=redactor,
            )
        )
        return fields

    def _apply_agent_content_persistence(self) -> None:
        raw = self._retained_agent_session_fields.get("transcript")
        if raw is not None:
            transcript = self._agent_transcript()
            if transcript is None:
                self.diagnose(
                    "agent-session restore ignored transcript state because no "
                    "agent-transcript widget exists"
                )
            elif (
                not isinstance(raw, dict)
                or not {"persist_content", "meta"} <= set(raw)
                or not set(raw) <= {"persist_content", "meta", "content"}
                or type(raw.get("persist_content")) is not bool
                or ("content" in raw and raw.get("persist_content") is not True)
            ):
                self.diagnose("agent-session restore ignored invalid transcript fields")
            else:
                try:
                    transcript.model.restore_persistence(
                        raw["meta"], raw.get("content")
                    )
                except (TypeError, ValueError) as error:
                    self.diagnose(f"agent-session transcript restore ignored: {error}")

        raw_composer = self._retained_agent_session_fields.get("composer")
        if raw_composer is None:
            return
        composer = self._agent_composer()
        if composer is None:
            self.diagnose(
                "agent-session restore ignored composer state because no "
                "agent-composer widget exists"
            )
            return
        if (
            not isinstance(raw_composer, dict)
            or not set(raw_composer) <= {"history", "draft"}
            or (
                "history" in raw_composer
                and (
                    not isinstance(raw_composer["history"], list)
                    or any(
                        not isinstance(item, str) for item in raw_composer["history"]
                    )
                )
            )
            or (
                "draft" in raw_composer
                and raw_composer["draft"] is not None
                and not isinstance(raw_composer["draft"], str)
            )
        ):
            self.diagnose("agent-session restore ignored invalid composer fields")
            return
        prior = {key: composer.capture_persistence_field(key) for key in raw_composer}
        attempted: list[str] = []
        try:
            for key, value in raw_composer.items():
                attempted.append(key)
                composer.restore_persistence_field(key, value)
        except (TypeError, ValueError, RuntimeError) as error:
            for key in reversed(attempted):
                try:
                    composer.restore_persistence_field(key, prior[key])
                except (TypeError, ValueError, RuntimeError) as rollback_error:
                    self.diagnose(
                        "agent-session composer restore rollback failed: "
                        f"{rollback_error}"
                    )
            self.diagnose(f"agent-session composer restore ignored: {error}")

    def _activate_restored_view(self, view_id: str) -> None:
        if view_id == self.view.id:
            return
        selected = self.forest.find_view(view_id)
        root_id = self._mounted_root_ids.get(view_id)
        if selected is None or root_id is None:
            self._record_agent_session_stale_id(view_id)
            return
        scope = self.application.views.lifecycle_scope(view_id)
        self.tree.activate_view_root(
            root_id,
            scope,
            self._view_widget_prefix(view_id),
        )
        self.view = selected
        self._mounted_root_id = root_id
        self.control_resolver.select_view(view_id)
        self.application.views.activate(view_id, "agent-session restore")

    def _record_agent_session_stale_id(self, stable_id: str) -> None:
        plan = self.persistence_state.plan
        message = f"stale snapshot id {stable_id!r} in section 'agent-session'"
        diagnostics = plan.diagnostics
        if not any(
            diagnostic.code is RestoreDiagnosticCode.STALE_ID
            and diagnostic.section == "agent-session"
            and diagnostic.stable_id == stable_id
            for diagnostic in diagnostics
        ):
            diagnostics += (
                RestoreDiagnostic(
                    RestoreDiagnosticCode.STALE_ID,
                    "agent-session",
                    stable_id,
                    "",
                    message,
                ),
            )
            stale_ids = tuple(sorted(set((*plan.stale_ids, stable_id))))
            self.persistence_state = replace(
                self.persistence_state,
                plan=RestorePlan(
                    plan.builder_values,
                    plan.mounted_values,
                    diagnostics,
                    stale_ids,
                ),
            )
        self.diagnose(message)

    def _apply_agent_layout_persistence(self) -> None:
        raw = self._retained_agent_session_fields.get("layout")
        if raw is None:
            return
        if (
            not isinstance(raw, dict)
            or set(raw) != {"active_view", "splits"}
            or not isinstance(raw["active_view"], str)
            or not isinstance(raw["splits"], list)
        ):
            self.diagnose("agent-session restore ignored invalid layout state")
            return
        changes: list[tuple[SplitPane, tuple[int, ...], list[int]]] = []
        seen: set[str] = set()
        for entry in raw["splits"]:
            if (
                not isinstance(entry, dict)
                or set(entry) != {"id", "weights"}
                or not isinstance(entry["id"], str)
                or not isinstance(entry["weights"], list)
                or any(
                    type(value) is not int or value <= 0 for value in entry["weights"]
                )
                or entry["id"] in seen
            ):
                self.diagnose("agent-session restore ignored invalid layout state")
                return
            seen.add(entry["id"])
            widget = self.forest.find(entry["id"])
            if not isinstance(widget, SplitPane):
                self._record_agent_session_stale_id(entry["id"])
                continue
            changes.append((widget, widget.weights, list(entry["weights"])))
        changed: list[tuple[SplitPane, tuple[int, ...]]] = []
        previous_view = self.view.id
        try:
            for widget, prior, weights in changes:
                widget.set_weights(weights)
                changed.append((widget, prior))
            self._activate_restored_view(raw["active_view"])
        except (TypeError, ValueError, RuntimeError) as error:
            for widget, rollback_weights in reversed(changed):
                try:
                    widget.set_weights(rollback_weights)
                except (TypeError, ValueError, RuntimeError) as rollback_error:
                    self.diagnose(
                        f"agent-session layout rollback failed: {rollback_error}"
                    )
            try:
                self._activate_restored_view(previous_view)
            except (TypeError, ValueError, RuntimeError) as rollback_error:
                self.diagnose(f"agent-session View rollback failed: {rollback_error}")
            self.diagnose(f"agent-session layout restore ignored: {error}")

    def _apply_agent_viewport_persistence(self) -> None:
        raw = self._retained_agent_session_fields.get("viewport")
        if raw is None:
            return
        transcript = self._agent_transcript()
        if transcript is None:
            self.diagnose(
                "agent-session restore ignored viewport because no "
                "agent-transcript widget exists"
            )
            return
        try:
            transcript.restore_viewport_state(raw)
        except (TypeError, ValueError, RuntimeError) as error:
            self.diagnose(f"agent-session viewport restore ignored: {error}")

    def _apply_agent_model_persistence(self) -> None:
        raw = self._retained_agent_session_fields.get("model")
        if raw is None:
            return
        try:
            self._agent_model_settings = _normalize_agent_model_settings(self.plan, raw)
        except (TypeError, ValueError, RuntimeError) as error:
            self._agent_model_settings = deepcopy(self._agent_model_default)
            self.diagnose(
                f"agent-session model settings fell back to current defaults: {error}"
            )

    def _apply_agent_session_persistence(self) -> None:
        self._apply_agent_content_persistence()
        self._apply_agent_layout_persistence()
        self._apply_agent_viewport_persistence()
        self._apply_agent_model_persistence()

    def _capture_persistence_section(
        self, view_scope: str | None = None
    ) -> SnapshotSection:
        selected = self._selected_view_widget_ids() if view_scope is not None else None
        grouped: dict[str, tuple[list[PersistenceField], dict[str, object]]] = {}
        for resolved in self.persistence_state.declarations.fields:
            if selected is not None and resolved.stable_id not in selected:
                continue
            widget = self.forest.find(resolved.stable_id)
            if widget is None:
                continue
            declarations, values = grouped.setdefault(resolved.stable_id, ([], {}))
            declarations.append(resolved.declaration)
            values[resolved.declaration.key] = widget.capture_persistence_field(
                resolved.declaration.key
            )
        objects = tuple(
            PersistenceObject(stable_id, tuple(declarations), values)
            for stable_id, (declarations, values) in sorted(grouped.items())
        )
        redactor = self.config.persistence_redactor or _exclude_sensitive
        return capture_snapshot_section(
            "avui.widgets/v1",
            1,
            objects,
            redactor=redactor,
        )

    def _capture_widget_state_section(
        self, view_scope: str | None = None
    ) -> SnapshotSection | None:
        """Capture registration-declared state (AVUI-WID-033; ADR-0004 §3)."""

        if not self._widget_state_policy.enabled:
            return None
        forest = getattr(self, "forest", None)
        if forest is None:
            return None
        selected = self._selected_view_widget_ids() if view_scope is not None else None
        entries: list[WidgetStateCaptureObject] = []
        for stable_id in forest.widget_ids:
            if selected is not None and stable_id not in selected:
                continue
            widget = self.forest.find(stable_id)
            if widget is None:
                continue
            registration = self.widget_registry.lookup_by_type_name(widget.type_name)
            if registration is None or not registration.persisted_fields:
                continue
            values: dict[str, object] = {}
            for item in registration.persisted_fields:
                if item.sensitivity is Sensitivity.SECRET:
                    continue
                try:
                    values[item.key] = widget.capture_persistence_field(item.key)
                except (TypeError, ValueError, RuntimeError) as error:
                    self.diagnose(
                        "widget-state capture excluded field "
                        f"{stable_id}.{item.key}: {error}"
                    )
            entries.append(
                WidgetStateCaptureObject(
                    stable_id,
                    registration.name,
                    registration.state_version,
                    tuple(registration.persisted_fields),
                    values,
                )
            )
        try:
            result = capture_widget_state_section(
                entries,
                max_state_bytes=self._widget_state_policy.max_state_bytes,
                redactor=self.config.persistence_redactor or _exclude_sensitive,
            )
        except Exception as error:
            self.diagnose(f"widget-state capture failed: {error}")
            return None
        for diagnostic in result.diagnostics:
            self.diagnose(
                f"widget-state capture [{diagnostic.code.value}]: {diagnostic.message}"
            )
        return result.section

    def _diagnose_widget_state(self, state: RuntimeRestoreState) -> None:
        for diagnostic in state.widget_state_diagnostics:
            self.diagnose(
                f"persistence widget-state [{diagnostic.code.value}]: "
                f"{diagnostic.message}"
            )
        outcomes = state.widget_state_outcomes
        if outcomes is not None:
            self.diagnose(
                "persistence widget-state restore outcomes: "
                f"{outcomes.applied} applied, {outcomes.defaulted} defaulted, "
                f"{outcomes.ignored} ignored"
            )

    def _capture_control_snapshot(self, target: str) -> SnapshotEnvelope:
        store = self.persistence_store
        if store is None or not store.active:
            raise RuntimeError("snapshot persistence is unavailable")
        if target == self._application_address():
            section = self._capture_persistence_section()
            widget_state = self._capture_widget_state_section()
        elif target == self._selected_view_address():
            section = self._capture_persistence_section(self.view.id)
            widget_state = self._capture_widget_state_section(self.view.id)
        else:
            raise ValueError("snapshot target is not the active app or view")
        return self._make_persistence_snapshot(section, widget_state)

    def _resolve_control_snapshot(
        self, target: str, address: str
    ) -> SnapshotEnvelope | None:
        return next(
            (
                snapshot
                for snapshot, scope in self._retained_snapshots
                if scope == target and self._snapshot_address(snapshot) == address
            ),
            None,
        )

    def _restore_control_snapshot(
        self,
        target: str,
        address: str,
        snapshot: SnapshotEnvelope,
    ) -> SnapshotRestoreResult:
        restored = prepare_runtime_restore(
            self.plan,
            snapshot,
            registry=self.widget_registry,
            widget_state=self._widget_state_policy,
        )
        view_only = target == self._selected_view_address()
        if not view_only and target != self._application_address():
            raise ValueError("snapshot target is not the active app or view")
        if self._restore_generation >= 2**63 - 1:
            raise OverflowError("snapshot restore generation overflow")
        selected = self._selected_view_widget_ids() if view_only else None
        values: dict[str, dict[str, JsonValue]] = {
            identifier: {key: value for key, value in fields.items()}
            for identifier, fields in restored.plan.builder_values.items()
        }
        for identifier, fields in restored.plan.mounted_values.items():
            values.setdefault(identifier, {}).update(
                {key: value for key, value in fields.items()}
            )
        steps: list[tuple[Widget, str, JsonValue, JsonValue]] = []
        for identifier, fields in values.items():
            if selected is not None and identifier not in selected:
                continue
            widget = self.forest.find(identifier)
            if widget is None:
                continue
            for key, value in fields.items():
                steps.append(
                    (widget, key, value, widget.capture_persistence_field(key))
                )
        attempted = 0
        try:
            for widget, key, value, _prior in steps:
                attempted += 1
                widget.restore_persistence_field(key, value)
            current = self._capture_persistence_section()
        except Exception as error:
            diagnostics = [str(error)]
            for widget, key, _value, prior in reversed(steps[:attempted]):
                try:
                    widget.restore_persistence_field(key, prior)
                except Exception as rollback_error:
                    diagnostics.append(f"rollback failed: {rollback_error}")
            raise RuntimeError("; ".join(diagnostics)) from error
        self.persistence_state = restored
        for migration_diagnostic in restored.migration_diagnostics:
            self.diagnose(
                "persistence migration "
                f"[{migration_diagnostic.code.value}]: "
                f"{migration_diagnostic.message}"
            )
        for restore_diagnostic in restored.plan.diagnostics:
            self.diagnose(
                f"persistence restore [{restore_diagnostic.code.value}]: "
                f"{restore_diagnostic.message}"
            )
        self._diagnose_widget_state(restored)
        self._last_persistence_fields = dict(current.fields)
        if self.persistence_coalescer is not None:
            try:
                self.persistence_coalescer.notify(
                    self._make_persistence_snapshot(current),
                    now_ms=self.application.clock.now_ms,
                )
                self._schedule_persistence_poll()
            except Exception as error:
                self.diagnose(f"persistence save after live restore failed: {error}")
        self._restore_generation += 1
        return SnapshotRestoreResult(address, self._restore_generation)

    def _make_persistence_snapshot(
        self,
        section: SnapshotSection,
        widget_state: SnapshotSection | None = None,
    ) -> SnapshotEnvelope:
        created_ms = time.time_ns() // 1_000_000
        sections = {"widgets": section}
        if widget_state is None:
            widget_state = self._capture_widget_state_section()
        if widget_state is not None:
            sections["widget-state"] = widget_state
        remembered = getattr(self, "remembered_policy", None)
        if isinstance(remembered, RememberedPolicyRegistry):
            sections["agent-session"] = remembered.snapshot_section(
                self._agent_session_fields_for_snapshot(created_ms)
            )
        return SnapshotEnvelope(
            f"snap-{created_ms}-{next(_SNAPSHOT_SEQUENCE)}",
            self.application.app_id,
            created_ms,
            _application_version(self.plan),
            sections,
        )

    def _agent_session_fields_for_snapshot(
        self, last_active_ms: int
    ) -> dict[str, object]:
        fields = dict(self._retained_agent_session_fields)
        fields.update(self._agent_profile_fields_for_snapshot())
        if self._agent_session_id:
            fields["session"] = {
                "id": self._agent_session_id,
                "created_ms": self._agent_session_created_ms,
                "last_active_ms": max(last_active_ms, self._agent_session_created_ms),
            }
        return fields

    @property
    def agent_session_id(self) -> str | None:
        """Return the active resumable agent-session ID, when applicable."""

        return self._agent_session_id or None

    @property
    def agent_model_settings(self) -> dict[str, JsonValue] | None:
        """Return the active agent model/provider selection, when applicable."""

        if _application_value(self.plan, "profile") != "agent-repl":
            return None
        return deepcopy(self._agent_model_settings)

    def set_agent_model_settings(
        self, provider: str | None, parameters: Mapping[str, JsonValue]
    ) -> bool:
        """Select a configured provider and compatible non-secret parameters."""

        if _application_value(self.plan, "profile") != "agent-repl":
            raise RuntimeError("agent/REPL profile is not active")
        if not isinstance(parameters, Mapping):
            raise TypeError("agent model parameters must be a mapping")
        selected = _normalize_agent_model_settings(
            self.plan,
            {"provider": provider, "parameters": dict(parameters)},
        )
        if selected == self._agent_model_settings:
            return False
        self._agent_model_settings = selected
        self._note_persistence_change()
        return True

    def _start_new_agent_session(self) -> CommandResult:
        if _application_value(self.plan, "profile") != "agent-repl":
            return CommandResult.failed("agent/REPL profile is not active")
        previous = self._agent_session_id
        now_ms = time.time_ns() // 1_000_000
        self._agent_session_id = _new_agent_session_id(
            self.config.agent_session_id_factory
        )
        if self._agent_session_id == previous:
            self._agent_session_id = _new_agent_session_id(None)
        self._agent_session_created_ms = now_ms
        self._retained_agent_session_fields["session"] = {
            "id": self._agent_session_id,
            "created_ms": now_ms,
            "last_active_ms": now_ms,
        }

        persisted = False
        coalescer = self.persistence_coalescer
        if coalescer is not None:
            try:
                if self._persistence_timer:
                    self.application.scheduler.cancel(self._persistence_timer)
                    self._persistence_timer = 0
                result = coalescer.flush_clean_exit(
                    self._make_persistence_snapshot(
                        self._capture_persistence_section()
                    ),
                    now_ms=self.application.clock.now_ms,
                )
                if result is not None:
                    self._record_persistence_write(result)
                    persisted = result.written
            except Exception as error:
                self.diagnose(f"new agent session persistence failed: {error}")
        return CommandResult.completed(
            {
                "session_id": self._agent_session_id,
                "previous_session_id": previous or None,
                "persisted": persisted,
            }
        )

    def _record_persistence_write(self, result: WriteResult) -> None:
        for diagnostic in result.diagnostics:
            self.diagnose(
                f"persistence write [{diagnostic.code.value}]: {diagnostic.message}"
            )

    def persistence_inspection(self) -> dict[str, object]:
        """Return policy and restore diagnostics without persisted values."""

        declared = self.plan.value.get("persistence", {})
        policy = declared if isinstance(declared, dict) else {}
        store = self.persistence_store
        coalescer = self.persistence_coalescer
        return {
            "enabled": (
                (
                    not self.persistence_state.declarations.empty
                    or _approval_policy_configured(self.plan, self.config)
                    or _application_value(self.plan, "profile") == "agent-repl"
                    or self._widget_state_policy.enabled
                )
                and _persistence_enabled(self.plan, self.config.persistence_enabled)
            ),
            "active": store is not None and store.active,
            "shared": store is not None and store.shared,
            "primary_path": str(store.paths.primary) if store is not None else None,
            "declaration_count": len(self.persistence_state.declarations.fields),
            "max_size_bytes": policy.get("max_size_bytes", 16 * 1024 * 1024),
            "write_interval_ms": _persistence_write_interval_ms(self.plan),
            "multi_instance": policy.get("multi_instance", "disable"),
            "pending": coalescer is not None and coalescer.pending,
            "write_attempts": coalescer.attempts if coalescer is not None else 0,
            "agent_session": {
                "profile_active": bool(self._agent_session_id),
                "id_present": bool(self._agent_session_id),
            },
            "approvals": {
                "remembered_enabled": _remembered_approvals_enabled(
                    self.plan, self.config
                ),
                "remembered_count": len(self.remembered_policy.active),
                "trusted": self.config.approval_trusted,
            },
            "restore": self.persistence_state.plan.inspect(),
            "widget_state": {
                "mode": ("capture" if self._widget_state_policy.enabled else "off"),
                "max_state_bytes": self._widget_state_policy.max_state_bytes,
                "outcomes": (
                    {
                        "applied": outcomes.applied,
                        "defaulted": outcomes.defaulted,
                        "ignored": outcomes.ignored,
                    }
                    if (outcomes := self.persistence_state.widget_state_outcomes)
                    is not None
                    else None
                ),
            },
            "migration_diagnostics": [
                {
                    "code": diagnostic.code.value,
                    "section": diagnostic.section,
                    "schema": diagnostic.schema,
                    "version": diagnostic.version,
                    "minimum_supported": diagnostic.minimum_supported,
                    "current_supported": diagnostic.current_supported,
                    "message": diagnostic.message,
                }
                for diagnostic in self.persistence_state.migration_diagnostics
            ],
            "storage_diagnostics": [
                {
                    "code": diagnostic.code.value,
                    "message": diagnostic.message,
                    "path": str(diagnostic.path)
                    if diagnostic.path is not None
                    else None,
                }
                for diagnostic in store.diagnostics
            ]
            if store is not None
            else [],
        }

    def _schedule_persistence_poll(self) -> None:
        coalescer = self.persistence_coalescer
        if self._persistence_timer or coalescer is None or coalescer.due_ms is None:
            return
        now_ms = self.application.clock.now_ms
        delay = max(coalescer.due_ms - now_ms, 0)

        def poll() -> None:
            self._persistence_timer = 0
            selected = self.persistence_coalescer
            if selected is None:
                return
            try:
                result = selected.poll(now_ms=self.application.clock.now_ms)
                if result is not None:
                    self._record_persistence_write(result)
                self._schedule_persistence_poll()
            except Exception as error:
                self.diagnose(f"persistence scheduled save failed: {error}")

        try:
            self._persistence_timer = self.application.scheduler.call_later(
                delay,
                poll,
                self.application.root_scope,
            )
        except (RuntimeError, ValueError) as error:
            self.diagnose(f"persistence save scheduling failed: {error}")

    def _note_persistence_change(self) -> None:
        coalescer = self.persistence_coalescer
        if not self._persistence_tracking or coalescer is None:
            return
        try:
            section = self._capture_persistence_section()
            fields = dict(section.fields)
            widget_state = self._capture_widget_state_section()
            widget_fields = (
                dict(widget_state.fields) if widget_state is not None else {}
            )
            profile_fields = self._agent_profile_fields_for_snapshot()
            if (
                self._last_persistence_fields == fields
                and self._last_widget_state_fields == widget_fields
                and self._last_agent_profile_fields == profile_fields
            ):
                return
            self._last_persistence_fields = fields
            self._last_widget_state_fields = widget_fields
            self._last_agent_profile_fields = profile_fields
            coalescer.notify(
                self._make_persistence_snapshot(section, widget_state),
                now_ms=self.application.clock.now_ms,
            )
            self._schedule_persistence_poll()
        except Exception as error:
            self.diagnose(f"persistence capture failed: {error}")

    def _note_approval_policy_change(self) -> None:
        coalescer = self.persistence_coalescer
        if coalescer is None or not hasattr(self, "tree"):
            return
        try:
            coalescer.notify(
                self._make_persistence_snapshot(self._capture_persistence_section()),
                now_ms=self.application.clock.now_ms,
            )
            self._schedule_persistence_poll()
        except Exception as error:
            self.diagnose(f"remembered approval persistence failed: {error}")

    def _establish_persistence_baseline(self) -> None:
        if self.persistence_coalescer is None:
            return
        try:
            self._last_persistence_fields = dict(
                self._capture_persistence_section().fields
            )
            widget_state = self._capture_widget_state_section()
            self._last_widget_state_fields = (
                dict(widget_state.fields) if widget_state is not None else {}
            )
            self._last_agent_profile_fields = self._agent_profile_fields_for_snapshot()
            self._persistence_tracking = True
        except Exception as error:
            self.diagnose(f"persistence baseline capture failed: {error}")

    def _prepare_shutdown_persistence(self) -> None:
        self._persistence_tracking = False
        if self._persistence_timer:
            self.application.scheduler.cancel(self._persistence_timer)
            self._persistence_timer = 0
        if self.persistence_coalescer is None:
            return
        try:
            self._shutdown_snapshot = self._make_persistence_snapshot(
                self._capture_persistence_section()
            )
        except Exception as error:
            self._shutdown_snapshot = None
            self.diagnose(f"persistence shutdown capture failed: {error}")

    def _flush_shutdown_persistence(self) -> None:
        coalescer = self.persistence_coalescer
        snapshot, self._shutdown_snapshot = self._shutdown_snapshot, None
        if coalescer is None or snapshot is None:
            return
        try:
            result = coalescer.flush_clean_exit(
                snapshot,
                now_ms=self.application.clock.now_ms,
            )
            if result is not None:
                self._record_persistence_write(result)
        except Exception as error:
            self.diagnose(f"persistence clean-exit flush failed: {error}")

    def _apply_mounted_persistence(self) -> None:
        for stable_id, fields in self.persistence_state.plan.mounted_values.items():
            widget = self.forest.find(stable_id)
            if widget is None:
                self.diagnose(
                    f"persistence restore ignored unsupported object {stable_id!r}"
                )
                continue
            for key, value in fields.items():
                try:
                    widget.restore_persistence_field(key, value)
                except (TypeError, ValueError, RuntimeError) as error:
                    _fail(f"/persistence/fields/{stable_id}.{key}", str(error))

    def _event_origin(self, event: Event) -> Widget | None:
        if event.target is None:
            return None
        return next(
            (
                widget
                for widget in self.tree.preorder()
                if widget.address == event.target
            ),
            None,
        )

    def _publish_direct(
        self,
        event: Event,
        origin: Widget | None = None,
    ) -> Event:
        dispatched = self.router.dispatch_direct(event)
        self.channels.publish(dispatched, origin)
        return dispatched

    def _publish_routed(self, event: Event, target: Widget | None) -> Event:
        dispatched = (
            self.router.dispatch_direct(event)
            if target is None
            else self.router.dispatch(event, target)
        )
        self.channels.publish(dispatched, target)
        return dispatched

    def _publish_focus_event(self, event: Event, node: object | None) -> bool:
        target = node if isinstance(node, Widget) else None
        if target is not None and event.type in {"focus.in", "focus.out", "focus.within"}:
            target.mark_invalidated(InvalidationClass.STYLE)
        return not self._publish_routed(event, target).default_prevented

    def _publish_widget_event(self, event: Event) -> None:
        self._publish_routed(event, self._event_origin(event))

    def _publish_command_event(self, event: Event) -> None:
        self._publish_direct(event)

    def _publish_queue_overflow(self, diagnostic: QueueOverflowDiagnostic) -> None:
        self.diagnose(
            "runtime.queue.overflow: "
            f"lane {int(diagnostic.lane)} collapsed lifecycle intent "
            f"{diagnostic.collapsed_intent!r} "
            f"(count {diagnostic.collapsed_count})"
        )
        try:
            self._publish_direct(
                self.emitter.emit(
                    "runtime.queue.overflow",
                    {
                        "lane": int(diagnostic.lane),
                        "collapsed_intent": diagnostic.collapsed_intent,
                        "collapsed_count": diagnostic.collapsed_count,
                    },
                    phase=EventPhase.DIRECT,
                )
            )
        except BaseException as error:
            self.diagnose(f"runtime.queue.overflow event delivery failed: {error}")

    def _interrupt_status_hint(self, hint: str) -> None:
        callback = self.config.interrupt_status_hint
        if callback is not None:
            callback(hint)
        else:
            self.diagnose(hint)

    def _request_interrupt_confirmation(
        self,
        prompt: str,
        resolution: Callable[[bool], None],
    ) -> bool:
        if not self._mounted_root_id or self.tree.find(self._mounted_root_id) is None:
            return False
        return self.confirmations.request(
            ConfirmationRequest(
                self._mounted_root_id,
                prompt,
                "app.force_quit_confirmation",
                {},
            ),
            resolution,
        )

    def _request_interrupt_shutdown(self, reason: str) -> bool:
        return self.session.request_shutdown(reason) is not PostResult.REJECTED

    def _edit_composer_draft(self, draft: str) -> str | None:
        activity = self.config.composer_editor_activity
        if activity is None:
            raise RuntimeHostError(
                "/runtime/composer-editor",
                "composer editor activity is unavailable",
            )

        def edit() -> str | None:
            return activity(draft)

        return self.session.suspend_for(edit)

    def _apply_reloaded_theme(self, theme: CompiledTheme) -> None:
        self.style_engine.apply_theme_change(theme)
        self.pipeline.invalidate_all()

    def _publish_layout_oscillation(
        self,
        diagnostic: OscillationDiagnostic,
    ) -> None:
        self._publish_direct(
            self.emitter.emit("layout.oscillation", diagnostic.to_json())
        )

    def _publish_widget_collapsed(
        self,
        identifier: str,
        geometry_epoch: int,
    ) -> None:
        widget = self.tree.find(identifier)
        self._publish_direct(
            self.emitter.emit(
                "widget.collapsed",
                {
                    "widget_id": identifier,
                    "geometry_epoch": geometry_epoch,
                },
                None if widget is None else widget.address,
            ),
            widget,
        )

    def _pause_for_suspension(self) -> None:
        self._suspended_focus = self.focus.suspend_scopes()
        self._widgets_suspended = True
        self.tree.suspend_all_now()

    def _reacquire_after_suspension(self, profile: CapabilityProfile) -> None:
        self.style_engine.set_capabilities(profile)
        self.backend.set_title(_application_value(self.plan, "name"))

    def _resume_after_suspension(self) -> None:
        errors: list[BaseException] = []
        if self._widgets_suspended:
            self._widgets_suspended = False
            try:
                self.tree.resume_all_now()
            except BaseException as error:
                errors.append(error)
        if self._suspended_focus is not None:
            suspended = self._suspended_focus
            self._suspended_focus = None
            try:
                self.focus.restore_scopes(suspended)
            except BaseException as error:
                errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("runtime host suspension resume failed", errors)

    def _register_application_commands(self) -> None:
        for identifier, title in (
            ("view.next", "Activate next View"),
            ("view.previous", "Activate previous View"),
        ):
            if not self.commands.is_registered(
                identifier
            ) and not self.commands.register_command(identifier, title):
                _fail("/runtime/commands", f"cannot register {identifier!r}")

        def target_within_tabs(context: CommandContext) -> bool:
            target = context.target or self.focus.focused
            while isinstance(target, Widget):
                if isinstance(target, Tabs):
                    return True
                target = target.parent
            return False

        def can_switch(context: CommandContext) -> bool:
            return len(self.forest.views) > 1 and not target_within_tabs(context)

        def disabled(_context: CommandContext) -> str:
            return "active presentation scope does not contain multiple Views"

        self._application_command_handlers.extend(
            (
                self.commands.add_handler(
                    "view.next",
                    HandlerTier.APPLICATION,
                    "",
                    can_switch,
                    lambda _context: self._switch_relative_view(1),
                    disabled,
                ),
                self.commands.add_handler(
                    "view.previous",
                    HandlerTier.APPLICATION,
                    "",
                    can_switch,
                    lambda _context: self._switch_relative_view(-1),
                    disabled,
                ),
            )
        )

        # The keymap supplies shadowable Tab and Shift+Tab defaults.
        def traversal(
            move: Callable[[str], bool], reason: str
        ) -> Callable[[CommandContext], CommandResult]:
            def handler(_context: CommandContext) -> CommandResult:
                if move(reason):
                    return CommandResult.completed()
                return CommandResult.failed("no focusable peer")

            return handler

        for identifier, title, move in (
            ("focus.next", "Focus the next widget", self.focus.focus_next),
            ("focus.previous", "Focus the previous widget", self.focus.focus_previous),
        ):
            if not self.commands.is_registered(identifier):
                if not self.commands.register_command(identifier, title):
                    _fail("/runtime/commands", f"cannot register {identifier!r}")
            self._application_command_handlers.append(
                self.commands.add_handler(
                    identifier, HandlerTier.APPLICATION, "", None, traversal(move, identifier)
                )
            )

        for identifier, title in (
            ("app.diagnostics_dump", "Dump diagnostics"),
            ("app.force_quit_confirmation", "Force quit"),
            ("app.interrupt", "Interrupt"),
            ("app.quit", "Quit"),
            ("app.suspend", "Suspend"),
            ("session.new", "Start a new agent session"),
        ):
            if not self.commands.register_command(identifier, title):
                _fail("/runtime/commands", f"cannot register {identifier!r}")

        if not self.commands.register_command(
            "app.print_above",
            "Print one line above the live region",
            (ArgField("text", ArgKind.STRING, required=True),),
        ):
            _fail("/runtime/commands", "cannot register 'app.print_above'")

        def request_shutdown(_context: CommandContext) -> CommandResult:
            result = self.session.request_shutdown("command: app.quit")
            if result is PostResult.REJECTED:
                return CommandResult.failed("application shutdown queue is full")
            return CommandResult.completed()

        def interrupt(_context: CommandContext) -> CommandResult:
            return CommandResult.completed(
                {"outcome": self.interrupts.interrupt().value}
            )

        def force_quit(_context: CommandContext) -> CommandResult:
            return CommandResult.completed(
                {"outcome": self.interrupts.request_force_quit(True).value}
            )

        def dump_diagnostics(_context: CommandContext) -> CommandResult:
            return CommandResult.completed(
                {
                    "diagnostics": list(self.diagnostics),
                    "persistence": self.persistence_inspection(),
                }
            )

        def suspend(_context: CommandContext) -> CommandResult:
            self.session.suspend_for(
                self.config.suspension_activity or _default_suspension_activity
            )
            return CommandResult.completed()

        def print_above(context: CommandContext) -> CommandResult:
            if not self.session.print_above(context.args["text"]):
                return CommandResult.failed(
                    "app.print_above rejected the line; a structured "
                    "failure was delivered"
                )
            return CommandResult.completed()

        def agent_session_enabled(_context: CommandContext) -> bool:
            return _application_value(self.plan, "profile") == "agent-repl"

        def agent_session_disabled(_context: CommandContext) -> str:
            return "agent/REPL profile is not active"

        for command_id, handler in (
            ("app.force_quit_confirmation", force_quit),
            ("app.interrupt", interrupt),
            ("app.quit", request_shutdown),
            ("app.diagnostics_dump", dump_diagnostics),
            ("app.suspend", suspend),
            ("app.print_above", print_above),
        ):
            self._application_command_handlers.append(
                self.commands.add_handler(
                    command_id,
                    HandlerTier.APPLICATION,
                    "",
                    None,
                    handler,
                )
            )
        self._application_command_handlers.append(
            self.commands.add_handler(
                "session.new",
                HandlerTier.APPLICATION,
                "",
                agent_session_enabled,
                lambda _context: self._start_new_agent_session(),
                agent_session_disabled,
            )
        )

    def _switch_relative_view(self, delta: int) -> CommandResult:
        views = self.forest.views
        if len(views) < 2:
            return CommandResult.failed("presentation scope has fewer than two Views")
        try:
            index = next(
                position
                for position, candidate in enumerate(views)
                if candidate.id == self.view.id
            )
        except StopIteration:
            return CommandResult.failed("selected View is unavailable")
        next_view = views[(index + (1 if delta > 0 else -1)) % len(views)]
        next_root_id = self._mounted_root_ids.get(next_view.id)
        if next_root_id is None:
            return CommandResult.failed("target View root is unavailable")

        previous = self.view
        self._view_focus[previous.id] = self.focus.suspend_scopes()
        try:
            next_scope = self.application.views.lifecycle_scope(next_view.id)
            self.tree.activate_view_root(
                next_root_id,
                next_scope,
                self._view_widget_prefix(next_view.id),
            )
            next_root = self.tree.find(next_root_id)
            if next_root is None:
                raise RuntimeError("activated View root disappeared")
            self.view = next_view
            self._mounted_root_id = next_root_id
            self.control_resolver.select_view(next_view.id)
            self.application.views.activate(next_view.id, "semantic view switch")
            saved = self._view_focus.pop(next_view.id, None)
            if saved is not None:
                self.focus.restore_scopes(saved)
            else:
                target = (
                    self.forest.find(next_view.focus_entry)
                    if next_view.focus_entry is not None
                    else None
                )
                self.focus.push_scope(
                    ScopeConfig(next_view.id, next_root, default_target=target),
                    "view switch",
                )
            self._note_persistence_change()
            return CommandResult.completed({"view_id": next_view.id})
        except Exception as error:
            try:
                if self.focus.scope_depth:
                    self._view_focus[self.view.id] = self.focus.suspend_scopes()
                previous_root_id = self._mounted_root_ids[previous.id]
                previous_scope = self.application.views.lifecycle_scope(previous.id)
                self.tree.activate_view_root(
                    previous_root_id,
                    previous_scope,
                    self._view_widget_prefix(previous.id),
                )
                self.view = previous
                self._mounted_root_id = previous_root_id
                self.control_resolver.select_view(previous.id)
                if self.application.views.active_view != previous.id:
                    self.application.views.activate(previous.id, "view-switch rollback")
                saved = self._view_focus.pop(previous.id, None)
                if saved is not None:
                    self.focus.restore_scopes(saved)
            except Exception:
                self.diagnose("view switch rollback failed")
            return CommandResult.failed(str(error))

    def _install_profile_keybindings(self) -> None:
        if _application_value(self.plan, "profile") != "agent-repl":
            return
        registration = self.router.keymap.add_binding_tracked(
            KeyBinding(
                KeymapLayer.APPLICATION,
                make_chord("\\", ("ctrl",)),
                command="app.force_quit_confirmation",
                provenance="avui:agent-repl-default",
            )
        )
        if registration is None:
            _fail(
                "/runtime/keymap/Ctrl+\\",
                "could not install the agent force-quit binding",
            )
        self._host_keymap_bindings.append(registration)

    def _install_lifecycle_hooks(self) -> None:
        self._async_provider_lifecycle = False

        def resolve_theme(_application: Application) -> None:
            capabilities = self.session.capabilities
            if capabilities is None:
                _fail("/runtime/backend", "terminal capabilities are unavailable")
            self.style_engine.set_capabilities(capabilities)
            self.backend.set_title(_application_value(self.plan, "name"))

        def mount_tree(_application: Application) -> None:
            active_root: Widget | None = None
            for declared_view in self.forest.views:
                if len(declared_view.roots) != 1:
                    _fail(
                        f"/views/{declared_view.id}/roots",
                        "declared View must contain exactly one root",
                    )
                root = declared_view.roots[0]
                active = declared_view.id == self.view.id
                mounted = self.tree.mount_view_root(
                    root,
                    self.application.views.lifecycle_scope(declared_view.id),
                    self._view_widget_prefix(declared_view.id),
                    active=active,
                )
                self._mounted_root_ids[declared_view.id] = root.identifier
                if active:
                    self._mounted_root_id = root.identifier
                    active_root = mounted
            if active_root is None:
                _fail("/views", "selected View was not mounted")
            self.application.views.activate(self.view.id, "declarative startup")
            self.application.drain(4096)
            self._apply_mounted_persistence()
            self._apply_agent_session_persistence()
            self.application.drain(4096)
            self._establish_persistence_baseline()

        def initialize_services(_application: Application) -> None:
            self.command_graph = instantiate_command_graph(
                self.plan,
                RuntimeCommandServices(
                    self.commands,
                    self.router.keymap,
                    self.forest,
                    self.tags.types,
                    self.diagnose,
                ),
            )
            if self.config.activate_providers and not self._async_provider_lifecycle:
                self.providers.start()
            self.application.drain(4096)

        def establish_focus(_application: Application) -> None:
            root_id = self._mounted_root_ids.get(self.view.id)
            root = None if root_id is None else self.tree.find(root_id)
            if root is None:
                _fail("/views", "selected root disappeared during mount")
            target = (
                self.tree.find(self.view.focus_entry)
                if self.view.focus_entry is not None
                else None
            )
            self.focus.push_scope(
                ScopeConfig(self.view.id, root, default_target=target),
                "declarative startup",
            )

        def first_frame_committed(_application: Application) -> None:
            self.tree.note_frame_committed()

        def cancel_services(_application: Application) -> None:
            if self.theme_watcher is not None:
                self.theme_watcher.stop()
            if not self._async_provider_lifecycle:
                self.providers.stop()
            self._prepare_shutdown_persistence()

        def flush_persistence(_application: Application) -> None:
            self._flush_shutdown_persistence()

        def enter_event_loop(_application: Application) -> None:
            if self.theme_watcher is not None:
                self.theme_watcher.start(self._initial_theme_fingerprint)

        def unmount_tree(_application: Application) -> None:
            errors: list[BaseException] = []
            if self.command_graph is not None:
                try:
                    self.command_graph.close()
                except BaseException as error:
                    errors.append(error)
                finally:
                    self.command_graph = None
            while self.focus.scope_depth:
                try:
                    if not self.focus.pop_scope("application shutdown"):
                        break
                except BaseException as error:
                    errors.append(error)
                    break
            if self._confirmation_attached and isinstance(
                self.confirmations, DialogConfirmationService
            ):
                try:
                    self.confirmations.detach()
                except BaseException as error:
                    errors.append(error)
                finally:
                    self._confirmation_attached = False
            try:
                self.tree.shutdown_unmount_all()
            except BaseExceptionGroup as group:
                errors.extend(group.exceptions)
            except BaseException as error:
                errors.append(error)
            finally:
                self._mounted_root_id = ""
                self._mounted_root_ids.clear()
                self._view_focus.clear()
                self._suspended_focus = None
                self._widgets_suspended = False
            if errors:
                raise BaseExceptionGroup("declarative runtime unmount failed", errors)

        for name, callback in (
            ("resolve_theme", resolve_theme),
            ("mount_tree", mount_tree),
            ("init_providers_bindings", initialize_services),
            ("establish_initial_focus", establish_focus),
            ("commit_first_frame", first_frame_committed),
            ("cancel_providers_workers", cancel_services),
            ("unmount_tree", unmount_tree),
            ("flush_diagnostics", flush_persistence),
            ("enter_event_loop", enter_event_loop),
        ):
            self._hooks.append(self.application.set_step_hook(name, callback))

    def _enable_async_provider_lifecycle(self) -> None:
        if self._async_provider_lifecycle:
            return
        if self.application.state is not AppState.CREATED:
            raise RuntimeHostError(
                "/runtime/providers",
                "async provider lifecycle must be selected before startup",
            )
        self._async_provider_lifecycle = True

        async def initialize_providers(_application: Application) -> None:
            if self.config.activate_providers:
                await self.providers.start_async()
            self.application.drain(4096)

        async def stop_providers(_application: Application) -> None:
            errors: list[BaseException] = []
            try:
                await self.providers.stop_async()
            except BaseException as error:
                errors.append(error)
            try:
                await self.workers.shutdown()
            except BaseException as error:
                errors.append(error)
            if len(errors) == 1:
                raise errors[0]
            if errors:
                raise BaseExceptionGroup(
                    "declarative async provider cleanup failed",
                    errors,
                )

        self._hooks.append(
            self.application.set_async_step_hook(
                "init_providers_bindings",
                initialize_providers,
            )
        )
        self._hooks.append(
            self.application.set_async_step_hook(
                "cancel_providers_workers",
                stop_providers,
            )
        )

    def start(self) -> None:
        self.session.start()

    def run(self) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            self._enable_async_provider_lifecycle()
        self.session.run()

    async def run_async(self) -> None:
        self._enable_async_provider_lifecycle()
        await self.session.run_async()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        errors: list[BaseException] = []

        def attempt(callback: Callable[[], object]) -> None:
            try:
                callback()
            except BaseException as error:
                errors.append(error)

        attempt(self.session.close)
        errors.extend(self._detach_event_observers())
        errors.extend(self._detach_host_callbacks())
        if self.theme_watcher is not None:
            attempt(self.theme_watcher.close)
        for identifier in self._hooks:
            try:
                self.application.remove_step_hook(identifier)
            except BaseException as error:
                errors.append(error)
        self._hooks.clear()
        if self.command_graph is not None:
            command_graph = self.command_graph
            self.command_graph = None
            attempt(command_graph.close)
        for identifier in reversed(self._host_keymap_bindings):
            try:
                self.router.keymap.remove_binding(identifier)
            except BaseException as error:
                errors.append(error)
        self._host_keymap_bindings.clear()
        attempt(self.interrupts.close)
        if self._confirmation_attached and isinstance(
            self.confirmations, DialogConfirmationService
        ):
            self._confirmation_attached = False
            attempt(self.confirmations.detach)
        attempt(self.control.close)
        snapshot_control = self.snapshot_control
        self.snapshot_control = None
        if snapshot_control is not None:
            attempt(snapshot_control.close)
        attempt(self.control_sessions.close)
        attempt(self.approvals.close)
        attempt(self.selections.close)
        attempt(self.bindings.close)
        attempt(self.providers.close)
        attempt(self.workers.close)
        persistence_timer = self._persistence_timer
        self._persistence_timer = 0
        if persistence_timer:
            attempt(lambda: self.application.scheduler.cancel(persistence_timer))
        self.persistence_coalescer = None
        persistence_store = self.persistence_store
        self.persistence_store = None
        if persistence_store is not None:
            attempt(persistence_store.close)
        attempt(self.tree.close)
        attempt(self.exports.close)
        attempt(self.control_audit.close)
        audit_store = self.audit_store
        self.audit_store = None
        if audit_store is not None:
            attempt(audit_store.close)
        attempt(self.forest.close)
        composer_editor = self.composer_external_editor
        self.composer_external_editor = None
        if isinstance(composer_editor, CallbackComposerExternalEditor):
            attempt(composer_editor.close)
        attempt(self.models.close)
        self._suspended_focus = None
        self._widgets_suspended = False
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("declarative runtime close failed", errors)

    @property
    def running(self) -> bool:
        return self.application.state is AppState.RUNNING

    def __enter__(self) -> DeclarativeRuntimeHost:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


__all__ = [
    "DeclarativeRuntimeHost",
    "RuntimeHostConfig",
    "RuntimeHostError",
    "make_terminal_backend",
]
