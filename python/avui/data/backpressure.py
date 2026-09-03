"""Per-binding bounded delivery queues (AVUI-DAT-027/028)."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace
from enum import Enum

from avui.errors import ArgumentError

from .sample import Sample


DEFAULT_BINDING_QUEUE_DEPTH = 64


class BindingOverflow(str, Enum):
    COALESCE_LATEST = "coalesce-latest"
    DROP_OLDEST = "drop-oldest"
    PAUSE_UPSTREAM = "pause-upstream"


class UpdateMode(str, Enum):
    LATEST_VALUE = "latest-value"
    EVERY_SAMPLE = "every-sample"
    SAMPLE_EVERY_N = "sample-every-N"
    WINDOW = "window"


class BindingPush(str, Enum):
    QUEUED = "queued"
    COALESCED = "coalesced"
    DROPPED_OLDEST = "dropped-oldest"
    SKIPPED_SAMPLE = "skipped-sample"
    PAUSE_REQUESTED = "pause-requested"


@dataclass(frozen=True, slots=True)
class BindingQueueConfig:
    depth: int = DEFAULT_BINDING_QUEUE_DEPTH
    overflow: BindingOverflow = BindingOverflow.COALESCE_LATEST
    mode: UpdateMode = UpdateMode.LATEST_VALUE
    sample_n: int = 1

    def __post_init__(self) -> None:
        source = "avui.data.BindingQueueConfig"
        for name in ("depth", "sample_n"):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ArgumentError(
                    f"binding queue {name} must be positive",
                    parameter=name,
                    source=source,
                    context={"value": value if type(value) is int else None},
                )
        if not isinstance(self.overflow, BindingOverflow):
            raise ArgumentError(
                "binding queue overflow policy must be typed",
                parameter="overflow",
                source=source,
                context={"actual_type": type(self.overflow).__name__},
            )
        if not isinstance(self.mode, UpdateMode):
            raise ArgumentError(
                "binding queue update mode must be typed",
                parameter="mode",
                source=source,
                context={"actual_type": type(self.mode).__name__},
            )


@dataclass(frozen=True, slots=True)
class BindingQueueCounters:
    pushed: int = 0
    coalesced: int = 0
    dropped_oldest: int = 0
    pause_requests: int = 0
    skipped_samples: int = 0
    delivered: int = 0


class BindingQueue:
    """One writer-owned bounded queue in front of a live binding target."""

    def __init__(self, config: BindingQueueConfig = BindingQueueConfig()) -> None:
        if not isinstance(config, BindingQueueConfig):
            raise ArgumentError(
                "binding queue requires a BindingQueueConfig",
                parameter="config",
                source="avui.data.BindingQueue",
                context={"actual_type": type(config).__name__},
            )
        self._config = config
        self._queue: deque[Sample] = deque()
        self._counters = BindingQueueCounters()
        self._sample_seen = 0

    @property
    def config(self) -> BindingQueueConfig:
        return self._config

    @property
    def counters(self) -> BindingQueueCounters:
        return self._counters

    @property
    def size(self) -> int:
        return len(self._queue)

    @property
    def empty(self) -> bool:
        return not self._queue

    def push(self, sample: Sample) -> BindingPush:
        if not isinstance(sample, Sample):
            raise ArgumentError(
                "binding queue push requires a Sample",
                parameter="sample",
                source="avui.data.BindingQueue.push",
                context={"actual_type": type(sample).__name__},
            )
        self._bump("pushed")
        if self._config.mode is UpdateMode.LATEST_VALUE:
            if self._queue:
                self._queue[-1] = sample
                self._bump("coalesced")
                return BindingPush.COALESCED
            self._queue.append(sample)
            return BindingPush.QUEUED
        if self._config.mode is UpdateMode.SAMPLE_EVERY_N:
            self._sample_seen += 1
            if self._sample_seen % self._config.sample_n:
                self._bump("skipped_samples")
                return BindingPush.SKIPPED_SAMPLE
        if len(self._queue) < self._config.depth:
            self._queue.append(sample)
            return BindingPush.QUEUED
        if self._config.overflow is BindingOverflow.COALESCE_LATEST:
            self._queue[-1] = sample
            self._bump("coalesced")
            return BindingPush.COALESCED
        if self._config.overflow is BindingOverflow.DROP_OLDEST:
            self._queue.popleft()
            self._queue.append(sample)
            self._bump("dropped_oldest")
            return BindingPush.DROPPED_OLDEST
        self._bump("pause_requests")
        return BindingPush.PAUSE_REQUESTED

    def pop(self) -> Sample | None:
        if not self._queue:
            return None
        first = self._queue.popleft()
        if self._config.mode is UpdateMode.WINDOW:
            values = [first.value]
            while self._queue:
                values.append(self._queue.popleft().value)
            first = Sample(
                value=values,
                timestamp_ms=first.timestamp_ms,
                wall_timestamp_ms=first.wall_timestamp_ms,
                sequence=first.sequence,
                source_id=first.source_id,
                quality=first.quality,
                metadata=first.metadata,
            )
        self._bump("delivered")
        return first

    def clear(self) -> int:
        """Release every retained sample without changing lifetime counters."""

        removed = len(self._queue)
        self._queue.clear()
        return removed

    def _bump(self, name: str) -> None:
        self._counters = replace(
            self._counters,
            **{name: getattr(self._counters, name) + 1},
        )


__all__ = [
    "DEFAULT_BINDING_QUEUE_DEPTH",
    "BindingOverflow",
    "BindingPush",
    "BindingQueue",
    "BindingQueueConfig",
    "BindingQueueCounters",
    "UpdateMode",
]
