"""Type-only consumer fixture: async API typing.

Checked under strict mypy and strict pyright; never executed by the test
suite. Proves that coroutines, awaitables, and async harness flows on the
curated ``avui`` surface annotate cleanly for a downstream consumer.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from avui import Application
from avui.testing import HeadlessBackend, HeadlessHarness
from avui.widgets import Label


async def run_until_stopped(app: Application) -> int:
    return await app.run_until_stopped()


async def run_headless_application(title: str) -> int:
    backend = HeadlessBackend()
    app = Application(id="consumer", title=title, backend=backend)
    app.set_root(Label("Hello", id="greeting"))
    backend.request_shutdown()
    return await app.run_until_stopped()


async def drive_harness(harness: HeadlessHarness) -> int:
    await harness.start()
    await harness.wait_for_text("Hello")
    await harness.wait_until(lambda: harness.advance(10) > 0)
    return await harness.stop()


def schedule_exit(app: Application) -> Awaitable[int]:
    return asyncio.ensure_future(run_until_stopped(app))


def poll_when(predicate: Callable[[], bool]) -> Callable[[], bool]:
    return predicate


async def await_maybe(value: int | Awaitable[int]) -> int:
    if isinstance(value, int):
        return value
    return await value
