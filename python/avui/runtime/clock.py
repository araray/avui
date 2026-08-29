"""Runtime clocks, including deterministic virtual time for tests."""

from __future__ import annotations

import time
from typing import Protocol


class Clock(Protocol):
    @property
    def now_ms(self) -> int: ...


class SystemClock:
    """Process-monotonic millisecond clock; never uses wall time."""

    @property
    def now_ms(self) -> int:
        return time.monotonic_ns() // 1_000_000


class VirtualClock:
    """A monotonic fake clock advanced explicitly by its owner."""

    __slots__ = ("_now_ms",)

    def __init__(self, now_ms: int = 0) -> None:
        if type(now_ms) is not int or now_ms < 0:
            raise ValueError("virtual clock time must be non-negative")
        self._now_ms = now_ms

    @property
    def now_ms(self) -> int:
        return self._now_ms

    def advance(self, milliseconds: int) -> int:
        if type(milliseconds) is not int or milliseconds < 0:
            raise ValueError("virtual clock cannot advance backwards")
        self._now_ms += milliseconds
        return self._now_ms

    def advance_ms(self, milliseconds: int) -> int:
        return self.advance(milliseconds)

    def set(self, now_ms: int) -> None:
        if type(now_ms) is not int or now_ms < self._now_ms:
            raise ValueError("virtual clock cannot move backwards")
        self._now_ms = now_ms

    def set_ms(self, now_ms: int) -> None:
        self.set(now_ms)
