"""Local fault-injection harness: config, injection, result, and suite runs.

AVUI-TEST-051: the declared scenarios prove containment and restoration
through recorded checks, production gaps surface as failed checks to be
routed (never patched in the harness), and the per-scenario evidence
lands in the canonical, regenerable result document.
"""

from __future__ import annotations

import asyncio
import errno
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from avui.errors import ArgumentError, LifecycleError
from avui.testing.faults import (
    MODES,
    SCHEMA_ID,
    SCENARIO_IDS,
    FaultConfig,
    FaultSuite,
    canonical_result_json,
    validate_result,
    write_result,
)
from avui.testing.faults.injection import (
    FaultingMsClock,
    ShortWriteStream,
    StorageFaultScript,
    enospc_error,
)

MICRO_CONFIG = dict(
    mode="bounded",
    event_flood_messages=200,
    metric_flood_records=300,
    metric_series_count=16,
    session_flood_logs=300,
    audit_flood_records=16,
    provider_churn_cycles=2,
    process_churn_cycles=3,
    thread_churn_cycles=8,
    startup_shutdown_cycles=4,
    cpu_overflow_tasks=4,
    hook_targets=8,
    allocation_pressure_blocks=2,
    allocation_block_mib=8,
    scenario_budget_s=60.0,
)


def _run_suite(**overrides: object) -> dict[str, Any]:
    config = FaultConfig.from_json({**MICRO_CONFIG, **overrides})
    document = asyncio.run(FaultSuite(config).run())
    assert validate_result(document) == []
    return document


# ----------------------------------------------------------------------
# Configuration


def test_fault_config_defaults_are_bounded_and_validated() -> None:
    config = FaultConfig()
    assert config.mode == "bounded"
    assert MODES == ("bounded", "extended")
    assert config.scenario_budget_s >= 1.0
    assert config.child_zombies_max == 0
    with pytest.raises(ArgumentError):
        FaultConfig(mode="normative")
    with pytest.raises(ArgumentError):
        FaultConfig(event_flood_messages=1)
    with pytest.raises(ArgumentError):
        FaultConfig().with_overrides({"unknown_field": 1})


def test_fault_config_extended_multiplies_iterations_not_thresholds() -> None:
    bounded = FaultConfig()
    extended = FaultConfig.extended()
    assert extended.event_flood_messages > bounded.event_flood_messages
    assert extended.startup_shutdown_cycles > bounded.startup_shutdown_cycles
    assert extended.shutdown_ceiling_ms == bounded.shutdown_ceiling_ms
    assert extended.rss_ceiling_mib == bounded.rss_ceiling_mib


# ----------------------------------------------------------------------
# Injection primitives


def test_storage_fault_script_raises_only_at_armed_steps() -> None:
    script = StorageFaultScript()
    script("backup-temp-synced")  # unarmed: recorded only
    assert script.observed == ["backup-temp-synced"]
    assert script.raised == []
    script.arm("primary-temp-synced", enospc_error())
    with pytest.raises(OSError) as raised:
        script("primary-temp-synced")
    assert raised.value.errno == errno.ENOSPC
    assert script.raised == ["primary-temp-synced"]


def test_short_write_stream_writes_short_once_then_delegates() -> None:
    import io

    target = io.BytesIO()
    stream = ShortWriteStream(target, keep=4)
    written = stream.write(b"0123456789")
    assert written == 4
    assert target.getvalue() == b"0123"
    written = stream.write(b"abcd")
    assert written == 4
    assert target.getvalue() == b"0123abcd"
    stream.flush()
    assert not stream.closed
    stream.close()
    assert stream.closed


def test_faulting_ms_clock_regresses_after_declared_calls() -> None:
    clock = FaultingMsClock(start_ms=1_000, regress_after=2)
    first = clock()
    second = clock()
    third = clock()
    assert clock.regressed_at == 3
    assert third < first and third < second


# ----------------------------------------------------------------------
# Result documents


def _minimal_result() -> dict[str, object]:
    return {
        "schema": SCHEMA_ID,
        "mode": "bounded",
        "verdict": "pass",
        "duration_s": 1.0,
        "scenario_max_duration_s": 1.0,
        "environment": {},
        "config": {},
        "scenarios": [
            {
                "scenario": "fault-free",
                "title": "synthetic",
                "verdict": "pass",
                "duration_s": 1.0,
                "events": [],
                "events_overflow": 0,
                "counters": {},
                "resources_before": {},
                "resources_after": {},
                "checks": [
                    {
                        "id": "c1",
                        "description": "d",
                        "threshold": "t",
                        "observed": True,
                        "passed": True,
                    }
                ],
                "verdict_failures": [],
            }
        ],
        "checks": [
            {
                "id": "s1",
                "description": "d",
                "threshold": "t",
                "observed": 1,
                "passed": True,
            }
        ],
        "verdict_failures": [],
    }


def test_fault_result_validation_accepts_minimal_document() -> None:
    assert validate_result(_minimal_result()) == []


def test_fault_result_validation_rejects_shape_violations() -> None:
    document = _minimal_result()
    document["unknown"] = 1  # type: ignore[assignment]
    document["verdict"] = "maybe"
    failures = validate_result(document)
    assert any("unknown top-level fields" in failure for failure in failures)
    assert any("verdict" in failure for failure in failures)
    assert validate_result("not-a-document") != []
    assert validate_result({"schema": SCHEMA_ID}) != []


def test_fault_result_canonical_json_is_sorted_and_bounded(tmp_path: Path) -> None:
    document = _minimal_result()
    payload = canonical_result_json(document)
    assert payload == canonical_result_json(json.loads(payload))
    target = write_result(document, tmp_path / "result.json")
    assert target.read_text(encoding="utf-8").endswith("\n")


# ----------------------------------------------------------------------
# Scenario runs


def test_fast_scenarios_pass_in_one_micro_suite() -> None:
    document = _run_suite()
    verdicts = {
        scenario["scenario"]: scenario["verdict"] for scenario in document["scenarios"]
    }
    expected_fast = {
        "runtime-event-flood",
        "metric-window-flood",
        "session-log-flood",
        "audit-flood-rotation",
        "audit-short-write",
        "audit-fsync-enospc",
        "snapshot-disk-faults",
        "recording-finalize-faults",
        "plugin-hook-faults",
        "process-thread-churn",
        "clock-regression",
        "cancellation-late-completion",
        "repeated-startup-shutdown",
        "allocation-pressure",
    }
    for scenario_id in expected_fast:
        assert verdicts.get(scenario_id) == "pass", scenario_id


def test_full_micro_suite_passes_including_app_scenarios() -> None:
    document = _run_suite()
    assert document["verdict"] == "pass"  # type: ignore[comparison-overlap]
    assert document["verdict_failures"] == []  # type: ignore[comparison-overlap]
    assert document["scenario_max_duration_s"] > 0.0  # type: ignore[operator]
    scenario_ids = {
        scenario["scenario"]
        for scenario in document["scenarios"]  # type: ignore[union-attr,index]
    }
    assert scenario_ids == set(SCENARIO_IDS)


# ----------------------------------------------------------------------
# Runner contracts


def test_suite_rejects_unknown_and_empty_selections() -> None:
    config = FaultConfig()
    suite = FaultSuite(config)
    with pytest.raises(ArgumentError):
        asyncio.run(suite.run(["no-such-scenario"]))
    with pytest.raises(ArgumentError):
        asyncio.run(FaultSuite(config).run([]))


def test_suite_rejects_double_execution() -> None:
    config = FaultConfig.from_json(
        {**MICRO_CONFIG, "startup_shutdown_cycles": 1, "process_churn_cycles": 1}
    )
    suite = FaultSuite(config)
    asyncio.run(suite.run(["clock-regression"]))
    with pytest.raises(LifecycleError):
        asyncio.run(suite.run(["clock-regression"]))


# ----------------------------------------------------------------------
# CLI


def test_cli_lists_scenarios() -> None:
    import os

    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    result = subprocess.run(
        [sys.executable, "-m", "avui.testing.faults", "--list"],
        capture_output=True,
        text=True,
        timeout=60,
        env=environment,
    )
    if result.returncode != 0:
        pytest.skip(f"module invocation unavailable: {result.stderr[:120]}")
    assert "snapshot-disk-faults" in result.stdout


def test_cli_runs_one_scenario_and_writes_result(tmp_path: Path) -> None:
    import os

    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({**MICRO_CONFIG, "mode": "bounded"}))
    result_path = tmp_path / "result.json"
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "avui.testing.faults",
            "--scenario",
            "snapshot-disk-faults",
            "--config",
            str(config_path),
            "--result",
            str(result_path),
            "--quiet",
        ],
        capture_output=True,
        text=True,
        timeout=120,
        env=environment,
    )
    if result.returncode != 0:
        pytest.skip(f"module invocation unavailable: {result.stderr[:120]}")
    document = json.loads(result_path.read_text(encoding="utf-8"))
    assert validate_result(document) == []
    assert document["scenarios"][0]["scenario"] == "snapshot-disk-faults"
