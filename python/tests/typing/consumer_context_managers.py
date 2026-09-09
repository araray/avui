"""Type-only consumer fixture: context-manager typing.

Checked under strict mypy and strict pyright; never executed by the test
suite. Proves that the curated ``avui`` surface exposes correctly typed
async context managers (``Application``) and composes with stdlib context
manager plumbing for a downstream consumer.
"""

from __future__ import annotations

from contextlib import AbstractContextManager, ExitStack, nullcontext

from avui import Application, Closeable
from avui.widgets import Label


async def run_inside_application() -> None:
    async with Application(id="consumer-cm", title="Consumer") as app:
        app.set_root(Label("Scoped", id="scoped"))


def close_on_exit(resource: Closeable) -> None:
    with ExitStack() as stack:
        stack.callback(resource.close)
        stack.enter_context(nullcontext())


def accept_context_manager(
    context: AbstractContextManager[int],
) -> int:
    with context as value:
        return value
