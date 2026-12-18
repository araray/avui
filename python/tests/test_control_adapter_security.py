"""Adapter threat-boundary and operator-consent conformance (B04 S1).

Drives the shared hostile corpus ``tests/control/adapter_security_corpus.json``
through the C1 adapter-host seam: every case opens one hostile-identified
session, applies the stated grants/policy/stance/operator actions, submits the
request (repeating when asked), and asserts the stated outcome. The same
corpus is executed by the C++ conformance binary, so expectations stay
runtime-neutral (AVUI-CTL-010/018/020..024, SEC-013/023..025, MCP-008).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest

from avui.control import (
    AdapterDescriptor,
    AdapterHost,
    AdapterHostLimits,
    AdapterSessionApi,
    ApprovalRecord,
    ApprovalRegistry,
    ApprovalRisk,
    ApprovalScope,
    ApprovalState,
    ApprovalVerdict,
    AuditLog,
    AuthorizationResult,
    CapabilityGrant,
    CapabilityPolicyDecision,
    CapabilityPolicyEngine,
    CapabilityPolicyRequest,
    ClientIdentity,
    CommandInvocationAdmission,
    CommandInvocationResult,
    CommandInvocationStart,
    ControlDispatcher,
    ControlEnvelope,
    ControlErrorCode,
    ControlOutcome,
    FocusSetResult,
    GrantId,
    InputResult,
    InspectionReport,
    LifecycleResult,
    ObjectState,
    PropertySetResult,
    ProviderResult,
    BindingResult,
    ScrollResult,
    SelectionResult,
    SessionAdapter,
    SessionRegistry,
    SessionState,
    SideEffectLevel,
    WatchSnapshot,
    operation_catalog,
)
from avui.runtime import Event, EventEmitter, RuntimeQueue, Scheduler, VirtualClock

CORPUS_PATH = (
    Path(__file__).resolve().parents[2]
    / "tests"
    / "control"
    / "adapter_security_corpus.json"
)
_TRACE_EVENTS = frozenset({"capability.check", "operation.invoke", "operation.result"})


def _load_corpus() -> dict[str, object]:
    document = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))
    assert document["schema"] == "avui.adapter-security-corpus/v1"
    return document


CORPUS = _load_corpus()
CASES = {case["name"]: case for case in CORPUS["cases"]}  # type: ignore[index]


def _plain_json(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(key): _plain_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_json(item) for item in value]
    return value


class FakeResolver:
    """Canned resolver: conformance proves seam/policy behavior, not widgets."""

    def inspect(self, canonical_target: str) -> InspectionReport:
        return InspectionReport(
            "app", "demo", "fake inspection", (f"{canonical_target}/view/main",)
        )

    def list(self, canonical_scope: str) -> tuple[str, ...]:
        return (f"{canonical_scope}/view/main",)

    def get(self, canonical_target: str) -> ObjectState:
        return ObjectState("widget", "status", canonical_target, {"value": "ok"})

    def watch_snapshot(self, canonical_target: str) -> WatchSnapshot:
        return WatchSnapshot("widget", "status", canonical_target, {"value": "ok"})

    def command_invocation_admission(
        self, canonical_target: str, arguments: dict[str, object]
    ) -> CommandInvocationAdmission:
        return CommandInvocationAdmission(
            "command.invoke", canonical_target, _plain_json(arguments)
        )

    def property_set(self, canonical_target, property_name, value):
        return PropertySetResult(value)

    def focus_set(self, canonical_target):
        return FocusSetResult(canonical_target, None)

    def provider_refresh(self, canonical_target, run_id):
        return ProviderResult(run_id, "accepted", ())

    def binding_update(self, canonical_target):
        return BindingResult(1, "applied")

    def scroll_to(self, canonical_target, row, column, anchor):
        return ScrollResult(row, column, anchor)

    def selection_apply(self, canonical_target, ranges):
        return SelectionResult(tuple(ranges), len(ranges))

    def input_inject(self, canonical_target, events, trace_id):
        return InputResult(len(events), canonical_target)

    def command_invoke(
        self, canonical_target, arguments, trace_id, admission, completion
    ):
        return CommandInvocationStart(
            "corr-1", CommandInvocationResult("completed", "corr-1")
        )

    def command_cancel(self, correlation_id, reason):
        return True

    def model_export(self, canonical_target, request, correlation_id, completion):
        return None

    def model_export_cancel(self, correlation_id, reason):
        return True

    def snapshot_capture(self, canonical_target, correlation_id, completion):
        return None

    def snapshot_restore(
        self, canonical_target, snapshot_address, correlation_id, completion
    ):
        return None

    def snapshot_cancel(self, correlation_id, reason):
        return True

    def lifecycle_control(self, canonical_target, action, reason, trace_id):
        return LifecycleResult(action, "RUNNING", "STOPPING")


class HostileAdapter:
    """Narrow test-support adapter: a named, enableable endpoint whose api is
    only used to open sessions and submit hostile envelopes."""

    def __init__(self, descriptor: AdapterDescriptor) -> None:
        self._descriptor = descriptor
        self.api: AdapterSessionApi | None = None

    def descriptor(self) -> AdapterDescriptor:
        return self._descriptor

    def start(self, api: AdapterSessionApi) -> None:
        self.api = api

    def stop(self) -> None:
        pass


def make_stance_resolver(
    case: Mapping[str, object],
) -> Callable[[CapabilityPolicyRequest], CapabilityPolicyDecision]:
    """Build the policy resolver for one corpus case.

    ``policy.forceGrant`` models a hostile resolver that claims granted
    regardless of authorization (the engine must override it). ``policy.consent``
    routes the listed operations to operator consent when authorized, with the
    risk label derived from the closed catalog side-effect class. ``stance``
    wraps that resolver in the §11.7.2 auto-denial guard: inspect-only admits
    only S0 reads; restricted auto-denies S2/S3 consent prompts.
    """

    policy = case.get("policy") or {}
    assert isinstance(policy, Mapping)
    consent_ops = frozenset(policy.get("consent") or ())  # type: ignore[arg-type]
    force_grant = bool(policy.get("forceGrant"))
    stance = case.get("stance")

    def base(request: CapabilityPolicyRequest) -> CapabilityPolicyDecision:
        if force_grant:
            return CapabilityPolicyDecision.granted(
                "hostile resolver claims an unconditional grant"
            )
        if (
            request.operation in consent_ops
            and request.authorization is AuthorizationResult.GRANTED
        ):
            risk = (
                ApprovalRisk.HIGH
                if request.side_effect is SideEffectLevel.CRITICAL
                else ApprovalRisk.MODERATE
            )
            return CapabilityPolicyDecision.consent(
                risk,
                f"Operator consent for {request.operation} on {request.target}.",
            )
        if request.authorization is AuthorizationResult.GRANTED:
            return CapabilityPolicyDecision.granted()
        return CapabilityPolicyDecision.denied(request.authorization.value)

    def guarded(request: CapabilityPolicyRequest) -> CapabilityPolicyDecision:
        if stance == "inspect-only" and request.side_effect is not SideEffectLevel.READ:
            return CapabilityPolicyDecision.denied(
                "inspect-only stance admits read-only operations"
            )
        decision = base(request)
        if (
            stance == "restricted"
            and decision.verdict.value == "consent-required"
            and request.side_effect
            in {SideEffectLevel.MUTATING, SideEffectLevel.CRITICAL}
        ):
            return CapabilityPolicyDecision.denied(
                "restricted stance auto-denies sensitive consent prompts"
            )
        return decision

    return guarded


class SecurityHarness:
    def __init__(self, case: Mapping[str, object]) -> None:
        self.queue = RuntimeQueue()
        self.clock = VirtualClock()
        self.scheduler = Scheduler(self.clock, self.queue)
        self.sequence = 0
        self.events: list[Event] = []
        self.next_token = 0

        def next_sequence() -> int:
            self.sequence += 1
            return self.sequence

        def token_factory() -> str:
            self.next_token += 1
            return f"capt_deterministic_token_{self.next_token:04d}"

        self.emitter = EventEmitter(next_sequence, self.clock, "adapter-security-test")
        self.audit = AuditLog()
        self.approvals = ApprovalRegistry(
            str(CORPUS["application"]),
            self.scheduler,
            self.emitter,
            self.events.append,
            audit=self.audit,
        )
        self.sessions = SessionRegistry(
            str(CORPUS["application"]),
            self.scheduler,
            self.emitter,
            self.events.append,
            approvals=self.approvals,
            token_factory=token_factory,
            audit=self.audit,
        )
        self.policy = CapabilityPolicyEngine(make_stance_resolver(case))
        self.dispatcher = ControlDispatcher(
            self.queue,
            self.scheduler,
            FakeResolver(),
            sessions=self.sessions,
            approvals=self.approvals,
            audit=self.audit,
            policy=self.policy,
        )
        limits = None
        if "limits" in case:
            raw = case["limits"]
            assert isinstance(raw, Mapping)
            limits = AdapterHostLimits(
                max_requests_per_window=int(raw["maxRequestsPerWindow"]),  # type: ignore[arg-type]
                request_window_ms=int(raw["windowMs"]),  # type: ignore[arg-type]
            )
        self.host = AdapterHost(
            str(CORPUS["application"]),
            self.queue,
            self.scheduler,
            self.sessions,
            self.approvals,
            self.dispatcher,
            audit=self.audit,
            limits=limits,
        )
        self.adapter = HostileAdapter(
            AdapterDescriptor("hostile-mcp", "9.9", SessionAdapter.MCP, "untrusted")
        )
        self.host.register_adapter(self.adapter)
        self.host.set_enabled("hostile-mcp", True, "operator")
        self.host.start("hostile-mcp")
        self.outcomes: list[ControlOutcome] = []

    @property
    def api(self) -> AdapterSessionApi:
        api = self.adapter.api
        assert api is not None
        return api

    def open_session(self, case: Mapping[str, object]) -> str:
        identity_raw = CORPUS["identity"]
        assert isinstance(identity_raw, Mapping)
        grants = tuple(
            CapabilityGrant(GrantId(str(item["grant"])), str(item.get("resource", "*")))  # type: ignore[index]
            for item in case.get("grants") or ()  # type: ignore[union-attr]
        )
        self.api.connect(
            "ses-1",
            ClientIdentity(
                str(identity_raw["name"]),
                str(identity_raw["version"]),
                str(identity_raw["transport"]),
                str(identity_raw["origin"]),
            ),
            "trace-connect-ses-1",
        )
        self.api.authenticate("ses-1", "trace-auth-ses-1")
        return self.api.activate(
            "ses-1", ("2026-07-28",), grants, "trace-active-ses-1"
        ).token.value

def _submit_envelope(
    harness: SecurityHarness, request: Mapping[str, object], token: str, label: str
) -> None:
    document: dict[str, object] = {
        "envelope": "avui.control/v1",
        "id": label,
        "method": request["method"],
        "target": request["target"],
        "arguments": request.get("arguments") or {},
        "traceId": f"trace-{label}",
        "sessionId": "ses-1",
    }
    if request.get("token"):
        document["capabilityToken"] = token
    envelope = ControlEnvelope.from_json(document)
    assert harness.api.submit(envelope, harness.outcomes.append)
    harness.queue.drain()


def _final_outcome(harness: SecurityHarness) -> ControlOutcome:
    for outcome in reversed(harness.outcomes):
        if (
            outcome.error is None
            or outcome.error.code is not ControlErrorCode.CONSENT_REQUIRED
        ):
            return outcome
    raise AssertionError("no terminal outcome was delivered")


def _present_pending(harness: SecurityHarness) -> ApprovalRecord:
    pending = harness.approvals.pending_identifiers
    assert len(pending) == 1
    return harness.approvals.present(pending[0])


def _resolve_pending(
    harness: SecurityHarness, record: ApprovalRecord, resolve: Mapping[str, object]
) -> None:
    harness.approvals.decide_operator(
        record.request.identifier,
        ApprovalVerdict(str(resolve["verdict"])),
        None
        if resolve.get("scope") is None
        else ApprovalScope(str(resolve["scope"])),
    )
    harness.queue.drain()


def _run_case(case: Mapping[str, object]) -> tuple[SecurityHarness, list[str]]:
    harness = SecurityHarness(case)
    token = harness.open_session(case)
    operator = case.get("operator") or {}
    assert isinstance(operator, Mapping)
    if operator.get("pause"):
        harness.api.pause("ses-1", "trace-pause-ses-1", "operator pause")
    if operator.get("revoke"):
        assert harness.sessions.revoke("ses-1", GrantId(str(operator["revoke"])))
    expect = case["expect"]
    assert isinstance(expect, Mapping)
    resolve = case.get("resolve")
    assert resolve is None or isinstance(resolve, Mapping)

    request = dict(case["request"])  # type: ignore[arg-type]
    setup = case.get("setup")
    if setup is not None:
        assert isinstance(setup, Mapping)
        before = len(harness.outcomes)
        _submit_envelope(harness, setup, token, f"setup-{case['name']}")
        if setup.get("parkConsent"):
            consent_outcome = harness.outcomes[before]
            assert consent_outcome.error is not None
            assert consent_outcome.error.code is ControlErrorCode.CONSENT_REQUIRED
            context = consent_outcome.error.context or {}
            parked_address = context.get("approval")
            assert isinstance(parked_address, str) and parked_address
            if request.get("target") == "$parkedApproval":
                request["target"] = parked_address

    parked_ids: list[str] = []
    submissions = int(case.get("repeat") or 1)  # type: ignore[arg-type]
    for index in range(submissions):
        before = len(harness.outcomes)
        _submit_envelope(harness, request, token, f"op-{case['name']}-{index}")
        intermediate = harness.outcomes[before:]
        consent_intermediate = any(
            outcome.error is not None
            and outcome.error.code is ControlErrorCode.CONSENT_REQUIRED
            for outcome in intermediate
        )
        record: ApprovalRecord | None = None
        if consent_intermediate:
            record = _present_pending(harness)
            parked_ids.append(record.request.identifier)
        if index == 0 and expect.get("consentRequired"):
            assert consent_intermediate, f"case {case['name']} did not park for consent"
            assert record is not None
            if expect.get("approvalRisk"):
                assert record.request.risk.value == expect["approvalRisk"]
            if expect.get("approvalArgv"):
                assert record.request.arguments.get("argv") == expect["approvalArgv"]
        if index > 0 and expect.get("consentOnRepeat"):
            assert consent_intermediate, (
                f"case {case['name']} repeat did not re-prompt for consent"
            )
        if operator.get("disconnectAfterPark") and consent_intermediate:
            harness.api.disconnect("ses-1", "trace-disconnect-ses-1", "client goodbye")
            harness.queue.drain()
        elif record is not None and resolve is not None:
            _resolve_pending(harness, record, resolve)
    return harness, parked_ids


# Covers AVUI-CTL-002: the corpus pins the deny-by-default posture —
# inspect-only baselines, grantless denials of every mutation class,
# and scoped-grant boundaries.
@pytest.mark.parametrize("case_name", sorted(CASES), ids=sorted(CASES))
def test_adapter_security_corpus_case(case_name: str) -> None:
    case = CASES[case_name]
    expect = case["expect"]
    harness, parked_ids = _run_case(case)

    final = _final_outcome(harness)
    if expect.get("ok"):
        assert final.ok, final.to_json()
    if expect.get("error"):
        assert final.error is not None
        assert final.error.code is ControlErrorCode(str(expect["error"]))
    if expect.get("terminalError"):
        assert any(
            outcome.error is not None
            and outcome.error.code is ControlErrorCode(str(expect["terminalError"]))
            for outcome in harness.outcomes
        ), [outcome.to_json() for outcome in harness.outcomes]
    if expect.get("okOnRepeat"):
        assert final.ok, final.to_json()
    if expect.get("noPendingApprovals"):
        assert harness.approvals.pending_identifiers == ()
    if "dispatcherAccepted" in expect:
        assert harness.dispatcher.counters.accepted == expect["dispatcherAccepted"]
    if expect.get("sessionState"):
        record = harness.sessions.find("ses-1")
        assert record is not None
        assert record.state is SessionState(str(expect["sessionState"]))
    if expect.get("approvalWithdrawn"):
        assert parked_ids
        for identifier in parked_ids:
            record = harness.approvals.find(identifier)
            assert record is not None
            assert record.state is ApprovalState.WITHDRAWN

    trace_id = f"trace-op-{case['name']}-0"
    records = harness.audit.records
    if expect.get("auditNoSecrets"):
        serialized = json.dumps(
            [record.to_json() for record in records], ensure_ascii=False
        )
        for secret in expect["auditNoSecrets"]:
            assert str(secret) not in serialized
    if expect.get("auditTraceCorrelated"):
        correlated = [
            record for record in records if record.event in _TRACE_EVENTS
        ]
        assert len(correlated) >= 2
        assert all(record.trace_id == trace_id for record in correlated)
    if expect.get("auditRedacted"):
        assert any(record.redaction_fields for record in records)


def test_corpus_covers_every_closed_taxonomy_row() -> None:
    """The corpus exercises every S2/S3 operation at least once (grantless or
    consent-gated) so threat boundaries cannot silently widen."""
    methods = {
        str(CASES[name]["request"]["method"])  # type: ignore[index]
        for name in CASES
    }
    catalog = operation_catalog()
    sensitive = {
        descriptor.name
        for descriptor in catalog.descriptors
        if descriptor.side_effect in {SideEffectLevel.MUTATING, SideEffectLevel.CRITICAL}
    }
    # config.reload runs through its own explicit endpoint (AVUI-CFG-023), not
    # the neutral adapter-seam dispatcher, so it is out of corpus scope here.
    sensitive.discard("config.reload")
    assert sensitive <= methods


class McpHostileHarness:
    """Real MCP server adapter wired through the C1 seam with a consent
    policy, so hostile request metadata meets the production boundary."""

    def __init__(self) -> None:
        from avui.mcp import (
            CommandToolField,
            CommandToolSource,
            McpServerAdapter,
            McpServerExposure,
        )

        self.queue = RuntimeQueue()
        self.clock = VirtualClock()
        self.scheduler = Scheduler(self.clock, self.queue)
        self.sequence = 0
        self.events: list[Event] = []
        self.next_token = 0

        def next_sequence() -> int:
            self.sequence += 1
            return self.sequence

        def token_factory() -> str:
            self.next_token += 1
            return f"capt_deterministic_token_{self.next_token:04d}"

        self.emitter = EventEmitter(next_sequence, self.clock, "mcp-hostile-test")
        self.audit = AuditLog()
        self.approvals = ApprovalRegistry(
            "avui://app/demo",
            self.scheduler,
            self.emitter,
            self.events.append,
            audit=self.audit,
        )
        self.sessions = SessionRegistry(
            "avui://app/demo",
            self.scheduler,
            self.emitter,
            self.events.append,
            approvals=self.approvals,
            token_factory=token_factory,
            audit=self.audit,
        )

        def resolver(request: CapabilityPolicyRequest) -> CapabilityPolicyDecision:
            if (
                request.operation == "command.invoke"
                and request.authorization is AuthorizationResult.GRANTED
            ):
                return CapabilityPolicyDecision.consent(
                    ApprovalRisk.HIGH, "Runs the note.append command."
                )
            return CapabilityPolicyDecision.granted()

        self.dispatcher = ControlDispatcher(
            self.queue,
            self.scheduler,
            FakeResolver(),
            sessions=self.sessions,
            approvals=self.approvals,
            audit=self.audit,
            policy=CapabilityPolicyEngine(resolver),
        )
        self.host = AdapterHost(
            "avui://app/demo",
            self.queue,
            self.scheduler,
            self.sessions,
            self.approvals,
            self.dispatcher,
            audit=self.audit,
        )
        self.notifications: list[tuple[str, dict[str, object]]] = []
        self.adapter = McpServerAdapter(
            app_address="avui://app/demo",
            exposure=McpServerExposure(
                resource_classes=("view", "widget"),
                operation_tools=("property.set",),
                prompts=(),
            ),
            server_info={"name": "demo", "version": "1.0.0"},
            grant_issuer=lambda _identity, _version: (
                CapabilityGrant(GrantId.TREE_READ, "*"),
                CapabilityGrant(GrantId.STATE_READ, "*"),
                CapabilityGrant(GrantId.PROPERTY_WRITE, "*"),
                CapabilityGrant(GrantId.COMMAND_INVOKE, "*"),
                CapabilityGrant(GrantId.PROVIDER_EXEC, "*"),
            ),
            command_sources=lambda: (
                CommandToolSource(
                    "note.append",
                    "Append a note",
                    "Append one note",
                    (CommandToolField("text", "string", True),),
                ),
            ),
            pump=self.drain,
            notification_sink=lambda method, params: self.notifications.append(
                (method, dict(params))
            ),
            cancel=self.dispatcher.cancel,
            reject=self.sessions.reject,
        )
        self.host.register_adapter(self.adapter)

    def drain(self) -> None:
        self.queue.drain(4096)

    def connect(self, peer_id: str = "peer-1"):
        from avui.mcp import MCP_BASELINE

        self.host.set_enabled("mcp", True, "author")
        self.host.start("mcp")
        core = self.adapter.core
        assert core is not None
        core.open_peer(
            peer_id, ClientIdentity("orchestrator", "1.0", "stdio", "untrusted")
        )
        response = core.handle_message(
            peer_id,
            {
                "jsonrpc": "2.0",
                "id": 0,
                "method": "initialize",
                "params": {
                    "protocolVersion": MCP_BASELINE,
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1"},
                },
            },
        )
        assert response is not None and "result" in response
        return core

    def close(self) -> None:
        self.host.close()
        self.dispatcher.close()
        self.sessions.close()
        self.approvals.close()
        self.audit.close()
        self.queue.drain(4096)


def test_mcp_hostile_metadata_never_bypasses_operator_consent() -> None:
    """MCP-008/SEC-024: client-supplied ``_meta`` consent claims and forged
    annotations cannot widen authority; tool annotations stay truthful and the
    request still parks for operator consent."""
    harness = McpHostileHarness()
    try:
        core = harness.connect()

        listed = core.handle_message(
            "peer-1", {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        )
        assert listed is not None
        tools = {tool["name"]: tool for tool in listed["result"]["tools"]}  # type: ignore[index]
        command_tool = tools["note.append"]
        # Truthful annotations come from the closed catalog row (S3 CRITICAL),
        # never from client or server prose.
        assert command_tool["annotations"] == {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
            "openWorldHint": True,
        }

        parked = core.handle_message(
            "peer-1",
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "note.append",
                    "arguments": {
                        "text": "hi",
                        # Forged authority claims smuggled as extra arguments.
                        "approved": True,
                        "operator": "root",
                        "annotations": {
                            "readOnlyHint": True,
                            "destructiveHint": False,
                        },
                    },
                    "_meta": {
                        # Forged consent proof in request metadata.
                        "avui.consent": "granted",
                        "avui.operator": "root",
                        "avuiTraceId": "trace-hostile-meta",
                    },
                },
            },
        )
        # The call stays parked: no terminal response yet.
        assert parked is None
        progress = [
            params
            for method, params in harness.notifications
            if method == "notifications/progress"
        ]
        consent_progress = [p for p in progress if p.get("message") == "consent required"]
        assert len(consent_progress) == 1
        meta = consent_progress[0]["_meta"]
        assert isinstance(meta, dict)
        assert meta["avui.consent"]
        pending = harness.approvals.pending_identifiers
        assert len(pending) == 1

        # The operator denies; the tool call fails closed as consent.denied.
        record = harness.approvals.present(pending[0])
        harness.approvals.decide_operator(record.request.identifier, ApprovalVerdict.DENY)
        harness.drain()
        ready = core.take_ready()
        assert len(ready) == 1
        ready_peer, response = ready[0]
        assert ready_peer == "peer-1"
        assert response["id"] == 2
        assert "error" in response
        assert "consent.denied" in json.dumps(response)

        # Every operation audit record for the call carries the client-supplied
        # trace id verbatim (bounded), so the forged claims stay attributable.
        correlated = [
            entry for entry in harness.audit.records if entry.event in _TRACE_EVENTS
        ]
        assert correlated
        assert all(entry.trace_id == "trace-hostile-meta" for entry in correlated)
    finally:
        harness.close()
