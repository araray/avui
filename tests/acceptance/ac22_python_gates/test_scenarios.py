"""Pytest entry point for the AC-22 acceptance scenario pack.

The clean-install rows drive scripts/build_python_dists.sh, which builds
with --no-build-isolation; the DRIVING environment therefore needs
setuptools+wheel installed (the dev extra plus these two covers it).
"""

from __future__ import annotations

from typing import Any

import pytest
from framework.registry import ScenarioRegistry
from framework.runner import run_scenario

from ac22_python_gates import build_registry, nested_venvs_supported
from ac22_python_gates.scenarios import MILESTONE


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
    assert len(identifiers) == 5
    for identifier in identifiers:
        definition = registry.get(identifier)
        assert definition.family == "AC-PY"
        assert definition.profile.startswith("TP-")
        assert definition.requirements


def test_every_scenario_passes_and_emits_valid_results(
    registry: ScenarioRegistry,
) -> None:
    from framework.result import STATUS_PASS, validate_result, verify_result_integrity

    environment = local_environment()
    for scenario_id in registry.scenario_ids():
        if scenario_id == "AC-22-CLEAN-INSTALLS" and not nested_venvs_supported():
            # The clean-install rows need hosts that can create fresh venvs;
            # this host's exec wrapper poisons nested venv creation. The
            # scenario runs unchanged on hosts that support it (aithusa).
            continue
        record = run_scenario(
            registry,
            scenario_id,
            environment=environment,
            current_milestone=MILESTONE,
            implementation="python",
            supported_capabilities=("headless", "virtual-time"),
        )
        assert record["status"] == STATUS_PASS, (
            scenario_id,
            record.get("failure"),
            record.get("first_difference"),
        )
        assert validate_result(record) == []
        assert verify_result_integrity(record) is True


def test_nested_venv_support_is_recorded() -> None:
    """The clean-install rows need hosts that can create fresh venvs."""

    assert isinstance(nested_venvs_supported(), bool)
