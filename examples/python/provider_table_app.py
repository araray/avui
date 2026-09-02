"""Build the recovered chapter-12 provider-to-table application in code."""

from __future__ import annotations

import asyncio

from avui import Application
from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Size
from avui.data.providers import CallableProvider
from avui.layout import Vertical
from avui.widgets import Label, Table


def build_app(backend: HeadlessBackend) -> tuple[Application, Table]:
    app = Application(id="metrics", title="Metrics", backend=backend)
    table = Table(id="cpu-table")
    table.grid_property.set(True)
    app.set_root(Vertical(Label("CPU per core"), table))

    async def sample_cores() -> list[dict[str, object]]:
        await asyncio.sleep(0)
        return [
            {"core": 0, "percent": 12.5},
            {"core": 1, "percent": 3.0},
        ]

    app.providers.add(
        "cpu",
        CallableProvider(sample_cores, interval=1.0, stale_after=3.0),
    )
    app.bind(
        source="provider:cpu.records",
        target="widget:cpu-table.rows",
    )
    return app, table


async def main() -> None:
    backend = HeadlessBackend(HeadlessConfig(Size(48, 8)))
    app, table = build_app(backend)
    runtime = asyncio.create_task(app.run_until_stopped())
    try:
        async with asyncio.timeout(3):
            while table.model.row_count < 2 or "12.5" not in backend.plain_text():
                if runtime.done():
                    await runtime
                await asyncio.sleep(0.01)
    finally:
        app.stop(reason="example frame captured")
    await runtime
    print(backend.plain_text().rstrip())


if __name__ == "__main__":
    asyncio.run(main())
