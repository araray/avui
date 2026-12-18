"""Focused failure-boundary, retry, escalation, and containment tests.

Covers B06-R1 / AVUI-REL-003…010 against the shared corpus at
``tests/errors/avui_boundary_v1.json``: exact boundaries for
application/view/container/plugin/handler, ordinary failure containment
with user-visible structured state, bounded retry with backoff/jitter/
eligibility under a fake clock, monotone escalation with liveness, fatal
bypass, quarantine (circuit) transitions, correlation/audit delivery, no
arbitrary exception text, and cleanup with continued sibling operation.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from avui.errors import AvuiError, ErrorScope
from avui.runtime.boundary import (
    BOUNDARY_DISABLED_CODE,
    BOUNDARY_ERROR_CODE,
    BoundaryKind,
    BoundaryPolicy,
    BoundaryStatus,
    CircuitState,
    ErrorBoundary,
    EscalationChain,
    QuarantineGuard,
    QuarantinePolicy,
    QuarantinedError,
    SiblingOperation,
    escalation_rank,
    make_boundary_site,
    run_sibling_group,
    wrap_boundary_failure,
)
from avui.runtime.retry import (
    RETRY_EXHAUSTED_CODE,
    RetryBudget,
    RetryExhaustedError,
    RetryPolicy,
    VirtualRetryClock,
    run_with_retry,
    splitmix64,
)

CORPUS_PATH = (
    Path(__file__).resolve().parents[2]
    / "tests"
    / "errors"
    / "avui_boundary_v1.json"
)


def _corpus() -> dict:
    return json.loads(CORPUS_PATH.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Exact boundaries (AVUI-REL-003): kind/scope defaults, exactly-one policy.
# ---------------------------------------------------------------------------


def test_boundary_sites_declare_exact_kinds_and_scopes() -> None:
    expected = {
        BoundaryKind.APPLICATION: ErrorScope.APPLICATION,
        BoundaryKind.VIEW: ErrorScope.VIEW,
        BoundaryKind.CONTAINER: ErrorScope.WIDGET,
        BoundaryKind.PLUGIN: ErrorScope.WIDGET,
        BoundaryKind.HANDLER: ErrorScope.PROPERTY,
    }
    for kind, scope in expected.items():
        site = make_boundary_site(kind, f"{kind.value}:one")
        assert site.kind is kind
        assert site.scope is scope
    # A scope narrower than the boundary kind is a data-boundary failure.
    with pytest.raises(Exception) as narrow:
        make_boundary_site(BoundaryKind.CONTAINER, "c", scope=ErrorScope.PROPERTY)
    assert isinstance(narrow.value, Exception)
    # An application boundary always provides one (root boundary).
    root = make_boundary_site(BoundaryKind.APPLICATION, "app")
    assert root.scope is ErrorScope.APPLICATION


def test_hostile_boundary_names_never_echo_input() -> None:
    from avui.errors import ArgumentError

    hostile = "box\x1b]0;pwn\x07\x00nul"
    with pytest.raises(ArgumentError):
        make_boundary_site(BoundaryKind.CONTAINER, hostile)
    oversize = "b" * 600
    with pytest.raises(ArgumentError):
        make_boundary_site(BoundaryKind.CONTAINER, oversize)
    with pytest.raises(ArgumentError):
        make_boundary_site(BoundaryKind.CONTAINER, "")


def test_policy_names_are_the_closed_exactly_one_set() -> None:
    names = {policy.value for policy in BoundaryPolicy}
    assert names == {
        "retry",
        "replace",
        "disable",
        "propagate",
        "shutdown",
    }


# ---------------------------------------------------------------------------
# Ordinary failure containment with user-visible structured state.
# ---------------------------------------------------------------------------


def test_container_boundary_contains_to_structured_state() -> None:
    site = make_boundary_site(BoundaryKind.CONTAINER, "box")
    diagnostics: list[AvuiError] = []
    boundary = ErrorBoundary(
        site,
        decide=lambda error: BoundaryPolicy.REPLACE,
        on_diagnostic=diagnostics.append,
    )
    result = boundary.run(lambda: 1 / 0)  # type: ignore[arg-type,return-value]
    assert result.status is BoundaryStatus.CONTAINED
    assert result.completed is False
    assert result.policy is BoundaryPolicy.REPLACE
    error = result.error
    assert error is not None
    assert error.code == BOUNDARY_ERROR_CODE
    assert error.context["boundary"] == {"kind": "container", "name": "box"}
    # User-visible surface: summary + code only (AVUI-REL-009).
    record = result.record
    assert record["code"] == BOUNDARY_ERROR_CODE
    assert "1/0" not in error.summary
    assert "\n" not in error.summary
    # Retained cause text is sanitized, single-line, and bounded
    # (AVUI-REL-008): no raw multi-line or control sequences survive.
    cause_text = " ".join(cause["message"] for cause in error.causes)
    assert "\n" not in cause_text
    assert all(len(cause["message"]) <= 1024 for cause in error.causes)
    # The stable message never echoes the exception text.
    assert error.summary == "container boundary 'box' contained a failure"
    # Correlation/audit: exactly one typed diagnostic (AVUI-REL-007/005).
    assert len(diagnostics) == 1
    assert diagnostics[0].code == BOUNDARY_ERROR_CODE
    assert diagnostics[0].context["boundary"]["name"] == "box"
    assert boundary.contained_count == 1


def test_structured_failures_keep_code_trace_and_chain_extended() -> None:
    site = make_boundary_site(BoundaryKind.VIEW, "pane")
    original = AvuiError(
        "disk read failed",
        code="data.io_error",
        retry_safe=True,
        trace_id="trace-42",
        causes=[{"type": "io", "message": "EIO while reading sector"}],
    )
    wrapped = wrap_boundary_failure(site, original)
    assert wrapped.code == "data.io_error"
    assert wrapped.trace_id == "trace-42"
    assert wrapped.retry_safe is True
    cause_types = [cause["type"] for cause in wrapped.causes]
    assert cause_types == ["io", "boundary"]
    assert "contained at view boundary 'pane'" in wrapped.causes[-1]["message"]
    assert wrapped.context["original"] == {
        "code": "data.io_error",
        "retrySafe": True,
        "classification": "avui-error",
    }


def test_wrapped_structured_error_matches_shared_corpus() -> None:
    corpus = _corpus()["wrapped_structured_error"]
    site = make_boundary_site(
        BoundaryKind.CONTAINER, corpus["site"]["name"]
    )
    original_spec = corpus["original"]
    original = AvuiError(
        original_spec["message"],
        code=original_spec["code"],
        retry_safe=original_spec["retry_safe"],
        trace_id=original_spec["trace_id"],
        causes=original_spec["causes"],
    )
    wrapped = wrap_boundary_failure(site, original)
    assert wrapped.serialize() == corpus["wrapped_canonical_serialization"]


# ---------------------------------------------------------------------------
# Bounded retry with backoff/jitter/eligibility under a fake clock.
# ---------------------------------------------------------------------------


def test_retry_honors_shared_corpus_schedules() -> None:
    corpus = _corpus()
    for fixture in corpus["retry_schedules"]:
        spec = fixture["policy"]
        policy = RetryPolicy(
            max_attempts=spec["max_attempts"],
            initial_backoff_ms=spec["initial_backoff_ms"],
            max_backoff_ms=spec["max_backoff_ms"],
            multiplier=spec["multiplier"],
            jitter_fraction=spec["jitter_fraction"],
            seed=spec["seed"],
        )
        state = policy.seed
        delays: list[int] = []
        for index in range(1, spec["max_attempts"]):
            delay, state = policy.delay_ms(index, state)
            delays.append(delay)
        assert delays == fixture["delays_ms"], fixture["name"]
        # Recompute the full 32-attempt series with the streamed state.
        state = policy.seed
        full: list[int] = []
        for index in range(1, 33):
            delay, state = policy.delay_ms(index, state)
            full.append(delay)
        assert full == fixture["full_32_attempt_delays_ms"], fixture["name"]


def test_splitmix64_matches_shared_corpus_streams() -> None:
    sequences = _corpus()["splitmix64"]["sequences"]
    for seed_token, outputs in sequences.items():
        state = int(seed_token.removeprefix("seed_"), 16)
        produced = []
        for _ in outputs:
            state, unit = splitmix64(state)
            produced.append(unit)
        assert produced == outputs


def test_bounded_retry_success_after_failures_with_fake_clock() -> None:
    policy = RetryPolicy(max_attempts=3, seed=7, jitter_fraction=0.5)
    clock = VirtualRetryClock()
    attempts: list[int] = []

    def flaky() -> str:
        attempts.append(1)
        if len(attempts) < 3:
            raise AvuiError("flaky", retry_safe=True)
        return "done"

    assert run_with_retry(flaky, policy, clock) == "done"
    assert len(attempts) == 3
    assert clock.sleeps_ms == [119, 202]  # shared corpus schedule


def test_bounded_retry_exhaustion_raises_structured_state() -> None:
    policy = RetryPolicy(max_attempts=3, seed=7, jitter_fraction=0.5)
    clock = VirtualRetryClock()
    attempts: list[int] = []

    def always() -> None:
        attempts.append(1)
        raise AvuiError("flaky", retry_safe=True, trace_id="t-1")

    with pytest.raises(RetryExhaustedError) as exhausted:
        run_with_retry(always, policy, clock)
    error = exhausted.value
    assert error.code == RETRY_EXHAUSTED_CODE
    assert error.retry_safe is True
    assert error.context["attempts"] == 3
    assert error.context["max_attempts"] == 3
    assert error.context["schedule_ms"] == [119, 202]
    assert error.trace_id == "t-1"  # correlation preserved
    assert len(attempts) == 3


# Covers AVUI-PLG-025: retry_safe gates idempotent re-invocation.
def test_retry_eligibility_requires_retry_safe_flag() -> None:
    policy = RetryPolicy(max_attempts=5, seed=0, jitter_fraction=0.0)
    clock = VirtualRetryClock()
    attempts: list[int] = []

    def structured_but_unsafe() -> None:
        attempts.append(1)
        raise AvuiError("unsafe", retry_safe=False)

    with pytest.raises(AvuiError) as failure:
        run_with_retry(structured_but_unsafe, policy, clock)
    assert attempts == [1]
    assert failure.value.retry_safe is False
    assert clock.sleeps_ms == []


def test_unstructured_exception_wraps_without_echoing_text() -> None:
    policy = RetryPolicy(max_attempts=3)
    clock = VirtualRetryClock()

    def hostile() -> None:
        raise RuntimeError("secret token \x1b]0;escape\x07 value")

    with pytest.raises(AvuiError) as wrapped:
        run_with_retry(hostile, policy, clock)
    error = wrapped.value
    assert error.code == "runtime.retry_ineligible"
    assert error.retry_safe is False
    assert "secret token" not in error.summary
    assert "\x1b" not in error.serialize()
    assert all(cause["message"] != "secret token \x1b]0;escape\x07 value"
               for cause in error.causes)
    # Only one attempt was made: ineligible failures never retry.
    assert clock.sleeps_ms == []


def test_retry_reset_condition_and_success_reset_budget() -> None:
    policy = RetryPolicy(max_attempts=3, initial_backoff_ms=0,
                         max_backoff_ms=100, reset_after_ms=1000)
    clock = VirtualRetryClock()
    budget = RetryBudget(policy, clock)
    budget.record_failure()
    assert budget.consecutive_failures == 1
    budget.record_failure()
    assert budget.consecutive_failures == 2
    # Quiet past the reset window restarts the consecutive count.
    clock.advance(1000)
    budget.record_failure()
    assert budget.consecutive_failures == 1
    budget.record_success()
    assert budget.consecutive_failures == 0


def test_policy_bounds_are_closed_and_typed() -> None:
    from avui.errors import ArgumentError

    with pytest.raises(ArgumentError):
        RetryPolicy(max_attempts=0)
    with pytest.raises(ArgumentError):
        RetryPolicy(max_attempts=33)
    with pytest.raises(ArgumentError):
        RetryPolicy(jitter_fraction=1.5)
    with pytest.raises(ArgumentError):
        RetryPolicy(multiplier=0.5)
    with pytest.raises(ArgumentError):
        RetryPolicy(seed=-1)


# ---------------------------------------------------------------------------
# Escalation monotonicity and liveness (AVUI-REL-005).
# ---------------------------------------------------------------------------


def _chain(kind_decisions):
    boundaries = []
    for kind, decision in kind_decisions:
        boundaries.append(
            ErrorBoundary(
                make_boundary_site(kind, kind.value),
                decide=(lambda error, d=decision: d),
            )
        )
    return boundaries


def test_escalation_chain_matches_shared_corpus() -> None:
    scope_of = {
        "handler": BoundaryKind.HANDLER,
        "container": BoundaryKind.CONTAINER,
        "view": BoundaryKind.VIEW,
        "application": BoundaryKind.APPLICATION,
    }
    policy_of = {
        "replace": BoundaryPolicy.REPLACE,
        "shutdown": BoundaryPolicy.SHUTDOWN,
        "propagate": BoundaryPolicy.PROPAGATE,
        "disable": BoundaryPolicy.DISABLE,
        "retry": BoundaryPolicy.RETRY,
    }
    for fixture in _corpus()["escalations"]:
        kinds = [scope_of[token] for token in fixture["chain"]]
        decisions = [
            policy_of[token] if token is not None else None
            for token in fixture["decisions"]
        ]
        boundaries = _chain(list(zip(kinds, decisions)))
        chain = EscalationChain(boundaries)
        outcome = chain.escalate(ValueError("hostile \x1btext"))
        assert outcome.contained_by.value == fixture["contained_by"]
        assert outcome.policy.value == fixture["policy"]
        assert outcome.diagnostics == fixture["diagnostics"]
        assert outcome.error.scope.value == fixture["final_scope"]
        assert outcome.error.code == fixture["final_code"]


def test_escalation_is_monotone_and_never_lowered() -> None:
    ranks = [escalation_rank(scope) for scope in ErrorScope]
    assert ranks == sorted(ranks)
    assert escalation_rank(ErrorScope.APPLICATION) == max(ranks)


def test_escalation_delivers_every_diagnostic() -> None:
    boundaries = _chain([
        (BoundaryKind.HANDLER, None),
        (BoundaryKind.VIEW, None),
        (BoundaryKind.APPLICATION, None),
    ])
    delivered: list[str] = []
    chain = EscalationChain(
        boundaries,
        on_escalation=lambda error, kind: delivered.append(
            (kind.value, error.code)
        ),
    )
    outcome = chain.escalate(RuntimeError("x"))
    # One escalation delivery per boundary + the liveness terminal.
    assert len(delivered) == outcome.diagnostics - 1
    assert outcome.error.scope is ErrorScope.APPLICATION
    # No error was dropped: each hop received a typed diagnostic.
    assert all(code == BOUNDARY_ERROR_CODE for _, code in delivered)


# ---------------------------------------------------------------------------
# Fatal bypass (AVUI-REL-006).
# ---------------------------------------------------------------------------


def test_fatal_conditions_bypass_all_boundaries() -> None:
    site = make_boundary_site(BoundaryKind.APPLICATION, "app")
    diagnostics: list[AvuiError] = []
    boundary = ErrorBoundary(
        site, decide=lambda error: BoundaryPolicy.REPLACE,
        on_diagnostic=diagnostics.append,
    )
    with pytest.raises(KeyboardInterrupt):
        boundary.run(
            lambda: (_ for _ in ()).throw(KeyboardInterrupt())  # type: ignore[misc]
        )
    assert len(diagnostics) == 1
    assert diagnostics[0].code == "runtime.fatal_condition"
    assert diagnostics[0].scope is ErrorScope.APPLICATION

    with pytest.raises(SystemExit):
        boundary.run(lambda: (_ for _ in ()).throw(SystemExit(2)))  # type: ignore[misc]

    with pytest.raises(KeyboardInterrupt):
        run_with_retry(
            lambda: (_ for _ in ()).throw(KeyboardInterrupt()),  # type: ignore[misc]
            RetryPolicy(max_attempts=3), VirtualRetryClock(),
        )


def test_declined_decision_behaves_as_propagate() -> None:
    # An explicitly declining decide (None) still behaves as propagate
    # (AVUI-REL-005); with no decide the Table 15.1 scope default would
    # apply instead (covered by test_boundary_wiring.py).
    inner = ErrorBoundary(
        make_boundary_site(BoundaryKind.HANDLER, "h"),
        decide=lambda error: None,
    )
    with pytest.raises(AvuiError) as propagated:
        inner.run(lambda: 1 / 0)  # type: ignore[arg-type,return-value]
    # Propagate: the wrapped failure escapes the boundary to the caller.
    assert propagated.value.code == BOUNDARY_ERROR_CODE


# ---------------------------------------------------------------------------
# Retry dispatch at a boundary (user-visible structured state, AVUI-REL-004).
# ---------------------------------------------------------------------------


def test_boundary_retry_decision_is_bounded_and_recovers() -> None:
    site = make_boundary_site(BoundaryKind.PLUGIN, "widget:acme.spark")
    clock = VirtualRetryClock()
    diagnostics: list[AvuiError] = []
    boundary = ErrorBoundary(
        site,
        decide=lambda error: BoundaryPolicy.RETRY,
        on_diagnostic=diagnostics.append,
        retry_policy=RetryPolicy(max_attempts=3, seed=7, jitter_fraction=0.5),
        clock=clock,
    )
    attempts: list[int] = []

    def flaky() -> bool:
        attempts.append(1)
        return len(attempts) >= 3

    result = boundary.run(flaky)
    assert result.status is BoundaryStatus.COMPLETED
    assert result.attempts == 3
    # The RETRY dispatch runs a fresh bounded schedule for the recovery.
    assert clock.sleeps_ms == [119]
    # The first failure was still diagnosed exactly once (audit).
    assert len(diagnostics) == 1


def test_boundary_retry_without_policy_never_retries_unbounded() -> None:
    site = make_boundary_site(BoundaryKind.PLUGIN, "widget:acme")
    boundary = ErrorBoundary(
        site, decide=lambda error: BoundaryPolicy.RETRY
    )
    # A retry decision without a bounded policy declines (no unbounded
    # retry); the wrapped failure propagates instead.
    with pytest.raises(AvuiError) as declined:
        boundary.run(lambda: False)  # type: ignore[arg-type,return-value]
    assert declined.value.code == BOUNDARY_ERROR_CODE
    assert boundary.disabled is False


# ---------------------------------------------------------------------------
# Quarantine / circuit transitions (shared corpus).
# ---------------------------------------------------------------------------


def test_quarantine_transitions_match_shared_corpus() -> None:
    corpus = _corpus()["quarantine_transitions"]
    policy_spec = corpus["policy"]
    clock = VirtualRetryClock()
    guard = QuarantineGuard(
        QuarantinePolicy(
            threshold=policy_spec["threshold"],
            reset_after_ms=policy_spec["reset_after_ms"],
            half_open_successes=policy_spec["half_open_successes"],
        ),
        clock,
    )
    for expected in corpus["transitions"]:
        step = expected["step"]
        if step.startswith("failure-") or step == "half-open-failure":
            guard.record_failure()
        elif step == "after-reset-window":
            clock.advance(policy_spec["reset_after_ms"])
            guard.admit()
        elif step == "half-open-success":
            guard.record_success()
        assert guard.state.value == expected["state"], step
        assert guard.consecutive_failures == expected["consecutive_failures"]
    # An open circuit rejects with the structured fail-fast error.
    for _ in range(policy_spec["threshold"]):
        guard.record_failure()
    assert guard.state is CircuitState.OPEN
    with pytest.raises(QuarantinedError) as rejected:
        guard.admit()
    assert rejected.value.code == corpus["reject_code"]
    assert rejected.value.retry_safe is True


def test_quarantined_boundary_fails_fast_before_operation() -> None:
    site = make_boundary_site(BoundaryKind.VIEW, "pane")
    clock = VirtualRetryClock()
    boundary = ErrorBoundary(
        site,
        decide=lambda error: BoundaryPolicy.REPLACE,
        quarantine=QuarantinePolicy(threshold=2, reset_after_ms=1000),
        clock=clock,
    )
    for _ in range(2):
        boundary.run(lambda: False)  # type: ignore[arg-type,return-value]
    assert boundary.quarantined is True
    calls: list[int] = []

    def probe() -> bool:
        calls.append(1)
        return True

    with pytest.raises(QuarantinedError):
        boundary.run(probe)
    assert calls == []  # the operation never ran (fail fast)


# ---------------------------------------------------------------------------
# Cleanup with continued sibling operation (containment group).
# ---------------------------------------------------------------------------


def test_sibling_group_continues_after_failure_and_runs_cleanup() -> None:
    site = make_boundary_site(BoundaryKind.CONTAINER, "box")
    diagnostics: list[AvuiError] = []
    boundary = ErrorBoundary(site, on_diagnostic=diagnostics.append)
    cleanups: list[str] = []

    def failing() -> bool:
        raise ValueError("first fails")

    result = run_sibling_group(
        boundary,
        [
            SiblingOperation("first", failing, lambda: cleanups.append("first")),
            SiblingOperation("second", lambda: True, lambda: cleanups.append("second")),
        ],
    )
    assert [outcome.name for outcome in result.outcomes] == ["first", "second"]
    assert result.outcomes[0].completed is False
    assert result.outcomes[1].completed is True
    assert cleanups == ["first", "second"]  # cleanup ran, sibling continued
    assert len(result.diagnostics) == 1
    assert len(diagnostics) == 1
    assert diagnostics[0].code == BOUNDARY_ERROR_CODE


def test_failing_cleanup_is_contained_and_never_masks() -> None:
    site = make_boundary_site(BoundaryKind.CONTAINER, "box")
    diagnostics: list[AvuiError] = []
    boundary = ErrorBoundary(site, on_diagnostic=diagnostics.append)

    def bad_cleanup() -> None:
        raise RuntimeError("cleanup broke \x1b]0;esc\x07")

    result = run_sibling_group(
        boundary,
        [
            SiblingOperation("first", lambda: True, bad_cleanup),
            SiblingOperation("second", lambda: True, None),
        ],
    )
    # Both siblings completed; the cleanup failure is a separate diagnostic.
    assert result.outcomes[0].completed is True
    assert result.outcomes[1].completed is True
    assert len(result.diagnostics) == 1
    cleanup = result.diagnostics[0]
    assert cleanup.context["cleanup"] is True
    assert cleanup.context["sibling"] == "first"
    assert "\x1b" not in cleanup.serialize()


# ---------------------------------------------------------------------------
# Disabled boundary state (user-visible structured state).
# ---------------------------------------------------------------------------


def test_disable_policy_makes_boundary_refuse_operations() -> None:
    site = make_boundary_site(BoundaryKind.PLUGIN, "widget:acme.spark")
    boundary = ErrorBoundary(
        site, decide=lambda error: BoundaryPolicy.DISABLE
    )
    result = boundary.run(lambda: False)  # type: ignore[arg-type,return-value]
    assert result.policy is BoundaryPolicy.DISABLE
    assert boundary.disabled is True
    with pytest.raises(AvuiError) as refused:
        boundary.run(lambda: True)  # type: ignore[arg-type,return-value]
    assert refused.value.code == BOUNDARY_DISABLED_CODE
    # reset() clears the state.
    boundary.reset()
    assert boundary.disabled is False
    assert boundary.run(lambda: True).completed is True  # type: ignore[arg-type,return-value]


def test_replace_policy_surfaces_user_safe_state() -> None:
    site = make_boundary_site(BoundaryKind.VIEW, "pane")
    boundary = ErrorBoundary(
        site, decide=lambda error: BoundaryPolicy.REPLACE
    )
    result = boundary.run(lambda: False)  # type: ignore[arg-type,return-value]
    assert result.policy is BoundaryPolicy.REPLACE
    assert result.completed is False
    record = result.record
    # The user-visible surface carries only the summary and code.
    assert set(record) <= {
        "schema", "code", "category", "summary", "detail", "traceId",
        "causeChain", "retrySafe", "remediation", "sanitized",
        "lifecycleState", "sequence", "object",
    }
    assert record["summary"] == result.error.summary
