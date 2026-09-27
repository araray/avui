"""Pytest entry point for the AC-04 acceptance scenario pack.

Each test runs one registered scenario through the real F0 runner (with the
fixture's virtual clock injected), then re-validates the emitted record
against the closed result schema, its integrity digest, and byte-stable
determinism across two runs.
"""

from __future__ import annotations

from typing import Any

from pathlib import Path

from framework.result import (
    STATUS_PASS,
    canonical_result_json,
    validate_result,
    verify_result_integrity,
    write_result,
)

from ac04_providers import run_ac04_scenario


def _run(scenario_id: str) -> dict[str, Any]:
    record = run_ac04_scenario(scenario_id)
    assert record["status"] == STATUS_PASS, record["failure"]
    return record


def test_ac04_fsm_scenario_passes_with_valid_record() -> None:
    record = _run("AC-04-FSM")
    assert validate_result(record) == []
    assert verify_result_integrity(record) is True
    assert [step["status"] for step in record["steps"]] == ["pass"] * 4
    assert record["scenario"]["requirements"] == [
        "AVUI-DAT-002",
        "AVUI-DAT-006",
        "AVUI-DAT-007",
        "AVUI-DAT-008",
        "AVUI-DAT-011",
        "AVUI-TEST-029",
        "AVUI-TEST-032",
    ]


def test_ac04_freshness_scenario_passes_with_valid_record() -> None:
    record = _run("AC-04-FRESHNESS")
    assert validate_result(record) == []
    assert verify_result_integrity(record) is True
    assert [step["status"] for step in record["steps"]] == ["pass"] * 5


def test_ac04_records_are_deterministic() -> None:
    assert canonical_result_json(_run("AC-04-FSM")) == canonical_result_json(
        _run("AC-04-FSM")
    )
    assert canonical_result_json(_run("AC-04-FRESHNESS")) == canonical_result_json(
        _run("AC-04-FRESHNESS")
    )


def test_ac04_pack_writes_evidence_records(tmp_path: Path) -> None:
    for scenario_id in ("AC-04-FSM", "AC-04-FRESHNESS"):
        record = _run(scenario_id)
        target = tmp_path / f"{scenario_id.lower()}.result.json"
        write_result(record, target)
        assert target.read_bytes().endswith(b"\n")
        assert verify_result_integrity(record)
