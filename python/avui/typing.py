"""Stable, dependency-inert protocols shared by AVUI library consumers."""

from __future__ import annotations

from collections.abc import Awaitable
from typing import TYPE_CHECKING, Protocol, TypeAlias, TypeVar

if TYPE_CHECKING:
    from avui.backend.base import Backend
    from avui.runtime.event import Event


JsonScalar: TypeAlias = None | bool | int | float | str
JsonValue: TypeAlias = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]

T = TypeVar("T")
MaybeAwaitable: TypeAlias = T | Awaitable[T]


class Clock(Protocol):
    """Monotonic millisecond clock accepted by :class:`Application`."""

    @property
    def now_ms(self) -> int: ...


class BackendFactory(Protocol):
    """Zero-argument factory for a fresh application backend."""

    def __call__(self) -> Backend: ...


class EventHandler(Protocol):
    """Synchronous normalized-event consumer."""

    def __call__(self, event: Event) -> None: ...


class Closeable(Protocol):
    """Object with deterministic synchronous cleanup."""

    def close(self) -> None: ...


class AsyncCloseable(Protocol):
    """Object with deterministic asynchronous cleanup."""

    async def aclose(self) -> None: ...


__all__ = [
    "AsyncCloseable",
    "BackendFactory",
    "Clock",
    "Closeable",
    "EventHandler",
    "JsonScalar",
    "JsonValue",
    "MaybeAwaitable",
]
