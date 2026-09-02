"""Addressable approval FSM and retention tests."""

from __future__ import annotations

from dataclasses import replace

import pytest

from avui.control import (
    ApprovalError,
    ApprovalOrigin,
    ApprovalOriginKind,
    ApprovalRegistry,
    ApprovalRequest,
    ApprovalRecord,
    ApprovalRisk,
    ApprovalScope,
    ApprovalState,
    ApprovalVerdict,
    ApprovalVia,
    RememberedPolicyRegistry,
)
from avui.runtime import (
    Event,
    EventEmitter,
    RuntimeQueue,
    Scheduler,
    Scope,
    ScopeKind,
    VirtualClock,
)


class Harness:
    def __init__(
        self,
        *,
        trusted: bool = False,
        remembered_allowed: bool = False,
        max_pending: int = 64,
        max_retained: int = 1_024,
    ) -> None:
        self.queue = RuntimeQueue()
        self.clock = VirtualClock()
        self.scheduler = Scheduler(self.clock, self.queue)
        self.sequence = 0
        self.events: list[Event] = []

        def next_sequence() -> int:
            self.sequence += 1
            return self.sequence

        self.emitter = EventEmitter(next_sequence, self.clock, "approval-test")
        self.remembered_policy = RememberedPolicyRegistry(
            trusted=trusted,
            wall_time_ms=lambda: self.clock.now_ms,
        )
        self.registry = ApprovalRegistry(
            "avui://app/demo",
            self.scheduler,
            self.emitter,
            self.events.append,
            trusted=trusted,
            remembered_allowed=remembered_allowed,
            max_pending=max_pending,
            max_retained=max_retained,
            remembered_policy=self.remembered_policy,
        )

    @staticmethod
    def request(
        identifier: str,
        *,
        timeout_ms: int = 60_000,
        timeout_default: ApprovalVerdict = ApprovalVerdict.DENY,
    ) -> ApprovalRequest:
        return ApprovalRequest(
            identifier=identifier,
            capability="filesystem.write",
            operation="command.invoke",
            target="avui://app/demo/command/files.write",
            arguments={"path": "/tmp/output", "content": "[redacted]"},
            origin=ApprovalOrigin(
                ApprovalOriginKind.EXTERNAL,
                "orchestrator",
                "0.4",
                "stdio",
            ),
            risk=ApprovalRisk.HIGH,
            trace_id=f"trace-{identifier}",
            consequences="Writes the selected output file.",
            preview_ref="avui://app/demo/model/change-preview",
            data_leaving=False,
            timeout_ms=timeout_ms,
            timeout_default=timeout_default,
        )


def test_operator_decision_follows_exact_presented_path_and_is_immutable() -> None:
    harness = Harness(trusted=True, remembered_allowed=True)
    requested = harness.registry.create(harness.request("apr-1"))
    assert requested.address == "avui://app/demo/approval/apr-1"
    assert requested.state is ApprovalState.REQUESTED
    assert harness.events[-1].type == "approval.requested"
    assert harness.events[-1].trace_id == "trace-apr-1"
    assert harness.events[-1].target == requested.address

    presented = harness.registry.present("apr-1")
    assert presented.state is ApprovalState.PRESENTED
    decided = harness.registry.decide_operator(
        "apr-1", ApprovalVerdict.ALLOW, ApprovalScope.REMEMBERED
    )
    assert decided.state is ApprovalState.DECIDED
    assert decided.verdict is ApprovalVerdict.ALLOW
    assert decided.scope is ApprovalScope.REMEMBERED
    assert decided.via is ApprovalVia.OPERATOR
    assert decided.remembered_policy_id is not None
    assert harness.registry.remembered_policy_inspection()["count"] == 1
    assert harness.registry.revoke_remembered_policy(
        decided.remembered_policy_id
    )
    assert decided.terminal
    assert [event.type for event in harness.events] == [
        "approval.requested",
        "approval.presented",
        "approval.decided",
    ]
    with pytest.raises(ApprovalError, match="only from REQUESTED"):
        harness.registry.present("apr-1")
    with pytest.raises(ApprovalError, match="only a PRESENTED"):
        harness.registry.decide_operator("apr-1", ApprovalVerdict.DENY)


@pytest.mark.parametrize(
    "capability",
    ("process.execute", "network.http"),
)
def test_profile_capability_spellings_support_remembered_decisions(
    capability: str,
) -> None:
    harness = Harness(trusted=True, remembered_allowed=True)
    request = replace(harness.request("profile-capability"), capability=capability)
    harness.registry.create(request)
    harness.registry.present(request.identifier)
    decided = harness.registry.decide_operator(
        request.identifier,
        ApprovalVerdict.ALLOW,
        ApprovalScope.REMEMBERED,
    )
    assert decided.remembered_policy_id is not None


def test_policy_decision_and_timeout_default_are_distinct_terminal_states() -> None:
    harness = Harness()
    harness.registry.create(harness.request("policy"))
    policy = harness.registry.decide_policy("policy", ApprovalVerdict.DENY)
    assert policy.state is ApprovalState.DECIDED
    assert policy.via is ApprovalVia.POLICY

    harness.registry.create(harness.request("timeout", timeout_ms=1_000))
    harness.clock.advance_ms(1_000)
    assert harness.scheduler.run_due() == 1
    assert harness.queue.drain() == 1
    timed_out = harness.registry.find("timeout")
    assert timed_out is not None
    assert timed_out.state is ApprovalState.TIMED_OUT
    assert timed_out.verdict is ApprovalVerdict.DENY
    assert timed_out.scope is None
    assert timed_out.via is ApprovalVia.TIMEOUT_DEFAULT
    assert harness.events[-1].type == "approval.timed_out"


def test_terminal_sink_runs_exactly_once_before_or_after_decision() -> None:
    harness = Harness()
    harness.registry.create(harness.request("observed"))
    harness.registry.present("observed")
    observed: list[ApprovalRecord] = []
    harness.registry.set_terminal_sink("observed", observed.append)
    harness.registry.decide_operator("observed", ApprovalVerdict.DENY)
    assert len(observed) == 1
    assert observed[0].state is ApprovalState.DECIDED

    harness.registry.create(harness.request("already-terminal"))
    terminal = harness.registry.decide_policy("already-terminal", ApprovalVerdict.DENY)
    late: list[ApprovalRecord] = []
    harness.registry.set_terminal_sink("already-terminal", late.append)
    assert late == [terminal]
    with pytest.raises(ApprovalError, match="already installed"):
        harness.registry.set_terminal_sink("observed", lambda _record: None)


def test_requester_scope_teardown_withdraws_and_no_grant_is_issued() -> None:
    harness = Harness()
    requester = Scope(ScopeKind.COMMAND, "write")
    harness.registry.create(harness.request("scoped"), requester)
    requester.teardown()
    withdrawn = harness.registry.find("scoped")
    assert withdrawn is not None
    assert withdrawn.state is ApprovalState.WITHDRAWN
    assert withdrawn.verdict is None
    assert withdrawn.scope is None
    assert withdrawn.via is ApprovalVia.WITHDRAWN
    assert harness.events[-1].type == "approval.withdrawn"


def test_trust_bounds_allow_on_timeout_and_remembered_scope() -> None:
    untrusted = Harness()
    with pytest.raises(ApprovalError, match="allow-on-timeout"):
        untrusted.registry.create(
            untrusted.request("unsafe-timeout", timeout_default=ApprovalVerdict.ALLOW)
        )
    untrusted.registry.create(untrusted.request("remember"))
    untrusted.registry.present("remember")
    with pytest.raises(ApprovalError, match="remembered"):
        untrusted.registry.decide_operator(
            "remember", ApprovalVerdict.ALLOW, ApprovalScope.REMEMBERED
        )

    trusted = Harness(trusted=True)
    trusted.registry.create(
        trusted.request(
            "trusted-timeout",
            timeout_ms=1_000,
            timeout_default=ApprovalVerdict.ALLOW,
        )
    )
    trusted.clock.advance_ms(1_000)
    trusted.scheduler.run_due()
    trusted.queue.drain()
    allowed = trusted.registry.find("trusted-timeout")
    assert allowed is not None
    assert allowed.verdict is ApprovalVerdict.ALLOW
    assert allowed.scope is ApprovalScope.ONCE


def test_bounds_reject_pending_overflow_and_evict_oldest_terminal_record() -> None:
    harness = Harness(max_pending=1, max_retained=2)
    harness.registry.create(harness.request("one"))
    with pytest.raises(ApprovalError, match="pending bound"):
        harness.registry.create(harness.request("two"))
    harness.registry.decide_policy("one", ApprovalVerdict.DENY)
    harness.registry.create(harness.request("two"))
    harness.registry.decide_policy("two", ApprovalVerdict.DENY)
    harness.registry.create(harness.request("three"))
    assert harness.registry.identifiers == ("two", "three")
    assert harness.registry.find("one") is None


def test_request_arguments_are_detached_and_close_withdraws_pending_once() -> None:
    harness = Harness()
    request = harness.request("close")
    harness.registry.create(request)
    request.arguments["path"] = "/changed"
    retained = harness.registry.find("close")
    assert retained is not None
    assert retained.request.arguments["path"] == "/tmp/output"
    harness.registry.close()
    assert harness.events[-1].type == "approval.withdrawn"
    assert harness.registry.identifiers == ()
    harness.registry.close()
    with pytest.raises(ApprovalError, match="closed"):
        harness.registry.create(harness.request("late"))


def test_transition_observers_are_isolated_and_presenter_lease_is_exclusive() -> None:
    harness = Harness()
    observed: list[ApprovalRecord] = []

    def hostile(_record: ApprovalRecord) -> None:
        raise RuntimeError("presentation failed")

    hostile_id = harness.registry.add_transition_observer(hostile)
    observed_id = harness.registry.add_transition_observer(observed.append)
    assert harness.registry.claim_presenter("primary")
    assert harness.registry.claim_presenter("primary")
    assert not harness.registry.claim_presenter("secondary")
    harness.registry.create(harness.request("observed"))
    harness.registry.present("observed")
    assert [record.state for record in observed] == [
        ApprovalState.REQUESTED,
        ApprovalState.PRESENTED,
    ]
    assert harness.registry.transition_observer_failures == 2
    assert harness.registry.remove_transition_observer(hostile_id)
    assert harness.registry.remove_transition_observer(observed_id)
    assert not harness.registry.remove_transition_observer(observed_id)
    assert not harness.registry.release_presenter("secondary")
    assert harness.registry.release_presenter("primary")
    assert harness.registry.presenter_owner == ""


def test_preview_reference_must_be_a_canonical_address() -> None:
    request = Harness.request("invalid-preview")
    with pytest.raises(ApprovalError, match="canonical"):
        ApprovalRequest(
            request.identifier,
            request.capability,
            request.operation,
            request.target,
            request.arguments,
            request.origin,
            request.risk,
            request.trace_id,
            request.consequences,
            preview_ref="relative-preview",
        )
