"""Absolute-target virtual-clock jumps for deterministic tests (AVUI-TEST-045).

The injected virtual clock moves forward only. :func:`advance_to` gives the
absolute-time spelling of the harness ``advance`` primitive: one semantics
governs both, because ``advance_to(target)`` is exactly ``advance(target -
now_ms)`` plus the same scheduler wake. Every scheduled expiry that becomes
due between the old now and the target then fires in deterministic
scheduler order — deadline order, ties by scheduling identifier — and
interval timers re-phase from the current time, never burst, exactly like
the landed ``advance`` path (AVUI-RUN-037/038).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from avui.errors import ArgumentError, AvuiError


class ClockNonMonotonicError(AvuiError):
    """A testing clock jump targeted a moment at or before the current now.

    Typed record ``testing.clock_non_monotonic`` carrying the current and
    target times, raised by :func:`advance_to` on any backward jump.
    """

    default_code = "testing.clock_non_monotonic"
    default_remediation = (
        "Advance only forward: pass a target strictly after the clock's "
        "current now_ms, or use the harness advance primitive for relative "
        "deltas."
    )

    def __init__(self, now_ms: int, target_ms: int) -> None:
        super().__init__(
            "testing clock cannot jump backwards",
            context={"clock_now_ms": now_ms, "target_ms": target_ms},
        )
        self.now_ms = now_ms
        self.target_ms = target_ms


class _AdvanceClock(Protocol):
    @property
    def now_ms(self) -> int: ...

    def advance(self, milliseconds: int) -> int: ...


def advance_to(
    clock: _AdvanceClock,
    target_ms: int,
    *,
    wake: Callable[[], None] | None = None,
) -> int:
    """Move the injected virtual clock forward to the absolute ``target_ms``.

    One jump, forward only: a target before the current ``now_ms`` raises
    the typed ``testing.clock_non_monotonic`` record; a target in the
    future advances by exactly ``target_ms - now_ms`` through the same
    ``advance`` the harness relative form uses, so expiry firing keeps the
    landed semantics — due timers fire in deterministic deadline order on the
    next drain and interval timers re-phase, never burst. ``wake``, when
    given, is the same runtime wake the harness ``advance`` performs so the
    scheduler processes the jump immediately.
    """

    if type(target_ms) is not int or target_ms < 0:
        raise ArgumentError(
            "advance_to target must be non-negative virtual-clock milliseconds",
            parameter="target_ms",
            source="avui.testing.advance_to",
        )
    if not hasattr(clock, "now_ms") or not callable(getattr(clock, "advance", None)):
        raise ArgumentError(
            "advance_to requires the injected virtual clock",
            parameter="clock",
            source="avui.testing.advance_to",
        )
    now_ms = clock.now_ms
    if target_ms < now_ms:
        raise ClockNonMonotonicError(now_ms, target_ms)
    if target_ms > now_ms:
        clock.advance(target_ms - now_ms)
    if wake is not None:
        wake()
    return clock.now_ms


__all__ = [
    "ClockNonMonotonicError",
    "advance_to",
]
