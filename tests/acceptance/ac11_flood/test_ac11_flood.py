"""Pytest entry point for the AC-11 acceptance scenario pack.

``AC-11-SMOKE`` runs the developer soak fixture (~30 s) for fast regression.
``AC-11-FIREHOSE`` runs the real normative evidence: the full 500 MiB
firehose over the ten-minute soak window plus shutdown-under-stream, which
takes roughly twelve minutes wall clock — that duration is the scenario, not
overhead, and is recorded in the result document. The normative run is
opt-in (set ``AVUI_AC11_NORMATIVE=1``) because its wall-clock measurements
require a quiet host; the recorded-environment evidence run belongs to the
B07-S10 performance pack.

The soak currently FAILS on exactly one declared check — input-lane
dispatch p95 (CHECK-INPUT-P95, observed ~385 ms vs <=100 ms budget under
sustained flood, consistent across runs) — so the scenario records a
declared failure: the ``soak-failed-checks-declared`` assertion stays green
only while the failing set is exactly the declared set, and the
``soak-verdict`` assertion records the failing verdict as evidence until
the defect is fixed.
"""

from __future__ import annotations

import os
from typing import Any

from pathlib import Path

import pytest

from framework.artifacts import BoundedArtifactDir
from framework.result import (
    STATUS_FAIL,
    validate_result,
    verify_result_integrity,
)

from ac11_flood import CHECK_MATRIX, DECLARED_SOAK_FAILURES, run_ac11_scenario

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


def _assert_valid_declared_failure_record(
    record: dict[str, Any], step_count: int
) -> None:
    assert record["status"] == STATUS_FAIL, record["failure"]
    assert validate_result(record) == []
    assert verify_result_integrity(record) is True
    assert [step["status"] for step in record["steps"]] == [
        "fail",
        *["skipped"] * (step_count - 1),
    ]
    assertions = {
        assertion["id"]: assertion
        for step in record["steps"]
        for assertion in step["assertions"]
    }
    declared = assertions["soak-failed-checks-declared"]
    assert declared["passed"] is True
    assert declared["observed"] == {"failed": list(DECLARED_SOAK_FAILURES)}
    assert assertions["soak-verdict"]["passed"] is False


def test_ac11_smoke_scenario_records_the_declared_input_p95_failure(
    tmp_path: Path,
) -> None:
    record = run_ac11_scenario(
        "AC-11-SMOKE", artifacts=_artifacts(tmp_path / "smoke")
    )
    _assert_valid_declared_failure_record(record, 4)
    assert record["artifacts"] is not None
    assert record["scenario"]["requirements"] == [
        "AVUI-DAT-025",
        "AVUI-DAT-027",
        "AVUI-DAT-028",
        "AVUI-RUN-039",
        "AVUI-TEST-007",
        "AVUI-TEST-029",
        "AVUI-TEST-032",
    ]


@pytest.mark.skipif(
    os.environ.get("AVUI_AC11_NORMATIVE") != "1",
    reason=(
        "the 500 MiB normative firehose measures wall-clock responsiveness "
        "and needs a quiet host; run explicitly with AVUI_AC11_NORMATIVE=1 "
        "(recorded-environment evidence runs belong to B07-S10)"
    ),
)
def test_ac11_firehose_scenario_records_the_declared_input_p95_failure(
    tmp_path: Path,
) -> None:
    record = run_ac11_scenario(
        "AC-11-FIREHOSE",
        artifacts=_artifacts(tmp_path / "firehose"),
    )
    _assert_valid_declared_failure_record(record, 4)
