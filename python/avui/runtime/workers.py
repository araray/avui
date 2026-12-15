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
from .queue import Lane, Message, PostResult
from .scope import Scope
from .worker_types import (
    MAX_WORKER_CENSUS,
    MAX_WORKER_OBSERVERS,
    WORKER_ADMISSION_STATES,
    WORKER_EXCEPTION_KINDS,
    WORKER_TERMINAL_STATES,
    WORKER_TRANSITIONS,
    WorkerDeadlineExceededError,
    WorkerEventCounters,
    WorkerEventObserver,
    WorkerExecutionContext,
    WorkerLifecycleRecord,
    WorkerProgressCounters,
    WorkerProgressObserver,
    WorkerProgressRecord,
    WorkerState,
    installed_worker_context,
    validated_worker_deadline,
    validated_worker_progress,
    worker_group_text,
    worker_name_text,
)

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


class WorkerCancelRefusedError(CommandError):
    """A handle of a foreign scope is not addressable from this scope."""

    def __init__(
        self,
        worker_id: int,
        current_kind: str,
        current_name: str,
    ) -> None:
        super().__init__(
            "worker handle belongs to another scope",
            code="runtime.worker_cancel_scope_refused",
            retry_safe=True,
            context={
                "worker_id": worker_id,
                "current_scope_kind": current_kind,
                "current_scope_name": current_name,
            },
            remediation=(
                "Cancel the handle from its own scope, or end the owning scope."
            ),
        )


@dataclass(slots=True, eq=False)
class _BlockingCall:
    scope: Scope
    future: asyncio.Future[Any]
    worker_id: int = 0
    name: str = ""
    group: str = ""
    tracked: bool = False
    state: WorkerState | None = None
    exception_kind: str = ""
    submission: ThreadExecutorSubmission | None = None
    cancel_callback: int = 0
    abandon_timer: asyncio.TimerHandle | None = None
    cancel_deadline: float | None = None
    cancelled: bool = False
    abandoned: bool = False
    done: bool = False
    cancel_claimed: bool = False
    deadline_ms: int | None = None
    deadline_timer: int = 0
    deadline_exceeded: bool = False


@dataclass(slots=True, eq=False)
class _CpuWorkerCall:
    scope: Scope
    worker_id: int
    name: str
    group: str
    task: asyncio.Task[Any] | None = None
    tracked: bool = True
    state: WorkerState | None = None
    exception_kind: str = ""
    started: bool = False
    cancelled: bool = False
    done: bool = False
    cancel_claimed: bool = False
    deadline_ms: int | None = None
    deadline_timer: int = 0
    deadline_exceeded: bool = False


class WorkerHandle:
    """Public per-call identity for one scoped worker submission (RUN-048).

    Awaiting the handle returns exactly what the value-returning form
    (:meth:`ApplicationWorkers.run_blocking` / :meth:`run_cpu`) returns
    today, including its exception behavior.
    """

    __slots__ = ("_service", "_call")

    def __init__(
        self,
        service: "ApplicationWorkers",
        call: _BlockingCall | _CpuWorkerCall,
    ) -> None:
        self._service = service
        self._call = call

    def __repr__(self) -> str:
        return (
            f"WorkerHandle(id={self.id}, name={self.name!r}, "
            f"state={self.state.value})"
        )

    @property
    def id(self) -> int:
        return self._call.worker_id

    @property
    def name(self) -> str:
        return self._call.name

    @property
    def group(self) -> str:
        return self._call.group

    @property
    def scope(self) -> Scope:
        return self._call.scope

    @property
    def state(self) -> WorkerState:
        with self._service._state_lock:
            state = self._call.state
        return WorkerState.PENDING if state is None else state

    @property
    def done(self) -> bool:
        return self.state in WORKER_TERMINAL_STATES

    @property
    def exception_kind(self) -> str:
        with self._service._state_lock:
            return self._call.exception_kind

    def __await__(self):
        call = self._call
        if isinstance(call, _BlockingCall):
            return call.future.__await__()
        task = call.task
        if task is None:
            raise LifecycleError(
                "worker handle lost its driver task",
                code="runtime.worker_driver_missing",
                context={"worker_id": call.worker_id},
            )
        return task.__await__()

    def cancel(self) -> bool:
        """End this call's work; True iff this call ended it (RUN-053)."""

        return self._service._cancel_handle(self._call)

    def progress(self, completed: int, total: int | None = None) -> bool:
        """Report scalar progress for this call (RUN-051).

        Safe from any thread. Rejected or coalesced delivery never raises;
        True is returned when the report was accepted or coalesced onto the
        provider lane, False when the call refused it (terminal or
        untracked) or the queue rejected the message.
        """

        return self._service._report_progress(
            self._call, completed, total
        )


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
        self._cpu_calls: set[_CpuWorkerCall] = set()
        self._counters = BlockingWorkerCounters()
        self._state_lock = threading.Lock()
        self._next_worker_id = 0
        self._worker_observers: dict[int, WorkerEventObserver] = {}
        self._next_observer_id = 0
        self._event_counters = WorkerEventCounters()
        self._progress_observers: dict[int, WorkerProgressObserver] = {}
        self._next_progress_observer_id = 0
        self._progress_counters = WorkerProgressCounters()
        self._cancel_requests: set[int] = set()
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

    @property
    def event_counters(self) -> WorkerEventCounters:
        with self._state_lock:
            return self._event_counters

    @property
    def live_worker_count(self) -> int:
        """Live tracked, non-terminal handles across both facilities."""

        with self._state_lock:
            calls: tuple[_BlockingCall | _CpuWorkerCall, ...] = (
                *self._calls,
                *self._cpu_calls,
            )
        return sum(
            1
            for call in calls
            if call.tracked
            and (call.state or WorkerState.PENDING)
            not in WORKER_TERMINAL_STATES
        )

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
                with self._state_lock:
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
        deadline_timer, call.deadline_timer = call.deadline_timer, 0
        if deadline_timer:
            self._application.scheduler.cancel(deadline_timer)
        with self._state_lock:
            self._calls.discard(call)
            self._cancel_requests.discard(call.worker_id)
        self._release_slot()
        all_done = self._all_done
        if not self._calls and all_done is not None:
            all_done.set()

    # --- worker lifecycle events (RUN-049) --------------------------------

    def add_worker_observer(self, observer: WorkerEventObserver) -> int:
        """Register one lifecycle-record observer; return its removal token."""

        if not callable(observer):
            raise TypeError("worker event observer must be callable")
        with self._state_lock:
            if len(self._worker_observers) >= MAX_WORKER_OBSERVERS:
                raise CommandError(
                    "worker observer capacity is exhausted",
                    code="runtime.worker_observer_capacity_exhausted",
                    retry_safe=True,
                    context={"maximum": MAX_WORKER_OBSERVERS},
                    remediation="Remove an observer before adding another.",
                )
            self._next_observer_id += 1
            identifier = self._next_observer_id
            self._worker_observers[identifier] = observer
            return identifier

    def remove_worker_observer(self, identifier: int) -> bool:
        """Remove one observer by token; False for unknown tokens."""

        if type(identifier) is not int or identifier <= 0:
            return False
        with self._state_lock:
            return self._worker_observers.pop(identifier, None) is not None

    def _apply_transition(
        self,
        call: _BlockingCall | _CpuWorkerCall,
        new_state: WorkerState,
        exception_kind: str = "",
    ) -> None:
        """Apply one validated transition and post its record (RUN-049).

        Stale or duplicate transitions are dropped silently: the winner of
        a race (for example RUNNING versus CANCELLED) has already
        recorded, and the loser must not double-count. The record is
        posted on the provider lane; observers are never invoked inline.
        """

        if exception_kind and exception_kind not in WORKER_EXCEPTION_KINDS:
            raise ValueError(
                "worker exception kind is outside the closed domain"
            )
        with self._state_lock:
            prior = call.state
            if prior is None:
                allowed: frozenset[WorkerState] = WORKER_ADMISSION_STATES
            else:
                allowed = WORKER_TRANSITIONS[prior]
            if new_state is prior or new_state not in allowed:
                return
            call.state = new_state
            call.exception_kind = exception_kind
            record = WorkerLifecycleRecord(
                worker_id=call.worker_id,
                name=call.name,
                group=call.group,
                scope_kind=call.scope.kind.value,
                scope_name=call.scope.name,
                prior_state=prior,
                new_state=new_state,
                exception_kind=exception_kind,
            )
        self._emit_worker_event(record)

    def _emit_worker_event(self, record: WorkerLifecycleRecord) -> None:
        def deliver_observers() -> None:
            self._deliver_worker_event(record)

        if (
            self._application.queue.post(
                Message(Lane.PROVIDER, deliver_observers)
            )
            is PostResult.REJECTED
        ):
            with self._state_lock:
                self._event_counters = replace(
                    self._event_counters,
                    overflow=self._event_counters.overflow + 1,
                )
            return
        with self._state_lock:
            self._event_counters = replace(
                self._event_counters,
                emitted=self._event_counters.emitted + 1,
            )

    def _deliver_worker_event(self, record: WorkerLifecycleRecord) -> None:
        with self._state_lock:
            observers = tuple(self._worker_observers.values())
        for observer in observers:
            try:
                observer(record)
            except BaseException:
                with self._state_lock:
                    self._event_counters = replace(
                        self._event_counters,
                        observer_failures=(
                            self._event_counters.observer_failures + 1
                        ),
                    )

    # --- worker progress channel (RUN-051) ------------------------------

    def add_progress_observer(
        self, observer: WorkerProgressObserver
    ) -> int:
        """Register one progress-record observer; return its removal token."""

        if not callable(observer):
            raise TypeError("worker progress observer must be callable")
        with self._state_lock:
            if len(self._progress_observers) >= MAX_WORKER_OBSERVERS:
                raise CommandError(
                    "worker observer capacity is exhausted",
                    code="runtime.worker_observer_capacity_exhausted",
                    retry_safe=True,
                    context={"maximum": MAX_WORKER_OBSERVERS},
                    remediation="Remove an observer before adding another.",
                )
            self._next_progress_observer_id += 1
            identifier = self._next_progress_observer_id
            self._progress_observers[identifier] = observer
            return identifier

    def remove_progress_observer(self, identifier: int) -> bool:
        """Remove one progress observer by token; False for unknown tokens."""

        if type(identifier) is not int or identifier <= 0:
            return False
        with self._state_lock:
            return self._progress_observers.pop(identifier, None) is not None

    @property
    def progress_counters(self) -> WorkerProgressCounters:
        with self._state_lock:
            return self._progress_counters

    def _report_progress(
        self,
        call: _BlockingCall | _CpuWorkerCall,
        completed: object,
        total: object = None,
    ) -> bool:
        """Report scalar progress for one call (RUN-051).

        Delivery is one latest-value-coalesced provider-lane message per
        worker. Terminal or untracked calls refuse the report (False,
        uncounted); a rejected or coalesced post never raises inside
        the worker thread.
        """

        completed_value, total_value = validated_worker_progress(
            completed, total
        )
        with self._state_lock:
            state = call.state or WorkerState.PENDING
            if not call.tracked or state in WORKER_TERMINAL_STATES:
                return False
            record = WorkerProgressRecord(
                worker_id=call.worker_id,
                name=call.name,
                group=call.group,
                completed=completed_value,
                total=total_value,
            )
            self._progress_counters = replace(
                self._progress_counters,
                reported=self._progress_counters.reported + 1,
            )

            def deliver_progress() -> None:
                self._deliver_progress(record)

            post_result = self._application.queue.post(
                Message(
                    Lane.PROVIDER,
                    deliver_progress,
                    coalesce_key=f"worker-progress:{call.worker_id}",
                    replace_on_coalesce=True,
                )
            )
            if post_result is PostResult.ACCEPTED:
                self._progress_counters = replace(
                    self._progress_counters,
                    emitted=self._progress_counters.emitted + 1,
                )
            elif post_result is PostResult.COALESCED:
                self._progress_counters = replace(
                    self._progress_counters,
                    coalesced=self._progress_counters.coalesced + 1,
                )
            elif post_result is PostResult.REJECTED:
                self._progress_counters = replace(
                    self._progress_counters,
                    rejected=self._progress_counters.rejected + 1,
                )
                return False
            return True

    def _deliver_progress(self, record: WorkerProgressRecord) -> None:
        with self._state_lock:
            observers = tuple(self._progress_observers.values())
        for observer in observers:
            try:
                observer(record)
            except BaseException:
                with self._state_lock:
                    self._progress_counters = replace(
                        self._progress_counters,
                        observer_failures=(
                            self._progress_counters.observer_failures + 1
                        ),
                    )

    def _cancel_requested(
        self, call: _BlockingCall | _CpuWorkerCall
    ) -> bool:
        """Cooperative cancellation probe for one call (RUN-051/052)."""

        if call.cancelled or call.deadline_exceeded:
            return True
        with self._state_lock:
            return call.worker_id in self._cancel_requests

    def _cancel_exclusive(
        self, call: _BlockingCall | _CpuWorkerCall
    ) -> None:
        """End same-group, same-scope live predecessors (RUN-050)."""

        selected_group = call.group
        if not selected_group:
            return
        scope = call.scope
        with self._state_lock:
            others: tuple[_BlockingCall | _CpuWorkerCall, ...] = (
                *self._calls,
                *self._cpu_calls,
            )
        for other in others:
            if other is call or not other.tracked:
                continue
            if other.group != selected_group or other.scope is not scope:
                continue
            self._cancel_handle(other)

    # --- blocking calls --------------------------------------------------

    def _finish_call(
        self,
        call: _BlockingCall,
        result: object,
        error: BaseException | None,
    ) -> None:
        if call.done:
            return
        call.done = True
        with self._state_lock:
            counters = replace(
                self._counters,
                active=max(0, self._counters.active - 1),
            )
            if call.cancelled:
                # A late result after cancellation is counted and discarded,
                # never delivered (RUN-048).
                self._counters = replace(
                    counters,
                    late_results=counters.late_results + 1,
                )
            elif error is not None:
                self._counters = replace(counters, failed=counters.failed + 1)
            else:
                self._counters = replace(
                    counters,
                    completed=counters.completed + 1,
                )
        if call.tracked:
            if call.cancelled:
                pass
            elif error is not None:
                self._apply_transition(call, WorkerState.FAILED, "error")
            else:
                self._apply_transition(call, WorkerState.COMPLETED)
        if error is not None:
            if not call.future.done():
                call.future.set_exception(error)
        elif not call.future.done():
            call.future.set_result(result)
        self._remove_call(call)

    def _mark_abandoned(self, call: _BlockingCall) -> None:
        call.abandon_timer = None
        if call.done or call.abandoned:
            return
        call.abandoned = True
        with self._state_lock:
            self._counters = replace(
                self._counters,
                abandoned=self._counters.abandoned + 1,
            )
        if call.tracked:
            self._apply_transition(call, WorkerState.ABANDONED)

    def _cancel_on_loop(
        self,
        call: _BlockingCall,
        deadline_error: WorkerDeadlineExceededError | None = None,
    ) -> None:
        if call.done:
            return
        if not call.cancelled:
            call.cancelled = True
            with self._state_lock:
                self._counters = replace(
                    self._counters,
                    cancelled=self._counters.cancelled + 1,
                )
                self._cancel_requests.add(call.worker_id)
            if call.tracked:
                self._apply_transition(call, WorkerState.CANCELLED)
        if not call.future.done():
            if deadline_error is not None:
                call.future.set_exception(deadline_error)
            else:
                call.future.cancel()
        submission = call.submission
        if submission is not None and submission.cancel():
            call.done = True
            with self._state_lock:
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

    def _request_cancel(
        self,
        call: _BlockingCall,
        deadline_error: WorkerDeadlineExceededError | None = None,
    ) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._cancel_on_loop(call, deadline_error)
            return
        self._post_to_loop(
            lambda: self._cancel_on_loop(call, deadline_error)
        )

    def _on_deadline(self, call: _BlockingCall) -> None:
        """Cooperative per-call deadline expiry (RUN-052).

        Runs from the runtime scheduler; entered user code is never
        force-stopped. The expiry marks the call, requests cancellation
        cooperatively, and resolves the awaiter with the typed
        retry-safe error while the existing cancellation grace applies.
        """

        if call.done or call.abandoned:
            return
        call.deadline_exceeded = True
        with self._state_lock:
            self._cancel_requests.add(call.worker_id)
        deadline_error = WorkerDeadlineExceededError(
            call.worker_id, call.deadline_ms or 0
        )
        self._request_cancel(call, deadline_error)

    async def _admit_blocking(
        self,
        function: Callable[..., Any],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        loop: asyncio.AbstractEventLoop,
        scope: Scope,
        *,
        record: bool,
        name: str | None,
        group: str,
        deadline_ms: int | None = None,
    ) -> _BlockingCall:
        wake_callback = scope.on_cancel(self._wake_capacity_waiters)
        try:
            await self._acquire_slot(scope)
        finally:
            scope.remove_cancel_callback(wake_callback)

        selected_name = (
            worker_name_text(
                name
                if name is not None
                else (getattr(function, "__qualname__", "") or "")
            )
            if record
            else ""
        )
        selected_group = worker_group_text(group) if record else ""
        future: asyncio.Future[Any] = loop.create_future()
        call = _BlockingCall(
            scope, future, tracked=record, deadline_ms=deadline_ms
        )
        if record:
            with self._state_lock:
                self._next_worker_id += 1
                call.worker_id = self._next_worker_id
            call.name = selected_name
            call.group = selected_group

        def execute() -> None:
            if call.tracked:
                self._post_to_loop(
                    lambda: self._apply_transition(
                        call, WorkerState.RUNNING
                    )
                )
            try:
                if threading.get_ident() == self._application.writer_context.thread_id:
                    raise CommandError(
                        "blocking work reached the UI-writer thread",
                        code="runtime.blocking_worker_writer_violation",
                    )
                if call.tracked:
                    # The worker context is installed only for tracked
                    # calls: the handle surface and the thread-local
                    # reporter are the same facility channel (RUN-051).
                    context = WorkerExecutionContext(
                        progress_reporter=(
                            lambda completed, total=None: (
                                self._report_progress(
                                    call, completed, total
                                )
                            )
                        ),
                        cancel_probe=lambda: self._cancel_requested(call),
                    )
                    with installed_worker_context(context):
                        selected = function(*args, **kwargs)
                else:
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
            with self._state_lock:
                self._counters = replace(
                    self._counters,
                    rejected=self._counters.rejected + 1,
                )
            raise BlockingWorkRejectedError(self._config)
        call.submission = submission
        with self._state_lock:
            self._calls.add(call)
            self._counters = replace(
                self._counters,
                submitted=self._counters.submitted + 1,
                active=self._counters.active + 1,
            )
        all_done = self._all_done
        assert all_done is not None
        all_done.clear()
        cancel_callback = scope.on_cancel(lambda: self._request_cancel(call))
        call.cancel_callback = cancel_callback
        if call.done:
            scope.remove_cancel_callback(cancel_callback)
            call.cancel_callback = 0
        if call.tracked:
            self._apply_transition(call, WorkerState.PENDING)

            def future_done(selected: asyncio.Future[Any]) -> None:
                if selected.cancelled():
                    self._request_cancel(call)

            future.add_done_callback(future_done)
        if deadline_ms:

            def on_deadline() -> None:
                self._on_deadline(call)

            try:
                call.deadline_timer = (
                    self._application.scheduler.call_later(
                        deadline_ms, on_deadline, scope
                    )
                )
            except BaseException:
                # Admission-failure cleanup (RUN-052): unwind the
                # registration without rolling counters back, record the
                # failure, and let an already-dispatched thread discard
                # its late completion through the done flag.
                if call.cancel_callback:
                    call.scope.remove_cancel_callback(call.cancel_callback)
                    call.cancel_callback = 0
                submission = call.submission
                if submission is not None:
                    submission.cancel()
                call.done = True
                with self._state_lock:
                    self._calls.discard(call)
                    self._counters = replace(
                        self._counters,
                        active=max(0, self._counters.active - 1),
                    )
                if call.tracked:
                    self._apply_transition(call, WorkerState.FAILED, "error")
                self._release_slot()
                all_done = self._all_done
                if not self._calls and all_done is not None:
                    all_done.set()
                raise
        return call

    async def _run_blocking_internal(
        self,
        function: Callable[..., Any],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        *,
        record: bool,
        name: str | None = None,
        group: str = "",
        exclusive: bool = False,
        deadline_ms: int | None = None,
    ) -> Any:
        """Shared blocking admission; ``record=False`` keeps calls untracked."""

        loop, scope = self._ensure_active()
        selected_deadline = validated_worker_deadline(deadline_ms)
        call = await self._admit_blocking(
            function,
            args,
            kwargs,
            loop,
            scope,
            record=record,
            name=name,
            group=group,
            deadline_ms=selected_deadline,
        )
        if record:
            if exclusive:
                self._cancel_exclusive(call)
            return WorkerHandle(self, call)
        try:
            return await call.future
        except asyncio.CancelledError:
            self._cancel_on_loop(call)
            raise

    async def run_blocking(
        self,
        function: Callable[_P, _R],
        /,
        *args: _P.args,
        deadline_ms: int | None = None,
        **kwargs: _P.kwargs,
    ) -> _R:
        """Run one synchronous callable off-loop under the current AVUI scope.

        ``deadline_ms`` bounds the call on the runtime clock (RUN-052):
        ``None`` keeps the facility default of no deadline, ``0``
        explicitly disables it, and any other value must land in
        ``(0, 600_000]``.
        """

        if not callable(function):
            raise TypeError("run_blocking function must be callable")
        if inspect.iscoroutinefunction(function):
            raise TypeError("run_blocking requires a synchronous callable")
        return await self._run_blocking_internal(
            function,
            cast(tuple[Any, ...], args),
            cast(dict[str, Any], kwargs),
            record=False,
            deadline_ms=deadline_ms,
        )

    async def start_blocking(
        self,
        function: Callable[_P, _R],
        /,
        *args: _P.args,
        name: str | None = None,
        group: str = "",
        exclusive: bool = False,
        deadline_ms: int | None = None,
        **kwargs: _P.kwargs,
    ) -> WorkerHandle:
        """Start one blocking call and return its per-call handle (RUN-048)."""

        if not callable(function):
            raise TypeError("start_blocking function must be callable")
        if inspect.iscoroutinefunction(function):
            raise TypeError("start_blocking requires a synchronous callable")
        if name is not None and not isinstance(name, str):
            raise TypeError("worker name must be a string or None")
        if not isinstance(group, str):
            raise TypeError("worker group must be a string")
        if type(exclusive) is not bool:
            raise TypeError("worker exclusive flag must be a boolean")
        return await self._run_blocking_internal(
            function,
            cast(tuple[Any, ...], args),
            cast(dict[str, Any], kwargs),
            record=True,
            name=name,
            group=group,
            exclusive=exclusive,
            deadline_ms=deadline_ms,
        )

    # --- CPU calls -------------------------------------------------------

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

    async def start_cpu(
        self,
        function: Callable[_P, _R],
        /,
        *args: _P.args,
        name: str | None = None,
        group: str = "",
        exclusive: bool = False,
        deadline_ms: int | None = None,
        **kwargs: _P.kwargs,
    ) -> WorkerHandle:
        """Start one CPU call and return its per-call handle (RUN-048/052)."""

        if not callable(function):
            raise TypeError("start_cpu function must be callable")
        if name is not None and not isinstance(name, str):
            raise TypeError("worker name must be a string or None")
        if not isinstance(group, str):
            raise TypeError("worker group must be a string")
        if type(exclusive) is not bool:
            raise TypeError("worker exclusive flag must be a boolean")
        selected_deadline = validated_worker_deadline(deadline_ms)
        loop, scope = self._ensure_active()
        with self._state_lock:
            self._next_worker_id += 1
            worker_id = self._next_worker_id
        call = _CpuWorkerCall(
            scope,
            worker_id,
            worker_name_text(
                name
                if name is not None
                else (getattr(function, "__qualname__", "") or "")
            ),
            worker_group_text(group),
            deadline_ms=selected_deadline,
        )
        with self._state_lock:
            self._cpu_calls.add(call)
        self._apply_transition(call, WorkerState.PENDING)
        if exclusive:
            self._cancel_exclusive(call)

        def state_sink() -> None:
            # Fires when the CPU facility marks the call active; the
            # driver-entry RUNNING application below wins any race and the
            # dedupe here is a no-op.
            self._apply_transition(call, WorkerState.RUNNING)

        async def drive() -> _R:
            call.started = True
            self._apply_transition(call, WorkerState.RUNNING)
            try:
                result = await self._cpu._run_cpu(
                    function,
                    cast(tuple[Any, ...], args),
                    cast(dict[str, Any], kwargs),
                    state_sink=state_sink,
                )
            except asyncio.CancelledError:
                self._apply_transition(call, WorkerState.CANCELLED)
                self._finish_cpu_call(call)
                if call.deadline_exceeded:
                    raise WorkerDeadlineExceededError(
                        call.worker_id, call.deadline_ms or 0
                    ) from None
                raise
            except BaseException:
                self._apply_transition(call, WorkerState.FAILED, "error")
                self._finish_cpu_call(call)
                raise
            self._apply_transition(call, WorkerState.COMPLETED)
            self._finish_cpu_call(call)
            return result

        coordinator = self._application.async_runtime
        try:
            task = await coordinator.create_task(
                scope,
                drive(),
                name=f"cpu-worker-{worker_id}",
            )
        except BaseException:
            self._apply_transition(call, WorkerState.FAILED, "error")
            self._finish_cpu_call(call)
            raise
        call.task = task
        if selected_deadline:

            def on_cpu_deadline() -> None:
                self._on_cpu_deadline(call)

            try:
                call.deadline_timer = (
                    self._application.scheduler.call_later(
                        selected_deadline, on_cpu_deadline, scope
                    )
                )
            except BaseException:
                # Admission-failure cleanup (RUN-052): unwind the call,
                # record the cooperative cancel, and stop the driver.
                self._apply_transition(call, WorkerState.CANCELLED)
                self._finish_cpu_call(call)
                if not task.done():
                    task.cancel()
                raise
        task.add_done_callback(lambda done: self._cpu_task_done(call, done))
        return WorkerHandle(self, call)

    def _finish_cpu_call(self, call: _CpuWorkerCall) -> None:
        call.done = True
        deadline_timer, call.deadline_timer = call.deadline_timer, 0
        if deadline_timer:
            self._application.scheduler.cancel(deadline_timer)
        with self._state_lock:
            self._cpu_calls.discard(call)
            self._cancel_requests.discard(call.worker_id)

    def _on_cpu_deadline(self, call: _CpuWorkerCall) -> None:
        """Cooperative per-call deadline expiry for one CPU call (RUN-052)."""

        if call.done:
            return
        call.deadline_exceeded = True
        with self._state_lock:
            self._cancel_requests.add(call.worker_id)
        self._request_cpu_cancel(call)

    def _cpu_task_done(
        self, call: _CpuWorkerCall, task: asyncio.Task[Any]
    ) -> None:
        if call.done:
            return
        # The driver ended without recording a terminal transition — it was
        # cancelled before entering drive() (scope teardown). Record the
        # cooperative cancel (RUN-048).
        self._apply_transition(call, WorkerState.CANCELLED)
        self._finish_cpu_call(call)

    def _cancel_cpu_on_loop(self, call: _CpuWorkerCall) -> None:
        task = call.task
        if not call.started and not call.done:
            # The driver coroutine has not entered drive(); cancelling the
            # task now means its handlers will never run.
            self._apply_transition(call, WorkerState.CANCELLED)
            self._finish_cpu_call(call)
        if task is not None and not task.done():
            task.cancel()

    def _request_cpu_cancel(self, call: _CpuWorkerCall) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._cancel_cpu_on_loop(call)
            return
        self._post_to_loop(lambda: self._cancel_cpu_on_loop(call))

    # --- public cancellation surface (RUN-053) -------------------------

    def _cancel_handle(
        self, call: _BlockingCall | _CpuWorkerCall
    ) -> bool:
        """Claim and request one call's cancellation (RUN-053).

        Returns True iff this call claimed the cancel rights. Handles of
        foreign scopes raise a typed refusal instead of a silent miss.
        The state transition, counter bump, and future resolution all
        happen on the loop in :meth:`_cancel_on_loop` /
        :meth:`_cancel_cpu_on_loop`, which stay idempotent through
        ``call.cancelled`` / ``call.done``.
        """

        current = self._application.async_runtime.current_scope
        if current is not call.scope and current is not None:
            raise WorkerCancelRefusedError(
                call.worker_id,
                current.kind.value,
                current.name,
            )
        with self._state_lock:
            if call.cancel_claimed or call.cancelled or call.done:
                return False
            call.cancel_claimed = True
        if isinstance(call, _BlockingCall):
            self._request_cancel(call)
        else:
            self._request_cpu_cancel(call)
        return True

    def cancel_group(self, group: str) -> int:
        """End same-group members of the calling scope (RUN-053/050).

        Returns how many members this call ended; unknown or empty groups
        return 0 with no error.
        """

        if not isinstance(group, str):
            raise TypeError("worker group must be a string")
        if not group:
            return 0
        _loop, scope = self._ensure_active()
        selected_group = worker_group_text(group)
        with self._state_lock:
            calls: tuple[_BlockingCall | _CpuWorkerCall, ...] = (
                *self._calls,
                *self._cpu_calls,
            )
        ended = 0
        for call in calls:
            if not call.tracked:
                continue
            if call.group != selected_group or call.scope is not scope:
                continue
            if self._cancel_handle(call):
                ended += 1
        return ended

    def worker_census(self) -> dict[str, Any]:
        """Project live tracked workers for diagnostics (RUN-055)."""

        with self._state_lock:
            calls: tuple[_BlockingCall | _CpuWorkerCall, ...] = (
                *self._calls,
                *self._cpu_calls,
            )
        entries: list[dict[str, Any]] = []
        for call in sorted(calls, key=lambda item: item.worker_id):
            if not call.tracked:
                continue
            state = call.state or WorkerState.PENDING
            if state in WORKER_TERMINAL_STATES:
                continue
            entries.append(
                {
                    "group": call.group,
                    "id": call.worker_id,
                    "name": call.name,
                    "state": state.value,
                }
            )
            if len(entries) >= MAX_WORKER_CENSUS:
                break
        return {
            "blocking": {
                "config": {
                    "queueCapacity": self._config.queue_capacity,
                    "cancelGraceMs": self._config.cancel_grace_ms,
                    "overflow": self._config.overflow.value,
                },
                "counters": _blocking_counter_document(self._counters),
            },
            "cpu": {
                "config": _cpu_config_document(self._cpu.config),
                "counters": _cpu_counter_document(self._cpu.counters),
            },
            "entries": entries,
        }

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
        for call in tuple(self._cpu_calls):
            self._request_cpu_cancel(call)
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
        for call in tuple(self._cpu_calls):
            task = call.task
            if not call.done:
                self._apply_transition(call, WorkerState.CANCELLED)
                self._finish_cpu_call(call)
            if task is not None and not task.done():
                task.cancel()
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
        for call in tuple(self._cpu_calls):
            task = call.task
            if not call.done:
                self._apply_transition(call, WorkerState.CANCELLED)
                self._finish_cpu_call(call)
            if task is not None and not task.done():
                task.cancel()
        executor = self._executor
        if executor is not None:
            executor.shutdown(wait=False)
        self._closed = True
        if cpu_failure is not None:
            raise cpu_failure


def _blocking_counter_document(counters: BlockingWorkerCounters) -> dict[str, int]:
    return {
        "submitted": counters.submitted,
        "rejected": counters.rejected,
        "active": counters.active,
        "completed": counters.completed,
        "failed": counters.failed,
        "cancelled": counters.cancelled,
        "abandoned": counters.abandoned,
        "lateResults": counters.late_results,
    }


def _cpu_config_document(config: CpuWorkerConfig) -> dict[str, Any]:
    return {
        "queueCapacity": config.queue_capacity,
        "cancelGraceMs": config.cancel_grace_ms,
        "payloadLimit": config.payload_limit,
        "overflow": config.overflow.value,
    }


def _cpu_counter_document(counters: CpuWorkerCounters) -> dict[str, int]:
    return {
        "submitted": counters.submitted,
        "rejected": counters.rejected,
        "active": counters.active,
        "spawned": counters.spawned,
        "completed": counters.completed,
        "failed": counters.failed,
        "cancelled": counters.cancelled,
        "terminated": counters.terminated,
        "killed": counters.killed,
        "protocolFailures": counters.protocol_failures,
        "validationFailures": counters.validation_failures,
    }


__all__ = [
    "DEFAULT_BLOCKING_CANCEL_GRACE_MS",
    "MAX_BLOCKING_CANCEL_GRACE_MS",
    "ApplicationWorkers",
    "BlockingOverflowPolicy",
    "BlockingWorkRejectedError",
    "BlockingWorkerConfig",
    "BlockingWorkerCounters",
    "WorkerCancelRefusedError",
    "WorkerHandle",
]
