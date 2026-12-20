"""AVUI worker forge — six scoped CPU jobs on one virtual clock.

The CPU-worker showpiece of the example gallery: a Dock/Split dashboard
(six ProgressBar lanes over a keyed TableModel job table, plus an
animated StatusBar) is driven entirely through the public scoped worker
surface. Six forge jobs fan out through ``ApplicationWorkers.start_cpu``
into spawn-isolated child processes under one ``forge`` group: four
cast/smelt payloads complete and their integer digests prove real work
happened, ``delta`` is cancelled mid-run, and ``echo`` exceeds a 50 ms
per-call deadline (RUN-052) armed on the application's ``VirtualClock``.
The parent reports fixed scalar progress per handle (RUN-051), the
progress observer moves the lane bars on queue drain, and the dispatch
frame is captured before any clock advance so the spinner rests at its
first frame. The headless run models two stalled jobs so that processor
speed cannot change which job finishes before the virtual deadline.

Run it:

    PYTHONPATH=python python examples/python/worker_forge.py

The headless run's stdout is the golden fixture
``examples/fixtures/worker-forge-frame.txt`` that the C++ twin
``./build/cpp/avui-example-worker-forge`` compares itself against
byte-for-byte; the C++ side runs the same six jobs on its in-process
``WidgetWorkerFacility`` executor threads — the public seam it offers
where Python spawns CPU child processes. Pass ``--live`` to run the
same forge on the real terminal through ``AnsiVtBackend``; both stdin
and stdout must be terminals. The live twin runs on the wall clock,
where echo's deadline widens so the cast jobs finish before it expires.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import threading

import worker_forge  # self-import: the CPU payload must be importable, not __main__

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Size
from avui.data import ColumnMeta, MergePolicy, TableModel
from avui.layout import Axis, DockEdge, LayoutEngine, LayoutEngineConfig, Length
from avui.render import FramePipeline
from avui.runtime import (
    Application,
    ApplicationWorkers,
    VirtualClock,
    WorkerDeadlineExceededError,
    WorkerHandle,
    WorkerState,
)
from avui.widget import PresentationState, WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import (
    Dock,
    Frame,
    Label,
    LabelAlign,
    ProgressBar,
    SplitPane,
    Stack,
    StatusBar,
    Table,
)

HEADER = "AVUI worker forge — six scoped CPU jobs"
ADDRESS_PREFIX = "avui://app/avui-worker-forge/view/main/widget/"

# (job, kind, grid edge, grind iterations, dispatch progress of 16)
JOBS: tuple[tuple[str, str, int, int, int], ...] = (
    ("alpha", "cast", 64, 1_500_000, 5),
    ("bravo", "cast", 48, 1_500_000, 8),
    ("charlie", "cast", 32, 1_500_000, 3),
    ("delta", "cast", 96, 8_000_000, 11),
    ("echo", "smelt", 40, 8_000_000, 2),
    ("foxtrot", "cast", 72, 1_500_000, 6),
)

ECHO_JOB = "echo"
DELTA_JOB = "delta"
ECHO_DEADLINE_MS = 50
# The live twin runs on the real system clock, where a 50 ms deadline would
# fire while the 1.5M-grind cast jobs are still running and echo's
# deadline error would abort them mid-flight; there the deadline is
# generous enough for the cast jobs to finish first.
LIVE_ECHO_DEADLINE_MS = 4000
CLOCK_ADVANCE_MS = 350
SPINNER_TICKS = CLOCK_ADVANCE_MS // 100  # ticks the advance releases


def forge_payload(payload: dict) -> dict:
    """Grind one forge job; return its safe-value summary (pure int64 math)."""
    job = str(payload["job"])
    edge = int(payload["edge"])
    grind = int(payload["grind"])
    tally = 0
    for _ in range(grind):
        tally = (tally * 31 + 7) % 1000003
    digest = 0
    for y in range(edge):
        for x in range(edge):
            digest = (digest + (x * 131 + y * 137) % 251) % 65536
    return {"job": job, "cells": edge * edge, "digest": digest, "tally": tally}


def stalled_payload(payload: dict) -> dict:
    """Model a CPU child that finishes the math but never returns its result."""
    forge_payload(payload)
    # Only the child parks. The supervisor cancels delta and expires echo.
    # This upper bound turns a missing cancellation into a clear failure.
    threading.Event().wait(30)
    raise RuntimeError("forge supervisor did not stop the stalled child")


def _framed(identifier: str, title: str, child, footer: str = "") -> Frame:
    frame = Frame(WidgetConfig(identifier))
    frame.set_title(title)
    if footer:
        frame.set_footer(footer)
    frame.set_padding(1)
    frame.add_child(child)
    return frame


def compose_scene() -> tuple[Dock, dict[str, ProgressBar], TableModel, StatusBar]:
    """Build the forge dashboard; return root, lane bars, job model, status bar."""
    root = Dock(WidgetConfig("root"))
    title = Label(WidgetConfig("title"))
    title.set_text(HEADER)
    title.set_align(LabelAlign.CENTER)

    # --- job table (keyed model, fixed-width columns) -----------------------
    model = TableModel(
        "forge-jobs",
        "job",
        (
            ColumnMeta("job", "string", "fixed(8)"),
            ColumnMeta("kind", "string", "fixed(8)", sortable=False),
            ColumnMeta("cells", "int", "fixed(8)", sortable=False),
            ColumnMeta("state", "string", "fixed(16)", sortable=False),
        ),
    )
    model.apply_merge(
        [
            {"job": job, "kind": kind, "cells": edge * edge, "state": "running"}
            for job, kind, edge, _grind, _progress in JOBS
        ],
        MergePolicy.REPLACE,
    )
    jobs_table = Table(WidgetConfig("jobs-table"), model)
    jobs_frame = _framed(
        "jobs",
        "Forge jobs — keyed table model",
        jobs_table,
        f"{len(JOBS)} rows · identity stable across merges",
    )

    # --- worker lanes (one ProgressBar per job) ----------------------------
    lanes = Stack(WidgetConfig("lanes-stack"), Axis.VERTICAL)
    lanes.set_tracks([Length.cells(2)] * len(JOBS))
    bars: dict[str, ProgressBar] = {}
    for job, _kind, _edge, _grind, _progress in JOBS:
        bar = ProgressBar(WidgetConfig(f"lane-{job}"))
        bar.set_range(0, 16)
        bar.set_value(0)
        bar.set_label(job)
        lanes.add_child(bar)
        bars[job] = bar
    lanes_frame = _framed(
        "lanes",
        "Worker lanes — progress per job",
        lanes,
        "parent-side scalar progress · RUN-051",
    )

    workspace = SplitPane(WidgetConfig("workspace"), Axis.VERTICAL)
    workspace.set_weights([16, 11])
    workspace.add_child(lanes_frame)
    workspace.add_child(jobs_frame)

    status = StatusBar(WidgetConfig("status"))
    status.set_fields(
        [
            {"id": "view", "text": "worker forge", "width": "auto"},
            {
                "id": "phase",
                "text": "dispatching six jobs",
                "width": "flex",
                "state": "loading",
            },
            {
                "id": "count",
                "text": f"{len(JOBS)} jobs",
                "width": "auto",
                "align": "right",
            },
        ]
    )
    status.set_animated_loading(True)
    status.set_spinner("dots")

    root.set_edges([DockEdge.TOP, DockEdge.FILL, DockEdge.BOTTOM])
    root.set_extents([Length.cells(1), Length.fill(), Length.cells(1)])
    root.add_child(title)
    root.add_child(workspace)
    root.add_child(status)
    return root, bars, model, status


def _bind_tree(application: Application, pipeline: FramePipeline) -> WidgetTree:
    return WidgetTree(
        WidgetTreeConfig(
            application.queue,
            pipeline=pipeline,
            layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
            scheduler=application.scheduler,
            address_prefix=ADDRESS_PREFIX,
        )
    )


async def _dispatch(
    workers: ApplicationWorkers,
    echo_deadline_ms: int = ECHO_DEADLINE_MS,
    *,
    headless: bool = False,
) -> dict[str, WorkerHandle]:
    """Start all six jobs; return their handles keyed by job name."""
    handles: dict[str, WorkerHandle] = {}
    # Admit the stalled jobs last so even a one-process pool can finish
    # every successful job. Display order is always the order in JOBS.
    jobs = sorted(JOBS, key=lambda row: row[0] in (DELTA_JOB, ECHO_JOB)) if headless else JOBS
    for job, _kind, edge, grind, _progress in jobs:
        stalled = headless and job in (DELTA_JOB, ECHO_JOB)
        handles[job] = await workers.start_cpu(
            worker_forge.stalled_payload if stalled else worker_forge.forge_payload,
            {"job": job, "edge": edge, "grind": grind},
            name=job,
            group="forge",
            deadline_ms=echo_deadline_ms if job == ECHO_JOB else None,
        )
    async with asyncio.timeout(10):
        while any(handle.state == WorkerState.PENDING for handle in handles.values()):
            await asyncio.sleep(0)
    return handles


def _report_dispatch_progress(handles: dict[str, WorkerHandle]) -> None:
    for job, _kind, _edge, _grind, progress in JOBS:
        if not handles[job].progress(progress, 16):
            raise RuntimeError(f"forge progress report for {job!r} was refused")


def _classify(outcomes: list[object]) -> tuple[list[str], dict[str, str], str]:
    """Turn gather outcomes into per-job lines, final states, and the summary."""
    lines: list[str] = []
    final_states: dict[str, str] = {}
    ok = deadline_failed = cancelled = 0
    for (job, _kind, edge, _grind, _progress), outcome in zip(JOBS, outcomes):
        if isinstance(outcome, WorkerDeadlineExceededError):
            deadline_failed += 1
            final_states[job] = "deadline-failed"
            lines.append(f"job deadline-failed name={job} cells={edge * edge}")
        elif isinstance(outcome, asyncio.CancelledError):
            cancelled += 1
            final_states[job] = "cancelled"
            lines.append(f"job cancelled name={job} cells={edge * edge}")
        elif isinstance(outcome, BaseException):
            raise RuntimeError(
                f"forge job {job!r} failed unexpectedly: {outcome!r}"
            )
        else:
            result = outcome
            ok += 1
            final_states[job] = "ok"
            lines.append(
                f"job ok name={job} cells={result['cells']} "
                f"digest={result['digest']}"
            )
    summary = (
        f"forge summary: {ok} ok · {deadline_failed} deadline-failed "
        f"· {cancelled} cancelled"
    )
    return lines, final_states, summary


def _settle(
    bars: dict[str, ProgressBar],
    model: TableModel,
    status: StatusBar,
    final_states: dict[str, str],
    summary: str,
) -> None:
    for job, state in final_states.items():
        if state == "ok":
            bars[job].set_value(16)
    model.apply_merge(
        [
            {
                "job": job,
                "kind": kind,
                "cells": edge * edge,
                "state": final_states[job],
            }
            for job, kind, edge, _grind, _progress in JOBS
        ],
        MergePolicy.REPLACE,
    )
    status.set_field_presentation("phase", PresentationState.NORMAL)
    status.set_field_text("phase", "forge settled")
    status.set_field_text("count", summary.removeprefix("forge summary: "))


def _capture_frame(pipeline: FramePipeline, backend, phase: str) -> str:
    frame = pipeline.render_frame()
    if frame is None or not frame.commit_succeeded:
        raise RuntimeError(f"forge {phase} frame did not commit")
    return backend.plain_text()


def _output(
    dispatch_text: str, settled_text: str, lines: list[str], summary: str
) -> str:
    return (
        "\n".join(
            [
                HEADER,
                "",
                "=== forge: dispatch ===",
                dispatch_text,
                "",
                "=== forge: settled ===",
                settled_text,
                "",
                *lines,
                summary,
            ]
        )
        + "\n"
    )


async def run_headless() -> None:
    clock = VirtualClock()
    application = Application("avui-worker-forge", clock)
    backend = HeadlessBackend(HeadlessConfig(Size(120, 30)))
    backend.initialize()
    pipeline = FramePipeline(backend, application.clock)
    tree = _bind_tree(application, pipeline)
    root, bars, model, status = compose_scene()
    tree.mount_root(root)
    application.drain(4096)

    def on_progress(record) -> None:
        bar = bars.get(record.name)
        if bar is not None:
            bar.set_value(record.completed)

    workers = ApplicationWorkers(application)
    workers.add_progress_observer(on_progress)
    await application.async_runtime.start()

    handles = await _dispatch(workers, headless=True)
    _report_dispatch_progress(handles)
    application.drain(4096)
    # Captured at virtual t=0: every lane fed, every row still "running",
    # spinner on its first frame, delta not yet cancelled.
    dispatch_text = _capture_frame(pipeline, backend, "dispatch")

    # An explicit handle cancel ends delta alone: external cancels do not
    # abort the scope's task group, so the other five keep grinding.
    if not handles[DELTA_JOB].cancel():
        raise RuntimeError("forge cancel for delta was refused")

    # The four cast jobs finish on real time while the virtual clock
    # rests at zero. Echo stays pending until the writer advances time.
    for job in ("alpha", "bravo", "charlie", "foxtrot"):
        await handles[job]

    # The advance releases echo's deadline (virtual 50 ms) and three
    # spinner ticks, none captured by a frame. Echo's deadline error ends
    # the last live drive task, so its task-group abort claims nothing.
    clock.advance(CLOCK_ADVANCE_MS)
    application.drain(4096)
    outcomes = list(
        await asyncio.gather(
            *(handles[job] for job, *_rest in JOBS),
            return_exceptions=True,
        )
    )
    lines, final_states, summary = _classify(outcomes)
    _settle(bars, model, status, final_states, summary)
    application.drain(4096)
    settled_text = _capture_frame(pipeline, backend, "settled")

    await workers.shutdown()
    application.run_shutdown("worker forge example complete")
    backend.shutdown()
    sys.stdout.write(_output(dispatch_text, settled_text, lines, summary))


async def run_live_scene() -> None:
    from avui.backend import (
        AnsiVtBackend,
        AnsiVtConfig,
        make_posix_terminal_transport,
    )

    application = Application("avui-worker-forge")
    backend = AnsiVtBackend(
        make_posix_terminal_transport(),
        AnsiVtConfig(),
        clock=application.clock,
        seq_source=application.next_sequence,
    )
    backend.initialize()
    pipeline = FramePipeline(backend, application.clock)
    tree = _bind_tree(application, pipeline)
    root, bars, model, status = compose_scene()
    tree.mount_root(root)
    application.drain(4096)

    def on_progress(record) -> None:
        bar = bars.get(record.name)
        if bar is not None:
            bar.set_value(record.completed)

    workers = ApplicationWorkers(application)
    workers.add_progress_observer(on_progress)
    await application.async_runtime.start()
    # The real clock cannot hold the deadline at zero, so echo gets a
    # wide enough budget for the cast jobs to finish before it expires.
    handles = await _dispatch(workers, echo_deadline_ms=LIVE_ECHO_DEADLINE_MS)
    _report_dispatch_progress(handles)
    handles[DELTA_JOB].cancel()
    async with asyncio.timeout(20):
        while True:
            application.drain(256)
            pipeline.render_frame()
            if all(handle.done() for handle in handles.values()):
                break
            await asyncio.sleep(0.02)
    outcomes = list(
        await asyncio.gather(
            *(handles[job] for job, *_rest in JOBS),
            return_exceptions=True,
        )
    )
    lines, final_states, summary = _classify(outcomes)
    _settle(bars, model, status, final_states, summary)
    application.drain(4096)
    pipeline.render_frame()
    await workers.shutdown()
    application.run_shutdown("worker forge example complete")
    backend.shutdown()
    print("live: forge settled six scoped jobs; clean exit")


def run_live() -> None:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("live=skipped reason=stdin-and-stdout-must-be-terminals")
        return
    asyncio.run(run_live_scene())


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Render the worker forge dashboard with six scoped CPU jobs."
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="run the forge on the real terminal (needs a TTY)",
    )
    arguments = parser.parse_args()
    if arguments.live:
        run_live()
        return
    asyncio.run(run_headless())


if __name__ == "__main__":
    main()
