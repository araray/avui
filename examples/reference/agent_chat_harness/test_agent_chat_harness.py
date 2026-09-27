"""Headless acceptance test for the agent chat-harness reference application.

Runs the example exactly the way its documentation describes (as a script)
and asserts the observable scenario outcomes: streamed transcript with
coalesced batches and a sequence-gap marker, cancellation chord policy
(interrupt, idle hint, force-quit confirmation), bounded composer edits
and paste sanitization, session snapshot round trip with opt-in content,
and byte-identical output across two runs (determinism).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = Path(__file__).resolve().parent / "agent_chat_harness.py"

FRAME_MARKERS = {
    "empty": "0 blocks",
    "streaming": "[STREAMING]",
    "complete": "billing worker which is idle",
    "gap-failed": "messages lost here (sequence 4..9)",
    "cancelled": "[CANCELLED]",
    "pasted": "paste redtext",
    "force-quit": "FORCE-QUIT?",
    "resumed-no-content": "[content unavailable]",
    "stale": "STALE (idle",
    "too-small": "terminal too small",
}


def run_harness() -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_chat_harness_scenario_completes_headlessly() -> None:
    completed = run_harness()
    assert completed.returncode == 0, completed.stderr
    for frame, marker in FRAME_MARKERS.items():
        assert marker in completed.stdout, f"{frame} frame missing {marker!r}"


def summary_of(completed: subprocess.CompletedProcess[str]) -> dict:
    marker = "--- summary ---\n"
    assert marker in completed.stdout
    return json.loads(completed.stdout[completed.stdout.index(marker) + len(marker) :])


def test_chat_harness_summary_reports_stream_and_cancellation() -> None:
    completed = run_harness()
    assert completed.returncode == 0, completed.stderr
    summary = summary_of(completed)
    assert summary["turn1_chunks"] == 7
    assert summary["streaming_batches"] == 2
    assert summary["sequence_gaps"] == 1
    assert summary["missing_sequences"] == 6
    assert summary["gap_markers"] == [4]
    assert summary["cancelled_blocks"] and summary["cancelled_kept_content"]
    assert summary["paste_sanitized"] == "paste redtext\nsecond line"
    assert summary["oversize_rejected"]
    assert summary["secret_history_filtered"]
    assert summary["restored_history"] == ["Summarize the deployment."]
    assert summary["content_roundtrip"]
    assert summary["persist_opt_in_audited"]
    assert summary["collapsed_tool_block"]
    assert summary["too_small"]


def test_chat_harness_output_is_deterministic() -> None:
    first = run_harness()
    second = run_harness()
    assert first.returncode == 0 and second.returncode == 0
    assert first.stdout == second.stdout
