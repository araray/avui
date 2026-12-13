"""Run the AC-23 scenario pack through the B06 F0 runner (AVUI-TEST-029/032).

The test executes the registered mention-fallback scenario and asserts the
closed result record: pass status, valid canonical shape, intact integrity
digest, exact requirement IDs, and byte-stable canonical output across
two runs of the same scenario.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from framework.environment import capture_local_environment
from framework.result import (
    STATUS_PASS,
    canonical_result_json,
    validate_result,
    verify_result_integrity,
)
from framework.runner import run_scenario

from .scenarios import (
    FAMILY,
    REQUIREMENTS,
    SCENARIO_ID,
    TERMINAL_PROFILE,
    build_registry,
)

# The batch base commit this pack was authored against; cited as the
# evidence commit of every result record (AVUI-TEST-032).
EVIDENCE_COMMIT = "215387d"
EVIDENCE_MILESTONE = "M8"


def acceptance_environment() -> dict[str, Any]:
    return capture_local_environment(
        hardware_class="local-acceptance-host",
        memory_mib=32_768,
        terminal_profile=TERMINAL_PROFILE,
        limits={
            "artifact_max_bytes": 4_194_304,
            "artifact_max_files": 64,
            "step_timeout_ms": 30_000,
        },
    )


def _run_once(root: Path) -> dict[str, Any]:
    root.mkdir(parents=True, exist_ok=True)
    return run_scenario(
        build_registry(),
        SCENARIO_ID,
        environment=acceptance_environment(),
        current_milestone=EVIDENCE_MILESTONE,
        supported_capabilities=("headless", "virtual-time"),
        commit=EVIDENCE_COMMIT,
        result_path=root / f"{SCENARIO_ID.lower()}.result.json",
    )


def test_ac23_pack_registers_exactly_the_mention_guard_scenario() -> None:
    registry = build_registry()
    assert registry.scenario_ids() == (SCENARIO_ID,)


def test_ac23_mention_fallback_passes_with_valid_record(tmp_path: Path) -> None:
    record = _run_once(tmp_path)

    assert record["status"] == STATUS_PASS, json.dumps(record["failure"], indent=2)
    assert record["scenario"]["requirements"] == list(REQUIREMENTS)
    assert record["scenario"]["profile"] == TERMINAL_PROFILE
    assert record["scenario"]["family"] == FAMILY
    assert all(step["status"] == "pass" for step in record["steps"])
    assert validate_result(record) == []
    assert verify_result_integrity(record) is True

    written = json.loads(
        (tmp_path / f"{SCENARIO_ID.lower()}.result.json").read_text(
            encoding="utf-8"
        )
    )
    assert verify_result_integrity(written) is True


def test_ac23_result_record_is_byte_stable(tmp_path: Path) -> None:
    first = _run_once(tmp_path / "first")
    second = _run_once(tmp_path / "second")
    assert canonical_result_json(first) == canonical_result_json(second)
