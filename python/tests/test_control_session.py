"""Control-session FSM, grant, token, and teardown tests."""

from __future__ import annotations

import pytest

from avui.control import (
    ApprovalOrigin,
    ApprovalOriginKind,
    ApprovalRegistry,
    ApprovalRequest,
    ApprovalRisk,
    AuthorizationResult,
    CapabilityGrant,
    ClientIdentity,
    GrantId,
    SessionAdapter,
    SessionCleanupError,
    SessionCleanupHooks,
    SessionError,
    SessionRegistry,
    SessionState,
)
from avui.runtime import Event, EventEmitter, RuntimeQueue, Scheduler, VirtualClock


class Harness:
    def __init__(self, *, max_sessions: int = 8) -> None:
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

        self.emitter = EventEmitter(next_sequence, self.clock, "session-test")
        self.approvals = ApprovalRegistry(
            "avui://app/demo",
            self.scheduler,
            self.emitter,
            self.events.append,
        )
        self.registry = SessionRegistry(
            "avui://app/demo",
            self.scheduler,
            self.emitter,
            self.events.append,
            approvals=self.approvals,
            token_factory=token_factory,
            max_sessions=max_sessions,
        )

    @staticmethod
    def identity(name: str = "orchestrator") -> ClientIdentity:
        return ClientIdentity(name, "0.4", "stdio", "same-user")

    def connect(self, identifier: str = "ses-1") -> None:
        self.registry.connect(
            identifier,
            SessionAdapter.MCP,
            self.identity(),
            f"trace-connect-{identifier}",
        )

    def activate(
        self,
        identifier: str = "ses-1",
        grants: tuple[CapabilityGrant, ...] = (),
        *,
        token_ttl_ms: int = 10_000,
    ) -> str:
        self.registry.authenticate(identifier, f"trace-auth-{identifier}")
        activation = self.registry.activate(
            identifier,
            ("2026-07-28",),
            grants,
            f"trace-active-{identifier}",
            token_ttl_ms=token_ttl_ms,
        )
        return activation.token.value


def test_exact_session_fsm_emits_identity_sequence_and_expires_address() -> None:
    harness = Harness()
    harness.connect()
    connecting = harness.registry.find("ses-1")
    assert connecting is not None
    assert connecting.address == "avui://app/demo/session/ses-1"
    assert connecting.state is SessionState.CONNECTING
    token = harness.activate(
        grants=(CapabilityGrant(GrantId.TREE_READ, "*"),)
    )
    assert token == "capt_deterministic_token_0001"
    harness.registry.pause("ses-1", "trace-pause", "operator pause")
    harness.registry.resume("ses-1", "trace-resume")
    disconnected = harness.registry.disconnect(
        "ses-1", "trace-disconnect", "client goodbye"
    )
    assert disconnected.state is SessionState.DISCONNECTED
    assert harness.registry.find("ses-1") is None
    assert [event.type for event in harness.events] == [
        "session.connecting",
        "session.authenticated",
        "session.active",
        "session.paused",
        "session.resumed",
        "session.disconnected",
    ]
    assert [event.payload["sessionSequence"] for event in harness.events] == [
        1,
        2,
        3,
        4,
        5,
        6,
    ]
    identity = harness.events[-1].payload["clientIdentity"]
    assert isinstance(identity, dict)
    assert identity["name"] == "orchestrator"


def test_connect_and_negotiation_timeouts_reject_and_cleanup() -> None:
    harness = Harness()
    harness.connect("connect-timeout")
    harness.clock.advance_ms(10_000)
    assert harness.scheduler.run_due() == 1
    assert harness.queue.drain() == 1
    assert harness.registry.find("connect-timeout") is None
    assert harness.events[-1].type == "session.rejected"
    assert harness.events[-1].payload["reason"] == "connect timeout"

    harness.connect("negotiate-timeout")
    harness.registry.authenticate("negotiate-timeout", "trace-auth")
    harness.clock.advance_ms(10_000)
    assert harness.scheduler.run_due() == 1
    assert harness.queue.drain() == 1
    assert harness.registry.find("negotiate-timeout") is None
    assert harness.events[-1].payload["reason"] == "negotiation timeout"


def test_scoped_grants_are_independent_revocable_and_tokens_expire() -> None:
    harness = Harness()
    harness.connect()
    token = harness.activate(
        grants=(
            CapabilityGrant(
                GrantId.STATE_READ,
                "avui://app/demo/view/main/widget/*",
            ),
            CapabilityGrant(GrantId.TREE_READ, "*"),
        ),
        token_ttl_ms=1_000,
    )
    assert (
        harness.registry.authorize(
            "ses-1",
            token,
            GrantId.STATE_READ,
            "avui://app/demo/view/main/widget/status",
        )
        is AuthorizationResult.GRANTED
    )
    assert (
        harness.registry.authorize(
            "ses-1",
            token,
            GrantId.STATE_READ,
            "avui://app/demo/view/other/widget/status",
        )
        is AuthorizationResult.OUT_OF_SCOPE
    )
    assert harness.registry.revoke("ses-1", GrantId.STATE_READ)
    assert not harness.registry.revoke("ses-1", GrantId.STATE_READ)
    assert (
        harness.registry.authorize(
            "ses-1", token, GrantId.STATE_READ, "avui://app/demo"
        )
        is AuthorizationResult.DENIED
    )
    harness.clock.advance_ms(1_000)
    assert (
        harness.registry.authorize(
            "ses-1", token, GrantId.TREE_READ, "avui://app/demo"
        )
        is AuthorizationResult.TOKEN_EXPIRED
    )


def test_same_capability_can_hold_multiple_independently_revocable_scopes() -> None:
    harness = Harness()
    harness.connect()
    token = harness.activate(
        grants=(
            CapabilityGrant(GrantId.STATE_READ, "resource.alpha"),
            CapabilityGrant(GrantId.STATE_READ, "resource.beta"),
        )
    )
    for resource in ("resource.alpha", "resource.beta"):
        assert (
            harness.registry.authorize(
                "ses-1", token, GrantId.STATE_READ, resource
            )
            is AuthorizationResult.GRANTED
        )
    harness.registry.grant(
        "ses-1", CapabilityGrant(GrantId.STATE_READ, "resource.gamma*")
    )
    assert (
        harness.registry.authorize(
            "ses-1", token, GrantId.STATE_READ, "resource.gamma.child"
        )
        is AuthorizationResult.GRANTED
    )
    assert harness.registry.revoke(
        "ses-1", GrantId.STATE_READ, "resource.alpha"
    )
    assert (
        harness.registry.authorize(
            "ses-1", token, GrantId.STATE_READ, "resource.alpha"
        )
        is AuthorizationResult.OUT_OF_SCOPE
    )
    assert (
        harness.registry.authorize(
            "ses-1", token, GrantId.STATE_READ, "resource.beta"
        )
        is AuthorizationResult.GRANTED
    )


def test_pause_quarantine_and_disconnect_run_state_cleanup_once() -> None:
    harness = Harness()
    calls: list[str] = []
    hooks = SessionCleanupHooks(
        cancel_cancellable=lambda: calls.append("cancel-cancellable"),
        cancel_all=lambda: calls.append("cancel-all"),
        suspend_subscriptions=lambda: calls.append("suspend"),
        drop_subscriptions=lambda: calls.append("drop"),
        release_transport=lambda: calls.append("release"),
        flush_audit=lambda: calls.append("flush"),
    )
    harness.registry.connect(
        "ses-1", SessionAdapter.AHP, harness.identity(), "trace-connect", hooks
    )
    token = harness.activate(
        grants=(CapabilityGrant(GrantId.STATE_READ),)
    )
    harness.registry.pause("ses-1", "trace-pause", "policy")
    assert calls == ["cancel-cancellable", "suspend"]
    harness.registry.quarantine("ses-1", "trace-quarantine", "anomaly")
    assert calls[-2:] == ["cancel-all", "drop"]
    assert (
        harness.registry.authorize(
            "ses-1", token, GrantId.STATE_READ, "avui://app/demo"
        )
        is AuthorizationResult.SESSION_NOT_ACTIVE
    )
    harness.registry.disconnect("ses-1", "trace-disconnect", "review complete")
    assert calls[-4:] == ["cancel-all", "drop", "release", "flush"]


def test_disconnect_withdraws_only_its_pending_approvals() -> None:
    harness = Harness()
    for identifier, session_id in (("owned", "ses-1"), ("other", "ses-2")):
        harness.approvals.create(
            ApprovalRequest(
                identifier=identifier,
                capability="filesystem.write",
                operation="command.invoke",
                target="avui://app/demo/command/files.write",
                arguments={"path": "[redacted]"},
                origin=ApprovalOrigin(
                    ApprovalOriginKind.EXTERNAL, "orchestrator", "0.4", "stdio"
                ),
                risk=ApprovalRisk.HIGH,
                trace_id=f"trace-{identifier}",
                consequences="Writes a file.",
                session_id=session_id,
            )
        )
    harness.connect()
    harness.activate()
    harness.registry.disconnect("ses-1", "trace-disconnect", "client goodbye")
    owned = harness.approvals.find("owned")
    other = harness.approvals.find("other")
    assert owned is not None and owned.state.value == "WITHDRAWN"
    assert other is not None and other.state.value == "REQUESTED"


# Covers AVUI-CTL-002: grants are bounded per application and the
# baseline is fail-closed — without an explicit grant no address is
# visible.
def test_grant_bounds_cross_application_and_fail_closed_baseline() -> None:
    harness = Harness(max_sessions=1)
    harness.connect()
    with pytest.raises(SessionError, match="bound is full"):
        harness.registry.connect(
            "ses-2", SessionAdapter.MCP, harness.identity(), "trace-connect"
        )
    with pytest.raises(SessionError, match="escapes the application"):
        harness.activate(
            grants=(
                CapabilityGrant(
                    GrantId.STATE_READ,
                    "avui://app/other/view/main/widget/*",
                ),
            )
        )
    assert not harness.registry.address_visible(
        "ses-1", "avui://app/demo/view/main/widget/status"
    )


def test_close_is_idempotent_and_aggregates_cleanup_failures() -> None:
    harness = Harness()

    def fail() -> None:
        raise RuntimeError("cleanup failed")

    harness.registry.connect(
        "ses-1",
        SessionAdapter.MCP,
        harness.identity(),
        "trace-connect",
        SessionCleanupHooks(cancel_all=fail, release_transport=fail),
    )
    harness.activate()
    with pytest.raises(SessionCleanupError) as caught:
        harness.registry.close()
    assert len(caught.value.errors) == 1
    assert harness.registry.identifiers == ()
    harness.registry.close()
    with pytest.raises(SessionError, match="closed"):
        harness.connect("late")
