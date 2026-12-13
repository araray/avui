"""Scoped bounded subprocess execution for CPU-heavy Python work."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from enum import Enum
import os
import signal
import struct
import subprocess
import sys
from typing import Any, ParamSpec, TypeVar, cast

from avui.errors import CommandError, LifecycleError

from .application import Application
from .cpu_protocol import (
    CPU_WORKER_SCRIPT,
    DEFAULT_CPU_PAYLOAD_LIMIT,
    MAX_CPU_PAYLOAD_LIMIT,
    MIN_CPU_PAYLOAD_LIMIT,
    CpuProtocolError,
)
from .scope import Scope


_P = ParamSpec("_P")
_R = TypeVar("_R")

DEFAULT_CPU_WORKER_QUEUE_CAPACITY = 16
MAX_CPU_WORKER_QUEUE_CAPACITY = 4096
MAX_CPU_WORKERS = 1024
DEFAULT_CPU_CANCEL_GRACE_MS = 2000
MAX_CPU_CANCEL_GRACE_MS = 60_000


def default_cpu_worker_count() -> int:
    """Use at most one process per detected CPU, under a finite hard cap."""

    return max(1, min(MAX_CPU_WORKERS, os.cpu_count() or 1))


class CpuOverflowPolicy(str, Enum):
    FAIL_FAST = "fail-fast"
    WAIT = "wait"


@dataclass(frozen=True, slots=True)
class CpuWorkerConfig:
    workers: int = 0
    queue_capacity: int = DEFAULT_CPU_WORKER_QUEUE_CAPACITY
    overflow: CpuOverflowPolicy = CpuOverflowPolicy.FAIL_FAST
    cancel_grace_ms: int = DEFAULT_CPU_CANCEL_GRACE_MS
    payload_limit: int = DEFAULT_CPU_PAYLOAD_LIMIT

    def __post_init__(self) -> None:
        if (
            type(self.workers) is not int
            or self.workers < 0
            or self.workers > MAX_CPU_WORKERS
        ):
            raise ValueError(
                f"CPU worker count must be between 0 and {MAX_CPU_WORKERS}"
            )
        if (
            type(self.queue_capacity) is not int
            or not 1 <= self.queue_capacity <= MAX_CPU_WORKER_QUEUE_CAPACITY
        ):
            raise ValueError(
                "CPU worker queue capacity must be between 1 and "
                f"{MAX_CPU_WORKER_QUEUE_CAPACITY}"
            )
        if not isinstance(self.overflow, CpuOverflowPolicy):
            raise TypeError("CPU overflow policy must be a CpuOverflowPolicy")
        if (
            type(self.cancel_grace_ms) is not int
            or not 0 <= self.cancel_grace_ms <= MAX_CPU_CANCEL_GRACE_MS
        ):
            raise ValueError(
                "CPU cancellation grace must be between 0 and "
                f"{MAX_CPU_CANCEL_GRACE_MS} ms"
            )
        if (
            type(self.payload_limit) is not int
            or not MIN_CPU_PAYLOAD_LIMIT
            <= self.payload_limit
            <= MAX_CPU_PAYLOAD_LIMIT
        ):
            raise ValueError(
                "CPU payload limit must be between "
                f"{MIN_CPU_PAYLOAD_LIMIT} and {MAX_CPU_PAYLOAD_LIMIT} bytes"
            )


@dataclass(frozen=True, slots=True)
class CpuWorkerCounters:
    submitted: int = 0
    rejected: int = 0
    active: int = 0
    spawned: int = 0
    completed: int = 0
    failed: int = 0
    cancelled: int = 0
    terminated: int = 0
    killed: int = 0
    protocol_failures: int = 0
    validation_failures: int = 0


class CpuWorkRejectedError(CommandError):
    """The explicit fail-fast result of full CPU worker capacity."""

    def __init__(self, config: CpuWorkerConfig) -> None:
        super().__init__(
            "CPU worker capacity is exhausted",
            code="runtime.cpu_worker_capacity_exhausted",
            retry_safe=True,
            context={
                "workers": config.workers,
                "queue_capacity": config.queue_capacity,
                "overflow_policy": config.overflow.value,
            },
            remediation=(
                "Retry after work completes, select the asynchronous wait overflow "
                "policy, or raise the bounded Application CPU worker limits."
            ),
        )


_KNOWN_PROTOCOL_KINDS = frozenset(
    {
        "arguments_invalid",
        "arguments_not_picklable",
        "awaitable_result",
        "callable_not_importable",
        "function_failed",
        "isolation_failed",
        "payload_too_large",
        "protocol",
        "result_not_picklable",
        "result_too_large",
        "spawn_failed",
        "unsupported_result",
        "unsupported_value",
        "worker_crashed",
    }
)


class CpuWorkerError(CommandError):
    """A structured callable, payload, child, or protocol failure."""

    def __init__(self, error: CpuProtocolError) -> None:
        kind = error.kind if error.kind in _KNOWN_PROTOCOL_KINDS else "protocol"
        context = {"failure": kind}
        if error.exception_type:
            context["exception_type"] = error.exception_type
        super().__init__(
            "CPU worker call failed",
            code=f"runtime.cpu_worker_{kind}",
            retry_safe=kind in {"spawn_failed", "worker_crashed"},
            context=context,
            remediation=(
                "Use an importable synchronous callable and bounded picklable "
                "arguments/results from the documented safe-value subset."
            ),
        )


@dataclass(slots=True, eq=False)
class _CpuCall:
    scope: Scope
    task: asyncio.Task[Any]
    process: asyncio.subprocess.Process | None = None
    cancel_callback: int = 0
    cancel_requested: bool = False
    cancel_deadline: float | None = None
    termination_sent: bool = False
    force_killed: bool = False
    active: bool = False
    done: bool = False


PrepareRequest = Callable[
    [object, tuple[object, ...], dict[str, object], int],
    Awaitable[bytes],
]
ParseResponse = Callable[[bytes, int], Awaitable[object]]


class CpuWorkerFacility:
    """Application-local bounded process concurrency with per-call workers."""

    def __init__(
        self,
        application: Application,
        config: CpuWorkerConfig,
        prepare_request: PrepareRequest,
        parse_response: ParseResponse,
    ) -> None:
        if not isinstance(application, Application):
            raise TypeError("CpuWorkerFacility requires a runtime Application")
        if not isinstance(config, CpuWorkerConfig):
            raise TypeError("CPU worker config must be a CpuWorkerConfig")
        if not callable(prepare_request) or not callable(parse_response):
            raise TypeError("CPU worker protocol adapters must be callable")
        self._application = application
        self._config = (
            replace(config, workers=default_cpu_worker_count())
            if config.workers == 0
            else config
        )
        self._prepare_request = prepare_request
        self._parse_response = parse_response
        self._loop: asyncio.AbstractEventLoop | None = None
        self._process_slots: asyncio.Semaphore | None = None
        self._capacity_event: asyncio.Event | None = None
        self._all_done: asyncio.Event | None = None
        self._available_slots = 0
        self._calls: set[_CpuCall] = set()
        self._counters = CpuWorkerCounters()
        self._closing = False
        self._closed = False

    @property
    def config(self) -> CpuWorkerConfig:
        return self._config

    @property
    def counters(self) -> CpuWorkerCounters:
        return self._counters

    @property
    def started(self) -> bool:
        return self._loop is not None

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def pending(self) -> int:
        return sum(not call.active for call in self._calls)

    @property
    def process_ids(self) -> tuple[int, ...]:
        return tuple(
            sorted(
                process.pid
                for call in self._calls
                if (process := call.process) is not None
                and process.returncode is None
            )
        )

    def _ensure_active(self) -> tuple[asyncio.AbstractEventLoop, Scope]:
        loop = asyncio.get_running_loop()
        coordinator = self._application.async_runtime
        self._application.writer_context.assert_current("submit application CPU work")
        if self._closing or self._closed:
            raise LifecycleError(
                "application CPU worker service is closing",
                code="runtime.cpu_workers_closed",
                context={"application_id": self._application.app_id},
            )
        scope = coordinator.current_scope
        if not coordinator.started or coordinator.closed or scope is None:
            raise LifecycleError(
                "run_cpu requires an active AVUI asyncio runtime",
                code="runtime.cpu_workers_not_running",
                context={"application_id": self._application.app_id},
                remediation=(
                    "Call run_cpu from application, view, provider, or command "
                    "work while await app.run_until_stopped() is active."
                ),
            )
        if self._loop is None:
            self._loop = loop
            self._process_slots = asyncio.Semaphore(self._config.workers)
            self._available_slots = (
                self._config.workers + self._config.queue_capacity
            )
            self._capacity_event = asyncio.Event()
            self._all_done = asyncio.Event()
            self._all_done.set()
        elif self._loop is not loop:
            raise LifecycleError(
                "application CPU worker service belongs to another event loop",
                code="runtime.cpu_workers_loop_mismatch",
                context={"application_id": self._application.app_id},
            )
        return loop, scope

    def _wake_capacity_waiters(self) -> None:
        event = self._capacity_event
        loop = self._loop
        if event is None or loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            event.set()
        else:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                return

    async def _acquire_capacity(self, scope: Scope) -> None:
        event = self._capacity_event
        if event is None:
            raise RuntimeError("CPU worker capacity event is not initialized")
        while True:
            if self._closing or self._closed:
                raise LifecycleError(
                    "application CPU worker service is closing",
                    code="runtime.cpu_workers_closed",
                )
            if scope.cancel_requested or scope.torn_down:
                raise asyncio.CancelledError
            if self._available_slots > 0:
                self._available_slots -= 1
                return
            if self._config.overflow is CpuOverflowPolicy.FAIL_FAST:
                self._counters = replace(
                    self._counters,
                    rejected=self._counters.rejected + 1,
                )
                raise CpuWorkRejectedError(self._config)
            event.clear()
            if self._available_slots > 0:
                continue
            await event.wait()

    def _release_capacity(self) -> None:
        maximum = self._config.workers + self._config.queue_capacity
        self._available_slots = min(maximum, self._available_slots + 1)
        self._wake_capacity_waiters()

    def _request_cancel(self, call: _CpuCall) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return

        def cancel() -> None:
            if call.done or call.cancel_requested:
                return
            call.cancel_requested = True
            call.cancel_deadline = (
                loop.time() + (self._config.cancel_grace_ms / 1000)
            )
            self._counters = replace(
                self._counters,
                cancelled=self._counters.cancelled + 1,
            )
            call.task.cancel()

        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            cancel()
        else:
            try:
                loop.call_soon_threadsafe(cancel)
            except RuntimeError:
                return

    @staticmethod
    def _child_environment() -> dict[str, str]:
        environment = dict(os.environ)
        import_paths: list[str] = []
        for path in sys.path:
            if path and path not in import_paths:
                import_paths.append(path)
        inherited = environment.get("PYTHONPATH", "")
        for path in inherited.split(os.pathsep):
            if path and path not in import_paths:
                import_paths.append(path)
        environment["PYTHONPATH"] = os.pathsep.join(import_paths)
        environment["PYTHONUNBUFFERED"] = "1"
        environment["AVUI_CPU_WORKER"] = "1"
        return environment

    async def _spawn(self) -> asyncio.subprocess.Process:
        creationflags = 0
        if os.name == "nt":
            creationflags = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
        try:
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                CPU_WORKER_SCRIPT,
                "--worker",
                "--limit",
                str(self._config.payload_limit),
                "--parent-pid",
                str(os.getpid()),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                limit=self._config.payload_limit + 4,
                close_fds=True,
                start_new_session=os.name == "posix",
                creationflags=creationflags,
                env=self._child_environment(),
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise CpuProtocolError(
                "spawn_failed",
                "CPU worker process could not be created",
                exception_type=type(error).__name__,
            ) from error
        self._counters = replace(
            self._counters,
            spawned=self._counters.spawned + 1,
        )
        return process

    async def _exchange(
        self,
        process: asyncio.subprocess.Process,
        request: bytes,
    ) -> bytes:
        writer = process.stdin
        reader = process.stdout
        if writer is None or reader is None:
            raise CpuProtocolError("protocol", "CPU worker pipes are unavailable")
        try:
            writer.write(request)
            await writer.drain()
        except (BrokenPipeError, ConnectionError) as error:
            raise CpuProtocolError(
                "worker_crashed",
                "CPU worker closed its request pipe",
            ) from error
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (BrokenPipeError, ConnectionError):
                pass
        try:
            header = await reader.readexactly(4)
            (length,) = struct.unpack(">I", header)
            if length > self._config.payload_limit:
                raise CpuProtocolError(
                    "protocol",
                    "CPU worker response exceeds its byte bound",
                )
            payload = await reader.readexactly(length)
            if await reader.read(1):
                raise CpuProtocolError(
                    "protocol",
                    "CPU worker emitted bytes after its response frame",
                )
        except asyncio.IncompleteReadError as error:
            raise CpuProtocolError(
                "worker_crashed",
                "CPU worker response is truncated",
            ) from error
        return_code = await process.wait()
        if return_code != 0:
            raise CpuProtocolError(
                "worker_crashed",
                "CPU worker exited unsuccessfully",
                exception_type=f"exit-{return_code}",
            )
        return payload

    @staticmethod
    def _signal_process(process: asyncio.subprocess.Process, *, force: bool) -> None:
        if process.returncode is not None:
            return
        try:
            if os.name == "posix":
                os.killpg(
                    process.pid,
                    signal.SIGKILL if force else signal.SIGTERM,
                )
            elif force:
                process.kill()
            else:
                process.terminate()
        except (ProcessLookupError, PermissionError):
            return

    async def _terminate(self, call: _CpuCall) -> None:
        process = call.process
        if process is None or process.returncode is not None:
            return
        loop = self._loop
        assert loop is not None
        if call.cancel_deadline is None:
            call.cancel_deadline = (
                loop.time() + (self._config.cancel_grace_ms / 1000)
            )
        if not call.termination_sent:
            call.termination_sent = True
            self._signal_process(process, force=False)
            self._counters = replace(
                self._counters,
                terminated=self._counters.terminated + 1,
            )
        remaining = max(0.0, call.cancel_deadline - loop.time())
        if remaining:
            try:
                async with asyncio.timeout(remaining):
                    await process.wait()
            except TimeoutError:
                pass
        if process.returncode is None:
            call.force_killed = True
            self._signal_process(process, force=True)
            self._counters = replace(
                self._counters,
                killed=self._counters.killed + 1,
            )
            await process.wait()

    def _remove_call(self, call: _CpuCall) -> None:
        if call.cancel_callback:
            call.scope.remove_cancel_callback(call.cancel_callback)
            call.cancel_callback = 0
        call.done = True
        self._calls.discard(call)
        self._release_capacity()
        all_done = self._all_done
        if not self._calls and all_done is not None:
            all_done.set()

    def _record_failure(self, error: CpuProtocolError) -> None:
        self._counters = replace(
            self._counters,
            failed=self._counters.failed + 1,
            protocol_failures=(
                self._counters.protocol_failures + 1
                if error.kind in {"protocol", "spawn_failed", "worker_crashed"}
                else self._counters.protocol_failures
            ),
        )

    async def run_cpu(
        self,
        function: Callable[_P, _R],
        /,
        *args: _P.args,
        **kwargs: _P.kwargs,
    ) -> _R:
        """Execute one importable synchronous callable in an isolated process."""

        return await self._run_cpu(
            function,
            cast(tuple[object, ...], args),
            cast(dict[str, object], kwargs),
        )

    async def _run_cpu(
        self,
        function: Callable[..., object],
        args: tuple[object, ...],
        kwargs: dict[str, object],
        *,
        state_sink: Callable[[], None] | None = None,
    ) -> object:
        """Execute one prepared CPU call, optionally notifying on activation."""

        loop, scope = self._ensure_active()
        wake_callback = scope.on_cancel(self._wake_capacity_waiters)
        try:
            await self._acquire_capacity(scope)
        finally:
            scope.remove_cancel_callback(wake_callback)

        request: bytes | None = None
        try:
            request = await self._prepare_request(
                function,
                args,
                kwargs,
                self._config.payload_limit,
            )
        except CpuProtocolError as error:
            self._counters = replace(
                self._counters,
                validation_failures=self._counters.validation_failures + 1,
            )
            raise CpuWorkerError(error) from error
        finally:
            if request is None:
                self._release_capacity()

        assert request is not None
        if self._closing or self._closed or scope.cancel_requested:
            self._release_capacity()
            raise asyncio.CancelledError

        task = asyncio.current_task()
        if task is None:
            self._release_capacity()
            raise LifecycleError(
                "run_cpu requires an owning asyncio task",
                code="runtime.cpu_worker_task_missing",
            )
        call = _CpuCall(scope, task)
        self._calls.add(call)
        all_done = self._all_done
        assert all_done is not None
        all_done.clear()
        self._counters = replace(
            self._counters,
            submitted=self._counters.submitted + 1,
        )
        callback = scope.on_cancel(lambda: self._request_cancel(call))
        call.cancel_callback = callback
        if call.done:
            scope.remove_cancel_callback(callback)
            call.cancel_callback = 0

        semaphore = self._process_slots
        assert semaphore is not None
        process_slot = False
        try:
            await semaphore.acquire()
            process_slot = True
            if scope.cancel_requested:
                raise asyncio.CancelledError
            call.active = True
            self._counters = replace(
                self._counters,
                active=self._counters.active + 1,
            )
            if state_sink is not None:
                state_sink()
            call.process = await self._spawn()
            payload = await self._exchange(call.process, request)
            result = await self._parse_response(payload, self._config.payload_limit)
        except asyncio.CancelledError:
            if not call.cancel_requested:
                call.cancel_requested = True
                call.cancel_deadline = (
                    loop.time() + (self._config.cancel_grace_ms / 1000)
                )
                self._counters = replace(
                    self._counters,
                    cancelled=self._counters.cancelled + 1,
                )
            await self._terminate(call)
            raise
        except CpuProtocolError as error:
            self._record_failure(error)
            await self._terminate(call)
            raise CpuWorkerError(error) from error
        except BaseException:
            await self._terminate(call)
            raise
        else:
            self._counters = replace(
                self._counters,
                completed=self._counters.completed + 1,
            )
            return cast(_R, result)
        finally:
            if call.active:
                self._counters = replace(
                    self._counters,
                    active=max(0, self._counters.active - 1),
                )
            if process_slot:
                semaphore.release()
            self._remove_call(call)

    async def shutdown(self) -> None:
        if self._closed:
            return
        self._closing = True
        self._wake_capacity_waiters()
        for call in tuple(self._calls):
            self._request_cancel(call)
        await asyncio.sleep(0)
        all_done = self._all_done
        if self._calls and all_done is not None:
            loop = self._loop
            assert loop is not None
            remaining = max(
                (
                    max(0.0, call.cancel_deadline - loop.time())
                    for call in self._calls
                    if call.cancel_deadline is not None
                ),
                default=0.0,
            )
            try:
                async with asyncio.timeout(remaining + 0.25):
                    await all_done.wait()
            except TimeoutError:
                for call in tuple(self._calls):
                    process = call.process
                    if process is not None and process.returncode is None:
                        self._signal_process(process, force=True)
        self._closed = True

    def close(self) -> None:
        if self._closed:
            return
        self._closing = True
        for call in tuple(self._calls):
            if not call.task.done():
                call.task.cancel()
            process = call.process
            if process is not None and process.returncode is None:
                self._signal_process(process, force=True)
        self._closed = True


__all__ = [
    "DEFAULT_CPU_CANCEL_GRACE_MS",
    "DEFAULT_CPU_PAYLOAD_LIMIT",
    "DEFAULT_CPU_WORKER_QUEUE_CAPACITY",
    "MAX_CPU_CANCEL_GRACE_MS",
    "MAX_CPU_PAYLOAD_LIMIT",
    "MAX_CPU_WORKERS",
    "MAX_CPU_WORKER_QUEUE_CAPACITY",
    "MIN_CPU_PAYLOAD_LIMIT",
    "CpuOverflowPolicy",
    "CpuWorkRejectedError",
    "CpuWorkerConfig",
    "CpuWorkerCounters",
    "CpuWorkerError",
    "CpuWorkerFacility",
    "default_cpu_worker_count",
]
