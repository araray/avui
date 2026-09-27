"""Pytest entry point for the AC-20 acceptance pack."""

from __future__ import annotations

from typing import Any

import pytest

from framework.registry import ScenarioRegistry
from framework.runner import run_scenario

from ac20_parity import build_registry, native_build_available
from ac20_parity.scenarios import MILESTONE

pytestmark = pytest.mark.skipif(
    not native_build_available(),
    reason=(
        "union parity drives the native corpus suites; configure an "
        "adapters-enabled build tree to run them"
    ),
)


def local_environment() -> dict[str, Any]:
    from framework.environment import capture_local_environment

    return capture_local_environment(
        hardware_class="local-acceptance-host",
        memory_mib=8_192,
        terminal_profile="TP-HEADLESS-200x60",
        build_configuration="local-acceptance",
        dependencies=[{"name": "avui", "version": "0.0.0"}],
    )


@pytest.fixture()
def registry() -> ScenarioRegistry:
    return build_registry()


def test_registry_catalog_is_well_formed(registry: ScenarioRegistry) -> None:
    assert registry.scenario_ids() == ("AC-20-UNION-PARITY",)


def test_union_parity_passes_and_emits_valid_results(
    registry: ScenarioRegistry,
) -> None:
    from framework.result import STATUS_PASS, validate_result, verify_result_integrity

    record = run_scenario(
        registry,
        "AC-20-UNION-PARITY",
        environment=local_environment(),
        current_milestone=MILESTONE,
        implementation="python",
        supported_capabilities=("headless",),
    )
    assert record["status"] == STATUS_PASS, (
        record.get("failure"),
        record.get("first_difference"),
    )
    assert validate_result(record) == []
    assert verify_result_integrity(record) is True
