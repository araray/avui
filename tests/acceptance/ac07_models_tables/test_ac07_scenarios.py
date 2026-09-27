"""Pytest entry point for the AC-07 acceptance scenario pack.

Every scenario runs through the real F0 runner; the export scenario receives
a bounded artifact directory because its evidence is the exported file
itself. Records are re-validated against the closed result schema and their
integrity digests.
"""

from __future__ import annotations

from typing import Any

from pathlib import Path

import pytest
from framework.artifacts import BoundedArtifactDir
from framework.result import (
    STATUS_PASS,
    canonical_result_json,
    validate_result,
    verify_result_integrity,
)

from ac07_models_tables import run_ac07_scenario

SCENARIOS = ("AC-07-SELECTION", "AC-07-EVICTION", "AC-07-EXPORT")


def _run(
    scenario_id: str, artifacts: BoundedArtifactDir | None = None
) -> dict[str, Any]:
    record = run_ac07_scenario(scenario_id, artifacts=artifacts)
    assert record["status"] == STATUS_PASS, record["failure"]
    return record


def test_ac07_selection_scenario_passes_with_valid_record() -> None:
    record = _run("AC-07-SELECTION")
    assert validate_result(record) == []
    assert verify_result_integrity(record) is True
    assert [step["status"] for step in record["steps"]] == ["pass"] * 4
    assert record["scenario"]["requirements"] == [
        "AVUI-DAT-024",
        "AVUI-DAT-030",
        "AVUI-DAT-031",
        "AVUI-TEST-029",
        "AVUI-TEST-032",
    ]


def test_ac07_eviction_scenario_passes_with_valid_record() -> None:
    record = _run("AC-07-EVICTION")
    assert validate_result(record) == []
    assert verify_result_integrity(record) is True
    assert [step["status"] for step in record["steps"]] == ["pass"] * 3


def test_ac07_export_scenario_passes_with_valid_record(
    tmp_path: Path,
) -> None:
    artifacts = BoundedArtifactDir(
        tmp_path / "artifacts", max_files=16, max_bytes=1_048_576
    )
    record = _run("AC-07-EXPORT", artifacts=artifacts)
    assert validate_result(record) == []
    assert verify_result_integrity(record) is True
    assert [step["status"] for step in record["steps"]] == ["pass"] * 3
    names = {entry["name"] for entry in record["artifacts"]}
    assert {"export-what-i-see.json", "export-all.json"} <= names


@pytest.mark.parametrize("scenario_id", SCENARIOS)
def test_ac07_records_are_deterministic(scenario_id: str, tmp_path: Path) -> None:
    first = canonical_result_json(
        _run(scenario_id, BoundedArtifactDir(tmp_path / "a"))
    )
    second = canonical_result_json(
        _run(scenario_id, BoundedArtifactDir(tmp_path / "b"))
    )
    assert first == second
