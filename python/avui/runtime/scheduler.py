"""Monotonic bounded timer scheduling (AVUI-RUN-037/038)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
import heapq

from .clock import Clock
from .queue import Lane, Message, PostResult, RuntimeQueue
from .scope import Scope, ScopeKind

RESIZE_DEBOUNCE_MS = 120
NO_TIMER = -1


@dataclass(slots=True)
class _Timer:
    identifier: int
    deadline_ms: int
    callback: Callable[[], None]
    interval_ms: int
    scope: Scope
    cleanup_id: int = 0


class Scheduler:
    """Post due timers onto lane 3; callbacks always execute on queue drain."""

    def __init__(
        self,
        clock: Clock,
        queue: RuntimeQueue,
        default_scope: Scope | None = None,
    ) -> None:
        self._clock = clock
        self._queue = queue
        self._default_scope = default_scope or Scope(ScopeKind.APPLICATION, "scheduler")
        self._next_id = 0
        self._timers: dict[int, _Timer] = {}
        self._heap: list[tuple[int, int]] = []
        self._reduced_motion = False
        self._next_reduced_motion_observer_id = 1
        self._reduced_motion_observers: list[tuple[int, Callable[[bool], None]]] = []

    @property
    def now_ms(self) -> int:
        return self._clock.now_ms

    def _new_id(self) -> int:
        self._next_id += 1
        return self._next_id

    def call_later(
        self,
        delay_ms: int,
        callback: Callable[[], None],
        scope: Scope | None = None,
    ) -> int:
        if type(delay_ms) is not int or delay_ms < 0:
            raise ValueError("timer delay must be non-negative")
        return self.call_at(self.now_ms + delay_ms, callback, scope)

    def call_at(
        self,
        deadline_ms: int,
        callback: Callable[[], None],
        scope: Scope | None = None,
    ) -> int:
        if type(deadline_ms) is not int or deadline_ms < 0:
            raise ValueError("timer deadline must be non-negative")
        if not callable(callback):
            raise TypeError("timer callback must be callable")
        selected_scope = scope or self._default_scope
        if selected_scope.torn_down:
            raise RuntimeError("cannot schedule into a torn-down scope")
        identifier = self._new_id()
        timer = _Timer(identifier, deadline_ms, callback, 0, selected_scope)

        def cancel_from_scope(timer_id: int = identifier) -> None:
            self._cancel_from_scope(timer_id)

        timer.cleanup_id = selected_scope.on_cleanup(cancel_from_scope)
        self._timers[identifier] = timer
        heapq.heappush(self._heap, (deadline_ms, identifier))
        return identifier

    def call_every(
        self,
        interval_ms: int,
        callback: Callable[[], None],
        scope: Scope | None = None,
    ) -> int:
        if type(interval_ms) is not int or interval_ms <= 0:
            raise ValueError("timer interval must be positive")
        if not callable(callback):
            raise TypeError("timer callback must be callable")
        selected_scope = scope or self._default_scope
        if selected_scope.torn_down:
            raise RuntimeError("cannot schedule into a torn-down scope")
        identifier = self._new_id()
        deadline = self.now_ms + interval_ms
        timer = _Timer(
            identifier,
            deadline,
            callback,
            interval_ms,
            selected_scope,
        )

        def cancel_from_scope(timer_id: int = identifier) -> None:
            self._cancel_from_scope(timer_id)

        timer.cleanup_id = selected_scope.on_cleanup(cancel_from_scope)
        self._timers[identifier] = timer
        heapq.heappush(self._heap, (deadline, identifier))
        return identifier

    def _cancel_from_scope(self, identifier: int) -> None:
        self._timers.pop(identifier, None)

    def cancel(self, identifier: int) -> bool:
        if type(identifier) is not int or identifier <= 0:
            return False
        timer = self._timers.pop(identifier, None)
        if timer is None:
            return False
        timer.scope.remove_cleanup(timer.cleanup_id)
        return True

    def _peek_valid(self) -> _Timer | None:
        while self._heap:
            deadline, identifier = self._heap[0]
            timer = self._timers.get(identifier)
            if timer is None or timer.deadline_ms != deadline:
                heapq.heappop(self._heap)
                continue
            return timer
        return None

    def run_due(self) -> int:
        now = self.now_ms
        posted = 0
        while True:
            timer = self._peek_valid()
            if timer is None or timer.deadline_ms > now:
                break
            heapq.heappop(self._heap)

            def invoke(selected: _Timer = timer) -> None:
                if not selected.scope.cancel_requested:
                    selected.callback()

            result = self._queue.post(
                Message(
                    Lane.TIMER,
                    invoke,
                    coalesce_key=f"timer:{timer.identifier}",
                )
            )
            if result is PostResult.REJECTED:
                timer.deadline_ms = now
                heapq.heappush(self._heap, (timer.deadline_ms, timer.identifier))
                break
            posted += 1

            if timer.interval_ms > 0:
                late_ms = now - timer.deadline_ms
                if late_ms >= timer.interval_ms:
                    self._queue.note_missed_ticks(late_ms // timer.interval_ms)
                timer.deadline_ms = now + timer.interval_ms
                heapq.heappush(self._heap, (timer.deadline_ms, timer.identifier))
            else:
                self._timers.pop(timer.identifier, None)
                timer.scope.remove_cleanup(timer.cleanup_id)
        return posted

    @property
    def next_deadline_ms(self) -> int:
        timer = self._peek_valid()
        return NO_TIMER if timer is None else timer.deadline_ms

    @property
    def pending_count(self) -> int:
        return len(self._timers)

    @property
    def reduced_motion(self) -> bool:
        return self._reduced_motion

    def set_reduced_motion(self, enabled: bool) -> None:
        if type(enabled) is not bool:
            raise TypeError("reduced-motion flag must be a boolean")
        if enabled == self._reduced_motion:
            return
        self._reduced_motion = enabled
        for _identifier, observer in tuple(self._reduced_motion_observers):
            observer(enabled)

    def add_reduced_motion_observer(self, observer: Callable[[bool], None]) -> int:
        if not callable(observer):
            raise TypeError("reduced-motion observer must be callable")
        identifier = self._next_reduced_motion_observer_id
        self._next_reduced_motion_observer_id += 1
        self._reduced_motion_observers.append((identifier, observer))
        return identifier

    def remove_reduced_motion_observer(self, identifier: int) -> bool:
        if type(identifier) is not int:
            raise TypeError("reduced-motion observer id must be an integer")
        for index, (candidate, _observer) in enumerate(
            self._reduced_motion_observers
        ):
            if candidate == identifier:
                del self._reduced_motion_observers[index]
                return True
        return False


class EdgePolicy(str, Enum):
    LEADING = "leading"
    TRAILING = "trailing"
    LEADING_AND_TRAILING = "leading-and-trailing"


class Debouncer:
    def __init__(
        self,
        scheduler: Scheduler,
        window_ms: int,
        edge: EdgePolicy,
        callback: Callable[[], None],
        scope: Scope | None = None,
    ) -> None:
        if type(window_ms) is not int or window_ms <= 0:
            raise ValueError("debounce window must be positive")
        if not isinstance(edge, EdgePolicy):
            raise TypeError("debounce edge must be an EdgePolicy")
        if not callable(callback):
            raise TypeError("debounce callback must be callable")
        self._scheduler = scheduler
        self._window_ms = window_ms
        self._edge = edge
        self._callback = callback
        self._scope = scope
        self._timer_id = 0
        self._cooling = False
        self._trailing_needed = False

    @property
    def pending(self) -> bool:
        return self._timer_id != 0

    def cancel(self) -> None:
        if self._timer_id:
            self._scheduler.cancel(self._timer_id)
            self._timer_id = 0
        self._cooling = False
        self._trailing_needed = False

    def _fire_trailing(self) -> None:
        def fire() -> None:
            self._timer_id = 0
            self._cooling = False
            self._callback()

        self._timer_id = self._scheduler.call_later(self._window_ms, fire, self._scope)

    def call(self) -> None:
        if self._edge is EdgePolicy.TRAILING:
            self.cancel()
            self._fire_trailing()
            return
        if not self._cooling:
            self._cooling = True
            self._callback()

            def cool() -> None:
                self._timer_id = 0
                self._cooling = False
                if (
                    self._edge is EdgePolicy.LEADING_AND_TRAILING
                    and self._trailing_needed
                ):
                    self._trailing_needed = False
                    self.call()

            self._timer_id = self._scheduler.call_later(
                self._window_ms, cool, self._scope
            )
        elif self._edge is EdgePolicy.LEADING_AND_TRAILING:
            self._trailing_needed = True


class Throttler:
    def __init__(
        self,
        scheduler: Scheduler,
        interval_ms: int,
        edge: EdgePolicy,
        callback: Callable[[], None],
        scope: Scope | None = None,
    ) -> None:
        if type(interval_ms) is not int or interval_ms <= 0:
            raise ValueError("throttle interval must be positive")
        if not isinstance(edge, EdgePolicy):
            raise TypeError("throttle edge must be an EdgePolicy")
        if not callable(callback):
            raise TypeError("throttle callback must be callable")
        self._scheduler = scheduler
        self._interval_ms = interval_ms
        self._edge = edge
        self._callback = callback
        self._scope = scope
        self._timer_id = 0
        self._last_fired: int | None = None

    @property
    def pending(self) -> bool:
        return self._timer_id != 0

    def cancel(self) -> None:
        if self._timer_id:
            self._scheduler.cancel(self._timer_id)
            self._timer_id = 0

    def call(self) -> None:
        if self._timer_id:
            return
        now = self._scheduler.now_ms
        may_fire = (
            self._last_fired is None or now >= self._last_fired + self._interval_ms
        )
        if self._edge is EdgePolicy.TRAILING:

            def trailing() -> None:
                self._timer_id = 0
                self._last_fired = self._scheduler.now_ms
                self._callback()

            self._timer_id = self._scheduler.call_later(
                self._interval_ms, trailing, self._scope
            )
            return
        if may_fire:
            self._last_fired = now
            self._callback()
            return
        if self._edge is EdgePolicy.LEADING_AND_TRAILING:
            assert self._last_fired is not None

            def trailing() -> None:
                self._timer_id = 0
                self._last_fired = self._scheduler.now_ms
                self._callback()

            self._timer_id = self._scheduler.call_at(
                self._last_fired + self._interval_ms,
                trailing,
                self._scope,
            )
