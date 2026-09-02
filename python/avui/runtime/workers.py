"""Scoped bounded worker services for the asyncio runtime (AVUI-PY-012)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum
import inspect
import threading
from typing import Any, ParamSpec, TypeVar, cast

from avui.errors import CommandError, LifecycleError

from .application import Application
from .cpu_protocol import parse_cpu_response, prepare_cpu_request
from .cpu_workers import (
    CpuWorkerConfig,
    CpuWorkerCounters,
    CpuWorkerFacility,
)
from .executor import (
    DEFAULT_THREAD_EXECUTOR_QUEUE_CAPACITY,
    MAX_THREAD_EXECUTOR_QUEUE_CAPACITY,
    MAX_THREAD_EXECUTOR_WORKERS,
    ThreadExecutor,
    ThreadExecutorSubmission,
    ThreadWorkState,
    default_executor_pool_size,
)
from .scope import Scope

_P = ParamSpec("_P")
_R = TypeVar("_R")

DEFAULT_BLOCKING_CANCEL_GRACE_MS = 2000
MAX_BLOCKING_CANCEL_GRACE_MS = 60_000


class BlockingOverflowPolicy(str, Enum):
    FAIL_FAST = "fail-fast"
    WAIT = "wait"


@dataclass(frozen=True, slots=True)
class BlockingWorkerConfig:
    workers: int = 0
    queue_capacity: int = DEFAULT_THREAD_EXECUTOR_QUEUE_CAPACITY
    overflow: BlockingOverflowPolicy = BlockingOverflowPolicy.FAIL_FAST
    cancel_grace_ms: int = DEFAULT_BLOCKING_CANCEL_GRACE_MS

    def __post_init__(self) -> None:
        if (
            type(self.workers) is not int
            or self.workers < 0
            or self.workers > MAX_THREAD_EXECUTOR_WORKERS
        ):
            raise ValueError(
                "blocking worker count must be between 0 and "
                f"{MAX_THREAD_EXECUTOR_WORKERS}"
            )
        if (
            type(self.queue_capacity) is not int
            or not 1 <= self.queue_capacity <= MAX_THREAD_EXECUTOR_QUEUE_CAPACITY
        ):
            raise ValueError(
                "blocking worker queue capacity must be between 1 and "
                f"{MAX_THREAD_EXECUTOR_QUEUE_CAPACITY}"
            )
        if not isinstance(self.overflow, BlockingOverflowPolicy):
            raise TypeError("blocking overflow policy must be a BlockingOverflowPolicy")
        if (
            type(self.cancel_grace_ms) is not int
            or not 0 <= self.cancel_grace_ms <= MAX_BLOCKING_CANCEL_GRACE_MS
        ):
            raise ValueError(
                "blocking cancellation grace must be between 0 and "
                f"{MAX_BLOCKING_CANCEL_GRACE_MS} ms"
            )


@dataclass(frozen=True, slots=True)
class BlockingWorkerCounters:
    submitted: int = 0
    rejected: int = 0
    active: int = 0
    completed: int = 0
    failed: int = 0
    cancelled: int = 0
    abandoned: int = 0
    late_results: int = 0


class BlockingWorkRejectedError(CommandError):
    """The explicit fail-fast result of a full bounded worker facility."""

    def __init__(self, config: BlockingWorkerConfig) -> None:
        super().__init__(
            "blocking worker capacity is exhausted",
            code="runtime.blocking_worker_capacity_exhausted",
            retry_safe=True,
            context={
                "workers": config.workers,
                "queue_capacity": config.queue_capacity,
                "overflow_policy": config.overflow.value,
            },
            remediation=(
                "Retry after work completes, select the asynchronous wait overflow "
                "policy, or raise the bounded Application worker limits."
            ),
        )


@dataclass(slots=True, eq=False)
class _BlockingCall:
    scope: Scope
    future: asyncio.Future[Any]
    submission: ThreadExecutorSubmission | None = None
    cancel_callback: int = 0
    abandon_timer: asyncio.TimerHandle | None = None
    cancel_deadline: float | None = None
    cancelled: bool = False
    abandoned: bool = False
    done: bool = False


class ApplicationWorkers:
    """Application-local, lazily started bounded worker facilities."""

    def __init__(
        self,
        application: Application,
        config: BlockingWorkerConfig | None = None,
        cpu_config: CpuWorkerConfig | None = None,
    ) -> None:
        if not isinstance(application, Application):
            raise TypeError("ApplicationWorkers requires a runtime Application")
        if config is not None and not isinstance(config, BlockingWorkerConfig):
            raise TypeError("worker config must be a BlockingWorkerConfig or None")
        if cpu_config is not None and not isinstance(cpu_config, CpuWorkerConfig):
            raise TypeError("CPU worker config must be a CpuWorkerConfig or None")
        self._application = application
        selected_config = config or BlockingWorkerConfig()
        self._config = (
            replace(selected_config, workers=default_executor_pool_size())
            if selected_config.workers == 0
            else selected_config
        )
        self._loop: asyncio.AbstractEventLoop | None = None
        self._executor: ThreadExecutor | None = None
        self._available_slots = 0
        self._capacity_event: asyncio.Event | None = None
        self._all_done: asyncio.Event | None = None
        self._calls: set[_BlockingCall] = set()
        self._counters = BlockingWorkerCounters()
        self._closing = False
        self._closed = False
        self._cpu = CpuWorkerFacility(
            application,
            cpu_config or CpuWorkerConfig(),
            self._prepare_cpu_request,
            self._parse_cpu_response,
        )

    @property
    def config(self) -> BlockingWorkerConfig:
        return self._config

    @property
    def counters(self) -> BlockingWorkerCounters:
        return self._counters

    @property
    def started(self) -> bool:
        return self._executor is not None

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def executor(self) -> ThreadExecutor | None:
        """Expose bounded diagnostics without granting backend capability."""

        return self._executor

    @property
    def cpu_config(self) -> CpuWorkerConfig:
        return self._cpu.config

    @property
    def cpu_counters(self) -> CpuWorkerCounters:
        return self._cpu.counters

    @property
    def cpu_started(self) -> bool:
        return self._cpu.started

    @property
    def cpu_pending(self) -> int:
        return self._cpu.pending

    @property
    def cpu_process_ids(self) -> tuple[int, ...]:
        return self._cpu.process_ids

    def _ensure_active(self) -> tuple[asyncio.AbstractEventLoop, Scope]:
        loop = asyncio.get_running_loop()
        coordinator = self._application.async_runtime
        self._application.writer_context.assert_current(
            "submit application blocking work"
        )
        if self._closing or self._closed:
            raise LifecycleError(
                "application worker service is closing",
                code="runtime.blocking_workers_closed",
                context={"application_id": self._application.app_id},
            )
        scope = coordinator.current_scope
        if not coordinator.started or coordinator.closed or scope is None:
            raise LifecycleError(
                "run_blocking requires an active AVUI asyncio runtime",
                code="runtime.blocking_workers_not_running",
                context={"application_id": self._application.app_id},
                remediation=(
                    "Call run_blocking from application, view, provider, or command "
                    "work while await app.run_until_stopped() is active."
                ),
            )
        if self._loop is None:
            self._loop = loop
            self._executor = ThreadExecutor(
                self._config.workers,
                self._config.queue_capacity,
            )
            assert self._executor.threads > 0
            self._available_slots = (
                self._executor.threads + self._executor.queue_capacity
            )
            self._capacity_event = asyncio.Event()
            self._all_done = asyncio.Event()
            self._all_done.set()
        elif self._loop is not loop:
            raise LifecycleError(
                "application worker service belongs to another event loop",
                code="runtime.blocking_workers_loop_mismatch",
                context={"application_id": self._application.app_id},
            )
        return loop, scope

    def _wake_capacity_waiters(self) -> None:
        loop = self._loop
        event = self._capacity_event
        if loop is None or event is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            event.set()
            return
        try:
            loop.call_soon_threadsafe(event.set)
        except RuntimeError:
            return

    async def _acquire_slot(self, scope: Scope) -> None:
        event = self._capacity_event
        if event is None:
            raise RuntimeError("blocking worker capacity event is not initialized")
        while True:
            if self._closing or self._closed:
                raise LifecycleError(
                    "application worker service is closing",
                    code="runtime.blocking_workers_closed",
                )
            if scope.cancel_requested or scope.torn_down:
                raise asyncio.CancelledError
            if self._available_slots > 0:
                self._available_slots -= 1
                return
            if self._config.overflow is BlockingOverflowPolicy.FAIL_FAST:
                self._counters = replace(
                    self._counters,
                    rejected=self._counters.rejected + 1,
                )
                raise BlockingWorkRejectedError(self._config)
            event.clear()
            if self._available_slots > 0:
                continue
            await event.wait()

    def _release_slot(self) -> None:
        executor = self._executor
        if executor is None:
            return
        maximum = executor.threads + executor.queue_capacity
        self._available_slots = min(maximum, self._available_slots + 1)
        self._wake_capacity_waiters()

    def _post_to_loop(self, callback: Callable[[], None]) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(callback)
        except RuntimeError:
            return

    def _remove_call(self, call: _BlockingCall) -> None:
        if call.cancel_callback:
            call.scope.remove_cancel_callback(call.cancel_callback)
            call.cancel_callback = 0
        timer, call.abandon_timer = call.abandon_timer, None
        if timer is not None:
            timer.cancel()
        self._calls.discard(call)
        self._release_slot()
        all_done = self._all_done
        if not self._calls and all_done is not None:
            all_done.set()

    def _finish_call(
        self,
        call: _BlockingCall,
        result: object,
        error: BaseException | None,
    ) -> None:
        if call.done:
            return
        call.done = True
        counters = replace(
            self._counters,
            active=max(0, self._counters.active - 1),
        )
        if call.cancelled:
            self._counters = replace(
                counters,
                late_results=counters.late_results + 1,
            )
        elif error is not None:
            self._counters = replace(counters, failed=counters.failed + 1)
            if not call.future.done():
                call.future.set_exception(error)
        else:
            self._counters = replace(
                counters,
                completed=counters.completed + 1,
            )
            if not call.future.done():
                call.future.set_result(result)
        self._remove_call(call)

    def _mark_abandoned(self, call: _BlockingCall) -> None:
        call.abandon_timer = None
        if call.done or call.abandoned:
            return
        call.abandoned = True
        self._counters = replace(
            self._counters,
            abandoned=self._counters.abandoned + 1,
        )

    def _cancel_on_loop(self, call: _BlockingCall) -> None:
        if call.done:
            return
        if not call.cancelled:
            call.cancelled = True
            self._counters = replace(
                self._counters,
                cancelled=self._counters.cancelled + 1,
            )
        if not call.future.done():
            call.future.cancel()
        submission = call.submission
        if submission is not None and submission.cancel():
            call.done = True
            self._counters = replace(
                self._counters,
                active=max(0, self._counters.active - 1),
            )
            self._remove_call(call)
            return
        if (
            submission is not None
            and submission.state
            in {ThreadWorkState.COMPLETED, ThreadWorkState.FAILED}
        ):
            return
        if call.abandon_timer is None:
            loop = self._loop
            assert loop is not None
            call.cancel_deadline = (
                loop.time() + (self._config.cancel_grace_ms / 1000)
            )
            if self._config.cancel_grace_ms == 0:
                self._mark_abandoned(call)
            else:
                call.abandon_timer = loop.call_later(
                    self._config.cancel_grace_ms / 1000,
                    self._mark_abandoned,
                    call,
                )

    def _request_cancel(self, call: _BlockingCall) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._cancel_on_loop(call)
            return
        self._post_to_loop(lambda: self._cancel_on_loop(call))

    async def run_blocking(
        self,
        function: Callable[_P, _R],
        /,
        *args: _P.args,
        **kwargs: _P.kwargs,
    ) -> _R:
        """Run one synchronous callable off-loop under the current AVUI scope."""

        if not callable(function):
            raise TypeError("run_blocking function must be callable")
        if inspect.iscoroutinefunction(function):
            raise TypeError("run_blocking requires a synchronous callable")
        loop, scope = self._ensure_active()
        wake_callback = scope.on_cancel(self._wake_capacity_waiters)
        try:
            await self._acquire_slot(scope)
        finally:
            scope.remove_cancel_callback(wake_callback)

        future: asyncio.Future[Any] = loop.create_future()
        call = _BlockingCall(scope, future)

        def execute() -> None:
            try:
                if threading.get_ident() == self._application.writer_context.thread_id:
                    raise CommandError(
                        "blocking work reached the UI-writer thread",
                        code="runtime.blocking_worker_writer_violation",
                    )
                selected = function(*args, **kwargs)
                if inspect.isawaitable(selected):
                    close = getattr(selected, "close", None)
                    if callable(close):
                        close()
                    raise CommandError(
                        "run_blocking callable returned an awaitable",
                        code="runtime.blocking_worker_awaitable_result",
                        remediation="Pass a synchronous callable to run_blocking.",
                    )
            except BaseException as caught:
                error: BaseException = caught
                if not isinstance(caught, Exception):
                    error = CommandError(
                        "blocking work raised a process-control exception",
                        code="runtime.blocking_worker_base_exception",
                        context={"exception_type": type(caught).__name__},
                    )
                def deliver_error(selected: BaseException = error) -> None:
                    self._finish_call(call, None, selected)

                self._post_to_loop(deliver_error)
            else:
                def deliver_result(value: object = selected) -> None:
                    self._finish_call(call, value, None)

                self._post_to_loop(deliver_result)

        executor = self._executor
        assert executor is not None
        submission = executor.submit(execute)
        if submission is None:
            self._release_slot()
            self._counters = replace(
                self._counters,
                rejected=self._counters.rejected + 1,
            )
            raise BlockingWorkRejectedError(self._config)
        call.submission = submission
        self._calls.add(call)
        all_done = self._all_done
        assert all_done is not None
        all_done.clear()
        self._counters = replace(
            self._counters,
            submitted=self._counters.submitted + 1,
            active=self._counters.active + 1,
        )
        cancel_callback = scope.on_cancel(lambda: self._request_cancel(call))
        call.cancel_callback = cancel_callback
        if call.done:
            scope.remove_cancel_callback(cancel_callback)
            call.cancel_callback = 0
        try:
            return cast(_R, await future)
        except asyncio.CancelledError:
            self._cancel_on_loop(call)
            raise

    async def _prepare_cpu_request(
        self,
        function: object,
        args: tuple[object, ...],
        kwargs: dict[str, object],
        limit: int,
    ) -> bytes:
        return await self.run_blocking(
            prepare_cpu_request,
            function,
            args,
            kwargs,
            limit,
        )

    async def _parse_cpu_response(self, payload: bytes, limit: int) -> object:
        return await self.run_blocking(parse_cpu_response, payload, limit)

    async def run_cpu(
        self,
        function: Callable[_P, _R],
        /,
        *args: _P.args,
        **kwargs: _P.kwargs,
    ) -> _R:
        """Run one importable CPU-heavy callable in a scoped child process."""

        return await self._cpu.run_cpu(function, *args, **kwargs)

    async def shutdown(self) -> None:
        """Cancel CPU/thread calls and apply their bounded teardown policies."""

        if self._closed:
            return
        cpu_failure: BaseException | None = None
        try:
            await self._cpu.shutdown()
        except BaseException as error:
            cpu_failure = error
        self._closing = True
        self._wake_capacity_waiters()
        for call in tuple(self._calls):
            self._cancel_on_loop(call)
        # Let results already posted by completed workers settle before deciding
        # which genuinely running calls still own a cancellation grace.
        await asyncio.sleep(0)
        all_done = self._all_done
        if self._calls and all_done is not None:
            loop = self._loop
            assert loop is not None
            remaining_grace = max(
                (
                    max(0.0, call.cancel_deadline - loop.time())
                    for call in self._calls
                    if not call.abandoned and call.cancel_deadline is not None
                ),
                default=0.0,
            )
            if remaining_grace == 0:
                for call in tuple(self._calls):
                    self._mark_abandoned(call)
            else:
                try:
                    async with asyncio.timeout(remaining_grace):
                        await all_done.wait()
                except TimeoutError:
                    for call in tuple(self._calls):
                        self._mark_abandoned(call)
        executor = self._executor
        if executor is not None:
            executor.shutdown(wait=False)
        self._closed = True
        if cpu_failure is not None:
            raise cpu_failure

    def close(self) -> None:
        """Idempotent non-blocking fallback for pre-run or failed cleanup."""

        if self._closed:
            return
        self._closing = True
        cpu_failure: BaseException | None = None
        try:
            self._cpu.close()
        except BaseException as error:
            cpu_failure = error
        for call in tuple(self._calls):
            self._cancel_on_loop(call)
            self._mark_abandoned(call)
        executor = self._executor
        if executor is not None:
            executor.shutdown(wait=False)
        self._closed = True
        if cpu_failure is not None:
            raise cpu_failure


__all__ = [
    "DEFAULT_BLOCKING_CANCEL_GRACE_MS",
    "MAX_BLOCKING_CANCEL_GRACE_MS",
    "ApplicationWorkers",
    "BlockingOverflowPolicy",
    "BlockingWorkRejectedError",
    "BlockingWorkerConfig",
    "BlockingWorkerCounters",
]
