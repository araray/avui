"""Headless acceptance test for the tool-inspector reference application.

Runs the example exactly the way its documentation describes (as a script)
and asserts the observable scenario outcomes: the scripted tool stream
(succeeded/failed/cancelled/running calls), the sequence-gap diagnostics
row, redaction before display, the bounded detail pane, capability-gated
cancel and retry, bounded retention with drop accounting, the stale
running call, and byte-identical output across two runs (determinism).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "tool_inspector.py"
SECRET = "sk-xyz123456789"

FRAME_MARKERS = {
    "empty": "0 calls · dropped=0 gaps=0",
    "running": "call-probe",
    "failed-and-gap": "failed",
    "detail-failed": "Tool: deploy",
    "stream-loss": "interr",
    "stale": "STALE",
    "overflow": "dropped=",
    "too-small": "terminal too small",
}


def run_inspector() -> subprocess.CompletedProcess[str]:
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


def test_tool_inspector_scenario_completes_headlessly() -> None:
    completed = run_inspector()
    assert completed.returncode == 0, completed.stderr
    for frame, marker in FRAME_MARKERS.items():
        assert marker in completed.stdout, f"{frame} frame missing {marker!r}"


def test_tool_inspector_stream_lifecycle_and_redaction() -> None:
    completed = run_inspector()
    assert completed.returncode == 0, completed.stderr
    summary = summary_of(completed)
    before = summary["call_statuses_before_overflow"]
    assert before["call-probe"] == "succeeded"
    assert before["call-deploy"] == "failed"
    assert before["call-sweep"] == "cancelled"
    assert before["call-hang"] == "running"
    assert before["call-deploy-retry"] == "succeeded"
    assert summary["gap_counters"] == {
        "gaps": 1,
        "missing": 3,
        "late_dropped": 0,
    }
    assert summary["stream_loss_row"]
    assert summary["digest_redacted"]
    assert summary["arguments_redacted"]
    assert SECRET not in completed.stdout


def test_tool_inspector_actions_and_bounds() -> None:
    completed = run_inspector()
    assert completed.returncode == 0, completed.stderr
    summary = summary_of(completed)
    assert summary["detail_selected_failed"]
    assert summary["detail_open"]
    assert summary["cancel_capability_granted"]
    assert summary["cancel_denied_without_grant"] in {"failed", "disabled"}
    assert summary["stdout_truncated"]
    assert summary["stdout_dropped_bytes"] > 0
    assert summary["retry_completed"]
    assert summary["retry_trace"] == "trace-deploy-retry"
    assert summary["stale_marker"]
    assert summary["dropped_calls"] >= 2
    assert summary["retention_bounded"]
    assert summary["too_small"]



def test_tool_inspector_output_is_deterministic() -> None:
    first = run_inspector()
    second = run_inspector()
    assert first.returncode == 0 and second.returncode == 0
    assert first.stdout == second.stdout
