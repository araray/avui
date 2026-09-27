"""Pytest entry point for the AC-11 acceptance scenario pack.

``AC-11-SMOKE`` runs the developer soak fixture (~30 s) for fast regression.
``AC-11-FIREHOSE`` runs the real normative evidence: the full 500 MiB
firehose over the ten-minute soak window plus shutdown-under-stream, which
takes roughly twelve minutes wall clock — that duration is the scenario, not
overhead, and is recorded in the result document.
"""

from __future__ import annotations

from typing import Any

from pathlib import Path

from framework.artifacts import BoundedArtifactDir
from framework.result import (
    STATUS_PASS,
    validate_result,
    verify_result_integrity,
)

from ac11_flood import CHECK_MATRIX, run_ac11_scenario

ARTIFACT_BUDGET_BYTES = 8 * 1024 * 1024


def _artifacts(root: Path) -> BoundedArtifactDir:
    return BoundedArtifactDir(
        root, max_files=64, max_bytes=ARTIFACT_BUDGET_BYTES
    )


def _assert_valid_passing_record(
    record: dict[str, Any], step_count: int
) -> None:
    assert record["status"] == STATUS_PASS, record["failure"]
    assert validate_result(record) == []
    assert verify_result_integrity(record) is True
    assert [step["status"] for step in record["steps"]] == ["pass"] * step_count
    names = {entry["name"] for entry in record["artifacts"]}
    assert "soak-result.json" in names
    assert record["scenario"]["requirements"] == [
        "AVUI-DAT-025",
        "AVUI-DAT-027",
        "AVUI-DAT-028",
        "AVUI-RUN-039",
        "AVUI-TEST-007",
        "AVUI-TEST-029",
        "AVUI-TEST-032",
    ]


def test_ac11_smoke_scenario_passes_with_valid_record(tmp_path: Path) -> None:
    record = run_ac11_scenario(
        "AC-11-SMOKE", artifacts=_artifacts(tmp_path / "smoke")
    )
    _assert_valid_passing_record(record, 4)
    check_ids = {
        assertion["id"]
        for step in record["steps"]
        for assertion in step["assertions"]
    }
    assert {assertion_id for assertion_id, _ in CHECK_MATRIX} <= check_ids


def test_ac11_firehose_scenario_passes_with_valid_record(
    tmp_path: Path,
) -> None:
    record = run_ac11_scenario(
        "AC-11-FIREHOSE",
        artifacts=_artifacts(tmp_path / "firehose"),
    )
    _assert_valid_passing_record(record, 4)
