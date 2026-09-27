"""Headless acceptance test for the interactive REPL reference application.

Runs the example exactly the way its documentation describes (as a script)
and asserts the observable scenario outcomes: palette projection with
capability warnings and disabled reasons, typed invocation with
validation-before-execution, approval deny/approve-session outcomes,
sensitive-argument redaction in the approval and audit, palette argument
entry, the async completion adapter under virtual time, recent actions,
and byte-identical output across two runs (determinism).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "interactive_repl.py"

FRAME_MARKERS = {
    "boot": "no recent actions",
    "filtered": "Command palette",
    "echo": "echo: hello from the typed entry",
    "approval-presented": "Approval required · moderate risk",
    "denied": "repl.fetch: approval required",
    "approved": "fetch https://example.internal/status: 200 (fake)",
    "degraded": "agent back end unreachable",
    "too-small": "terminal too small",
}


def run_repl() -> subprocess.CompletedProcess[str]:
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


def test_repl_scenario_completes_headlessly() -> None:
    completed = run_repl()
    assert completed.returncode == 0, completed.stderr
    for frame, marker in FRAME_MARKERS.items():
        assert marker in completed.stdout, f"{frame} frame missing {marker!r}"


def test_repl_palette_and_approval_outcomes() -> None:
    completed = run_repl()
    assert completed.returncode == 0, completed.stderr
    summary = summary_of(completed)
    assert summary["filtered_matches"] == 1
    assert summary["fetch_capability_warning"]
    assert summary["invalid_json_rejected_before_invocation"]
    assert summary["approval_presented"]
    assert summary["approval_denied"]
    assert summary["approval_approved_session"]
    assert summary["session_grant_held"]


def test_repl_sensitive_arguments_are_redacted() -> None:
    completed = run_repl()
    assert completed.returncode == 0, completed.stderr
    summary = summary_of(completed)
    assert summary["secret_redacted_in_approval"]
    assert summary["secret_redaction_fields"] == ["arguments.token"]
    assert summary["secret_never_leaked"]
    assert "hunter2-supersecret" not in completed.stdout


def test_repl_palette_entry_completion_and_recents() -> None:
    completed = run_repl()
    assert completed.returncode == 0, completed.stderr
    summary = summary_of(completed)
    assert summary["offline_disabled"]
    assert summary["palette_argument_entry"]
    assert summary["completion_async"]
    assert summary["completion_candidates"] == ["repl.echo"]
    assert summary["completion_applied"]
    assert summary["completion_calls"] == 1
    assert summary["adapter_registry"] == ["command-completion"]
    assert "repl.echo" in summary["recent_actions"]
    assert "approval.decided" in summary["audit_events"]


def test_repl_output_is_deterministic() -> None:
    first = run_repl()
    second = run_repl()
    assert first.returncode == 0 and second.returncode == 0
    assert first.stdout == second.stdout
