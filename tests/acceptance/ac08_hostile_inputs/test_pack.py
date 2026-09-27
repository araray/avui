"""PyTest evidence layer for the AC-06 acceptance scenario pack.

Runs every registered scenario in both realizations inside the deterministic
B06 F0 runner, validates each emitted record against the closed
``avui.acceptance-result/v1`` shape, verifies record integrity, checks that
both implementations produce the identical pass set, and spot-checks that a
rerun of one scenario is byte-stable.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ACCEPTANCE_ROOT = Path(__file__).resolve().parents[1]
if str(ACCEPTANCE_ROOT) not in sys.path:
    sys.path.insert(0, str(ACCEPTANCE_ROOT))

from framework.result import (  # noqa: E402
    canonical_result_json,
    validate_result,
    verify_result_integrity,
)
from framework.runner import run_scenario  # noqa: E402

from .run_pack import cpp_environment, python_environment  # noqa: E402
from .runtime_invoker import cpp_cli, python_cli  # noqa: E402
from .scenarios import SCENARIO_IDS, build_registry  # noqa: E402

IMPLEMENTATIONS = ("python", "cpp")
_COMMIT = None


def _record(implementation: str, scenario_id: str) -> dict:
    registry = build_registry()
    environment = (
        python_environment() if implementation == "python" else cpp_environment()
    )
    return run_scenario(
        registry,
        scenario_id,
        environment=environment,
        current_milestone="M7",
        implementation=implementation,
        supported_capabilities=("headless", "virtual-time"),
        adapters={"state": {}, "implementation": implementation},
        commit=_COMMIT,
    )


@pytest.fixture(scope="module", params=IMPLEMENTATIONS)
def implementation(request) -> str:
    requested = request.param
    try:
        if requested == "python":
            python_cli()
        else:
            cpp_cli()
    except RuntimeError as error:  # pragma: no cover - environment-dependent
        pytest.skip(f"{requested} CLI unavailable: {error}")
    return requested


@pytest.mark.parametrize("scenario_id", SCENARIO_IDS)
def test_scenario_passes_and_record_is_valid(implementation: str, scenario_id: str) -> None:
    record = _record(implementation, scenario_id)
    problems = validate_result(record)
    assert not problems, problems
    assert verify_result_integrity(record) is True
    assert record["status"] == "pass", (
        record.get("failure"),
        record.get("first_difference"),
    )


def test_both_implementations_share_the_pass_set() -> None:
    statuses: dict[str, dict[str, str]] = {}
    for requested in IMPLEMENTATIONS:
        try:
            if requested == "python":
                python_cli()
            else:
                cpp_cli()
        except RuntimeError as error:  # pragma: no cover
            pytest.skip(f"{requested} CLI unavailable: {error}")
        statuses[requested] = {
            scenario_id: _record(requested, scenario_id)["status"]
            for scenario_id in SCENARIO_IDS
        }
    assert statuses["python"] == statuses["cpp"], statuses


def test_rerun_of_one_scenario_is_byte_stable() -> None:
    first = _record("python", "AC-08-HOSTILE-MANIFEST")
    second = _record("python", "AC-08-HOSTILE-MANIFEST")
    assert canonical_result_json(first) == canonical_result_json(second)
