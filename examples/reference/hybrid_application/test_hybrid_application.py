"""Headless acceptance test for the hybrid application reference app.

Runs the documented command and asserts the observable hybrid contract:
controlled plugin discovery (inert catalog, allowlisted bootstrap), the
declarative shell rendering code-registered components through the plugin
factory, the scripted provider state families, the live snapshot
capture/restore control operations, the typed validation error with source
location, and byte-identical reruns.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

SCRIPT = Path(__file__).resolve().parent / "hybrid_application.py"

FRAME_MARKERS = {
    "empty": "[lamp ]",
    "loading": "probing timeline source",
    "fresh": "sample 3 ready",
    "stale": "\u2205 sample 3 older than the deadline",
    "restored": "[lamp sample 3 ready]",
    "too-small": "terminal too small",
}


def run_example() -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def summary_of(completed: subprocess.CompletedProcess[str]) -> dict[str, object]:
    return json.loads(
        completed.stdout[completed.stdout.index("--- summary ---") :]
            .removeprefix("--- summary ---")
    )


def test_hybrid_application_scenario_completes_headlessly() -> None:
    completed = run_example()
    assert completed.returncode == 0, completed.stderr
    summary = summary_of(completed)
    discovery = summary["discovery"]
    session = summary["session"]
    assert isinstance(discovery, dict) and isinstance(session, dict)

    # Controlled discovery: inert catalog lists the entry without loading;
    # the allowlisted bootstrap loads exactly the declared plugin.
    assert [entry["name"] for entry in discovery["catalog_entries"]] == [
        "widget:com.example.hybrid-lamp"
    ]
    assert discovery["catalog_diagnostics"] == []
    assert discovery["loaded_plugins"] == [
        {
            "plugin": "com.example.hybrid",
            "entries": ["widget:com.example.hybrid-lamp"],
        }
    ]
    assert discovery["bootstrap_diagnostics"] == []

    # AC-CONFIG error state: typed code plus source location.
    assert summary["error_state"].startswith("AVC-REGISTRY-TYPE at broken.yaml")

    # Provider state families through the scripted timeline.
    assert session["provider_states"] == [
        "READY",
        "READY",
        "READY",
        "DEGRADED",
    ]

    # AC-PERSIST: live capture/restore through the control plane.
    assert session["snapshot_captured"] is True
    assert session["snapshot_restored"] is True
    assert session["captured_lamp"] == "sample 3 ready"
    assert session["lamp_after_restore"] == "sample 3 ready"
    assert session["persistence"]["declaration_count"] == 1


def test_hybrid_application_covers_the_state_families() -> None:
    completed = run_example()
    assert completed.returncode == 0, completed.stderr
    for frame, marker in FRAME_MARKERS.items():
        assert f"--- {frame} ---" in completed.stdout, f"missing {frame!r}"
        assert marker in completed.stdout, f"missing marker {marker!r} ({frame})"


def test_hybrid_application_output_is_deterministic() -> None:
    first = run_example()
    second = run_example()
    assert first.returncode == second.returncode == 0
    assert first.stdout == second.stdout
    assert first.stderr == second.stderr
