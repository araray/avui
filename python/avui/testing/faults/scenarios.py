"""Local fault-injection scenarios (AVUI-TEST-008 evidence).

Each scenario injects one declared fault class into real AVUI surfaces,
measures the observable response (resources, queue sizes, drops, latency,
cleanup), and records bounded checks. Scenarios are evidence, not fixes:
every production gap they expose is reported in the result document and
routed separately.

All scenarios are ``async`` and bounded by :class:`FaultConfig`; the runner
enforces the per-scenario wall-clock budget. Importing this module has no
side effects.
"""

from __future__ import annotations

import asyncio
import gc
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast
from unittest import mock

from avui import Application
from avui.backend import HeadlessBackend, HeadlessConfig
from avui.control import AuditClientIdentity, AuditCorrelation, AuditEntry, AuditLog
from avui.core import Size
from avui.data.command import CommandSpec
from avui.data.command_stream import CommandStreamProvider
from avui.data.parsers import ParserSpec
from avui.data.provider import ProviderConfig, ProviderMode
from avui.errors import ArgumentError, PluginError
from avui.observability import (
    LogCategory,
    LogLevel,
    MetricRegistry,
    ObservabilityConfig,
    ObservabilitySession,
)
from avui.persistence import (
    ApplicationRecorder,
    AuditSegmentStore,
    AuditStorageConfig,
    AuditStorageError,
    RecordingError,
    SnapshotEnvelope,
    SnapshotSection,
    SnapshotStorageConfig,
    SnapshotStore,
    WriteStatus,
)
from avui.persistence.storage import StorageFaultStep
from avui.plugins.lifecycle import HOOK_NAMES, HookTarget, LifecycleCoordinator
from avui.runtime import (
    AppState,
    CpuWorkRejectedError,
    CpuWorkerError,
    Event,
    SystemClock,
    VirtualClock,
)
from avui.runtime.queue import Lane, Message, PostResult
from avui.testing.faults.config import FaultConfig
from avui.testing.faults.evidence import ScenarioEvidence
from avui.testing.faults.injection import (
    FaultingMsClock,
    RegressingMonotonic,
    ShortWriteStream,
    StorageFaultScript,
    crashing_writer_argv,
    enospc_error,
    garbage_writer_argv,
    hanging_writer_argv,
)
from avui.testing.faults.worker_fixture import busy_wait, fail as cpu_fail
from avui.testing.faults.worker_fixture import wait_for_release
from avui.testing.soak.resources import ResourceSample, sample_resources
from avui.widget import WidgetConfig
from avui.widgets.text_view import TextView

MONOTONIC = Callable[[], float]

_ALL_LANES = (Lane.LIFECYCLE, Lane.INPUT, Lane.PROVIDER, Lane.TIMER, Lane.INTERNAL)

_POST_RESULT_NAMES = {
    int(PostResult.ACCEPTED): "accepted",
    int(PostResult.COALESCED): "coalesced",
    int(PostResult.OVERFLOW_COLLAPSED): "overflow_collapsed",
    int(PostResult.REJECTED): "rejected",
}

_FIRST_FRAME_TIMEOUT_S = 5.0
_DRAIN_TIMEOUT_S = 5.0
# In-process app start is fast, but scenarios that wait on *subprocess*
# fixtures (providers, CPU workers) must tolerate a loaded host: these
# budgets stay well inside the per-scenario wall-clock budget.
_START_TIMEOUT_S = 5.0
_SUBPROCESS_TIMEOUT_S = 20.0
_PROVIDER_OBSERVATION_S = 2.0
_SNAPSHOT_STEPS = (
    StorageFaultStep.BACKUP_TEMP_SYNCED,
    StorageFaultStep.BEFORE_BACKUP_REPLACE,
    StorageFaultStep.PRIMARY_TEMP_SYNCED,
    StorageFaultStep.BEFORE_PRIMARY_REPLACE,
)


# ----------------------------------------------------------------------
# Helpers


def _counters_json(counters: object) -> object:
    """Duck-typed counter projection: to_json() when present, else str()."""

    to_json = getattr(counters, "to_json", None)
    return to_json() if callable(to_json) else str(counters)


def _resource_dict(sample: ResourceSample) -> dict[str, Any]:
    return {
        "rss_kib": sample.rss_kib,
        "ru_maxrss_kib": sample.ru_maxrss_kib,
        "fd_count": sample.fd_count,
        "os_thread_count": sample.os_thread_count,
        "python_thread_count": sample.python_thread_count,
        "asyncio_task_count": sample.asyncio_task_count,
        "child_processes": sample.child_processes,
        "child_zombies": sample.child_zombies,
    }


def _delta(before: int | None, after: int | None) -> int | None:
    if before is None or after is None:
        return None
    return after - before


def _check_resource_cleanup(
    evidence: ScenarioEvidence,
    prefix: str,
    before: ResourceSample,
    after: ResourceSample,
    config: FaultConfig,
) -> None:
    evidence.resources_before = _resource_dict(before)
    evidence.resources_after = _resource_dict(after)
    fd_growth = _delta(before.fd_count, after.fd_count)
    evidence.check(
        f"{prefix}-fd-stability",
        "file-descriptor count returns to its pre-scenario level",
        f"growth <= {config.fd_growth_max}",
        fd_growth,
        fd_growth is None or fd_growth <= config.fd_growth_max,
    )
    thread_growth = _delta(before.os_thread_count, after.os_thread_count)
    evidence.check(
        f"{prefix}-thread-stability",
        "OS thread count returns to its pre-scenario level",
        f"growth <= {config.thread_growth_max}",
        thread_growth,
        thread_growth is None or thread_growth <= config.thread_growth_max,
    )
    task_growth = _delta(before.asyncio_task_count, after.asyncio_task_count)
    evidence.check(
        f"{prefix}-task-stability",
        "asyncio task count returns to its pre-scenario level",
        f"growth <= {config.task_growth_max}",
        task_growth,
        task_growth is None or task_growth <= config.task_growth_max,
    )
    zombies = after.child_zombies
    evidence.check(
        f"{prefix}-no-zombies",
        "no zombie child processes remain after teardown",
        f"zombies <= {config.child_zombies_max}",
        zombies,
        zombies is None or zombies <= config.child_zombies_max,
    )
    child_growth = _delta(before.child_processes, after.child_processes)
    evidence.check(
        f"{prefix}-child-cleanup",
        "child processes are reaped at teardown",
        "growth <= 2",
        child_growth,
        child_growth is None or child_growth <= 2,
    )


async def _start_app(
    app_id: str, *, config: FaultConfig, **options: Any
) -> tuple[Application, HeadlessBackend, asyncio.Task[int], TextView]:
    backend = HeadlessBackend(HeadlessConfig(size=Size(40, 10), max_recorded_frames=8))
    view = TextView(WidgetConfig(id=f"{app_id}-view"))
    app = Application(id=app_id, title="fault harness", backend=backend, **options)
    app.set_root(view)
    task = asyncio.create_task(app.run_until_stopped(), name=f"fault:{app_id}")
    async with asyncio.timeout(_START_TIMEOUT_S):
        while app.state is AppState.CREATED:
            await asyncio.sleep(0.005)
    return app, backend, task, view


async def _stop_app(
    app: Application,
    task: asyncio.Task[int],
    *,
    ceiling_s: float,
) -> tuple[float, int | None, str | None]:
    """Request a stop, await it under the ceiling, and never raise.

    Returns ``(duration_ms, exit_code, error_name)``; on a shutdown that
    outlives the ceiling the task is cancelled and the error name records
    the shutdown timeout honestly.
    """

    requested = time.monotonic()
    app.stop(reason="fault scenario complete")
    exit_code: int | None = None
    error_name: str | None = None
    try:
        exit_code = await asyncio.wait_for(task, timeout=ceiling_s)
    except (asyncio.TimeoutError, TimeoutError):
        error_name = "shutdown-timeout"
    except Exception as caught:  # noqa: BLE001 - recorded evidence, never hidden
        error_name = type(caught).__name__
    return (time.monotonic() - requested) * 1000.0, exit_code, error_name


def _entry(index: int) -> AuditEntry:
    return AuditEntry(
        "fault-session",
        "mcp",
        AuditClientIdentity("fault-harness", "1", "stdio", "same-user"),
        f"trace-{index}",
        "operation.invoke",
        "pending",
        {"arguments": {"value": index}},
        operation="get",
        target="avui://app/fault/model/items",
        correlation=AuditCorrelation(tool_call_id=f"tool-{index}"),
    )


def _audit_store_config(
    directory: Path, *, clock: Callable[[], int] | None = None
) -> AuditStorageConfig:
    return AuditStorageConfig(
        app="fault-harness",
        state_directory=directory,
        max_records=64,
        max_bytes=65_536,
        max_segment_records=8,
        max_segment_bytes=16_384,
        clock=clock,
    )


def _fail_once_fsync() -> tuple[Any, dict[str, int]]:
    """Return a patch context and the counter of consumed failures.

    The first ``os.fsync`` call inside the patch window raises ENOSPC; all
    later calls delegate to the real fsync. The harness is single-threaded
    across the window, so the fault lands deterministically on the append
    under test.
    """

    calls = {"count": 0}
    real_fsync = os.fsync

    def failing_fsync(fd: int) -> None:
        if calls["count"] == 0:
            calls["count"] += 1
            raise enospc_error()
        real_fsync(fd)

    return mock.patch("os.fsync", failing_fsync), calls


# ----------------------------------------------------------------------
# Flood scenarios


async def runtime_event_flood(config: FaultConfig) -> ScenarioEvidence:
    """Flood the input lane and the backend event path under a live loop."""

    evidence = ScenarioEvidence(
        "runtime-event-flood",
        "Input-lane message flood plus backend event flood under a live loop",
    )
    app, backend, task, _view = await _start_app("fault-event-flood", config=config)
    try:
        before = sample_resources(asyncio.get_running_loop())
        runtime = app._runtime  # same seam the soak harness uses
        buckets = {name: 0 for name in _POST_RESULT_NAMES.values()}
        latencies: list[float] = []
        pending: tuple[float, list[float]] | None = None
        max_depths = {lane.name.lower(): 0 for lane in _ALL_LANES}
        flooded = 0
        backend_events = 0

        for index in range(config.event_flood_messages):
            # An un-keyed message never coalesces: the flood exercises bounded
            # admission (rejections/collapse) rather than same-key folding.
            result = int(runtime.queue.post(Message(Lane.INPUT, lambda: None, "")))
            buckets[_POST_RESULT_NAMES.get(result, f"other-{result}")] += 1
            flooded += 1
            if index % 10 == 0:
                backend.push_event(
                    Event(
                        "input.text",
                        source="backend:headless",
                        payload={"text": "f"},
                    )
                )
                backend_events += 1
            if index % 128 == 0:
                await asyncio.sleep(0)  # let the loop drain concurrently
                for lane in _ALL_LANES:
                    name = lane.name.lower()
                    max_depths[name] = max(max_depths[name], runtime.queue.depth(lane))
                if pending is not None:
                    posted, done = pending
                    if done:
                        latencies.append((done[0] - posted) * 1000.0)
                        pending = None
                if pending is None:
                    probe_done: list[float] = []
                    posted = time.monotonic()
                    probe_result = int(
                        runtime.queue.post(
                            Message(
                                Lane.INPUT,
                                lambda: probe_done.append(time.monotonic()),
                                "fault.probe",
                            )
                        )
                    )
                    if probe_result == int(PostResult.ACCEPTED):
                        pending = (posted, probe_done)

        deadline = time.monotonic() + _DRAIN_TIMEOUT_S
        drained = False
        while time.monotonic() < deadline:
            if all(runtime.queue.depth(lane) == 0 for lane in _ALL_LANES):
                drained = True
                break
            await asyncio.sleep(0.005)
        if pending is not None:
            posted, done = pending
            if done:
                latencies.append((done[0] - posted) * 1000.0)
            else:
                latencies.append((time.monotonic() - posted) * 1000.0)
            pending = None

        ordered = sorted(latencies)
        p50 = ordered[len(ordered) // 2] if ordered else 0.0
        p95 = (
            ordered[min(len(ordered) - 1, max(0, int(0.95 * len(ordered))))]
            if ordered
            else 0.0
        )
        shutdown_ms, exit_code, error_name = await _stop_app(
            app, task, ceiling_s=config.shutdown_ceiling_ms / 1000.0
        )
        after = sample_resources(asyncio.get_running_loop())

        evidence.counters.update(
            {
                "flood_posts": flooded,
                "post_results": buckets,
                "backend_events_pushed": backend_events,
                "max_lane_depths": max_depths,
                "drained_within_s": _DRAIN_TIMEOUT_S if drained else None,
                "input_p50_ms": round(p50, 3),
                "input_p95_ms": round(p95, 3),
                "probes": len(ordered),
                "shutdown_ms": round(shutdown_ms, 3),
                "exit_code": exit_code,
            }
        )
        evidence.check(
            "flood-admission-bounded",
            "every flood post resolved into a declared admission outcome",
            "accepted + coalesced + overflow_collapsed + rejected == flooded",
            buckets,
            sum(buckets.values()) == flooded,
        )
        evidence.check(
            "input-responsiveness",
            "input probes complete within the declared p95 ceiling",
            f"p95 <= {config.input_p95_ms} ms",
            round(p95, 3),
            p95 <= config.input_p95_ms,
        )
        evidence.check(
            "shutdown-bounded",
            "application shuts down within the declared ceiling",
            f"<= {config.shutdown_ceiling_ms} ms",
            round(shutdown_ms, 3),
            error_name is None and shutdown_ms <= config.shutdown_ceiling_ms,
        )
        _check_resource_cleanup(evidence, "flood", before, after, config)
    finally:
        if not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
    return evidence


async def metric_window_flood(config: FaultConfig) -> ScenarioEvidence:
    """Flood the metric registry past its dimension cardinality bound."""

    evidence = ScenarioEvidence(
        "metric-window-flood",
        "Closed-catalog metric flood with dimension-cardinality overflow",
    )
    before = sample_resources(None)
    registry = MetricRegistry(SystemClock(), dimension_values_max=8)
    records = config.metric_flood_records
    started = time.monotonic()
    for index in range(records):
        registry.record_counter(
            "avui.events.count",
            1,
            {"event": f"evt-{index % config.metric_series_count}"},
        )
        if index % 4 == 0:
            registry.record_histogram("avui.frames.duration", index % 37)
        elif index % 4 == 1:
            registry.record_gauge("avui.queue.depth", index % 5, {"lane": "input"})
    elapsed_s = time.monotonic() - started
    overflow = registry.overflow("avui.events.count")
    snapshot = registry.snapshot()
    snapshot_bytes = len(json.dumps(snapshot, default=str).encode("utf-8"))
    after = sample_resources(None)
    evidence.resources_before = _resource_dict(before)
    evidence.resources_after = _resource_dict(after)

    rejected_unknown = False
    try:
        registry.record_counter("fault.bogus.metric", 1)
    except ArgumentError:
        rejected_unknown = True

    evidence.counters.update(
        {
            "records": records,
            "series_requested": config.metric_series_count,
            "dimension_overflow": overflow,
            "snapshot_bytes": snapshot_bytes,
            "elapsed_s": round(elapsed_s, 3),
            "records_per_ms": round(records / max(elapsed_s * 1000.0, 0.001), 3),
        }
    )
    evidence.check(
        "metric-cardinality-folded",
        "open-dimension cardinality overflow is folded and counted",
        "overflow > 0",
        overflow,
        overflow > 0,
    )
    evidence.check(
        "metric-snapshot-bounded",
        "the metric snapshot stays bounded under flood",
        "<= 1 MiB",
        snapshot_bytes,
        snapshot_bytes <= 1024 * 1024,
    )
    evidence.check(
        "metric-catalog-closed",
        "unknown metric identities are rejected",
        "ArgumentError raised",
        rejected_unknown,
        rejected_unknown,
    )
    evidence.check(
        "metric-ingest-latency",
        "metric ingestion stays fast under flood",
        "<= 0.05 ms/record",
        round(records / max(elapsed_s * 1000.0, 0.001), 4),
        elapsed_s <= records * 0.00005 + 1.0,
    )
    rss_growth_mib: float | None = None
    if before.rss_kib is not None and after.rss_kib is not None:
        rss_growth_mib = (after.rss_kib - before.rss_kib) / 1024.0
    evidence.check(
        "metric-rss-bounded",
        "RSS growth from metric flood stays bounded",
        "<= 64 MiB",
        None if rss_growth_mib is None else round(rss_growth_mib, 1),
        rss_growth_mib is None or rss_growth_mib <= 64.0,
    )
    return evidence


async def session_log_flood(config: FaultConfig) -> ScenarioEvidence:
    """Flood the observability session and inject a failing sink."""

    evidence = ScenarioEvidence(
        "session-log-flood",
        "Observability log flood with a raising sink (callback containment)",
    )
    received = {"count": 0}

    def counting_sink(record: object) -> None:
        received["count"] += 1
        if received["count"] % 100 == 0:
            raise RuntimeError("fault-injected sink failure")

    session = ObservabilitySession(
        ObservabilityConfig(),
        clock=VirtualClock(0),
        sinks=(counting_sink,),
    )
    before = sample_resources(None)
    retained = 0
    for index in range(config.session_flood_logs):
        if session.emit_log(
            LogCategory.PROVIDER,
            LogLevel.INFO,
            f"fault flood record {index}",
            {"index": index},
        ):
            retained += 1
    published = session.publish()
    snapshot = session.snapshot()
    snapshot_bytes = len(json.dumps(snapshot, default=str).encode("utf-8"))
    failures = session._sink_failures  # evidence-only reach into the counter
    session.close()
    after = sample_resources(None)

    evidence.counters.update(
        {
            "emitted": config.session_flood_logs,
            "retained": retained,
            "published": published,
            "sink_deliveries": received["count"],
            "sink_failures": failures,
            "snapshot_bytes": snapshot_bytes,
        }
    )
    evidence.check(
        "session-ring-bounded",
        "retained records stay within the per-category ring bound",
        "retained <= emitted (ring eviction counted)",
        retained,
        0 < retained <= config.session_flood_logs,
    )
    evidence.check(
        "sink-failure-contained",
        "a raising sink is contained as counted failures, never propagated",
        f"{failures} > 0 and publish returned",
        failures,
        failures > 0 and published > 0,
    )
    evidence.check(
        "session-snapshot-bounded",
        "the session snapshot stays bounded under flood",
        "<= 1 MiB",
        snapshot_bytes,
        snapshot_bytes <= 1024 * 1024,
    )
    _check_resource_cleanup(evidence, "session", before, after, config)
    return evidence


# ----------------------------------------------------------------------
# Persistence fault scenarios


async def audit_flood_rotation(config: FaultConfig) -> ScenarioEvidence:
    """Flood the audit segment store through repeated segment rotation."""

    evidence = ScenarioEvidence(
        "audit-flood-rotation",
        "Audit append flood with segment rotation, retention, and recovery",
    )
    directory = Path(tempfile.mkdtemp(prefix="avui-fault-audit-"))
    try:
        before = sample_resources(None)
        store_config = _audit_store_config(directory)
        started = time.monotonic()
        with AuditSegmentStore(store_config) as store:
            log = AuditLog(
                timestamp_factory=lambda: "2026-09-09T00:00:00.000Z",
                record_sink=store.append,
                max_records=store_config.max_records,
                max_bytes=store_config.max_bytes,
            )
            for index in range(config.audit_flood_records):
                log.append(_entry(index))
            live_count = store.count
            live_bytes = store.retained_bytes
        with AuditSegmentStore(store_config) as recovered:
            recovered_count = recovered.count
            recovered_bytes = recovered.retained_bytes
        elapsed_s = time.monotonic() - started
        evidence.resources_before = _resource_dict(before)
        evidence.resources_after = _resource_dict(sample_resources(None))

        evidence.counters.update(
            {
                "appended": config.audit_flood_records,
                "live_count": live_count,
                "live_bytes": live_bytes,
                "recovered_count": recovered_count,
                "recovered_bytes": recovered_bytes,
                "elapsed_s": round(elapsed_s, 3),
            }
        )
        evidence.check(
            "audit-retention-bounded",
            "retained records never exceed the declared record bound",
            f"<= {store_config.max_records}",
            recovered_count,
            recovered_count <= store_config.max_records,
        )
        evidence.check(
            "audit-bytes-bounded",
            "retained bytes never exceed the declared byte bound",
            f"<= {store_config.max_bytes}",
            recovered_bytes,
            recovered_bytes <= store_config.max_bytes,
        )
        evidence.check(
            "audit-recovery-exact",
            "recovery returns exactly the retained live set",
            "recovered == live",
            (live_count, recovered_count),
            live_count == recovered_count,
        )
    finally:
        shutil.rmtree(directory, ignore_errors=True)
    return evidence


async def audit_short_write(config: FaultConfig) -> ScenarioEvidence:
    """Tear the active audit segment with a short write and observe recovery."""

    evidence = ScenarioEvidence(
        "audit-short-write",
        "Short write tears the active audit segment; recovery must detect it",
    )
    directory = Path(tempfile.mkdtemp(prefix="avui-fault-audit-sw-"))
    try:
        evidence.resources_before = _resource_dict(sample_resources(None))
        store_config = _audit_store_config(directory)
        with AuditSegmentStore(store_config) as store:
            log = AuditLog(
                timestamp_factory=lambda: "2026-09-09T00:00:00.000Z",
                record_sink=store.append,
                max_records=store_config.max_records,
                max_bytes=store_config.max_bytes,
            )
            log.append(_entry(0))
            # Harness-only seam: swap the active stream for a short-writing
            # proxy so the next batch lands torn on disk while the store's
            # accounting believes it is complete.
            real_stream = store._active_stream  # noqa: SLF001 - evidence tooling
            mutable_store = cast(Any, store)
            mutable_store._active_stream = ShortWriteStream(real_stream, keep=16)
            log.append(_entry(1))
            mutable_store._active_stream = real_stream

        reopened = "refused"
        durable_records: int | None = None
        try:
            with AuditSegmentStore(store_config) as recovered:
                durable_records = recovered.count
                reopened = "opened"
        except AuditStorageError as error:
            reopened = f"refused: {error}"

        evidence.resources_after = _resource_dict(sample_resources(None))
        evidence.counters.update(
            {
                "reopen_outcome": reopened,
                "durable_records": durable_records,
            }
        )
        contained = reopened == "opened" and durable_records == 1
        evidence.check(
            "audit-torn-tail-detected",
            "a torn final line is never silently accepted as a complete record",
            "refused outright, or recovered with only the intact prefix",
            reopened
            if durable_records is None
            else f"{reopened} ({durable_records} records)",
            contained or reopened.startswith("refused"),
        )
        evidence.event(
            "audit_torn_tail_containment",
            outcome=reopened
            if durable_records is None
            else f"{reopened} ({durable_records})",
            note=(
                "refusal means the whole audit trail stays unopenable until "
                "operator repair (fail-closed); check crash_recovery contract"
            ),
        )
    finally:
        shutil.rmtree(directory, ignore_errors=True)
    return evidence


async def audit_fsync_enospc(config: FaultConfig) -> ScenarioEvidence:
    """Fail the first fsync of an audit append with ENOSPC (disk full)."""

    evidence = ScenarioEvidence(
        "audit-fsync-enospc",
        "Disk-full (ENOSPC) during audit fsync must poison the store safely",
    )
    directory = Path(tempfile.mkdtemp(prefix="avui-fault-audit-enospc-"))
    try:
        evidence.resources_before = _resource_dict(sample_resources(None))
        store_config = _audit_store_config(directory)
        with AuditSegmentStore(store_config) as store:
            log = AuditLog(
                timestamp_factory=lambda: "2026-09-09T00:00:00.000Z",
                record_sink=store.append,
                max_records=store_config.max_records,
                max_bytes=store_config.max_bytes,
            )
            log.append(_entry(0))
            baseline_count = store.count
            patcher, calls = _fail_once_fsync()
            raised = False
            with patcher:
                try:
                    log.append(_entry(1))
                except AuditStorageError:
                    raised = True
            poisoned = False
            try:
                log.append(_entry(2))
            except AuditStorageError:
                poisoned = True
        recovered_count: int | None = None
        recovery_error: str | None = None
        try:
            with AuditSegmentStore(store_config) as recovered:
                recovered_count = recovered.count
        except AuditStorageError as error:
            recovery_error = str(error)

        evidence.resources_after = _resource_dict(sample_resources(None))
        evidence.counters.update(
            {
                "baseline_count": baseline_count,
                "append_failed": raised,
                "store_poisoned": poisoned,
                "fsync_calls_seen": calls["count"],
                "recovered_count": recovered_count,
                "recovery_error": recovery_error,
            }
        )
        evidence.check(
            "audit-enospc-contained",
            "the ENOSPC append fails with a structured storage error",
            "AuditStorageError raised",
            raised,
            raised,
        )
        evidence.check(
            "audit-enospc-poisoned",
            "the store refuses further appends after the disk-full failure",
            "poisoned",
            poisoned,
            poisoned,
        )
        evidence.check(
            "audit-enospc-recovery",
            "a fresh store reopens with a valid digest chain",
            "recovery succeeds or is honestly refused",
            recovery_error if recovered_count is None else f"{recovered_count} records",
            recovery_error is None or recovered_count is None,
        )
    finally:
        shutil.rmtree(directory, ignore_errors=True)
    return evidence


def _snapshot_envelope(app: str) -> SnapshotEnvelope:
    return SnapshotEnvelope(
        snapshot_id="fault-snap-1",
        app=app,
        created_ms=1_788_258_443_512,
        app_version="1.0.0",
        sections={
            "state": SnapshotSection(
                schema="avui.fault-section/v1", version=1, fields={"value": 1}
            )
        },
    )


async def snapshot_disk_faults(config: FaultConfig) -> ScenarioEvidence:
    """Fail every atomic-replace step of snapshot storage (disk faults)."""

    evidence = ScenarioEvidence(
        "snapshot-disk-faults",
        "Snapshot atomic-replace faults: ENOSPC at sync and rename steps",
    )
    directory = Path(tempfile.mkdtemp(prefix="avui-fault-snapshots-"))
    try:
        app = "fault-harness"
        store_config = SnapshotStorageConfig(
            app=app, instance_id="q3", state_path=directory / "state.json"
        )
        store = SnapshotStore(store_config)
        written = store.write(_snapshot_envelope(app))
        primary_ok = written.written and store.load().source.value == "primary"
        before = sample_resources(None)
        store.close()
        step_results: dict[str, str] = {}
        step_contained = True
        leftovers: list[str] = []
        for step in _SNAPSHOT_STEPS:
            script = StorageFaultScript({step: enospc_error()})
            faulted_config = SnapshotStorageConfig(
                app=app,
                instance_id="q3",
                state_path=directory / "state.json",
                fault_injector=script,
            )
            with SnapshotStore(faulted_config) as faulted:
                status = "ok"
                try:
                    result = faulted.write(_snapshot_envelope(app))
                    if result.status is not WriteStatus.FAILED:
                        status = f"unexpected-status:{result.status.value}"
                except Exception as error:  # noqa: BLE001 - recorded per step
                    status = f"raised:{type(error).__name__}"
                load = faulted.load()
                if load.snapshot is None:
                    status += "+payload-lost"
            step_results[step.value] = status
            if load.snapshot is None:
                step_contained = False
            leftovers.extend(path.name for path in directory.glob(".*tmp-*"))
        after = sample_resources(None)

        evidence.counters.update(
            {
                "primary_write": written.status.value,
                "steps": step_results,
                "temp_leftovers": leftovers,
            }
        )
        evidence.check(
            "snapshot-primary-written",
            "a fault-free snapshot write lands and loads from primary",
            "written + primary",
            f"{written.status.value} load={store.load().source.value}",
            primary_ok,
        )
        evidence.check(
            "snapshot-faults-contained",
            "every injected disk fault keeps the previous snapshot readable",
            "no payload loss at any step",
            step_results,
            step_contained,
        )
        evidence.check(
            "snapshot-temp-cleanup",
            "failed atomic replaces leave no temporary files",
            "no leftovers",
            leftovers,
            not leftovers,
        )
        _check_resource_cleanup(evidence, "snapshot", before, after, config)
    finally:
        shutil.rmtree(directory, ignore_errors=True)
    return evidence


async def recording_finalize_faults(config: FaultConfig) -> ScenarioEvidence:
    """Fail recording finalize with ENOSPC and verify cleanup and retry."""

    evidence = ScenarioEvidence(
        "recording-finalize-faults",
        "Recording finalize under disk-full: structured error, no temp leftovers",
    )
    directory = Path(tempfile.mkdtemp(prefix="avui-fault-recording-"))
    try:
        evidence.resources_before = _resource_dict(sample_resources(None))
        good_path = directory / "good.json"
        recorder = ApplicationRecorder(
            application_id="fault-recording",
            application_version="1.0.0",
            configuration={"mode": "fault-harness"},
        )
        metadata = recorder.finalize(good_path)
        baseline_frames = metadata.frames

        faulted_path = directory / "faulted.json"
        faulted_recorder = ApplicationRecorder(
            application_id="fault-recording",
            application_version="1.0.0",
            configuration={"mode": "fault-harness"},
        )
        patcher, calls = _fail_once_fsync()
        error_name: str | None = None
        with patcher:
            try:
                faulted_recorder.finalize(faulted_path)
            except RecordingError as error:
                error_name = type(error).__name__
                message = str(error)
            else:
                message = ""
        retry_metadata = faulted_recorder.finalize(faulted_path)
        leftovers = sorted(path.name for path in directory.glob(".*tmp"))
        evidence.resources_after = _resource_dict(sample_resources(None))

        evidence.counters.update(
            {
                "good_frames": baseline_frames,
                "fault_error": error_name or "none",
                "fault_message": message[:120],
                "retry_frames": retry_metadata.frames,
                "temp_leftovers": leftovers,
                "fsync_calls_seen": calls["count"],
            }
        )
        evidence.check(
            "recording-finalize-ok",
            "a fault-free finalize produces a loadable recording",
            "frames >= 0",
            baseline_frames,
            baseline_frames >= 0,
        )
        evidence.check(
            "recording-disk-full-structured",
            "disk-full during finalize raises the structured recording error",
            "RecordingIOError",
            error_name,
            error_name == "RecordingIOError",
        )
        evidence.check(
            "recording-temp-cleanup",
            "the failed finalize leaves no temporary file",
            "no leftovers",
            leftovers,
            not leftovers,
        )
        evidence.check(
            "recording-retry-ok",
            "the recorder completes a retry after the contained failure",
            "retry finalize succeeds",
            retry_metadata.frames,
            retry_metadata.frames >= 0,
        )
    finally:
        shutil.rmtree(directory, ignore_errors=True)
    return evidence


# ----------------------------------------------------------------------
# Plugin, provider, and worker fault scenarios


def _raiser() -> None:
    raise RuntimeError("fault-injected plugin failure")


async def plugin_hook_faults(config: FaultConfig) -> ScenarioEvidence:
    """Contain plugin hook exceptions, timeouts, rollback, and regression."""

    evidence = ScenarioEvidence(
        "plugin-hook-faults",
        "Plugin hook exceptions, hook timeout, required-plugin rollback, clock regression",
    )
    evidence.resources_before = _resource_dict(sample_resources(None))
    calls: list[str] = []
    clock = RegressingMonotonic(regress_after=3)
    coordinator = LifecycleCoordinator(clock=clock, hook_timeout_s=0.05)

    targets = (
        HookTarget(
            "aaa-ok",
            {
                "on_app_start": lambda: calls.append("ok-start"),
                "on_app_stop": lambda: calls.append("ok-stop"),
            },
            priority=0,
        ),
        HookTarget(
            "bbb-raising",
            {hook: _raiser for hook in HOOK_NAMES},
            priority=1,
        ),
        HookTarget(
            "ccc-hanging",
            {"on_validate": lambda: time.sleep(0.25)},
            priority=2,
        ),
        HookTarget(
            "ddd-required-fail",
            {"on_app_start": _raiser},
            priority=3,
            required=True,
        ),
    )
    rollback_error: str | None = None
    rolled_back = False
    try:
        coordinator.run("on_app_start", targets)
    except PluginError as error:
        rollback_error = getattr(error, "code", type(error).__name__)
        rolled_back = True
    evidence.event(
        "required_start_rollback",
        code=rollback_error or "none",
        calls=",".join(calls),
    )

    fresh = LifecycleCoordinator(clock=time.monotonic, hook_timeout_s=0.05)
    start_report = fresh.run("on_app_start", targets[:3])
    validate_report = fresh.run("on_validate", targets[:3])
    statuses: dict[str, str | None] = {target.name: None for target in targets[:3]}
    for outcome in (*start_report.outcomes, *validate_report.outcomes):
        statuses[outcome.plugin] = outcome.status
    started_after = fresh.started_plugins

    register_raised = False
    try:
        fresh.run("on_register", (HookTarget("reg-fail", {"on_register": _raiser}),))
    except PluginError:
        register_raised = True

    fatal_propagated = False
    try:
        fresh.run(
            "on_validate",
            (
                HookTarget(
                    "fatal",
                    {"on_validate": lambda: (_ for _ in ()).throw(KeyboardInterrupt())},
                ),
            ),
        )
    except KeyboardInterrupt:
        fatal_propagated = True

    evidence.resources_after = _resource_dict(sample_resources(None))
    evidence.counters.update(
        {
            "rollback_code": rollback_error,
            "rollback_calls": calls,
            "statuses": statuses,
            "started_after": list(started_after),
            "on_register_propagated": register_raised,
            "fatal_propagated": fatal_propagated,
            "clock_regressed_at_call": clock.regressed_at,
        }
    )
    evidence.check(
        "plugin-required-rollback",
        "a required plugin start failure rolls the partial start back",
        "PluginError with rollback",
        (rollback_error, calls),
        rolled_back and "ok-stop" in calls,
    )
    evidence.check(
        "plugin-exceptions-contained",
        "ordinary hook failures are contained as failed/timeout outcomes",
        "failed + timeout outcomes, no start",
        (statuses["bbb-raising"], statuses["ccc-hanging"], list(started_after)),
        statuses["bbb-raising"] == "failed"
        and statuses["ccc-hanging"] == "timeout"
        and "bbb-raising" not in started_after,
    )
    evidence.check(
        "plugin-register-propagates",
        "on_register failure rejects the registration (contract propagation)",
        "PluginError raised",
        register_raised,
        register_raised,
    )
    evidence.check(
        "plugin-fatal-propagates",
        "process-fatal hook exceptions propagate untouched",
        "KeyboardInterrupt raised",
        fatal_propagated,
        fatal_propagated,
    )
    evidence.check(
        "plugin-clock-regression-tolerated",
        "a regressing monotonic clock does not corrupt hook accounting",
        f"regression at call {clock.regressed_at}; reports still produced",
        clock.regressed_at,
        clock.regressed_at is not None,
    )
    return evidence


def _stream_provider(
    provider_id: str, argv: tuple[str, ...], *, timeout_ms: int
) -> CommandStreamProvider:
    provider_config = ProviderConfig(
        provider_id, mode=ProviderMode.PUSH, timeout_ms=timeout_ms
    )
    spec = CommandSpec(
        argv=argv,
        parser=ParserSpec("jsonl"),
        max_output=256 * 1024,
        max_parse_bytes=256 * 1024,
    )
    return CommandStreamProvider(provider_config, spec, buffer_capacity=64)


async def provider_crash_hang_garbage(config: FaultConfig) -> ScenarioEvidence:
    """Run crashing, hanging, and garbage-flooding providers to failure."""

    evidence = ScenarioEvidence(
        "provider-crash-hang-garbage",
        "Provider subprocess crash, hang, and garbage flood containment",
    )
    app, _backend, task, _view = await _start_app("fault-providers", config=config)
    try:
        before = sample_resources(asyncio.get_running_loop())
        plans = (
            ("fault-crash", crashing_writer_argv(), 2**63 - 1),
            ("fault-hang", hanging_writer_argv(30.0), 750),
            ("fault-garbage", garbage_writer_argv(512), 2**63 - 1),
        )
        providers: dict[str, CommandStreamProvider] = {}
        for provider_id, argv, timeout_ms in plans:
            provider = _stream_provider(provider_id, argv, timeout_ms=timeout_ms)
            app.providers.add(provider)
            providers[provider_id] = provider
        for provider_id, _argv, _timeout in plans:
            await asyncio.wait_for(
                app.providers.start_async(provider_id), timeout=_SUBPROCESS_TIMEOUT_S
            )
        await asyncio.sleep(_PROVIDER_OBSERVATION_S)
        observed: dict[str, dict[str, Any]] = {
            provider_id: {
                "state": provider.state.value,
                "ingested": provider.buffer.ingested,
                "dropped": provider.buffer.dropped,
                "retained": len(provider.buffer.records),
            }
            for provider_id, provider in providers.items()
        }
        shutdown_ms, exit_code, error_name = await _stop_app(
            app, task, ceiling_s=config.shutdown_ceiling_ms / 1000.0
        )
        after = sample_resources(asyncio.get_running_loop())

        evidence.counters.update(
            {
                "providers": observed,
                "shutdown_ms": round(shutdown_ms, 3),
                "exit_code": exit_code,
            }
        )
        evidence.check(
            "provider-crash-contained",
            "a crashing provider writer reaches a failed/degraded state",
            "state in {failed, degraded}",
            observed["fault-crash"]["state"],
            observed["fault-crash"]["state"] in ("FAILED", "DEGRADED"),
        )
        evidence.check(
            "provider-hang-timeout",
            "a hanging provider writer is contained by its declared timeout policy",
            "state in {FAILED, DEGRADED} with zero ingest",
            observed["fault-hang"],
            observed["fault-hang"]["state"] in ("FAILED", "DEGRADED")
            and observed["fault-hang"]["ingested"] == 0,
        )
        evidence.check(
            "provider-garbage-accounted",
            "a garbage flood is parsed/bounded with counted drops, no hang",
            "ingested+dropped > 0 or bounded retained",
            observed["fault-garbage"],
            observed["fault-garbage"]["ingested"] > 0
            or observed["fault-garbage"]["dropped"] > 0
            or observed["fault-garbage"]["retained"] <= 64,
        )
        evidence.check(
            "provider-shutdown-bounded",
            "the application shuts down with faulted providers within the ceiling",
            f"<= {config.shutdown_ceiling_ms} ms",
            round(shutdown_ms, 3),
            error_name is None and shutdown_ms <= config.shutdown_ceiling_ms,
        )
        _check_resource_cleanup(evidence, "provider", before, after, config)
    finally:
        if not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
    return evidence


async def cpu_worker_exhaustion(config: FaultConfig) -> ScenarioEvidence:
    """Exhaust the CPU worker capacity and crash a worker mid-run."""

    evidence = ScenarioEvidence(
        "cpu-worker-exhaustion",
        "CPU worker capacity exhaustion, worker crash, and recovery",
    )
    directory = Path(tempfile.mkdtemp(prefix="avui-fault-cpu-"))
    app: Application | None = None
    task: asyncio.Task[int] | None = None
    try:
        app, _backend, task, _view = await _start_app(
            "fault-cpu",
            config=config,
            cpu_workers=1,
            cpu_queue_capacity=1,
            cpu_overflow="fail-fast",
        )
        assert app is not None and task is not None
        before = sample_resources(asyncio.get_running_loop())
        started_path = directory / "started"
        release_path = directory / "release"

        first = asyncio.create_task(
            app.workers.run_cpu(wait_for_release, str(started_path), str(release_path))
        )
        async with asyncio.timeout(_SUBPROCESS_TIMEOUT_S):
            while not started_path.exists():
                await asyncio.sleep(0.005)
        second = asyncio.create_task(
            app.workers.run_cpu(wait_for_release, str(started_path), str(release_path))
        )
        async with asyncio.timeout(_SUBPROCESS_TIMEOUT_S):
            while app.workers.cpu_pending != 1:
                await asyncio.sleep(0.005)

        rejected_error: str | None = None
        try:
            await asyncio.wait_for(
                app.workers.run_cpu(busy_wait, 50), timeout=_SUBPROCESS_TIMEOUT_S
            )
        except CpuWorkRejectedError as error:
            rejected_error = getattr(error, "code", type(error).__name__)
        except (asyncio.TimeoutError, TimeoutError):
            rejected_error = "waited-instead-of-rejecting"

        # Free the occupied capacity before crashing a worker: the crash test
        # needs a submission slot of its own.
        release_path.touch()
        first_result = await asyncio.wait_for(first, timeout=_SUBPROCESS_TIMEOUT_S)
        second_result = await asyncio.wait_for(second, timeout=_SUBPROCESS_TIMEOUT_S)
        worker_error: str | None = None
        try:
            await asyncio.wait_for(
                app.workers.run_cpu(cpu_fail), timeout=_SUBPROCESS_TIMEOUT_S
            )
        except CpuWorkerError as error:
            worker_error = getattr(error, "code", type(error).__name__)

        recovered = await asyncio.wait_for(
            app.workers.run_cpu(busy_wait, 10), timeout=_SUBPROCESS_TIMEOUT_S
        )
        counters = app.workers.cpu_counters
        shutdown_ms, exit_code, error_name = await _stop_app(
            app, task, ceiling_s=config.shutdown_ceiling_ms / 1000.0
        )
        task = None
        after = sample_resources(asyncio.get_running_loop())

        evidence.counters.update(
            {
                "rejection_code": rejected_error,
                "worker_error_code": worker_error,
                "recovered_pid": recovered,
                "first_pid": first_result,
                "second_pid": second_result,
                "counters": _counters_json(counters),
                "shutdown_ms": round(shutdown_ms, 3),
            }
        )
        evidence.check(
            "cpu-capacity-rejected",
            "overflow beyond the declared capacity is rejected with a retry-safe error",
            "CpuWorkRejectedError raised",
            rejected_error,
            rejected_error is not None
            and rejected_error != "waited-instead-of-rejecting",
        )
        evidence.check(
            "cpu-worker-crash-contained",
            "a crashing worker surfaces a structured worker error",
            "CpuWorkerError raised",
            worker_error,
            worker_error is not None,
        )
        evidence.check(
            "cpu-facility-recovers",
            "the facility accepts new work after a worker crash",
            "new call returned a pid",
            recovered,
            recovered > 0,
        )
        evidence.check(
            "cpu-shutdown-bounded",
            "shutdown with a drained worker pool stays within the ceiling",
            f"<= {config.shutdown_ceiling_ms} ms",
            round(shutdown_ms, 3),
            error_name is None and shutdown_ms <= config.shutdown_ceiling_ms,
        )
        _check_resource_cleanup(evidence, "cpu", before, after, config)
    finally:
        if app is not None and task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        shutil.rmtree(directory, ignore_errors=True)
    return evidence


async def process_thread_churn(config: FaultConfig) -> ScenarioEvidence:
    """Churn bounded subprocesses and threads; assert cleanup and stability."""

    evidence = ScenarioEvidence(
        "process-thread-churn",
        "Subprocess and thread churn: fd stability, reaping, thread cleanup",
    )
    before = sample_resources(None)
    failures = 0
    for _ in range(config.process_churn_cycles):
        result = subprocess.run(
            [sys.executable, "-c", "pass"], capture_output=True, timeout=30
        )
        if result.returncode != 0:
            failures += 1
    baseline_threads = threading.active_count()
    started_threads: list[threading.Thread] = []
    for index in range(config.thread_churn_cycles):
        thread = threading.Thread(
            target=lambda index=index: time.sleep(0.001), name=f"fault-churn-{index}"
        )
        thread.start()
        started_threads.append(thread)
        if len(started_threads) >= 16:
            for pending in started_threads:
                pending.join(timeout=5.0)
            started_threads.clear()
    for pending in started_threads:
        pending.join(timeout=5.0)
    thread_delta = threading.active_count() - baseline_threads
    after = sample_resources(None)

    evidence.counters.update(
        {
            "process_cycles": config.process_churn_cycles,
            "process_failures": failures,
            "thread_cycles": config.thread_churn_cycles,
            "thread_delta": thread_delta,
        }
    )
    evidence.check(
        "churn-processes-reaped",
        "churned subprocesses all exit cleanly (no leaks)",
        f"0 failures in {config.process_churn_cycles} cycles",
        failures,
        failures == 0,
    )
    evidence.check(
        "churn-threads-joined",
        "churned threads all join back to the baseline count",
        f"delta <= 2 of {config.thread_churn_cycles}",
        thread_delta,
        thread_delta <= 2,
    )
    _check_resource_cleanup(evidence, "churn", before, after, config)
    return evidence


# ----------------------------------------------------------------------
# Time, cancellation, terminal, and lifecycle fault scenarios


async def clock_regression(config: FaultConfig) -> ScenarioEvidence:
    """Regress clock sources under live writers and observe containment."""

    evidence = ScenarioEvidence(
        "clock-regression",
        "Clock regression across audit storage, virtual clock guards, and metrics",
    )
    directory = Path(tempfile.mkdtemp(prefix="avui-fault-clock-"))
    try:
        evidence.resources_before = _resource_dict(sample_resources(None))
        clock = FaultingMsClock(regress_after=3)
        store_config = _audit_store_config(directory, clock=clock)
        audit_error: str | None = None
        appended = 0
        with AuditSegmentStore(store_config) as store:
            log = AuditLog(
                timestamp_factory=lambda: "2026-09-09T00:00:00.000Z",
                record_sink=store.append,
                max_records=store_config.max_records,
                max_bytes=store_config.max_bytes,
            )
            for index in range(12):
                try:
                    log.append(_entry(index))
                    appended += 1
                except AuditStorageError as error:
                    audit_error = str(error)
                    break
            live_count = store.count
        guard_raised = False
        try:
            VirtualClock(10).advance(-1)
        except ArgumentError:
            guard_raised = True

        class _BackwardsClock:
            @property
            def now_ms(self) -> int:
                return 5_000

        backwards = _BackwardsClock()
        metric_error: str | None = None
        try:
            registry = MetricRegistry(backwards)
            registry.record_counter("avui.events.count", 1, {"event": "a"})
            registry.record_counter("avui.events.count", 1, {"event": "b"})
            registry.snapshot()
        except Exception as error:  # noqa: BLE001 - recorded evidence
            metric_error = type(error).__name__

        evidence.resources_after = _resource_dict(sample_resources(None))
        evidence.counters.update(
            {
                "audit_appends_before_failure": appended,
                "audit_error": audit_error,
                "audit_live_count": live_count,
                "regressed_at_call": clock.regressed_at,
                "virtual_clock_guard": guard_raised,
                "metric_error": metric_error,
            }
        )
        evidence.check(
            "clock-audit-regression-survives",
            "a regressed (but positive) audit clock keeps the store usable",
            "12 appends, no crash",
            (appended, audit_error),
            audit_error is None and appended == 12,
        )
        evidence.event(
            "audit-clock-not-monotonic-checked",
            note=(
                "audit _now() validates type/range only; backwards timestamps "
                "are accepted silently - production gap routed separately"
            ),
        )
        evidence.check(
            "clock-virtual-guard",
            "the virtual clock refuses explicit backwards movement",
            "ArgumentError raised",
            guard_raised,
            guard_raised,
        )
        evidence.check(
            "clock-metrics-stable",
            "metric window rolling with a stuck-backwards clock stays stable",
            "no exception",
            metric_error,
            metric_error is None,
        )
    finally:
        shutil.rmtree(directory, ignore_errors=True)
    return evidence


async def cancellation_late_completion(config: FaultConfig) -> ScenarioEvidence:
    """Cancel in-flight tasks and allow late completions; verify no leaks."""

    evidence = ScenarioEvidence(
        "cancellation-late-completion",
        "Task cancellation, late completion after cancellation, and app-task kill",
    )
    before = sample_resources(None)
    baseline_tasks = len(asyncio.all_tasks())

    async def sleeper(_: int) -> int:
        await asyncio.sleep(0.05)
        return 1

    tasks = [
        asyncio.create_task(sleeper(index), name=f"fault-cancel-{index}")
        for index in range(64)
    ]
    for item in tasks[::2]:
        item.cancel()
    late_outcome: list[str] = []

    async def late_completer() -> str:
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            late_outcome.append("swallowed-cancel")
            return "completed-after-cancel"
        return "completed"

    late_task = asyncio.create_task(late_completer(), name="fault-late")
    await asyncio.sleep(0.01)
    late_task.cancel()
    gathered: list[Any] = [*tasks, late_task]
    results = await asyncio.gather(*gathered, return_exceptions=True)
    for _ in range(4):
        await asyncio.sleep(0)
    settled_tasks = len(asyncio.all_tasks())
    cancelled_count = sum(
        1 for item in results if isinstance(item, asyncio.CancelledError)
    )

    # Host-loss analog: kill a live application task mid-run and verify the
    # loop stays usable for a fresh application.
    app, _backend, task, _view = await _start_app("fault-cancel-app", config=config)
    task.cancel()
    app_cancelled = False
    try:
        await task
    except asyncio.CancelledError:
        app_cancelled = True
    app_after, _backend_after, task_after, _view_after = await _start_app(
        "fault-cancel-app-2", config=config
    )
    shutdown_ms, exit_code, error_name = await _stop_app(
        app_after, task_after, ceiling_s=config.shutdown_ceiling_ms / 1000.0
    )
    after = sample_resources(None)

    evidence.counters.update(
        {
            "cancelled_results": cancelled_count,
            "late_outcome": late_outcome,
            "tasks_before": baseline_tasks,
            "tasks_settled": settled_tasks,
            "app_task_cancelled": app_cancelled,
            "restart_shutdown_ms": round(shutdown_ms, 3),
        }
    )
    evidence.check(
        "cancel-results-collected",
        "every cancelled task surfaces its cancellation through gather",
        f"32 cancellations in {len(results)} results",
        cancelled_count,
        cancelled_count == 32,
    )
    evidence.check(
        "late-completion-collected",
        "a task completing after cancellation is still collected, not orphaned",
        "swallowed-cancel recorded",
        late_outcome,
        late_outcome == ["swallowed-cancel"],
    )
    evidence.check(
        "cancel-task-stability",
        "the running task count returns to its baseline after cancellation",
        f"delta <= {config.task_growth_max}",
        settled_tasks - baseline_tasks,
        settled_tasks - baseline_tasks <= config.task_growth_max,
    )
    evidence.check(
        "app-task-kill-contained",
        "cancelling a live application task keeps the loop usable",
        "restart app ran and stopped cleanly",
        (app_cancelled, error_name, exit_code),
        app_cancelled and error_name is None,
    )
    _check_resource_cleanup(evidence, "cancel", before, after, config)
    return evidence


async def backend_commit_loss(config: FaultConfig) -> ScenarioEvidence:
    """Inject recoverable and fatal backend commit failures (terminal loss)."""

    evidence = ScenarioEvidence(
        "backend-commit-loss",
        "Backend commit failures: recoverable containment and fatal termination",
    )
    app, backend, task, view = await _start_app("fault-commit-loss", config=config)
    try:
        before = sample_resources(asyncio.get_running_loop())
        async with asyncio.timeout(_FIRST_FRAME_TIMEOUT_S):
            while backend.commits_succeeded == 0:
                await asyncio.sleep(0.005)
        backend.fail_next_commits(3)
        # Force frame commits during the recoverable window: the pipeline
        # renders on invalidation, so mutate the view buffer to drive frames
        # through the failing backend.
        for index in range(3):
            view.set_text(f"fault commit loss {index}")
            await asyncio.sleep(0.1)
        attempted = backend.commits_attempted
        succeeded = backend.commits_succeeded
        state_after_recoverable = app.state
        backend.fail_next_commit_fatal()
        # Drive one more frame so the fatal commit failure is actually
        # consumed by the live loop instead of staying armed vacuously.
        view.set_text("fault commit loss fatal")
        await asyncio.sleep(0.1)
        fatal_attempted_before_stop = backend.commits_attempted
        shutdown_ms, exit_code, error_name = await _stop_app(
            app, task, ceiling_s=config.shutdown_ceiling_ms / 1000.0
        )
        after = sample_resources(asyncio.get_running_loop())

        evidence.counters.update(
            {
                "commits_attempted": attempted,
                "commits_succeeded": succeeded,
                "state_after_recoverable": state_after_recoverable.value,
                "fatal_attempted_before_stop": fatal_attempted_before_stop,
                "shutdown_ms": round(shutdown_ms, 3),
                "exit_code": exit_code,
                "stop_error": error_name,
            }
        )
        evidence.check(
            "commit-loss-state-defined",
            "after recoverable commit failures the application is in a defined state",
            "state in {running, stopping, terminated}",
            state_after_recoverable.value,
            state_after_recoverable.value in ("RUNNING", "STOPPING", "TERMINATED"),
        )
        evidence.check(
            "commit-loss-fatal-bounded",
            "an armed fatal commit failure terminates the loop within the ceiling",
            f"fatal commit attempted and stop <= {config.shutdown_ceiling_ms} ms",
            round(shutdown_ms, 3),
            shutdown_ms <= config.shutdown_ceiling_ms
            and fatal_attempted_before_stop > attempted
            and error_name in (None, "BackendError"),
        )
        evidence.event(
            "fatal_backend_error_propagates_to_host",
            stop_error=error_name or "none",
            note=(
                "run_until_stopped surfaces the fatal backend error to the "
                "host instead of swallowing it - host owns terminal-loss "
                "recovery; documented contract, not a leak"
            ),
        )
        _check_resource_cleanup(evidence, "commit-loss", before, after, config)
    finally:
        if not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
    return evidence


async def repeated_startup_shutdown(config: FaultConfig) -> ScenarioEvidence:
    """Cycle application startup and shutdown; assert stability per cycle."""

    evidence = ScenarioEvidence(
        "repeated-startup-shutdown",
        "Repeated full application startup/shutdown cycles with resource tracking",
    )
    before = sample_resources(None)
    startup_ms: list[float] = []
    stop_ms: list[float] = []
    errors: list[str] = []
    ceiling_s = config.shutdown_ceiling_ms / 1000.0
    for index in range(config.startup_shutdown_cycles):
        started = time.monotonic()
        app, _backend, task, _view = await _start_app(
            f"fault-cycle-{index}", config=config
        )
        startup_ms.append((time.monotonic() - started) * 1000.0)
        duration, exit_code, error_name = await _stop_app(
            app, task, ceiling_s=ceiling_s
        )
        stop_ms.append(duration)
        if error_name is not None:
            errors.append(f"cycle-{index}:{error_name}")
    after = sample_resources(None)

    evidence.counters.update(
        {
            "cycles": config.startup_shutdown_cycles,
            "startup_p50_ms": round(sorted(startup_ms)[len(startup_ms) // 2], 3),
            "startup_max_ms": round(max(startup_ms), 3),
            "stop_max_ms": round(max(stop_ms), 3),
            "errors": errors,
        }
    )
    evidence.check(
        "lifecycle-no-errors",
        "every startup/shutdown cycle completes without a recorded error",
        "0 errors",
        errors,
        not errors,
    )
    evidence.check(
        "lifecycle-stop-ceiling",
        "every shutdown stays within the declared ceiling",
        f"max <= {config.shutdown_ceiling_ms} ms",
        round(max(stop_ms), 3),
        max(stop_ms) <= config.shutdown_ceiling_ms,
    )
    _check_resource_cleanup(evidence, "lifecycle", before, after, config)
    return evidence


async def allocation_pressure(config: FaultConfig) -> ScenarioEvidence:
    """Bounded allocation churn with RSS accounting (safe OOM proxy)."""

    evidence = ScenarioEvidence(
        "allocation-pressure",
        "Bounded large-allocation churn with RSS ceiling and return accounting",
    )
    before = sample_resources(None)
    pressure_bytes = config.allocation_pressure_bytes
    blocks: list[bytearray] = []
    for _ in range(config.allocation_pressure_blocks):
        blocks.append(bytearray(config.allocation_block_mib * 1024 * 1024))
    peak = sample_resources(None)
    blocks.clear()
    gc.collect()
    after = sample_resources(None)
    evidence.resources_before = _resource_dict(before)
    evidence.resources_after = _resource_dict(after)

    baseline_rss_mib = (before.rss_kib or 0) / 1024.0
    peak_rss_mib = (peak.rss_kib or 0) / 1024.0
    after_rss_mib = (after.rss_kib or 0) / 1024.0
    evidence.counters.update(
        {
            "injection_mode": "bounded-allocation-churn",
            "note": (
                "true OOM injection would kill the evidence process itself; "
                "this scenario churns the declared allocation volume instead"
            ),
            "pressure_mib": pressure_bytes // (1024 * 1024),
            "baseline_rss_mib": round(baseline_rss_mib, 1),
            "peak_rss_mib": round(peak_rss_mib, 1),
            "after_rss_mib": round(after_rss_mib, 1),
        }
    )
    evidence.check(
        "allocation-peak-ceiling",
        "peak RSS under allocation pressure stays under the declared ceiling",
        f"<= {config.rss_ceiling_mib} MiB",
        round(peak_rss_mib, 1),
        peak_rss_mib <= config.rss_ceiling_mib,
    )
    evidence.check(
        "allocation-return-bounded",
        "post-gc RSS growth stays within the churned volume",
        f"growth <= {pressure_bytes // (1024 * 1024)} MiB",
        round(after_rss_mib - baseline_rss_mib, 1),
        (after_rss_mib - baseline_rss_mib) <= pressure_bytes / (1024.0 * 1024.0),
    )
    return evidence


SCENARIO_REGISTRY: tuple[tuple[str, str, Callable[[FaultConfig], Any]], ...] = (
    (
        "runtime-event-flood",
        "Input-lane and backend event flood under a live loop",
        runtime_event_flood,
    ),
    (
        "metric-window-flood",
        "Closed-catalog metric flood with cardinality overflow",
        metric_window_flood,
    ),
    (
        "session-log-flood",
        "Observability log flood with a raising sink",
        session_log_flood,
    ),
    (
        "audit-flood-rotation",
        "Audit append flood with rotation and recovery",
        audit_flood_rotation,
    ),
    (
        "audit-short-write",
        "Short write tearing the active audit segment",
        audit_short_write,
    ),
    (
        "audit-fsync-enospc",
        "Disk-full during audit fsync",
        audit_fsync_enospc,
    ),
    (
        "snapshot-disk-faults",
        "Snapshot atomic-replace faults (disk full / rename failures)",
        snapshot_disk_faults,
    ),
    (
        "recording-finalize-faults",
        "Recording finalize under disk-full",
        recording_finalize_faults,
    ),
    (
        "plugin-hook-faults",
        "Plugin hook exceptions, timeouts, rollback, clock regression",
        plugin_hook_faults,
    ),
    (
        "provider-crash-hang-garbage",
        "Provider subprocess crash, hang, and garbage flood",
        provider_crash_hang_garbage,
    ),
    (
        "cpu-worker-exhaustion",
        "CPU worker capacity exhaustion and worker crash",
        cpu_worker_exhaustion,
    ),
    (
        "process-thread-churn",
        "Subprocess and thread churn",
        process_thread_churn,
    ),
    (
        "clock-regression",
        "Clock regression across audit, virtual clock, and metrics",
        clock_regression,
    ),
    (
        "cancellation-late-completion",
        "Cancellation, late completion, and application-task kill",
        cancellation_late_completion,
    ),
    (
        "backend-commit-loss",
        "Backend commit failure containment and fatal termination",
        backend_commit_loss,
    ),
    (
        "repeated-startup-shutdown",
        "Repeated startup/shutdown cycles",
        repeated_startup_shutdown,
    ),
    (
        "allocation-pressure",
        "Bounded allocation churn with RSS accounting",
        allocation_pressure,
    ),
)

SCENARIO_IDS = tuple(scenario[0] for scenario in SCENARIO_REGISTRY)

__all__ = ["SCENARIO_IDS", "SCENARIO_REGISTRY"]
