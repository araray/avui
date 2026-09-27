"""Headless acceptance test for the approval-flow reference application.

Runs the example exactly the way its documentation describes (as a script)
and asserts the observable scenario outcomes: the full Table 10.5–10.6
lifecycle (present, allow-once, deny, timeout default, withdrawal, policy
decision, out-of-table rejection), remembered scope under a trusted
posture, redacted arguments, correlated audit records, and byte-identical
output across two runs (determinism).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "approval_flow.py"

FRAME_MARKERS = {
    "idle": "no approvals pending",
    "presented": "Approval required · high risk",
    "queued": "2 pending",
    "countdown": "presenting net-timeout",
    "remembered-scope": "presenting exec-tool",
    "preview-unavailable": "presenting stale-preview",
    "too-small": "terminal too small",
}


def run_flow() -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def summary_of(completed: subprocess.CompletedProcess[str]) -> dict:
    marker = "--- summary ---\n"
    assert marker in completed.stdout
    body = completed.stdout[completed.stdout.index(marker) + len(marker) :]
    return json.loads(body[: body.rindex("}") + 1])


def test_approval_flow_scenario_completes_headlessly() -> None:
    completed = run_flow()
    assert completed.returncode == 0, completed.stderr
    for frame, marker in FRAME_MARKERS.items():
        assert marker in completed.stdout, f"{frame} frame missing {marker!r}"


def test_approval_flow_lifecycle_paths() -> None:
    completed = run_flow()
    assert completed.returncode == 0, completed.stderr
    summary = summary_of(completed)
    assert summary["write_presented_with_diff"]
    assert summary["write_initial_scope"] == "once"
    assert summary["write_cycled_scope"] == "session"
    assert summary["details_collapsed"]
    assert summary["diff_navigation"]
    assert summary["write_allowed_once"]
    assert summary["queued_waited"]
    assert summary["queued_presented_after_drain"]
    assert summary["queued_denied_by_operator"]
    assert summary["policy_denied_without_presentation"]
    assert summary["esc_denies"]
    assert summary["countdown_visible"]
    assert summary["timeout_default_deny"]
    assert summary["withdrawn"]
    assert summary["invalid_transition_rejected"]


def test_approval_flow_remembered_scope_and_audit_correlation() -> None:
    completed = run_flow()
    assert completed.returncode == 0, completed.stderr
    summary = summary_of(completed)
    assert summary["remembered_offered"]
    assert summary["remembered_selected"]
    assert summary["remembered_granted_then_revoked"]
    assert summary["audit_approval_events"] >= 14
    assert summary["audit_correlated"]
    assert summary["audit_events"] == [
        "approval.decided",
        "approval.presented",
        "approval.requested",
        "approval.timed_out",
        "approval.withdrawn",
    ]
    assert [entry["approval"] for entry in summary["ledger"]] == [
        "write-diff",
        "exec-tool",
    ]
    assert not summary["pending_after_scenario"]


def test_approval_flow_output_is_deterministic() -> None:
    first = run_flow()
    second = run_flow()
    assert first.returncode == 0 and second.returncode == 0
    assert first.stdout == second.stdout
