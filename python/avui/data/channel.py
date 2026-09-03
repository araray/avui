"""Bounded typed-channel provider (AVUI-DAT-010/025, AVUI-EVT-013)."""

from __future__ import annotations

from dataclasses import dataclass, replace
import json
from threading import RLock
from typing import Any, cast

from avui.errors import ArgumentError
from avui.events import ChannelHub
from avui.runtime import Event, Lane, Message, PostResult
from avui.tags import TaggableNode, TypeRegistry

from .buffers import BufferedRecord, EvictionPolicy, RecordBuffer
from .provider import (
    CoalesceMode,
    PollResult,
    Provider,
    ProviderConfig,
    ProviderMode,
    ProviderState,
)


CHANNEL_BUFFER_CAPACITY = 1024
CHANNEL_DRAIN_RECORDS = 128
CHANNEL_FLUSH_RECOVERY_MS = 50


@dataclass(frozen=True, slots=True)
class ChannelProviderCounters:
    received: int = 0
    source_dropped: int = 0
    queue_rejected: int = 0
    flush_recovered: int = 0


@dataclass(frozen=True, slots=True)
class ChannelBufferSnapshot:
    capacity: int
    policy: EvictionPolicy
    records: tuple[BufferedRecord, ...]
    dropped: int
    ingested: int

    @property
    def size(self) -> int:
        return len(self.records)


class ChannelProvider(Provider):
    """Normalize one selected channel event into each append-only sample."""

    def __init__(
        self,
        config: ProviderConfig,
        hub: ChannelHub,
        selector_text: str,
        types: TypeRegistry | None = None,
    ) -> None:
        if not isinstance(hub, ChannelHub):
            raise ArgumentError(
                "channel provider requires a ChannelHub",
                parameter="hub",
                source="avui.data.ChannelProvider",
                context={"actual_type": type(hub).__name__},
            )
        if not isinstance(selector_text, str) or not selector_text:
            raise ArgumentError(
                "channel selector must be a non-empty string",
                parameter="selector_text",
                source="avui.data.ChannelProvider",
            )
        if types is not None and not isinstance(types, TypeRegistry):
            raise ArgumentError(
                "channel provider types must be a TypeRegistry or None",
                parameter="types",
                source="avui.data.ChannelProvider",
                context={"actual_type": type(types).__name__},
            )
        super().__init__(
            replace(
                config,
                mode=ProviderMode.PUSH,
                default_merge="append",
                coalesce=CoalesceMode.NONE,
            )
        )
        self._hub = hub
        self._selector_text = selector_text
        self._types = types
        self._buffer = RecordBuffer(CHANNEL_BUFFER_CAPACITY)
        self._channel_counters = ChannelProviderCounters()
        self._accounted_drops = 0
        self._generation = 0
        self._flush_posted = False
        self._flush_watchdog = 0
        self._lock = RLock()

    @property
    def selector_text(self) -> str:
        return self._selector_text

    @property
    def buffer(self) -> ChannelBufferSnapshot:
        with self._lock:
            return ChannelBufferSnapshot(
                self._buffer.capacity,
                self._buffer.policy,
                self._buffer.records,
                self._buffer.dropped,
                self._buffer.ingested,
            )

    @property
    def channel_counters(self) -> ChannelProviderCounters:
        with self._lock:
            return self._channel_counters

    def on_start(self) -> None:
        with self._lock:
            self._generation += 1
            generation = self._generation
            self._buffer.clear()
            self._flush_posted = False
            self._accounted_drops = self._buffer.dropped

        result = self._hub.subscribe(
            self.provider_scope,
            self._selector_text,
            self._types,
            lambda event, origin: self._accept_event(generation, event, origin),
        )
        if not result.ok:
            why = "; ".join(item.message for item in result.diagnostics)
            self.start_failed(f"channel selector rejected: {why}")
            return
        self._flush_watchdog = self.provider_scheduler.call_every(
            CHANNEL_FLUSH_RECOVERY_MS,
            lambda: self._recover_flush(generation),
            self.provider_scope,
        )

    def on_stop(self) -> None:
        if self._flush_watchdog:
            self.provider_scheduler.cancel(self._flush_watchdog)
            self._flush_watchdog = 0
        with self._lock:
            self._generation += 1
            self._buffer.clear()
            self._flush_posted = False

    def _accept_event(
        self,
        generation: int,
        event: Event,
        _origin: TaggableNode | None,
    ) -> None:
        record = {
            "type": event.type,
            "payload": json.loads(json.dumps(event.payload, allow_nan=False)),
            "seq": event.seq,
            "ts_ms": event.ts_ms,
            "source": event.source,
        }
        with self._lock:
            if generation != self._generation or self._context is None:
                return
            self._buffer.ingest(record)
            self._channel_counters = replace(
                self._channel_counters,
                received=self._channel_counters.received + 1,
                source_dropped=self._buffer.dropped,
            )
        self._post_flush(generation)

    def _post_flush(self, generation: int) -> None:
        with self._lock:
            context = self._context
            if (
                generation != self._generation
                or context is None
                or self._flush_posted
                or self._buffer.empty
            ):
                return
            self._flush_posted = True
        posted = context.queue.post(
            Message(
                Lane.PROVIDER,
                lambda: self._drain_records(generation),
                coalesce_key=f"channel-flush:{self.id}:{generation}",
                replace_on_coalesce=True,
            )
        )
        if posted is PostResult.REJECTED:
            with self._lock:
                if generation == self._generation:
                    self._flush_posted = False
                    self._channel_counters = replace(
                        self._channel_counters,
                        queue_rejected=self._channel_counters.queue_rejected + 1,
                    )

    def _recover_flush(self, generation: int) -> None:
        with self._lock:
            if generation != self._generation or self._buffer.empty:
                return
            self._channel_counters = replace(
                self._channel_counters,
                flush_recovered=self._channel_counters.flush_recovered + 1,
            )
        self._drain_records(generation)

    def _drain_records(self, generation: int) -> None:
        with self._lock:
            if generation != self._generation:
                return
            selected = self._buffer.records[:CHANNEL_DRAIN_RECORDS]
            self._buffer.consume_oldest(len(selected))
            self._flush_posted = False
            dropped = self._buffer.dropped - self._accounted_drops
            self._accounted_drops = self._buffer.dropped
            has_more = not self._buffer.empty
        if dropped:
            self._increment_counter("dropped", dropped)
        if self.state in {ProviderState.STOPPING, ProviderState.STOPPED}:
            return
        for buffered in selected:
            record = cast(dict[str, Any], buffered.record)
            self._deliver(
                PollResult(
                    value=record,
                    replace=False,
                    metadata={"channel_seq": record["seq"]},
                )
            )
        if has_more:
            self._post_flush(generation)


__all__ = [
    "ChannelBufferSnapshot",
    "ChannelProvider",
    "ChannelProviderCounters",
    "CHANNEL_FLUSH_RECOVERY_MS",
]
