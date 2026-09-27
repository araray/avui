"""AC-03 scenario pack runner (B06 F0 framework, canonical result records).

Runs both AC-LAYOUT scenarios through ``framework.runner.run_scenario``,
writes one canonical ``avui.acceptance-result/v1`` JSON record per
scenario, and asserts the closed shape, integrity digest, and passing
status (AVUI-TEST-032).

Usage: pytest tests/acceptance/ac03_resize -q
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

from ac03_resize.scenarios import build_registry

PACK = Path(__file__).parent
PROFILES = {
    "AC-03-RESIZE-STORM-PTY": ("TP-PTY-ANSI-VT-40x12", "xterm-256color"),
    "AC-03-TOO-SMALL-RECOVERY": ("TP-HEADLESS-80x24", None),
}


def _environment(profile: str, term: str | None) -> dict:
    memory_mib = (
        os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") // (1024 * 1024)
    )
    return capture_local_environment(
        hardware_class="local-dev",
        memory_mib=max(1, int(memory_mib)),
        terminal_profile=profile,
        terminal_term=term,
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
def test_ac03_scenario_passes(scenario_id: str, tmp_path: Path) -> None:
    registry = build_registry()
    profile, term = PROFILES[scenario_id]
    result_path = tmp_path / "results" / f"{scenario_id}.result.json"
    result_path.parent.mkdir(parents=True)
    artifacts = BoundedArtifactDir(tmp_path / "artifacts" / scenario_id)
    recorder = start_recording(application_id=scenario_id.lower())
    record = run_scenario(
        registry,
        scenario_id,
        environment=_environment(profile, term),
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
    assert record["artifacts"]
    if scenario_id == "AC-03-TOO-SMALL-RECOVERY":
        assert record["recording"]["frames"] > 0


def test_ac03_failure_records_stay_well_formed(tmp_path: Path) -> None:
    """A failing assertion still emits a closed record with a first difference."""

    from framework.registry import ScenarioDefinition, Step

    registry = build_registry()
    registry.register(
        ScenarioDefinition(
            id="AC-03-NEGATIVE-CONTROL",
            title="Failing control proving the pack reports failures honestly",
            family="AC-LAYOUT",
            requirements=("AVUI-TEST-032",),
            profile="TP-HEADLESS-80x24",
            implementation="python",
            steps=(
                Step(
                    id="observe",
                    run=lambda context: context.assert_equal(
                        "ac03.negative.coalesced", 1, 2
                    ),
                ),
            ),
        )
    )
    record = run_scenario(
        registry,
        "AC-03-NEGATIVE-CONTROL",
        environment=_environment("TP-HEADLESS-80x24", None),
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
