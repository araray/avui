"""Headless acceptance test for the diff-review reference application.

Runs the example exactly the way its documentation describes (as a script)
and asserts the observable scenario outcomes: inline and side-by-side
projections with intra-line changed spans, synchronized scrolling,
hunk-index navigation with end clamping, the keyboard path, apply/reject
routed through the approval overlay with the same diff as its preview,
the empty and truncated/oversize refusals, the export round trip, and
byte-identical output across two runs (determinism).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "diff_review.py"

FRAME_MARKERS = {
    "empty": "no diff loaded",
    "inline": "@@ -10,7 +10,7 @@",
    "side-by-side": "hunk 1/3",
    "approval-pending": "Approval required · high risk",
    "empty-diff": "(empty)",
    "oversize": "TRUNCATED",
    "too-small": "terminal too small",
}


def run_review() -> subprocess.CompletedProcess[str]:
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


def test_diff_review_scenario_completes_headlessly() -> None:
    completed = run_review()
    assert completed.returncode == 0, completed.stderr
    for frame, marker in FRAME_MARKERS.items():
        assert marker in completed.stdout, f"{frame} frame missing {marker!r}"


def test_diff_review_projections_and_navigation() -> None:
    completed = run_review()
    assert completed.returncode == 0, completed.stderr
    summary = summary_of(completed)
    assert summary["hunk_count"] == 3
    assert summary["changed_span_count"] >= 2
    assert summary["side_mode"]
    assert summary["side_removed_visible"]
    assert summary["side_added_visible"]
    assert summary["scroll_synchronized"]
    assert summary["scroll_command"]
    assert summary["nav_second"]
    assert summary["nav_third"]
    assert summary["nav_clamped_at_end"]
    assert summary["nav_back"]
    assert summary["keyboard_next"]
    assert summary["keyboard_mode"]


def test_diff_review_decisions_states_and_round_trip() -> None:
    completed = run_review()
    assert completed.returncode == 0, completed.stderr
    summary = summary_of(completed)
    assert summary["apply_routed"]
    assert summary["approval_presented_same_diff"]
    assert summary["applied_verdict"] == "allow"
    assert summary["reject_routed"]
    assert summary["rejected_verdict"] == "deny"
    assert summary["empty_state"] == "empty"
    assert summary["empty_apply_refused"]
    assert summary["oversize_dropped_hunks"] == 2
    assert summary["oversize_truncated"]
    assert summary["oversize_apply_refused"]
    assert summary["export_round_trip_hunks"] == 4
    assert summary["too_small"]


def test_diff_review_output_is_deterministic() -> None:
    first = run_review()
    second = run_review()
    assert first.returncode == 0 and second.returncode == 0
    assert first.stdout == second.stdout
