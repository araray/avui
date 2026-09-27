"""Headless acceptance test for the admin console reference application.

Runs the example exactly the way its documentation describes (as a script)
and asserts the observable scenario outcomes: typed form input, modal
confirmation, emergency binding routing, state-family frames, and byte
identical output across two runs (determinism, AVUI-TEST contract for
reference applications).
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = Path(__file__).resolve().parent / "admin_console.py"

FRAME_MARKERS = {
    "empty": "no settings loaded",
    "loading": "loading...",
    "error": "admin.port_range",
    "degraded-stale": "! degraded",
    "dialog": "Apply settings",
    "too-small": "terminal too small",
}


def run_console() -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_admin_console_scenario_completes_headlessly() -> None:
    completed = run_console()
    assert completed.returncode == 0, completed.stderr
    summary = json.loads(
        completed.stdout[completed.stdout.index("--- summary ---") :]
            .removeprefix("--- summary ---")
    )
    assert summary["application"] == "admin-console"
    assert summary["host_value"] == "db-primary.internal"
    assert summary["port_value"] == "8443"
    assert summary["verbosity"] == "normal"
    assert summary["dialog_applied"] is True
    assert summary["dialog_painted"] is True
    assert summary["dialog_was_modal"] is True
    assert summary["emergency_focused"] is True
    assert summary["emergency_unfocused"] is True
    assert summary["probe"] == "degraded"
    assert "admin.probe failed" in summary["command_journal"]
    assert "dialog apply" in summary["command_journal"]


def test_admin_console_covers_the_state_families() -> None:
    completed = run_console()
    assert completed.returncode == 0, completed.stderr
    for frame, marker in FRAME_MARKERS.items():
        assert frame in completed.stdout, f"missing frame {frame!r}"
        assert marker in completed.stdout, f"missing marker {marker!r} ({frame})"


def test_admin_console_output_is_deterministic() -> None:
    first = run_console()
    second = run_console()
    assert first.returncode == second.returncode == 0
    assert first.stdout == second.stdout
    assert first.stderr == second.stderr
