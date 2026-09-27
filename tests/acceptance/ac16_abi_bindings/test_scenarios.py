"""Pytest entry point for the AC-16 acceptance scenario pack."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from framework.registry import ScenarioRegistry
from framework.runner import run_scenario

from ac16_abi_bindings import build_registry, harness, pack_environment


def local_environment() -> dict[str, Any]:
    return pack_environment()


@pytest.fixture()
def registry(tmp_path: Path) -> ScenarioRegistry:
    from framework.artifacts import BoundedArtifactDir

    return build_registry(BoundedArtifactDir(tmp_path / "ac16-artifacts"))


def test_registry_only_registers_runnable_rows(registry: ScenarioRegistry) -> None:
    """Rows whose toolchain is absent are withheld, never silently passed."""

    probes = harness.probe_toolchains()
    identifiers = set(registry.scenario_ids())
    expected = {"AC-16-C-ABI-CORPUS"}
    if probes["cargo"].available:
        expected.add("AC-16-RUST-SMOKE")
    if probes["go"].available:
        expected |= {"AC-16-GO-CGO-SMOKE", "AC-16-GO-HOST-SESSION", "AC-16-HOST-LOSS"}
    if probes["dotnet"].available:
        expected.add("AC-16-DOTNET-SMOKE")
    if probes["swift"].available:
        expected.add("AC-16-SWIFT-SMOKE")
    assert identifiers == expected


def test_absent_toolchains_skip_with_recorded_reason() -> None:
    probes = harness.probe_toolchains()
    absent = [name for name, probe in probes.items() if not probe.available]
    if not absent:
        pytest.skip("every binding toolchain is present on this host")
    for name in absent:
        probe = probes[name]
        assert probe.version == "toolchain-absent"


@pytest.mark.skipif(
    not harness.native_build_ready(),
    reason="no native build tree with the C ABI ready",
)
def test_every_scenario_passes_and_emits_valid_results(
    registry: ScenarioRegistry,
) -> None:
    from framework.result import STATUS_PASS, validate_result, verify_result_integrity

    environment = local_environment()
    for scenario_id in registry.scenario_ids():
        record = run_scenario(
            registry,
            scenario_id,
            environment=environment,
            current_milestone="M8",
            implementation=registry.get(scenario_id).implementation,
            supported_capabilities=("headless",),
        )
        assert record["status"] == STATUS_PASS, (
            record.get("failure"),
            record.get("first_difference"),
        )
        assert validate_result(record) == []
        assert verify_result_integrity(record) is True
