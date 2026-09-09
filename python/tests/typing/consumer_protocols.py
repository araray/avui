"""Type-only consumer fixture: curated protocols and type aliases.

Checked under strict mypy and strict pyright; never executed by the test
suite. Proves that a downstream consumer can implement and annotate against
the curated ``avui`` facade without touching internal modules.
"""

from __future__ import annotations

from collections.abc import Awaitable, Sequence
from contextlib import closing
from typing import TYPE_CHECKING

from avui import (
    AsyncCloseable,
    BackendFactory,
    Clock,
    Closeable,
    EventHandler,
    JsonScalar,
    JsonValue,
    MaybeAwaitable,
)
from avui.testing import Event, HeadlessBackend

if TYPE_CHECKING:
    from avui.backend.base import Backend


class ConsumerClock:
    """Consumer implementation of the curated ``Clock`` protocol."""

    def __init__(self, start_ms: int) -> None:
        self._now_ms = start_ms

    @property
    def now_ms(self) -> int:
        return self._now_ms


class ConsumerCloseable:
    """Consumer implementation of the curated ``Closeable`` protocol."""

    def __init__(self, label: str) -> None:
        self._label = label

    def close(self) -> None:
        self._label = ""


class ConsumerAsyncCloseable:
    """Consumer implementation of the curated ``AsyncCloseable`` protocol."""

    async def aclose(self) -> None:
        return None


def make_backend_factory(backend: HeadlessBackend) -> BackendFactory:
    return lambda: backend


def handle_event(event: Event) -> None:
    del event


def json_value_depth(value: JsonValue) -> int:
    if isinstance(value, Sequence) and not isinstance(value, str):
        return 1 + max((json_value_depth(item) for item in value), default=0)
    if isinstance(value, dict):
        return 1 + max((json_value_depth(item) for item in value.values()), default=0)
    return 0


def scalar_label(value: JsonScalar) -> str:
    if isinstance(value, str):
        return value
    return repr(value)


def resolve_maybe(value: MaybeAwaitable[int]) -> int | Awaitable[int]:
    return value


def close_with_context_manager(resource: Closeable) -> None:
    with closing(resource):
        pass


clock: Clock = ConsumerClock(0)
backend_factory: BackendFactory = make_backend_factory(HeadlessBackend())
handler: EventHandler = handle_event
sync_closeable: Closeable = ConsumerCloseable("drain")
async_closeable: AsyncCloseable = ConsumerAsyncCloseable()
scalar: JsonScalar = 7
tree: JsonValue = {"rows": [1, "two", None, True, [2.5]]}
maybe: MaybeAwaitable[int] = 3

if TYPE_CHECKING:
    from avui.backend.base import Backend

    _backend_check: Backend = HeadlessBackend()
