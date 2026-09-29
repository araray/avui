"""Pytest entry point for the AC-18 acceptance pack."""

from __future__ import annotations

from typing import Any

import pytest

from framework.registry import ScenarioRegistry
from framework.runner import run_scenario

from ac18_performance import DECLARED_BORDERLINE, DECLARED_FAILING, build_registry
from ac18_performance.scenarios import MILESTONE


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
    assert registry.scenario_ids() == ("AC-18-PERF-SUITE",)


def test_declared_sets_are_the_retained_record() -> None:
    assert len(DECLARED_FAILING) == 5
    assert DECLARED_BORDERLINE == ("py.tags.query.10k",)
    assert not set(DECLARED_BORDERLINE) & set(DECLARED_FAILING)


def test_performance_suite_passes_and_emits_valid_results(
    registry: ScenarioRegistry,
) -> None:
    from framework.result import STATUS_PASS, validate_result, verify_result_integrity

    record = run_scenario(
        registry,
        "AC-18-PERF-SUITE",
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
