"""Run the AC-17 scenario pack through the B06 F0 runner (AVUI-TEST-029/032).

Each test executes one registered scenario with virtual time and a bounded
artifact directory, then asserts the closed result record: pass status,
valid canonical shape, intact integrity digest, exact requirement IDs, and
byte-stable canonical output across two runs of the same scenario.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from framework.artifacts import BoundedArtifactDir
from framework.result import (
    canonical_result_json,
    validate_result,
    verify_result_integrity,
)
from framework.runner import StepClock, run_scenario

from .scenarios import build_ac17_registry
from .support import (
    ARTIFACT_MAX_BYTES,
    EVIDENCE_COMMIT,
    EVIDENCE_MILESTONE,
    TERMINAL_PROFILE,
    acceptance_environment,
)

EXPECTED_REQUIREMENTS = {
    "AC-17-APP-RECORD-REPLAY": (
        "AVUI-SER-021",
        "AVUI-SER-022",
        "AVUI-SER-023",
        "AVUI-SER-029",
        "AVUI-TEST-029",
    ),
    "AC-17-REPLAY-MODES-TAMPER": ("AVUI-SER-023", "AVUI-SER-024"),
    "AC-17-PROTOCOL-RECORD-REPLAY": ("AVUI-SER-025", "AVUI-SER-026"),
    "AC-17-TIME-TRAVEL-SCRUB": ("AVUI-OBS-015", "AVUI-OBS-016"),
    "AC-17-AUDIT-CHAIN-ROTATION": (
        "AVUI-OBS-018",
        "AVUI-OBS-019",
        "AVUI-OBS-020",
    ),
    "AC-17-TAG-TELEMETRY-SERIES": ("AVUI-OBS-017", "AVUI-TAG-026"),
}

SCENARIO_IDS = tuple(EXPECTED_REQUIREMENTS)


def _run_once(scenario_id: str, root: Path) -> dict[str, Any]:
    artifacts = BoundedArtifactDir(
        root / scenario_id.lower(),
        max_files=64,
        max_bytes=ARTIFACT_MAX_BYTES,
    )
    return run_scenario(
        build_ac17_registry(),
        scenario_id,
        environment=acceptance_environment(),
        current_milestone=EVIDENCE_MILESTONE,
        supported_capabilities=("headless", "virtual-time", "recording"),
        clock=StepClock(),
        adapters={"clock": StepClock()},
        artifacts=artifacts,
        commit=EVIDENCE_COMMIT,
        result_path=root / f"{scenario_id.lower()}.result.json",
    )


@pytest.mark.parametrize("scenario_id", SCENARIO_IDS)
def test_ac17_scenario_passes_with_valid_record(
    scenario_id: str,
    tmp_path: Path,
) -> None:
    record = _run_once(scenario_id, tmp_path)

    assert record["status"] == "pass", json.dumps(record["failure"], indent=2)
    assert record["scenario"]["requirements"] == list(
        EXPECTED_REQUIREMENTS[scenario_id]
    )
    assert record["scenario"]["profile"] == TERMINAL_PROFILE
    assert record["scenario"]["family"] == "AC-OBS"
    assert all(step["status"] == "pass" for step in record["steps"])
    assert validate_result(record) == []
    assert verify_result_integrity(record)

    written = json.loads(
        (tmp_path / f"{scenario_id.lower()}.result.json").read_text(encoding="utf-8")
    )
    assert verify_result_integrity(written)


@pytest.mark.parametrize("scenario_id", SCENARIO_IDS)
def test_ac17_result_record_is_byte_stable(scenario_id: str, tmp_path: Path) -> None:
    first = _run_once(scenario_id, tmp_path / "first")
    second = _run_once(scenario_id, tmp_path / "second")
    assert canonical_result_json(first) == canonical_result_json(second)


def test_ac17_pack_registers_every_catalog_scenario() -> None:
    registry = build_ac17_registry()
    assert registry.scenario_ids() == tuple(sorted(SCENARIO_IDS))
