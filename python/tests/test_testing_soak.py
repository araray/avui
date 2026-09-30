"""Local DAT-027 soak harness: wire format, config, result, and run behavior."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path
from collections.abc import Callable

import pytest

from avui.errors import ArgumentError, LifecycleError
from avui.testing.soak import (
    DeadlineWatchdog,
    SoakConfig,
    SoakRun,
    canonical_result_json,
    validate_result,
)
from avui.testing.soak.firehose import LINE_WIDTH, main as firehose_main
from avui.testing.soak.result import SCHEMA_ID, schema_json
from avui.testing.soak.wire import line_bytes, pad_field

MICRO_CONFIG = dict(
    mode="developer",
    soak_window_s=2.0,
    provider_count=2,
    total_bytes=256_000,
    buffer_capacity=100,
    view_stream_capacity=50,
    terminal_width=24,
    terminal_height=10,
    sample_interval_s=0.25,
    max_samples=64,
    shutdown_burst_bytes=12_500,
    # The micro scenario paces the firehose gently so the run exercises the
    # full chain without deliberately saturating the record buffer; back-
    # pressure and drop accounting are covered by the data-layer tests.
    flood_start_fraction=0.75,
)


def _run_soak(**overrides: object) -> dict[str, object]:
    config = SoakConfig.from_json({**MICRO_CONFIG, **overrides})
    document = asyncio.run(SoakRun(config).run())
    assert validate_result(document) == []
    return document


# ----------------------------------------------------------------------
# Wire format


def test_line_bytes_are_exact_fixed_width_strict_json() -> None:
    first = line_bytes(0)
    second = line_bytes(1)
    big = line_bytes(4_194_303)
    assert len(first) == len(second) == len(big) == LINE_WIDTH
    assert first == line_bytes(0)
    assert first.startswith(b'{"i":"0000000000","pad":"')
    assert big.endswith(b"}\n")
    assert json.loads(big) == {
        "i": "0004194303",
        "pad": pad_field(4_194_303),
    }
    assert len(pad_field(7)) == 97


def test_line_bytes_reject_negative_and_non_integer_indices() -> None:
    with pytest.raises(ArgumentError):
        line_bytes(-1)
    with pytest.raises(ArgumentError):
        line_bytes("3")  # type: ignore[arg-type]


def test_firehose_streams_exactly_the_declared_volume() -> None:
    total = LINE_WIDTH * 40
    completed = subprocess.run(
        [sys.executable, "-m", "avui.testing.soak.firehose", "--bytes", str(total)],
        capture_output=True,
        timeout=60,
        check=True,
    )
    assert len(completed.stdout) == total
    lines = completed.stdout.splitlines()
    assert len(lines) == 40
    assert [json.loads(line)["i"] for line in lines] == [
        f"{index:010d}" for index in range(40)
    ]


def test_firehose_rejects_volumes_off_the_line_width() -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "avui.testing.soak.firehose", "--bytes", "1001"],
        capture_output=True,
        timeout=60,
    )
    assert completed.returncode == 2
    assert b"multiple of" in completed.stderr


def test_firehose_reports_volume_on_stderr() -> None:
    total = LINE_WIDTH * 4
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "avui.testing.soak.firehose",
            "--bytes",
            str(total),
            "--quiet",
        ],
        capture_output=True,
        timeout=60,
        check=True,
    )
    assert completed.stderr == b""
    reported = subprocess.run(
        [sys.executable, "-m", "avui.testing.soak.firehose", "--bytes", str(total)],
        capture_output=True,
        timeout=60,
        check=True,
    )
    report = json.loads(reported.stderr.decode())
    assert report == {
        "lines": 4,
        "bytes": total,
        "chunks": 1,
        "duration_ms": report["duration_ms"],
    }
    assert isinstance(report["duration_ms"], int)


def test_firehose_main_rejects_out_of_range_arguments() -> None:
    with pytest.raises(SystemExit):
        firehose_main(["--bytes", "-1"])
    with pytest.raises(SystemExit):
        firehose_main(["--bytes", "10", "--rate-mibps", "99999"])
    with pytest.raises(SystemExit):
        firehose_main(["--bytes", "250", "--chunk-lines", "0"])


# ----------------------------------------------------------------------
# Configuration


def test_config_normative_defaults_reproduce_the_spec_scenario() -> None:
    config = SoakConfig()
    assert config.mode == "normative"
    assert config.total_bytes == 500 * 1024 * 1024
    assert config.soak_window_s == 600.0
    assert config.provider_count == 2
    assert config.buffer_capacity == 10_000
    assert config.binding_queue_depth == 64
    assert config.target_fps == 30
    assert config.input_p95_ms == 500.0  # ADR-0011 (owner P1=revise)
    assert config.shutdown_ceiling_ms == 2000.0
    assert config.per_provider_bytes == 250 * 1024 * 1024


def test_config_from_json_selects_the_developer_preset() -> None:
    config = SoakConfig.from_json({"mode": "developer"})
    assert config.mode == "developer"
    assert config.total_bytes < SoakConfig().total_bytes
    assert config.soak_window_s < SoakConfig().soak_window_s
    overridden = SoakConfig.from_json({"mode": "developer", "soak_window_s": 5.0})
    assert overridden.soak_window_s == 5.0
    assert overridden.total_bytes == config.total_bytes


def test_config_rejects_unknown_fields_and_bad_values() -> None:
    with pytest.raises(ArgumentError):
        SoakConfig.from_json({"nonsense": 1})
    with pytest.raises(ArgumentError):
        SoakConfig(mode="banana")
    with pytest.raises(ArgumentError):
        SoakConfig(soak_window_s=0.0)
    with pytest.raises(ArgumentError):
        SoakConfig(total_bytes=12345)
    with pytest.raises(ArgumentError):
        SoakConfig.from_json(["not", "an", "object"])


def test_config_json_round_trip_is_stable() -> None:
    config = SoakConfig.from_json({"mode": "developer"})
    restored = SoakConfig.from_json(config.to_json())
    assert restored == config


# ----------------------------------------------------------------------
# Result documents


def test_canonical_result_json_is_sorted_and_compact() -> None:
    document = {"verdict": "pass", "schema": SCHEMA_ID, "checks": [{"id": "x"}]}
    text = canonical_result_json(document)
    assert text == (
        '{"checks":[{"id":"x"}],"schema":"avui.soak-result/v1","verdict":"pass"}'
    )
    assert canonical_result_json(document) == text


def test_validate_result_reports_closed_shape_failures() -> None:
    assert validate_result({"schema": "wrong"}) != []
    assert validate_result(["nope"]) == ["document: expected object"]
    base = {
        "schema": SCHEMA_ID,
        "mode": "normative",
        "verdict": "pass",
        "duration_s": 1.0,
        "environment": {},
        "config": {},
        "events": [],
        "samples": [],
        "sample_overflow": 0,
        "accounting": {},
        "input": {},
        "shutdown": None,
        "deadline_watchdog": {
            "independent": True,
            "fired": False,
            "stop_requested": False,
            "hook_error": None,
        },
        "teardown_resources": {},
        "checks": [
            {
                "id": "C",
                "description": "d",
                "threshold": "t",
                "observed": 1,
                "passed": True,
            }
        ],
        "verdict_failures": [],
    }
    assert validate_result(base) == []
    broken = dict(base)
    broken["unexpected"] = True
    broken["verdict"] = "maybe"
    failures = validate_result(broken)
    assert any("unknown top-level" in failure for failure in failures)
    assert any("verdict" in failure for failure in failures)
    missing = {key: value for key, value in base.items() if key != "checks"}
    assert any("checks" in failure for failure in validate_result(missing))


def test_validate_result_accepts_the_max_retained_sample_bound() -> None:
    base = {
        "schema": SCHEMA_ID,
        "mode": "normative",
        "verdict": "pass",
        "duration_s": 1.0,
        "environment": {},
        "config": {},
        "events": [],
        "sample_overflow": 0,
        "accounting": {},
        "input": {},
        "shutdown": None,
        "deadline_watchdog": {
            "independent": True,
            "fired": False,
            "stop_requested": False,
            "hook_error": None,
        },
        "teardown_resources": {},
        "checks": [
            {
                "id": "C",
                "description": "d",
                "threshold": "t",
                "observed": 1,
                "passed": True,
            }
        ],
        "verdict_failures": [],
    }
    full = dict(base, samples=[{"rss_kib": index} for index in range(4096)])
    assert validate_result(full) == []
    over = dict(base, samples=[{"rss_kib": index} for index in range(4097)])
    failures = validate_result(over)
    assert any("evidence bound" in failure for failure in failures)


def test_config_sample_bound_stays_inside_the_result_evidence_bound() -> None:
    # A retained-sample count above the closed document's 4096-item list
    # bound would produce a document that fails its own validator; longer
    # runs must be represented by counted sample overflow instead.
    with pytest.raises(ArgumentError):
        SoakConfig(max_samples=4097)
    assert SoakConfig(max_samples=4096).max_samples == 4096


def test_committed_result_fixtures_are_valid_closed_documents() -> None:
    fixtures = sorted((Path(__file__).parent / "fixtures" / "soak").glob("*.json"))
    assert fixtures, "committed soak evidence fixtures are missing"
    for fixture in fixtures:
        document = json.loads(fixture.read_text(encoding="utf-8"))
        assert validate_result(document) == [], fixture.name
        assert document["schema"] == SCHEMA_ID
        assert document["mode"] in ("normative", "developer")
        assert document["verdict"] in ("pass", "fail")


def test_packaged_schema_matches_the_generated_schema() -> None:
    packaged = Path(schema_json.__globals__["__file__"]).parent / "schema.json"
    assert packaged.name == "schema.json"
    assert packaged.read_text(encoding="utf-8") == schema_json()


# ----------------------------------------------------------------------
# SoakRun behavior


def test_soak_run_rejects_invalid_construction() -> None:
    with pytest.raises(ArgumentError):
        SoakRun("soak")  # type: ignore[arg-type]
    with pytest.raises(ArgumentError):
        SoakRun(SoakConfig(), monotonic="nope")  # type: ignore[arg-type]


def test_soak_run_refuses_reuse() -> None:
    config = SoakConfig.from_json(dict(MICRO_CONFIG))
    run = SoakRun(config)

    async def twice() -> None:
        await run.run()
        try:
            await run.run()
        except LifecycleError:
            return
        raise AssertionError("second run must be refused")

    asyncio.run(twice())


def test_micro_soak_run_processes_volume_and_proves_bounds() -> None:
    document = _run_soak()
    assert document["verdict"] == "pass", document["checks"]
    assert document["verdict_failures"] == []
    accounting = document["accounting"]
    assert accounting["total_ingested_bytes"] == MICRO_CONFIG["total_bytes"]
    reconciliation = accounting["record_reconciliation"]
    assert reconciliation["mid_chain_record_loss"] == 0
    assert reconciliation["loss_explained"] is True
    assert accounting["records_model"]["retained_plus_dropped_equals_ingested"]
    shutdown = document["shutdown"]
    assert shutdown["requested_under_stream"] is True
    assert shutdown["duration_ms"] <= document["config"]["shutdown_ceiling_ms"]
    teardown = document["teardown_resources"]
    assert teardown["child_processes"] == 0
    assert teardown["child_zombies"] == 0
    checks = {check["id"]: check for check in document["checks"]}
    assert checks["CHECK-VOLUME"]["passed"] is True
    assert checks["CHECK-RECORD-ACCOUNTING"]["passed"] is True
    assert checks["CHECK-BUFFER-BOUND"]["passed"] is True
    assert checks["CHECK-NO-ZOMBIES"]["passed"] is True
    assert checks["CHECK-FD-LEAK"]["passed"] is True
    assert checks["CHECK-SHUTDOWN"]["passed"] is True
    assert checks["CHECK-TASK-TEARDOWN"]["passed"] is True


def test_soak_samples_stay_bounded_with_counted_overflow() -> None:
    document = _run_soak(max_samples=4)
    assert len(document["samples"]) == 4
    assert document["sample_overflow"] > 0
    checks = {check["id"]: check for check in document["checks"]}
    assert checks["CHECK-SAMPLE-BOUND"]["passed"] is True


def test_soak_shutdown_burst_closes_its_own_buffer_accounting() -> None:
    document = _run_soak(shutdown_burst_bytes=LINE_WIDTH * 100)
    burst = document["accounting"]["providers"]["soak-burst"]
    assert burst["kind"] == "burst"
    pre = burst["pre_shutdown"]
    assert (
        pre["retained"] + pre["dropped"] + pre["delivered_records"] == (pre["ingested"])
    )
    assert burst["post_teardown"]["state"] == "STOPPED"


def test_soak_events_record_phase_timeline() -> None:
    document = _run_soak()
    events = [entry["event"] for entry in document["events"]]
    assert "providers_started_by_application" in events
    assert "provider_started" in events
    assert "shutdown_requested" in events
    assert "shutdown_complete" in events
    requested = next(
        entry for entry in document["events"] if entry["event"] == "shutdown_requested"
    )
    assert requested["under_stream"] is True


def test_micro_soak_result_carries_environment_evidence() -> None:
    document = _run_soak()
    environment = document["environment"]
    assert environment["implementation"] == "avui-python"
    assert "time_source" in environment
    assert environment["capabilities"]["rss"] is True
    assert document["mode"] == "developer"


def test_cli_writes_the_captured_run_before_judging_the_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A closed-shape failure is a harness bug; the CLI must still preserve
    # the exact captured evidence on disk and exit with the usage category.
    from avui.testing.soak import __main__ as soak_main

    invalid = {"schema": SCHEMA_ID, "verdict": "pass"}
    result_path = tmp_path / "soak-result.json"

    class _StubRun:
        def __init__(self, config: object) -> None:
            pass

        async def run(self) -> dict[str, object]:
            return dict(invalid)

    monkeypatch.setattr(soak_main, "SoakRun", _StubRun)
    exit_code = soak_main.main(
        ["--mode", "developer", "--quiet", "--result", str(result_path)]
    )
    assert exit_code == soak_main.EXIT_USAGE
    written = json.loads(result_path.read_text(encoding="utf-8"))
    assert written == invalid


# ----------------------------------------------------------------------
# Independent deadline supervision (B01 finding: supervisor starvation)


def _wait_until(predicate: Callable[[], bool], *, timeout_s: float = 5.0) -> None:
    limit = time.monotonic() + timeout_s
    while not predicate():
        if time.monotonic() > limit:
            raise AssertionError("condition was not reached within the timeout")
        time.sleep(0.005)


def test_deadline_watchdog_fires_once_at_the_deadline() -> None:
    clock = {"now": 0.0}
    calls: list[float] = []
    watchdog = DeadlineWatchdog(
        monotonic=lambda: clock["now"], poll_interval_s=0.005
    )
    watchdog.start(1.0, on_exceeded=lambda: calls.append(clock["now"]))
    assert not watchdog.fired
    clock["now"] = 2.0
    _wait_until(lambda: watchdog.fired)
    watchdog.stop()
    assert len(calls) == 1
    assert watchdog.hook_error is None


def test_deadline_watchdog_stays_silent_before_the_deadline() -> None:
    clock = {"now": 0.0}
    calls: list[float] = []
    watchdog = DeadlineWatchdog(
        monotonic=lambda: clock["now"], poll_interval_s=0.005
    )
    watchdog.start(10.0, on_exceeded=lambda: calls.append(clock["now"]))
    clock["now"] = 9.999
    time.sleep(0.05)
    assert not watchdog.fired
    assert calls == []
    watchdog.stop()
    clock["now"] = 10.0
    time.sleep(0.05)
    assert not watchdog.fired  # stopped watchdogs never fire
    watchdog.stop()  # idempotent


def test_deadline_watchdog_records_a_hook_failure_without_raising() -> None:
    clock = {"now": 0.0}

    def broken_hook() -> None:
        raise ValueError("hook failed")

    watchdog = DeadlineWatchdog(
        monotonic=lambda: clock["now"], poll_interval_s=0.005
    )
    watchdog.start(1.0, on_exceeded=broken_hook)
    clock["now"] = 2.0
    _wait_until(lambda: watchdog.fired)
    watchdog.stop()
    assert watchdog.hook_error is not None
    assert "hook failed" in watchdog.hook_error


def test_deadline_watchdog_rejects_invalid_construction() -> None:
    with pytest.raises(TypeError):
        DeadlineWatchdog(monotonic="nope")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        DeadlineWatchdog(monotonic=time.monotonic, poll_interval_s="fast")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        DeadlineWatchdog(monotonic=time.monotonic, poll_interval_s=0.0)
    watchdog = DeadlineWatchdog(monotonic=time.monotonic)
    with pytest.raises(TypeError):
        watchdog.start(1.0, on_exceeded="nope")  # type: ignore[arg-type]
    watchdog.start(time.monotonic() + 3600.0, on_exceeded=lambda: None)
    with pytest.raises(RuntimeError):
        watchdog.start(time.monotonic() + 3600.0, on_exceeded=lambda: None)
    watchdog.stop()


def test_deadline_exceeded_fires_while_the_writer_loop_is_deliberately_starved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The B01 normative-run failure mode, reproduced and repaired.

    The shared-clock saturation task below blocks the event loop in one
    synchronous chunk that jumps the monotonic source past the deadline
    without ever yielding. A supervisor living on that loop cannot run
    its deadline check during the crossing; only the independent
    watchdog thread can observe the exceedance and request the stop.
    """

    from avui.testing.soak import harness as soak_harness

    monkeypatch.setattr(soak_harness, "SAFETY_MARGIN_S", 0.0)
    clock = {"now": 0.0}

    def monotonic() -> float:
        return clock["now"]

    config = SoakConfig.from_json({**MICRO_CONFIG, "soak_window_s": 1.0})
    run = SoakRun(config, monotonic=monotonic)

    async def scenario() -> dict[str, object]:
        async def starve() -> None:
            # Wait until the run actually started and committed its first
            # frame (providers_started_by_application is recorded right
            # after the first frame), then hold the loop across the whole
            # deadline crossing.
            while not run.events:
                await asyncio.sleep(0.005)
            while clock["now"] < 6.0:
                clock["now"] += 0.01
            await asyncio.sleep(0)

        saturation = asyncio.create_task(starve(), name="test:saturation")
        try:
            return await run.run()
        finally:
            await asyncio.wait_for(saturation, timeout=10.0)

    document = asyncio.run(scenario())
    assert validate_result(document) == []
    exceedances = [
        entry for entry in document["events"] if entry["event"] == "deadline_exceeded"
    ]
    assert len(exceedances) == 1
    watchdog_evidence = document["deadline_watchdog"]
    assert watchdog_evidence["independent"] is True
    assert watchdog_evidence["fired"] is True
    assert watchdog_evidence["stop_requested"] is True
    assert watchdog_evidence["hook_error"] is None
    # The deadline is window * SAFETY_WINDOW_FACTOR with the margin patched
    # to zero (4.0 fake seconds here); the exceedance was recorded by the
    # watchdog thread while the sampling loop was still blocked, so it
    # exists at all.
    assert exceedances[0]["elapsed_ms"] >= 4000  # deadline in fake ms
    teardown = document["teardown_resources"]
    assert teardown["child_processes"] == 0
    assert teardown["child_zombies"] == 0
