"""Concrete provider types that require no process or parser subsystem."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from enum import Enum
import inspect
import math
import os
import threading
from typing import Any, cast, overload
from uuid import uuid4

from avui.errors import ArgumentError
from avui.i18n import Argument
from avui.runtime import Lane, Message, PostResult

from .messages import translate
from .provider import (
    CoalesceMode,
    OverlapPolicy,
    PollResult,
    Provider,
    ProviderConfig,
    ProviderError,
    ProviderMode,
    ProviderRefreshResult,
    ProviderState,
)
from .sample import SampleError, _copy_exact_json


_MAX_CALLABLE_WORKERS = 256
_MAX_CALLABLE_PENDING = 65_536
_MAX_PARALLEL = 2**32 - 1
_MIN_I32 = -(2**31)
_MAX_I32 = 2**31 - 1
_MAX_MS = 2**63 - 1
_MAX_U64 = 2**64 - 1
_MAX_TEST_STEPS = 65_536
_MAX_TEST_COUNT = 65_536


def _providers_argument(
    message: str,
    parameter: str,
    source: str,
    *,
    context: Mapping[str, object] | None = None,
) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
        context=context,
    )


def _copy_provider_json(value: object, parameter: str, source: str) -> Any:
    try:
        return _copy_exact_json(value, f"$.{parameter}")
    except SampleError as error:
        raise _providers_argument(str(error), parameter, source) from error


class StaticProvider(Provider):
    """A fixed, one-shot pull value."""

    def __init__(self, config: ProviderConfig, value: Any) -> None:
        source = "avui.data.StaticProvider"
        if not isinstance(config, ProviderConfig):
            raise _providers_argument(
                "static provider requires a ProviderConfig",
                "config",
                source,
            )
        selected_value = _copy_provider_json(value, "value", source)
        super().__init__(
            replace(
                config,
                mode=ProviderMode.PULL,
                default_merge="replace",
            )
        )
        self._value = selected_value

    def poll(self) -> PollResult:
        return PollResult.good(self._value)


class CallableCancellation:
    """Thread-safe cooperative cancellation for a scoped callable run."""

    def __init__(self) -> None:
        self._requested = threading.Event()

    def request(self) -> None:
        self._requested.set()

    @property
    def requested(self) -> bool:
        return self._requested.is_set()


@dataclass(frozen=True, slots=True)
class CallableTask:
    future: Future[PollResult]
    cancellation: CallableCancellation

    def __post_init__(self) -> None:
        source = "avui.data.CallableTask"
        if not isinstance(self.future, Future):
            raise _providers_argument(
                "callable task future must be a concurrent Future",
                "future",
                source,
            )
        if not isinstance(self.cancellation, CallableCancellation):
            raise _providers_argument(
                "callable task cancellation must be CallableCancellation",
                "cancellation",
                source,
            )

    def cancel(self) -> None:
        self.cancellation.request()
        self.future.cancel()


class CallableExecutor:
    """Bounded worker pool for registered sync and async callables."""

    def __init__(
        self,
        max_workers: int | None = None,
        max_pending: int | None = None,
    ) -> None:
        source = "avui.data.CallableExecutor"
        workers = (
            min(32, max(1, (os.cpu_count() or 1) * 2))
            if max_workers is None
            else max_workers
        )
        if type(workers) is not int or not 1 <= workers <= _MAX_CALLABLE_WORKERS:
            raise _providers_argument(
                "callable executor max_workers is outside its supported range",
                "max_workers",
                source,
                context={"minimum": 1, "maximum": _MAX_CALLABLE_WORKERS},
            )
        pending = workers * 4 if max_pending is None else max_pending
        if type(pending) is not int or not workers <= pending <= _MAX_CALLABLE_PENDING:
            raise _providers_argument(
                "callable executor max_pending is outside its supported range",
                "max_pending",
                source,
                context={"minimum": workers, "maximum": _MAX_CALLABLE_PENDING},
            )
        self.max_workers = workers
        self.max_pending = pending
        self._pool = ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="avui-callable"
        )
        self._capacity = threading.BoundedSemaphore(pending)
        self._lock = threading.RLock()
        self._active: dict[Future[PollResult], CallableCancellation] = {}
        self._shutdown = False

    def submit(
        self,
        work: Callable[[], PollResult],
        cancellation: CallableCancellation | None = None,
    ) -> CallableTask | None:
        source = "avui.data.CallableExecutor.submit"
        if not callable(work):
            raise _providers_argument(
                "callable executor work must be callable",
                "work",
                source,
            )
        if cancellation is not None and not isinstance(
            cancellation, CallableCancellation
        ):
            raise _providers_argument(
                "callable executor cancellation has the wrong type",
                "cancellation",
                source,
            )
        if not self._capacity.acquire(blocking=False):
            return None
        token = cancellation if cancellation is not None else CallableCancellation()
        with self._lock:
            if self._shutdown:
                self._capacity.release()
                return None
            try:
                future = self._pool.submit(work)
            except RuntimeError:
                self._capacity.release()
                return None
            self._active[future] = token

        def completed(selected: Future[PollResult]) -> None:
            with self._lock:
                self._active.pop(selected, None)
            self._capacity.release()

        future.add_done_callback(completed)
        return CallableTask(future, token)

    @property
    def active(self) -> int:
        with self._lock:
            return len(self._active)

    def shutdown(self, *, wait: bool = True, cancel: bool = True) -> None:
        if type(wait) is not bool or type(cancel) is not bool:
            parameter = "wait" if type(wait) is not bool else "cancel"
            raise _providers_argument(
                "callable executor shutdown flags must be boolean",
                parameter,
                "avui.data.CallableExecutor.shutdown",
            )
        with self._lock:
            if self._shutdown:
                return
            self._shutdown = True
            tokens = tuple(self._active.values())
        if cancel:
            for token in tokens:
                token.request()
        self._pool.shutdown(wait=wait, cancel_futures=cancel)


@dataclass(frozen=True, slots=True)
class CallableProviderCounters:
    completed: int = 0
    skipped: int = 0
    queued: int = 0
    collapsed: int = 0
    killed_overlap: int = 0
    executor_rejected: int = 0
    queue_rejected: int = 0
    timed_out: int = 0
    late_discarded: int = 0
    active: int = 0

    def __post_init__(self) -> None:
        source = "avui.data.CallableProviderCounters"
        for name in self.__dataclass_fields__:
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise _providers_argument(
                    f"callable provider counter {name} must be non-negative",
                    name,
                    source,
                    context={"minimum": 0},
                )

    def to_json(self) -> dict[str, int]:
        return {name: getattr(self, name) for name in self.__dataclass_fields__}


@dataclass(frozen=True, slots=True)
class _CallableRunState:
    task: CallableTask | _AsyncCallableTask
    generation: int
    started_ms: int
    timeout_timer: int | asyncio.TimerHandle


@dataclass(frozen=True, slots=True)
class _AsyncCallableTask:
    future: asyncio.Task[PollResult]
    cancellation: CallableCancellation

    def cancel(self) -> None:
        self.cancellation.request()
        self.future.cancel()


_DEFAULT_CALLABLE_EXECUTOR_LOCK = threading.Lock()
_DEFAULT_CALLABLE_EXECUTOR: CallableExecutor | None = None


def default_callable_executor() -> CallableExecutor:
    global _DEFAULT_CALLABLE_EXECUTOR
    with _DEFAULT_CALLABLE_EXECUTOR_LOCK:
        if _DEFAULT_CALLABLE_EXECUTOR is None:
            _DEFAULT_CALLABLE_EXECUTOR = CallableExecutor()
        return _DEFAULT_CALLABLE_EXECUTOR


def _callback_requires_cancellation(callback: Callable[..., object]) -> bool:
    try:
        signature = inspect.signature(callback)
    except (TypeError, ValueError):
        return False
    marker = object()
    try:
        signature.bind()
        accepts_zero = True
    except TypeError:
        accepts_zero = False
    try:
        signature.bind(marker)
        accepts_one = True
    except TypeError:
        accepts_one = False
    if accepts_zero:
        return False
    if accepts_one:
        return True
    raise _providers_argument(
        "callable provider callback must accept zero arguments or one "
        "cancellation argument",
        "callback",
        "avui.data.CallableProvider",
    )


async def _await_callable_result(
    result: Awaitable[Any],
) -> Any:
    return await result


def _is_async_callback(callback: Callable[..., Any]) -> bool:
    if inspect.iscoroutinefunction(callback):
        return True
    call = getattr(callback, "__call__", None)
    return call is not None and inspect.iscoroutinefunction(call)


async def _invoke_callable_async(
    callback: Callable[..., Any],
    cancellation: CallableCancellation,
    pass_cancellation: bool,
) -> PollResult:
    if cancellation.requested:
        return PollResult(no_sample=True)
    result = callback(cancellation) if pass_cancellation else callback()
    if inspect.isawaitable(result):
        result = await result
    return result if isinstance(result, PollResult) else PollResult.good(result)


def _invoke_callable(
    callback: Callable[..., Any],
    cancellation: CallableCancellation,
    pass_cancellation: bool,
) -> PollResult:
    if cancellation.requested:
        return PollResult(no_sample=True)
    result = callback(cancellation) if pass_cancellation else callback()
    if inspect.isawaitable(result):
        result = asyncio.run(_await_callable_result(result))
    return result if isinstance(result, PollResult) else PollResult.good(result)


def _seconds_to_ms(value: int | float | None, name: str) -> int | None:
    if value is None:
        return None
    if type(value) not in {int, float} or not math.isfinite(float(value)):
        raise _providers_argument(
            f"callable provider {name} must be finite seconds or None",
            name,
            "avui.data.CallableProvider",
        )
    scaled = float(value) * 1000
    if not math.isfinite(scaled) or not 1 <= scaled <= _MAX_MS:
        raise _providers_argument(
            f"callable provider {name} is outside its supported duration range",
            name,
            "avui.data.CallableProvider",
            context={"minimum_seconds": 0.001, "maximum_ms": _MAX_MS},
        )
    milliseconds = int(scaled)
    return milliseconds


class CallableProvider(Provider):
    """A trusted sync/async pull callback that never blocks the writer."""

    @overload
    def __init__(
        self,
        config: ProviderConfig,
        callback: Callable[..., Any],
        *,
        max_parallel: int | None = None,
        executor: CallableExecutor | None = None,
    ) -> None: ...

    @overload
    def __init__(
        self,
        config: Callable[..., Any],
        *,
        id: str | None = None,
        interval: int | float | None = None,
        stale_after: int | float | None = None,
        max_parallel: int | None = None,
        executor: CallableExecutor | None = None,
    ) -> None: ...

    def __init__(
        self,
        config: ProviderConfig | Callable[..., Any],
        callback: Callable[..., Any] | None = None,
        *,
        id: str | None = None,
        interval: int | float | None = None,
        stale_after: int | float | None = None,
        max_parallel: int | None = None,
        executor: CallableExecutor | None = None,
    ) -> None:
        source = "avui.data.CallableProvider"
        generated = False
        if isinstance(config, ProviderConfig):
            if callback is None or not callable(callback):
                raise ProviderError(
                    ProviderState.CREATED,
                    "configure empty callable",
                    config.id,
                )
            if id is not None or interval is not None or stale_after is not None:
                parameter = (
                    "id"
                    if id is not None
                    else "interval"
                    if interval is not None
                    else "stale_after"
                )
                raise _providers_argument(
                    "config-based CallableProvider cannot combine convenience options",
                    parameter,
                    source,
                )
            selected_config = config
            selected_callback = callback
        else:
            if not callable(config) or callback is not None:
                parameter = "config" if not callable(config) else "callback"
                raise _providers_argument(
                    "CallableProvider requires either (config, callback) or callback",
                    parameter,
                    source,
                )
            if id is not None:
                if not isinstance(id, str) or not id or "\x00" in id:
                    raise _providers_argument(
                        "callable provider id must be non-empty NUL-free text",
                        "id",
                        source,
                    )
                try:
                    id.encode("utf-8")
                except UnicodeEncodeError as error:
                    raise _providers_argument(
                        "callable provider id must contain valid Unicode text",
                        "id",
                        source,
                    ) from error
            generated = id is None
            selected_config = ProviderConfig(
                id if id is not None else f"callable-{uuid4().hex}",
                interval_ms=_seconds_to_ms(interval, "interval"),
                stale_after_ms=_seconds_to_ms(stale_after, "stale_after"),
            )
            selected_callback = config
        if not callable(selected_callback):
            raise ProviderError(
                ProviderState.CREATED,
                "configure empty callable",
                selected_config.id,
            )
        if max_parallel is not None and (
            type(max_parallel) is not int or not 1 <= max_parallel <= _MAX_PARALLEL
        ):
            raise _providers_argument(
                "callable provider max_parallel is outside its supported range",
                "max_parallel",
                source,
                context={"minimum": 1, "maximum": _MAX_PARALLEL},
            )
        if selected_config.overlap is OverlapPolicy.PARALLEL and max_parallel is None:
            raise ProviderError(
                ProviderState.CREATED,
                "configure parallel callable overlap without max_parallel",
                selected_config.id,
            )
        if executor is not None and not isinstance(executor, CallableExecutor):
            raise _providers_argument(
                "callable provider executor has the wrong type",
                "executor",
                source,
            )
        pass_cancellation = _callback_requires_cancellation(selected_callback)
        async_callback = executor is None and _is_async_callback(selected_callback)
        super().__init__(
            replace(
                selected_config,
                mode=ProviderMode.PULL,
                default_merge="replace",
            )
        )
        if generated:
            self._mark_id_generated()
        self._callback = selected_callback
        self._pass_cancellation = pass_cancellation
        self._async_callback = async_callback
        self._max_parallel = max_parallel
        self._executor = executor or default_callable_executor()
        self._runs: dict[int, _CallableRunState] = {}
        self._next_run_id = 1
        self._generation = 0
        self._queued_run = False
        self._callable_counters = CallableProviderCounters()
        self._counter_lock = threading.RLock()
        self._completion_key = f"callable-complete:{selected_config.id}"
        self._loop_poll_timer: asyncio.TimerHandle | None = None

    def _on_id_claimed(self, previous: str, identifier: str) -> None:
        del previous
        self._completion_key = f"callable-complete:{identifier}"

    def poll(self) -> PollResult:
        return _invoke_callable(
            self._callback,
            CallableCancellation(),
            self._pass_cancellation,
        )

    @property
    def callable_counters(self) -> CallableProviderCounters:
        with self._counter_lock:
            return self._callable_counters

    def self_scheduled(self) -> bool:
        return True

    def supports_manual_refresh(self) -> bool:
        return True

    def on_start(self) -> None:
        self._generation += 1
        self._queued_run = False
        delay = 0 if self.config.run_on_start else self.config.initial_delay_ms
        self._schedule_due(delay)

    def on_stop(self) -> None:
        for run in tuple(self._runs.values()):
            run.task.cancel()
            self._cancel_run_timer(run.timeout_timer)
        discarded = len(self._runs)
        self._runs.clear()
        self._queued_run = False
        self._generation += 1
        with self._counter_lock:
            self._callable_counters = replace(
                self._callable_counters,
                active=0,
                late_discarded=(self._callable_counters.late_discarded + discarded),
            )

    def request_refresh(self) -> ProviderRefreshResult:
        if self.state not in {
            ProviderState.READY,
            ProviderState.STALE,
            ProviderState.DEGRADED,
            ProviderState.FAILED,
        }:
            return ProviderRefreshResult.failed(
                translate(
                    "data.provider.refresh.invalid_state",
                    {
                        "provider": Argument.text(repr(self.id)),
                        "state": Argument.text(self.state.value),
                    },
                )
            )
        self._cancel_poll_timer()
        return self._run_due()

    def _bump(self, name: str, amount: int = 1) -> None:
        with self._counter_lock:
            self._callable_counters = replace(
                self._callable_counters,
                **{name: getattr(self._callable_counters, name) + amount},
            )

    def _update_active(self) -> None:
        with self._counter_lock:
            self._callable_counters = replace(
                self._callable_counters, active=len(self._runs)
            )

    def _cancel_poll_timer(self) -> None:
        if self._loop_poll_timer is not None:
            self._cancel_loop_timer(self._loop_poll_timer)
            self._loop_poll_timer = None
        if self._poll_timer and self._context is not None:
            self.provider_scheduler.cancel(self._poll_timer)
            self._poll_timer = 0

    def _cancel_run_timer(self, timer: int | asyncio.TimerHandle) -> None:
        if isinstance(timer, asyncio.TimerHandle):
            self._cancel_loop_timer(timer)
        elif timer and self._context is not None:
            self.provider_scheduler.cancel(timer)

    def _cancel_loop_timer(self, timer: asyncio.TimerHandle) -> None:
        context = self._context
        if context is not None and context._cancel_timer is not None:
            context._cancel_timer(timer)
        else:
            timer.cancel()

    def _schedule_run_timer(
        self,
        delay_ms: int,
        callback: Callable[[], None],
    ) -> int | asyncio.TimerHandle:
        context = self._context
        if context is not None and context._call_later is not None:
            return context._call_later(delay_ms / 1000, callback)
        return self.provider_scheduler.call_later(
            delay_ms,
            callback,
            self.provider_scope,
        )

    def _schedule_due(self, delay_ms: int) -> None:
        self._cancel_poll_timer()
        generation = self._generation

        def due() -> None:
            self._poll_timer = 0
            self._loop_poll_timer = None
            if generation == self._generation:
                self._run_due()

        context = self._context
        if context is not None and context._call_later is not None:
            self._loop_poll_timer = context._call_later(delay_ms / 1000, due)
        else:
            self._poll_timer = self.provider_scheduler.call_later(
                delay_ms, due, self.provider_scope
            )

    def _run_due(self) -> ProviderRefreshResult:
        self._poll_timer = 0
        if self.state is ProviderState.FAILED:
            self.note_probe_entered()
        if self.state not in {
            ProviderState.READY,
            ProviderState.STALE,
            ProviderState.DEGRADED,
        }:
            return ProviderRefreshResult.failed(
                translate(
                    "data.provider.refresh.not_refreshable",
                    {"provider": Argument.text(repr(self.id))},
                )
            )
        if self.config.interval_from_start and self.config.interval_ms is not None:
            self._schedule_due(self._jittered_interval_ms())
        if self._runs:
            policy = self.config.overlap
            if policy is OverlapPolicy.SKIP:
                self._bump("skipped")
                return ProviderRefreshResult.skipped(
                    translate(
                        "data.provider.refresh.skipped_overlap",
                        {"provider": Argument.text(repr(self.id))},
                    )
                )
            if policy is OverlapPolicy.QUEUE:
                if self._queued_run:
                    self._bump("collapsed")
                else:
                    self._queued_run = True
                    self._bump("queued")
                return ProviderRefreshResult.accepted(
                    translate(
                        "data.provider.refresh.queued_overlap",
                        {"provider": Argument.text(repr(self.id))},
                    )
                )
            if policy is OverlapPolicy.PARALLEL:
                assert self._max_parallel is not None
                if len(self._runs) >= self._max_parallel:
                    self._bump("skipped")
                    return ProviderRefreshResult.skipped(
                        translate(
                            "data.provider.refresh.skipped_parallel_cap",
                            {"provider": Argument.text(repr(self.id))},
                        )
                    )
            elif policy is OverlapPolicy.KILL:
                killed = tuple(self._runs.values())
                for run in killed:
                    if not run.task.cancellation.requested:
                        run.task.cancel()
                        self._bump("killed_overlap")
                    self._cancel_run_timer(run.timeout_timer)
                self._runs.clear()
                self._bump("late_discarded", len(killed))
                self._update_active()
        if self._start_run():
            return ProviderRefreshResult.accepted(
                translate(
                    "data.provider.refresh.accepted",
                    {"provider": Argument.text(repr(self.id))},
                )
            )
        return ProviderRefreshResult.failed(
            translate(
                "data.provider.refresh.rejected_executor",
                {"provider": Argument.text(repr(self.id))},
            )
        )

    def _start_run(self) -> bool:
        generation = self._generation
        started_ms = self.now_ms
        cancellation = CallableCancellation()
        callback = self._callback
        pass_cancellation = self._pass_cancellation

        def work() -> PollResult:
            return _invoke_callable(callback, cancellation, pass_cancellation)

        context = self._context
        task: CallableTask | _AsyncCallableTask | None
        if (
            self._async_callback
            and context is not None
            and context._spawn_task is not None
        ):
            future = cast(
                asyncio.Task[PollResult],
                context._spawn_task(
                    _invoke_callable_async(
                        callback,
                        cancellation,
                        pass_cancellation,
                    ),
                    f"avui-provider-callable:{self.id}:{self._next_run_id}",
                ),
            )
            task = _AsyncCallableTask(future, cancellation)
        else:
            task = self._executor.submit(work, cancellation)
        if task is None:
            self._increment_counter("polls")
            self._bump("executor_rejected")
            self._deliver(
                PollResult.failure(
                    "executor submission queue full (AVUI-RUN-040 bounded skip)"
                )
            )
            self._schedule_after_run(False)
            return False
        run_id = self._next_run_id
        self._next_run_id += 1
        timeout_timer = self._schedule_run_timer(
            self.config.timeout_ms,
            lambda: self._on_run_timeout(run_id),
        )
        self._runs[run_id] = _CallableRunState(
            task, generation, started_ms, timeout_timer
        )
        self._increment_counter("polls")
        self._update_active()
        assert context is not None

        def completed(_future: object) -> None:
            result = context.queue.post(
                Message(
                    Lane.PROVIDER,
                    self._drain_completed_runs,
                    coalesce_key=self._completion_key,
                    replace_on_coalesce=True,
                )
            )
            if result is PostResult.REJECTED:
                self._bump("queue_rejected")

        task.future.add_done_callback(completed)
        return True

    def _drain_completed_runs(self) -> None:
        ready = tuple(
            run_id
            for run_id, state in sorted(self._runs.items())
            if state.task.future.done()
        )
        completed = tuple(self._runs.pop(run_id) for run_id in ready)
        self._update_active()
        for run in completed:
            self._cancel_run_timer(run.timeout_timer)
            try:
                result = run.task.future.result()
            except BaseException as error:
                message = str(error) or type(error).__name__
                result = PollResult.failure(message)
            result.duration_ms = self.now_ms - run.started_ms
            self._on_run_complete(run, result)

    def _on_run_timeout(self, run_id: int) -> None:
        run = self._runs.get(run_id)
        if run is None:
            return
        self._runs.pop(run_id)
        run.task.cancel()
        self._update_active()
        self._bump("timed_out")
        self._bump("late_discarded")
        result = PollResult.failure(
            f"callable timed out after {self.config.timeout_ms} ms"
        )
        result.metadata["timeout"] = True
        self._deliver(result)
        self._schedule_after_run(False)

    def _on_run_complete(self, run: _CallableRunState, result: PollResult) -> None:
        if (
            run.generation != self._generation
            or run.task.cancellation.requested
            or self.state in {ProviderState.STOPPING, ProviderState.STOPPED}
        ):
            self._bump("late_discarded")
            if self._queued_run and not self._runs:
                self._queued_run = False
                self._start_run()
            return
        self._bump("completed")
        ok = result.ok
        self._deliver(result)
        self._schedule_after_run(ok)

    def _schedule_after_run(self, ok: bool) -> None:
        if self._queued_run:
            self._queued_run = False
            self._schedule_due(0)
            return
        if self.config.interval_ms is None and self.state not in {
            ProviderState.FAILED,
            ProviderState.DEGRADED,
        }:
            return
        if self.state is ProviderState.FAILED:
            self._schedule_due(self.config.retry.cap_ms)
        elif not ok:
            self._schedule_due(self._backoff_delay_ms())
        elif not self.config.interval_from_start:
            self._schedule_due(self._jittered_interval_ms())


class TimerProvider(Provider):
    """Monotonic push ticks driven by the owning runtime timer service."""

    def __init__(self, config: ProviderConfig) -> None:
        if not isinstance(config, ProviderConfig):
            raise _providers_argument(
                "timer provider requires a ProviderConfig",
                "config",
                "avui.data.TimerProvider",
            )
        if config.interval_ms is None:
            raise ProviderError(
                ProviderState.CREATED,
                "configure timer without interval",
                config.id,
            )
        super().__init__(
            replace(
                config,
                mode=ProviderMode.PUSH,
                default_merge="replace",
            )
        )
        self._tick_timer = 0
        self._loop_tick_timer: asyncio.TimerHandle | None = None
        self._tick_count = 0

    def on_start(self) -> None:
        interval = self.config.interval_ms
        assert interval is not None

        def tick() -> None:
            self._loop_tick_timer = None
            if self.state is not ProviderState.READY:
                return
            count = self._tick_count
            self._tick_count += 1
            result = PollResult.good({"tick": count, "timestamp_ms": self.now_ms})
            result.metadata["tick"] = count
            self._deliver(result)
            context = self._context
            if context is not None and context._call_later is not None:
                self._loop_tick_timer = context._call_later(
                    interval / 1000,
                    tick,
                )

        context = self._context
        if context is not None and context._call_later is not None:
            self._loop_tick_timer = context._call_later(interval / 1000, tick)
        else:
            self._tick_timer = self.provider_scheduler.call_every(
                interval, tick, self.provider_scope
            )

    def on_stop(self) -> None:
        if self._loop_tick_timer is not None:
            context = self._context
            if context is not None and context._cancel_timer is not None:
                context._cancel_timer(self._loop_tick_timer)
            else:
                self._loop_tick_timer.cancel()
            self._loop_tick_timer = None
        if self._tick_timer:
            self.provider_scheduler.cancel(self._tick_timer)
            self._tick_timer = 0


class TestStepKind(str, Enum):
    EMIT_VALUE = "value"
    EMIT_DEGRADED = "degraded"
    EMIT_ERROR = "error"
    SPAWN_FAILURE = "spawn-failure"
    TIMEOUT = "timeout"
    MID_STREAM_KILL = "mid-stream-kill"
    OVERFLOW = "overflow"
    FLOOD = "flood"
    SEQUENCE_GAP = "gap"
    WAIT = "wait"


@dataclass(frozen=True, slots=True)
class TestStep:
    delay_ms: int = 0
    kind: TestStepKind = TestStepKind.EMIT_VALUE
    value: Any = None
    error: str = ""
    exit_code: int = 1
    malformed: int = 0
    count: int = 0

    def __post_init__(self) -> None:
        source = "avui.data.TestStep"
        if type(self.delay_ms) is not int or not 0 <= self.delay_ms <= _MAX_MS:
            raise _providers_argument(
                "test provider step delay is outside its supported range",
                "delay_ms",
                source,
                context={"minimum": 0, "maximum": _MAX_MS},
            )
        if not isinstance(self.kind, TestStepKind):
            raise _providers_argument(
                "test provider step kind must be a TestStepKind",
                "kind",
                source,
            )
        if not isinstance(self.error, str):
            raise _providers_argument(
                "test provider step error must be a string",
                "error",
                source,
            )
        if "\x00" in self.error:
            raise _providers_argument(
                "test provider step error must be NUL-free text",
                "error",
                source,
            )
        try:
            self.error.encode("utf-8")
        except UnicodeEncodeError as error:
            raise _providers_argument(
                "test provider step error must contain valid Unicode text",
                "error",
                source,
            ) from error
        if (
            type(self.exit_code) is not int
            or not _MIN_I32 <= self.exit_code <= _MAX_I32
        ):
            raise _providers_argument(
                "test provider step exit_code must be a signed 32-bit integer",
                "exit_code",
                source,
                context={"minimum": _MIN_I32, "maximum": _MAX_I32},
            )
        if type(self.malformed) is not int or not 0 <= self.malformed <= _MAX_U64:
            raise _providers_argument(
                "test provider step malformed count must be uint64",
                "malformed",
                source,
                context={"minimum": 0, "maximum": _MAX_U64},
            )
        if type(self.count) is not int or not 0 <= self.count <= _MAX_TEST_COUNT:
            raise _providers_argument(
                "test provider step count exceeds its bounded injection limit",
                "count",
                source,
                context={"minimum": 0, "maximum": _MAX_TEST_COUNT},
            )
        object.__setattr__(
            self,
            "value",
            _copy_provider_json(self.value, "value", source),
        )


class TestProvider(Provider):
    """Virtual-clock scripted values and production-path fault injection."""

    __test__ = False

    def __init__(
        self,
        config: ProviderConfig,
        steps: Sequence[TestStep],
        *,
        repeat: bool = False,
    ) -> None:
        source = "avui.data.TestProvider"
        if not isinstance(config, ProviderConfig):
            raise _providers_argument(
                "test provider requires a ProviderConfig",
                "config",
                source,
            )
        if type(repeat) is not bool:
            raise _providers_argument(
                "test provider repeat flag must be a boolean",
                "repeat",
                source,
            )
        if isinstance(steps, (str, bytes)) or not isinstance(steps, Sequence):
            raise _providers_argument(
                "test provider steps must be a sequence of TestStep values",
                "steps",
                source,
            )
        selected_steps: list[TestStep] = []
        try:
            for index, step in enumerate(steps):
                if index >= _MAX_TEST_STEPS:
                    raise _providers_argument(
                        "test provider script exceeds its step limit",
                        "steps",
                        source,
                        context={"maximum_items": _MAX_TEST_STEPS},
                    )
                if not isinstance(step, TestStep):
                    raise _providers_argument(
                        "test provider steps must contain TestStep values",
                        "steps",
                        source,
                        context={"index": index},
                    )
                selected_steps.append(replace(step, value=step.value))
        except ArgumentError:
            raise
        except Exception as error:
            raise _providers_argument(
                "test provider steps could not be read safely",
                "steps",
                source,
            ) from error
        selected = tuple(selected_steps)
        if not selected:
            raise ProviderError(
                ProviderState.CREATED,
                "configure empty test script",
                config.id,
            )
        if config.default_merge == "append":
            config = replace(config, coalesce=CoalesceMode.NONE)
        super().__init__(config)
        self._steps = selected
        self._repeat = repeat
        self._step_timer = 0

    @property
    def steps(self) -> tuple[TestStep, ...]:
        return tuple(replace(step, value=step.value) for step in self._steps)

    @property
    def repeat(self) -> bool:
        return self._repeat

    def self_scheduled(self) -> bool:
        return True

    def on_start(self) -> None:
        self._schedule_step(0)

    def on_stop(self) -> None:
        if self._step_timer:
            self.provider_scheduler.cancel(self._step_timer)
            self._step_timer = 0

    def _schedule_step(self, index: int) -> None:
        def execute_selected(selected: int = index) -> None:
            self._execute_step(selected)

        self._step_timer = self.provider_scheduler.call_later(
            self._steps[index].delay_ms,
            execute_selected,
            self.provider_scope,
        )

    def _execute_step(self, index: int) -> None:
        self._step_timer = 0
        if self.state in {ProviderState.STOPPING, ProviderState.STOPPED}:
            return
        step = self._steps[index]
        replace_value = self.config.default_merge != "append"
        if step.kind is TestStepKind.EMIT_VALUE:
            self._deliver(PollResult.good(step.value, replace_value))
        elif step.kind is TestStepKind.EMIT_DEGRADED:
            result = PollResult.good(step.value, replace_value)
            result.degraded = True
            result.malformed = step.malformed or 1
            result.error = step.error
            self._deliver(result)
        elif step.kind is TestStepKind.EMIT_ERROR:
            result = PollResult.failure(step.error or "non-OK exit")
            result.exit_code = step.exit_code
            self._deliver(result)
        elif step.kind is TestStepKind.SPAWN_FAILURE:
            result = PollResult.failure(step.error or "spawn failure")
            result.metadata["spawn_failed"] = True
            self._deliver(result)
        elif step.kind is TestStepKind.TIMEOUT:
            result = PollResult.failure(step.error or "timeout expired")
            result.metadata["timeout"] = True
            self._deliver(result)
        elif step.kind is TestStepKind.MID_STREAM_KILL:
            partial = PollResult.good(step.value, replace_value)
            partial.metadata["partial"] = True
            self._deliver(partial)
            killed = PollResult.failure(step.error or "mid-stream kill")
            killed.metadata["killed"] = True
            self._deliver(killed)
        elif step.kind is TestStepKind.OVERFLOW:
            result = PollResult.failure(step.error or "output limit exceeded")
            result.metadata["truncated"] = True
            self._deliver(result)
        elif step.kind is TestStepKind.FLOOD:
            for sequence in range(step.count or 1):
                value = {"flood": sequence} if step.value is None else step.value
                self._deliver(PollResult.good(value, replace_value))
        elif step.kind is TestStepKind.SEQUENCE_GAP:
            self._inject_sequence_gap(step.count or 1)

        following = index + 1
        if following < len(self._steps):
            self._schedule_step(following)
        elif self._repeat:
            self._schedule_step(0)


__all__ = [
    "CallableCancellation",
    "CallableExecutor",
    "CallableProvider",
    "CallableProviderCounters",
    "CallableTask",
    "StaticProvider",
    "TestProvider",
    "TestStep",
    "TestStepKind",
    "TimerProvider",
    "default_callable_executor",
]
