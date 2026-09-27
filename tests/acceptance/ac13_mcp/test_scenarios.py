"""Run every AC-13 scenario through the B06 F0 runner and check results.

Each scenario run emits one canonical ``avui.acceptance-result/v1`` record
with per-step assertions; the records validate against the committed schema
and their integrity digests verify (AVUI-TEST-029/032 foundations). The
environment record is captured from the running interpreter so the result is
an exact local evidence record, while every retained fixture under
``fixtures/`` stays deterministic.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from framework.environment import capture_local_environment
from framework.identifiers import validate_scenario_id
from framework.registry import ScenarioRegistry
from framework.result import (
    STATUS_FAIL,
    STATUS_PASS,
    canonical_result_json,
    validate_result,
    verify_result_integrity,
)
from framework.runner import run_scenario

from .scenarios import MILESTONE, build_registry

PACK_ROOT = Path(__file__).resolve().parent
REPOSITORY_ROOT = PACK_ROOT.parents[2]


def local_environment() -> dict[str, Any]:
    return capture_local_environment(
        hardware_class="local-acceptance-host",
        memory_mib=8_192,
        terminal_profile="TP-HEADLESS-120x40",
        build_configuration="local-acceptance",
        dependencies=[
            {"name": "avui", "version": "0.0.0"},
            {"name": "pytest", "version": "8"},
        ],
    )


@pytest.fixture(scope="module")
def registry() -> ScenarioRegistry:
    return build_registry()


def test_registry_catalog_is_well_formed(registry: ScenarioRegistry) -> None:
    identifiers = registry.scenario_ids()
    # AC-13-MCP-PARITY registers only when an adapters-enabled native
    # build tree exists (see parity.native_build_available).
    from .parity import native_build_available

    assert len(identifiers) == (18 if native_build_available() else 17)
    for identifier in identifiers:
        validate_scenario_id(identifier)
        definition = registry.get(identifier)
        assert definition.family == "AC-MCP"
        assert definition.profile.startswith("TP-")
        assert definition.requirements


def test_every_scenario_passes_and_emits_valid_results(
    registry: ScenarioRegistry,
) -> None:
    environment = local_environment()
    outcomes: dict[str, str] = {}
    for scenario_id in registry.scenario_ids():
        record = run_scenario(
            registry,
            scenario_id,
            environment=environment,
            current_milestone=MILESTONE,
            implementation="python",
            supported_capabilities=("virtual-time", "headless"),
        )
        outcomes[scenario_id] = record["status"]
        if record["status"] != STATUS_PASS:
            failure = record.get("failure") or {}
            steps = [
                step for step in record["steps"] if step["status"] != "pass"
            ]
            raise AssertionError(
                f"{scenario_id} did not pass: {failure.get('kind')}: "
                f"{failure.get('message')} steps={json.dumps(steps)[:2000]}"
            )
        assert validate_result(record) == []
        assert verify_result_integrity(record) is True
    assert set(outcomes.values()) == {STATUS_PASS}


def test_results_write_through_the_artifact_path(
    registry: ScenarioRegistry, tmp_path: Any) -> None:
    """Each run also lands on disk through the bounded artifact machinery."""

    from framework.artifacts import BoundedArtifactDir
    from framework.result import write_result

    artifacts = BoundedArtifactDir(tmp_path / "ac13-results")
    for identifier in registry.scenario_ids():
        record = run_scenario(
            registry,
            identifier,
            environment=local_environment(),
            current_milestone=MILESTONE,
            implementation="python",
            supported_capabilities=("virtual-time", "headless"),
            artifacts=artifacts,
        )
        name = f"{identifier}.result.json"
        write_result(record, artifacts.root / name)
        reread = json.loads((artifacts.root / name).read_text(encoding="utf-8"))
        assert reread["scenario"]["id"] == identifier
        assert reread["status"] == STATUS_PASS
        artifacts.record_file(name)
    assert artifacts.manifest


def test_failing_assertion_produces_first_difference(
    registry: ScenarioRegistry,
) -> None:
    """A deliberately wrong expectation must fail loudly with evidence."""

    from framework.registry import ScenarioDefinition, Step

    broken = ScenarioDefinition(
        id="AC-13-MCP-LOCAL-FAILPROBE",
        title="Deliberate failure probe exercising the evidence path",
        family="AC-MCP",
        requirements=("AVUI-MCP-005",),
        profile="TP-HEADLESS-120x40",
        implementation="python",
        capabilities=("virtual-time",),
        steps=(
            Step(
                id="wrong-expectation",
                run=lambda context: context.assert_equal(
                    "probe", {"protocolVersion": "2026-07-28"}, {"protocolVersion": "x"}
                ),
            ),
        ),
    )
    local = ScenarioRegistry()
    local.register(broken)
    record = run_scenario(
        local,
        "AC-13-MCP-LOCAL-FAILPROBE",
        environment=local_environment(),
        current_milestone=MILESTONE,
        implementation="python",
        supported_capabilities=("virtual-time",),
    )
    assert record["status"] == STATUS_FAIL
    assert record["failure"]["kind"] == "assertion"
    assert record["first_difference"]["path"]
    assert canonical_result_json(record)


def test_python_side_transcript_fixtures_are_deterministic() -> None:
    """Every retained Python wire transcript matches a fresh run byte-for-byte."""

    from .parity import python_transcript_bytes, wire_scripts

    for name in wire_scripts():
        fixture = PACK_ROOT / "fixtures" / f"{name}.python.ndjson"
        assert fixture.is_file(), fixture
        assert fixture.read_bytes() == python_transcript_bytes(name)
