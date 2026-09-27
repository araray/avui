"""AC-05 scenario pack runner (B06 F0 framework, canonical result records).

Runs every AC-INPUT scenario through ``framework.runner.run_scenario``,
writes one canonical ``avui.acceptance-result/v1`` JSON record per scenario,
and asserts the closed shape, integrity digest, and passing status so a
regression can never silently pass (AVUI-TEST-032).

Usage: pytest tests/acceptance/ac05_focus_input -q
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from framework.adapters import start_recording
from framework.artifacts import BoundedArtifactDir
from framework.environment import capture_local_environment
from framework.result import (
    STATUS_FAIL,
    STATUS_PASS,
    validate_result,
    verify_result_integrity,
)
from framework.runner import run_scenario

from ac05_focus_input.scenarios import HEADLESS_PROFILE, build_registry

PACK = Path(__file__).parent


def _environment() -> dict:
    memory_mib = (
        os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") // (1024 * 1024)
    )
    return capture_local_environment(
        hardware_class="local-dev",
        memory_mib=max(1, int(memory_mib)),
        terminal_profile=HEADLESS_PROFILE,
        terminal_term=None,
    )


def _commit() -> str:
    root = PACK.parents[2]
    probed = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--short=10", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    )
    return probed.stdout.strip()


@pytest.mark.parametrize("scenario_id", build_registry().scenario_ids())
def test_ac05_scenario_passes(scenario_id: str, tmp_path: Path) -> None:
    registry = build_registry()
    result_path = tmp_path / "results" / f"{scenario_id}.result.json"
    result_path.parent.mkdir(parents=True)
    artifacts = BoundedArtifactDir(tmp_path / "artifacts" / scenario_id)
    recorder = start_recording(application_id=scenario_id.lower())
    record = run_scenario(
        registry,
        scenario_id,
        environment=_environment(),
        current_milestone="M7",
        implementation="python",
        supported_capabilities=("headless", "virtual-time"),
        adapters={"recorder": recorder},
        artifacts=artifacts,
        recorder=recorder,
        commit=_commit(),
        result_path=str(result_path),
    )
    assert record["status"] == STATUS_PASS, json.dumps(record, indent=2, sort_keys=True)
    assert validate_result(record) == []
    assert verify_result_integrity(record)
    written = json.loads(result_path.read_text(encoding="utf-8"))
    assert written == record
    # The B02 recording envelope finalized and verified (AVUI-TEST-029).
    assert record["recording"]["verified"] is True
    assert record["recording"]["artifact"] is not None
    # Every scenario dispatches recorded input through the VT parser.
    assert record["recording"]["frames"] > 0


def test_ac05_covers_the_focus_input_catalog() -> None:
    """The pack realizes the AC-05 catalog row across its four scenarios."""

    registry = build_registry()
    ids = set(registry.scenario_ids())
    expected = {
        "AC-05-FOCUS-UNIQUENESS-TRAVERSAL",
        "AC-05-RELOCATION-DETERMINISTIC",
        "AC-05-MODAL-TRAP-FSM",
        "AC-05-ACTIVATION-EMERGENCY-CONVERGENCE",
    }
    assert expected == ids
    covered: set[str] = set()
    for scenario_id in registry.scenario_ids():
        covered.update(registry.get(scenario_id).requirements)
    assert {
        "AVUI-FOC-001",
        "AVUI-FOC-004",
        "AVUI-FOC-005",
        "AVUI-EVT-009",
        "AVUI-EVT-012",
    } <= covered


def test_ac05_failure_records_stay_well_formed(tmp_path: Path) -> None:
    """A failing assertion still emits a closed record with a first difference."""

    from framework.registry import ScenarioDefinition, Step

    registry = build_registry()
    registry.register(
        ScenarioDefinition(
            id="AC-05-NEGATIVE-CONTROL",
            title="Failing control proving the pack reports failures honestly",
            family="AC-INPUT",
            requirements=("AVUI-TEST-032",),
            profile=HEADLESS_PROFILE,
            implementation="python",
            steps=(
                Step(
                    id="observe",
                    run=lambda context: context.assert_equal(
                        "ac05.negative.single-target", "search", None
                    ),
                ),
            ),
        )
    )
    record = run_scenario(
        registry,
        "AC-05-NEGATIVE-CONTROL",
        environment=_environment(),
        current_milestone="M7",
        implementation="python",
        commit=_commit(),
        result_path=str(tmp_path / "negative.result.json"),
    )
    assert record["status"] == STATUS_FAIL
    assert record["failure"]["kind"] == "assertion"
    assert record["first_difference"]["path"] == "$"
    assert validate_result(record) == []
    assert verify_result_integrity(record)


def test_ac05_no_framework_gap() -> None:
    """The pack never mutates shared framework state."""

    first = build_registry().scenario_ids()
    second = build_registry().scenario_ids()
    assert first == second
