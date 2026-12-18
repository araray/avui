"""Table 15.1 per-scope default boundary policies (AVUI-REL-002..006).

A boundary constructed WITHOUT a decide realizes the standing per-scope
default from spec 14 §15.1 Table 15.1, cross-checked row-by-row against
the shared corpus at ``tests/errors/avui_boundary_v1.json``:

- property/widget/view failures replace at the nearest boundary;
- provider failures retry only when the failure is retry-safe AND the
  boundary declares a bounded retry policy (else replace);
- backend failures retry under the same gate, else shut down in a
  controlled way;
- application failures shut down.

An explicitly DECLINING decide (returning ``None``) stays distinct
(AVUI-REL-005): it propagates instead of consulting the table, RETRY is
never selected without a declared bounded policy (AVUI-REL-004), and
fatal conditions bypass every default (AVUI-REL-006).

The fatal carve-out beats every scope default (AVUI-REL-018).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from avui.errors import AvuiError, ErrorScope
from avui.runtime.boundary import (
    FATAL_CONDITION_CODE,
    BoundaryKind,
    BoundaryPolicy,
    BoundarySite,
    BoundaryStatus,
    ErrorBoundary,
    EscalationChain,
    make_boundary_site,
)
from avui.runtime.retry import RetryPolicy, VirtualRetryClock

CORPUS_PATH = (
    Path(__file__).resolve().parents[2]
    / "tests"
    / "errors"
    / "avui_boundary_v1.json"
)

_SCOPE_OF = {
    "property": ErrorScope.PROPERTY,
    "widget": ErrorScope.WIDGET,
    "provider": ErrorScope.PROVIDER,
    "view": ErrorScope.VIEW,
    "backend": ErrorScope.BACKEND,
    "application": ErrorScope.APPLICATION,
}
_POLICY_OF = {
    "replace": BoundaryPolicy.REPLACE,
    "shutdown": BoundaryPolicy.SHUTDOWN,
    "retry": BoundaryPolicy.RETRY,
}

# The narrowest boundary kind (handler, containment scope PROPERTY) admits
# every wider scope, so one construction covers the whole Table 15.1
# scope column.
_HANDLER = BoundaryKind.HANDLER


def _site(scope: ErrorScope, name: str = "wiring") -> BoundarySite:
    return make_boundary_site(_HANDLER, name, scope=scope)


def _corpus_rows() -> list[dict]:
    corpus = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))
    return corpus["default_policies"]["rows"]


def _failing_operation(retry_safe: bool) -> Callable[[], bool]:
    calls: list[int] = []

    def operation() -> bool:
        calls.append(1)
        if len(calls) < 3:
            raise AvuiError("corpus failure", retry_safe=retry_safe)
        return True

    return operation


@pytest.mark.parametrize(
    "row", _corpus_rows(), ids=[row["name"] for row in _corpus_rows()]
)
def test_scope_default_matches_corpus_row(row: dict) -> None:
    scope = _SCOPE_OF[row["scope"]]
    expected = _POLICY_OF[row["policy"]]
    boundary = ErrorBoundary(
        _site(scope),
        retry_policy=(
            RetryPolicy(max_attempts=3) if row["retry_policy"] else None
        ),
        clock=VirtualRetryClock(),
    )
    operation = _failing_operation(row["retry_safe"])

    if expected is BoundaryPolicy.REPLACE:
        result = boundary.run(operation)
        assert result.status is BoundaryStatus.CONTAINED, row["name"]
        assert result.completed is False, row["name"]
        assert result.policy is BoundaryPolicy.REPLACE, row["name"]
        assert result.error is not None, row["name"]
        # The wrapped failure carries the boundary's containment scope and
        # the original retry_safe eligibility.
        assert result.error.scope is scope, row["name"]
        assert result.error.retry_safe is row["retry_safe"], row["name"]
    elif expected is BoundaryPolicy.RETRY:
        result = boundary.run(operation)
        assert result.status is BoundaryStatus.COMPLETED, row["name"]
        assert result.completed is True, row["name"]
        assert result.policy is BoundaryPolicy.RETRY, row["name"]
        # The initial failure plus two bounded attempts inside the retry
        # schedule.
        assert result.attempts == 3, row["name"]
    else:  # BoundaryPolicy.SHUTDOWN
        with pytest.raises(AvuiError) as escalated:
            boundary.run(operation)
        # A controlled shutdown escalates the failure to the application
        # scope before it escapes the boundary.
        assert escalated.value.scope is ErrorScope.APPLICATION, row["name"]
        assert escalated.value.code == "runtime.error", row["name"]


def test_decline_is_distinct_from_no_decide() -> None:
    # Absent decide: the PROPERTY scope default contains (replace).
    absent = ErrorBoundary(_site(ErrorScope.PROPERTY))
    contained = absent.run(
        lambda: 1 / 0  # type: ignore[arg-type,return-value]
    )
    assert contained.status is BoundaryStatus.CONTAINED
    assert contained.policy is BoundaryPolicy.REPLACE

    # An explicitly declining decide at the same site propagates instead
    # (AVUI-REL-005): the wrapped failure escapes the boundary.
    declining = ErrorBoundary(
        _site(ErrorScope.PROPERTY), decide=lambda error: None
    )
    with pytest.raises(AvuiError) as propagated:
        declining.run(
            lambda: 1 / 0  # type: ignore[arg-type,return-value]
        )
    assert propagated.value.scope is ErrorScope.PROPERTY


def test_narrow_scopes_replace_even_when_retry_eligible() -> None:
    # Only provider/backend scopes may select RETRY from the table; a
    # property-scope boundary replaces even when the failure is
    # retry-safe and a bounded retry policy is declared.
    boundary = ErrorBoundary(
        _site(ErrorScope.PROPERTY),
        retry_policy=RetryPolicy(max_attempts=3),
        clock=VirtualRetryClock(),
    )
    result = boundary.run(_failing_operation(retry_safe=True))
    assert result.policy is BoundaryPolicy.REPLACE
    assert result.completed is False
    assert boundary.contained_count == 1


def test_fatal_bypass_beats_scope_default() -> None:
    # The APPLICATION scope default would shut down, but fatal conditions
    # are never contained: one typed diagnostic, then the original
    # condition propagates untouched (AVUI-REL-006).
    diagnostics: list[AvuiError] = []
    boundary = ErrorBoundary(
        _site(ErrorScope.APPLICATION, "app"),
        on_diagnostic=diagnostics.append,
    )
    with pytest.raises(KeyboardInterrupt):
        boundary.run(
            lambda: (_ for _ in ()).throw(KeyboardInterrupt())  # type: ignore[misc]
        )
    assert len(diagnostics) == 1
    assert diagnostics[0].code == FATAL_CONDITION_CODE
    assert diagnostics[0].scope is ErrorScope.APPLICATION


def test_escalation_chain_terminates_at_absent_decide() -> None:
    # A chain boundary with NO decide stops the walk at its Table 15.1
    # scope default instead of declining toward the application boundary.
    handler = ErrorBoundary(make_boundary_site(BoundaryKind.HANDLER, "h"))
    application = ErrorBoundary(
        make_boundary_site(BoundaryKind.APPLICATION, "app")
    )
    outcome = EscalationChain([handler, application]).escalate(
        RuntimeError("wiring")
    )
    assert outcome.contained_by is BoundaryKind.HANDLER
    assert outcome.policy is BoundaryPolicy.REPLACE
    assert outcome.error is not None
    assert outcome.diagnostics == 1


def test_escalation_chain_mixed_absent_decide_terminates_mid_walk() -> None:
    # Declines keep walking (AVUI-REL-005); the first boundary with no
    # decide terminates the walk at its scope default.
    handler = ErrorBoundary(
        make_boundary_site(BoundaryKind.HANDLER, "h"),
        decide=lambda error: None,
    )
    view = ErrorBoundary(make_boundary_site(BoundaryKind.VIEW, "pane"))
    application = ErrorBoundary(
        make_boundary_site(BoundaryKind.APPLICATION, "app")
    )
    outcome = EscalationChain([handler, view, application]).escalate(
        RuntimeError("wiring")
    )
    assert outcome.contained_by is BoundaryKind.VIEW
    assert outcome.policy is BoundaryPolicy.REPLACE
    assert outcome.diagnostics == 2
