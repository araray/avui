"""Adapter-host seam tests: enablement gating, session lifecycle delegation,
per-request rechecks, bounds, teardown equivalence, and oversight."""

from __future__ import annotations

import json

import pytest

from avui.control import (
    AdapterDescriptor,
    AdapterSessionApi,
    AdapterHost,
    AdapterHostError,
    AdapterHostLimits,
    ApprovalRegistry,
    ApprovalRisk,
    ApprovalState,
    AuditLog,
    AuthorizationResult,
    CapabilityGrant,
    CapabilityPolicyDecision,
    CapabilityPolicyEngine,
    CapabilityPolicyRequest,
    ClientIdentity,
    CommandInvocationAdmission,
    ControlDispatcher,
    ControlEnvelope,
    ControlEnvelopeError,
    ControlErrorCode,
    ControlOutcome,
    GrantId,
    InspectionReport,
    ObjectState,
    SessionAdapter,
    SessionCleanupHooks,
    SessionRegistry,
    SessionState,
    WatchSnapshot,
)
from avui.runtime import Event, EventEmitter, RuntimeQueue, Scheduler, VirtualClock


def envelope(
    method: str,
    target: str,
    arguments: dict[str, object] | None = None,
    identifier: str = "request-1",
    session_id: str | None = None,
    capability_token: str | None = None,
    cancellation_token: str | None = None,
) -> ControlEnvelope:
    document: dict[str, object] = {
        "envelope": "avui.control/v1",
        "id": identifier,
        "method": method,
        "target": target,
        "arguments": arguments or {},
        "traceId": f"trace-{identifier}",
    }
    if session_id is not None:
        document["sessionId"] = session_id
    if capability_token is not None:
        document["capabilityToken"] = capability_token
    if cancellation_token is not None:
        document["cancellationToken"] = cancellation_token
    return ControlEnvelope.from_json(document)


class FakeResolver:
    """Canned resolver: the seam tests prove request flow through the neutral
    dispatcher, not resolver behavior (covered by test_control_dispatcher)."""

    def inspect(self, canonical_target: str) -> InspectionReport:
        return InspectionReport(
            "app", "demo", "fake inspection", (f"{canonical_target}/view/main",)
        )

    def list(self, canonical_scope: str) -> tuple[str, ...]:
        return (f"{canonical_scope}/view/main",)

    def get(self, canonical_target: str) -> ObjectState:
        return ObjectState(
            "widget", "status", canonical_target, {"value": "ok"}
        )

    def watch_snapshot(self, canonical_target: str) -> WatchSnapshot:
        return WatchSnapshot(
            "widget", "status", canonical_target, {"value": "ok"}
        )

    def command_invocation_admission(
        self, canonical_target: str, arguments: dict[str, object]
    ) -> CommandInvocationAdmission:
        return CommandInvocationAdmission("command.invoke", canonical_target, arguments)

    def property_set(self, canonical_target, property_name, value):
        return None

    def focus_set(self, canonical_target):
        return None

    def provider_refresh(self, canonical_target, run_id):
        return None

    def binding_update(self, canonical_target):
        return None

    def scroll_to(self, canonical_target, row, column, anchor):
        return None

    def selection_apply(self, canonical_target, ranges):
        return None

    def input_inject(self, canonical_target, events, trace_id):
        return None

    def command_invoke(
        self, canonical_target, arguments, trace_id, admission, completion
    ):
        return None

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
        return None


class FakeAdapter:
    def __init__(self, descriptor: AdapterDescriptor) -> None:
        self._descriptor = descriptor
        self.starts = 0
        self.stops = 0
        self.api: AdapterSessionApi | None = None

    def descriptor(self) -> AdapterDescriptor:
        return self._descriptor

    def start(self, api: AdapterSessionApi) -> None:
        self.starts += 1
        self.api = api

    def stop(self) -> None:
        self.stops += 1


class Harness:
    def __init__(
        self,
        *,
        limits: AdapterHostLimits | None = None,
        policy_resolver=None,
    ) -> None:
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

        self.emitter = EventEmitter(next_sequence, self.clock, "adapter-host-test")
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
        self.resolver = FakeResolver()
        self.policy = CapabilityPolicyEngine(policy_resolver)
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
            "avui://app/demo",
            self.queue,
            self.scheduler,
            self.sessions,
            self.approvals,
            self.dispatcher,
            audit=self.audit,
            limits=limits,
        )
        self.outcomes: list[ControlOutcome] = []

    def sink(self, outcome: ControlOutcome) -> None:
        self.outcomes.append(outcome)

    def register_fake(
        self, name: str = "fake-mcp", adapter: SessionAdapter = SessionAdapter.MCP
    ) -> FakeAdapter:
        fake = FakeAdapter(AdapterDescriptor(name, "1.0", adapter, "same-user"))
        self.host.register_adapter(fake)
        return fake

    def enable_and_start(self, fake: FakeAdapter) -> None:
        self.host.set_enabled(fake.descriptor().name, True, "author")
        self.host.start(fake.descriptor().name)

    def open_active_session(
        self,
        api: AdapterSessionApi,
        identifier: str = "ses-1",
        grants=(
            CapabilityGrant(GrantId.TREE_READ, "*"),
            CapabilityGrant(GrantId.STATE_READ, "*"),
        ),
        hooks: SessionCleanupHooks | None = None,
    ) -> str:
        api.connect(
            identifier,
            ClientIdentity("fake-client", "1.0", "stdio", "same-user"),
            f"trace-connect-{identifier}",
            hooks,
        )
        api.authenticate(identifier, f"trace-auth-{identifier}")
        return api.activate(
            identifier, ("2026-07-28",), grants, f"trace-active-{identifier}"
        ).token.value


# Covers AVUI-CTL-001: adapters are disabled by default, start only
# after explicit enablement, and disable stops them and disconnects
# sessions (test below); removability is the packaging extras contract.
def test_registration_is_disabled_by_default_and_start_requires_enablement():
    harness = Harness()
    fake = harness.register_fake()
    assert harness.host.is_enabled("fake-mcp") is False
    assert harness.host.is_running("fake-mcp") is False
    assert fake.starts == 0
    with pytest.raises(AdapterHostError):
        harness.host.start("fake-mcp")
    assert fake.starts == 0

    harness.host.set_enabled("fake-mcp", True, "author")
    harness.host.start("fake-mcp")
    assert harness.host.is_enabled("fake-mcp") is True
    assert harness.host.is_running("fake-mcp") is True
    assert fake.starts == 1
    assert fake.api is not None
    assert fake.api.running() is True
    assert fake.api.descriptor().origin == "same-user"

    lifecycle = harness.host.lifecycle_log()
    assert [record.event for record in lifecycle] == [
        "registered",
        "enabled",
        "started",
    ]
    assert lifecycle[1].enabled_by == "author"
    assert lifecycle[2].descriptor.name == "fake-mcp"
    assert lifecycle[2].sequence == 3
    assert harness.host.adapter_names() == ("fake-mcp",)


def test_negotiation_to_active_and_core_operation_coverage():
    harness = Harness()
    fake = harness.register_fake()
    harness.enable_and_start(fake)
    api = fake.api

    connecting = api.connect(
        "ses-1", ClientIdentity("fake-client", "1.0", "stdio", "same-user"),
        "trace-connect",
    )
    assert connecting.state is SessionState.CONNECTING
    assert connecting.adapter is SessionAdapter.MCP
    negotiating = api.authenticate("ses-1", "trace-authenticate")
    assert negotiating.state is SessionState.NEGOTIATING
    activation = api.activate(
        "ses-1",
        ("2026-07-28",),
        (
            CapabilityGrant(GrantId.TREE_READ, "*"),
            CapabilityGrant(GrantId.STATE_READ, "*"),
        ),
        "trace-activate",
    )
    assert activation.record.state is SessionState.ACTIVE

    token = activation.token.value
    # inspect / get / list all flow through the seam into the neutral
    # dispatcher, the central queue, and the resolver.
    assert api.submit(
        envelope("inspect", "avui://app/demo", identifier="op-inspect",
                 session_id="ses-1", capability_token=token),
        harness.sink,
    )
    assert api.submit(
        envelope("get", "avui://app/demo/view/main/widget/status",
                 identifier="op-get", session_id="ses-1", capability_token=token),
        harness.sink,
    )
    assert api.submit(
        envelope("list", "avui://app/demo", identifier="op-list",
                 session_id="ses-1", capability_token=token),
        harness.sink,
    )
    harness.queue.drain()
    assert len(harness.outcomes) == 3
    for outcome in harness.outcomes:
        assert outcome.ok, outcome.to_json()
    assert harness.dispatcher.counters.accepted == 3
    assert harness.dispatcher.counters.completed == 3


def test_pause_blocks_requests_and_resume_restores():
    harness = Harness()
    fake = harness.register_fake()
    harness.enable_and_start(fake)
    api = fake.api
    token = harness.open_active_session(api)

    api.pause("ses-1", "trace-pause", "operator pause")
    assert api.submit(
        envelope("get", "avui://app/demo/view/main/widget/status",
                 identifier="op-1", session_id="ses-1", capability_token=token),
        harness.sink,
    )
    assert len(harness.outcomes) == 1
    assert harness.outcomes[0].error.code is ControlErrorCode.SESSION_NOT_ACTIVE
    # The request never reached the dispatcher.
    assert harness.dispatcher.counters.accepted == 0

    api.resume("ses-1", "trace-resume")
    assert api.submit(
        envelope("get", "avui://app/demo/view/main/widget/status",
                 identifier="op-2", session_id="ses-1", capability_token=token),
        harness.sink,
    )
    harness.queue.drain()
    assert len(harness.outcomes) == 2
    assert harness.outcomes[1].ok


def test_quarantine_revokes_token_and_blocks_requests():
    harness = Harness()
    fake = harness.register_fake()
    harness.enable_and_start(fake)
    api = fake.api
    token = harness.open_active_session(api)

    quarantined = api.quarantine("ses-1", "trace-quarantine", "suspicious traffic")
    assert quarantined.state is SessionState.QUARANTINED
    assert (
        harness.sessions.authorize(
            "ses-1", token, GrantId.STATE_READ,
            "avui://app/demo/view/main/widget/status",
        )
        is AuthorizationResult.SESSION_NOT_ACTIVE
    )
    assert api.submit(
        envelope("get", "avui://app/demo/view/main/widget/status",
                 identifier="op-1", session_id="ses-1", capability_token=token),
        harness.sink,
    )
    assert harness.outcomes[0].error.code is ControlErrorCode.SESSION_NOT_ACTIVE
    assert harness.dispatcher.counters.accepted == 0


def test_disconnect_withdraws_pending_approval_and_cancels_watches():
    def policy_resolver(request: CapabilityPolicyRequest) -> CapabilityPolicyDecision:
        if (
            request.operation == "command.invoke"
            and request.authorization is AuthorizationResult.GRANTED
        ):
            return CapabilityPolicyDecision.consent(
                ApprovalRisk.HIGH, "Runs a command."
            )
        return CapabilityPolicyDecision.granted()

    harness = Harness(policy_resolver=policy_resolver)
    fake = harness.register_fake()
    harness.enable_and_start(fake)
    api = fake.api

    hook_calls: list[str] = []
    hooks = SessionCleanupHooks(
        release_transport=lambda: hook_calls.append("release_transport"),
        flush_audit=lambda: hook_calls.append("flush_audit"),
    )
    token = harness.open_active_session(
        api,
        "ses-1",
        grants=(
            CapabilityGrant(GrantId.STATE_READ, "*"),
            CapabilityGrant(GrantId.COMMAND_INVOKE, "*"),
        ),
        hooks=hooks,
    )

    # Park one consent-gated command and hold one live watch subscription.
    assert api.submit(
        envelope("command.invoke", "avui://app/demo/command/files.write",
                 {"argv": ["write"]}, identifier="op-command", session_id="ses-1",
                 capability_token=token, cancellation_token="cancel-command"),
        harness.sink,
    )
    assert api.submit(
        envelope("watch", "avui://app/demo/view/main/widget/status",
                 identifier="op-watch", session_id="ses-1", capability_token=token,
                 cancellation_token="cancel-watch"),
        harness.sink,
    )
    harness.queue.drain()
    # The command is parked behind consent (intermediate consent.required
    # notification); only the watch snapshot resolves.
    assert len(harness.outcomes) == 2
    assert harness.outcomes[0].error.code is ControlErrorCode.CONSENT_REQUIRED
    assert harness.outcomes[1].ok
    assert harness.dispatcher.counters.consent_required == 1
    pending = harness.approvals.pending_identifiers
    assert len(pending) == 1
    approval_id = pending[0]

    api.disconnect("ses-1", "trace-disconnect", "client goodbye")
    harness.queue.drain()

    # Pending approval withdrawn by session teardown; parked request resolved
    # as consent-denied; the watch was cancelled through the cleanup hook.
    approval = harness.approvals.find(approval_id)
    assert approval is not None
    assert approval.state is ApprovalState.WITHDRAWN
    assert hook_calls == ["release_transport", "flush_audit"]
    assert harness.dispatcher.counters.watch_cancelled == 1
    assert len(harness.outcomes) == 4
    assert harness.outcomes[2].error.code is ControlErrorCode.OPERATION_CANCELLED
    assert harness.outcomes[3].error.code is ControlErrorCode.CONSENT_DENIED


def test_transport_loss_matches_operator_disconnect_teardown():
    harness = Harness()
    fake = harness.register_fake()
    harness.enable_and_start(fake)
    api = fake.api

    def hook_recorder(calls: list[str]) -> SessionCleanupHooks:
        return SessionCleanupHooks(
            cancel_all=lambda: calls.append("cancel_all"),
            drop_subscriptions=lambda: calls.append("drop_subscriptions"),
            release_transport=lambda: calls.append("release_transport"),
            flush_audit=lambda: calls.append("flush_audit"),
        )

    operator_calls: list[str] = []
    transport_calls: list[str] = []
    harness.open_active_session(
        api, "ses-operator",
        grants=(CapabilityGrant(GrantId.TREE_READ, "*"),),
        hooks=hook_recorder(operator_calls),
    )
    harness.open_active_session(
        api, "ses-transport",
        grants=(CapabilityGrant(GrantId.TREE_READ, "*"),),
        hooks=hook_recorder(transport_calls),
    )

    by_operator = api.disconnect("ses-operator", "trace-disconnect",
                                 "operator disconnect")
    by_transport = api.transport_lost("ses-transport", "trace-transport",
                                      "connection reset")
    assert by_operator.state is SessionState.DISCONNECTED
    assert by_transport.state is SessionState.DISCONNECTED
    assert operator_calls == transport_calls
    assert operator_calls[0] == "cancel_all"
    assert operator_calls[-1] == "flush_audit"
    assert harness.events[-1].type == "session.disconnected"


def test_close_and_stop_are_reentrant():
    harness = Harness()
    fake = harness.register_fake()
    harness.enable_and_start(fake)
    api = fake.api
    token = harness.open_active_session(api)

    harness.host.stop("fake-mcp")
    harness.host.stop("fake-mcp")
    assert fake.stops == 1
    assert api.running() is False
    with pytest.raises(AdapterHostError):
        api.connect(
            "ses-2", ClientIdentity("fake-client", "1.0", "stdio", "same-user"),
            "trace-connect-2",
        )
    assert api.submit(
        envelope("get", "avui://app/demo/view/main/widget/status",
                 identifier="op-1", session_id="ses-1", capability_token=token),
        harness.sink,
    )
    assert harness.outcomes[0].error.code is ControlErrorCode.SESSION_NOT_ACTIVE

    harness.host.close()
    harness.host.close()
    assert harness.host.closed is True
    assert fake.stops == 1
    with pytest.raises(AdapterHostError):
        harness.host.start("fake-mcp")


def test_disable_stops_adapter_and_disconnects_sessions():
    harness = Harness()
    fake = harness.register_fake()
    harness.enable_and_start(fake)
    api = fake.api
    harness.open_active_session(api)

    harness.host.set_enabled("fake-mcp", False)
    assert harness.host.is_enabled("fake-mcp") is False
    assert harness.host.is_running("fake-mcp") is False
    assert fake.stops == 1
    assert harness.sessions.find("ses-1") is None
    assert api.running() is False


# Covers AVUI-CTL-012: adapter sessions never mutate state directly —
# every request is submitted to the central queue (quarantine is
# applied by the queue, not inline).
def test_rate_limit_quarantines_session_through_central_queue():
    harness = Harness(
        limits=AdapterHostLimits(max_requests_per_window=2, request_window_ms=1_000)
    )
    fake = harness.register_fake()
    harness.enable_and_start(fake)
    api = fake.api
    token = harness.open_active_session(api)

    for index in range(2):
        assert api.submit(
            envelope("get", "avui://app/demo/view/main/widget/status",
                     identifier=f"op-{index}", session_id="ses-1",
                     capability_token=token),
            harness.sink,
        )
    harness.queue.drain()
    assert len(harness.outcomes) == 2

    assert api.submit(
        envelope("get", "avui://app/demo/view/main/widget/status",
                 identifier="op-2", session_id="ses-1", capability_token=token),
        harness.sink,
    )
    assert len(harness.outcomes) == 3
    assert harness.outcomes[2].error.code is ControlErrorCode.SESSION_NOT_ACTIVE
    # The quarantine is applied on the central queue, not inline.
    assert harness.sessions.find("ses-1").state is SessionState.ACTIVE
    harness.queue.drain()
    assert harness.sessions.find("ses-1").state is SessionState.QUARANTINED
    assert harness.events[-1].type == "session.quarantined"
    assert harness.events[-1].payload["reason"] == "request rate limit exceeded"
    assert harness.dispatcher.counters.accepted == 2

    # The rejection was audited with the client identity and trace.
    denial = next(
        record
        for record in harness.audit.tail(8)
        if record.event == "operation.result"
        and record.status == "denied"
        and record.error_code == "session.not-active"
    )
    assert denial.adapter == "mcp"
    assert denial.client_identity.name == "fake-client"
    assert denial.trace_id == "trace-op-2"


def test_oversized_envelope_fails_before_parsing():
    harness = Harness(limits=AdapterHostLimits(max_envelope_bytes=1_024))
    fake = harness.register_fake()
    harness.enable_and_start(fake)
    api = fake.api

    document = {
        "envelope": "avui.control/v1",
        "id": "op-big",
        "method": "get",
        "target": "avui://app/demo/view/main/widget/status",
        "arguments": {"padding": "x" * 2_048},
        "traceId": "trace-op-big",
    }
    with pytest.raises(ControlEnvelopeError) as captured:
        api.decode(json.dumps(document))
    assert captured.value.code is ControlErrorCode.VALIDATION_FAILED
    assert harness.dispatcher.counters.accepted == 0


# Covers AVUI-CTL-015: an unresolvable cross-application target is the
# structured address.unresolvable error with no structural-path
# fallback (the dispatcher never accepts it).
def test_cross_application_targets_are_denied_without_broker():
    harness = Harness()
    fake = harness.register_fake()
    harness.enable_and_start(fake)
    api = fake.api
    token = harness.open_active_session(api)

    assert api.submit(
        envelope("get", "avui://app/other/view/main/widget/status",
                 identifier="op-1", session_id="ses-1", capability_token=token),
        harness.sink,
    )
    assert len(harness.outcomes) == 1
    assert harness.outcomes[0].error.code is ControlErrorCode.ADDRESS_UNRESOLVABLE
    assert harness.dispatcher.counters.accepted == 0

    denial = next(
        record
        for record in harness.audit.tail(4)
        if record.event == "operation.result"
        and record.error_code == "address.unresolvable"
    )
    assert denial.target == "avui://app/other/view/main/widget/status"


def test_subscription_bound_is_enforced_and_released_on_terminal_outcome():
    harness = Harness(limits=AdapterHostLimits(max_subscriptions_per_session=1))
    fake = harness.register_fake()
    harness.enable_and_start(fake)
    api = fake.api
    token = harness.open_active_session(api)

    assert api.submit(
        envelope("watch", "avui://app/demo/view/main/widget/status",
                 identifier="watch-1", session_id="ses-1", capability_token=token,
                 cancellation_token="cancel-watch-1"),
        harness.sink,
    )
    harness.queue.drain()
    assert len(harness.outcomes) == 1
    assert harness.outcomes[0].ok

    assert api.submit(
        envelope("watch", "avui://app/demo/view/main/widget/status",
                 identifier="watch-2", session_id="ses-1", capability_token=token,
                 cancellation_token="cancel-watch-2"),
        harness.sink,
    )
    assert len(harness.outcomes) == 2
    assert harness.outcomes[1].error.code is ControlErrorCode.VALIDATION_FAILED
    assert harness.dispatcher.counters.accepted == 1

    # Cancelling the live subscription frees the bound for the next watch.
    harness.dispatcher.cancel("cancel-watch-1")
    harness.queue.drain()
    assert len(harness.outcomes) == 3
    assert not harness.outcomes[2].ok
    assert api.submit(
        envelope("watch", "avui://app/demo/view/main/widget/status",
                 identifier="watch-3", session_id="ses-1", capability_token=token,
                 cancellation_token="cancel-watch-3"),
        harness.sink,
    )
    harness.queue.drain()
    assert len(harness.outcomes) == 4
    assert harness.outcomes[3].ok


def test_cross_adapter_session_use_is_denied():
    harness = Harness()
    first = harness.register_fake("fake-mcp", SessionAdapter.MCP)
    second = harness.register_fake("fake-ahp", SessionAdapter.AHP)
    harness.enable_and_start(first)
    harness.enable_and_start(second)
    token = harness.open_active_session(first.api, "ses-1")

    assert second.api.submit(
        envelope("get", "avui://app/demo/view/main/widget/status",
                 identifier="op-1", session_id="ses-1", capability_token=token),
        harness.sink,
    )
    assert len(harness.outcomes) == 1
    assert harness.outcomes[0].error.code is ControlErrorCode.SESSION_NOT_ACTIVE
    assert harness.dispatcher.counters.accepted == 0


def test_per_adapter_session_bound_prunes_after_disconnect():
    harness = Harness(limits=AdapterHostLimits(max_sessions_per_adapter=1))
    fake = harness.register_fake()
    harness.enable_and_start(fake)
    api = fake.api

    harness.open_active_session(api, "ses-1")
    with pytest.raises(AdapterHostError):
        api.connect(
            "ses-2", ClientIdentity("fake-client", "1.0", "stdio", "same-user"),
            "trace-connect-2",
        )
    api.disconnect("ses-1", "trace-disconnect", "client goodbye")
    api.connect(
        "ses-2", ClientIdentity("fake-client", "1.0", "stdio", "same-user"),
        "trace-connect-2",
    )


def test_oversight_snapshot_reports_adapter_and_session_state():
    harness = Harness(limits=AdapterHostLimits(max_subscriptions_per_session=4))
    fake = harness.register_fake()
    harness.enable_and_start(fake)
    api = fake.api
    token = harness.open_active_session(api)

    assert api.submit(
        envelope("watch", "avui://app/demo/view/main/widget/status",
                 identifier="watch-1", session_id="ses-1", capability_token=token,
                 cancellation_token="cancel-watch-1"),
        harness.sink,
    )
    harness.queue.drain()

    snapshot = harness.host.snapshot("fake-mcp")
    assert snapshot.enabled is True
    assert snapshot.running is True
    assert snapshot.enabled_by == "author"
    assert len(snapshot.sessions) == 1
    assert snapshot.sessions[0].identifier == "ses-1"
    assert snapshot.sessions[0].state is SessionState.ACTIVE
    assert snapshot.sessions[0].active_subscriptions == 1
    assert snapshot.sessions[0].requests_in_window == 1
    assert snapshot.to_json()["descriptor"]["sessionAdapter"] == "mcp"
