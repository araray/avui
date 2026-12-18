"""Worker scalar progress and per-call deadlines (AVUI-RUN-051, AVUI-RUN-052).

RUN-051: one latest-value-coalesced PROVIDER message per worker with counted
rejection, a bounded observer channel, and a thread-local worker context
that never raises inside running user code. RUN-052: per-call
``deadline_ms`` bounds (0 disables, (0, 600_000]), cooperative
cancellation, and the typed retry-safe deadline error. The golden test
pins the four-frame display-list stream shared byte-identically with the
C++ runtime.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from threading import Event
import time

import pytest

from avui import CommandError
from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Point, Rect, Size
from avui.render import FramePipeline, Painter
from avui.render.pipeline import Paintable
from avui.runtime import (
    Application as RuntimeApplication,
    ApplicationWorkers,
    BlockingOverflowPolicy,
    BlockingWorkerConfig,
    CpuWorkerConfig,
    Lane,
    MAX_WORKER_DEADLINE_MS,
    MAX_WORKER_OBSERVERS,
    Message,
    RuntimeQueue,
    Scheduler,
    ScopeKind,
    VirtualClock,
    WidgetWorkerCompletion,
    WidgetWorkerErrorCode,
    WidgetWorkerFacility,
    WorkerContextError,
    WorkerDeadlineExceededError,
    WorkerExecutionContext,
    WorkerHandle,
    WorkerLifecycleRecord,
    WorkerProgressCounters,
    WorkerProgressRecord,
    WorkerState,
    canonical_worker_progress,
    current_worker,
    installed_worker_context,
    lane_capacity,
    qualified_widget_worker_name,
    validated_worker_deadline,
    validated_worker_progress,
    worker_progress_document,
)
from cpu_worker_fixture import wait_for_release

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = ROOT / "tests/golden/display-lists/r6_worker_progress.jsonl"

_progress_started = Event()
_progress_release = Event()
_probe_started = Event()
_probe_abort = Event()
_probe_cancel_seen = Event()
_probe_finished = Event()
_blocking_started = Event()
_blocking_release = Event()


def _reset_progress_gate() -> None:
    _progress_started.clear()
    _progress_release.clear()
    _probe_started.clear()
    _probe_abort.clear()
    _probe_cancel_seen.clear()
    _probe_finished.clear()


def _reset_blocking_gate() -> None:
    _blocking_started.clear()
    _blocking_release.clear()


def _wait_for_provider_depth(queue: RuntimeQueue, depth: int) -> None:
    deadline = time.monotonic() + 5
    while queue.depth(Lane.PROVIDER) < depth and time.monotonic() < deadline:
        time.sleep(0.001)
    assert queue.depth(Lane.PROVIDER) >= depth


def _progressing_payload(payload: object) -> object:
    """Report every step scalar, then park on the module gate."""

    assert isinstance(payload, dict)
    steps = payload["steps"]
    assert isinstance(steps, int)
    context = current_worker()
    for index in range(1, steps + 1):
        context.progress(index, steps)
    _progress_started.set()
    if not _progress_release.wait(5):
        raise RuntimeError("progress gate timed out")
    return {"value": steps}


def _cancel_probe_payload(_payload: object) -> object:
    """Report once, then poll the cooperative cancellation probe."""

    context = current_worker()
    context.progress(1, 2)
    _probe_started.set()
    deadline = time.monotonic() + 5
    while not context.cancel_requested:
        if _probe_abort.wait(0.005) or time.monotonic() >= deadline:
            break
    if context.cancel_requested:
        _probe_cancel_seen.set()
    _probe_finished.set()
    return {"value": 1}


def _capture_payload(_payload: object) -> object:
    """Capture the installed worker context and finish immediately."""

    _CAPTURED.append(current_worker())
    return None


_CAPTURED: list[WorkerExecutionContext] = []


def _blocking_progress(steps: int) -> int:
    """Report every step scalar, then park on the blocking gate."""

    context = current_worker()
    for index in range(1, steps + 1):
        context.progress(index, steps)
    _blocking_started.set()
    if not _blocking_release.wait(5):
        raise RuntimeError("blocking gate timed out")
    return steps


def _blocking_park() -> int:
    _blocking_started.set()
    if not _blocking_release.wait(5):
        raise RuntimeError("blocking gate timed out")
    return 7


def _contextless_payload() -> int:
    """Untracked calls run with no worker context installed."""

    current_worker()
    return 1


def _facility(completion_timeout_ms: int = 25_000) -> (
    tuple[VirtualClock, RuntimeQueue, Scheduler, WidgetWorkerFacility]
):
    clock = VirtualClock()
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    facility = WidgetWorkerFacility(
        queue,
        scheduler,
        max_workers=1,
        max_pending=2,
        completion_timeout_ms=completion_timeout_ms,
    )
    assert facility.registry.add(_progressing_payload, "test").ok
    assert facility.registry.add(_cancel_probe_payload, "test").ok
    assert facility.registry.add(_capture_payload, "test").ok
    return clock, queue, scheduler, facility


def test_progress_reports_coalesce_to_latest_value_per_worker() -> None:
    _reset_progress_gate()
    _clock, queue, _scheduler, facility = _facility()
    records: list[WorkerProgressRecord] = []
    assert facility.add_progress_observer(records.append) >= 1
    completions: list[WidgetWorkerCompletion] = []
    submission = facility.submit(
        qualified_widget_worker_name(_progressing_payload),
        {"steps": 12},
        completions.append,
        name="worker",
        group="group",
    )
    assert submission.accepted
    assert _progress_started.wait(5)

    counters = facility.progress_counters
    assert counters == WorkerProgressCounters(
        reported=12, emitted=1, coalesced=11, rejected=0, observer_failures=0
    )
    _wait_for_provider_depth(queue, 1)
    queue.drain()
    assert len(records) == 1
    assert records[0].worker_id == submission.task_id
    assert records[0].name == "worker"
    assert records[0].group == "group"
    assert records[0].completed == 12
    assert records[0].total == 12

    _progress_release.set()
    _wait_for_provider_depth(queue, 1)
    queue.drain()
    assert len(completions) == 1
    assert completions[0].ok and completions[0].result == {"value": 12}
    facility.close()


def test_progress_rejection_under_shutdown_admission_is_counted() -> None:
    _reset_progress_gate()
    _clock, queue, _scheduler, facility = _facility()
    completions: list[WidgetWorkerCompletion] = []
    submission = facility.submit(
        qualified_widget_worker_name(_progressing_payload),
        {"steps": 12},
        completions.append,
    )
    assert submission.accepted
    assert _progress_started.wait(5)

    queue.set_shutdown_admission(True)
    assert facility.report_progress(submission.task_id, 1, 10) is False
    counters = facility.progress_counters
    assert counters.reported == 13
    assert counters.emitted == 1
    assert counters.coalesced == 11
    assert counters.rejected == 1
    queue.set_shutdown_admission(False)

    _wait_for_provider_depth(queue, 1)
    queue.drain()

    _progress_release.set()
    _wait_for_provider_depth(queue, 1)
    queue.drain()
    assert len(completions) == 1 and completions[0].ok
    facility.close()


def test_progress_post_at_lane_capacity_is_accepted_with_drop_oldest() -> None:
    _reset_progress_gate()
    _clock, queue, _scheduler, facility = _facility()
    records: list[WorkerProgressRecord] = []
    facility.add_progress_observer(records.append)
    submission = facility.submit(
        qualified_widget_worker_name(_progressing_payload),
        {"steps": 1},
        lambda _completion: None,
    )
    assert submission.accepted
    assert _progress_started.wait(5)
    _wait_for_provider_depth(queue, 1)
    queue.drain()
    assert len(records) == 1 and records[0].completed == 1

    for index in range(lane_capacity(Lane.PROVIDER)):
        queue.post(
            Message(
                Lane.PROVIDER,
                lambda: None,
                coalesce_key=f"progress-filler:{index}",
            )
        )
    assert facility.report_progress(submission.task_id, 2, 2) is True
    counters = facility.progress_counters
    assert counters.reported == 2
    assert counters.emitted == 2
    assert counters.coalesced == 0
    assert counters.rejected == 0
    assert queue.counters(Lane.PROVIDER).dropped == 1
    deadline = time.monotonic() + 5
    while len(records) < 2 and time.monotonic() < deadline:
        queue.drain()
    assert len(records) == 2
    assert records[1].completed == 2 and records[1].total == 2

    _progress_release.set()
    facility.close()


def test_worker_context_is_scoped_to_running_calls() -> None:
    with pytest.raises(WorkerContextError) as missing:
        current_worker()
    assert missing.value.code == "runtime.worker_context_missing"

    context = WorkerExecutionContext(
        progress_reporter=lambda completed, total=None: True,
        cancel_probe=lambda: False,
    )
    with installed_worker_context(context):
        assert current_worker() is context
    with pytest.raises(WorkerContextError):
        current_worker()

    _reset_progress_gate()
    _CAPTURED.clear()
    _clock, queue, _scheduler, facility = _facility()
    completions: list[WidgetWorkerCompletion] = []
    submission = facility.submit(
        qualified_widget_worker_name(_capture_payload),
        None,
        completions.append,
    )
    assert submission.accepted
    _wait_for_provider_depth(queue, 1)
    queue.drain()
    assert len(_CAPTURED) == 1
    assert isinstance(_CAPTURED[0], WorkerExecutionContext)
    assert len(completions) == 1 and completions[0].ok
    facility.close()


def test_progress_observers_are_bounded_and_removable() -> None:
    _clock, _queue, _scheduler, facility = _facility()
    with pytest.raises(TypeError):
        facility.add_progress_observer("not-callable")  # type: ignore[arg-type]
    tokens = [
        facility.add_progress_observer(lambda _record: None)
        for _ in range(MAX_WORKER_OBSERVERS)
    ]
    assert len(tokens) == MAX_WORKER_OBSERVERS
    with pytest.raises(CommandError) as exhausted:
        facility.add_progress_observer(lambda _record: None)
    assert exhausted.value.code == "runtime.worker_observer_capacity_exhausted"
    assert exhausted.value.retry_safe
    assert facility.remove_progress_observer(tokens[0]) is True
    assert facility.add_progress_observer(lambda _record: None) >= 1
    assert facility.remove_progress_observer(0) is False
    assert facility.remove_progress_observer(999_999) is False
    facility.close()


def test_failing_progress_observer_is_counted_and_isolated() -> None:
    _reset_progress_gate()
    _clock, queue, _scheduler, facility = _facility()
    good: list[WorkerProgressRecord] = []

    def bad_observer(_record: WorkerProgressRecord) -> None:
        raise RuntimeError("observer failed")

    facility.add_progress_observer(bad_observer)
    facility.add_progress_observer(good.append)
    completions: list[WidgetWorkerCompletion] = []
    submission = facility.submit(
        qualified_widget_worker_name(_progressing_payload),
        {"steps": 1},
        completions.append,
    )
    assert submission.accepted
    assert _progress_started.wait(5)
    _wait_for_provider_depth(queue, 1)
    queue.drain()
    assert len(good) == 1 and good[0].completed == 1
    assert facility.progress_counters.observer_failures == 1

    _progress_release.set()
    facility.close()


def test_progress_scalars_and_documents_are_validated() -> None:
    assert validated_worker_progress(3) == (3, None)
    assert validated_worker_progress(3, 5) == (3, 5)
    with pytest.raises(TypeError):
        validated_worker_progress("3")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        validated_worker_progress(True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        validated_worker_progress(-1)
    with pytest.raises(TypeError):
        validated_worker_progress(1, "4")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        validated_worker_progress(1, -2)

    record = WorkerProgressRecord(9, "worker", "group", 3, None)
    assert worker_progress_document(record) == {
        "workerId": 9,
        "name": "worker",
        "group": "group",
        "completed": 3,
        "total": None,
    }
    assert canonical_worker_progress(record) == (
        '{"completed":3,"group":"group","name":"worker",'
        '"total":null,"workerId":9}'
    )

    _clock, _queue, _scheduler, facility = _facility()
    with pytest.raises(TypeError):
        facility.report_progress(1, "2")  # type: ignore[arg-type]
    assert facility.report_progress("not-an-id", 1) is False
    assert facility.report_progress(0, 1) is False
    assert facility.report_progress(999_999, 1) is False
    assert facility.progress_counters == WorkerProgressCounters()

    completions: list[WidgetWorkerCompletion] = []
    submission = facility.submit(
        qualified_widget_worker_name(_capture_payload),
        None,
        completions.append,
    )
    assert submission.accepted
    _wait_for_provider_depth(_queue, 1)
    _queue.drain()
    assert completions[0].ok
    assert facility.report_progress(submission.task_id, 1, 1) is False
    assert facility.progress_counters == WorkerProgressCounters()
    facility.close()


def test_worker_deadline_values_are_validated_before_submission() -> None:
    assert validated_worker_deadline(None) is None
    assert validated_worker_deadline(0) == 0
    assert validated_worker_deadline(1) == 1
    assert validated_worker_deadline(MAX_WORKER_DEADLINE_MS) == (
        MAX_WORKER_DEADLINE_MS
    )
    with pytest.raises(ValueError):
        validated_worker_deadline(-1)
    with pytest.raises(ValueError):
        validated_worker_deadline(MAX_WORKER_DEADLINE_MS + 1)
    with pytest.raises(TypeError):
        validated_worker_deadline("50")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        validated_worker_deadline(True)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        validated_worker_deadline(3.5)  # type: ignore[arg-type]

    _clock, _queue, _scheduler, facility = _facility()
    name = qualified_widget_worker_name(_progressing_payload)
    with pytest.raises(TypeError):
        facility.submit(name, None, lambda _c: None, deadline_ms="50")  # noqa: E501
    with pytest.raises(ValueError):
        facility.submit(
            name, None, lambda _c: None, deadline_ms=MAX_WORKER_DEADLINE_MS + 1
        )
    assert facility.counters.rejected == 0
    facility.close()


def test_widget_deadline_expires_as_cooperative_cancel() -> None:
    _reset_progress_gate()
    clock, queue, scheduler, facility = _facility()
    lifecycle: list[WorkerLifecycleRecord] = []
    facility.add_worker_observer(lifecycle.append)
    completions: list[WidgetWorkerCompletion] = []
    submission = facility.submit(
        qualified_widget_worker_name(_cancel_probe_payload),
        None,
        completions.append,
        deadline_ms=50,
    )
    assert submission.accepted
    assert _probe_started.wait(5)
    assert facility.cancel_requested(submission.task_id) is False

    clock.advance_ms(50)
    assert scheduler.run_due() == 1
    queue.drain()
    queue.drain()
    assert len(completions) == 1
    assert completions[0].error is WidgetWorkerErrorCode.DEADLINE_EXCEEDED
    counters = facility.counters
    assert counters.timed_out == 1
    assert counters.late_discarded == 1
    assert facility.cancel_requested(submission.task_id) is True
    assert facility.snapshot(submission.task_id).state is WorkerState.FAILED
    assert any(
        record.worker_id == submission.task_id
        and record.new_state is WorkerState.FAILED
        and record.exception_kind == "timeout"
        for record in lifecycle
    )
    assert _probe_cancel_seen.wait(5)
    assert _probe_finished.wait(5)
    queue.drain()
    assert len(completions) == 1, "late completion is discarded"
    facility.close()


def test_widget_deadline_zero_disables_the_timer() -> None:
    _reset_progress_gate()
    clock, queue, scheduler, facility = _facility()
    completions: list[WidgetWorkerCompletion] = []
    submission = facility.submit(
        qualified_widget_worker_name(_cancel_probe_payload),
        None,
        completions.append,
        deadline_ms=0,
    )
    assert submission.accepted
    assert _probe_started.wait(5)

    clock.advance_ms(MAX_WORKER_DEADLINE_MS)
    assert scheduler.run_due() == 0
    assert facility.snapshot(submission.task_id).state is WorkerState.RUNNING

    assert facility.cancel(submission.task_id) is True
    assert _probe_cancel_seen.wait(5)
    assert _probe_finished.wait(5)
    queue.drain()
    assert completions == [], "cancel delivers no completion"
    facility.close()


def test_widget_deadline_none_keeps_completion_timeout() -> None:
    _reset_progress_gate()
    clock, queue, scheduler, facility = _facility(completion_timeout_ms=25)
    completions: list[WidgetWorkerCompletion] = []
    submission = facility.submit(
        qualified_widget_worker_name(_cancel_probe_payload),
        None,
        completions.append,
    )
    assert submission.accepted
    assert _probe_started.wait(5)

    clock.advance_ms(25)
    assert scheduler.run_due() == 1
    queue.drain()
    assert len(completions) == 1
    assert completions[0].error is WidgetWorkerErrorCode.COMPLETION_TIMEOUT
    assert facility.cancel_requested(submission.task_id) is False

    _probe_abort.set()
    assert _probe_finished.wait(5)
    queue.drain()
    assert len(completions) == 1, "late completion is discarded"
    facility.close()


class _ProgressTile(Paintable):
    """A deterministic Label-style paintable driven by the test scenario."""

    def __init__(self) -> None:
        self._text = "idle"

    def set_text(self, text: str) -> None:
        self._text = text

    def measure(self, available: Size) -> Size:
        return Size(min(len(self._text), available.width), 1)

    def arrange(self, final_rect: Rect) -> None:
        return None

    def paint(self, painter: Painter) -> None:
        painter.write_text(Point(0, 0), self._text)


def _golden_stream() -> list[str]:
    """The four-frame worker-progress scenario (shared with the C++ runtime).

    Frame 1: the mounted idle tile. Frame 2: a 12-step call parks with
    its latest scalar on screen. Frame 3: a 3-step call at t=100. Frame
    4: a deadline-bounded 99-step call coalesces "99/99" onto the
    provider lane, then the deadline overwrites "deadline" in one drain.
    """

    clock = VirtualClock()
    backend = HeadlessBackend(HeadlessConfig(size=Size(80, 24)))
    backend.initialize()
    application = RuntimeApplication("golden", clock)
    pipeline = FramePipeline(backend, clock)
    frames: list[str] = []
    pipeline.set_sequence_source(application.next_sequence)
    pipeline.set_frame_observer(
        lambda frame: frames.append(frame.serialize())
    )
    facility = application.widget_workers
    assert facility.registry.add(_progressing_payload, "test").ok
    tile = _ProgressTile()
    records: list[WorkerProgressRecord] = []

    def on_progress(record: WorkerProgressRecord) -> None:
        records.append(record)
        tile.set_text(f"{record.completed}/{record.total}")
        pipeline.invalidate_all()

    def on_completion(completion: WidgetWorkerCompletion) -> None:
        if completion.error is WidgetWorkerErrorCode.DEADLINE_EXCEEDED:
            tile.set_text("deadline")
            pipeline.invalidate_all()

    assert facility.add_progress_observer(on_progress) >= 1
    pipeline.mount("tiles", tile)
    application.drain(128)

    metrics = pipeline.render_frame()
    assert metrics is not None and metrics.commit_succeeded

    def submit(steps: int, deadline_ms: int | None = None) -> int:
        _reset_progress_gate()
        submission = facility.submit(
            qualified_widget_worker_name(_progressing_payload),
            {"steps": steps},
            on_completion,
            name="golden-worker",
            group="golden",
            deadline_ms=deadline_ms,
        )
        assert submission.accepted
        assert _progress_started.wait(5)
        return submission.task_id

    submit(12)
    clock.advance(50)
    application.drain(128)
    metrics = pipeline.render_frame()
    assert metrics is not None and metrics.commit_succeeded

    _progress_release.set()
    _wait_for_provider_depth(application.queue, 1)
    _reset_progress_gate()
    application.drain(128)

    submit(3)
    clock.advance(50)
    application.drain(128)
    metrics = pipeline.render_frame()
    assert metrics is not None and metrics.commit_succeeded

    _progress_release.set()
    _wait_for_provider_depth(application.queue, 1)
    _reset_progress_gate()
    application.drain(128)

    submit(99, deadline_ms=50)
    clock.advance(50)
    application.drain(128)
    metrics = pipeline.render_frame()
    assert metrics is not None and metrics.commit_succeeded

    _progress_release.set()
    deadline = time.monotonic() + 5
    while facility.counters.completed < 3 and time.monotonic() < deadline:
        time.sleep(0.001)
    assert facility.counters.completed == 3
    application.drain(128)
    facility.close()
    return frames


def test_worker_progress_golden_stream_is_stable() -> None:
    stream = "\n".join(_golden_stream()) + "\n"
    lines = stream.splitlines()
    assert len(lines) == 4
    assert lines[0] != lines[1] and lines[1] != lines[2]
    assert lines[2] != lines[3] and lines[0] != lines[3]
    assert '"g":"i"' in lines[0] and '"g":"/"' not in lines[0]
    assert '"g":"2"' in lines[1]
    assert '"g":"3"' in lines[2]
    assert '"g":"a"' in lines[3]

    if os.environ.get("AVUI_UPDATE_GOLDEN") == "1":
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(stream, encoding="utf-8")
        return
    assert GOLDEN.exists(), (
        f"missing golden file {GOLDEN} (regenerate with AVUI_UPDATE_GOLDEN=1)"
    )
    assert GOLDEN.read_text(encoding="utf-8") == stream, (
        f"worker-progress stream diverged from {GOLDEN} "
        f"(regenerate with AVUI_UPDATE_GOLDEN=1)"
    )


def test_worker_progress_golden_scenario_is_restart_stable() -> None:
    first = _golden_stream()
    second = _golden_stream()
    assert first == second


# --- blocking facility (asyncio runtime topology) ---------------------


async def _blocking_runtime(
    cancel_grace_ms: int = 2000,
) -> tuple[
    RuntimeApplication,
    VirtualClock,
    ApplicationWorkers,
]:
    clock = VirtualClock()
    runtime = RuntimeApplication("worker-progress-deadlines", clock)
    loop = asyncio.get_running_loop()
    runtime.writer_context.bind(loop)
    await runtime.async_runtime.start(loop)
    workers = ApplicationWorkers(
        runtime,
        BlockingWorkerConfig(
            workers=1,
            queue_capacity=1,
            overflow=BlockingOverflowPolicy.FAIL_FAST,
            cancel_grace_ms=cancel_grace_ms,
        ),
    )
    return runtime, clock, workers


async def _teardown_runtime(
    runtime: RuntimeApplication, workers: ApplicationWorkers
) -> None:
    await workers.shutdown()
    await runtime.async_runtime.shutdown(1000)
    runtime.writer_context.unbind()


@pytest.mark.asyncio
async def test_blocking_progress_coalesces_per_call() -> None:
    _reset_blocking_gate()
    runtime, _clock, workers = await _blocking_runtime()
    records: list[WorkerProgressRecord] = []
    workers.add_progress_observer(records.append)
    handle = await workers.start_blocking(
        _blocking_progress,
        12,
        name="blocking-progress",
        group="blocking-group",
    )
    assert _blocking_started.wait(5)

    counters = workers.progress_counters
    assert counters == WorkerProgressCounters(
        reported=12, emitted=1, coalesced=11, rejected=0, observer_failures=0
    )
    runtime.drain_once()
    assert len(records) == 1
    assert records[0].worker_id == handle.id
    assert records[0].name == "blocking-progress"
    assert records[0].group == "blocking-group"
    assert records[0].completed == 12 and records[0].total == 12

    _blocking_release.set()
    assert await asyncio.wait_for(handle, timeout=5) == 12
    assert handle.progress(1) is False, "terminal call refuses progress"
    await _teardown_runtime(runtime, workers)


@pytest.mark.asyncio
async def test_blocking_deadline_expires_typed_and_abandons_after_grace() -> (
    None
):
    _reset_blocking_gate()
    runtime, clock, workers = await _blocking_runtime(cancel_grace_ms=100)
    handle = await workers.start_blocking(
        _blocking_park,
        name="deadline-park",
        deadline_ms=50,
    )
    assert _blocking_started.wait(5)

    clock.advance(50)
    runtime.drain_once()
    with pytest.raises(WorkerDeadlineExceededError) as exceeded:
        await asyncio.wait_for(handle, timeout=5)
    error = exceeded.value
    assert error.code == "runtime.worker_deadline_exceeded"
    assert error.retry_safe is True
    assert error.context == {"workerId": handle.id, "deadlineMs": 50}
    assert workers.counters.cancelled == 1
    assert handle.state is WorkerState.CANCELLED

    await asyncio.sleep(0.12)
    assert workers.counters.abandoned == 1
    assert handle.state is WorkerState.ABANDONED

    _blocking_release.set()
    await asyncio.sleep(0.05)
    assert workers.counters.late_results == 1
    assert handle.state is WorkerState.ABANDONED, "late result never rewrites"
    await _teardown_runtime(runtime, workers)


@pytest.mark.asyncio
async def test_blocking_deadline_zero_disables_the_timer() -> None:
    _reset_blocking_gate()
    runtime, clock, workers = await _blocking_runtime()
    handle = await workers.start_blocking(
        _blocking_park,
        name="undeadlined-park",
        deadline_ms=0,
    )
    assert _blocking_started.wait(5)
    for _ in range(100):
        if handle.state is WorkerState.RUNNING:
            break
        await asyncio.sleep(0.001)

    clock.advance(MAX_WORKER_DEADLINE_MS)
    assert runtime.scheduler.run_due() == 0
    assert handle.state is WorkerState.RUNNING

    _blocking_release.set()
    assert await asyncio.wait_for(handle, timeout=5) == 7
    assert workers.counters.completed == 1
    assert workers.counters.cancelled == 0
    await _teardown_runtime(runtime, workers)


@pytest.mark.asyncio
async def test_untracked_run_blocking_has_no_worker_context() -> None:
    runtime, _clock, workers = await _blocking_runtime()
    with pytest.raises(WorkerContextError) as missing:
        await asyncio.wait_for(
            workers.run_blocking(_contextless_payload), timeout=5
        )
    assert missing.value.code == "runtime.worker_context_missing"
    await _teardown_runtime(runtime, workers)


# --- CPU facility (child-process topology, one bounded test) ------------


async def _wait_for_path(path: Path) -> None:
    async with asyncio.timeout(3):
        while not path.exists():
            await asyncio.sleep(0.005)


@pytest.mark.asyncio
async def test_start_cpu_deadline_expires_cooperatively(tmp_path: Path) -> (
    None
):
    """A CPU deadline resolves the handle with the typed error and never
    disturbs the owning runtime: the call is submitted through a command
    scope, so the failing driver closes only that scope's task group."""

    clock = VirtualClock()
    runtime = RuntimeApplication("cpu-deadline", clock)
    loop = asyncio.get_running_loop()
    runtime.writer_context.bind(loop)
    await runtime.async_runtime.start(loop)
    workers = ApplicationWorkers(
        runtime,
        cpu_config=CpuWorkerConfig(workers=1, queue_capacity=1),
    )
    started = tmp_path / "deadline-started"
    release = tmp_path / "deadline-release"
    submission_scope = runtime.root_scope.create_child(
        ScopeKind.COMMAND, "cpu-deadline-submit"
    )

    async def submit() -> WorkerHandle:
        return await workers.start_cpu(
            wait_for_release,
            str(started),
            str(release),
            name="deadline-cpu",
            deadline_ms=50,
        )

    submission = await runtime.async_runtime.create_task(
        submission_scope, submit(), name="cpu-deadline-submit"
    )
    handle = await submission
    await _wait_for_path(started)
    assert handle.state is WorkerState.RUNNING

    clock.advance(50)
    assert runtime.scheduler.run_due() == 1
    runtime.drain_once()
    with pytest.raises(WorkerDeadlineExceededError) as exceeded:
        await asyncio.wait_for(handle, timeout=5)
    assert exceeded.value.code == "runtime.worker_deadline_exceeded"
    assert exceeded.value.context == {
        "workerId": handle.id,
        "deadlineMs": 50,
    }
    assert handle.state is WorkerState.CANCELLED

    release.touch()
    async with asyncio.timeout(3):
        while workers.cpu_counters.cancelled != 1:
            await asyncio.sleep(0.005)
    await asyncio.sleep(0.05)
    assert handle.state is WorkerState.CANCELLED
    assert workers.live_worker_count == 0

    await workers.shutdown()
    await runtime.async_runtime.shutdown(1000)
    runtime.writer_context.unbind()
