"""Summarize several metric series in isolated scoped CPU processes."""

from __future__ import annotations

import asyncio
from typing import cast

from avui import Application
from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Size
from avui.layout import Vertical
from avui.runtime import AppState
from avui.widgets import Label
from avui_worker_example import summarize_series


async def main() -> None:
    backend = HeadlessBackend(HeadlessConfig(Size(70, 7)))
    app = Application(
        id="scoped-cpu-work",
        title="Bounded CPU work",
        backend=backend,
        cpu_workers=2,
        cpu_queue_capacity=4,
    )
    series = {
        "CPU %": [18, 23, 31, 28, 47, 62, 54, 71, 66, 58, 73, 69],
        "Memory %": [42, 43, 43, 45, 47, 48, 50, 51, 53, 56, 58, 61],
        "Latency ms": [12, 14, 11, 18, 16, 22, 19, 25, 21, 17, 15, 13],
    }
    outputs = {name: Label(f"{name}: waiting") for name in series}
    app.set_root(
        Vertical(
            Label("Spawn-isolated metric summaries"),
            *(outputs[name] for name in series),
        )
    )
    running = asyncio.create_task(app.run_until_stopped())
    try:
        async with asyncio.timeout(8):
            while app.state is AppState.CREATED:
                await asyncio.sleep(0)
            summaries = await asyncio.gather(
                *(
                    app.workers.run_cpu(
                        summarize_series,
                        {"name": name, "values": values},
                    )
                    for name, values in series.items()
                )
            )
            for result in summaries:
                summary = cast(dict[str, object], result)
                name = cast(str, summary["name"])
                outputs[name].set_text(
                    f"{name:<12} now {summary['latest']:>6}  "
                    f"avg {summary['average']:>6}  "
                    f"range {summary['minimum']}..{summary['maximum']}"
                )
            while "range" not in backend.plain_text():
                if running.done():
                    await running
                await asyncio.sleep(0.01)
    finally:
        app.stop(reason="CPU-worker example captured")
    await running
    print(backend.plain_text().rstrip())
    counters = app.workers.cpu_counters
    print(
        f"CPU calls: {counters.completed}/{counters.submitted}; "
        f"spawned processes: {counters.spawned}"
    )


if __name__ == "__main__":
    asyncio.run(main())
