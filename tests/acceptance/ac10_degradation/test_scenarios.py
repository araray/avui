"""Pytest driver for the AC-10 capability-degradation scenario pack (B07-S2).

Runs every registered scenario through the B06 F0 runner, writes each
canonical ``avui.acceptance-result/v1`` record into a bounded artifact
directory, and asserts the closed result contract: shape validity,
integrity, and the expected status per scenario.

AC-10-CLICOLOR-FORCE is expected to FAIL: AVUI-STY-004 requires
``CLICOLOR_FORCE`` to force color and the discovery layer does not
implement it. The driver asserts that the run fails with first-difference
evidence naming the unimplemented path, so the defect stays machine-
visible instead of silently green.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from framework.artifacts import BoundedArtifactDir
from framework.environment import capture_local_environment
from framework.result import (
    STATUS_FAIL,
    STATUS_PASS,
    validate_result,
    verify_result_integrity,
    write_result,
)
from framework.runner import run_scenario

from .degradation_corpus import B06_LADDER_PATH
from .scenarios import build_registry

MILESTONE = "M7"

# AC-10-CLICOLOR-FORCE fails today: CLICOLOR_FORCE is not implemented in the
# discovery layer (AVUI-STY-004 gap, tracked in the B07-S2 handoff).
EXPECTED_STATUS = {
    "AC-10-COLOR-LADDER": STATUS_PASS,
    "AC-10-PROFILE-SWEEP": STATUS_PASS,
    "AC-10-NONCOLOR-DISTINGUISHABILITY": STATUS_PASS,
    "AC-10-TERM-DUMB-RENDER-ONCE": STATUS_PASS,
    "AC-10-ENV-PROFILE-DISCOVERY": STATUS_PASS,
    "AC-10-CLICOLOR-FORCE": STATUS_FAIL,
}


def _commit() -> str | None:
    root = Path(__file__).resolve().parents[4]
    try:
        sha = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short=10", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return sha or None


@pytest.fixture(scope="module")
def registry() -> object:
    return build_registry()


@pytest.fixture(scope="module")
def environment(tmp_path_factory: pytest.TempPathFactory) -> dict:
    return capture_local_environment(
        hardware_class="local-acceptance-host",
        memory_mib=32768,
        terminal_profile="TP-HEADLESS-80x24",
        dependencies=[{"name": "avui", "version": "0.0.0"}],
    )


@pytest.mark.parametrize("scenario_id", sorted(EXPECTED_STATUS))
def test_scenario_result_record(
    registry: object,
    environment: dict,
    tmp_path: Path,
    scenario_id: str,
) -> None:
    artifacts = BoundedArtifactDir(
        tmp_path / "artifacts", max_files=64, max_bytes=4_000_000
    )
    record = run_scenario(
        registry,  # type: ignore[arg-type]
        scenario_id,
        environment=environment,
        current_milestone=MILESTONE,
        implementation="python",
        supported_capabilities=(
            "display-list-golden",
            "headless",
            "virtual-time",
        ),
        artifacts=artifacts,
        commit=_commit(),
    )
    write_result(record, tmp_path / f"{scenario_id}.result.json")
    assert validate_result(record) == []
    assert verify_result_integrity(record) is True
    assert record["status"] == EXPECTED_STATUS[scenario_id], _failure_summary(record)
    assert record["scenario"]["requirements"], "scenario cites no requirement IDs"
    if record["status"] == STATUS_FAIL:
        # A committed failing scenario must carry first-difference evidence.
        assert record["failure"] is not None
        assert record["first_difference"] is not None
        assert record["first_difference"]["path"]


def test_b06_ladder_is_reused() -> None:
    """The pack consumes the shared B06 degraded-profile corpus verbatim."""

    import json

    document = json.loads(B06_LADDER_PATH.read_text(encoding="utf-8"))
    rungs = [entry["profile"] for entry in document["colorLadder"]]
    assert rungs == [
        "truecolor",
        "256",
        "16",
        "8",
        "mono",
        "ascii",
        "dumb",
    ], "B06 ladder must keep the closed AC-10 sweep shape"
    environments = {
        entry["profile"]: entry.get("environment", {})
        for entry in document["colorLadder"]
    }
    assert "NO_COLOR" in environments["mono"]
    assert environments["ascii"].get("LC_ALL") == "C"
    assert environments["dumb"].get("TERM") == "dumb"


def test_no_scenario_left_quarantined(registry: object) -> None:
    quarantined = getattr(registry, "quarantined_ids", lambda: ())()
    assert quarantined == ()


def test_status_table_covers_registry(registry: object) -> None:
    scenario_ids = set(registry.scenario_ids())  # type: ignore[attr-defined]
    assert scenario_ids == set(EXPECTED_STATUS)


def _failure_summary(record: dict) -> str:
    failure = record.get("failure") or {}
    summary = f"{record.get('status')}: {failure.get('message', '')}"
    difference = record.get("first_difference")
    if difference:
        summary += f" at {difference.get('path')}"
    steps = [
        step for step in record.get("steps", []) if step.get("status") == "fail"
    ]
    if steps:
        summary += f" (failed steps: {[step['id'] for step in steps]})"
    return summary
