"""Scoped public blocking-worker contracts (AVUI-PY-012)."""

from __future__ import annotations

import asyncio
from threading import Event, get_ident

import pytest

from avui import Application, CommandError, LifecycleError
from avui.backend import HeadlessBackend
from avui.runtime import (
    MAX_THREAD_EXECUTOR_WORKERS,
    MAX_WORKER_CENSUS,
    AppState,
    Application as RuntimeApplication,
    ApplicationWorkers,
    BlockingOverflowPolicy,
    BlockingWorkRejectedError,
    BlockingWorkerConfig,
    Lane,
    Message,
    ScopeKind,
    WorkerCancelRefusedError,
    WorkerHandle,
    WorkerLifecycleRecord,
    WorkerState,
    default_executor_pool_size,
    lane_capacity,
)
from avui.widgets import Label


async def _start_application(**worker_options: object) -> tuple[Application, asyncio.Task[int]]:
    app = Application(
        id="blocking-workers",
        backend=HeadlessBackend(),
        **worker_options,  # type: ignore[arg-type]
    )
    app.set_root(Label("workers"))
    running = asyncio.create_task(app.run_until_stopped())
    while app.state is AppState.CREATED:
        await asyncio.sleep(0)
    assert app.state is AppState.RUNNING
    return app, running


async def _stop_application(app: Application, running: asyncio.Task[int]) -> None:
    app.stop(reason="worker test complete")
    assert await asyncio.wait_for(running, timeout=2) == 0


@pytest.mark.asyncio
async def test_worker_service_is_inert_configurable_and_requires_runtime() -> None:
    app = Application(id="inert-workers")
    assert not app.workers.started
    assert app.workers.config.workers == default_executor_pool_size()
    assert app.workers.config.queue_capacity == 1024
    assert app.workers.config.cancel_grace_ms == 2000
    assert 1 <= default_executor_pool_size() <= 32
    async with app:
        with pytest.raises(LifecycleError) as rejected:
            await app.workers.run_blocking(lambda: 1)
    assert rejected.value.code == "runtime.blocking_workers_not_running"
    assert not app.workers.started

    with pytest.raises(ValueError, match="queue"):
        Application(blocking_queue_capacity=0)
    with pytest.raises(ValueError, match="worker"):
        Application(blocking_workers=MAX_THREAD_EXECUTOR_WORKERS + 1)
    with pytest.raises(ValueError, match="overflow"):
        Application(blocking_overflow="discard")  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_run_blocking_executes_off_writer_without_stalling_loop() -> None:
    app, running = await _start_application(blocking_workers=1)
    release = Event()
    started = Event()
    writer_thread = get_ident()
    worker_threads: list[int] = []

    def blocking_value(left: int, right: int) -> int:
        worker_threads.append(get_ident())
        started.set()
        assert release.wait(5)
        return left + right

    work = asyncio.create_task(app.workers.run_blocking(blocking_value, 20, 22))
    for _ in range(100):
        if started.is_set():
            break
        await asyncio.sleep(0.001)
    assert started.is_set()
    heartbeat = 0
    for _ in range(10):
        heartbeat += 1
        await asyncio.sleep(0)
    assert heartbeat == 10 and not work.done()

    release.set()
    assert await asyncio.wait_for(work, timeout=1) == 42
    assert worker_threads and worker_threads[0] != writer_thread
    assert app.workers.counters.completed == 1
    assert app.workers.counters.active == 0
    await _stop_application(app, running)


@pytest.mark.asyncio
async def test_fail_fast_overflow_and_queued_cancellation_are_accounted() -> None:
    app, running = await _start_application(
        blocking_workers=1,
        blocking_queue_capacity=1,
        blocking_overflow="fail-fast",
    )
    release = Event()
    started = Event()
    queued_ran = Event()

    def occupy() -> str:
        started.set()
        assert release.wait(5)
        return "first"

    first = asyncio.create_task(app.workers.run_blocking(occupy))
    for _ in range(100):
        if started.is_set():
            break
        await asyncio.sleep(0.001)
    assert started.is_set()
    def run_queued() -> str:
        queued_ran.set()
        return "second"

    second = asyncio.create_task(app.workers.run_blocking(run_queued))
    for _ in range(100):
        executor = app.workers.executor
        if executor is not None and executor.pending == 1:
            break
        await asyncio.sleep(0.001)
    executor = app.workers.executor
    assert executor is not None and executor.pending == 1

    with pytest.raises(BlockingWorkRejectedError) as rejected:
        await app.workers.run_blocking(lambda: "third")
    assert rejected.value.code == "runtime.blocking_worker_capacity_exhausted"
    assert rejected.value.retry_safe
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second
    assert executor.pending == 0
    assert not queued_ran.is_set()

    release.set()
    assert await asyncio.wait_for(first, timeout=1) == "first"
    counters = app.workers.counters
    assert (counters.submitted, counters.rejected) == (2, 1)
    assert (counters.completed, counters.cancelled) == (1, 1)
    assert executor.counters.cancelled == 1
    await _stop_application(app, running)


@pytest.mark.asyncio
async def test_wait_overflow_applies_async_backpressure_without_unbounding_queue() -> None:
    app, running = await _start_application(
        blocking_workers=1,
        blocking_queue_capacity=1,
        blocking_overflow="wait",
    )
    release = Event()
    started = Event()

    def first_value() -> int:
        started.set()
        assert release.wait(5)
        return 1

    first = asyncio.create_task(app.workers.run_blocking(first_value))
    for _ in range(100):
        if started.is_set():
            break
        await asyncio.sleep(0.001)
    second = asyncio.create_task(app.workers.run_blocking(lambda: 2))
    third = asyncio.create_task(app.workers.run_blocking(lambda: 3))
    await asyncio.sleep(0)
    assert not third.done()
    executor = app.workers.executor
    assert executor is not None
    assert executor.pending <= executor.queue_capacity == 1

    release.set()
    assert await asyncio.wait_for(
        asyncio.gather(first, second, third),
        timeout=2,
    ) == [1, 2, 3]
    assert app.workers.counters.rejected == 0
    assert app.workers.counters.completed == 3
    await _stop_application(app, running)


@pytest.mark.asyncio
async def test_application_shutdown_abandons_running_thread_after_bounded_grace() -> None:
    app, running = await _start_application(
        blocking_workers=1,
        blocking_queue_capacity=1,
        blocking_cancel_grace_ms=10,
    )
    release = Event()
    started = Event()

    def never_cooperates() -> str:
        started.set()
        assert release.wait(5)
        return "late"

    work = asyncio.create_task(app.workers.run_blocking(never_cooperates))
    for _ in range(100):
        if started.is_set():
            break
        await asyncio.sleep(0.001)
    assert started.is_set()
    app.stop(reason="cancel blocking work")
    assert await asyncio.wait_for(running, timeout=1) == 0
    with pytest.raises(asyncio.CancelledError):
        await work
    assert app.workers.closed
    assert app.workers.counters.cancelled == 1
    assert app.workers.counters.abandoned == 1

    release.set()
    for _ in range(100):
        if app.workers.counters.active == 0:
            break
        await asyncio.sleep(0.001)
    assert app.workers.counters.active == 0
    assert app.workers.counters.late_results == 1


@pytest.mark.asyncio
async def test_run_blocking_inherits_and_obeys_current_command_scope() -> None:
    runtime = RuntimeApplication("scoped-worker")
    loop = asyncio.get_running_loop()
    runtime.writer_context.bind(loop)
    await runtime.async_runtime.start(loop)
    workers = ApplicationWorkers(
        runtime,
        BlockingWorkerConfig(
            workers=1,
            queue_capacity=1,
            overflow=BlockingOverflowPolicy.FAIL_FAST,
            cancel_grace_ms=100,
        ),
    )
    command = runtime.root_scope.create_child(ScopeKind.COMMAND, "refresh")
    release = Event()
    started = Event()

    def block() -> None:
        started.set()
        assert release.wait(5)

    scoped = await runtime.async_runtime.create_task(
        command,
        workers.run_blocking(block),
        name="command-blocking-call",
    )
    for _ in range(100):
        if started.is_set():
            break
        await asyncio.sleep(0.001)
    command.cancel()
    with pytest.raises(asyncio.CancelledError):
        await scoped
    assert workers.counters.cancelled == 1
    assert not runtime.root_scope.cancel_requested

    release.set()
    for _ in range(100):
        if workers.counters.active == 0:
            break
        await asyncio.sleep(0.001)
    await workers.shutdown()
    await runtime.async_runtime.shutdown(1000)
    runtime.writer_context.unbind()


@pytest.mark.asyncio
async def test_run_blocking_contains_exceptions_and_rejects_async_results() -> None:
    app, running = await _start_application(blocking_workers=1)

    def fail() -> None:
        raise ValueError("worker failed")

    with pytest.raises(ValueError, match="worker failed"):
        await app.workers.run_blocking(fail)

    async def async_result() -> int:
        return 1

    def wrong_shape() -> object:
        return async_result()

    with pytest.raises(CommandError) as rejected:
        await app.workers.run_blocking(wrong_shape)
    assert rejected.value.code == "runtime.blocking_worker_awaitable_result"
    assert app.workers.counters.failed == 2
    await _stop_application(app, running)


@pytest.mark.asyncio
async def test_shutdown_does_not_restart_an_elapsed_cancellation_grace() -> None:
    runtime = RuntimeApplication("elapsed-worker-grace")
    loop = asyncio.get_running_loop()
    runtime.writer_context.bind(loop)
    await runtime.async_runtime.start(loop)
    workers = ApplicationWorkers(
        runtime,
        BlockingWorkerConfig(
            workers=1,
            queue_capacity=1,
            overflow=BlockingOverflowPolicy.FAIL_FAST,
            cancel_grace_ms=100,
        ),
    )
    release = Event()
    started = Event()

    def block() -> None:
        started.set()
        assert release.wait(5)

    work = asyncio.create_task(workers.run_blocking(block))
    for _ in range(100):
        if started.is_set():
            break
        await asyncio.sleep(0.001)
    assert started.is_set()
    work.cancel()
    with pytest.raises(asyncio.CancelledError):
        await work
    await asyncio.sleep(0.12)
    assert workers.counters.abandoned == 1

    before = loop.time()
    await workers.shutdown()
    assert loop.time() - before < 0.05
    release.set()
    await runtime.async_runtime.shutdown(1000)
    runtime.writer_context.unbind()


async def _collect_records(
    app: Application, records: list[WorkerLifecycleRecord], expected: int
) -> None:
    async with asyncio.timeout(3):
        while len(records) < expected:
            await asyncio.sleep(0.001)
    assert len(records) == expected


async def _wait_for_running(
    app: Application, started: Event, records: list[WorkerLifecycleRecord]
) -> None:
    # Worker entry and the writer's posted RUNNING transition are separate
    # observations. Cancellation before the second can legitimately skip it.
    assert await asyncio.to_thread(started.wait, 3)
    await _collect_records(app, records, 2)
    assert records[1].new_state is WorkerState.RUNNING


# Covers AVUI-RUN-049: lifecycle transitions arrive as structured
# records on a bounded observer channel — worker id, name, group, scope,
# prior and new state — with payload-free records and visible overflow.
@pytest.mark.asyncio
async def test_start_blocking_handle_round_trips_value_and_lifecycle() -> None:
    app, running = await _start_application(blocking_workers=1)
    records: list[WorkerLifecycleRecord] = []
    token = app.workers.add_worker_observer(records.append)
    release = Event()
    started = Event()

    def blocking_value(left: int, right: int) -> int:
        started.set()
        assert release.wait(5)
        return left + right

    handle = await app.workers.start_blocking(
        blocking_value,
        20,
        22,
        name="add-worker",
        group="math",
    )
    assert isinstance(handle, WorkerHandle)
    assert handle.id >= 1
    assert handle.name == "add-worker"
    assert handle.group == "math"
    assert not handle.done
    await _wait_for_running(app, started, records)
    assert handle.state is WorkerState.RUNNING
    assert app.workers.live_worker_count == 1
    census = app.workers.worker_census()
    assert census["entries"] == [
        {"group": "math", "id": handle.id, "name": "add-worker",
         "state": "running"}
    ]

    release.set()
    assert await asyncio.wait_for(handle, timeout=2) == 42
    assert await app.workers.run_blocking(blocking_value, 1, 2) == 3
    assert handle.state is WorkerState.COMPLETED
    assert handle.done
    await _collect_records(app, records, 3)
    assert [(r.worker_id, r.prior_state, r.new_state) for r in records] == [
        (handle.id, None, WorkerState.PENDING),
        (handle.id, WorkerState.PENDING, WorkerState.RUNNING),
        (handle.id, WorkerState.RUNNING, WorkerState.COMPLETED),
    ]
    assert records[0].name == "add-worker"
    assert records[0].group == "math"
    assert records[2].scope_kind == "application"
    assert app.workers.live_worker_count == 0
    assert app.workers.worker_census()["entries"] == []
    assert app.workers.remove_worker_observer(token)
    await _stop_application(app, running)


@pytest.mark.asyncio
async def test_handle_failure_and_late_discard_are_terminal() -> None:
    app, running = await _start_application(blocking_workers=1)
    records: list[WorkerLifecycleRecord] = []
    app.workers.add_worker_observer(records.append)
    release = Event()
    started = Event()

    def fail_late() -> int:
        started.set()
        assert release.wait(5)
        raise ValueError("handle failure")

    handle = await app.workers.start_blocking(fail_late, name="failing")
    await _wait_for_running(app, started, records)
    handle.cancel()
    assert not handle.cancel(), "second cancel of a claimed call is a no-op"
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(handle, timeout=2)
    assert handle.state is WorkerState.CANCELLED
    await _collect_records(app, records, 3)
    assert [(r.prior_state, r.new_state) for r in records] == [
        (None, WorkerState.PENDING),
        (WorkerState.PENDING, WorkerState.RUNNING),
        (WorkerState.RUNNING, WorkerState.CANCELLED),
    ]

    release.set()
    for _ in range(100):
        if app.workers.counters.late_results == 1:
            break
        await asyncio.sleep(0.001)
    assert app.workers.counters.late_results == 1
    await asyncio.sleep(0.02)
    assert handle.state is WorkerState.CANCELLED, "late result never rewrites"
    await _collect_records(app, records, 3)
    await _stop_application(app, running)


@pytest.mark.asyncio
async def test_handle_cancel_after_grace_decays_to_abandoned() -> None:
    app, running = await _start_application(
        blocking_workers=1,
        blocking_cancel_grace_ms=50,
    )
    records: list[WorkerLifecycleRecord] = []
    app.workers.add_worker_observer(records.append)
    release = Event()
    started = Event()

    def never_cooperates() -> str:
        started.set()
        assert release.wait(5)
        return "late"

    handle = await app.workers.start_blocking(
        never_cooperates, name="stubborn", group="grace"
    )
    await _wait_for_running(app, started, records)
    assert handle.cancel() is True
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(handle, timeout=2)
    await _collect_records(app, records, 3)
    for _ in range(100):
        if app.workers.counters.abandoned == 1:
            break
        await asyncio.sleep(0.01)
    assert app.workers.counters.abandoned == 1
    await _collect_records(app, records, 4)
    assert records[3].new_state is WorkerState.ABANDONED
    assert records[3].prior_state is WorkerState.CANCELLED
    assert records[3].group == "grace"

    release.set()
    await _stop_application(app, running)


# Covers AVUI-RUN-050: exclusivity removes queued same-group, same-scope
# predecessors and cooperatively cancels running ones; it never crosses
# scope boundaries and cancel_group counts without error on unknown groups.
@pytest.mark.asyncio
async def test_exclusive_cancel_is_scoped_to_one_group_and_scope() -> None:
    runtime = RuntimeApplication("exclusive-workers")
    loop = asyncio.get_running_loop()
    runtime.writer_context.bind(loop)
    await runtime.async_runtime.start(loop)
    workers = ApplicationWorkers(
        runtime,
        BlockingWorkerConfig(
            workers=2,
            queue_capacity=8,
            overflow=BlockingOverflowPolicy.FAIL_FAST,
            cancel_grace_ms=100,
        ),
    )
    release = Event()

    def block(_tag: str) -> None:
        assert release.wait(5)

    scope_a = runtime.root_scope.create_child(ScopeKind.COMMAND, "refresh-a")
    scope_b = runtime.root_scope.create_child(ScopeKind.COMMAND, "refresh-b")

    async def start_exclusive(tag: str) -> WorkerHandle:
        return await workers.start_blocking(
            block, tag, name=tag, group="refresh", exclusive=True,
        )

    first = await asyncio.wait_for(
        await runtime.async_runtime.create_task(
            scope_a, start_exclusive("a"), name="first-refresh"
        ),
        timeout=2,
    )
    second = await asyncio.wait_for(
        await runtime.async_runtime.create_task(
            scope_b, start_exclusive("b"), name="second-refresh"
        ),
        timeout=2,
    )
    for _ in range(100):
        if (
            first.state is WorkerState.RUNNING
            and second.state is WorkerState.RUNNING
        ):
            break
        await asyncio.sleep(0.001)
    assert first.state is WorkerState.RUNNING
    assert second.state is WorkerState.RUNNING

    await asyncio.wait_for(
        await runtime.async_runtime.create_task(
            scope_b, start_exclusive("c"), name="third-refresh"
        ),
        timeout=2,
    )
    for _ in range(100):
        if second.state is WorkerState.CANCELLED:
            break
        await asyncio.sleep(0.001)
    assert second.state is WorkerState.CANCELLED
    assert first.state is WorkerState.RUNNING, "foreign scope is isolated"

    async def cancel_group_call() -> int:
        return workers.cancel_group("refresh")

    ended = await asyncio.wait_for(
        await runtime.async_runtime.create_task(
            scope_b, cancel_group_call(), name="cancel-b"
        ),
        timeout=2,
    )
    assert ended == 1
    assert first.state is WorkerState.RUNNING
    ended = await asyncio.wait_for(
        await runtime.async_runtime.create_task(
            scope_a, cancel_group_call(), name="cancel-a"
        ),
        timeout=2,
    )
    assert ended == 1
    for _ in range(100):
        if first.state is WorkerState.CANCELLED:
            break
        await asyncio.sleep(0.001)
    assert first.state is WorkerState.CANCELLED
    assert workers.cancel_group("refresh") == 0
    assert workers.cancel_group("") == 0

    release.set()
    await workers.shutdown()
    await runtime.async_runtime.shutdown(1000)
    runtime.writer_context.unbind()


# Covers AVUI-RUN-053: cancel() removes queued work, requests
# cooperative cancellation, stays idempotent, and handles of foreign
# scopes are refused with a typed record instead of being missed.
@pytest.mark.asyncio
async def test_handle_cancel_from_foreign_scope_is_refused() -> None:
    runtime = RuntimeApplication("refused-cancel")
    loop = asyncio.get_running_loop()
    runtime.writer_context.bind(loop)
    await runtime.async_runtime.start(loop)
    workers = ApplicationWorkers(
        runtime,
        BlockingWorkerConfig(workers=1, queue_capacity=2),
    )
    release = Event()

    def block() -> None:
        assert release.wait(5)

    scope_a = runtime.root_scope.create_child(ScopeKind.COMMAND, "owner")
    scope_b = runtime.root_scope.create_child(ScopeKind.COMMAND, "foreign")

    async def start_owned() -> WorkerHandle:
        return await workers.start_blocking(block, name="owned")

    handle = await asyncio.wait_for(
        await runtime.async_runtime.create_task(
            scope_a, start_owned(), name="owned-call"
        ),
        timeout=2,
    )
    for _ in range(200):
        if handle.state is WorkerState.RUNNING:
            break
        await asyncio.sleep(0.001)
    assert handle.state is WorkerState.RUNNING

    async def foreign_cancel() -> bool:
        return handle.cancel()

    foreign = await runtime.async_runtime.create_task(
        scope_b, foreign_cancel(), name="foreign-cancel"
    )
    with pytest.raises(WorkerCancelRefusedError) as refused:
        await asyncio.wait_for(foreign, timeout=2)
    assert refused.value.code == "runtime.worker_cancel_scope_refused"
    assert refused.value.retry_safe
    assert handle.state is WorkerState.RUNNING

    async def owning_cancel() -> bool:
        return handle.cancel()

    owning = await runtime.async_runtime.create_task(
        scope_a, owning_cancel(), name="owning-cancel"
    )
    assert await asyncio.wait_for(owning, timeout=2) is True
    for _ in range(100):
        if handle.state is WorkerState.CANCELLED:
            break
        await asyncio.sleep(0.001)
    assert handle.state is WorkerState.CANCELLED

    release.set()
    await workers.shutdown()
    await runtime.async_runtime.shutdown(1000)
    runtime.writer_context.unbind()


@pytest.mark.asyncio
async def test_worker_census_bounds_live_entries_at_the_closed_cap() -> None:
    app, running = await _start_application(
        blocking_workers=2,
        blocking_queue_capacity=1024,
    )
    release = Event()
    started = Event()

    def block(index: int) -> int:
        started.set()
        assert release.wait(10)
        return index

    handles: list[WorkerHandle] = []
    for index in range(MAX_WORKER_CENSUS + 1):
        handle = await app.workers.start_blocking(
            block, index, name=f"census-{index}", group="census"
        )
        handles.append(handle)
    assert started.is_set()
    assert app.workers.live_worker_count == MAX_WORKER_CENSUS + 1
    census = app.workers.worker_census()
    assert len(census["entries"]) == MAX_WORKER_CENSUS
    assert [entry["id"] for entry in census["entries"]] == sorted(
        handle.id for handle in handles
    )[:MAX_WORKER_CENSUS]
    assert census["entries"][0]["state"] in {
        WorkerState.PENDING.value,
        WorkerState.RUNNING.value,
    }

    release.set()
    values = await asyncio.wait_for(
        asyncio.gather(*handles), timeout=10
    )
    assert values == list(range(MAX_WORKER_CENSUS + 1))
    assert app.workers.live_worker_count == 0
    assert app.workers.worker_census()["entries"] == []
    await _stop_application(app, running)


@pytest.mark.asyncio
async def test_worker_event_overflow_is_counted_when_the_lane_is_saturated() -> None:
    runtime = RuntimeApplication("overflow-workers")
    loop = asyncio.get_running_loop()
    runtime.writer_context.bind(loop)
    await runtime.async_runtime.start(loop)
    workers = ApplicationWorkers(
        runtime,
        BlockingWorkerConfig(workers=1, queue_capacity=2),
    )
    for _ in range(lane_capacity(Lane.PROVIDER)):
        assert runtime.queue.post(Message(Lane.PROVIDER, None)) is not None

    handle = await workers.start_blocking(lambda: 1, name="saturated")
    assert await asyncio.wait_for(handle, timeout=2) == 1
    assert workers.event_counters.emitted == 0
    assert workers.event_counters.overflow >= 1
    assert workers.live_worker_count == 0

    runtime.queue.drain(4096)
    await workers.shutdown()
    await runtime.async_runtime.shutdown(1000)
    runtime.writer_context.unbind()


@pytest.mark.asyncio
async def test_observer_capacity_and_handle_input_validation_are_bounded() -> None:
    app, running = await _start_application(blocking_workers=1)
    workers = app.workers
    with pytest.raises(TypeError):
        workers.add_worker_observer("not-callable")  # type: ignore[arg-type]
    tokens = [
        workers.add_worker_observer(lambda _record: None)
        for _ in range(64)
    ]

    with pytest.raises(CommandError) as exhausted:
        workers.add_worker_observer(lambda _record: None)
    assert exhausted.value.code == "runtime.worker_observer_capacity_exhausted"
    assert exhausted.value.retry_safe
    for token in tokens:
        assert workers.remove_worker_observer(token)
    assert not workers.remove_worker_observer(tokens[0])
    assert not workers.remove_worker_observer(0)
    assert not workers.remove_worker_observer("nope")  # type: ignore[arg-type]

    with pytest.raises(TypeError):
        await workers.start_blocking(lambda: 1, group=1)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        await workers.start_blocking(lambda: 1, name=1)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        await workers.start_blocking(lambda: 1, exclusive=1)  # type: ignore[arg-type]

    long_name = "n" * 400
    handle = await workers.start_blocking(
        lambda: 1, name=long_name, group="g" * 80,
    )
    assert handle.name == "n" * 253 + "…"
    assert handle.group == "g" * 61 + "…"
    assert await asyncio.wait_for(handle, timeout=2) == 1
    await _stop_application(app, running)
