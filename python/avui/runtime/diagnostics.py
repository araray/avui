"""Runtime diagnostics adapters (AVUI-RUN-041/042; AVUI-OBS-006/008/009/010).

One schema-versioned, bounded snapshot of live runtime state — per-lane queue
admission/rejection/eviction counters, scope census and task/timer counts,
application and per-view lifecycle state with transition history, worker
health, the live application/widget worker census, provider
state/latency/errors/staleness/retries, per-frame stage durations and
damage sizes, and the bounded invalidation class/call-site history —
readable by ``doctor``, the CLI ``inspect`` surface, and the
control-plane resolver through this neutral API only. There is no privileged
side channel (AVUI-OBS-014): the same structures the debug overlay would read
are the ones this module projects.

Instrumentation is bounded and writer-respecting: every hook runs on the
application writer and only appends to fixed-capacity structures with visible
eviction accounting; collection failures against a closed observability
session are contained and counted, never leaked into the frame path. Metric
emissions go through the one closed observability registry
(:mod:`avui.observability`) — no private metric or log subsystem is created.
"""

from __future__ import annotations

from collections import deque
import sys
from types import FrameType
from typing import TYPE_CHECKING, Any, cast

from avui.errors import ArgumentError, LifecycleError
from avui.observability import CLOSED_DIMENSION_VALUES, sanitize_single_line
from avui.render.pipeline import FrameMetrics

from .application import Application
from .queue import Lane
from .scope import Scope
from .worker_types import MAX_WORKER_CENSUS

if TYPE_CHECKING:  # pragma: no cover - typing only
    from avui.data.manager import ProviderManager
    from avui.observability.session import ObservabilitySession
    from avui.runtime.worker_supervisor import ViewWorkerSupervisor
    from avui.runtime.workers import ApplicationWorkers

RUNTIME_DIAGNOSTICS_SCHEMA = "avui.runtime.diagnostics/v1"

# Closed bounds of Table 14.20 for the signals this adapter retains.
MAX_LIFECYCLE_HISTORY = 64
MAX_INVALIDATION_HISTORY = 1024
MAX_ID_BYTES = 256
MAX_REASON_BYTES = 256
MAX_CALL_SITE_BYTES = 128
MAX_FAILURE_DIGEST_BYTES = 256
SCOPE_WALK_MAX_NODES = 4096
SCOPE_WALK_MAX_DEPTH = 64


def _delta(current: int, previous: tuple[int, ...] | None, index: int) -> int:
    """Counter delta since the last emission (monotonic; saturates at 0)."""

    if previous is None:
        return current
    return current - previous[index] if current > previous[index] else 0


# The invalidation classes are the closed ``class`` dimension of the one
# metric registry (AVUI-OBS-002); no private class taxonomy exists here.
INVALIDATION_CLASSES = CLOSED_DIMENSION_VALUES["class"]

_LANES = {
    Lane.LIFECYCLE: "lifecycle",
    Lane.INPUT: "input",
    Lane.PROVIDER: "provider",
    Lane.TIMER: "timer",
    Lane.INTERNAL: "internal",
}

# Pipeline stage mapping of Table 14.20 onto the ten-stage frame pipeline of
# file 04 §5.2: the five closed observability stages fold the pipeline's
# measure/arrange pair into the layout stage and ignore the
# invalidation/compose/cursor/metrics bookkeeping stages.
_FRAME_STAGE_MAP: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("style", ("style_ms",)),
    ("layout", ("measure_ms", "arrange_ms")),
    ("paint", ("paint_ms",)),
    ("diff", ("diff_ms",)),
    ("commit", ("commit_ms",)),
)


def _bounded_text(value: object, maximum: int, parameter: str) -> str:
    if not isinstance(value, str) or "\x00" in value:
        raise ArgumentError(
            f"{parameter} must be display-safe text without NUL",
            parameter=parameter,
            source="avui.runtime.diagnostics",
        )
    return sanitize_single_line(value, maximum, field=parameter)


def _originating_call_site() -> str | None:
    """Best-effort call-site capture for debug instrumentation (OBS-010).

    Returns the first stack frame outside this module as ``file.py:line``,
    or None when the interpreter does not expose frame introspection. The
    result is diagnostic text only and never retains exception details.
    """

    try:
        frame: FrameType | None = sys._getframe(2)
        while frame is not None and frame.f_code.co_filename.endswith(
            "diagnostics.py"
        ):
            frame = frame.f_back
        if frame is None:
            return None
        filename = frame.f_code.co_filename.rsplit("/", 1)[-1]
        return f"{filename}:{frame.f_lineno}"
    except (AttributeError, ValueError):  # pragma: no cover - platform guard
        return None


class InvalidationDiagnostics:
    """Bounded invalidation class/call-site history (AVUI-OBS-010).

    History entries are retained over a fixed window (default 1,024, the
    Table 14.20 bound); older entries are evicted with a visible counter.
    Per-class counters are exact regardless of history eviction. The optional
    call-site capture is a debug-build affordance and is disabled by default.
    """

    __slots__ = ("_capacity", "_capture_call_sites", "_counts", "_evicted", "_history", "_sequence")

    def __init__(
        self,
        capacity: int = MAX_INVALIDATION_HISTORY,
        *,
        capture_call_sites: bool = False,
    ) -> None:
        if isinstance(capacity, bool) or not isinstance(capacity, int):
            raise ArgumentError(
                "invalidation history capacity must be an integer",
                parameter="capacity",
                source="avui.runtime.diagnostics",
            )
        if not 1 <= capacity <= MAX_INVALIDATION_HISTORY:
            raise ArgumentError(
                "invalidation history capacity is outside the closed domain",
                parameter="capacity",
                source="avui.runtime.diagnostics",
                context={"maximum": MAX_INVALIDATION_HISTORY},
            )
        if not isinstance(capture_call_sites, bool):
            raise ArgumentError(
                "capture_call_sites must be a bool",
                parameter="capture_call_sites",
                source="avui.runtime.diagnostics",
            )
        self._capacity = capacity
        self._capture_call_sites = capture_call_sites
        self._sequence = 0
        self._evicted = 0
        self._counts: dict[str, int] = {name: 0 for name in INVALIDATION_CLASSES}
        self._history: deque[dict[str, Any]] = deque()

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def evicted(self) -> int:
        return self._evicted

    def record(
        self,
        invalidation_class: str,
        *,
        widget_id: str | None = None,
        call_site: str | None = None,
    ) -> bool:
        """Record one invalidation; always returns True on success.

        The class must be inside the closed taxonomy; widget identity and
        call site are bounded, sanitized, and optional. When capture is
        enabled and no explicit call site is given, the originating stack
        frame outside this module is recorded.
        """

        if invalidation_class not in INVALIDATION_CLASSES:
            raise ArgumentError(
                "invalidation class is outside the closed taxonomy",
                parameter="invalidation_class",
                source="avui.runtime.diagnostics",
                context={"class": _bounded_text(str(invalidation_class), 32, "invalidation_class")},
            )
        self._sequence += 1
        self._counts[invalidation_class] += 1
        if self._capture_call_sites and call_site is None:
            call_site = _originating_call_site()
        selected_widget = (
            _bounded_text(widget_id, MAX_ID_BYTES, "widget_id")
            if widget_id is not None
            else None
        )
        selected_site = (
            _bounded_text(call_site, MAX_CALL_SITE_BYTES, "call_site")
            if call_site is not None
            else None
        )
        self._history.append(
            {
                "class": invalidation_class,
                "sequence": self._sequence,
                "widgetId": selected_widget,
                "callSite": selected_site,
            }
        )
        if len(self._history) > self._capacity:
            self._history.popleft()
            self._evicted += 1
        return True

    def snapshot(self) -> dict[str, Any]:
        return {
            "capacity": self._capacity,
            "evicted": self._evicted,
            "countsByClass": dict(self._counts),
            "history": [dict(entry) for entry in self._history],
        }


class RuntimeDiagnostics:
    """The neutral runtime-state feed of AVUI-RUN-041/042.

    All inputs are optional except the owning :class:`Application`; every
    section is projected from the existing public registries at snapshot
    time. ``snapshot`` must be called from the UI writer or while the runtime
    is quiescent, exactly like the existing ``inspect`` surfaces. Nothing in
    this class mutates runtime or widget state; the observability session and
    every queue/registry read use their own internal synchronization and
    never block the writer.
    """

    __slots__ = (
        "_application",
        "_application_workers",
        "_collection_failures",
        "_invalidations",
        "_lifecycle_evicted",
        "_lifecycle_history",
        "_lifecycle_sequence",
        "_observability",
        "_provider_manager",
        "_last_queue_counters",
        "_worker_supervisor",
    )

    def __init__(
        self,
        application: Application,
        *,
        worker_supervisor: "ViewWorkerSupervisor | None" = None,
        provider_manager: "ProviderManager | None" = None,
        observability: "ObservabilitySession | None" = None,
        invalidations: InvalidationDiagnostics | None = None,
        application_workers: "ApplicationWorkers | None" = None,
    ) -> None:
        if not isinstance(application, Application):
            raise ArgumentError(
                "runtime diagnostics require an Application",
                parameter="application",
                source="avui.runtime.diagnostics",
            )
        from avui.data.manager import ProviderManager as _ProviderManager
        from avui.runtime.worker_supervisor import (
            ViewWorkerSupervisor as _ViewWorkerSupervisor,
        )

        if worker_supervisor is not None and not isinstance(
            worker_supervisor, _ViewWorkerSupervisor
        ):
            raise ArgumentError(
                "worker supervisor must be a ViewWorkerSupervisor or None",
                parameter="worker_supervisor",
                source="avui.runtime.diagnostics",
            )
        if provider_manager is not None and not isinstance(
            provider_manager, _ProviderManager
        ):
            raise ArgumentError(
                "provider manager must be a ProviderManager or None",
                parameter="provider_manager",
                source="avui.runtime.diagnostics",
            )
        from avui.observability.session import (
            ObservabilitySession as _ObservabilitySession,
        )

        if observability is not None and not isinstance(
            observability, _ObservabilitySession
        ):
            raise ArgumentError(
                "observability must be an ObservabilitySession or None",
                parameter="observability",
                source="avui.runtime.diagnostics",
            )
        if invalidations is not None and not isinstance(
            invalidations, InvalidationDiagnostics
        ):
            raise ArgumentError(
                "invalidations must be an InvalidationDiagnostics or None",
                parameter="invalidations",
                source="avui.runtime.diagnostics",
            )
        from avui.runtime.workers import ApplicationWorkers as _ApplicationWorkers

        if application_workers is not None and not isinstance(
            application_workers, _ApplicationWorkers
        ):
            raise ArgumentError(
                "application workers must be an ApplicationWorkers or None",
                parameter="application_workers",
                source="avui.runtime.diagnostics",
            )
        self._application = application
        self._worker_supervisor = worker_supervisor
        self._provider_manager = provider_manager
        self._observability = observability
        self._invalidations = invalidations
        self._application_workers = application_workers
        self._lifecycle_history: list[dict[str, Any]] = []
        self._lifecycle_evicted = 0
        self._lifecycle_sequence = 0
        self._collection_failures = 0
        self._last_queue_counters: dict[Lane, tuple[int, int, int, int, int]] = {}
        application.add_lifecycle_observer(self._note_lifecycle)

    # --- instrumentation hooks (writer thread) ------------------------

    def _note_lifecycle(self, notification: Any) -> None:
        self._lifecycle_sequence += 1
        self._lifecycle_history.append(
            {
                "from": notification.from_state.value,
                "to": notification.to_state.value,
                "reason": _bounded_text(
                    notification.reason, MAX_REASON_BYTES, "reason"
                ),
                "sequence": notification.sequence,
                "observedSequence": self._lifecycle_sequence,
            }
        )
        if len(self._lifecycle_history) > MAX_LIFECYCLE_HISTORY:
            self._lifecycle_history.pop(0)
            self._lifecycle_evicted += 1

    def note_widget_invalidation(
        self, invalidation_class: str, widget_id: str
    ) -> None:
        """Consume one widget-tree invalidation (AVUI-OBS-010).

        The invalidation class arrives as the lowercase closed taxonomy
        spelling; the originating call site is captured when the attached
        :class:`InvalidationDiagnostics` opted into capture. Metric emission
        through the observability session is contained and counted.
        """

        if self._invalidations is None:
            return
        self._invalidations.record(invalidation_class, widget_id=widget_id)
        self._emit_invalidation_metric(invalidation_class)

    def _emit_invalidation_metric(self, invalidation_class: str) -> None:
        if self._observability is None:
            return
        try:
            self._observability.record_counter(
                "avui.invalidation.count",
                1,
                {"class": invalidation_class, "source": "widget"},
            )
        except LifecycleError:
            self._collection_failures += 1

    def collect_frame_metrics(self, metrics: FrameMetrics) -> None:
        """Fold one frame's metrics into the observability signal (OBS-008).

        Stage durations are folded onto the closed five-stage set, and the
        closed ``avui.frames.*`` metric identities receive the frame count,
        total duration, changed cells, and damage regions. A closed
        observability session is contained as a counted collection failure.
        """

        if self._observability is None:
            raise ArgumentError(
                "frame metrics collection requires an observability session",
                parameter="observability",
                source="avui.runtime.diagnostics",
            )
        if not isinstance(metrics, FrameMetrics):
            raise ArgumentError(
                "frame metrics collection requires a FrameMetrics value",
                parameter="metrics",
                source="avui.runtime.diagnostics",
            )
        stages = _frame_stage_durations(metrics)
        try:
            self._observability.record_frame(
                durations=stages,
                changed_cells=metrics.cells_written,
                damage_regions=metrics.damage_rects,
            )
            self._observability.record_counter("avui.frames.count", 1)
            total = sum(stages.values())
            self._observability.record_histogram("avui.frames.duration", total)
            for stage, value in stages.items():
                self._observability.record_histogram(
                    f"avui.frames.stage.{stage}", value
                )
            self._observability.record_histogram(
                "avui.frames.changed_cells", metrics.cells_written
            )
            self._observability.record_histogram(
                "avui.frames.damage_regions", metrics.damage_rects
            )
        except LifecycleError:
            self._collection_failures += 1

    def emit_runtime_metrics(self) -> None:
        """Push the queue, scheduler, and task gauges into the metric registry.

        Emission is explicit so that ``snapshot`` stays a pure read; hosts
        call this on the writer at their chosen cadence. A closed
        observability session is contained as a counted collection failure.
        """

        if self._observability is None:
            raise ArgumentError(
                "runtime metric emission requires an observability session",
                parameter="observability",
                source="avui.runtime.diagnostics",
            )
        try:
            queue = self._application.queue
            for lane, name in _LANES.items():
                counters = queue.counters(lane)
                depth = queue.depth(lane)
                previous = self._last_queue_counters.get(lane)
                self._observability.record_gauge(
                    "avui.queue.depth", depth, {"lane": name}
                )
                self._observability.record_counter(
                    "avui.queue.accepted",
                    _delta(counters.accepted, previous, 0),
                    {"lane": name},
                )
                self._observability.record_counter(
                    "avui.queue.coalesced",
                    _delta(counters.coalesced, previous, 1),
                    {"lane": name},
                )
                self._observability.record_counter(
                    "avui.queue.dropped",
                    _delta(counters.dropped, previous, 2),
                    {"lane": name},
                )
                self._observability.record_counter(
                    "avui.queue.missed",
                    _delta(counters.missed, previous, 3),
                    {"lane": name},
                )
                self._observability.record_counter(
                    "avui.queue.overflow_collapsed",
                    _delta(counters.overflow_collapsed, previous, 4),
                    {"lane": name},
                )
                self._last_queue_counters[lane] = (
                    counters.accepted,
                    counters.coalesced,
                    counters.dropped,
                    counters.missed,
                    counters.overflow_collapsed,
                )
            tasks = self._scope_census()[1]
            self._observability.record_gauge(
                "avui.tasks.count", tasks["active"]
            )
        except LifecycleError:
            self._collection_failures += 1

    # --- neutral snapshot ---------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        """Return the canonical ``avui.runtime.diagnostics/v1`` document."""

        application = self._application
        clock = application.clock
        now = clock.now_ms
        queue = application.queue
        lanes: dict[str, dict[str, Any]] = {}
        for lane, name in _LANES.items():
            counters = queue.counters(lane)
            lanes[name] = {
                "accepted": counters.accepted,
                "coalesced": counters.coalesced,
                "depth": queue.depth(lane),
                "dropped": counters.dropped,
                "missed": counters.missed,
                "overflowCollapsed": counters.overflow_collapsed,
            }
        census, task_totals, truncated = self._scope_census()
        document: dict[str, Any] = {
            "schema": RUNTIME_DIAGNOSTICS_SCHEMA,
            "generatedMs": now,
            "application": {
                "appId": _bounded_text(
                    application.app_id, MAX_ID_BYTES, "app_id"
                ),
                "state": application.state.value,
                "shutdownReason": _bounded_text(
                    application.shutdown_reason, MAX_REASON_BYTES, "shutdown_reason"
                ),
                "lifecycleHistory": list(self._lifecycle_history),
                "lifecycleHistoryEvicted": self._lifecycle_evicted,
            },
            "queue": {
                "lanes": lanes,
                "totalDepth": queue.total_depth,
                "shutdownAdmission": queue.shutdown_admission,
                "runtimeSuspended": queue.runtime_suspended,
            },
            "scheduler": {
                "timers": application.scheduler.pending_count,
                "nextDeadlineMs": application.scheduler.next_deadline_ms,
            },
            "scopes": {
                "census": census,
                "tasks": task_totals,
                "walkTruncated": truncated,
            },
            "views": self._view_entries(),
            "providerManager": self._provider_section(),
            "workers": self._worker_section(),
            "workerCensus": self._worker_census_section(),
            "invalidations": (
                self._invalidations.snapshot()
                if self._invalidations is not None
                else None
            ),
            "frameStats": (
                self._observability.frame_stats_snapshot()
                if self._observability is not None
                else None
            ),
            "collectionFailures": self._collection_failures,
        }
        return document

    def serialize(self) -> str:
        """Return the deterministic canonical JSON of :meth:`snapshot`."""

        import json

        return json.dumps(
            self.snapshot(),
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )

    # --- section builders ----------------------------------------------

    def _scope_census(
        self,
    ) -> tuple[dict[str, int], dict[str, int], bool]:
        from .scope import ScopeKind

        census = {kind.value: 0 for kind in ScopeKind}
        totals = {
            "active": 0,
            "cancelled": 0,
            "completed": 0,
            "failed": 0,
            "forced": 0,
            "timers": 0,
        }
        nodes = 0
        truncated = False
        stack: list[tuple[Scope, int]] = [(self._application.root_scope, 0)]
        coordinator = self._application.async_runtime
        while stack:
            scope, depth = stack.pop()
            if depth > 64 or nodes >= SCOPE_WALK_MAX_NODES:
                truncated = True
                continue
            nodes += 1
            census[scope.kind.value] += 1
            counters = coordinator.counters(scope)
            totals["active"] += counters.active
            totals["completed"] += counters.completed
            totals["cancelled"] += counters.cancelled
            totals["failed"] += counters.failed
            totals["forced"] += counters.forced
            totals["timers"] += counters.active_timers
            for child in scope.children:
                stack.append((child, depth + 1))
        return census, totals, truncated

    def _view_entries(self) -> list[dict[str, Any]]:
        registry = self._application.views
        entries: list[dict[str, Any]] = []
        for view_id in sorted(registry.identifiers):
            history = [
                {
                    "from": transition.from_state.value,
                    "to": transition.to_state.value,
                    "reason": _bounded_text(
                        transition.reason, MAX_REASON_BYTES, "reason"
                    ),
                    "sequence": transition.sequence,
                    "tsMs": transition.ts_ms,
                }
                for transition in registry.transition_history(view_id)
            ]
            entries.append(
                {
                    "id": _bounded_text(view_id, MAX_ID_BYTES, "view_id"),
                    "state": registry.state(view_id).value,
                    "availability": registry.availability(view_id).value,
                    "stale": registry.stale(view_id),
                    "history": history,
                }
            )
        return entries

    def _provider_section(self) -> dict[str, Any] | None:
        manager = self._provider_manager
        if manager is None:
            return None
        now = self._application.clock.now_ms
        providers: list[dict[str, Any]] = []
        for provider_id in sorted(manager.provider_ids):
            provider = manager.lookup(provider_id)
            if provider is None:
                continue
            counters = provider.counters
            stale_ms = (
                max(0, now - provider.last_good_timestamp_ms)
                if provider.has_good_sample
                else None
            )
            providers.append(
                {
                    "id": _bounded_text(provider_id, MAX_ID_BYTES, "provider_id"),
                    "state": provider.state.json_spelling,
                    "latencyMs": provider.last_poll_duration_ms,
                    "staleMs": stale_ms,
                    "staleAfterMs": provider.config.stale_after_ms,
                    "samples": counters.samples,
                    "dropped": counters.dropped,
                    "malformed": counters.malformed,
                    "failures": counters.failures,
                    "restarts": counters.restarts,
                    "consecutiveFailures": counters.consecutive_failures,
                }
            )
        raw = manager.counters
        return {
            "closed": manager.closed,
            "providers": providers,
            "counters": {
                "sampleQueueRejected": raw.sample_queue_rejected,
                "stateQueueRejected": raw.state_queue_rejected,
                "sampleRecovered": raw.sample_recovered,
                "stateRecovered": raw.state_recovered,
                "orderedDropped": raw.ordered_dropped,
                "stateDropped": raw.state_dropped,
                "flowPauses": raw.flow_pauses,
                "flowResumes": raw.flow_resumes,
                "flowDeferred": raw.flow_deferred,
                "sampleCallbackFailures": raw.sample_callback_failures,
                "stateCallbackFailures": raw.state_callback_failures,
                "stateObserverFailures": raw.state_observer_failures,
            },
        }

    def _worker_census_section(self) -> dict[str, Any]:
        """Project the live worker census of both facilities (RUN-055)."""

        widget_facility = self._application.widget_workers
        widget_section = widget_facility.worker_census()
        widget_live = widget_facility.live_worker_count
        application_section: dict[str, Any] | None = None
        application_live = 0
        workers = self._application_workers
        if workers is not None:
            application_section = workers.worker_census()
            application_live = workers.live_worker_count
        return {
            "bound": MAX_WORKER_CENSUS,
            "truncated": (
                application_live > MAX_WORKER_CENSUS
                or widget_live > MAX_WORKER_CENSUS
            ),
            "total": application_live + widget_live,
            "applicationWorkers": application_section,
            "widgetWorkers": widget_section,
        }

    def _worker_section(self) -> dict[str, Any] | None:
        supervisor = self._worker_supervisor
        if supervisor is None:
            return None
        report = supervisor.inspect()
        workers: list[dict[str, Any]] = []
        for worker in cast("list[dict[str, Any]]", report["workers"]):
            workers.append(
                {
                    "viewId": _bounded_text(
                        worker["view"], MAX_ID_BYTES, "view_id"
                    ),
                    "status": worker["status"],
                    "missedHeartbeats": worker["missed_heartbeats"],
                    "restartAttempts": worker["restart_attempts"],
                    "nextRestartMs": worker["next_restart_ms"],
                    "heartbeatAgeMs": worker["heartbeat_age_ms"],
                    "lastFailure": _bounded_text(
                        worker["last_failure"],
                        MAX_FAILURE_DIGEST_BYTES,
                        "last_failure",
                    ),
                }
            )
        workers.sort(key=lambda worker: worker["viewId"])
        return {
            "runId": _bounded_text(report["run_id"], MAX_ID_BYTES, "run_id"),
            "shuttingDown": report["shutting_down"],
            "workers": workers,
        }


def _frame_stage_durations(metrics: FrameMetrics) -> dict[str, int]:
    stages: dict[str, int] = {}
    for stage, fields in _FRAME_STAGE_MAP:
        stages[stage] = sum(getattr(metrics.stages, field) for field in fields)
    return stages


__all__ = [
    "INVALIDATION_CLASSES",
    "MAX_INVALIDATION_HISTORY",
    "MAX_LIFECYCLE_HISTORY",
    "RUNTIME_DIAGNOSTICS_SCHEMA",
    "InvalidationDiagnostics",
    "RuntimeDiagnostics",
]
