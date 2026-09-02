"""Read a blocking system file through the scoped bounded worker service."""

from __future__ import annotations

import asyncio
from pathlib import Path

from avui import Application
from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Size
from avui.runtime import AppState
from avui.widgets import Label


def read_load_average() -> str:
    """Ordinary blocking code: deliberately not executed on the UI loop."""

    fields = Path("/proc/loadavg").read_text(encoding="utf-8").split()
    return "  ".join(
        (
            f"1 minute: {fields[0]}",
            f"5 minutes: {fields[1]}",
            f"15 minutes: {fields[2]}",
        )
    )


async def main() -> None:
    backend = HeadlessBackend(HeadlessConfig(Size(58, 4)))
    app = Application(
        id="scoped-blocking-work",
        title="Bounded blocking work",
        backend=backend,
        blocking_workers=2,
        blocking_queue_capacity=8,
    )
    output = Label("Reading /proc/loadavg off the UI loop", id="load-average")
    app.set_root(output)
    running = asyncio.create_task(app.run_until_stopped())
    try:
        async with asyncio.timeout(3):
            while app.state is AppState.CREATED:
                await asyncio.sleep(0)
            sample = await app.workers.run_blocking(read_load_average)
            output.set_text(sample)
            while sample not in backend.plain_text():
                if running.done():
                    await running
                await asyncio.sleep(0.01)
    finally:
        app.stop(reason="blocking-worker example captured")
    await running
    print(backend.plain_text().rstrip())
    print(f"completed blocking calls: {app.workers.counters.completed}")


if __name__ == "__main__":
    asyncio.run(main())
