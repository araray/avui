"""Bounded five-lane runtime queue (AVUI-RUN-033/034/039)."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import IntEnum
from threading import Lock


class Lane(IntEnum):
    LIFECYCLE = 0
    INPUT = 1
    PROVIDER = 2
    TIMER = 3
    INTERNAL = 4


LANE_COUNT = 5
DRAIN_CYCLE_BUDGET = 256

_LANE_CAPACITIES = {
    Lane.LIFECYCLE: 63,
    Lane.INPUT: 256,
    Lane.PROVIDER: 1024,
    Lane.TIMER: 512,
    Lane.INTERNAL: 512,
}

_LANE_BATCH_CAPS = {
    Lane.LIFECYCLE: 64,
    Lane.INPUT: 64,
    Lane.PROVIDER: 128,
    Lane.TIMER: 32,
    Lane.INTERNAL: 64,
}


def lane_capacity(lane: Lane) -> int:
    if not isinstance(lane, Lane):
        raise TypeError("lane capacity requires a Lane")
    try:
        return _LANE_CAPACITIES[lane]
    except KeyError as error:
        raise ValueError("unknown runtime queue lane") from error


def lane_batch_cap(lane: Lane) -> int:
    if not isinstance(lane, Lane):
        raise TypeError("lane batch cap requires a Lane")
    try:
        return _LANE_BATCH_CAPS[lane]
    except KeyError as error:
        raise ValueError("unknown runtime queue lane") from error


@dataclass(slots=True)
class Message:
    lane: Lane
    callback: Callable[[], None] | None = None
    coalesce_key: str = ""
    emergency: bool = False
    sequence: int = 0
    replace_on_coalesce: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.lane, Lane):
            raise TypeError("message lane must be a Lane")
        if self.callback is not None and not callable(self.callback):
            raise TypeError("message callback must be callable or None")
        if not isinstance(self.coalesce_key, str):
            raise TypeError("message coalesce_key must be a string")
        if type(self.emergency) is not bool:
            raise TypeError("message emergency flag must be a boolean")
        if type(self.sequence) is not int or self.sequence < 0:
            raise ValueError("message sequence must be non-negative")
        if type(self.replace_on_coalesce) is not bool:
            raise TypeError("replace_on_coalesce must be a boolean")


@dataclass(frozen=True, slots=True)
class QueueCounters:
    accepted: int = 0
    coalesced: int = 0
    dropped: int = 0
    missed: int = 0
    overflow_collapsed: int = 0


@dataclass(frozen=True, slots=True)
class QueueOverflowDiagnostic:
    lane: Lane
    collapsed_intent: str
    collapsed_count: int


class PostResult(IntEnum):
    ACCEPTED = 0
    COALESCED = 1
    OVERFLOW_COLLAPSED = 2
    REJECTED = 3


class RuntimeQueue:
    """Thread-safe posting with UI-context draining and bounded admission."""

    def __init__(self, sequencer: Callable[[], int] | None = None) -> None:
        if sequencer is not None and not callable(sequencer):
            raise TypeError("queue sequencer must be callable")
        self._lanes = tuple(deque[Message]() for _ in range(LANE_COUNT))
        self._counters = [QueueCounters() for _ in range(LANE_COUNT)]
        self._internal_sequence = 0
        self._sequencer = sequencer or self._next_sequence
        self._shutdown_admission = False
        self._runtime_suspended = False
        self._waker: Callable[[], None] | None = None
        self._writer_guard: Callable[[str], None] | None = None
        self._pending_overflow_diagnostics: dict[str, int] = {}
        self._overflow_observers: dict[
            int, Callable[[QueueOverflowDiagnostic], None]
        ] = {}
        self._next_overflow_observer_id = 0
        self._lock = Lock()

    def _next_sequence(self) -> int:
        self._internal_sequence += 1
        return self._internal_sequence

    def set_waker(self, waker: Callable[[], None] | None) -> None:
        if waker is not None and not callable(waker):
            raise TypeError("queue waker must be callable or None")
        with self._lock:
            self._waker = waker

    def set_writer_guard(self, guard: Callable[[str], None] | None) -> None:
        if guard is not None and not callable(guard):
            raise TypeError("queue writer guard must be callable or None")
        with self._lock:
            self._writer_guard = guard

    def _wake(self, waker: Callable[[], None] | None) -> None:
        if waker is None:
            return
        try:
            waker()
        except RuntimeError:
            # A closing event loop can race a final worker post. Admission and
            # accounting remain valid; shutdown will drain or discard it.
            pass

    def post(self, message: Message) -> PostResult:
        if not isinstance(message, Message):
            raise TypeError("RuntimeQueue.post requires a Message")
        waker: Callable[[], None] | None = None
        with self._lock:
            result = self._post_locked(message)
            if result is not PostResult.REJECTED:
                waker = self._waker
        self._wake(waker)
        return result

    def _post_locked(self, message: Message) -> PostResult:
        lane = self._lanes[int(message.lane)]
        counters = self._counters[int(message.lane)]

        if self._shutdown_admission and message.lane is not Lane.LIFECYCLE:
            return PostResult.REJECTED

        if message.coalesce_key:
            for pending in lane:
                if pending.coalesce_key != message.coalesce_key:
                    continue
                if message.replace_on_coalesce:
                    pending.callback = message.callback
                    pending.replace_on_coalesce = True
                self._counters[int(message.lane)] = replace(
                    counters, coalesced=counters.coalesced + 1
                )
                return PostResult.COALESCED

        capacity = lane_capacity(message.lane)
        if len(lane) >= capacity:
            if message.lane is Lane.LIFECYCLE:
                if not (message.emergency and len(lane) < capacity + 1):
                    self._counters[int(message.lane)] = replace(
                        counters,
                        overflow_collapsed=counters.overflow_collapsed + 1,
                    )
                    self._note_lifecycle_overflow_locked(message.coalesce_key)
                    return PostResult.OVERFLOW_COLLAPSED
            elif message.lane in {Lane.INPUT, Lane.PROVIDER}:
                if not message.coalesce_key:
                    return PostResult.REJECTED
                lane.popleft()
                counters = replace(counters, dropped=counters.dropped + 1)
                self._counters[int(message.lane)] = counters
            else:
                return PostResult.REJECTED

        sequence = self._sequencer()
        if type(sequence) is not int or sequence < 0:
            raise ValueError("queue sequencer must return a non-negative integer")
        message.sequence = sequence
        lane.append(message)
        self._counters[int(message.lane)] = replace(
            counters, accepted=counters.accepted + 1
        )
        return PostResult.ACCEPTED

    def _note_lifecycle_overflow_locked(self, intent: str) -> None:
        selected = intent or "unspecified"
        if selected in self._pending_overflow_diagnostics:
            self._pending_overflow_diagnostics[selected] += 1
            return
        if len(self._pending_overflow_diagnostics) < 64:
            self._pending_overflow_diagnostics[selected] = 1
            return
        aggregate = "additional-lifecycle-intents"
        if aggregate not in self._pending_overflow_diagnostics:
            last = next(reversed(self._pending_overflow_diagnostics))
            count = self._pending_overflow_diagnostics.pop(last)
            self._pending_overflow_diagnostics[aggregate] = count
        self._pending_overflow_diagnostics[aggregate] += 1

    def add_overflow_observer(
        self, observer: Callable[[QueueOverflowDiagnostic], None]
    ) -> int:
        if not callable(observer):
            raise TypeError("overflow observer must be callable")
        with self._lock:
            self._next_overflow_observer_id += 1
            identifier = self._next_overflow_observer_id
            self._overflow_observers[identifier] = observer
            return identifier

    def remove_overflow_observer(self, identifier: int) -> bool:
        if type(identifier) is not int or identifier <= 0:
            return False
        with self._lock:
            return self._overflow_observers.pop(identifier, None) is not None

    def _deliver_overflow_diagnostics(self) -> None:
        with self._lock:
            if not self._pending_overflow_diagnostics or not self._overflow_observers:
                return
            diagnostics = tuple(
                QueueOverflowDiagnostic(Lane.LIFECYCLE, intent, count)
                for intent, count in self._pending_overflow_diagnostics.items()
            )
            self._pending_overflow_diagnostics.clear()
            observers = tuple(self._overflow_observers.values())
        for diagnostic in diagnostics:
            for observer in observers:
                observer(diagnostic)

    def _pop(self, lane: Lane) -> Message | None:
        with self._lock:
            queue = self._lanes[int(lane)]
            return queue.popleft() if queue else None

    def drain(self, budget: int = DRAIN_CYCLE_BUDGET) -> int:
        if type(budget) is not int or budget < 0:
            raise ValueError("drain budget must be non-negative")
        with self._lock:
            writer_guard = self._writer_guard
        if writer_guard is not None:
            writer_guard("drain runtime queue")
        executed = 0

        if budget:
            self._deliver_overflow_diagnostics()

        while executed < budget:
            message = self._pop(Lane.LIFECYCLE)
            if message is None:
                break
            if message.callback is not None:
                message.callback()
            executed += 1

        if self.shutdown_admission or self.runtime_suspended:
            return executed

        for lane in (Lane.INPUT, Lane.PROVIDER, Lane.TIMER, Lane.INTERNAL):
            lane_done = 0
            while lane_done < lane_batch_cap(lane) and executed < budget:
                # Input-lane latency interleave (AVUI-RUN-039): before each
                # non-input message, dispatch one pending input message when
                # present. Under sustained provider floods this bounds an
                # input probe's wait to a single provider callback instead
                # of a full drain cycle, keeping dispatch p95 responsive
                # without changing lane priorities or admission rules.
                if lane is not Lane.INPUT and executed < budget:
                    quick = self._pop(Lane.INPUT)
                    if quick is not None:
                        if quick.callback is not None:
                            quick.callback()
                        executed += 1
                message = self._pop(lane)
                if message is None:
                    break
                if message.callback is not None:
                    message.callback()
                lane_done += 1
                executed += 1
        return executed

    def set_shutdown_admission(self, engaged: bool) -> None:
        if type(engaged) is not bool:
            raise TypeError("shutdown admission flag must be a boolean")
        with self._lock:
            self._shutdown_admission = engaged

    @property
    def shutdown_admission(self) -> bool:
        with self._lock:
            return self._shutdown_admission

    def set_runtime_suspended(self, suspended: bool) -> None:
        if type(suspended) is not bool:
            raise TypeError("runtime suspended flag must be a boolean")
        with self._lock:
            self._runtime_suspended = suspended

    @property
    def runtime_suspended(self) -> bool:
        with self._lock:
            return self._runtime_suspended

    def counters(self, lane: Lane) -> QueueCounters:
        if not isinstance(lane, Lane):
            raise TypeError("queue counters require a Lane")
        with self._lock:
            return self._counters[int(lane)]

    def depth(self, lane: Lane) -> int:
        if not isinstance(lane, Lane):
            raise TypeError("queue depth requires a Lane")
        with self._lock:
            return len(self._lanes[int(lane)])

    @property
    def total_depth(self) -> int:
        with self._lock:
            return sum(len(lane) for lane in self._lanes)

    def discard_non_lifecycle(self) -> int:
        with self._lock:
            discarded = sum(len(self._lanes[index]) for index in range(1, LANE_COUNT))
            for index in range(1, LANE_COUNT):
                self._lanes[index].clear()
            return discarded

    def note_missed_ticks(self, count: int) -> None:
        if type(count) is not int or count < 0:
            raise ValueError("missed tick count must be non-negative")
        with self._lock:
            counters = self._counters[int(Lane.TIMER)]
            self._counters[int(Lane.TIMER)] = replace(
                counters, missed=counters.missed + count
            )
