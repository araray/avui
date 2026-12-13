"""Pytest entry point for the AC-23 worker-controls acceptance pack."""

from __future__ import annotations

from typing import Any

import pytest
from framework.registry import ScenarioRegistry
from framework.runner import run_scenario

from ac23_worker_controls import build_registry
from ac23_worker_controls.scenarios import MILESTONE


def local_environment() -> dict[str, Any]:
    from framework.environment import capture_local_environment

    return capture_local_environment(
        hardware_class="local-acceptance-host",
        memory_mib=8_192,
        terminal_profile="TP-HEADLESS-80x24",
        build_configuration="local-acceptance",
        dependencies=[
            {"name": "avui", "version": "0.0.0"},
            {"name": "pytest", "version": "8"},
        ],
    )


@pytest.fixture()
def registry() -> ScenarioRegistry:
    return build_registry()


def test_registry_catalog_is_well_formed(registry: ScenarioRegistry) -> None:
    identifiers = registry.scenario_ids()
    assert identifiers == ("AC-RUN-STOP-ONE-WORKER",)
    definition = registry.get(identifiers[0])
    assert definition.family == "AC-RUN"
    assert definition.profile.startswith("TP-")
    assert definition.requirements == ("AVUI-RUN-048", "AVUI-RUN-053")


def test_stop_one_worker_by_id_passes_and_emits_valid_results(
    registry: ScenarioRegistry,
) -> None:
    from framework.result import STATUS_PASS, validate_result, verify_result_integrity

    record = run_scenario(
        registry,
        "AC-RUN-STOP-ONE-WORKER",
        environment=local_environment(),
        current_milestone=MILESTONE,
        implementation="python",
        supported_capabilities=("headless", "virtual-time"),
    )
    assert record["status"] == STATUS_PASS, (
        record.get("failure"),
        record.get("first_difference"),
    )
    assert validate_result(record) == []
    assert verify_result_integrity(record) is True
