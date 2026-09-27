"""Headless acceptance test for the custom widget/plugin reference app.

Runs the documented command, asserts the observable ADR-0004 outcomes
(registration metadata, inert no-factory planning, DI disposal order,
persistence version matrix, round-trip identity, state-family frames), and
checks byte-identical reruns.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = Path(__file__).resolve().parent / "custom_widget_plugin.py"

FRAME_MARKERS = {
    "empty": "[empty]",
    "loading": "no sample yet",
    "fresh": "[fresh]",
    "stale": "[stale]",
    "error": "[error]",
    "degraded": "[degraded]",
    "too-small": "terminal too small",
}


def run_example() -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def summary_of(completed: subprocess.CompletedProcess[str]) -> dict[str, object]:
    return json.loads(
        completed.stdout[completed.stdout.index("--- summary ---") :]
            .removeprefix("--- summary ---")
    )


def test_custom_widget_contract_completes_headlessly() -> None:
    completed = run_example()
    assert completed.returncode == 0, completed.stderr
    summary = summary_of(completed)
    headless = summary["headless"]
    persistence = summary["persistence"]
    assert isinstance(headless, dict) and isinstance(persistence, dict)

    # Widget contract + registry metadata + inert planning (ADR-0004 §8).
    assert summary["widget"] == "example-thermometer"
    assert summary["state_version"] == 2
    assert headless["inert_plan_ok"] is True
    assert headless["factory_calls_during_planning"] == 0
    assert headless["factory_calls_total"] == 1

    # DI scopes: child-before-parent, exact reverse construction order.
    assert headless["di_disposal_order"] == ["paint-cache", "calibration"]

    # Persistence matrix (ADR-0004 §4/§5).
    assert persistence["v1_outcomes"] == [1, 0, 0]
    assert persistence["v1_migrated"] == {"reading": 17.5, "scale": "celsius"}
    assert persistence["v1_mounted_values"] == {"reading": 17.5}
    assert persistence["v3_newer_rejected"] is True
    assert persistence["capture_round_trip_identical"] is True

    # Deterministic rendering.
    assert headless["paint_twice_identical"] is True


def test_custom_widget_covers_the_state_families() -> None:
    completed = run_example()
    assert completed.returncode == 0, completed.stderr
    for frame, marker in FRAME_MARKERS.items():
        assert f"--- {frame} ---" in completed.stdout, f"missing {frame!r}"
        assert marker in completed.stdout, f"missing marker {marker!r} ({frame})"


def test_custom_widget_output_is_deterministic() -> None:
    first = run_example()
    second = run_example()
    assert first.returncode == second.returncode == 0
    assert first.stdout == second.stdout
    assert first.stderr == second.stderr
