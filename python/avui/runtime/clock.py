"""Runtime clocks, including deterministic virtual time for tests."""

from __future__ import annotations

from typing import Protocol


class Clock(Protocol):
    @property
    def now_ms(self) -> int: ...


class VirtualClock:
    """A monotonic fake clock advanced explicitly by its owner."""

    __slots__ = ("_now_ms",)

    def __init__(self, now_ms: int = 0) -> None:
        if now_ms < 0:
            raise ValueError("virtual clock time must be non-negative")
        self._now_ms = now_ms

    @property
    def now_ms(self) -> int:
        return self._now_ms

    def advance(self, milliseconds: int) -> int:
        if milliseconds < 0:
            raise ValueError("virtual clock cannot advance backwards")
        self._now_ms += milliseconds
        return self._now_ms

    def set(self, now_ms: int) -> None:
        if now_ms < self._now_ms:
            raise ValueError("virtual clock cannot move backwards")
        self._now_ms = now_ms
