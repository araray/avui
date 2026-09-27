"""Deterministic fixtures and the exact environment record for AC-12.

Two harnesses cover the catalog row:

- :class:`ControlPlaneHarness` — a real protocol-neutral control plane
  (session registry, approval registry with audit, capability policy engine,
  dispatcher) over one destructive provider-exposed tool, exactly the
  [file 10, §11.7.2] worked-example topology driven by ``avui.control/v1``
  envelopes.
- :class:`ApprovalSurfaceHarness` — the ``AgentApproval`` overlay mounted in
  a real widget tree with focus, keymap routing, and canvas painting, so
  presentation lifecycle and the ``Esc``-denies policy are observable
  headlessly.

Both run on virtual clocks with fixed audit timestamps, so two runs of the
same scenario emit byte-identical canonical result records.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from framework.environment import capture_local_environment

from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandExposure,
    CommandRegistry,
    CommandResult,
    HandlerTier,
)
from avui.control import (
    ApprovalOrigin,
    ApprovalOriginKind,
    ApprovalRegistry,
    ApprovalRequest,
    ApprovalRisk,
    AuditLog,
    CapabilityGrant,
    CapabilityPolicyEngine,
    ClientIdentity,
    ControlDispatcher,
    ControlEnvelope,
    GrantId,
    RememberedPolicyRegistry,
    RuntimeControlObjectResolver,
    SessionAdapter,
    SessionRegistry,
)
from avui.data import (
    BindingContext,
    BindingEngine,
    ModelRegistry,
    ProviderConfig,
    ProviderManager,
    StaticProvider,
)
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.runtime import (
    Application,
    EventEmitter,
    RuntimeQueue,
    Scheduler,
    VirtualClock,
)
from avui.runtime.event import Event
from avui.widget import Widget, WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import ApprovalPreviewService, Button, Stack

# The batch base commit the pack was authored against; cited as the evidence
# commit of every result record (AVUI-TEST-032 records cite a commit).
EVIDENCE_COMMIT = "9a8b730"
EVIDENCE_MILESTONE = "M6"
TERMINAL_PROFILE = "TP-HEADLESS-80x24"
ARTIFACT_MAX_BYTES = 4_194_304

APP_ADDRESS = "avui://app/agentops"
COMMAND_TARGET = "avui://app/agentops/command/deploy.wipe"
DESTRUCTIVE_TOOL = "deploy.wipe"
SECRET_ARGUMENT = "tok_9f21-live-secret-value"
FIXED_AUDIT_TIMESTAMP = "2026-09-01T10:14:03.512Z"

_MEMORY_MIB = 32_768


def acceptance_environment() -> dict[str, Any]:
    """One complete, locally truthful, run-stable environment record."""

    return capture_local_environment(
        hardware_class="swarm-b07-s5-acceptance-host",
        memory_mib=_MEMORY_MIB,
        terminal_profile=TERMINAL_PROFILE,
        limits={
            "artifact_max_bytes": ARTIFACT_MAX_BYTES,
            "artifact_max_files": 64,
            "step_timeout_ms": 30_000,
        },
    )


def envelope(
    method: str,
    target: str,
    arguments: dict[str, object] | None = None,
    *,
    identifier: str,
    session_id: str | None = None,
    capability_token: str | None = None,
    trace_id: str | None = None,
) -> ControlEnvelope:
    document: dict[str, object] = {
        "envelope": "avui.control/v1",
        "id": identifier,
        "method": method,
        "target": target,
        "arguments": arguments or {},
        "traceId": trace_id if trace_id is not None else f"trace-{identifier}",
    }
    if session_id is not None:
        document["sessionId"] = session_id
    if capability_token is not None:
        document["capabilityToken"] = capability_token
    return ControlEnvelope.from_json(document)


@dataclass(slots=True)
class ControlPlaneHarness:
    """The [file 10, §11.7.2] worked-example topology, locally."""

    clock: VirtualClock
    application: Application
    providers: ProviderManager
    models: ModelRegistry
    bindings: BindingEngine
    emitter: EventEmitter
    commands: CommandRegistry
    audit: AuditLog
    approvals: ApprovalRegistry
    remembered: RememberedPolicyRegistry
    sessions: SessionRegistry
    resolver: RuntimeControlObjectResolver
    policy: CapabilityPolicyEngine
    tree: WidgetTree
    dispatcher: ControlDispatcher
    granted_session: bool = False
    active_token: str = ""
    events: list[Event] = field(default_factory=list)
    executed: list[dict[str, object]] = field(default_factory=list)
    diagnostics: list[str] = field(default_factory=list)

    def drain(self) -> None:
        self.application.queue.drain(4096)

    def connect_session(self, session_id: str = "review-agent") -> str:
        self.sessions.connect(
            session_id,
            SessionAdapter.MCP,
            ClientIdentity("review-agent", "1.2", "stdio", "same-user"),
            f"trace-connect-{session_id}",
        )
        self.sessions.authenticate(session_id, f"trace-auth-{session_id}")
        activation = self.sessions.activate(
            session_id,
            ("2026-07-28",),
            (CapabilityGrant(GrantId.PROVIDER_EXEC, "*"),)
            if self.granted_session
            else (),
            f"trace-active-{session_id}",
        )
        self.active_token = activation.token.value
        return self.active_token

    def call_tool(
        self,
        identifier: str,
        token: str,
        session_id: str = "review-agent",
        *,
        arguments: dict[str, object] | None = None,
        outcomes: list[Any] | None = None,
    ) -> list[Any]:
        collected: list[Any] = [] if outcomes is None else outcomes
        assert self.dispatcher.submit(
            envelope(
                "command.invoke",
                COMMAND_TARGET,
                arguments
                or {"secret": SECRET_ARGUMENT, "confirm": True},
                identifier=identifier,
                session_id=session_id,
                capability_token=token,
            ),
            collected.append,
        )
        self.drain()
        return collected

    def close(self) -> None:
        self.dispatcher.close()
        self.bindings.close()
        self.models.close()
        self.providers.shutdown()
        self.sessions.close()
        self.approvals.close()
        self.audit.close()
        self.tree.close()
        self.application.queue.drain(4096)


def _destructive_command(harness: ControlPlaneHarness) -> None:
    harness.providers.add(
        StaticProvider(ProviderConfig("deploy"), {"state": "live"})
    )
    assert harness.commands.register_command(
        DESTRUCTIVE_TOOL,
        "Wipe the deployment target",
        (
            ArgField("secret", ArgKind.STRING, required=True, sensitive=True),
            ArgField("confirm", ArgKind.BOOLEAN, required=True),
        ),
        CommandExposure.provider("deploy"),
    )

    def wipe(context: CommandContext) -> CommandResult:
        harness.executed.append(
            {
                "target": str(context.target),
                "args": dict(context.args),
                "trace": context.trace_id,
            }
        )
        return CommandResult.completed({"wiped": True})

    harness.commands.add_handler(
        DESTRUCTIVE_TOOL, HandlerTier.APPLICATION, "", None, wipe
    )


def make_control_plane(
    *,
    trusted: bool = False,
    granted_session: bool = False,
    policy: CapabilityPolicyEngine | None = None,
) -> ControlPlaneHarness:
    """Build the destructive-tool control plane.

    Untrusted (default): the session carries no grants, so the destructive
    provider command is critical-side-effect consent (high risk, deny
    timeout) exactly per the default policy engine. Trusted: a remembered
    policy registry is wired into both the approval registry and the policy
    engine, and the session activates with the ``provider.exec`` grant so a
    custom resolver can mark the tool sensitive per Table 11.11 escalation.
    """

    clock = VirtualClock(0)
    application = Application("agentops", clock)
    application.views.add("main")
    providers = ProviderManager(application)
    models = ModelRegistry(application)
    bindings = BindingEngine(application, BindingContext(providers, models, None))
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "ac12-acceptance")
    audit = AuditLog(timestamp_factory=lambda: FIXED_AUDIT_TIMESTAMP)
    remembered = RememberedPolicyRegistry(
        trusted=trusted,
        wall_time_ms=lambda: clock.now_ms,
    )
    approvals = ApprovalRegistry(
        APP_ADDRESS,
        application.scheduler,
        emitter,
        audit=audit,
        trusted=trusted,
        remembered_allowed=trusted,
        remembered_policy=remembered if trusted else None,
    )
    events: list[Event] = []
    sessions = SessionRegistry(
        APP_ADDRESS,
        application.scheduler,
        EventEmitter(next_sequence, clock, "ac12-sessions"),
        approvals=approvals,
        audit=audit,
    )
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    router.set_view_id_provider(lambda: "main")
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            address_prefix="avui://app/agentops/view/main/widget/",
            focus_manager=focus,
            router=router,
        )
    )
    diagnostics: list[str] = []
    root = Widget(WidgetConfig("root", type_name="Stack"))
    root.set_focusable(True)
    child = Widget(WidgetConfig("status", type_name="Label"))
    child.set_focusable(True)
    root.add_child(child)
    tree.mount_root(root)
    application.queue.drain(4096)
    resolver = RuntimeControlObjectResolver(
        application,
        tree,
        "main",
        providers=providers,
        models=models,
        bindings=bindings,
        commands=commands,
        approvals=approvals,
        sessions=sessions,
        diagnostics=diagnostics,
    )

    if policy is None and trusted:

        def resolve(request: Any) -> Any:
            from avui.control import (
                ApprovalRisk as Risk,
            )
            from avui.control import (
                AuthorizationResult,
                CapabilityPolicyDecision,
            )

            if (
                request.grant is GrantId.PROVIDER_EXEC
                and request.authorization is AuthorizationResult.GRANTED
            ):
                return CapabilityPolicyDecision.consent(
                    Risk.HIGH,
                    "Wipes the deployment target irreversibly; the tool is "
                    "marked sensitive by policy.",
                    reason="destructive tool requires operator consent",
                )
            if request.authorization is AuthorizationResult.GRANTED:
                return CapabilityPolicyDecision.granted()
            return CapabilityPolicyDecision.denied()

        policy = CapabilityPolicyEngine(resolve, remembered=remembered)

    harness = ControlPlaneHarness(
        clock=clock,
        application=application,
        providers=providers,
        models=models,
        bindings=bindings,
        emitter=emitter,
        commands=commands,
        audit=audit,
        approvals=approvals,
        remembered=remembered,
        sessions=sessions,
        resolver=resolver,
        policy=policy if policy is not None else CapabilityPolicyEngine(),
        tree=tree,
        dispatcher=None,  # type: ignore[arg-type]
        granted_session=granted_session,
        events=events,
    )
    harness.dispatcher = ControlDispatcher(
        application.queue,
        application.scheduler,
        resolver,
        sessions,
        approvals,
        audit,
        harness.policy,
    )
    _destructive_command(harness)
    return harness


def destructive_request(
    identifier: str,
    *,
    timeout_ms: int = 60_000,
    session_id: str = "",
) -> ApprovalRequest:
    """One destructive filesystem-write request for the overlay harness."""

    return ApprovalRequest(
        identifier,
        "filesystem.write",
        "write-file",
        "avui://app/agentops/view/main/widget/editor",
        {
            "path": "/workspace/deploy.lock",
            "argv": ["deploy", "wipe", "--yes"],
            "token": "[REDACTED]",
        },
        ApprovalOrigin(
            ApprovalOriginKind.EXTERNAL,
            "review-agent",
            "1.2",
            "stdio",
            "mcp",
            "local-process",
        ),
        ApprovalRisk.HIGH,
        f"trace-{identifier}",
        "Overwrite the deployment lock file with the proposed content",
        preview_ref="avui://app/agentops/view/main/widget/proposal",
        data_leaving=False,
        timeout_ms=timeout_ms,
        session_id=session_id,
    )


class PreviewStore(ApprovalPreviewService):
    """A deterministic trusted preview resolver for the overlay harness."""

    def __init__(self) -> None:
        from avui.widgets import ApprovalPreview, ApprovalPreviewKind

        super().__init__()
        self.resolutions: list[str] = []
        self.previews = {
            "avui://app/agentops/view/main/widget/proposal": ApprovalPreview(
                ApprovalPreviewKind.UNIFIED_DIFF,
                "deploy.lock",
                (
                    "--- a/deploy.lock\n"
                    "+++ b/deploy.lock\n"
                    "@@ -1 +1 @@\n"
                    "-locked=false\n"
                    "+locked=true\n"
                ),
            )
        }

    def resolve(self, canonical_reference: str) -> Any:
        self.resolutions.append(canonical_reference)
        return self.previews.get(canonical_reference)


@dataclass(slots=True)
class ApprovalSurfaceHarness:
    """The mounted AgentApproval overlay with focus and key routing."""

    queue: RuntimeQueue
    clock: VirtualClock
    scheduler: Scheduler
    emitter: EventEmitter
    commands: CommandRegistry
    focus: FocusManager
    router: EventRouter
    tree: WidgetTree
    approvals: ApprovalRegistry
    audit: AuditLog
    previews: PreviewStore
    base: Stack
    invoker: Button
    approval: Any

    def drain(self) -> None:
        for _pass in range(10):
            self.queue.drain()

    def key(self, value: str) -> None:
        self.router.dispatch_input(
            self.emitter.emit(
                "input.key.pressed", {"key": value, "repeat": False}
            )
        )

    def request(self, identifier: str, **kwargs: Any) -> None:
        self.approvals.create(destructive_request(identifier, **kwargs))

    def close(self) -> None:
        self.tree.shutdown_unmount_all()
        self.drain()
        self.approvals.close()
        self.audit.close()
        self.tree.close()


def make_approval_surface() -> ApprovalSurfaceHarness:
    from avui.widgets import AgentApproval

    queue = RuntimeQueue()
    clock = VirtualClock(2_000)
    scheduler = Scheduler(clock, queue)
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "ac12-surface")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    router.set_view_id_provider(lambda: "main")
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            command_registry=commands,
            focus_manager=focus,
            router=router,
        )
    )
    audit = AuditLog(timestamp_factory=lambda: FIXED_AUDIT_TIMESTAMP)
    approvals = ApprovalRegistry(
        APP_ADDRESS,
        scheduler,
        emitter,
        audit=audit,
    )
    previews = PreviewStore()
    tree.attach_approval_services(approvals, previews)
    base = Stack(WidgetConfig("base"))
    invoker = Button(WidgetConfig("invoke"))
    invoker.set_text("Run agent")
    approval = AgentApproval(WidgetConfig("approval"))
    base.add_child(invoker)
    base.add_child(approval)
    tree.mount_root(base)
    queue.drain()
    focus.push_scope(ScopeConfig("main", base, invoker), "main-view")
    assert focus.request_focus(invoker, "fixture-init")
    return ApprovalSurfaceHarness(
        queue=queue,
        clock=clock,
        scheduler=scheduler,
        emitter=emitter,
        commands=commands,
        focus=focus,
        router=router,
        tree=tree,
        approvals=approvals,
        audit=audit,
        previews=previews,
        base=base,
        invoker=invoker,
        approval=approval,
    )


__all__ = [
    "APP_ADDRESS",
    "ARTIFACT_MAX_BYTES",
    "COMMAND_TARGET",
    "DESTRUCTIVE_TOOL",
    "EVIDENCE_COMMIT",
    "EVIDENCE_MILESTONE",
    "SECRET_ARGUMENT",
    "TERMINAL_PROFILE",
    "ApprovalSurfaceHarness",
    "ControlPlaneHarness",
    "acceptance_environment",
    "destructive_request",
    "envelope",
    "make_approval_surface",
    "make_control_plane",
]
