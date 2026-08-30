"""Application-owned provider registration, scopes, and lane-2 fan-out."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field, replace
import random
from typing import Any
from urllib.parse import quote

from avui.runtime import (
    Application,
    Event,
    EventEmitter,
    Lane,
    Message,
    PostResult,
    RuntimeQueue,
    Scheduler,
    Scope,
    ScopeKind,
)

from .buffers import DEFAULT_RECORD_CAPACITY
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


SampleSubscriber = Callable[[Sample], None]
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


@dataclass(frozen=True, slots=True)
class ProviderManagerCounters:
    sample_queue_rejected: int = 0
    state_queue_rejected: int = 0
    sample_recovered: int = 0
    state_recovered: int = 0
    ordered_dropped: int = 0
    state_dropped: int = 0

    def to_json(self) -> dict[str, int]:
        return {
            "sample_queue_rejected": self.sample_queue_rejected,
            "state_queue_rejected": self.state_queue_rejected,
            "sample_recovered": self.sample_recovered,
            "state_recovered": self.state_recovered,
            "ordered_dropped": self.ordered_dropped,
            "state_dropped": self.state_dropped,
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
        raise TypeError("append-concat requires record-batch arrays")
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
class _Entry:
    provider: Provider
    scope: Scope
    pending: Sample | None = None
    append_concat_sealed: bool = False
    ordered_samples: deque[Sample] = field(default_factory=deque)
    ordered_posted: bool = False
    pending_states: deque[Event] = field(default_factory=deque)
    state_posted: bool = False
    fanout_timer: int | None = None
    sample_subscribers: list[tuple[int, SampleSubscriber]] = field(default_factory=list)
    state_subscribers: list[tuple[int, StateSubscriber]] = field(default_factory=list)


class ProviderManager:
    """Run each provider once and fan immutable envelopes to all consumers."""

    def __init__(
        self,
        application: Application,
        *,
        wall_now: Callable[[], int] | None = None,
    ) -> None:
        if not isinstance(application, Application):
            raise TypeError("provider manager requires an Application")
        if wall_now is not None and not callable(wall_now):
            raise TypeError("provider manager wall clock must be callable or None")
        self._application = application
        self._emitter = EventEmitter(
            application.next_sequence,
            application.clock,
            "runtime:provider-manager",
        )
        self._wall_now = wall_now
        self._entries: dict[str, _Entry] = {}
        self._next_subscription = 0
        self._state_observer: StateObserver | None = None
        self._jitter = random.Random(0xA701)
        self._shutdown = False
        self._alive = True
        self._counters = ProviderManagerCounters()

    @property
    def application(self) -> Application:
        return self._application

    @property
    def scheduler(self) -> Scheduler:
        return self._application.scheduler

    @property
    def queue(self) -> RuntimeQueue:
        return self._application.queue

    @property
    def size(self) -> int:
        return len(self._entries)

    @property
    def counters(self) -> ProviderManagerCounters:
        return self._counters

    def _bump(self, name: str, amount: int = 1) -> None:
        self._counters = replace(
            self._counters,
            **{name: getattr(self._counters, name) + amount},
        )

    @property
    def provider_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._entries))

    def add(self, provider: Provider) -> None:
        if not isinstance(provider, Provider):
            raise TypeError("provider manager add requires a Provider")
        if self._shutdown:
            raise ProviderError("-", "register after manager shutdown", provider.id)
        if self._application.root_scope.torn_down:
            raise ProviderError(
                "-", "register after application scope teardown", provider.id
            )
        if provider.state is not ProviderState.CREATED:
            raise ProviderError(
                provider.state, "register non-created provider", provider.id
            )
        if provider.id in self._entries:
            raise ProviderError(
                ProviderState.CREATED, "register duplicate id", provider.id
            )
        try:
            application_segment = quote(
                self._application.app_id, safe="-._~", errors="strict"
            )
            provider_segment = quote(provider.id, safe="-._~", errors="strict")
        except UnicodeEncodeError as error:
            raise ProviderError(
                ProviderState.CREATED,
                "register id that is not valid Unicode",
                provider.id,
            ) from error
        address = f"avui://app/{application_segment}/provider/{provider_segment}"
        if not valid_provider_address(address):
            raise ProviderError(
                ProviderState.CREATED,
                "register id that cannot form an address",
                provider.id,
            )
        provider._set_address(address)
        scope = self._application.root_scope.create_child(
            ScopeKind.PROVIDER, f"provider:{provider.id}"
        )
        self._entries[provider.id] = _Entry(provider, scope)

    def lookup(self, provider_id: str) -> Provider | None:
        if not isinstance(provider_id, str):
            raise TypeError("provider lookup id must be a string")
        entry = self._entries.get(provider_id)
        return None if entry is None else entry.provider

    def _entry(self, provider_id: str) -> _Entry:
        entry = self._entries.get(provider_id)
        if entry is None:
            raise ProviderError("-", "access unknown provider", provider_id)
        return entry

    def address_of(self, provider_id: str) -> str:
        return self._entry(provider_id).provider.address

    def _context(self, entry: _Entry) -> ProviderContext:
        return ProviderContext(
            scheduler=self._application.scheduler,
            queue=self._application.queue,
            scope=entry.scope,
            uniform=self._jitter.random,
            wall_now=self._wall_now,
            on_state_change=self._publish_state_change,
            on_deliver=self._publish_sample,
        )

    def start(self, provider_id: str) -> None:
        if self._shutdown:
            raise ProviderError("-", "start after manager shutdown", provider_id)
        if self._application.root_scope.torn_down:
            raise ProviderError(
                "-", "start after application scope teardown", provider_id
            )
        entry = self._entry(provider_id)
        provider = entry.provider
        if provider.state is ProviderState.STOPPED:
            entry.scope = self._application.root_scope.create_child(
                ScopeKind.PROVIDER, f"provider:{provider.id}"
            )
        provider.start(self._context(entry))

    def stop(
        self,
        provider_id: str,
        reason: str = ProviderReason.STOP_REQUEST,
    ) -> None:
        entry = self._entry(provider_id)
        entry.provider.stop(reason)
        if entry.pending is not None:
            entry.provider._note_dropped_post()
        for _sample in entry.ordered_samples:
            entry.provider._note_dropped_post()
        entry.pending = None
        entry.append_concat_sealed = False
        entry.ordered_samples.clear()
        entry.ordered_posted = False
        self._maybe_cancel_fanout_recovery(entry)
        if not entry.scope.torn_down:
            entry.scope.teardown()

    def request_refresh(self, provider_id: str) -> ProviderRefreshResult:
        if self._shutdown or self._application.root_scope.torn_down:
            return ProviderRefreshResult.failed(
                "provider manager or application scope is shut down"
            )
        entry = self._entry(provider_id)
        provider = entry.provider
        if not provider.supports_manual_refresh():
            return ProviderRefreshResult.failed(
                f"provider {provider.id!r} is not manually refreshable"
            )
        if provider.state in {ProviderState.CREATED, ProviderState.STOPPED}:
            self.start(provider_id)
        return provider.request_refresh()

    def start_all(self) -> None:
        for provider_id in self.provider_ids:
            self.start(provider_id)

    def stop_all(self) -> None:
        for provider_id in self.provider_ids:
            self.stop(provider_id)

    def shutdown(self) -> None:
        if self._shutdown:
            return
        self._shutdown = True
        self.stop_all()

    def close(self) -> None:
        self.shutdown()
        self._alive = False
        self._state_observer = None
        for entry in self._entries.values():
            if entry.fanout_timer is not None:
                self.scheduler.cancel(entry.fanout_timer)
                entry.fanout_timer = None
            entry.pending = None
            entry.append_concat_sealed = False
            entry.ordered_samples.clear()
            entry.ordered_posted = False
            entry.pending_states.clear()
            entry.state_posted = False
            entry.sample_subscribers.clear()
            entry.state_subscribers.clear()

    def _next_subscription_id(self) -> int:
        self._next_subscription += 1
        return self._next_subscription

    def subscribe(self, provider_id: str, callback: SampleSubscriber) -> int:
        if not callable(callback):
            raise TypeError("provider sample subscriber must be callable")
        entry = self._entry(provider_id)
        identifier = self._next_subscription_id()
        entry.sample_subscribers.append((identifier, callback))
        return identifier

    def subscribe_state(self, provider_id: str, callback: StateSubscriber) -> int:
        if not callable(callback):
            raise TypeError("provider state subscriber must be callable")
        entry = self._entry(provider_id)
        identifier = self._next_subscription_id()
        entry.state_subscribers.append((identifier, callback))
        return identifier

    def unsubscribe(self, identifier: int) -> bool:
        if type(identifier) is not int or identifier <= 0:
            return False
        for entry in self._entries.values():
            for subscribers in (
                entry.sample_subscribers,
                entry.state_subscribers,
            ):
                for index, (candidate, _callback) in enumerate(subscribers):
                    if candidate == identifier:
                        del subscribers[index]
                        return True
        return False

    def set_state_observer(self, observer: StateObserver | None) -> None:
        if observer is not None and not callable(observer):
            raise TypeError("provider state observer must be callable or None")
        self._state_observer = observer

    def _publish_state_change(
        self, provider: Provider, change: ProviderStateChange
    ) -> None:
        payload = {
            "provider": provider.address,
            "provider_id": provider.id,
            "from": change.from_state.json_spelling,
            "to": change.to_state.json_spelling,
            "reason": change.reason,
            "error": change.error_digest or None,
            "restarts": change.restart_count,
        }
        event = self._emitter.emit("provider.state.changed", payload, provider.address)
        if self._state_observer is not None:
            self._state_observer(event)
        entry = self._entry(provider.id)
        if not entry.state_subscribers:
            return
        if len(entry.pending_states) == PROVIDER_STATE_FANOUT_CAPACITY:
            entry.pending_states.popleft()
            provider._note_dropped_post()
            self._bump("state_dropped")
        entry.pending_states.append(event)
        self._post_state_fanout(provider.id)
        self._arm_fanout_recovery(provider.id)

    def _post_state_fanout(self, provider_id: str) -> None:
        entry = self._entry(provider_id)
        if entry.state_posted or not entry.pending_states:
            return
        entry.state_posted = True

        def deliver_state(selected_id: str = provider_id) -> None:
            if self._alive:
                self._deliver_state_fanout(selected_id, recovered=False)

        posted = self.queue.post(
            Message(
                Lane.PROVIDER,
                deliver_state,
                coalesce_key=f"provider-state:{provider_id}",
            )
        )
        if posted is PostResult.REJECTED:
            entry.state_posted = False
            self._bump("state_queue_rejected")

    def _deliver_state_fanout(self, provider_id: str, *, recovered: bool) -> None:
        entry = self._entries.get(provider_id)
        if entry is None:
            return
        entry.state_posted = False
        events = tuple(entry.pending_states)
        entry.pending_states.clear()
        if recovered and events:
            self._bump("state_recovered")
        for event in events:
            for _identifier, callback in tuple(entry.state_subscribers):
                callback(event)
        if entry.pending_states:
            self._post_state_fanout(provider_id)
            self._arm_fanout_recovery(provider_id)
        self._maybe_cancel_fanout_recovery(entry)

    def _enqueue_ordered_sample(self, entry: _Entry, sample: Sample) -> None:
        if len(entry.ordered_samples) == PROVIDER_ORDERED_FANOUT_CAPACITY:
            entry.ordered_samples.popleft()
            entry.provider._note_dropped_post()
            self._bump("ordered_dropped")
        entry.ordered_samples.append(sample)

    def _post_ordered_fanout(self, provider_id: str) -> None:
        entry = self._entry(provider_id)
        if (
            entry.pending is not None
            or entry.ordered_posted
            or not entry.ordered_samples
        ):
            return
        entry.ordered_posted = True

        def deliver_ordered(selected_id: str = provider_id) -> None:
            if self._alive:
                self._deliver_ordered_fanout(selected_id, recovered=False)

        posted = self.queue.post(
            Message(
                Lane.PROVIDER,
                deliver_ordered,
                coalesce_key=f"provider-ordered:{provider_id}",
            )
        )
        if posted is PostResult.REJECTED:
            entry.ordered_posted = False
            self._bump("sample_queue_rejected")

    def _deliver_ordered_fanout(self, provider_id: str, *, recovered: bool) -> None:
        entry = self._entries.get(provider_id)
        if entry is None:
            return
        entry.ordered_posted = False
        if entry.pending is not None:
            self._maybe_cancel_fanout_recovery(entry)
            return
        samples = tuple(
            entry.ordered_samples.popleft()
            for _index in range(
                min(PROVIDER_ORDERED_FANOUT_BATCH, len(entry.ordered_samples))
            )
        )
        if recovered and samples:
            self._bump("sample_recovered")
        for sample in samples:
            if entry.provider.state in {
                ProviderState.STOPPING,
                ProviderState.STOPPED,
            }:
                entry.provider._note_dropped_post()
                continue
            entry.provider._note_sample_posted()
            for _identifier, callback in tuple(entry.sample_subscribers):
                callback(sample)
        if entry.ordered_samples:
            self._post_ordered_fanout(provider_id)
            self._arm_fanout_recovery(provider_id)
        self._maybe_cancel_fanout_recovery(entry)

    def _deliver_pending_sample(self, provider_id: str, *, recovered: bool) -> None:
        entry = self._entries.get(provider_id)
        if entry is None or entry.pending is None:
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
            for _identifier, callback in tuple(entry.sample_subscribers):
                callback(sample)
        self._post_ordered_fanout(provider_id)
        if entry.ordered_samples:
            self._arm_fanout_recovery(provider_id)
        self._maybe_cancel_fanout_recovery(entry)

    def _arm_fanout_recovery(self, provider_id: str) -> None:
        entry = self._entry(provider_id)
        if entry.fanout_timer is not None or not (
            entry.pending is not None or entry.ordered_samples or entry.pending_states
        ):
            return

        def recover(selected_id: str = provider_id) -> None:
            if self._alive:
                self._recover_fanout(selected_id)

        entry.fanout_timer = self.scheduler.call_later(
            PROVIDER_FANOUT_RECOVERY_MS, recover
        )

    def _maybe_cancel_fanout_recovery(self, entry: _Entry) -> None:
        if entry.fanout_timer is None or (
            entry.pending is not None or entry.ordered_samples or entry.pending_states
        ):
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
        if entry.pending is not None:
            self._deliver_pending_sample(provider_id, recovered=True)
        if entry.ordered_samples and entry.pending is None:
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
        entry = self._entry(provider.id)
        if provider.state in {ProviderState.STOPPING, ProviderState.STOPPED}:
            provider._note_dropped_post()
            return
        wall_timestamp: int | None = None
        if self._wall_now is not None:
            try:
                candidate = self._wall_now()
                if type(candidate) is int and 0 <= candidate <= 2**63 - 1:
                    wall_timestamp = candidate
            except Exception:
                # Optional display/logging time must never destabilize the
                # monotonic acquisition path or leak arbitrary diagnostics.
                wall_timestamp = None
        sample = Sample(
            value=result.value,
            timestamp_ms=self._application.clock.now_ms,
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
                self._enqueue_ordered_sample(entry, sample)
            elif entry.pending is None:
                entry.pending = sample
                entry.append_concat_sealed = sample_size >= DEFAULT_RECORD_CAPACITY
                use_pending = True
            elif not entry.append_concat_sealed:
                pending_value = entry.pending.value
                if type(pending_value) is not list:
                    raise TypeError("append-concat pending value is not an array")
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
                    self._enqueue_ordered_sample(entry, sample)
            else:
                self._enqueue_ordered_sample(entry, sample)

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
            self._enqueue_ordered_sample(entry, sample)
        self._post_ordered_fanout(provider.id)
        self._arm_fanout_recovery(provider.id)


__all__ = [
    "PROVIDER_FANOUT_RECOVERY_MS",
    "PROVIDER_ORDERED_FANOUT_BATCH",
    "PROVIDER_ORDERED_FANOUT_CAPACITY",
    "PROVIDER_STATE_FANOUT_CAPACITY",
    "ProviderManager",
    "ProviderManagerCounters",
    "SampleSubscriber",
    "StateObserver",
    "StateSubscriber",
]
