"""Run qualified-name metric work and render its lane-2 results headlessly."""

from __future__ import annotations

import json
import time
from typing import cast

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Point, Size
from avui.render import Attr, Cell, Color, Style
from avui.runtime import Application, WidgetWorkerCompletion
from avui.widget import WidgetTree, WidgetTreeConfig

from avui_worker_example import summarize_series


def cells(text: str) -> tuple[Cell, ...]:
    return tuple(Cell(grapheme=character) for character in text)


def main() -> None:
    application = Application("widget-worker-dashboard")
    workers = application.widget_workers
    registration = workers.registry.add(
        summarize_series,
        "examples.python.widget-worker-dashboard",
    )
    if not registration.ok:
        raise RuntimeError(registration.diagnostic)

    # A custom widget receives this same facility from its WidgetTree. Its
    # worker never receives a Painter or Backend—only the qualified name and
    # isolated JSON input below.
    tree = WidgetTree(
        WidgetTreeConfig(application.queue, widget_workers=workers)
    )
    if tree.widget_workers is not workers:
        raise RuntimeError("widget worker service was not installed")

    series = {
        "CPU %": [18, 23, 31, 28, 47, 62, 54, 71, 66, 58, 73, 69],
        "Memory %": [42, 43, 43, 45, 47, 48, 50, 51, 53, 56, 58, 61],
        "Latency ms": [12, 14, 11, 18, 16, 22, 19, 25, 21, 17, 15, 13],
    }
    summaries: dict[str, dict[str, object]] = {}

    def receive(completion: WidgetWorkerCompletion) -> None:
        if not completion.ok or not isinstance(completion.result, dict):
            raise RuntimeError(f"worker failed: {completion.error.value}")
        name = completion.result.get("name")
        if not isinstance(name, str):
            raise RuntimeError("worker result omitted its series name")
        summaries[name] = cast(dict[str, object], completion.result)

    function_name = workers.registry.names[0]
    for name, values in series.items():
        submission = workers.submit(
            function_name,
            {"name": name, "values": values},
            receive,
        )
        if not submission.accepted:
            raise RuntimeError(submission.diagnostic)

    deadline = time.monotonic() + 5
    while len(summaries) < len(series) and time.monotonic() < deadline:
        application.drain(128)
        time.sleep(0.001)
    if len(summaries) != len(series):
        raise RuntimeError("worker results did not return before the deadline")

    backend = HeadlessBackend(HeadlessConfig(Size(72, 8)))
    backend.initialize()
    title = Style(fg=Color.rgb(90, 180, 255), attrs=Attr.BOLD)
    label = Style(fg=Color.indexed(252))
    value_style = Style(fg=Color.named(2), attrs=Attr.BOLD)
    muted = Style(fg=Color.indexed(245))
    glyphs = "▁▂▃▄▅▆▇█"

    backend.begin_transaction()
    backend.write_run(
        Point(2, 1), title, cells("Qualified custom-widget worker dashboard")
    )
    for row, name in enumerate(series, start=2):
        summary = summaries[name]
        spark = "".join(
            glyphs[cast(int, index)]
            for index in cast(list[object], summary["spark"])
        )
        backend.write_run(Point(2, row), label, cells(f"{name:<12}"))
        backend.write_run(Point(15, row), value_style, cells(spark))
        backend.write_run(
            Point(29, row),
            muted,
            cells(
                f"now {summary['latest']:>6}  avg {summary['average']:>6}  "
                f"range {summary['minimum']}..{summary['maximum']}"
            ),
        )
    counters = workers.counters
    backend.write_run(
        Point(2, 6),
        muted,
        cells(
            f"lane-2 delivered {counters.delivered}/{counters.submitted}; "
            f"rejected {counters.rejected}; failures {counters.function_failures}"
        ),
    )
    backend.set_title("AVUI worker delegation")
    if not backend.commit():
        raise RuntimeError("headless commit unexpectedly failed")

    print(backend.plain_text())
    print("\nWorker inspection:")
    print(json.dumps(workers.inspect(), indent=2, sort_keys=True))
    backend.shutdown()
    application.run_shutdown("example complete")


if __name__ == "__main__":
    main()
