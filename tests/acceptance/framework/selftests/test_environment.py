"""Self-tests for the exact environment record contract (AVUI-TEST-038)."""

from __future__ import annotations

import pytest

from framework.environment import (
    HARNESS_NAME,
    HARNESS_VERSION,
    build_environment,
    capture_local_environment,
    environment_drift,
    environment_id,
    validate_environment,
)
from framework.errors import ResultError


@pytest.fixture
def environment() -> dict:
    return build_environment(
        hardware_class="reference-workstation",
        cpu="x86_64",
        cores=8,
        memory_mib=32768,
        os_name="Linux",
        os_version="6.1.0",
        os_kernel="#1 SMP PREEMPT_DYNAMIC",
        terminal_profile="TP-HEADLESS-80x24",
        terminal_multiplexer=None,
        terminal_term=None,
        language="python",
        implementation_version="3.11.0",
        build_configuration="local",
        compiler=None,
        dependencies=[{"name": "avui", "version": "0.0.0"}],
        artifact_max_files=64,
        artifact_max_bytes=1_048_576,
        step_timeout_ms=10_000,
    )


def test_environment_record_is_complete_and_closed(environment):
    # AVUI-TEST-038: hardware class, OS, terminal, build configuration, and
    # harness version are all present in the closed record.
    assert environment["hardware"]["class"] == "reference-workstation"
    assert environment["os"]["name"] == "Linux"
    assert environment["terminal"]["profile"] == "TP-HEADLESS-80x24"
    assert environment["implementation"]["build_configuration"] == "local"
    assert environment["harness"] == {
        "name": HARNESS_NAME,
        "version": HARNESS_VERSION,
    }
    assert validate_environment(environment) == []


def test_environment_id_is_stable_and_identity_sensitive(environment):
    first = environment_id(environment)
    assert first == environment["environment_id"]
    assert first.startswith("env-")
    drifted = dict(environment)
    drifted["environment_id"] = "env-000000000000"
    assert environment_id(drifted) == first
    changed = {**environment, "environment_id": None}
    changed["hardware"] = {**environment["hardware"], "cores": 16}
    changed["environment_id"] = None
    assert environment_id(changed) != first


def test_environment_rejects_missing_and_unknown_fields(environment):
    incomplete = {key: value for key, value in environment.items() if key != "os"}
    assert any("missing fields ['os']" in failure for failure in validate_environment(incomplete))
    polluted = {**environment, "extra": True}
    assert any("unknown fields ['extra']" in failure for failure in validate_environment(polluted))
    # A structurally broken record is reported as data, never as a crash.
    assert validate_environment({"hardware": {"cores": 1}}) != []
    with pytest.raises(ResultError):
        build_environment(
            hardware_class="workstation",
            cpu="x86_64",
            cores=8,
            memory_mib=32768,
            os_name="Linux",
            os_version="6.1.0",
            os_kernel="kernel",
            terminal_profile="TP-HEADLESS-80x24",
            terminal_multiplexer=None,
            terminal_term=None,
            language="fortran",
            implementation_version="3.11.0",
            build_configuration="local",
            compiler=None,
            dependencies=[],
            artifact_max_files=64,
            artifact_max_bytes=1_048_576,
            step_timeout_ms=10_000,
        )


def test_environment_dependencies_must_be_sorted_and_unique(environment):
    unsorted = {**environment, "dependencies": [{"name": "z", "version": "1"}]}
    unsorted["dependencies"].append({"name": "a", "version": "1"})
    failures = validate_environment(unsorted)
    assert "environment.dependencies: names must be unique and sorted" in failures


def test_environment_drift_reports_differing_identity_fields(environment):
    assert environment_drift(environment, environment) == []
    drifted = {
        **environment,
        "os": {**environment["os"], "version": "6.2.0"},
        "hardware": {**environment["hardware"], "cpu": "aarch64"},
    }
    assert environment_drift(environment, drifted) == ["hardware", "os"]
    # The derived ID is not identity: changing it alone is not drift.
    relabeled = {**environment, "environment_id": "env-000000000000"}
    assert environment_drift(environment, relabeled) == []


def test_capture_local_environment_produces_a_valid_record():
    captured = capture_local_environment(
        hardware_class="local-host",
        memory_mib=1024,
        terminal_profile="TP-HEADLESS-80x24",
    )
    assert validate_environment(captured) == []
    assert captured["os"]["name"]
    assert captured["implementation"]["language"] == "python"
    assert captured["environment_id"] == environment_id(captured)
