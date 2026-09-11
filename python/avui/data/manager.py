"""Application-owned provider registration, scopes, and lane-2 fan-out."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable, Coroutine, Mapping
from copy import deepcopy
from dataclasses import dataclass, field, replace
from enum import Enum
import random
from typing import Any, overload
from urllib.parse import quote

from avui.errors import ArgumentError, LifecycleError
from avui.i18n import Argument
from avui.runtime import (
    Application,
    Event,
    EventEmitter,
    Lane,
    Message,
    PostResult,
    RuntimeQueue,
    Scheduler,
    SHUTDOWN_GRACE_MS,
    Scope,
    ScopeKind,
)

from .buffers import DEFAULT_RECORD_CAPACITY
from .messages import translate
from .provider import (
    CoalesceMode,
    PollResult,
    Provider,
    ProviderContext,
    ProviderError,
    ProviderReason,
    ProviderRefreshResult,
    ProviderState,
    ProviderStateChange,
)
from .sample import Sample, SampleQuality, valid_provider_address


class SampleDisposition(str, Enum):
    ACCEPTED = "accepted"
    PAUSE = "pause"


SampleSubscriber = Callable[[Sample], SampleDisposition | None]
StateSubscriber = Callable[[Event], None]
StateObserver = Callable[[Event], None]


_QUALITY_RANK = {
    SampleQuality.GOOD: 0,
    SampleQuality.STALE: 1,
    SampleQuality.DEGRADED: 2,
    SampleQuality.ERROR: 3,
}
_APPEND_COUNTERS = ("malformed", "skipped", "short_rows")
_MAX_U64 = 2**64 - 1
PROVIDER_ORDERED_FANOUT_CAPACITY = 1024
PROVIDER_ORDERED_FANOUT_BATCH = 128
PROVIDER_STATE_FANOUT_CAPACITY = 64
PROVIDER_FANOUT_RECOVERY_MS = 50


def _manager_argument(
    message: str,
    parameter: str,
    source: str,
    *,
    address: str | None = None,
    context: Mapping[str, object] | None = None,
) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
        address=address,
        context=context,
    )


def _manager_invariant(message: str, source: str) -> LifecycleError:
    return LifecycleError(
        message,
        code="runtime.provider_manager_invariant",
        source=source,
        remediation="Stop the affected provider and inspect manager diagnostics.",
    )


@dataclass(frozen=True, slots=True)
class ProviderManagerCounters:
    sample_queue_rejected: int = 0
    state_queue_rejected: int = 0
    sample_recovered: int = 0
    state_recovered: int = 0
    ordered_dropped: int = 0
    state_dropped: int = 0
    flow_pauses: int = 0
    flow_resumes: int = 0
    flow_deferred: int = 0
    sample_callback_failures: int = 0
    state_callback_failures: int = 0
    state_observer_failures: int = 0

    def __post_init__(self) -> None:
        for name in self.__dataclass_fields__:
            value = getattr(self, name)
            if type(value) is not int or not 0 <= value <= _MAX_U64:
                raise _manager_argument(
                    "provider manager counters must be uint64 integers",
                    name,
                    "avui.data.ProviderManagerCounters",
                    context={"minimum": 0, "maximum": _MAX_U64},
                )

    def to_json(self) -> dict[str, int]:
        return {
            "sample_queue_rejected": self.sample_queue_rejected,
            "state_queue_rejected": self.state_queue_rejected,
            "sample_recovered": self.sample_recovered,
            "state_recovered": self.state_recovered,
            "ordered_dropped": self.ordered_dropped,
            "state_dropped": self.state_dropped,
            "flow_pauses": self.flow_pauses,
            "flow_resumes": self.flow_resumes,
            "flow_deferred": self.flow_deferred,
            "sample_callback_failures": self.sample_callback_failures,
            "state_callback_failures": self.state_callback_failures,
            "state_observer_failures": self.state_observer_failures,
        }


def _metadata_count(metadata: dict[str, Any], key: str, fallback: int = 0) -> int:
    value = metadata.get(key, fallback)
    return value if type(value) is int and value >= 0 else fallback


def _saturated_add(left: int, right: int) -> tuple[int, bool]:
    total = left + right
    return (min(total, _MAX_U64), total > _MAX_U64)


def _append_concat(first: Sample, latest: Sample) -> Sample:
    first_value = first.value
    latest_value = latest.value
    if type(first_value) is not list or type(latest_value) is not list:
        raise _manager_invariant(
            "append-concat requires record-batch arrays",
            "avui.data.manager._append_concat",
        )
    metadata = latest.metadata
    batch_count, saturated = _saturated_add(
        _metadata_count(first.metadata, "coalesced_batches", 1),
        _metadata_count(latest.metadata, "coalesced_batches", 1),
    )
    metadata["coalesced_batches"] = batch_count
    metadata["sequence_first"] = _metadata_count(
        first.metadata, "sequence_first", first.sequence
    )
    metadata["sequence_last"] = latest.sequence
    metadata["records"] = len(first_value) + len(latest_value)
    for key in _APPEND_COUNTERS:
        count, counter_saturated = _saturated_add(
            _metadata_count(first.metadata, key),
            _metadata_count(latest.metadata, key),
        )
        saturated = saturated or counter_saturated
        if count:
            metadata[key] = count
    if saturated:
        metadata["counter_saturated"] = True
    quality = (
        first.quality
        if _QUALITY_RANK[first.quality] > _QUALITY_RANK[latest.quality]
        else latest.quality
    )
    return Sample(
        value=first_value + latest_value,
        timestamp_ms=latest.timestamp_ms,
        wall_timestamp_ms=latest.wall_timestamp_ms,
        sequence=latest.sequence,
        source_id=latest.source_id,
        quality=quality,
        metadata=metadata,
    )


@dataclass(slots=True)
class _SampleSubscription:
    identifier: int
    callback: SampleSubscriber
    deferred: Sample | None = None
    flow_control: bool = False


@dataclass(slots=True)
class _Entry:
    provider: Provider
    scope: Scope
    pending: Sample | None = None
    append_concat_sealed: bool = False
    ordered_samples: deque[Sample] = field(default_factory=deque)
    pending_states: deque[Event] = field(default_factory=deque)
    fanout_timer: int | None = None
    sample_subscribers: list[_SampleSubscription] = field(default_factory=list)
    state_subscribers: list[tuple[int, StateSubscriber]] = field(default_factory=list)
    async_task: asyncio.Task[None] | None = None


class ProviderManager:
    """Run each provider once and fan immutable envelopes to all consumers."""

    def __init__(
        self,
        application: Application,
        *,
        wall_now: Callable[[], int] | None = None,
    ) -> None:
        if not isinstance(application, Application):
            raise _manager_argument(
                "provider manager requires an Application",
                "application",
                "avui.data.ProviderManager",
            )
        if wall_now is not None and not callable(wall_now):
            raise _manager_argument(
                "provider manager wall clock must be callable or None",
                "wall_now",
                "avui.data.ProviderManager",
            )
        self._application: Application | None = application
        self._emitter: EventEmitter | None = EventEmitter(
            application.next_sequence,
            application.clock,
            "runtime:provider-manager",
        )
        self._wall_now = wall_now
        self._entries: dict[str, _Entry] = {}
        self._closed_provider_ids: tuple[str, ...] = ()
        self._next_subscription = 0
        self._state_observer: StateObserver | None = None
        self._jitter = random.Random(0xA701)
        self._shutdown = False
        self._alive = True
        self._closing = False
        self._counters = ProviderManagerCounters()
        self._async_blocking_runner: (
            Callable[[Callable[[], Any]], Coroutine[Any, Any, Any]] | None
        ) = None

    def _install_async_blocking_runner(
        self,
        runner: Callable[[Callable[[], Any]], Coroutine[Any, Any, Any]],
    ) -> None:
        if not callable(runner):
            raise _manager_argument(
                "provider manager blocking runner must be callable",
                "runner",
                "avui.data.ProviderManager._install_async_blocking_runner",
            )
        self._async_blocking_runner = runner

    @property
    def application(self) -> Application:
        application = self._application
        if application is None:
            raise ProviderError("-", "access closed manager application", "*")
        return application

    @property
    def scheduler(self) -> Scheduler:
        return self.application.scheduler

    @property
    def queue(self) -> RuntimeQueue:
        return self.application.queue

    @property
    def size(self) -> int:
        return (
            len(self._entries)
            if self._alive
            else len(self._closed_provider_ids)
        )

    @property
    def counters(self) -> ProviderManagerCounters:
        return self._counters

    @property
    def closed(self) -> bool:
        return not self._alive

    def _bump(self, name: str, amount: int = 1) -> None:
        if name not in ProviderManagerCounters.__dataclass_fields__:
            raise _manager_invariant(
                "provider manager counter name is not registered",
                "avui.data.ProviderManager._bump",
            )
        if type(amount) is not int or amount < 0:
            raise _manager_invariant(
                "provider manager counter increment must be non-negative",
                "avui.data.ProviderManager._bump",
            )
        self._counters = replace(
            self._counters,
            **{name: min(_MAX_U64, getattr(self._counters, name) + amount)},
        )

    @property
    def provider_ids(self) -> tuple[str, ...]:
        return (
            tuple(sorted(self._entries))
            if self._alive
            else self._closed_provider_ids
        )

    @overload
    def add(self, provider: Provider, /) -> None: ...

    @overload
    def add(self, identifier: str, provider: Provider, /) -> None: ...

    def add(
        self,
        provider_or_id: Provider | str,
        provider: Provider | None = None,
        /,
    ) -> None:
        if provider is None:
            selected = provider_or_id
            claimed_id: str | None = None
        else:
            if not isinstance(provider_or_id, str) or not provider_or_id:
                raise _manager_argument(
                    "provider manager claimed id must be non-empty text",
                    "identifier",
                    "avui.data.ProviderManager.add",
                )
            selected = provider
            claimed_id = provider_or_id
        if not isinstance(selected, Provider):
            raise _manager_argument(
                "provider manager add requires a Provider",
                "provider",
                "avui.data.ProviderManager.add",
            )
        if self._shutdown:
            raise ProviderError("-", "register after manager shutdown", selected.id)
        application = self.application
        if application.root_scope.torn_down:
            raise ProviderError(
                "-", "register after application scope teardown", selected.id
            )
        if selected.state is not ProviderState.CREATED:
            raise ProviderError(
                selected.state, "register non-created provider", selected.id
            )
        candidate_id = selected.id if claimed_id is None else claimed_id
        if candidate_id in self._entries:
            raise ProviderError(
                ProviderState.CREATED, "register duplicate id", candidate_id
            )
        try:
            application_segment = quote(
                application.app_id, safe="-._~", errors="strict"
            )
            provider_segment = quote(candidate_id, safe="-._~", errors="strict")
        except UnicodeEncodeError as error:
            raise ProviderError(
                ProviderState.CREATED,
                "register id that is not valid Unicode",
                candidate_id,
            ) from error
        address = f"avui://app/{application_segment}/provider/{provider_segment}"
        if not valid_provider_address(address):
            raise ProviderError(
                ProviderState.CREATED,
                "register id that cannot form an address",
                candidate_id,
            )
        if claimed_id is not None:
            selected._claim_id(claimed_id)
        selected._set_address(address)
        scope = application.root_scope.create_child(
            ScopeKind.PROVIDER, f"provider:{selected.id}"
        )
        self._entries[selected.id] = _Entry(selected, scope)

    def lookup(self, provider_id: str) -> Provider | None:
        if not isinstance(provider_id, str):
            raise _manager_argument(
                "provider lookup id must be a string",
                "provider_id",
                "avui.data.ProviderManager.lookup",
            )
        entry = self._entries.get(provider_id)
        return None if entry is None else entry.provider

    def _entry(self, provider_id: str) -> _Entry:
        if not isinstance(provider_id, str):
            raise _manager_argument(
                "provider id must be a string",
                "provider_id",
                "avui.data.ProviderManager",
            )
        entry = self._entries.get(provider_id)
        if entry is None:
            raise ProviderError("-", "access unknown provider", provider_id)
        return entry

    def address_of(self, provider_id: str) -> str:
        return self._entry(provider_id).provider.address

    def _context(self, entry: _Entry, *, async_owned: bool = False) -> ProviderContext:
        application = self.application
        task_spawner: (
            Callable[[Coroutine[Any, Any, Any], str], asyncio.Task[Any]] | None
        ) = None
        timer_service: (
            Callable[[float, Callable[[], None]], asyncio.TimerHandle] | None
        ) = None
        timer_canceller: Callable[[asyncio.TimerHandle], None] | None = None
        if async_owned:

            def spawn(
                coroutine: Coroutine[Any, Any, Any],
                name: str,
            ) -> asyncio.Task[Any]:
                return application.async_runtime.create_task_nowait(
                    entry.scope,
                    coroutine,
                    name=name,
                )

            task_spawner = spawn

            def call_later(
                delay_seconds: float,
                callback: Callable[[], None],
            ) -> asyncio.TimerHandle:
                return application.async_runtime.call_later_nowait(
                    entry.scope,
                    delay_seconds,
                    callback,
                )

            timer_service = call_later

            def cancel_timer(timer: asyncio.TimerHandle) -> None:
                application.async_runtime.cancel_timer_nowait(entry.scope, timer)

            timer_canceller = cancel_timer

        context = ProviderContext(
            scheduler=application.scheduler,
            queue=application.queue,
            scope=entry.scope,
            uniform=self._jitter.random,
            wall_now=self._wall_now,
            on_state_change=self._publish_state_change,
            on_deliver=self._publish_sample,
        )
        if (
            task_spawner is not None
            and timer_service is not None
            and timer_canceller is not None
        ):
            context._install_async_services(
                task_spawner,
                timer_service,
                timer_canceller,
                self._async_blocking_runner,
            )
        return context

    def start(self, provider_id: str) -> None:
        if self._shutdown:
            raise ProviderError("-", "start after manager shutdown", provider_id)
        application = self.application
        if application.root_scope.torn_down:
            raise ProviderError(
                "-", "start after application scope teardown", provider_id
            )
        entry = self._entry(provider_id)
        provider = entry.provider
        if provider.state is ProviderState.STOPPED:
            entry.scope = application.root_scope.create_child(
                ScopeKind.PROVIDER, f"provider:{provider.id}"
            )
        provider.start(self._context(entry))

    async def start_async(self, provider_id: str) -> None:
        if self._shutdown:
            raise ProviderError("-", "start after manager shutdown", provider_id)
        application = self.application
        if application.root_scope.torn_down:
            raise ProviderError(
                "-", "start after application scope teardown", provider_id
            )
        coordinator = application.async_runtime
        if not coordinator.started or coordinator.closed:
            raise ProviderError("-", "start outside asyncio runtime", provider_id)
        entry = self._entry(provider_id)
        provider = entry.provider
        if provider.state not in {ProviderState.CREATED, ProviderState.STOPPED}:
            raise ProviderError(provider.state, "start", provider.id)
        existing = entry.async_task
        if existing is not None and not existing.done():
            raise ProviderError(provider.state, "start async task twice", provider.id)
        if provider.state is ProviderState.STOPPED:
            entry.scope = application.root_scope.create_child(
                ScopeKind.PROVIDER, f"provider:{provider.id}"
            )
        loop = asyncio.get_running_loop()
        started: asyncio.Future[None] = loop.create_future()
        context = self._context(entry, async_owned=True)

        async def run_lifecycle() -> None:
            try:
                provider.start(context)
                if not started.done():
                    started.set_result(None)
                await asyncio.Future()
            except asyncio.CancelledError:
                if not started.done():
                    started.cancel()
                raise
            except BaseException as error:
                if not started.done():
                    started.set_exception(error)
                    return
                raise
            finally:
                provider.stop(ProviderReason.SCOPE_CANCELLED)

        task = await coordinator.create_task(
            entry.scope,
            run_lifecycle(),
            name=f"avui-provider:{provider.id}",
        )
        entry.async_task = task

        def completed(selected: asyncio.Task[None]) -> None:
            if not started.done():
                if selected.cancelled():
                    started.cancel()
                else:
                    error = selected.exception()
                    if error is None:
                        error = ProviderError(
                            provider.state,
                            "finish async lifecycle before startup",
                            provider.id,
                        )
                    started.set_exception(error)
            if entry.async_task is selected:
                entry.async_task = None

        task.add_done_callback(completed)
        await started

    def stop(
        self,
        provider_id: str,
        reason: str = ProviderReason.STOP_REQUEST,
    ) -> None:
        entry = self._entry(provider_id)
        errors: list[BaseException] = []
        try:
            entry.provider.stop(reason)
        except BaseException as error:
            errors.append(error)
        self._finish_stop(entry, errors)
        self._raise_cleanup_errors("provider stop failed", errors)

    def _finish_stop(
        self,
        entry: _Entry,
        errors: list[BaseException],
    ) -> None:
        if not self._alive:
            return
        self._discard_pending_samples(entry)
        try:
            self._maybe_cancel_fanout_recovery(entry)
        except BaseException as error:
            errors.append(error)
        if not entry.scope.torn_down:
            try:
                entry.scope.teardown()
            except BaseException as error:
                errors.append(error)

    def _discard_pending_samples(self, entry: _Entry) -> None:
        if entry.pending is not None:
            entry.provider._note_dropped_post()
        for _sample in entry.ordered_samples:
            entry.provider._note_dropped_post()
        for subscriber in entry.sample_subscribers:
            if subscriber.deferred is not None:
                entry.provider._note_dropped_post()
                subscriber.deferred = None
        entry.pending = None
        entry.append_concat_sealed = False
        entry.ordered_samples.clear()

    async def stop_async(
        self,
        provider_id: str,
        reason: str = ProviderReason.STOP_REQUEST,
    ) -> None:
        entry = self._entry(provider_id)
        errors: list[BaseException] = []
        task = entry.async_task
        if task is not None and not task.done():
            try:
                entry.scope.cancel()
            except BaseException as error:
                errors.append(error)
            results = await asyncio.gather(task, return_exceptions=True)
            for result in results:
                if isinstance(result, BaseException) and not isinstance(
                    result, asyncio.CancelledError
                ):
                    errors.append(result)
        if entry.scope.cancel_requested and not await self.application.async_runtime.wait_scope(
            entry.scope,
            SHUTDOWN_GRACE_MS,
        ):
            errors.append(
                ProviderError(
                    entry.provider.state,
                    "finish async scope within shutdown grace",
                    entry.provider.id,
                )
            )
        if entry.provider.state is not ProviderState.STOPPED:
            try:
                entry.provider.stop(reason)
            except BaseException as error:
                errors.append(error)
        self._finish_stop(entry, errors)
        self._raise_cleanup_errors("provider async stop failed", errors)

    def request_refresh(self, provider_id: str) -> ProviderRefreshResult:
        application = self._application
        if (
            self._shutdown
            or application is None
            or application.root_scope.torn_down
        ):
            return ProviderRefreshResult.failed(
                translate("data.provider.manager_shutdown")
            )
        entry = self._entry(provider_id)
        provider = entry.provider
        if not provider.supports_manual_refresh():
            return ProviderRefreshResult.failed(
                translate(
                    "data.provider.not_manually_refreshable",
                    {"provider": Argument.text(repr(provider.id))},
                )
            )
        if provider.state in {ProviderState.CREATED, ProviderState.STOPPED}:
            self.start(provider_id)
        return provider.request_refresh()

    def start_all(self) -> None:
        for provider_id in self.provider_ids:
            if not self._alive:
                break
            self.start(provider_id)

    async def start_all_async(self) -> None:
        for provider_id in self.provider_ids:
            if not self._alive:
                break
            await self.start_async(provider_id)

    def stop_all(self) -> None:
        errors: list[BaseException] = []
        for provider_id in self.provider_ids:
            if not self._alive:
                break
            try:
                self.stop(provider_id)
            except BaseException as error:
                errors.append(error)
        self._raise_cleanup_errors("provider manager stop failed", errors)

    async def stop_all_async(self) -> None:
        errors: list[BaseException] = []
        for provider_id in self.provider_ids:
            if not self._alive:
                break
            try:
                await self.stop_async(provider_id)
            except BaseException as error:
                errors.append(error)
        self._raise_cleanup_errors("provider manager async stop failed", errors)

    def shutdown(self) -> None:
        if self._shutdown:
            return
        self._shutdown = True
        self.stop_all()

    async def shutdown_async(self) -> None:
        if self._shutdown:
            return
        self._shutdown = True
        await self.stop_all_async()

    def close(self) -> None:
        if not self._alive or self._closing:
            return
        self._closing = True
        errors: list[BaseException] = []
        try:
            self.shutdown()
        except BaseException as error:
            errors.append(error)
        application = self._application
        scheduler = None if application is None else application.scheduler
        entries = tuple(self._entries.values())
        self._closed_provider_ids = tuple(sorted(self._entries))
        self._entries.clear()
        self._alive = False
        self._state_observer = None
        self._async_blocking_runner = None
        self._application = None
        self._emitter = None
        self._wall_now = None
        for entry in entries:
            fanout_timer, entry.fanout_timer = entry.fanout_timer, None
            entry.pending = None
            entry.append_concat_sealed = False
            entry.ordered_samples.clear()
            entry.pending_states.clear()
            entry.sample_subscribers.clear()
            entry.state_subscribers.clear()
            if fanout_timer is not None and scheduler is not None:
                try:
                    scheduler.cancel(fanout_timer)
                except BaseException as error:
                    errors.append(error)
        self._raise_cleanup_errors("provider manager close failed", errors)

    @staticmethod
    def _raise_cleanup_errors(
        message: str, errors: list[BaseException]
    ) -> None:
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup(message, errors)

    def _next_subscription_id(self) -> int:
        if self._next_subscription >= _MAX_U64:
            raise LifecycleError(
                "provider manager subscription identifier space is exhausted",
                code="runtime.provider_subscription_id_exhausted",
                source="avui.data.ProviderManager.subscribe",
                remediation="Close and replace the provider manager before subscribing again.",
            )
        self._next_subscription += 1
        return self._next_subscription

    def subscribe(self, provider_id: str, callback: SampleSubscriber) -> int:
        entry = self._entry(provider_id)
        if not callable(callback):
            raise _manager_argument(
                "provider sample subscriber must be callable",
                "callback",
                "avui.data.ProviderManager.subscribe",
                address=entry.provider.address,
            )
        identifier = self._next_subscription_id()
        entry.sample_subscribers.append(_SampleSubscription(identifier, callback))
        return identifier

    def subscribe_flow(self, provider_id: str, callback: SampleSubscriber) -> int:
        entry = self._entry(provider_id)
        if not callable(callback):
            raise _manager_argument(
                "provider sample subscriber must be callable",
                "callback",
                "avui.data.ProviderManager.subscribe_flow",
                address=entry.provider.address,
            )
        if not entry.provider.supports_flow_control():
            raise ProviderError(
                entry.provider.state,
                "subscribe with pause-upstream (flow control unsupported)",
                entry.provider.id,
            )
        identifier = self._next_subscription_id()
        entry.sample_subscribers.append(
            _SampleSubscription(identifier, callback, flow_control=True)
        )
        return identifier

    def resume(self, identifier: int) -> bool:
        for entry in self._entries.values():
            subscriber = next(
                (
                    candidate
                    for candidate in entry.sample_subscribers
                    if candidate.identifier == identifier
                ),
                None,
            )
            if subscriber is None or subscriber.deferred is None:
                continue
            try:
                disposition = subscriber.callback(subscriber.deferred)
            except Exception:
                self._bump("sample_callback_failures")
                disposition = SampleDisposition.ACCEPTED
            if not self._alive or entry.provider.state in {
                ProviderState.STOPPING,
                ProviderState.STOPPED,
            }:
                return False
            if disposition is SampleDisposition.PAUSE:
                return False
            subscriber.deferred = None
            self._resume_provider_if_clear(entry)
            return True
        return False

    def subscribe_state(self, provider_id: str, callback: StateSubscriber) -> int:
        entry = self._entry(provider_id)
        if not callable(callback):
            raise _manager_argument(
                "provider state subscriber must be callable",
                "callback",
                "avui.data.ProviderManager.subscribe_state",
                address=entry.provider.address,
            )
        identifier = self._next_subscription_id()
        entry.state_subscribers.append((identifier, callback))
        return identifier

    def unsubscribe(self, identifier: int) -> bool:
        if type(identifier) is not int or identifier <= 0:
            return False
        for entry in self._entries.values():
            for index, subscriber in enumerate(entry.sample_subscribers):
                if subscriber.identifier == identifier:
                    del entry.sample_subscribers[index]
                    self._resume_provider_if_clear(entry)
                    return True
            for index, (candidate, _callback) in enumerate(entry.state_subscribers):
                if candidate == identifier:
                    del entry.state_subscribers[index]
                    return True
        return False

    def set_state_observer(self, observer: StateObserver | None) -> None:
        if observer is not None and not callable(observer):
            raise _manager_argument(
                "provider state observer must be callable or None",
                "observer",
                "avui.data.ProviderManager.set_state_observer",
            )
        if not self._alive:
            if observer is None:
                return
            raise ProviderError("-", "set observer after manager close", "*")
        self._state_observer = observer

    def _publish_state_change(
        self, provider: Provider, change: ProviderStateChange
    ) -> None:
        emitter = self._emitter
        if not self._alive or emitter is None:
            return
        entry = self._entries.get(provider.id)
        if entry is not None and change.to_state is ProviderState.STOPPED:
            self._discard_pending_samples(entry)
        if (
            entry is not None
            and len(entry.pending_states) == PROVIDER_STATE_FANOUT_CAPACITY
        ):
            entry.pending_states.popleft()
            provider._note_dropped_post()
            self._bump("state_dropped")
        payload: dict[str, Any] = {
            "provider": provider.address,
            "provider_id": provider.id,
            "from": change.from_state.json_spelling,
            "to": change.to_state.json_spelling,
            "reason": change.reason,
            "error": change.error_digest or None,
            "restarts": change.restart_count,
        }
        if change.to_state is ProviderState.STOPPED:
            payload["counters"] = provider.counters.to_json()
        event = emitter.emit("provider.state.changed", payload, provider.address)
        state_observer = self._state_observer
        if state_observer is not None:
            try:
                state_observer(event)
            except Exception:
                self._bump("state_observer_failures")
        if not self._alive:
            return
        entry = self._entries.get(provider.id)
        if entry is None:
            return
        if not entry.state_subscribers:
            return
        entry.pending_states.append(event)
        self._post_state_fanout(provider.id)
        self._arm_fanout_recovery(provider.id)

    def _post_state_fanout(self, provider_id: str) -> None:
        entry = self._entry(provider_id)
        if not entry.pending_states:
            return
        expected_sequence = entry.pending_states[-1].seq

        def deliver_state(
            selected_id: str = provider_id,
            selected_sequence: int = expected_sequence,
        ) -> None:
            if self._alive:
                self._deliver_state_fanout(
                    selected_id,
                    recovered=False,
                    expected_sequence=selected_sequence,
                )

        posted = self.queue.post(Message(Lane.PROVIDER, deliver_state))
        if posted is PostResult.REJECTED:
            self._bump("state_queue_rejected")

    def _deliver_state_fanout(
        self,
        provider_id: str,
        *,
        recovered: bool,
        expected_sequence: int = 0,
    ) -> None:
        entry = self._entries.get(provider_id)
        if entry is None:
            return
        if not recovered and (
            not entry.pending_states or entry.pending_states[0].seq != expected_sequence
        ):
            return
        take = len(entry.pending_states) if recovered else 1
        events = tuple(entry.pending_states.popleft() for _index in range(take))
        if recovered and events:
            self._bump("state_recovered")
        for event in events:
            for _identifier, callback in tuple(entry.state_subscribers):
                try:
                    callback(event)
                except Exception:
                    self._bump("state_callback_failures")
                if not self._alive:
                    return
        self._maybe_cancel_fanout_recovery(entry)

    def _enqueue_ordered_sample(self, entry: _Entry, sample: Sample) -> int:
        if len(entry.ordered_samples) == PROVIDER_ORDERED_FANOUT_CAPACITY:
            entry.ordered_samples.popleft()
            entry.provider._note_dropped_post()
            self._bump("ordered_dropped")
        entry.ordered_samples.append(sample)
        return sample.sequence

    def _post_ordered_fanout(self, provider_id: str, expected_sequence: int) -> None:
        entry = self._entry(provider_id)
        if not entry.ordered_samples:
            return

        def deliver_ordered(
            selected_id: str = provider_id,
            selected_sequence: int = expected_sequence,
        ) -> None:
            if self._alive:
                self._deliver_ordered_fanout(
                    selected_id,
                    recovered=False,
                    expected_sequence=selected_sequence,
                )

        posted = self.queue.post(Message(Lane.PROVIDER, deliver_ordered))
        if posted is PostResult.REJECTED:
            self._bump("sample_queue_rejected")

    def _deliver_ordered_fanout(
        self,
        provider_id: str,
        *,
        recovered: bool,
        expected_sequence: int = 0,
    ) -> None:
        entry = self._entries.get(provider_id)
        if entry is None:
            return
        if entry.provider.flow_paused or entry.pending is not None:
            self._maybe_cancel_fanout_recovery(entry)
            return
        if not recovered and (
            not entry.ordered_samples
            or entry.ordered_samples[0].sequence != expected_sequence
        ):
            return
        take = (
            min(PROVIDER_ORDERED_FANOUT_BATCH, len(entry.ordered_samples))
            if recovered
            else 1
        )
        delivered = False
        for _index in range(take):
            if entry.provider.flow_paused:
                break
            sample = entry.ordered_samples.popleft()
            if entry.provider.state in {
                ProviderState.STOPPING,
                ProviderState.STOPPED,
            }:
                entry.provider._note_dropped_post()
                continue
            entry.provider._note_sample_posted()
            self._fanout_sample(entry, sample)
            if not self._alive:
                return
            delivered = True
        if recovered and delivered:
            self._bump("sample_recovered")
        self._maybe_cancel_fanout_recovery(entry)

    def _deliver_pending_sample(self, provider_id: str, *, recovered: bool) -> None:
        entry = self._entries.get(provider_id)
        if entry is None or entry.pending is None:
            return
        if entry.provider.flow_paused:
            self._maybe_cancel_fanout_recovery(entry)
            return
        sample = entry.pending
        entry.pending = None
        entry.append_concat_sealed = False
        if entry.provider.state in {
            ProviderState.STOPPING,
            ProviderState.STOPPED,
        }:
            entry.provider._note_dropped_post()
        else:
            if recovered:
                self._bump("sample_recovered")
            entry.provider._note_sample_posted()
            self._fanout_sample(entry, sample)
            if not self._alive:
                return
        self._maybe_cancel_fanout_recovery(entry)

    def _fanout_sample(self, entry: _Entry, sample: Sample) -> None:
        identifiers = tuple(
            subscriber.identifier for subscriber in entry.sample_subscribers
        )
        for identifier in identifiers:
            subscriber = next(
                (
                    candidate
                    for candidate in entry.sample_subscribers
                    if candidate.identifier == identifier
                ),
                None,
            )
            if subscriber is None:
                continue
            if subscriber.deferred is not None:
                entry.provider._note_dropped_post()
                continue
            try:
                disposition = subscriber.callback(sample)
            except Exception:
                self._bump("sample_callback_failures")
                disposition = SampleDisposition.ACCEPTED
            if not self._alive or entry.provider.state in {
                ProviderState.STOPPING,
                ProviderState.STOPPED,
            }:
                return
            if (
                not subscriber.flow_control
                or disposition is not SampleDisposition.PAUSE
            ):
                continue
            subscriber = next(
                (
                    candidate
                    for candidate in entry.sample_subscribers
                    if candidate.identifier == identifier
                ),
                None,
            )
            if subscriber is None:
                continue
            subscriber.deferred = sample
            self._bump("flow_deferred")
            if not entry.provider.flow_paused and entry.provider.pause_flow():
                self._bump("flow_pauses")

    def _resume_provider_if_clear(self, entry: _Entry) -> None:
        if (
            not any(
                subscriber.deferred is not None
                for subscriber in entry.sample_subscribers
            )
            and entry.provider.flow_paused
            and entry.provider.resume_flow()
        ):
            self._bump("flow_resumes")
            self._post_resumed_fanout(entry.provider.id)

    def _post_resumed_fanout(self, provider_id: str) -> None:
        entry = self._entry(provider_id)
        if entry.pending is None and not entry.ordered_samples:
            return

        def deliver_resumed(selected_id: str = provider_id) -> None:
            if self._alive:
                self._deliver_resumed_fanout(selected_id)

        posted = self.queue.post(
            Message(
                Lane.PROVIDER,
                deliver_resumed,
                coalesce_key=f"provider-resumed:{provider_id}",
            )
        )
        if posted is PostResult.REJECTED:
            self._bump("sample_queue_rejected")
        self._arm_fanout_recovery(provider_id)

    def _deliver_resumed_fanout(self, provider_id: str) -> None:
        entry = self._entries.get(provider_id)
        if entry is None or entry.provider.flow_paused:
            return
        if entry.pending is not None:
            self._deliver_pending_sample(provider_id, recovered=True)
        if (
            not entry.provider.flow_paused
            and entry.ordered_samples
            and entry.pending is None
        ):
            self._deliver_ordered_fanout(provider_id, recovered=True)
        self._arm_fanout_recovery(provider_id)

    def _arm_fanout_recovery(self, provider_id: str) -> None:
        entry = self._entry(provider_id)
        samples_recoverable = not entry.provider.flow_paused and (
            entry.pending is not None or entry.ordered_samples
        )
        if entry.fanout_timer is not None or not (
            samples_recoverable or entry.pending_states
        ):
            return

        def recover(selected_id: str = provider_id) -> None:
            if self._alive:
                self._recover_fanout(selected_id)

        entry.fanout_timer = self.scheduler.call_later(
            PROVIDER_FANOUT_RECOVERY_MS, recover
        )

    def _maybe_cancel_fanout_recovery(self, entry: _Entry) -> None:
        samples_recoverable = not entry.provider.flow_paused and (
            entry.pending is not None or entry.ordered_samples
        )
        if entry.fanout_timer is None or samples_recoverable or entry.pending_states:
            return
        if self.scheduler.cancel(entry.fanout_timer):
            entry.fanout_timer = None

    def _recover_fanout(self, provider_id: str) -> None:
        entry = self._entries.get(provider_id)
        if entry is None:
            return
        entry.fanout_timer = None
        if entry.pending_states:
            self._deliver_state_fanout(provider_id, recovered=True)
        if not entry.provider.flow_paused and entry.pending is not None:
            self._deliver_pending_sample(provider_id, recovered=True)
        if (
            not entry.provider.flow_paused
            and entry.ordered_samples
            and entry.pending is None
        ):
            self._deliver_ordered_fanout(provider_id, recovered=True)
        self._arm_fanout_recovery(provider_id)

    def _sample_metadata(self, result: PollResult) -> dict[str, Any]:
        metadata = deepcopy(result.metadata)
        if result.exit_code is not None:
            metadata["exit_code"] = result.exit_code
        if result.duration_ms is not None:
            metadata["duration_ms"] = result.duration_ms
        if result.malformed:
            metadata["malformed"] = result.malformed
        if not result.ok:
            metadata["error"] = result.error
        return metadata

    def _publish_sample(self, provider: Provider, result: PollResult) -> None:
        application = self._application
        if not self._alive or application is None:
            provider._note_dropped_post()
            return
        entry = self._entry(provider.id)
        if provider.state in {ProviderState.STOPPING, ProviderState.STOPPED}:
            provider._note_dropped_post()
            return
        wall_timestamp: int | None = None
        wall_now = self._wall_now
        if wall_now is not None:
            try:
                candidate = wall_now()
                if type(candidate) is int and 0 <= candidate <= 2**63 - 1:
                    wall_timestamp = candidate
            except Exception:
                # Optional display/logging time must never destabilize the
                # monotonic acquisition path or leak arbitrary diagnostics.
                wall_timestamp = None
        if not self._alive:
            provider._note_dropped_post()
            return
        sample = Sample(
            value=result.value,
            timestamp_ms=application.clock.now_ms,
            wall_timestamp_ms=wall_timestamp,
            sequence=provider._next_sequence(),
            source_id=provider.address,
            quality=(
                SampleQuality.ERROR
                if not result.ok
                else SampleQuality.DEGRADED
                if result.degraded
                else SampleQuality.GOOD
            ),
            metadata=self._sample_metadata(result),
        )
        if not entry.sample_subscribers:
            return
        ordered_sequence: int | None = None
        if provider.config.coalesce is CoalesceMode.LATEST_VALUE:
            entry.pending = sample

            def deliver_latest(provider_id: str = provider.id) -> None:
                if self._alive:
                    self._deliver_pending_sample(provider_id, recovered=False)

            message = Message(
                Lane.PROVIDER,
                deliver_latest,
                coalesce_key=f"provider-sample:{provider.id}",
            )
            posted = self.queue.post(message)
            if posted is PostResult.REJECTED:
                self._bump("sample_queue_rejected")
            self._arm_fanout_recovery(provider.id)
            return
        elif (
            provider.config.coalesce is CoalesceMode.APPEND_CONCAT
            and type(sample.value) is list
        ):
            use_pending = False
            sample_size = len(sample.value)
            if entry.ordered_samples:
                ordered_sequence = self._enqueue_ordered_sample(entry, sample)
            elif entry.pending is None:
                entry.pending = sample
                entry.append_concat_sealed = sample_size >= DEFAULT_RECORD_CAPACITY
                use_pending = True
            elif not entry.append_concat_sealed:
                pending_value = entry.pending.value
                if type(pending_value) is not list:
                    raise _manager_invariant(
                        "append-concat pending value is not an array",
                        "avui.data.ProviderManager._publish_sample",
                    )
                if (
                    len(pending_value) <= DEFAULT_RECORD_CAPACITY
                    and sample_size <= DEFAULT_RECORD_CAPACITY - len(pending_value)
                ):
                    entry.pending = _append_concat(entry.pending, sample)
                    entry.append_concat_sealed = (
                        len(entry.pending.value) >= DEFAULT_RECORD_CAPACITY
                    )
                    use_pending = True
                else:
                    entry.append_concat_sealed = True
                    ordered_sequence = self._enqueue_ordered_sample(entry, sample)
            else:
                ordered_sequence = self._enqueue_ordered_sample(entry, sample)

            if use_pending:

                def deliver_batch(provider_id: str = provider.id) -> None:
                    if self._alive:
                        self._deliver_pending_sample(provider_id, recovered=False)

                message = Message(
                    Lane.PROVIDER,
                    deliver_batch,
                    coalesce_key=f"provider-batch:{provider.id}",
                )
                posted = self.queue.post(message)
                if posted is PostResult.REJECTED:
                    self._bump("sample_queue_rejected")
        else:
            ordered_sequence = self._enqueue_ordered_sample(entry, sample)
        if ordered_sequence is not None:
            self._post_ordered_fanout(provider.id, ordered_sequence)
        self._arm_fanout_recovery(provider.id)


__all__ = [
    "PROVIDER_FANOUT_RECOVERY_MS",
    "PROVIDER_ORDERED_FANOUT_BATCH",
    "PROVIDER_ORDERED_FANOUT_CAPACITY",
    "PROVIDER_STATE_FANOUT_CAPACITY",
    "ProviderManager",
    "ProviderManagerCounters",
    "SampleDisposition",
    "SampleSubscriber",
    "StateObserver",
    "StateSubscriber",
]
