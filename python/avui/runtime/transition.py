"""Scheduler-driven transition engine (AVUI-RUN-045).

The engine owns one repeating scheduler tick while any transition runs;
every value write is derived from the injected clock through the
scheduler, so transitions replay deterministically under VirtualClock.
Terminal state and completion callbacks are level-independent: cancel and
natural completion both write the exact end value and fire on_complete
once, and NONE-level motion snaps transitions to their end value at the
next tick instead of interpolating (AVUI-RUN-046, A11Y-006).

Scope teardown finishes transitions silently: bookkeeping is released but
the end value is not written and on_complete does not fire, mirroring
the timer facade's teardown callback suppression. Documented here and
pinned by tests.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import math

from avui.errors import ArgumentError, AvuiError

from .easing import DEFAULT_EASING, Easing, apply_easing
from .scheduler import MotionLevel, Scheduler
from .scope import Scope, ScopeKind

TRANSITION_TICK_MS = 16
MAX_CONCURRENT_TRANSITIONS = 64
MAX_ATTRIBUTE_BYTES = 64


class TransitionCapacityError(AvuiError):
    """The engine already runs its ceiling of concurrent transitions."""

    def __init__(self, active: int, ceiling: int) -> None:
        super().__init__(
            "transition engine already runs its ceiling of transitions",
            code="runtime.transition_capacity_exhausted",
            retry_safe=True,
            context={"active": active, "ceiling": ceiling},
            remediation=(
                "Wait for running transitions to complete, or cancel them "
                "before starting more."
            ),
        )


def _coerce_real(value: object, parameter: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ArgumentError(
            f"transition {parameter} must be a real number",
            parameter=parameter,
            source="avui.runtime.transition.TransitionSpec",
        )
    return float(value)


@dataclass(frozen=True, slots=True)
class TransitionSpec:
    """Validated, immutable description of one attribute transition."""

    target: object
    attribute: str
    start: float
    end: float
    duration_ms: int
    easing: Easing = DEFAULT_EASING
    on_complete: Callable[[], None] | None = None

    def __post_init__(self) -> None:
        source = "avui.runtime.transition.TransitionSpec"
        if not isinstance(self.attribute, str) or not self.attribute:
            raise ArgumentError(
                "transition attribute must be a non-empty string",
                parameter="attribute",
                source=source,
            )
        encoded = self.attribute.encode("utf-8")
        if not 1 <= len(encoded) <= MAX_ATTRIBUTE_BYTES or "\x00" in self.attribute:
            raise ArgumentError(
                f"transition attribute must be 1..{MAX_ATTRIBUTE_BYTES} "
                "bytes without NUL",
                parameter="attribute",
                source=source,
            )
        if not hasattr(self.target, self.attribute):
            raise ArgumentError(
                "transition target has no such attribute",
                parameter="target",
                source=source,
            )
        start = _coerce_real(self.start, "start")
        end = _coerce_real(self.end, "end")
        if not math.isfinite(start) or not math.isfinite(end):
            raise ArgumentError(
                "transition bounds must be finite",
                parameter="start",
                source=source,
            )
        object.__setattr__(self, "start", start)
        object.__setattr__(self, "end", end)
        if isinstance(self.duration_ms, bool) or type(self.duration_ms) is not int:
            raise ArgumentError(
                "transition duration must be an integer",
                parameter="duration_ms",
                source=source,
            )
        if self.duration_ms < 0:
            raise ArgumentError(
                "transition duration must be non-negative",
                parameter="duration_ms",
                source=source,
            )
        if not isinstance(self.easing, Easing):
            raise ArgumentError(
                "transition easing must be an Easing",
                parameter="easing",
                source=source,
            )
        if self.on_complete is not None and not callable(self.on_complete):
            raise ArgumentError(
                "transition completion hook must be callable or None",
                parameter="on_complete",
                source=source,
            )


@dataclass(slots=True)
class _Transition:
    identifier: int
    spec: TransitionSpec
    started_ms: int
    scope: Scope
    finished: bool = False


class TransitionHandle:
    """Opaque handle for one running transition (AVUI-RUN-045).

    Cancels idempotently; cancel reaches the terminal state: the exact end
    value is written and on_complete fires once.
    """

    __slots__ = ("_engine", "_transition_id")

    def __init__(self, engine: "TransitionEngine", transition_id: int) -> None:
        self._engine = engine
        self._transition_id = transition_id

    @property
    def finished(self) -> bool:
        """True once the transition completed, was cancelled, or was joined."""

        return self._engine._handle_finished(self._transition_id)

    def cancel(self) -> None:
        """Cancel to terminal state; repeated calls are no-ops."""

        self._engine._cancel_handle(self._transition_id)


class TransitionEngine:
    """Bounded, scheduler-driven animation engine (AVUI-RUN-045/046).

    The engine holds at most ``MAX_CONCURRENT_TRANSITIONS`` concurrent
    transitions; overflowing starts raise a typed
    TransitionCapacityError and are counted visibly. While any transition
    runs, the engine keeps one repeating scheduler tick (every
    ``TRANSITION_TICK_MS``) that interpolates each transition from the
    injected clock. Motion degradation gates interpolation only: at
    MotionLevel.NONE every transition snaps to its end value at the next
    tick; terminal writes and completion callbacks happen at every level.
    """

    def __init__(
        self,
        scheduler: Scheduler,
        default_scope: Scope | None = None,
    ) -> None:
        if not isinstance(scheduler, Scheduler):
            raise TypeError("transition engine requires a Scheduler")
        if default_scope is not None and not isinstance(default_scope, Scope):
            raise TypeError("transition engine default scope must be a Scope or None")
        self._scheduler = scheduler
        self._default_scope = default_scope or Scope(
            ScopeKind.APPLICATION,
            "transitions",
        )
        self._active: dict[int, _Transition] = {}
        self._next_id = 0
        self._tick_timer = 0
        self._scope_cleanups: dict[Scope, int] = {}
        self._overflow_count = 0
        self._completion_count = 0
        self._write_error_count = 0
        self._callback_error_count = 0

    @property
    def scheduler(self) -> Scheduler:
        return self._scheduler

    @property
    def default_scope(self) -> Scope:
        return self._default_scope

    def start(
        self,
        spec: TransitionSpec,
        scope: Scope | None = None,
    ) -> TransitionHandle:
        if not isinstance(spec, TransitionSpec):
            raise TypeError("transition start requires a TransitionSpec")
        selected = scope or self._default_scope
        if selected.torn_down:
            raise RuntimeError("cannot start a transition in a torn-down scope")
        if len(self._active) >= MAX_CONCURRENT_TRANSITIONS:
            self._overflow_count += 1
            raise TransitionCapacityError(
                len(self._active),
                MAX_CONCURRENT_TRANSITIONS,
            )
        identifier = self._next_id + 1
        self._next_id = identifier
        self._active[identifier] = _Transition(
            identifier,
            spec,
            self._scheduler.now_ms,
            selected,
        )
        self._ensure_scope_cleanup(selected)
        self._ensure_tick()
        return TransitionHandle(self, identifier)

    @property
    def active_count(self) -> int:
        return len(self._active)

    @property
    def overflow_count(self) -> int:
        """Transition starts refused because the engine ceiling was full."""

        return self._overflow_count

    @property
    def completion_count(self) -> int:
        """Completion hooks invoked (including ones that raised)."""

        return self._completion_count

    @property
    def write_error_count(self) -> int:
        """Attribute writes that raised inside a transition tick."""

        return self._write_error_count

    @property
    def callback_error_count(self) -> int:
        """Completion hooks that raised."""

        return self._callback_error_count

    def _ensure_tick(self) -> None:
        if self._tick_timer:
            return
        self._tick_timer = self._scheduler.call_every(
            TRANSITION_TICK_MS,
            self._on_tick,
            self._default_scope,
        )

    def _release_tick(self) -> None:
        if self._tick_timer:
            self._scheduler.cancel(self._tick_timer)
            self._tick_timer = 0

    def _ensure_scope_cleanup(self, scope: Scope) -> None:
        if scope in self._scope_cleanups:
            return

        def join_scope(owned: Scope = scope) -> None:
            self._silence_scope(owned)

        self._scope_cleanups[scope] = scope.on_cleanup(join_scope)

    def _silence_scope(self, scope: Scope) -> None:
        """Scope teardown join: finish silently (no write, no callback)."""

        self._scope_cleanups.pop(scope, None)
        for identifier in [
            candidate
            for candidate, transition in self._active.items()
            if transition.scope is scope
        ]:
            transition = self._active.pop(identifier)
            transition.finished = True
        if scope is self._default_scope:
            self._release_tick()
            self._scope_cleanups.clear()
        if not self._active:
            self._release_tick()

    def _on_tick(self) -> None:
        if not self._active:
            self._release_tick()
            return
        now = self._scheduler.now_ms
        snap = self._scheduler.motion_level is MotionLevel.NONE
        for identifier in list(self._active):
            transition = self._active.get(identifier)
            if transition is None or transition.finished:
                continue
            spec = transition.spec
            duration = spec.duration_ms
            if snap:
                self._finish(identifier, write_end=True, fire_callback=True)
                continue
            factor = 1.0 if duration <= 0 else (now - transition.started_ms) / duration
            if factor >= 1.0:
                self._finish(identifier, write_end=True, fire_callback=True)
                continue
            if factor < 0.0:
                factor = 0.0
            eased = apply_easing(spec.easing, factor)
            self._write(spec, spec.start + (spec.end - spec.start) * eased)
        if not self._active:
            self._release_tick()

    def _write(self, spec: TransitionSpec, value: float) -> None:
        try:
            setattr(spec.target, spec.attribute, value)
        except Exception:
            self._write_error_count += 1

    def _finish(
        self,
        identifier: int,
        *,
        write_end: bool,
        fire_callback: bool,
    ) -> None:
        transition = self._active.pop(identifier, None)
        if transition is None or transition.finished:
            return
        transition.finished = True
        spec = transition.spec
        if write_end:
            self._write(spec, spec.end)
        if fire_callback and spec.on_complete is not None:
            self._completion_count += 1
            try:
                spec.on_complete()
            except Exception:
                self._callback_error_count += 1

    def _handle_finished(self, identifier: int) -> bool:
        return identifier not in self._active

    def _cancel_handle(self, identifier: int) -> None:
        if identifier in self._active:
            self._finish(identifier, write_end=True, fire_callback=True)
