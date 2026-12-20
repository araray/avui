"""Scoped spawn-safe CPU worker contracts (AVUI-PY-013)."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
from pathlib import Path
import struct

import pytest

from avui import Application, LifecycleError
from avui.backend import HeadlessBackend
from avui.runtime import (
    AppState,
    Application as RuntimeApplication,
    ApplicationWorkers,
    CpuWorkRejectedError,
    CpuWorkerConfig,
    CpuWorkerError,
    MAX_CPU_PAYLOAD_LIMIT,
    MAX_CPU_WORKERS,
    ScopeKind,
    WorkerHandle,
    WorkerLifecycleRecord,
    WorkerState,
    default_cpu_worker_count,
)
from avui.runtime.cpu_protocol import prepare_cpu_request
from avui.widgets import Label
from cpu_worker_fixture import (
    fail,
    ignore_termination,
    inspect_environment,
    return_awaitable,
    return_bytes,
    return_unpicklable,
    return_unsupported,
    wait_for_release,
)


async def _start_application(**worker_options: object) -> tuple[Application, asyncio.Task[int]]:
    app = Application(
        id="cpu-workers",
        backend=HeadlessBackend(),
        **worker_options,  # type: ignore[arg-type]
    )
    app.set_root(Label("cpu workers"))
    running = asyncio.create_task(app.run_until_stopped())
    while app.state is AppState.CREATED:
        await asyncio.sleep(0)
    assert app.state is AppState.RUNNING
    return app, running


async def _stop_application(app: Application, running: asyncio.Task[int]) -> None:
    app.stop(reason="CPU worker test complete")
    assert await asyncio.wait_for(running, timeout=3) == 0


async def _wait_for_path(path: Path) -> None:
    async with asyncio.timeout(3):
        while not path.exists():
            await asyncio.sleep(0.005)


def test_cpu_transport_is_framed_json_not_a_pickled_object_graph() -> None:
    request = prepare_cpu_request(
        inspect_environment,
        ({"bytes": b"safe", "tuple": (1, 2)},),
        {},
        4096,
    )
    (length,) = struct.unpack(">I", request[:4])
    assert length == len(request) - 4
    document = json.loads(request[4:])
    assert document["schema"] == "avui.cpu-call/v1"
    assert document["function"].endswith(":inspect_environment")
    assert request[4:5] == b"{"


@pytest.mark.asyncio
async def test_cpu_service_is_inert_configurable_and_requires_runtime() -> None:
    app = Application(id="inert-cpu-workers")
    assert not app.workers.cpu_started
    assert app.workers.cpu_config.workers == default_cpu_worker_count()
    assert app.workers.cpu_config.queue_capacity == 16
    assert app.workers.cpu_config.payload_limit == 16 * 1024 * 1024
    assert not app.workers.cpu_process_ids
    async with app:
        with pytest.raises(LifecycleError) as rejected:
            await app.workers.run_cpu(inspect_environment, None)
    assert rejected.value.code == "runtime.cpu_workers_not_running"
    assert not app.workers.cpu_started

    with pytest.raises(ValueError, match="CPU worker count"):
        Application(cpu_workers=MAX_CPU_WORKERS + 1)
    with pytest.raises(ValueError, match="queue"):
        Application(cpu_queue_capacity=0)
    with pytest.raises(ValueError, match="payload"):
        Application(cpu_payload_limit=MAX_CPU_PAYLOAD_LIMIT + 1)
    with pytest.raises(ValueError, match="cpu_overflow"):
        Application(cpu_overflow="discard")  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_run_cpu_uses_isolated_spawn_and_safe_value_protocol() -> None:
    app, running = await _start_application(cpu_workers=1)
    value = {
        "blob": b"\x00\x01safe",
        "shape": (2, 3),
        "tags": frozenset({"cpu", "spawn"}),
    }
    result = await app.workers.run_cpu(inspect_environment, value)
    assert isinstance(result, dict)
    assert result["pid"] != os.getpid()
    assert result["stdio_isatty"] == [False, False, False]
    assert result["backend_modules"] == []
    assert result["value"] == value
    counters = app.workers.cpu_counters
    assert (counters.submitted, counters.spawned, counters.completed) == (1, 1, 1)
    assert counters.active == 0
    assert not app.workers.cpu_process_ids
    await _stop_application(app, running)


@pytest.mark.asyncio
async def test_run_cpu_reports_callable_pickling_payload_and_remote_failures() -> None:
    app, running = await _start_application(
        cpu_workers=1,
        cpu_payload_limit=1024,
    )

    offset = 1

    def closure(value: int) -> int:
        return value + offset

    with pytest.raises(CpuWorkerError) as callable_error:
        await app.workers.run_cpu(closure, 1)
    assert callable_error.value.code == "runtime.cpu_worker_callable_not_importable"

    with pytest.raises(CpuWorkerError) as pickling_error:
        await app.workers.run_cpu(inspect_environment, lambda: None)
    assert pickling_error.value.code == "runtime.cpu_worker_arguments_not_picklable"

    with pytest.raises(CpuWorkerError) as payload_error:
        await app.workers.run_cpu(inspect_environment, b"x" * 2000)
    assert payload_error.value.code == "runtime.cpu_worker_payload_too_large"

    with pytest.raises(CpuWorkerError) as remote_error:
        await app.workers.run_cpu(fail)
    assert remote_error.value.code == "runtime.cpu_worker_function_failed"
    assert remote_error.value.context["exception_type"] == "ValueError"
    assert "private CPU failure detail" not in str(remote_error.value)

    with pytest.raises(CpuWorkerError) as result_error:
        await app.workers.run_cpu(return_unpicklable)
    assert result_error.value.code == "runtime.cpu_worker_result_not_picklable"

    with pytest.raises(CpuWorkerError) as safe_result_error:
        await app.workers.run_cpu(return_unsupported)
    assert safe_result_error.value.code == "runtime.cpu_worker_unsupported_result"

    with pytest.raises(CpuWorkerError) as result_size_error:
        await app.workers.run_cpu(return_bytes, 2000)
    assert result_size_error.value.code == "runtime.cpu_worker_result_too_large"

    with pytest.raises(CpuWorkerError) as awaitable_error:
        await app.workers.run_cpu(return_awaitable)
    assert awaitable_error.value.code == "runtime.cpu_worker_awaitable_result"
    assert app.workers.cpu_counters.validation_failures == 3
    assert app.workers.cpu_counters.failed == 5
    await _stop_application(app, running)


@pytest.mark.asyncio
async def test_cpu_fail_fast_capacity_and_queued_cancellation_are_bounded(
    tmp_path: Path,
) -> None:
    app, running = await _start_application(
        cpu_workers=1,
        cpu_queue_capacity=1,
        cpu_overflow="fail-fast",
    )
    started = tmp_path / "started"
    release = tmp_path / "release"
    first = asyncio.create_task(
        app.workers.run_cpu(wait_for_release, str(started), str(release))
    )
    await _wait_for_path(started)
    second = asyncio.create_task(
        app.workers.run_cpu(wait_for_release, str(started), str(release))
    )
    async with asyncio.timeout(3):
        while app.workers.cpu_pending != 1:
            await asyncio.sleep(0.005)

    with pytest.raises(CpuWorkRejectedError) as rejected:
        await app.workers.run_cpu(inspect_environment, None)
    assert rejected.value.code == "runtime.cpu_worker_capacity_exhausted"
    assert rejected.value.retry_safe
    assert app.workers.cpu_pending <= 1

    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second
    assert app.workers.cpu_pending == 0
    release.touch()
    assert await asyncio.wait_for(first, timeout=3) > 0
    counters = app.workers.cpu_counters
    assert (counters.submitted, counters.rejected) == (2, 1)
    assert counters.cancelled == 1
    await _stop_application(app, running)


@pytest.mark.asyncio
async def test_cpu_wait_overflow_is_async_and_never_expands_pending_queue(
    tmp_path: Path,
) -> None:
    app, running = await _start_application(
        cpu_workers=1,
        cpu_queue_capacity=1,
        cpu_overflow="wait",
    )
    started = tmp_path / "wait-started"
    release = tmp_path / "wait-release"
    first = asyncio.create_task(
        app.workers.run_cpu(wait_for_release, str(started), str(release))
    )
    await _wait_for_path(started)
    second = asyncio.create_task(
        app.workers.run_cpu(wait_for_release, str(started), str(release))
    )
    third = asyncio.create_task(app.workers.run_cpu(inspect_environment, "third"))
    await asyncio.sleep(0.05)
    assert not third.done()
    assert app.workers.cpu_pending <= 1

    release.touch()
    results = await asyncio.wait_for(
        asyncio.gather(first, second, third),
        timeout=6,
    )
    assert results[0] > 0 and results[1] > 0
    assert isinstance(results[2], dict)
    assert app.workers.cpu_counters.rejected == 0
    assert app.workers.cpu_counters.completed == 3
    await _stop_application(app, running)


@pytest.mark.asyncio
async def test_run_cpu_inherits_command_scope_without_cancelling_parent(
    tmp_path: Path,
) -> None:
    runtime = RuntimeApplication("scoped-cpu-worker")
    loop = asyncio.get_running_loop()
    runtime.writer_context.bind(loop)
    await runtime.async_runtime.start(loop)
    workers = ApplicationWorkers(
        runtime,
        cpu_config=CpuWorkerConfig(workers=1, queue_capacity=1),
    )
    command = runtime.root_scope.create_child(ScopeKind.COMMAND, "cpu-refresh")
    started = tmp_path / "scope-started"
    release = tmp_path / "scope-release"
    scoped = await runtime.async_runtime.create_task(
        command,
        workers.run_cpu(wait_for_release, str(started), str(release)),
        name="command-cpu-call",
    )
    await _wait_for_path(started)
    command.cancel()
    with pytest.raises(asyncio.CancelledError):
        await scoped
    assert workers.cpu_counters.cancelled == 1
    assert workers.cpu_counters.terminated == 1
    assert not runtime.root_scope.cancel_requested
    assert not workers.cpu_process_ids

    await workers.shutdown()
    await runtime.async_runtime.shutdown(1000)
    runtime.writer_context.unbind()


@pytest.mark.skipif(os.name != "posix", reason="SIGTERM resistance is POSIX-specific")
@pytest.mark.asyncio
async def test_cpu_cancellation_force_kills_uncooperative_process_after_grace(
    tmp_path: Path,
) -> None:
    app, running = await _start_application(
        cpu_workers=1,
        cpu_cancel_grace_ms=50,
    )
    started = tmp_path / "stubborn-started"
    work = asyncio.create_task(app.workers.run_cpu(ignore_termination, str(started)))
    try:
        await _wait_for_path(started)
        process_id = int(started.read_text(encoding="ascii"))

        before = asyncio.get_running_loop().time()
        work.cancel()
        with pytest.raises(asyncio.CancelledError):
            await work
        assert asyncio.get_running_loop().time() - before < 1
        with pytest.raises(ProcessLookupError):
            os.kill(process_id, 0)
        counters = app.workers.cpu_counters
        assert (counters.cancelled, counters.terminated, counters.killed) == (1, 1, 1)
    finally:
        if not work.done():
            work.cancel()
        await asyncio.gather(work, return_exceptions=True)
        await _stop_application(app, running)


@pytest.mark.asyncio
async def test_start_cpu_round_trips_value_and_census(tmp_path: Path) -> None:
    app, running = await _start_application(cpu_workers=1)
    started = tmp_path / "handle-started"
    release = tmp_path / "handle-release"
    handle = await app.workers.start_cpu(
        wait_for_release,
        str(started),
        str(release),
        name="probe",
        group="cpu-probe",
    )
    assert isinstance(handle, WorkerHandle)
    assert handle.name == "probe"
    assert handle.group == "cpu-probe"
    await _wait_for_path(started)
    assert handle.state is WorkerState.RUNNING
    assert app.workers.live_worker_count == 1
    census = app.workers.worker_census()
    assert census["entries"] == [
        {"group": "cpu-probe", "id": handle.id, "name": "probe",
         "state": "running"}
    ]

    release.touch()
    value = await asyncio.wait_for(handle, timeout=3)
    assert isinstance(value, int) and value > 0
    assert value != os.getpid()
    reference = await app.workers.run_cpu(
        wait_for_release, str(started), str(release)
    )
    assert isinstance(reference, int) and reference != os.getpid()
    assert handle.state is WorkerState.COMPLETED
    assert handle.done
    assert app.workers.live_worker_count == 0
    assert app.workers.worker_census()["entries"] == []
    await _stop_application(app, running)


@pytest.mark.asyncio
async def test_start_cpu_cancel_terminates_and_never_rewrites_state(
    tmp_path: Path,
) -> None:
    app, running = await _start_application(cpu_workers=1)
    started = tmp_path / "cancel-started"
    release = tmp_path / "cancel-release"
    handle = await app.workers.start_cpu(
        wait_for_release,
        str(started),
        str(release),
        name="cancellable",
    )
    await _wait_for_path(started)
    assert handle.state is WorkerState.RUNNING
    assert handle.cancel() is True
    assert not handle.cancel(), "second cancel is a no-op"
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(handle, timeout=3)
    assert handle.state is WorkerState.CANCELLED

    release.touch()
    async with asyncio.timeout(3):
        while app.workers.cpu_counters.cancelled != 1:
            await asyncio.sleep(0.005)
    await asyncio.sleep(0.05)
    assert handle.state is WorkerState.CANCELLED, "late result never rewrites"
    assert app.workers.live_worker_count == 0
    await _stop_application(app, running)


@pytest.mark.asyncio
async def test_start_cpu_prepare_failure_is_terminal_failed() -> None:
    app, running = await _start_application(cpu_workers=1)
    offset = 1

    def closure(value: int) -> int:
        return value + offset

    handle = await app.workers.start_cpu(closure, 1, name="unpicklable")
    assert handle.state is WorkerState.PENDING or (
        handle.state is WorkerState.FAILED
    )
    with pytest.raises(CpuWorkerError) as error:
        await asyncio.wait_for(handle, timeout=3)
    assert error.value.code == "runtime.cpu_worker_callable_not_importable"
    assert handle.state is WorkerState.FAILED
    assert handle.done
    assert app.workers.cpu_counters.validation_failures == 1
    assert app.workers.live_worker_count == 0
    await _stop_application(app, running)


@pytest.mark.asyncio
async def test_start_cpu_task_creation_failure_decays_from_pending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = RuntimeApplication("cpu-task-failure")
    loop = asyncio.get_running_loop()
    runtime.writer_context.bind(loop)
    await runtime.async_runtime.start(loop)
    workers = ApplicationWorkers(
        runtime,
        cpu_config=CpuWorkerConfig(workers=1, queue_capacity=1),
    )
    records: list[WorkerLifecycleRecord] = []
    workers.add_worker_observer(records.append)

    async def broken_create_task(*args: object, **kwargs: object) -> None:
        for candidate in args:
            if inspect.iscoroutine(candidate):
                candidate.close()
        raise RuntimeError("task creation failed")

    monkeypatch.setattr(runtime.async_runtime, "create_task", broken_create_task)
    with pytest.raises(RuntimeError):
        await workers.start_cpu(inspect_environment, None, name="orphan")
    runtime.queue.drain(64)
    assert [(r.prior_state, r.new_state) for r in records] == [
        (None, WorkerState.PENDING),
        (WorkerState.PENDING, WorkerState.FAILED),
    ]
    assert records[1].exception_kind == "error"
    assert records[1].name == "orphan"
    assert workers.live_worker_count == 0

    await workers.shutdown()
    await runtime.async_runtime.shutdown(1000)
    runtime.writer_context.unbind()
