"""Deterministic MCP acceptance harness for the AC-13 scenario pack.

One harness instance is a complete, honest local MCP server deployment over
the neutral control plane: queue + virtual clock + scheduler + audit +
approvals + sessions + policy + dispatcher + :class:`AdapterHost`, with an
:class:`~avui.mcp.McpServerAdapter` registered, explicitly enabled, and
started. Nothing here mocks the adapter, the dispatcher, or the session
registry; the only canned component is the control-object resolver, whose
responses are fixed text so both language realizations can be driven by one
wire script and diffed (AVUI-MCP-015).

The harness is deliberately mirrored by ``cpp_probe/wire_probe.cpp``: same
exposure, same canned resolver data, same grants, same server identity, and
the same deterministic token factory, so the parity transcript is a wire
comparison of the two adapter implementations, not of their fixtures.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from avui.control import (
    AdapterHost,
    ApprovalRegistry,
    ApprovalRisk,
    ApprovalScope,
    ApprovalVerdict,
    AuditLog,
    CapabilityGrant,
    CapabilityPolicyDecision,
    CapabilityPolicyEngine,
    CapabilityPolicyRequest,
    ClientIdentity,
    CommandInvocationAdmission,
    CommandInvocationResult,
    CommandInvocationStart,
    ControlDispatcher,
    ControlOutcome,
    FocusSetResult,
    GrantId,
    InspectionReport,
    ObjectState,
    PropertySetResult,
    SessionRegistry,
    WatchSnapshot,
)
from avui.mcp import (
    MCP_BASELINE,
    CommandToolField,
    CommandToolSource,
    McpPromptArgument,
    McpPromptTemplate,
    McpServerAdapter,
    McpServerExposure,
)
from avui.runtime import EventEmitter, RuntimeQueue, Scheduler, VirtualClock

APP_ADDRESS = "avui://app/demo"
SERVER_INFO: Mapping[str, str] = {"name": "demo", "version": "1.0.0"}
IDENTITY = ClientIdentity("orchestrator", "1.0", "stdio", "same-user")
NO_GRANT_IDENTITY = ClientIdentity("nogrants", "1.0", "stdio", "same-user")

FULL_GRANTS: tuple[CapabilityGrant, ...] = (
    CapabilityGrant(GrantId.TREE_READ, "*"),
    CapabilityGrant(GrantId.STATE_READ, "*"),
    CapabilityGrant(GrantId.COMMAND_INVOKE, "*"),
    CapabilityGrant(GrantId.PROPERTY_WRITE, "*"),
)


def exposure() -> McpServerExposure:
    """The author exposure shared verbatim with the C++ wire probe."""

    return McpServerExposure(
        resource_classes=("view", "widget", "command"),
        operation_tools=("property.set", "focus.set"),
        prompts=(
            McpPromptTemplate(
                "triage-provider",
                "Triage a failing provider",
                "Inspect provider {provider} and report the last "
                "{limit} diagnostics.",
                (
                    McpPromptArgument("provider", "provider id", True),
                    McpPromptArgument("limit", "diagnostic count", False),
                ),
            ),
        ),
    )


def command_sources() -> tuple[CommandToolSource, ...]:
    """The author-exposed command surface shared with the C++ probe."""

    return (
        CommandToolSource(
            "note.append",
            "Append a note",
            "Append one note",
            (CommandToolField("text", "string", True),),
        ),
    )


def granting_policy() -> CapabilityPolicyEngine:
    """Policy point that grants everything (mirrors the C++ probe default)."""

    return CapabilityPolicyEngine(
        lambda _request: CapabilityPolicyDecision.granted()
    )


def consenting_policy() -> CapabilityPolicyEngine:
    """Policy point that routes property writes through operator consent."""

    def resolve(request: CapabilityPolicyRequest) -> CapabilityPolicyDecision:
        if request.grant is GrantId.PROPERTY_WRITE:
            return CapabilityPolicyDecision.consent(
                ApprovalRisk.MODERATE,
                "Changes one validated widget property.",
            )
        return CapabilityPolicyDecision.granted()

    return CapabilityPolicyEngine(resolve)


class CannedResolver:
    """Fixed control-object answers, mirrored by the C++ probe resolver."""

    def __init__(self) -> None:
        self.invocations: list[dict[str, Any]] = []
        self.mutations: list[str] = []
        self.watch_targets: list[str] = []
        self.watches: list[Callable[[ControlOutcome], None]] = []
        self.pending_command = False

    # -- S0 reads ----------------------------------------------------------

    def inspect(self, canonical_target: str) -> InspectionReport:
        return InspectionReport("view", "main", "fake inspection", ())

    def list(self, canonical_scope: str) -> tuple[str, ...]:
        if canonical_scope == APP_ADDRESS:
            return (f"{APP_ADDRESS}/view/main",)
        if canonical_scope == f"{APP_ADDRESS}/view/main":
            return (f"{APP_ADDRESS}/view/main/widget/status",)
        return ()

    def get(self, canonical_target: str) -> ObjectState:
        return ObjectState("widget", "status", canonical_target, {"value": "ok"})

    def watch_snapshot(self, canonical_target: str) -> WatchSnapshot:
        return WatchSnapshot("widget", "status", canonical_target, {"value": "ok"})

    # -- mutations (recorded so scenarios can prove read-only surfaces) ----

    def property_set(
        self, canonical_target: str, property_name: str, value: object
    ) -> PropertySetResult:
        self.mutations.append(f"{canonical_target}:{property_name}")
        return PropertySetResult(value, ())

    def focus_set(self, canonical_target: str) -> FocusSetResult:
        self.mutations.append(f"{canonical_target}:focus")
        return FocusSetResult(canonical_target, None)

    def provider_refresh(self, canonical_target: str, run_id: str) -> object | None:
        self.mutations.append(f"{canonical_target}:refresh")
        return None

    def binding_update(self, canonical_target: str) -> object | None:
        self.mutations.append(f"{canonical_target}:binding")
        return None

    def scroll_to(
        self,
        canonical_target: str,
        row: int | None,
        column: int,
        anchor: object | None,
    ) -> object | None:
        self.mutations.append(f"{canonical_target}:scroll")
        return None

    def selection_apply(
        self, canonical_target: str, ranges: tuple[object, ...]
    ) -> object | None:
        self.mutations.append(f"{canonical_target}:selection")
        return None

    def input_inject(
        self,
        canonical_target: str,
        events: tuple[dict[str, Any], ...],
        trace_id: str,
    ) -> object | None:
        self.mutations.append(f"{canonical_target}:input")
        return None

    # -- commands ----------------------------------------------------------

    def command_invocation_admission(
        self, canonical_target: str, arguments: dict[str, Any]
    ) -> CommandInvocationAdmission:
        return CommandInvocationAdmission(
            "command.invoke", canonical_target, dict(arguments)
        )

    def command_invoke(
        self,
        canonical_target: str,
        arguments: dict[str, Any],
        trace_id: str,
        admission: CommandInvocationAdmission,
        completion: Callable[[CommandInvocationResult], None],
    ) -> CommandInvocationStart | None:
        self.invocations.append(
            {"target": canonical_target, "arguments": dict(arguments)}
        )
        if self.pending_command:
            return CommandInvocationStart("cmd-pending", None)
        return CommandInvocationStart(
            "cmd-1",
            CommandInvocationResult(
                "completed", "cmd-1", {"echo": dict(arguments)}
            ),
        )

    def command_cancel(self, correlation_id: str, reason: str) -> bool:
        return True

    # -- export/snapshot/lifecycle: refused, mirroring the C++ probe -------

    def model_export(
        self,
        canonical_target: str,
        request: Any,
        correlation_id: str,
        completion: Any,
    ) -> object | None:
        return None

    def model_export_cancel(self, correlation_id: str, reason: str) -> bool:
        return True

    def snapshot_capture(
        self, canonical_target: str, correlation_id: str, completion: Any
    ) -> object | None:
        return None

    def snapshot_restore(
        self,
        canonical_target: str,
        snapshot_address: str,
        correlation_id: str,
        completion: Any,
    ) -> object | None:
        return None

    def snapshot_cancel(self, correlation_id: str, reason: str) -> bool:
        return True

    def lifecycle_control(
        self, canonical_target: str, action: str, reason: str, trace_id: str
    ) -> object | None:
        return None


@dataclass
class WireJournal:
    """Ordered wire evidence: requests, responses, and notifications.

    The parity transcript records only what crosses the wire, never server
    internals such as capability tokens or audit timestamps.
    """

    records: list[dict[str, Any]] = field(default_factory=list)

    def request(
        self, server: str, peer: str, message: Mapping[str, Any]
    ) -> None:
        self.records.append(
            {"kind": "request", "server": server, "peer": peer, "document": dict(message)}
        )

    def response(
        self, server: str, peer: str, document: Mapping[str, Any]
    ) -> None:
        self.records.append(
            {"kind": "response", "server": server, "peer": peer, "document": dict(document)}
        )

    def notification(self, method: str, params: Mapping[str, Any]) -> None:
        self.records.append(
            {
                "kind": "notification",
                "server": "main",
                "peer": "",
                "document": {"method": method, "params": dict(params)},
            }
        )

    def transcript(self) -> list[dict[str, Any]]:
        return list(self.records)


class Ac13Harness:
    """One complete local MCP deployment over the neutral control plane."""

    def __init__(
        self,
        *,
        allow_compat: bool = False,
        pending_command: bool = False,
        policy: CapabilityPolicyEngine | None = None,
        grants: tuple[CapabilityGrant, ...] | None = None,
    ) -> None:
        self.queue = RuntimeQueue()
        self.clock = VirtualClock()
        self.scheduler = Scheduler(self.clock, self.queue)
        self.sequence = 0
        self.next_token = 0

        def next_sequence() -> int:
            self.sequence += 1
            return self.sequence

        def token_factory() -> str:
            self.next_token += 1
            value = f"capt_ac13_token_{self.next_token:04d}"
            self.issued_tokens.append(value)
            return value

        self.emitter = EventEmitter(next_sequence, self.clock, "ac13-mcp")
        self.audit = AuditLog()
        self.approvals = ApprovalRegistry(
            APP_ADDRESS,
            self.scheduler,
            self.emitter,
            audit=self.audit,
        )
        self.sessions = SessionRegistry(
            APP_ADDRESS,
            self.scheduler,
            self.emitter,
            approvals=self.approvals,
            token_factory=token_factory,
            audit=self.audit,
        )
        self.resolver = CannedResolver()
        self.resolver.pending_command = pending_command
        self.policy = policy if policy is not None else granting_policy()
        self.dispatcher = ControlDispatcher(
            self.queue,
            self.scheduler,
            self.resolver,
            sessions=self.sessions,
            approvals=self.approvals,
            audit=self.audit,
            policy=self.policy,
        )
        self.host = AdapterHost(
            APP_ADDRESS,
            self.queue,
            self.scheduler,
            self.sessions,
            self.approvals,
            self.dispatcher,
            audit=self.audit,
        )
        self.notifications: list[tuple[str, dict[str, Any]]] = []
        self.issued_tokens: list[str] = []
        self.consent_approvals: list[str] = []
        self.grants = FULL_GRANTS if grants is None else grants
        self.allow_compat = allow_compat
        self.adapter = self._build_adapter()
        self.host.register_adapter(self.adapter)
        self.journal = WireJournal()

    # -- construction ------------------------------------------------------

    def _grant_issuer(
        self, identity: ClientIdentity, version: str
    ) -> tuple[CapabilityGrant, ...]:
        if identity.name == NO_GRANT_IDENTITY.name:
            return ()
        return self.grants

    def _build_adapter(self) -> McpServerAdapter:
        return McpServerAdapter(
            app_address=APP_ADDRESS,
            exposure=exposure(),
            server_info=SERVER_INFO,
            allow_compat=self.allow_compat,
            grant_issuer=self._grant_issuer,
            command_sources=command_sources,
            pump=self.pump,
            notification_sink=self._notification_sink,
            cancel=self.dispatcher.cancel,
            reject=self._reject_session,
        )

    def _notification_sink(self, method: str, params: Mapping[str, Any]) -> None:
        self.notifications.append((method, dict(params)))
        if method == "notifications/progress" and params.get("message") == (
            "consent required"
        ):
            meta = params.get("_meta", {})
            consent = str(meta.get("avui.consent", ""))
            if consent:
                self.consent_approvals.append(consent.rsplit("/", 1)[-1])

    def _reject_session(self, identifier: str, trace_id: str, reason: str) -> None:
        self.sessions.reject(identifier, trace_id, reason)

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        """Explicit author enablement, then start (AVUI-CTL-008)."""

        self.host.set_enabled("mcp", True, "author")
        self.host.start("mcp")

    def core(self) -> Any:
        assert self.adapter.core is not None
        return self.adapter.core

    def pump(self) -> None:
        while self.queue.drain(4096) > 0:
            pass

    def close(self) -> None:
        self.host.close()
        self.dispatcher.close()
        self.sessions.close()
        self.approvals.close()
        self.audit.close()

    # -- client-side driving -----------------------------------------------

    def open_client(
        self, peer_id: str = "peer-1", identity: ClientIdentity = IDENTITY
    ) -> None:
        self.core().open_peer(peer_id, identity)

    def initialize(
        self,
        peer_id: str = "peer-1",
        *,
        request_id: Any = 0,
        version: str = MCP_BASELINE,
        extra_params: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        params: dict[str, Any] = {
            "protocolVersion": version,
            "capabilities": {},
            "clientInfo": {"name": "ac13-probe", "version": "1"},
        }
        if extra_params:
            params.update(extra_params)
        return self.request(
            peer_id,
            {"jsonrpc": "2.0", "id": request_id, "method": "initialize", "params": params},
        )

    def connect(
        self,
        peer_id: str = "peer-1",
        identity: ClientIdentity = IDENTITY,
        *,
        version: str = MCP_BASELINE,
    ) -> dict[str, Any] | None:
        self.open_client(peer_id, identity)
        return self.initialize(peer_id, version=version)

    def request(self, peer_id: str, message: Mapping[str, Any]) -> dict[str, Any] | None:
        """Send one JSON-RPC request and journal the exchange."""

        self.journal.request("main", peer_id, message)
        response = self.core().handle_message(peer_id, dict(message))
        if response is not None:
            self.journal.response("main", peer_id, response)
        return response

    def send_raw(self, peer_id: str, text: str) -> dict[str, Any] | None:
        """Send one malformed raw frame (journal keeps the literal text)."""

        self.journal.request(
            "main", peer_id, {"raw": text[:64], "rawBytes": len(text.encode("utf-8"))}
        )
        response = self.core().handle_message(peer_id, text)
        if response is not None:
            self.journal.response("main", peer_id, response)
        return response

    def drain_ready(self) -> list[dict[str, Any]]:
        entries = self.core().take_ready()
        responses: list[dict[str, Any]] = []
        for peer, document in entries:
            self.journal.response("main", peer, document)
            responses.append(document)
        return responses

    def flush_notifications(self) -> list[tuple[str, dict[str, Any]]]:
        flushed = list(self.notifications)
        self.notifications.clear()
        for method, params in flushed:
            self.journal.notification(method, params)
        return flushed

    # -- consent ------------------------------------------------------------

    def pending_approval_id(self) -> str | None:
        """The newest live consent approval id, from the consent ledger."""

        for approval_id in reversed(self.consent_approvals):
            record = self.approvals.find(approval_id)
            if record is not None and not record.terminal:
                return approval_id
        return None

    def decide(self, verdict: ApprovalVerdict) -> None:
        approval_id = self.pending_approval_id()
        assert approval_id is not None, "no pending consent approval to decide"
        self.approvals.present(approval_id)
        self.approvals.decide_operator(approval_id, verdict, ApprovalScope.ONCE)
        self.pump()

    # -- oversight ----------------------------------------------------------

    def audit_events(self) -> list[str]:
        return [record.event for record in self.audit.records]

    def session_state(self, peer_id: str) -> str | None:
        record = self.sessions.find(peer_id)
        return None if record is None else record.state.value


__all__ = [
    "APP_ADDRESS",
    "FULL_GRANTS",
    "IDENTITY",
    "NO_GRANT_IDENTITY",
    "SERVER_INFO",
    "Ac13Harness",
    "CannedResolver",
    "WireJournal",
    "command_sources",
    "consenting_policy",
    "exposure",
    "granting_policy",
]
