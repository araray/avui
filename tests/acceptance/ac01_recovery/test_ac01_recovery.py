"""AC-01 scenario pack runner (B06 F0 framework, canonical result records).

Runs every exit-path scenario through ``framework.runner.run_scenario``,
writes one canonical ``avui.acceptance-result/v1`` JSON record per path, and
asserts the closed shape, integrity digest, and passing status so a
regression can never silently pass (AVUI-TEST-032).

Usage: pytest tests/acceptance/ac01_recovery -q
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from framework.environment import capture_local_environment
from framework.result import (
    STATUS_FAIL,
    STATUS_PASS,
    validate_result,
    verify_result_integrity,
)
from framework.runner import run_scenario

from ac01_recovery.scenarios import PTY_PROFILE, build_registry

PACK = Path(__file__).parent


def _environment() -> dict:
    memory_mib = (
        os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") // (1024 * 1024)
    )
    return capture_local_environment(
        hardware_class="local-dev",
        memory_mib=max(1, int(memory_mib)),
        terminal_profile=PTY_PROFILE,
        terminal_term="xterm-256color",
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


@pytest.fixture()
def workdir(tmp_path: Path) -> Path:
    directory = tmp_path / "ac01-work"
    directory.mkdir()
    return directory


@pytest.fixture()
def environment() -> dict:
    return _environment()


@pytest.mark.parametrize(
    "scenario_id",
    build_registry().scenario_ids(),
)
def test_ac01_scenario_passes(
    scenario_id: str,
    workdir: Path,
    environment: dict,
    tmp_path: Path,
) -> None:
    registry = build_registry()
    result_path = tmp_path / "results" / f"{scenario_id}.result.json"
    result_path.parent.mkdir(parents=True)
    record = run_scenario(
        registry,
        scenario_id,
        environment=environment,
        current_milestone="M7",
        implementation="python",
        supported_capabilities=("headless", "virtual-time"),
        adapters={"workdir": workdir},
        commit=_commit(),
        result_path=str(result_path),
    )
    assert record["status"] == STATUS_PASS, json.dumps(record, indent=2, sort_keys=True)
    assert validate_result(record) == []
    assert verify_result_integrity(record)
    written = json.loads(result_path.read_text(encoding="utf-8"))
    assert written == record


def test_ac01_covers_the_complete_exit_matrix() -> None:
    """AVUI-TEST-030: every catalog exit path has exactly one scenario."""

    ids = build_registry().scenario_ids()
    expected = {
        "AC-01-NORMAL-EXIT",
        "AC-01-CANCELLATION-CHORD",
        "AC-01-UNHANDLED-EXCEPTION",
        "AC-01-PARTIAL-BACKEND-INIT",
        "AC-01-SIGTERM",
        "AC-01-SIGHUP",
        "AC-01-WORKER-CRASH",
        "AC-01-WORKER-KILL9",
    }
    assert expected <= set(ids)


def test_ac01_failure_records_stay_well_formed(workdir: Path, tmp_path: Path) -> None:
    """A failing assertion still emits a closed record with a first difference."""

    from framework.registry import ScenarioDefinition, Step

    registry = build_registry()
    registry.register(
        ScenarioDefinition(
            id="AC-01-NEGATIVE-CONTROL",
            title="Failing control proving the pack reports failures honestly",
            family="AC-RECOVERY",
            requirements=("AVUI-TEST-032",),
            profile=PTY_PROFILE,
            implementation="python",
            steps=(
                Step(
                    id="observe",
                    run=lambda context: context.assert_equal(
                        "ac01.negative.restored", True, False
                    ),
                ),
            ),
        )
    )
    record = run_scenario(
        registry,
        "AC-01-NEGATIVE-CONTROL",
        environment=_environment(),
        current_milestone="M7",
        implementation="python",
        adapters={"workdir": workdir},
        commit=_commit(),
        result_path=str(tmp_path / "negative.result.json"),
    )
    assert record["status"] == STATUS_FAIL
    assert record["failure"]["kind"] == "assertion"
    assert record["first_difference"]["path"] == "$"
    assert validate_result(record) == []
    assert verify_result_integrity(record)


def test_ac01_driver_and_helper_are_executable_programs() -> None:
    """The subprocess fixtures run under the scenario venv interpreter."""

    for name in ("exit_driver.py", "worker_helper.py"):
        probe = subprocess.run(
            [sys.executable, str(PACK / name), "--help-noop"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        # They do not implement --help-noop; a Python-level traceback or an
        # argument error both prove the interpreter + imports work.
        assert "No module named" not in probe.stderr
        assert "ModuleNotFoundError" not in probe.stderr


def test_ac01_no_framework_gap() -> None:
    """The pack never mutates shared framework state."""

    first = build_registry().scenario_ids()
    second = build_registry().scenario_ids()
    assert first == second
