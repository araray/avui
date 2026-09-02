"""Scoped public blocking-worker contracts (AVUI-PY-012)."""

from __future__ import annotations

import asyncio
from threading import Event, get_ident

import pytest

from avui import Application, CommandError, LifecycleError
from avui.backend import HeadlessBackend
from avui.runtime import (
    MAX_THREAD_EXECUTOR_WORKERS,
    AppState,
    Application as RuntimeApplication,
    ApplicationWorkers,
    BlockingOverflowPolicy,
    BlockingWorkRejectedError,
    BlockingWorkerConfig,
    ScopeKind,
    default_executor_pool_size,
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
