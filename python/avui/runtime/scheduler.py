"""Monotonic bounded timer scheduling (AVUI-RUN-037/038/044/046)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
import heapq

from avui.errors import AvuiError

from .clock import Clock
from .queue import Lane, Message, PostResult, RuntimeQueue
from .scope import Scope, ScopeKind

RESIZE_DEBOUNCE_MS = 120
NO_TIMER = -1
MAX_TIMERS_PER_SCOPE = 256


class MotionLevel(str, Enum):
    """Motion-degradation ladder (AVUI-RUN-046, A11Y-006).

    NONE stops time-varying decorative motion and snaps animated transitions
    to their terminal state; BASIC lets decorative motion run while
    transitions still snap; FULL interpolates everything.
    """

    NONE = "none"
    BASIC = "basic"
    FULL = "full"


_MOTION_RANK: dict[MotionLevel, int] = {
    MotionLevel.NONE: 0,
    MotionLevel.BASIC: 1,
    MotionLevel.FULL: 2,
}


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
        self._motion_level = MotionLevel.FULL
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
    def default_scope(self) -> Scope:
        """Scope owning timers scheduled without an explicit scope."""

        return self._default_scope

    @property
    def motion_level(self) -> MotionLevel:
        """Active motion-degradation level (AVUI-RUN-046)."""

        return self._motion_level

    @property
    def decorative_motion_allowed(self) -> bool:
        """True while time-varying decorative motion may run (BASIC or FULL)."""

        return _MOTION_RANK[self._motion_level] >= _MOTION_RANK[MotionLevel.BASIC]

    @property
    def reduced_motion(self) -> bool:
        """Compatibility boolean: reduced motion is exactly level NONE."""

        return self._motion_level is MotionLevel.NONE

    def set_reduced_motion(self, enabled: bool | MotionLevel) -> None:
        """Set the preference as a boolean or an explicit MotionLevel.

        Booleans keep their historic meaning: True maps to NONE (reduced)
        and False to FULL. Observers hear boolean edges only, so a FULL to
        BASIC change notifies nobody because the reduced-motion boolean
        itself does not flip.
        """

        if isinstance(enabled, MotionLevel):
            level = enabled
        elif type(enabled) is bool:
            level = MotionLevel.NONE if enabled else MotionLevel.FULL
        else:
            raise TypeError("reduced-motion preference must be a bool or MotionLevel")
        previous = self._motion_level
        if level is previous:
            return
        self._motion_level = level
        reduced = level is MotionLevel.NONE
        if reduced != (previous is MotionLevel.NONE):
            for _identifier, observer in tuple(self._reduced_motion_observers):
                observer(reduced)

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


class TimerScopeCapacityError(AvuiError):
    """A scope already holds its ceiling of facade-owned pending timers."""

    def __init__(self, scope_name: str, pending: int, ceiling: int) -> None:
        super().__init__(
            "timer scope already holds its ceiling of pending timers",
            code="runtime.timer_scope_capacity_exhausted",
            retry_safe=True,
            context={
                "scope": scope_name,
                "pending": pending,
                "ceiling": ceiling,
            },
            remediation=(
                "Cancel facade timers that are no longer needed, or move new "
                "scheduling into a narrower scope."
            ),
        )


class TimerHandle:
    """Opaque scope-owned handle for one facade timer (AVUI-RUN-044).

    Cancels idempotently. A handle does not own its timer: the scheduling
    scope does, and scope teardown joins every still-pending timer.
    """

    __slots__ = ("_facade", "_timer_id")

    def __init__(self, facade: "TimerFacade", timer_id: int) -> None:
        self._facade = facade
        self._timer_id = timer_id

    @property
    def active(self) -> bool:
        """True while the timer is still pending (not fired or cancelled)."""

        return self._facade._handle_active(self._timer_id)

    def cancel(self) -> None:
        """Cancel the timer; repeated calls are no-ops."""

        self._facade._cancel_handle(self._timer_id)


class TimerFacade:
    """Public scheduling facade over the runtime Scheduler (AVUI-RUN-044).

    The facade adds scope-visible capacity accounting: each scope holds at
    most ``MAX_TIMERS_PER_SCOPE`` pending facade timers, refused starts are
    counted per scope and overall and raise a typed
    TimerScopeCapacityError, and scope teardown joins (cancels and clears)
    everything the scope still owns. Missed interval ticks re-phase, never
    burst, because the underlying scheduler reschedules from the current
    monotonic time.
    """

    def __init__(
        self,
        scheduler: Scheduler,
        default_scope: Scope | None = None,
    ) -> None:
        if not isinstance(scheduler, Scheduler):
            raise TypeError("timer facade requires a Scheduler")
        if default_scope is not None and not isinstance(default_scope, Scope):
            raise TypeError("timer facade default scope must be a Scope or None")
        self._scheduler = scheduler
        self._default_scope = default_scope or Scope(
            ScopeKind.APPLICATION,
            "timer-facade",
        )
        self._owners: dict[int, Scope] = {}
        self._scope_pending: dict[Scope, int] = {}
        self._scope_overflow: dict[Scope, int] = {}
        self._scope_cleanups: dict[Scope, int] = {}
        self._overflow_count = 0

    @property
    def scheduler(self) -> Scheduler:
        return self._scheduler

    @property
    def default_scope(self) -> Scope:
        return self._default_scope

    def call_later(
        self,
        delay_ms: int,
        callback: Callable[[], None],
        scope: Scope | None = None,
    ) -> TimerHandle:
        self._check_callback(callback)
        selected = self._select_scope(scope)
        self._check_capacity(selected)

        def fire() -> None:
            if self._forget(timer_id):
                callback()

        timer_id = self._scheduler.call_later(delay_ms, fire, selected)
        return self._adopt(timer_id, selected)

    def call_at(
        self,
        deadline_ms: int,
        callback: Callable[[], None],
        scope: Scope | None = None,
    ) -> TimerHandle:
        self._check_callback(callback)
        selected = self._select_scope(scope)
        self._check_capacity(selected)

        def fire() -> None:
            if self._forget(timer_id):
                callback()

        timer_id = self._scheduler.call_at(deadline_ms, fire, selected)
        return self._adopt(timer_id, selected)

    def call_every(
        self,
        interval_ms: int,
        callback: Callable[[], None],
        scope: Scope | None = None,
    ) -> TimerHandle:
        self._check_callback(callback)
        selected = self._select_scope(scope)
        self._check_capacity(selected)

        def fire() -> None:
            if timer_id in self._owners:
                callback()

        timer_id = self._scheduler.call_every(interval_ms, fire, selected)
        return self._adopt(timer_id, selected)

    @property
    def pending_count(self) -> int:
        return len(self._owners)

    @property
    def overflow_count(self) -> int:
        """Total timer starts refused because a scope ceiling was full."""

        return self._overflow_count

    def scope_pending(self, scope: Scope) -> int:
        return self._scope_pending.get(scope, 0)

    def scope_overflow_count(self, scope: Scope) -> int:
        return self._scope_overflow.get(scope, 0)

    def _select_scope(self, scope: Scope | None) -> Scope:
        selected = scope or self._default_scope
        if not isinstance(selected, Scope):
            raise TypeError("timer scope must be a Scope")
        if selected.torn_down:
            raise RuntimeError("cannot schedule into a torn-down scope")
        return selected

    def _check_callback(self, callback: Callable[[], None]) -> None:
        if not callable(callback):
            raise TypeError("timer callback must be callable")

    def _check_capacity(self, scope: Scope) -> None:
        pending = self._scope_pending.get(scope, 0)
        if pending < MAX_TIMERS_PER_SCOPE:
            return
        self._overflow_count += 1
        self._scope_overflow[scope] = self._scope_overflow.get(scope, 0) + 1
        raise TimerScopeCapacityError(scope.name, pending, MAX_TIMERS_PER_SCOPE)

    def _adopt(self, timer_id: int, scope: Scope) -> TimerHandle:
        self._owners[timer_id] = scope
        self._scope_pending[scope] = self._scope_pending.get(scope, 0) + 1
        self._ensure_scope_cleanup(scope)
        return TimerHandle(self, timer_id)

    def _ensure_scope_cleanup(self, scope: Scope) -> None:
        if scope in self._scope_cleanups:
            return

        def join_scope(owned: Scope = scope) -> None:
            self._join_scope(owned)

        self._scope_cleanups[scope] = scope.on_cleanup(join_scope)

    def _join_scope(self, scope: Scope) -> None:
        """Teardown join: release bookkeeping only.

        The scheduler already registered one cleanup per timer, so the timers
        themselves are removed by their own scope cleanups right after this
        one; calling Scheduler.cancel here would trip remove_cleanup's
        tearing-down guard.
        """

        self._scope_cleanups.pop(scope, None)
        for timer_id in [
            candidate for candidate, owner in self._owners.items() if owner is scope
        ]:
            self._forget(timer_id)
        self._scope_pending.pop(scope, None)

    def _handle_active(self, timer_id: int) -> bool:
        return timer_id in self._owners

    def _cancel_handle(self, timer_id: int) -> None:
        if timer_id not in self._owners:
            return
        self._scheduler.cancel(timer_id)
        self._forget(timer_id)

    def _forget(self, timer_id: int) -> bool:
        """Release bookkeeping for a timer; True when it was still pending."""

        scope = self._owners.pop(timer_id, None)
        if scope is None:
            return False
        remaining = self._scope_pending.get(scope, 0) - 1
        if remaining > 0:
            self._scope_pending[scope] = remaining
        else:
            self._scope_pending.pop(scope, None)
        return True


# Explicit leading/trailing-edge policy for the debounce/throttle helpers
# (AVUI-RUN-038); widget authors never hand-roll timers.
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
