"""Run the AC-12 scenario pack through the B06 F0 runner (AVUI-TEST-029/032).

Each test executes one registered scenario with virtual time, a bounded
artifact directory, and — for the cancellation-chord scenario — the real B02
``avui.record/v1`` recorder, then asserts the closed result record: pass
status, valid canonical shape, intact integrity digest, exact requirement
IDs, a verified recording where one is captured, and byte-stable canonical
output across two runs of the same scenario.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from framework.adapters import verify_recording_file
from framework.artifacts import BoundedArtifactDir
from framework.result import (
    canonical_result_json,
    validate_result,
    verify_result_integrity,
)
from framework.runner import run_scenario

from .scenarios import build_ac12_registry
from .support import (
    ARTIFACT_MAX_BYTES,
    EVIDENCE_COMMIT,
    EVIDENCE_MILESTONE,
    TERMINAL_PROFILE,
    acceptance_environment,
)

EXPECTED_REQUIREMENTS = {
    "AC-12-DESTRUCTIVE-CONSENT": (
        "AVUI-AGT-009",
        "AVUI-AGT-012",
        "AVUI-CTL-022",
        "AVUI-CTL-023",
    ),
    "AC-12-REMEMBERED-REVOKE": (
        "AVUI-AGT-012",
        "AVUI-CTL-021",
        "AVUI-CTL-022",
    ),
    "AC-12-AUDIT-TRANSCRIPT": ("AVUI-CTL-023", "AVUI-AGT-009"),
    "AC-12-CANCELLATION-CHORD": (
        "AVUI-AGT-016",
        "AVUI-AGT-009",
        "AVUI-TEST-029",
    ),
}

SCENARIO_IDS = tuple(EXPECTED_REQUIREMENTS)
RECORDING_SCENARIOS = frozenset({"AC-12-CANCELLATION-CHORD"})


def _make_recorder(scenario_id: str) -> Any:
    from framework.adapters import start_recording

    return start_recording(
        application_id="agentops-ac12",
        application_version="1",
        configuration={
            "schema": "avui.app/v1",
            "scenario": scenario_id,
        },
    )


def _run_once(scenario_id: str, root: Path) -> dict[str, Any]:
    recorder = _make_recorder(scenario_id) if scenario_id in RECORDING_SCENARIOS else None
    artifacts = BoundedArtifactDir(
        root / scenario_id.lower(),
        max_files=64,
        max_bytes=ARTIFACT_MAX_BYTES,
    )
    return run_scenario(
        build_ac12_registry(),
        scenario_id,
        environment=acceptance_environment(),
        current_milestone=EVIDENCE_MILESTONE,
        supported_capabilities=("headless", "virtual-time", "recording"),
        recorder=recorder,
        adapters=None if recorder is None else {"recorder": recorder},
        artifacts=artifacts,
        commit=EVIDENCE_COMMIT,
        result_path=root / f"{scenario_id.lower()}.result.json",
    )


@pytest.mark.parametrize("scenario_id", SCENARIO_IDS)
def test_ac12_scenario_passes_with_valid_record(
    scenario_id: str,
    tmp_path: Path,
) -> None:
    record = _run_once(scenario_id, tmp_path)

    assert record["status"] == "pass", json.dumps(record["failure"], indent=2)
    assert record["scenario"]["requirements"] == list(
        EXPECTED_REQUIREMENTS[scenario_id]
    )
    assert record["scenario"]["profile"] == TERMINAL_PROFILE
    assert record["scenario"]["family"] == "AC-AGENT"
    assert all(step["status"] == "pass" for step in record["steps"])
    assert validate_result(record) == []
    assert verify_result_integrity(record)

    written = json.loads(
        (tmp_path / f"{scenario_id.lower()}.result.json").read_text(encoding="utf-8")
    )
    assert verify_result_integrity(written)

    if scenario_id in RECORDING_SCENARIOS:
        recording = record["recording"]
        assert recording is not None and recording["verified"]
        assert recording["schema"] == "avui.record/v1"
        assert recording["frames"] >= 2
        artifact = tmp_path / scenario_id.lower() / str(recording["artifact"])
        evidence = verify_recording_file(artifact)
        assert evidence["verified"], evidence["reason"]


@pytest.mark.parametrize("scenario_id", SCENARIO_IDS)
def test_ac12_result_record_is_byte_stable(scenario_id: str, tmp_path: Path) -> None:
    first = _run_once(scenario_id, tmp_path / "first")
    second = _run_once(scenario_id, tmp_path / "second")
    assert canonical_result_json(first) == canonical_result_json(second)


def test_ac12_pack_registers_every_catalog_scenario() -> None:
    registry = build_ac12_registry()
    assert registry.scenario_ids() == tuple(sorted(SCENARIO_IDS))
