"""Shared ``avui.runtime.diagnostics/v1`` conformance corpus and focused tests.

Consumes the cross-runtime fixture at
``tests/observability/avui_runtime_diagnostics_v1.json``; the C++ realization
(``cpp/tests/runtime/test_runtime_diagnostics.cpp``) replays the same driver
steps against its real ``Application``/``Queue``/``Scheduler``/
``ViewRegistry``, so lane counters, scope census, lifecycle histories, and
invalidation histories are byte-parity-checked in both runtimes
(AVUI-RUN-041/042; AVUI-OBS-006/008/009/010).
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from threading import Event
from typing import Any, cast

import pytest

from avui._application import Application as LibraryApplication
from avui.data.manager import ProviderManager
from avui.data.provider import ProviderConfig, ProviderMode
from avui.data.providers import StaticProvider
from avui.doctor import build_doctor_report
from avui.errors import ArgumentError
from avui.observability import ObservabilityConfig, ObservabilitySession
from avui.render.pipeline import FrameMetrics, StageTimings
from avui.runtime import (
    ApplicationWorkers,
    BlockingWorkerConfig,
    Lane,
    MAX_WORKER_CENSUS,
    Message,
    RuntimeQueue,
    ViewLifecycleMode,
    ViewState,
    ViewWorkerConfig,
    ViewWorkerSupervisor,
    WorkerState,
    qualified_widget_worker_name,
)
from avui.runtime.application import Application, AppState
from avui.runtime.clock import VirtualClock
from avui.runtime.diagnostics import (
    MAX_INVALIDATION_HISTORY,
    RUNTIME_DIAGNOSTICS_SCHEMA,
    InvalidationDiagnostics,
    RuntimeDiagnostics,
)
from avui.runtime.worker_supervisor import ViewWorkerTransportCallbacks

CORPUS_PATH = (
    Path(__file__).resolve().parents[2]
    / "tests"
    / "observability"
    / "avui_runtime_diagnostics_v1.json"
)


def corpus() -> dict[str, Any]:
    return cast(
        dict[str, Any], json.loads(CORPUS_PATH.read_text(encoding="utf-8"))
    )


def replay_case(case: dict[str, Any]) -> RuntimeDiagnostics:
    """Replay one fixture snapshot case against a real Application."""

    config = case.get("config", {})
    unknown = set(config) - {"invalidationHistoryCapacity"}
    assert not unknown, f"case config key outside closed grammar: {sorted(unknown)}"
    clock = VirtualClock()
    app = Application("diag-app", clock)
    invalidations = InvalidationDiagnostics(
        int(config.get("invalidationHistoryCapacity", MAX_INVALIDATION_HISTORY))
    )
    collector = RuntimeDiagnostics(app, invalidations=invalidations)
    for step in case["steps"]:
        op = step["op"]
        if op == "advance":
            clock.advance(int(step["ms"]))
        elif op == "post":
            lane = Lane[step["lane"].upper()]
            for _ in range(int(step["count"])):
                app.queue.post(
                    Message(
                        lane,
                        None,
                        coalesce_key=str(step.get("coalesceKey", "")),
                    )
                )
        elif op == "postFlood":
            lane = Lane[step["lane"].upper()]
            for _ in range(int(step["count"])):
                result = app.queue.post(
                    Message(
                        lane,
                        None,
                        coalesce_key=str(step.get("coalesceKey", "")),
                    )
                )
            assert result is not None
        elif op == "missedTicks":
            app.queue.note_missed_ticks(int(step["count"]))
        elif op == "drain":
            app.queue.drain(int(step.get("budget", 256)))
        elif op == "view":
            if step["action"] == "add":
                app.views.add(str(step["id"]))
            else:
                app.views.transition(
                    str(step["id"]), ViewState(step["to"]), str(step["reason"])
                )
        elif op == "timer":
            app.scheduler.call_later(int(step["delayMs"]), lambda: None)
        elif op == "schedulerRunDue":
            app.scheduler.run_due()
        elif op == "invalidate":
            count = int(step.get("count", 1))
            for _ in range(count):
                invalidations.record(
                    str(step["class"]),
                    widget_id=step.get("widgetId"),
                    call_site=step.get("callSite"),
                )
        elif op == "invalidateFlood":
            for _ in range(int(step["count"])):
                invalidations.record(
                    str(step["class"]),
                    widget_id=step.get("widgetId"),
                    call_site=step.get("callSite"),
                )
        elif op == "appTransition":
            app.transition(AppState(step["to"]), str(step["reason"]))
        else:  # pragma: no cover - fixture grammar is closed
            raise AssertionError(f"unknown fixture op {op!r}")
    return collector


def test_fixture_lanes_scope_kinds_and_classes_match() -> None:
    fixture = corpus()
    assert [lane.name.lower() for lane in Lane] == fixture["lanes"]
    from avui.runtime.scope import ScopeKind

    assert sorted(kind.value for kind in ScopeKind) == sorted(
        fixture["scopeKinds"]
    )
    from avui.observability import CLOSED_DIMENSION_VALUES

    assert list(CLOSED_DIMENSION_VALUES["class"]) == fixture[
        "invalidationClasses"
    ]
    defaults = fixture["defaults"]
    assert MAX_INVALIDATION_HISTORY == defaults["invalidationHistoryCapacity"]
    assert RUNTIME_DIAGNOSTICS_SCHEMA == "avui.runtime.diagnostics/v1"


def test_case_replay_is_deterministic_across_fresh_applications() -> None:
    for case in corpus()["snapshotCases"]:
        first = replay_case(case).serialize()
        second = replay_case(case).serialize()
        assert first == second


def test_snapshot_cases_replay_to_frozen_canonical_snapshots() -> None:
    for case in corpus()["snapshotCases"]:
        collector = replay_case(case)
        serialized = collector.serialize()
        expected = case["expected"]
        assert expected != "", f"case {case['name']} has no frozen snapshot"
        assert (
            serialized == expected
        ), f"case {case['name']} diverged from the frozen snapshot"
        document = collector.snapshot()
        assert document["schema"] == RUNTIME_DIAGNOSTICS_SCHEMA


def test_shutdown_reason_and_terminal_state_are_reported() -> None:
    clock = VirtualClock()
    app = Application("shutdown-app", clock)
    collector = RuntimeDiagnostics(app)
    app.run_shutdown("operator stop")
    document = collector.snapshot()
    assert document["application"]["state"] == "TERMINATED"
    assert document["application"]["shutdownReason"] == "operator stop"
    assert document["application"]["lifecycleHistory"][-1]["to"] == "TERMINATED"
    assert document["queue"]["shutdownAdmission"] is True


def test_lifecycle_history_is_bounded_with_visible_eviction() -> None:
    clock = VirtualClock()
    app = Application("flood-app", clock)
    collector = RuntimeDiagnostics(app)
    app.transition(AppState.VALIDATING, "startup")
    app.transition(AppState.STARTING, "validation complete")
    app.confirm_first_frame_committed()
    app.transition(AppState.RUNNING, "running")
    for _ in range(80):
        app.transition(AppState.SUSPENDED, "suspend")
        app.transition(AppState.RUNNING, "resume")
    document = collector.snapshot()
    history = document["application"]["lifecycleHistory"]
    assert len(history) == 64
    assert document["application"]["lifecycleHistoryEvicted"] == 80 * 2 + 3 - 64


def test_invalidation_history_rejects_unknown_class_with_structured_error() -> (
    None
):
    invalidations = InvalidationDiagnostics()
    with pytest.raises(ArgumentError):
        invalidations.record("nonsense")
    with pytest.raises(ArgumentError):
        InvalidationDiagnostics(MAX_INVALIDATION_HISTORY + 1)


# Covers AVUI-LAY-018: cause-typed invalidation dispatch per class.
def test_widget_tree_invalidation_sink_records_history_and_metric() -> None:
    from avui.backend import HeadlessBackend, HeadlessConfig
    from avui.core import Rect, Size
    from avui.layout import (
        LayoutContext,
        LayoutEngine,
        LayoutEngineConfig,
        StackLayout,
    )
    from avui.render.pipeline import FramePipeline
    from avui.widget import InvalidationClass, Widget, WidgetConfig, WidgetTree
    from avui.widget.tree import WidgetTreeConfig

    class PaintWidget(Widget):
        def __init__(self, identifier: str) -> None:
            super().__init__(WidgetConfig(identifier, type_name="View"))
            self.policy = StackLayout()

        def on_measure(
            self, context: LayoutContext, available: Size
        ) -> Size:
            return self.policy.measure(context, self.layout_node(), available)

        def on_arrange(self, context: LayoutContext, content: Rect) -> None:
            self.policy.arrange(
                context, self.layout_node(), self.arranged_rect
            )

    clock = VirtualClock()
    backend = HeadlessBackend(HeadlessConfig(Size(12, 4)))
    backend.initialize()
    pipeline = FramePipeline(backend, clock)
    queue = RuntimeQueue()
    invalidations = InvalidationDiagnostics(capture_call_sites=True)
    app = Application("sink-app", clock)
    session = ObservabilitySession(ObservabilityConfig(), clock=clock)
    collector = RuntimeDiagnostics(
        app, observability=session, invalidations=invalidations
    )
    owner = WidgetTree(
        WidgetTreeConfig(
            queue,
            pipeline=pipeline,
            layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
            invalidation_sink=collector.note_widget_invalidation,
        )
    )
    root = PaintWidget("root")
    child = root.add_child(PaintWidget("label"))
    owner.mount_root(root)
    child.mark_invalidated(InvalidationClass.PAINT)
    child.mark_invalidated(InvalidationClass.STYLE)

    document = collector.snapshot()
    invalidation_section = document["invalidations"]
    assert invalidation_section["countsByClass"]["paint"] == 1
    assert invalidation_section["countsByClass"]["style"] == 1
    entries = invalidation_section["history"]
    assert [entry["class"] for entry in entries] == ["paint", "style"]
    assert [entry["widgetId"] for entry in entries] == ["label", "label"]
    assert all(entry["callSite"] is not None for entry in entries)
    metrics = session.metrics.snapshot()
    invalidation_entry = metrics["entries"]["avui.invalidation.count"]
    sources = {
        tuple(sorted(series["dimensions"].items()))
        for series in invalidation_entry["series"]
    }
    assert (("class", "paint"), ("source", "widget")) in sources


def test_frame_metrics_collection_folds_stages_and_counts() -> None:
    clock = VirtualClock()
    app = Application("frame-app", clock)
    session = ObservabilitySession(ObservabilityConfig(), clock=clock)
    collector = RuntimeDiagnostics(app, observability=session)
    collector.collect_frame_metrics(
        FrameMetrics(
            stages=StageTimings(
                style_ms=3,
                measure_ms=4,
                arrange_ms=6,
                paint_ms=7,
                diff_ms=11,
                commit_ms=2,
                compose_ms=5,
                cursor_ms=1,
            ),
            damage_rects=3,
            cells_written=40,
            commit_succeeded=True,
        )
    )
    metrics = session.frame_stats_snapshot()
    assert metrics["framesCount"] == 1
    record = metrics["frames"][0]
    assert record["durations"] == {
        "style": 3,
        "layout": 10,
        "paint": 7,
        "diff": 11,
        "commit": 2,
    }
    assert record["damageRegions"] == 3
    assert record["changedCells"] == 40
    metrics = session.metrics.snapshot()["entries"]
    assert metrics["avui.frames.count"]["series"][0]["total"] == 1
    assert metrics["avui.frames.duration"]["series"][0]["total"] == 33
    assert metrics["avui.frames.stage.layout"]["series"][0]["total"] == 10
    assert metrics["avui.frames.changed_cells"]["series"][0]["total"] == 40
    assert metrics["avui.frames.damage_regions"]["series"][0]["total"] == 3


def test_runtime_metric_emission_reflects_live_queue() -> None:
    clock = VirtualClock()
    app = Application("metrics-app", clock)
    session = ObservabilitySession(ObservabilityConfig(), clock=clock)
    collector = RuntimeDiagnostics(app, observability=session)
    app.queue.post(Message(Lane.INPUT, None))
    app.queue.post(Message(Lane.INPUT, None, coalesce_key="resize"))
    app.queue.post(Message(Lane.INPUT, None, coalesce_key="resize"))
    collector.emit_runtime_metrics()
    metrics = session.metrics.snapshot()["entries"]
    assert metrics["avui.queue.depth"]["series"][0]["value"] == 2
    by_lane = {
        series["dimensions"]["lane"]: series
        for series in metrics["avui.queue.accepted"]["series"]
    }
    assert by_lane["input"]["total"] == 2
    coalesced = {
        series["dimensions"]["lane"]: series
        for series in metrics["avui.queue.coalesced"]["series"]
    }
    assert coalesced["input"]["total"] == 1
    collector.emit_runtime_metrics()
    metrics = session.metrics.snapshot()["entries"]
    accepted = {
        series["dimensions"]["lane"]: series
        for series in metrics["avui.queue.accepted"]["series"]
    }
    # Re-emission adds only the delta since the last publish (zero here).
    assert accepted["input"]["total"] == 2


def test_provider_section_reports_state_staleness_and_latency() -> None:
    clock = VirtualClock()
    app = Application("provider-app", clock)
    manager = ProviderManager(app)
    provider = StaticProvider(
        ProviderConfig(
            "static",
            mode=ProviderMode.PULL,
            interval_ms=10,
            stale_after_ms=50,
        ),
        {"value": 1},
    )
    manager.add(provider)
    received: list[object] = []
    manager.subscribe("static", received.append)
    collector = RuntimeDiagnostics(app, provider_manager=manager)
    fixture = corpus()
    section = collector.snapshot()["providerManager"]
    assert section["closed"] is False
    assert sorted(section) == fixture["sectionKeys"]["providerManager"]

    manager.start("static")
    deadline = time.monotonic() + 2.0
    while provider.counters.samples == 0 and time.monotonic() < deadline:
        app.drain(4096)
        time.sleep(0.001)
    assert provider.counters.samples >= 1
    clock.advance(7)
    section = collector.snapshot()["providerManager"]
    assert sorted(section["providers"][0]) == fixture["sectionKeys"]["providerEntry"]
    assert sorted(section["counters"]) == fixture["sectionKeys"][
        "providerManagerCounters"
    ]
    entry = section["providers"][0]
    assert entry["id"] == "static"
    assert entry["state"] == "ready"
    assert entry["samples"] >= 1
    assert entry["latencyMs"] is not None
    assert entry["staleMs"] >= 7
    assert entry["staleAfterMs"] == 50


def test_worker_section_reports_supervised_worker_health() -> None:
    clock = VirtualClock()
    app = Application("worker-app", clock)
    app.views.set_mode(ViewLifecycleMode.ISOLATION_WARMTH)
    app.views.add("main")
    started: list[str] = []

    class StalledTransport:
        def __init__(self, callbacks: ViewWorkerTransportCallbacks) -> None:
            self._callbacks = callbacks

        @property
        def pid(self) -> int:
            return 4242

        def send(self, frame: object) -> object:
            return frame

        def request_terminate(self) -> None:
            return None

        def force_kill(self) -> None:
            return None

        def close(self) -> None:
            return None

    def spawner(
        config: ViewWorkerConfig, callbacks: ViewWorkerTransportCallbacks
    ) -> object:
        started.append(config.view_id)
        return StalledTransport(callbacks)

    supervisor = ViewWorkerSupervisor(app.views, app.scheduler, clock, "run", spawner)
    supervisor.add(
        ViewWorkerConfig(
            view_id="main",
            peer_id="peer-main",
            argv=("avui-worker",),
            theme_digest="test",
        )
    )
    supervisor.start("main")
    collector = RuntimeDiagnostics(app, worker_supervisor=supervisor)
    section = collector.snapshot()["workers"]
    assert sorted(section) == corpus()["sectionKeys"]["workers"]
    assert section["runId"] == "run"
    assert section["shuttingDown"] is False
    assert sorted(section["workers"][0]) == fixture_worker_keys()
    worker = section["workers"][0]
    assert worker["viewId"] == "main"
    assert worker["status"] in {
        "stopped",
        "starting",
        "running",
        "awaiting-exit",
        "backoff",
    }


def fixture_worker_keys() -> list[str]:
    return corpus()["sectionKeys"]["workerEntry"]


def test_doctor_reports_injected_runtime_diagnostics() -> None:
    clock = VirtualClock()
    app = Application("doctor-app", clock)
    collector = RuntimeDiagnostics(app)
    report = build_doctor_report(
        runtime_diagnostics=collector.snapshot(),
    )
    check = next(
        item for item in report["checks"] if item["id"] == "runtime.diagnostics"
    )
    assert check["status"] == "ok"
    assert check["details"]["schema"] == RUNTIME_DIAGNOSTICS_SCHEMA
    report = build_doctor_report(
        runtime_diagnostics={"schema": "other/v1"},
    )
    check = next(
        item for item in report["checks"] if item["id"] == "runtime.diagnostics"
    )
    assert check["status"] == "warning"
    plain = build_doctor_report()
    assert all(item["id"] != "runtime.diagnostics" for item in plain["checks"])


def test_library_application_wires_diagnostics_end_to_end() -> None:
    from avui.backend import HeadlessBackend, HeadlessConfig
    from avui.core import Size

    clock = VirtualClock()
    observability = ObservabilitySession(ObservabilityConfig(), clock=clock)
    app = LibraryApplication(
        id="library-diag",
        clock=clock,
        backend=HeadlessBackend(HeadlessConfig(Size(12, 4))),
        observability=observability,
    )
    collector = app.runtime_diagnostics
    assert collector.snapshot()["application"]["appId"] == "library-diag"


_diag_blocker_started = Event()
_diag_blocker_release = Event()


def _diag_blocking_payload(payload: object) -> object:
    _diag_blocker_started.set()
    assert _diag_blocker_release.wait(5)
    return payload


# Covers AVUI-RUN-055: the diagnostics adapter carries a worker census —
# frozen section grammar, per-facility bounds and live worker projections
# with a documented, visibly-truncating cap — and no payload values.
def test_worker_census_sections_match_the_frozen_grammar() -> None:
    keys = corpus()["sectionKeys"]
    runtime = Application("census-keys")
    workers = ApplicationWorkers(runtime)
    collector = RuntimeDiagnostics(runtime, application_workers=workers)
    section = collector.snapshot()["workerCensus"]
    assert sorted(section) == keys["workerCensus"]
    assert section["bound"] == MAX_WORKER_CENSUS
    assert section["truncated"] is False
    assert section["total"] == 0

    application = section["applicationWorkers"]
    assert sorted(application) == keys["workerCensusApplication"]
    assert sorted(application["blocking"]) == keys["workerCensusFacility"]
    assert sorted(application["cpu"]) == keys["workerCensusFacility"]
    assert (
        sorted(application["blocking"]["config"])
        == keys["workerCensusBlockingConfig"]
    )
    assert (
        sorted(application["blocking"]["counters"])
        == keys["workerCensusBlockingCounters"]
    )
    assert sorted(application["cpu"]["config"]) == keys["workerCensusCpuConfig"]
    assert sorted(application["cpu"]["counters"]) == keys["workerCensusCpuCounters"]
    assert application["entries"] == []

    widget = section["widgetWorkers"]
    assert sorted(widget) == ["config", "counters", "entries"]
    assert sorted(widget["config"]) == keys["widgetWorkersConfig"]
    assert sorted(widget["counters"]) == keys["widgetWorkersCounters"]
    assert widget["entries"] == []

    unwired = RuntimeDiagnostics(Application("census-unwired")).snapshot()
    assert unwired["workerCensus"]["applicationWorkers"] is None
    assert unwired["workerCensus"]["widgetWorkers"]["entries"] == []
    assert unwired["workerCensus"]["total"] == 0


@pytest.mark.asyncio
async def test_worker_census_counts_live_workers_across_facilities() -> None:
    runtime = Application("census-live")
    loop = asyncio.get_running_loop()
    runtime.writer_context.bind(loop)
    await runtime.async_runtime.start(loop)
    workers = ApplicationWorkers(
        runtime,
        BlockingWorkerConfig(workers=1, queue_capacity=2),
    )
    release = Event()
    started = Event()

    def block() -> None:
        started.set()
        assert release.wait(5)

    handle = await workers.start_blocking(block, name="diag-block", group="diag")
    for _ in range(400):
        if started.is_set():
            break
        await asyncio.sleep(0.001)
    assert started.is_set()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if handle.state is WorkerState.RUNNING:
            break
        await asyncio.sleep(0.001)
    assert handle.state is WorkerState.RUNNING

    facility = runtime.widget_workers
    assert facility.registry.add(_diag_blocking_payload, "diagnostics").ok
    submission = facility.submit(
        qualified_widget_worker_name(_diag_blocking_payload),
        None,
        lambda _completion: None,
        name="diag-widget",
        group="diag",
    )
    assert submission.accepted
    assert _diag_blocker_started.wait(5)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        snapshot = facility.snapshot(submission.task_id)
        assert snapshot is not None
        if snapshot.state is WorkerState.RUNNING:
            break
        time.sleep(0.001)
    assert facility.live_worker_count == 1

    collector = RuntimeDiagnostics(runtime, application_workers=workers)
    section = collector.snapshot()["workerCensus"]
    assert section["bound"] == MAX_WORKER_CENSUS
    assert section["truncated"] is False
    assert section["total"] == 2
    application_entries = section["applicationWorkers"]["entries"]
    assert [entry["id"] for entry in application_entries] == [handle.id]
    assert application_entries[0] == {
        "group": "diag",
        "id": handle.id,
        "name": "diag-block",
        "state": "running",
    }
    assert sorted(application_entries[0]) == (
        corpus()["sectionKeys"]["workerCensusEntry"]
    )
    widget_entries = section["widgetWorkers"]["entries"]
    assert [entry["id"] for entry in widget_entries] == [submission.task_id]
    assert widget_entries[0]["state"] == "running"
    assert sorted(widget_entries[0]) == (
        corpus()["sectionKeys"]["workerCensusEntry"]
    )

    release.set()
    _diag_blocker_release.set()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        runtime.queue.drain(64)
        if workers.live_worker_count == 0 and facility.live_worker_count == 0:
            break
        await asyncio.sleep(0.001)
    section = collector.snapshot()["workerCensus"]
    assert section["total"] == 0
    assert section["applicationWorkers"]["entries"] == []
    assert section["widgetWorkers"]["entries"] == []

    await workers.shutdown()
    await runtime.async_runtime.shutdown(1000)
    runtime.writer_context.unbind()
