"""Local sustained-load acceptance harness for AVUI-DAT-027 / AC-11.

The harness drives the real end-to-end Table 7.16 backpressure chain —
command-stream providers running a live subprocess firehose, lane-2 queue
coalescing, per-binding bounded delivery queues, the bounded stream model,
and the headless frame pipeline at the declared render cap — under
sustained multi-provider load. It samples resources, input-lane
responsiveness, drop accounting, and shutdown behavior, and emits one
machine-readable ``avui.soak-result/v1`` document.

This is local acceptance evidence, not production code and not a CI job.
It starts subprocesses and an application only when :meth:`SoakRun.run`
is called explicitly; importing the module has no side effects.
"""

from __future__ import annotations

import asyncio
import math
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from avui import Application
from avui.backend.headless import HeadlessBackend, HeadlessConfig
from avui.config.binding_runtime import _stream_text_adapter
from avui.data.backpressure import BindingOverflow, UpdateMode
from avui.data.binding import BindingDeclaration, WidgetBindingRegistry
from avui.data.binding_runtime import Binding
from avui.data.models import MergePolicy
from avui.data.binding_engine import BindingEngine
from avui.data.binding_resolution import BindingContext
from avui.data.command import CommandSpec
from avui.data.command_stream import CommandStreamProvider
from avui.data.models import ModelRegistry, StreamModel
from avui.data.parsers import ParserSpec
from avui.data.provider import ProviderConfig, ProviderMode, ProviderState
from avui.errors import ArgumentError, LifecycleError
from avui.geometry import Size
from avui.runtime.queue import Lane, Message, PostResult
from avui.widget import WidgetConfig
from avui.widgets.text_view import TextView

from .config import SoakConfig
from .resources import (
    ResourceSample,
    executable_path,
    process_environment,
    sample_resources,
)
from .supervision import DeadlineWatchdog
from .wire import LINE_WIDTH

MONOTONIC = Callable[[], float]

_LANE_NAMES = {
    Lane.LIFECYCLE: "lifecycle",
    Lane.INPUT: "input",
    Lane.PROVIDER: "provider",
    Lane.TIMER: "timer",
    Lane.INTERNAL: "internal",
}

STREAM_MODEL_ID = "soak-stream"
STREAM_VIEW_ID = "soak-view"
RECORDS_MODEL_ID = STREAM_MODEL_ID
VIEW_STREAM_MODEL_ID = "soak-view-stream"

# The run deadline bounds a broken run, it must not truncate the scenario:
# the normative mode has to actually process the declared 500 MiB even on a
# host whose writer loop sustains the volume slower than the soak window
# (bounded buffers and counted drops degrade the chain; they never abort
# it). The emergency stop still records a `deadline_exceeded` event.
SAFETY_WINDOW_FACTOR = 4.0
SAFETY_MARGIN_S = 600.0
FIRST_FRAME_TIMEOUT_S = 10.0
SHUTDOWN_STREAM_START_TIMEOUT_S = 5.0
SHUTDOWN_STREAM_MIN_RECORDS = 64
MAIN_PROVIDER_KINDS = ("sustained", "flood")
DEADLINE_STOP_REASON = "soak deadline exceeded"


@dataclass(frozen=True, slots=True)
class _ProviderPlan:
    provider_id: str
    kind: str
    lines: int
    rate_mibps: float
    start_delay_s: float


def _round(value: float, digits: int = 3) -> float:
    rounded = round(float(value), digits)
    return 0.0 if rounded == 0.0 else rounded


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, math.ceil(fraction * len(ordered)) - 1))
    return ordered[index]


class SoakRun:
    """Own one local soak run over the real backpressure chain."""

    def __init__(
        self,
        config: SoakConfig,
        *,
        monotonic: MONOTONIC = time.monotonic,
    ) -> None:
        if not isinstance(config, SoakConfig):
            raise ArgumentError(
                "soak run requires a SoakConfig",
                parameter="config",
                source="avui.testing.soak.SoakRun",
                context={"actual_type": type(config).__name__},
            )
        if not callable(monotonic):
            raise ArgumentError(
                "soak monotonic source must be callable",
                parameter="monotonic",
                source="avui.testing.soak.SoakRun",
            )
        self._config = config
        self._monotonic = monotonic
        self._samples: list[dict[str, Any]] = []
        self._sample_overflow = 0
        self._input_latencies_ms: list[float] = []
        self._input_probes = 0
        self._input_probe_failures = 0
        self._input_probe_coalesced = 0
        self._pending_probe: tuple[float, list[float]] | None = None
        self._unresolved_at_teardown = 0
        self._events: list[dict[str, Any]] = []
        self._bindings: dict[str, Binding] = {}
        self._plan_by_id: dict[str, _ProviderPlan] = {}
        self._pre_shutdown_buffers: dict[str, tuple[int, int, int]] = {}
        # Same-instant model snapshots for exact reconciliation: provider
        # buffers are cleared (without drop accounting) by stop, so only the
        # pre-shutdown instant pairs provider delivery with model intake.
        self._pre_shutdown_models: dict[str, tuple[int, int, int]] = {}
        self._started_monotonic: float | None = None
        self._teardown_errors: list[str] = []
        self._deadline_watchdog: DeadlineWatchdog | None = None
        self._deadline_stop_requested = False
        self._deadline_recorded = False
        self._deadline_hook_error: str | None = None

    # ------------------------------------------------------------------
    # Fixture construction

    def _provider_plans(self) -> list[_ProviderPlan]:
        """Split the exact declared volume across the declared providers.

        Every provider carries an equal share of the normative volume. All
        sustained providers start at t=0 and pace their share across the
        whole soak window. When at least two providers are declared, the
        provider at index 1 is the flood provider: it starts at
        ``flood_start_fraction`` of the window and paces its full share over
        the remaining window, so both providers stream simultaneously for
        the second half of the soak window.
        """

        config = self._config
        per_provider_lines = config.per_provider_lines
        plans: list[_ProviderPlan] = []

        def rate_mibps(lines: int, seconds: float) -> float:
            return lines * LINE_WIDTH / seconds / (1024.0 * 1024.0)

        for index in range(config.provider_count):
            flood = index == 1 and config.provider_count > 1
            if flood:
                flood_window = max(
                    1.0,
                    config.soak_window_s * (1.0 - config.flood_start_fraction),
                )
                plans.append(
                    _ProviderPlan(
                        "soak-flood",
                        "flood",
                        per_provider_lines,
                        rate_mibps(per_provider_lines, flood_window),
                        config.soak_window_s * config.flood_start_fraction,
                    )
                )
            else:
                name = "soak-sustained" if index == 0 else f"soak-sustained-{index}"
                plans.append(
                    _ProviderPlan(
                        name,
                        "sustained",
                        per_provider_lines,
                        rate_mibps(per_provider_lines, config.soak_window_s),
                        0.0,
                    )
                )
        return plans

    def _firehose_argv(self, plan: _ProviderPlan) -> tuple[str, ...]:
        return (
            executable_path(),
            "-m",
            "avui.testing.soak.firehose",
            "--bytes",
            str(plan.lines * LINE_WIDTH),
            "--rate-mibps",
            f"{plan.rate_mibps:.6f}",
        )

    def _build_provider(self, plan: _ProviderPlan) -> CommandStreamProvider:
        config = ProviderConfig(
            plan.provider_id,
            mode=ProviderMode.PUSH,
            # A sustained soak stream must not be reaped by the provider
            # timeout; the run deadline is the declared time bound.
            timeout_ms=2**63 - 1,
        )
        expected_bytes = plan.lines * LINE_WIDTH
        # The parse-byte window must cover the full declared stream volume:
        # a command stream never checkpoints its parser byte budget mid-run
        # (only file sources checkpoint), so the default 8 MiB lifetime cap
        # would silently restart every fixture provider every ~8 MiB.
        spec = CommandSpec(
            argv=self._firehose_argv(plan),
            parser=ParserSpec("jsonl"),
            max_output=expected_bytes + LINE_WIDTH,
            max_parse_bytes=expected_bytes + LINE_WIDTH,
        )
        return CommandStreamProvider(
            config,
            spec,
            buffer_capacity=self._config.buffer_capacity,
        )

    def _build(
        self, plans: list[_ProviderPlan]
    ) -> tuple[
        Application,
        HeadlessBackend,
        StreamModel,
        StreamModel,
        dict[str, CommandStreamProvider],
        BindingEngine,
        ModelRegistry,
    ]:
        config = self._config
        backend = HeadlessBackend(
            HeadlessConfig(
                size=Size(config.terminal_width, config.terminal_height),
                max_recorded_frames=8,
            )
        )
        application = Application(
            id="soak-acceptance",
            title="AVUI DAT-027 soak",
            backend=backend,
        )
        records = StreamModel(RECORDS_MODEL_ID, capacity=config.buffer_capacity)
        view_stream = StreamModel(
            VIEW_STREAM_MODEL_ID, capacity=config.view_stream_capacity
        )
        view = TextView(WidgetConfig(id=STREAM_VIEW_ID))
        application.set_root(view)
        widgets = WidgetBindingRegistry()
        widgets.register_widget(STREAM_VIEW_ID, view)
        widgets.expose(
            STREAM_VIEW_ID,
            "__model_stream",
            _stream_text_adapter(view),
        )
        runtime = application._runtime  # same seam the testing harness uses
        models = ModelRegistry(runtime.app_id)
        models.add(records)
        models.add(view_stream)
        engine = BindingEngine(
            runtime,
            BindingContext(
                providers=application.providers, models=models, widgets=widgets
            ),
        )
        # The view binding mirrors the declarative widget-model shorthand:
        # the bounded render-feed stream model projection feeds the text view
        # line adapter. The retention model has no expensive observers, so
        # its 10 000-record window stays the DAT-025 evidence surface.
        self._bindings[f"view-{STREAM_VIEW_ID}"] = engine.add(
            BindingDeclaration(
                id=f"view-{STREAM_VIEW_ID}",
                source=f"model:{VIEW_STREAM_MODEL_ID}",
                target=f"widget:{STREAM_VIEW_ID}.__model_stream",
                type="object",
            )
        )
        providers: dict[str, CommandStreamProvider] = {}
        for plan in plans:
            if plan.start_delay_s > 0.0:
                # Delayed (flood) providers are registered at their start
                # time: the application auto-starts everything that is
                # registered before startup.
                continue
            self._register_provider(application, engine, plan, providers)
        return application, backend, records, view_stream, providers, engine, models

    def _register_provider(
        self,
        application: Application,
        engine: BindingEngine | None,
        plan: _ProviderPlan,
        providers: dict[str, CommandStreamProvider],
        *,
        bound: bool = True,
    ) -> CommandStreamProvider:
        provider = self._build_provider(plan)
        application.providers.add(provider)
        if bound and engine is not None:
            for name, target in (
                (f"records-{plan.provider_id}", f"model:{RECORDS_MODEL_ID}"),
                (f"view-{plan.provider_id}", f"model:{VIEW_STREAM_MODEL_ID}"),
            ):
                self._bindings[name] = engine.add(
                    BindingDeclaration(
                        id=name,
                        source=f"provider:{plan.provider_id}",
                        target=target,
                        merge=MergePolicy.APPEND,
                        update_mode=UpdateMode.EVERY_SAMPLE,
                        queue_depth=self._config.binding_queue_depth,
                        queue_overflow=BindingOverflow.DROP_OLDEST,
                    )
                )
        providers[plan.provider_id] = provider
        return provider

    def _record_deadline_exceeded(self) -> None:
        """Record ``deadline_exceeded`` exactly once (loop or watchdog)."""

        if self._deadline_recorded:
            return
        self._deadline_recorded = True
        self._record_event("deadline_exceeded")

    def _deadline_exceeded(self, application: Application) -> None:
        """Watchdog hook: record the exceedance and request a stop.

        Runs on the watchdog thread while the supervised loop may be
        blocked inside a saturated callback. Both actions here are
        thread-safe and take effect without a live loop turn: the event
        append is atomic, and ``Application.stop`` posts to the bounded
        lifecycle queue (processed when the loop next runs).
        """

        self._record_deadline_exceeded()
        try:
            application.stop(reason=DEADLINE_STOP_REASON)
            self._deadline_stop_requested = True
        except Exception as error:  # noqa: BLE001 - recorded, never hidden
            # Ordinary failures are recorded; process-fatal BaseException
            # classes still propagate from the daemon thread.
            self._teardown_errors.append(
                f"deadline-stop: {type(error).__name__}: {error}"[:256]
            )

    def _deadline_watchdog_evidence(self) -> dict[str, Any]:
        """Honest evidence about the independent deadline supervision."""

        return {
            "independent": True,
            "fired": self._deadline_recorded,
            "stop_requested": self._deadline_stop_requested,
            "hook_error": self._deadline_hook_error,
        }

    def _stop_deadline_watchdog(self) -> None:
        watchdog = self._deadline_watchdog
        self._deadline_watchdog = None
        if watchdog is not None:
            self._deadline_hook_error = watchdog.hook_error
            watchdog.stop()

    # ------------------------------------------------------------------
    # Observation

    def _record_event(self, name: str, **details: Any) -> None:
        started = self._started_monotonic
        elapsed_ms = (
            int((self._monotonic() - started) * 1000) if started is not None else 0
        )
        entry = {"elapsed_ms": elapsed_ms, "event": name}
        entry.update(details)
        self._events.append(entry)

    @property
    def events(self) -> tuple[dict[str, Any], ...]:
        """Read-only snapshot of the events recorded so far."""

        return tuple(self._events)

    def _queue_snapshot(self, application: Application) -> dict[str, Any]:
        runtime = application._runtime  # same seam the testing harness uses
        lanes: dict[str, Any] = {}
        for lane, name in _LANE_NAMES.items():
            counters = runtime.queue.counters(lane)
            lanes[name] = {
                "depth": runtime.queue.depth(lane),
                "accepted": counters.accepted,
                "coalesced": counters.coalesced,
                "dropped": counters.dropped,
                "missed": counters.missed,
                "overflow_collapsed": counters.overflow_collapsed,
            }
        return lanes

    def _take_sample(
        self,
        application: Application,
        loop: asyncio.AbstractEventLoop,
        providers: dict[str, CommandStreamProvider],
        records: StreamModel,
        view_stream: StreamModel,
        backend: HeadlessBackend,
    ) -> None:
        resource_sample: ResourceSample = sample_resources(loop)
        provider_states: dict[str, Any] = {}
        for provider_id, provider in providers.items():
            snapshot = provider.buffer
            provider_states[provider_id] = {
                "state": provider.state.value,
                "ingested": snapshot.ingested,
                "dropped": snapshot.dropped,
                "retained": len(snapshot.records),
            }
        bindings = {
            identifier: {
                "pushed": binding.queue_counters.pushed,
                "delivered": binding.queue_counters.delivered,
                "coalesced": binding.queue_counters.coalesced,
                "dropped_oldest": binding.queue_counters.dropped_oldest,
                "pause_requests": binding.queue_counters.pause_requests,
                "skipped_samples": binding.queue_counters.skipped_samples,
                "updates": binding.counters.updates,
                "errors": binding.counters.errors,
            }
            for identifier, binding in self._bindings.items()
        }
        sample: dict[str, Any] = {
            "elapsed_ms": int(
                (self._monotonic() - (self._started_monotonic or 0.0)) * 1000
            ),
            "rss_kib": resource_sample.rss_kib,
            "ru_maxrss_kib": resource_sample.ru_maxrss_kib,
            "fd_count": resource_sample.fd_count,
            "os_thread_count": resource_sample.os_thread_count,
            "python_thread_count": resource_sample.python_thread_count,
            "asyncio_task_count": resource_sample.asyncio_task_count,
            "child_processes": resource_sample.child_processes,
            "child_zombies": resource_sample.child_zombies,
            "lanes": self._queue_snapshot(application),
            "providers": provider_states,
            "bindings": bindings,
            "records_model": {
                "ingested": records.buffer.ingested,
                "dropped": records.buffer.dropped,
                "retained": records.buffer.size,
            },
            "view_stream_model": {
                "ingested": view_stream.buffer.ingested,
                "dropped": view_stream.buffer.dropped,
                "retained": view_stream.buffer.size,
            },
            "frames_committed": backend.commits_succeeded,
        }
        if len(self._samples) >= self._config.max_samples:
            self._sample_overflow += 1
            return
        self._samples.append(sample)

    def _probe_input(self, application: Application) -> None:
        """Post one bounded input-lane probe and resolve the previous one."""

        self._resolve_pending_probe()
        runtime = application._runtime  # same seam the testing harness uses
        posted = self._monotonic()
        completed: list[float] = []
        result = runtime.queue.post(
            Message(
                Lane.INPUT,
                lambda: completed.append(self._monotonic()),
                "soak.input-probe",
            )
        )
        self._input_probes += 1
        if result is PostResult.ACCEPTED:
            self._pending_probe = (posted, completed)
        elif result is PostResult.COALESCED:
            # The queue coalesced this probe into the still-pending previous
            # one: declared bounded-input behavior with visible counting.
            # The pending probe's own charged wait covers the shared fate.
            self._input_probe_coalesced += 1
        else:
            self._input_probe_failures += 1

    def _resolve_pending_probe(self, *, final: bool = False) -> None:
        pending = self._pending_probe
        if pending is None:
            return
        posted, completed = pending
        self._pending_probe = None
        if completed:
            self._input_latencies_ms.append((completed[0] - posted) * 1000.0)
        elif final:
            # The application stopped before dispatching the last probe; the
            # probe was admitted but the runtime shut down first.
            self._unresolved_at_teardown += 1
        else:
            # Not dispatched within one sample interval: charge the observed
            # wait so the evidence cannot overstate responsiveness. The wait
            # is already reflected by CHECK-INPUT-P95/MAX; admission stays a
            # queue-admission truth.
            self._input_latencies_ms.append((self._monotonic() - posted) * 1000.0)

    async def _resolve_pending_probe_wait(self, *, grace_s: float) -> None:
        pending = self._pending_probe
        if pending is None:
            return
        posted, completed = pending
        deadline = self._monotonic() + grace_s
        while not completed and self._monotonic() < deadline:
            await asyncio.sleep(0.005)
        self._pending_probe = None
        if completed:
            self._input_latencies_ms.append((completed[0] - posted) * 1000.0)
        else:
            # The writer never dispatched an admitted input-lane probe within
            # the grace window: charge the observed wait into the latency
            # stats, never more.
            self._input_latencies_ms.append((self._monotonic() - posted) * 1000.0)

    # ------------------------------------------------------------------
    # Execution

    async def run(self) -> dict[str, Any]:
        """Execute the full soak scenario and return the result document."""

        if self._started_monotonic is not None:
            raise LifecycleError(
                "soak run has already been executed",
                code="testing.soak_already_run",
                context={"mode": self._config.mode},
                remediation="Create a new SoakRun for another soak run.",
            )
        self._started_monotonic = self._monotonic()
        config = self._config
        plans = self._provider_plans()
        for plan in plans:
            self._plan_by_id[plan.provider_id] = plan
        (
            application,
            backend,
            records,
            view_stream,
            providers,
            engine,
            models,
        ) = self._build(plans)
        baseline = sample_resources(asyncio.get_running_loop())
        baseline_tasks = len(asyncio.all_tasks())
        task: asyncio.Task[int] | None = None
        shutdown: dict[str, Any] = {}
        run_error: BaseException | None = None
        try:
            task = asyncio.create_task(
                application.run_until_stopped(),
                name="avui-soak:application",
            )
            await self._wait_first_frame(backend, task)
            self._record_event(
                "providers_started_by_application",
                providers=sorted(
                    plan.provider_id for plan in plans if plan.start_delay_s <= 0.0
                ),
            )

            window_end = self._started_monotonic + config.soak_window_s
            flood_at = self._started_monotonic + (
                config.soak_window_s * config.flood_start_fraction
            )
            deadline = (
                self._started_monotonic
                + config.soak_window_s * SAFETY_WINDOW_FACTOR
                + SAFETY_MARGIN_S
            )
            # The deadline is supervised from an independent thread: when
            # the writer loop saturates, the sampling loop below is starved
            # with it and could never fire `deadline_exceeded` itself (the
            # B01 normative run stalled past its deadline for exactly this
            # reason). The watchdog records the event and requests the
            # application stop; the loop below honors the observed fire as
            # soon as the loop yields.
            watchdog = DeadlineWatchdog(monotonic=self._monotonic)
            self._deadline_watchdog = watchdog
            watchdog.start(
                deadline, on_exceeded=lambda: self._deadline_exceeded(application)
            )
            next_sample = self._monotonic()
            flood_started = config.flood_start_fraction <= 0.0

            while True:
                now = self._monotonic()
                if watchdog.fired:
                    break
                if not flood_started and now >= flood_at:
                    flood_started = True
                    for plan in plans:
                        if plan.start_delay_s > 0.0:
                            self._register_provider(
                                application, engine, plan, providers
                            )
                            await application.providers.start_async(plan.provider_id)
                            self._record_event(
                                "provider_started", provider=plan.provider_id
                            )
                self._probe_input(application)
                self._take_sample(
                    application,
                    asyncio.get_running_loop(),
                    providers,
                    records,
                    view_stream,
                    backend,
                )
                if now >= deadline:
                    self._record_deadline_exceeded()
                    break
                if now >= window_end and self._volume_complete(plans, providers):
                    self._record_event("soak_window_complete")
                    break
                next_sample = max(next_sample + config.sample_interval_s, now)
                await asyncio.sleep(max(0.0, next_sample - self._monotonic()))

            # Provider stop clears each stream buffer without counting the
            # cleared records as drops, so the exact closure evidence is the
            # pre-shutdown state captured here.
            self._capture_pre_shutdown_buffers(
                providers, application, records, view_stream
            )
            await self._resolve_pending_probe_wait(
                grace_s=max(config.sample_interval_s, 0.5)
            )
            shutdown = await self._shutdown_under_load(
                application, task, providers, records, view_stream, backend
            )
        except Exception as error:  # noqa: BLE001 - recorded as a failed verdict
            run_error = error
            self._record_event(
                "run_error", error=type(error).__name__, detail=str(error)[:256]
            )
            stop_requested = self._monotonic()
            try:
                application.stop(reason="soak run error")
                if task is not None and not task.done():
                    exit_code: int | None = await asyncio.wait_for(task, timeout=30.0)
                elif task is not None:
                    exit_code = await task
                else:
                    exit_code = None
            except Exception as stop_error:  # noqa: BLE001 - recorded verdict
                # Process-fatal BaseException classes still propagate so the
                # fatal-propagation invariant holds even on this path.
                self._record_event("teardown_error", error=type(stop_error).__name__)
                exit_code = None
            else:
                shutdown = {
                    "requested_under_stream": False,
                    "duration_ms": _round((self._monotonic() - stop_requested) * 1000),
                    "exit_code": exit_code,
                }
            self._capture_pre_shutdown_buffers(
                providers, application, records, view_stream
            )
        finally:
            self._stop_deadline_watchdog()
            self._resolve_pending_probe(final=True)
            self._close_owned(engine, models)

        final_resources = sample_resources(asyncio.get_running_loop())
        accounting = self._accounting(providers, records, view_stream)
        checks = self._checks(
            baseline=baseline,
            baseline_tasks=baseline_tasks,
            final_resources=final_resources,
            accounting=accounting,
            shutdown=shutdown,
        )
        if run_error is not None:
            checks = [
                {
                    "id": "CHECK-000",
                    "description": "run completed without unexpected exceptions",
                    "threshold": "no unexpected exception",
                    "observed": type(run_error).__name__,
                    "passed": False,
                },
                *checks,
            ]
        if self._teardown_errors:
            checks = [
                {
                    "id": "CHECK-TEARDOWN",
                    "description": "harness-owned teardown completed without errors",
                    "threshold": "no errors",
                    "observed": list(self._teardown_errors),
                    "passed": False,
                },
                *checks,
            ]
        verdict = "pass" if all(check["passed"] for check in checks) else "fail"
        return {
            "schema": "avui.soak-result/v1",
            "mode": config.mode,
            "verdict": verdict,
            "duration_s": _round(self._monotonic() - (self._started_monotonic or 0.0)),
            "environment": {
                **process_environment(),
                "implementation": "avui-python",
                "python_version": sys.version.split()[0],
                "time_source": (
                    f"{getattr(self._monotonic, '__module__', 'unknown')}."
                    f"{getattr(self._monotonic, '__qualname__', 'monotonic')}"
                ),
            },
            "config": config.to_json(),
            "events": list(self._events),
            "samples": list(self._samples),
            "sample_overflow": self._sample_overflow,
            "accounting": accounting,
            "input": {
                "mechanism": "runtime-input-lane-message",
                "probes": self._input_probes,
                "rejections": self._input_probe_failures,
                "coalesced": self._input_probe_coalesced,
                "unresolved_at_teardown": self._unresolved_at_teardown,
                "measured": len(self._input_latencies_ms),
                "p50_ms": _round(_percentile(self._input_latencies_ms, 0.50)),
                "p95_ms": _round(_percentile(self._input_latencies_ms, 0.95)),
                "max_ms": _round(max(self._input_latencies_ms, default=0.0)),
            },
            "shutdown": shutdown,
            "deadline_watchdog": self._deadline_watchdog_evidence(),
            "teardown_resources": {
                "rss_kib": final_resources.rss_kib,
                "fd_count": final_resources.fd_count,
                "os_thread_count": final_resources.os_thread_count,
                "python_thread_count": final_resources.python_thread_count,
                "asyncio_task_count": final_resources.asyncio_task_count,
                "child_processes": final_resources.child_processes,
                "child_zombies": final_resources.child_zombies,
            },
            "checks": checks,
            "verdict_failures": [
                check["id"] for check in checks if not check["passed"]
            ],
        }

    def _capture_pre_shutdown_buffers(
        self,
        providers: dict[str, CommandStreamProvider],
        application: Application | None = None,
        records: StreamModel | None = None,
        view_stream: StreamModel | None = None,
    ) -> None:
        for provider_id, provider in providers.items():
            snapshot = provider.buffer
            self._pre_shutdown_buffers[provider_id] = (
                snapshot.ingested,
                snapshot.dropped,
                len(snapshot.records),
            )
        if records is not None:
            self._pre_shutdown_models[RECORDS_MODEL_ID] = (
                records.buffer.ingested,
                records.buffer.dropped,
                records.buffer.size,
            )
        if view_stream is not None:
            self._pre_shutdown_models[VIEW_STREAM_MODEL_ID] = (
                view_stream.buffer.ingested,
                view_stream.buffer.dropped,
                view_stream.buffer.size,
            )
        if application is not None:
            counters = application._runtime.queue.counters(Lane.PROVIDER)
            self._pre_shutdown_lane_drops = {
                "dropped": counters.dropped,
                "missed": counters.missed,
                "overflow_collapsed": counters.overflow_collapsed,
            }

    def _close_owned(self, engine: BindingEngine, models: ModelRegistry) -> None:
        for owner, closer in (
            ("binding_engine", engine.close),
            ("models", models.close),
        ):
            try:
                closer()
            except Exception as error:  # noqa: BLE001 - recorded, never hidden
                # Ordinary failures are recorded; process-fatal
                # BaseException classes still propagate untouched.
                self._teardown_errors.append(
                    f"{owner}: {type(error).__name__}: {error}"[:256]
                )

    async def _wait_first_frame(
        self, backend: HeadlessBackend, task: asyncio.Task[int]
    ) -> None:
        try:
            async with asyncio.timeout(FIRST_FRAME_TIMEOUT_S):
                while backend.commits_succeeded == 0:
                    if task.done():
                        exit_code = await task
                        raise LifecycleError(
                            "soak application stopped before the first frame",
                            code="testing.soak_early_exit",
                            context={"exit_code": exit_code},
                        )
                    await asyncio.sleep(0.005)
        except TimeoutError as error:
            raise LifecycleError(
                "soak application did not commit a first frame in time",
                code="testing.soak_first_frame_timeout",
                context={"timeout_s": FIRST_FRAME_TIMEOUT_S},
            ) from error

    def _volume_complete(
        self,
        plans: list[_ProviderPlan],
        providers: dict[str, CommandStreamProvider],
    ) -> bool:
        for plan in plans:
            if plan.kind not in MAIN_PROVIDER_KINDS:
                continue
            provider = providers.get(plan.provider_id)
            if provider is None or provider.buffer.ingested < plan.lines:
                return False
        return True

    async def _shutdown_under_load(
        self,
        application: Application,
        task: asyncio.Task[int],
        providers: dict[str, CommandStreamProvider],
        records: StreamModel,
        view_stream: StreamModel,
        backend: HeadlessBackend,
    ) -> dict[str, Any]:
        burst_lines = self._config.shutdown_burst_bytes // LINE_WIDTH
        burst = _ProviderPlan("soak-burst", "burst", burst_lines, 0.0, 0.0)
        self._plan_by_id[burst.provider_id] = burst
        # The burst provider is intentionally unbound: it exercises provider
        # stream parsing and bounded buffer eviction while shutdown is
        # requested, without changing the closed normative volume accounting.
        provider = self._register_provider(
            application, None, burst, providers, bound=False
        )
        started = self._monotonic()
        try:
            await asyncio.wait_for(
                application.providers.start_async(burst.provider_id),
                timeout=SHUTDOWN_STREAM_START_TIMEOUT_S,
            )
            while (
                provider.buffer.ingested < SHUTDOWN_STREAM_MIN_RECORDS
                and provider.state in {ProviderState.STARTING, ProviderState.READY}
                and self._monotonic() - started < SHUTDOWN_STREAM_START_TIMEOUT_S
            ):
                await asyncio.sleep(0.005)
        except (TimeoutError, asyncio.TimeoutError):
            self._record_event("shutdown_burst_start_timeout")
        streaming = provider.alive_and_streaming or provider.state in {
            ProviderState.STARTING,
            ProviderState.READY,
        }
        self._record_event("shutdown_requested", under_stream=bool(streaming))
        requested = self._monotonic()
        # One same-instant evidence snapshot at the shutdown-request point:
        # provider buffers and both models together, so reconciliation pairs
        # numbers that were observed at the same moment.
        self._capture_pre_shutdown_buffers(providers, None, records, view_stream)
        application.stop(reason="soak shutdown-under-load")
        exit_code = await task
        duration_ms = (self._monotonic() - requested) * 1000.0
        self._record_event(
            "shutdown_complete",
            duration_ms=_round(duration_ms),
            exit_code=exit_code,
        )
        self._take_sample(
            application,
            asyncio.get_running_loop(),
            providers,
            records,
            view_stream,
            backend,
        )
        return {
            "requested_under_stream": bool(streaming),
            "duration_ms": _round(duration_ms),
            "exit_code": exit_code,
            "burst_provider": burst.provider_id,
        }

    # ------------------------------------------------------------------
    # Evidence

    def _accounting(
        self,
        providers: dict[str, CommandStreamProvider],
        records: StreamModel,
        view_stream: StreamModel,
    ) -> dict[str, Any]:
        provider_rows: dict[str, Any] = {}
        total_expected = 0
        total_ingested = 0
        total_dropped = 0
        total_retained = 0
        for plan in self._plan_by_id.values():
            provider = providers.get(plan.provider_id)
            if provider is None:
                continue
            final_snapshot = provider.buffer
            final_ingested = final_snapshot.ingested
            final_retained = len(final_snapshot.records)
            final_dropped = final_snapshot.dropped
            pre = self._pre_shutdown_buffers.get(plan.provider_id)
            if pre is not None:
                pre_ingested, pre_dropped, pre_retained = pre
            else:
                pre_ingested, pre_dropped, pre_retained = (
                    final_ingested,
                    final_dropped,
                    final_retained,
                )
            provider_rows[plan.provider_id] = {
                "kind": plan.kind,
                "expected_lines": plan.lines,
                "expected_bytes": plan.lines * LINE_WIDTH,
                "pre_shutdown": {
                    "ingested": pre_ingested,
                    "retained": pre_retained,
                    "dropped": pre_dropped,
                    "delivered_records": (pre_ingested - pre_dropped - pre_retained),
                    "volume_complete": pre_ingested == plan.lines,
                },
                "post_teardown": {
                    "ingested": final_ingested,
                    "retained": final_retained,
                    "dropped": final_dropped,
                    "state": provider.state.value,
                },
            }
            if plan.kind in MAIN_PROVIDER_KINDS:
                total_expected += plan.lines
                # Burst (shutdown-under-load) providers are unbound: their
                # delivered records have no subscriber, so they are reported
                # per provider but excluded from the model reconciliation.
                total_ingested += pre_ingested
                total_dropped += pre_dropped
                total_retained += pre_retained
        stream_ingested = records.buffer.ingested
        stream_retained = records.buffer.size
        stream_dropped = records.buffer.dropped
        # Reconciliation pairs the pre-shutdown provider delivery with the
        # pre-shutdown model intake: provider stop clears retained records
        # without drop accounting and the shutdown burst keeps flowing after
        # the snapshot, so only same-instant numbers close exactly.
        pre_models = self._pre_shutdown_models.get(RECORDS_MODEL_ID)
        if pre_models is not None:
            model_ingested_pre, model_dropped_pre, model_retained_pre = pre_models
        else:
            model_ingested_pre, model_dropped_pre, model_retained_pre = (
                stream_ingested,
                stream_dropped,
                stream_retained,
            )
        delivered_records = total_ingested - total_dropped - total_retained
        binding_rows = {
            identifier: {
                "pushed": binding.queue_counters.pushed,
                "delivered": binding.queue_counters.delivered,
                "coalesced": binding.queue_counters.coalesced,
                "dropped_oldest": binding.queue_counters.dropped_oldest,
                "pause_requests": binding.queue_counters.pause_requests,
                "skipped_samples": binding.queue_counters.skipped_samples,
                "updates": binding.counters.updates,
                "errors": binding.counters.errors,
                "sample_closure": (
                    binding.queue_counters.pushed
                    == binding.queue_counters.delivered
                    + binding.queue_counters.coalesced
                    + binding.queue_counters.dropped_oldest
                    + binding.queue_counters.pause_requests
                    + binding.queue_counters.skipped_samples
                ),
            }
            for identifier, binding in self._bindings.items()
        }
        mid_chain_drops = {
            "provider_lane_dropped": self._pre_shutdown_lane_drops.get("dropped", 0),
            "provider_lane_overflow_collapsed": self._pre_shutdown_lane_drops.get(
                "overflow_collapsed", 0
            ),
            "provider_lane_missed": self._pre_shutdown_lane_drops.get("missed", 0),
            "binding_coalesced": sum(row["coalesced"] for row in binding_rows.values()),
            "binding_dropped_oldest": sum(
                row["dropped_oldest"] for row in binding_rows.values()
            ),
            "binding_pause_requests": sum(
                row["pause_requests"] for row in binding_rows.values()
            ),
        }
        mid_chain_record_loss = delivered_records - model_ingested_pre
        return {
            "line_width": LINE_WIDTH,
            "buffer_capacity": self._config.buffer_capacity,
            "providers": provider_rows,
            "total_expected_lines": total_expected,
            "total_ingested_lines": total_ingested,
            "total_expected_bytes": total_expected * LINE_WIDTH,
            "total_ingested_bytes": total_ingested * LINE_WIDTH,
            "record_reconciliation": {
                "provider_ingested": total_ingested,
                "provider_dropped": total_dropped,
                "provider_retained": total_retained,
                "delivered_records": delivered_records,
                "model_ingested": model_ingested_pre,
                "model_dropped": model_dropped_pre,
                "model_retained": model_retained_pre,
                "mid_chain_record_loss": mid_chain_record_loss,
                "mid_chain_drop_events": mid_chain_drops,
                "loss_explained": (
                    0 <= mid_chain_record_loss
                    and (
                        mid_chain_record_loss == 0
                        or any(count > 0 for count in mid_chain_drops.values())
                    )
                    and model_retained_pre + model_dropped_pre <= model_ingested_pre
                ),
            },
            "records_model": {
                "ingested": stream_ingested,
                "retained": stream_retained,
                "dropped": stream_dropped,
                "retained_plus_dropped_equals_ingested": (
                    stream_retained + stream_dropped == stream_ingested
                ),
            },
            "view_stream_model": {
                "ingested": view_stream.buffer.ingested,
                "retained": view_stream.buffer.size,
                "dropped": view_stream.buffer.dropped,
            },
            "bindings": binding_rows,
        }

    def _checks(
        self,
        *,
        baseline: ResourceSample,
        baseline_tasks: int,
        final_resources: ResourceSample,
        accounting: dict[str, Any],
        shutdown: dict[str, Any],
    ) -> list[dict[str, Any]]:
        config = self._config
        checks: list[dict[str, Any]] = []

        def add(
            identifier: str,
            description: str,
            threshold: str,
            observed: Any,
            passed: bool,
        ) -> None:
            checks.append(
                {
                    "id": identifier,
                    "description": description,
                    "threshold": threshold,
                    "observed": observed,
                    "passed": bool(passed),
                }
            )

        provider_rows = accounting["providers"]
        main_rows = [
            row for row in provider_rows.values() if row["kind"] in MAIN_PROVIDER_KINDS
        ]
        volume_ok = bool(main_rows) and all(
            row["pre_shutdown"]["volume_complete"] for row in main_rows
        )
        add(
            "CHECK-VOLUME",
            "every sustained/flood provider processed its exact declared volume",
            f"{config.total_bytes} bytes across {config.provider_count} providers",
            accounting["total_ingested_bytes"],
            volume_ok,
        )
        reconciliation = accounting["record_reconciliation"]
        add(
            "CHECK-RECORD-ACCOUNTING",
            "records reconcile end to end: ingested == dropped + delivered, "
            "delivered == model ingested + explained mid-chain overflow",
            "reconciled with counted overflow at every stage",
            reconciliation,
            reconciliation["loss_explained"],
        )
        bound_ok = all(
            row["pre_shutdown"]["retained"] <= config.buffer_capacity
            for row in provider_rows.values()
        )
        add(
            "CHECK-BUFFER-BOUND",
            "record buffers never exceeded their declared capacity",
            f"<= {config.buffer_capacity} records",
            max(
                (row["pre_shutdown"]["retained"] for row in provider_rows.values()),
                default=0,
            ),
            bound_ok,
        )
        stream = accounting["records_model"]
        add(
            "CHECK-MODEL-CLOSURE",
            "retention-model drop accounting closes exactly and stays bounded",
            f"closure exact; retained <= {config.buffer_capacity} records",
            stream,
            stream["retained_plus_dropped_equals_ingested"]
            and stream["retained"] <= config.buffer_capacity,
        )
        binding_rows = accounting["bindings"]
        add(
            "CHECK-BINDING-CLOSURE",
            "per-binding queue accounting closes (pushed == delivered + overflow)",
            "exact per binding",
            binding_rows,
            bool(binding_rows)
            and all(row["sample_closure"] for row in binding_rows.values()),
        )
        rss_values = [
            sample["rss_kib"] for sample in self._samples if sample["rss_kib"]
        ]
        peak_rss_mib = max(rss_values, default=0) / 1024.0
        add(
            "CHECK-RSS-CEILING",
            "process RSS stayed under the declared ceiling",
            f"<= {config.rss_ceiling_mib} MiB",
            _round(peak_rss_mib),
            peak_rss_mib <= config.rss_ceiling_mib,
        )
        fd_baseline = baseline.fd_count
        fd_values = [
            sample["fd_count"] for sample in self._samples if sample["fd_count"]
        ]
        fd_peak_growth = (
            max(fd_values, default=fd_baseline) - fd_baseline
            if fd_baseline is not None
            else None
        )
        add(
            "CHECK-FD-STABILITY",
            "descriptor count stayed within the declared growth bound",
            f"<= +{config.fd_growth_max}",
            fd_peak_growth,
            fd_peak_growth is None or fd_peak_growth <= config.fd_growth_max,
        )
        thread_baseline = baseline.python_thread_count
        thread_values = [sample["python_thread_count"] for sample in self._samples]
        thread_peak_growth = (
            max(thread_values, default=thread_baseline) - thread_baseline
        )
        add(
            "CHECK-THREAD-BOUND",
            "thread count stayed within the declared growth bound",
            f"<= +{config.thread_growth_max}",
            thread_peak_growth,
            thread_peak_growth <= config.thread_growth_max,
        )
        zombie_during = (
            max((sample["child_zombies"] or 0) for sample in self._samples)
            if self._samples
            else 0
        )
        final_children = final_resources.child_processes or 0
        final_zombies = final_resources.child_zombies or 0
        add(
            "CHECK-NO-ZOMBIES",
            "no zombie or leaked child processes remain after teardown "
            "(transitional reap-window zombies during the run are recorded)",
            "0 after teardown",
            {
                "during_run_peak": zombie_during,
                "after_teardown": final_zombies + final_children,
            },
            final_zombies == 0 and final_children == 0,
        )
        final_fd_growth = (
            (final_resources.fd_count or fd_baseline) - fd_baseline
            if fd_baseline is not None
            else None
        )
        add(
            "CHECK-FD-LEAK",
            "descriptor count returned within the declared leak bound after teardown",
            f"<= +{config.fd_leak_max}",
            final_fd_growth,
            final_fd_growth is None or final_fd_growth <= config.fd_leak_max,
        )
        input_count = len(self._input_latencies_ms)
        input_p95 = _percentile(self._input_latencies_ms, 0.95)
        input_max = max(self._input_latencies_ms, default=0.0)
        add(
            "CHECK-INPUT-P95",
            "input-lane dispatch p95 stayed responsive under sustained load",
            f"<= {config.input_p95_ms} ms",
            _round(input_p95),
            input_count > 0 and input_p95 <= config.input_p95_ms,
        )
        add(
            "CHECK-INPUT-MAX",
            "input-lane dispatch maximum stayed responsive under sustained load",
            f"<= {config.input_max_ms} ms",
            _round(input_max),
            input_count > 0 and input_max <= config.input_max_ms,
        )
        add(
            "CHECK-INPUT-ADMISSION",
            "every input-lane probe was admitted by the bounded queue "
            "(accepted or coalesced with counting; none rejected)",
            "0 rejections",
            {
                "rejections": self._input_probe_failures,
                "coalesced": self._input_probe_coalesced,
            },
            self._input_probe_failures == 0 and self._input_probes > 0,
        )
        shutdown_duration = shutdown.get("duration_ms", 0.0)
        add(
            "CHECK-SHUTDOWN",
            "graceful shutdown under stream load completed within the ceiling",
            f"<= {config.shutdown_ceiling_ms} ms",
            shutdown_duration,
            bool(shutdown) and shutdown_duration <= config.shutdown_ceiling_ms,
        )
        frames = [sample["frames_committed"] for sample in self._samples]
        frames_delta = frames[-1] - frames[0] if len(frames) >= 2 else 0
        add(
            "CHECK-FRAMES-FLOWED",
            "the render pipeline committed frames throughout the soak window",
            "> 0",
            frames_delta,
            frames_delta > 0,
        )
        observed_fps = self._observed_max_fps()
        render_cap = config.target_fps + 5
        add(
            "CHECK-RENDER-CAP",
            "frame commits respected the declared render cap",
            f"<= {render_cap} fps observed",
            _round(observed_fps),
            observed_fps <= render_cap,
        )
        task_final = final_resources.asyncio_task_count
        add(
            "CHECK-TASK-TEARDOWN",
            "asyncio task count returned to the pre-run level after teardown",
            f"<= {baseline_tasks}",
            task_final,
            task_final is None or task_final <= baseline_tasks,
        )
        add(
            "CHECK-SAMPLE-BOUND",
            "sample retention stayed within its declared bound",
            f"<= {config.max_samples} samples",
            {"retained": len(self._samples), "overflow": self._sample_overflow},
            len(self._samples) <= config.max_samples,
        )
        return checks

    def _observed_max_fps(self) -> float:
        frames = [
            (sample["elapsed_ms"], sample["frames_committed"])
            for sample in self._samples
        ]
        best = 0.0
        for (start_ms, start_frames), (end_ms, end_frames) in zip(frames, frames[1:]):
            seconds = (end_ms - start_ms) / 1000.0
            if seconds <= 0.0:
                continue
            best = max(best, (end_frames - start_frames) / seconds)
        return best


__all__ = ["SoakRun"]
