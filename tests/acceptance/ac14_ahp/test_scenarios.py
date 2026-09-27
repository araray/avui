"""Pytest entry point for the AC-14 acceptance scenario pack."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from framework.artifacts import BoundedArtifactDir
from framework.registry import ScenarioRegistry
from framework.result import (
    STATUS_PASS,
    validate_result,
    verify_result_integrity,
)
from typing import Any

from framework.environment import capture_local_environment
from framework.runner import run_scenario

from ac14_ahp import build_registry, driver_available
from ac14_ahp.scenarios import (
    DECLARED_PARITY_DIFFERENCES,
    MILESTONE,
    SCENARIO_KEYS,
    ensure_driver,
)

def local_environment() -> dict[str, Any]:
    return capture_local_environment(
        hardware_class="local-acceptance-host",
        memory_mib=8_192,
        terminal_profile="TP-LOCAL-LOOPBACK",
        build_configuration="local-acceptance",
        dependencies=[
            {"name": "avui", "version": "0.0.0"},
            {"name": "pytest", "version": "8"},
        ],
    )


pytestmark = pytest.mark.skipif(
    not driver_available(),
    reason=(
        "no adapters-enabled native build tree found; configure one "
        "(cmake -S . -B build-s7 -DCMAKE_BUILD_TYPE=Debug "
        "-DAVUI_BUILD_ADAPTERS=ON) to run the two-legged AC-14 rows"
    ),
)


@pytest.fixture(scope="module")
def registry() -> ScenarioRegistry:
    return build_registry()


def test_registry_catalog_is_well_formed(registry: ScenarioRegistry) -> None:
    identifiers = registry.scenario_ids()
    assert len(identifiers) == len(SCENARIO_KEYS)
    for identifier in registry.scenario_ids():
        definition = registry.get(identifier)
        assert definition.family == "AC-PROTO"
        assert definition.profile.startswith("TP-")
        assert "AVUI-AHP-015" in definition.requirements
        assert definition.requirements


def test_every_scenario_passes_and_emits_valid_results(
    registry: ScenarioRegistry,
) -> None:
    environment = local_environment()
    for scenario_id in registry.scenario_ids():
        record = run_scenario(
            registry,
            scenario_id,
            environment=environment,
            current_milestone=MILESTONE,
            implementation="python",
            supported_capabilities=("virtual-time", "headless"),
        )
        assert record["status"] == STATUS_PASS, (
            record.get("failure"),
            record.get("first_difference"),
        )
        assert validate_result(record) == []
        assert verify_result_integrity(record) is True


def test_results_write_through_the_artifact_path(
    registry: ScenarioRegistry,
    tmp_path: Path,
) -> None:
    """Each run also lands on disk through the bounded artifact machinery."""

    from framework.result import write_result

    artifacts = BoundedArtifactDir(tmp_path / "ac14-results")
    scenario_id = registry.scenario_ids()[0]
    record = run_scenario(
        registry,
        scenario_id,
        environment=local_environment(),
        current_milestone=MILESTONE,
        implementation="python",
        supported_capabilities=("virtual-time", "headless"),
        artifacts=artifacts,
    )
    name = f"{scenario_id}.result.json"
    import json as json_module

    write_result(record, artifacts.root / name)
    reread = json_module.loads(
        (artifacts.root / name).read_text(encoding="utf-8")
    )
    assert reread["scenario"]["id"] == scenario_id


def test_declared_differences_are_the_retained_record() -> None:
    """The two declared cleanup-accounting differences stay machine-visible."""

    assert set(DECLARED_PARITY_DIFFERENCES) == {"stale", "transports"}
    assert DECLARED_PARITY_DIFFERENCES["stale"] == {
        "cleanup.sessionsRemaining": {"python": 1, "cpp": 0}
    }
    assert set(DECLARED_PARITY_DIFFERENCES["transports"]) == {
        "cleanup.fdDelta",
        "cleanup.socketsRemaining",
        "wss.provisionalAfterAccept",
        "wss.wrongTokenStatus",
    }


def test_driver_is_compiled_against_the_freshest_archives() -> None:
    driver = ensure_driver()
    assert driver.is_file()
