"""AVUI showcase — one composed, deterministic frame that tours the catalog.

Unlike the system dashboard (live system providers), every value here is
synthetic and fixed, so the frame below renders byte-identically on every
host and runtime. It composes the parts an application actually reaches
for: a Dock/Split/Stack layout, a keyed TableModel table, an AgentGraph
task graph with dependency-ordered states, an AgentDiffView over a real
unified diff, gauges, a StatusBar, and framed panels — rendered through
the ordinary transactional pipeline (no test-only shortcuts).

Run it:

    PYTHONPATH=python python examples/python/showcase.py

Pass ``--live`` to render the same scene on the real terminal through
``AnsiVtBackend`` with discovered ANSI color; both stdin and stdout
must be terminals, and any key exits. The frame printed by the default
headless run is the one embedded in the repository README.
"""

from __future__ import annotations

import argparse
import sys

from avui.backend import Backend, HeadlessBackend, HeadlessConfig
from avui.core import Size
from avui.data import ColumnMeta, MergePolicy, TableModel
from avui.layout import Axis, DockEdge, LayoutEngine, LayoutEngineConfig, Length
from avui.render import FramePipeline
from avui.runtime import Application, VirtualClock
from avui.widget import Widget, WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import (
    AgentDiffView,
    AgentGraph,
    AgentGraphNode,
    AgentTaskState,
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

TASKS: tuple[tuple[str, str, AgentTaskState, tuple[str, ...], str], ...] = (
    ("probe", "probe fleet health", AgentTaskState.SUCCEEDED, (), "6 hosts polled"),
    ("plan", "draft rollout plan", AgentTaskState.SUCCEEDED, ("probe",), "3 stages"),
    ("review", "plan review", AgentTaskState.WAITING_APPROVAL, ("plan",), "approval #41"),
    ("migrate", "migrate shard 7", AgentTaskState.RUNNING, ("review",), "58% replays ok"),
    ("verify", "verify dashboards", AgentTaskState.PENDING, ("migrate",), "queued"),
    ("rollback", "rollback window", AgentTaskState.PENDING, ("migrate",), "armed"),
)

SHARDS: tuple[tuple[str, float, int, str], ...] = (
    ("shard-1", 34.2, 12_582_912, "ready"),
    ("shard-2", 81.7, 40_263_193, "ready"),
    ("shard-3", 12.1, 9_327_104, "ready"),
    ("shard-4", 0.4, 7_340_032, "draining"),
    ("shard-5", 55.5, 21_233_664, "ready"),
    ("shard-6", 97.9, 44_040_192, "degraded"),
    ("shard-7", 62.3, 28_311_552, "migrating"),
)

DIFF = """\
--- a/rollout/plan.yaml
+++ b/rollout/plan.yaml
@@ -12,9 +12,12 @@ stages:
   - name: migrate
     shards: [1, 2, 3]
     verify_after: true
+  - name: migrate-canary
+    shards: [7]
+    observe_ms: 30000
   - name: cutover
     requires: [migrate]
-    mode: immediate
+    mode: observed
"""


def framed(identifier: str, title: str, child: Widget, footer: str = "") -> Frame:
    frame = Frame(WidgetConfig(identifier))
    frame.set_title(title)
    if footer:
        frame.set_footer(footer)
    frame.set_padding(1)
    frame.add_child(child)
    return frame


def gauge(identifier: str, label: str, value: float) -> ProgressBar:
    bar = ProgressBar(WidgetConfig(identifier))
    bar.set_range(0, 100)
    bar.set_value(value)
    bar.set_label(label)
    return bar


def compose_scene() -> Dock:
    """Build the backend-independent showcase document."""
    root = Dock(WidgetConfig("root"))
    title = Label(WidgetConfig("title"))
    title.set_text("AVUI showcase — one document model, every surface composed")
    title.set_align(LabelAlign.CENTER)

    # --- fleet table (keyed model, stable identity across updates) --------
    shards = TableModel(
        "shards",
        "shard",
        (
            ColumnMeta("shard", "string", "fixed(8)"),
            ColumnMeta("cpu", "float", "fixed(7)"),
            ColumnMeta("resident", "int", "fixed(11)", sortable=False),
            ColumnMeta("state", "string", "fixed(10)"),
        ),
    )
    shards.apply_merge(
        [
            {
                "shard": name,
                "cpu": cpu,
                "resident": resident,
                "state": state,
            }
            for name, cpu, resident, state in SHARDS
        ],
        MergePolicy.REPLACE,
    )
    fleet = Table(WidgetConfig("fleet-table"), shards)
    fleet_frame = framed(
        "fleet",
        "Fleet — keyed table model",
        fleet,
        f"{len(SHARDS)} shards · identity stable across appends",
    )

    # --- gauges ------------------------------------------------------------
    gauges = Stack(WidgetConfig("gauges"), Axis.VERTICAL)
    gauges.set_tracks([Length.cells(4)] * 3)
    gauges.add_child(gauge("gauge-cpu", "fleet CPU 64%", 64.0))
    gauges.add_child(gauge("gauge-qps", "served 121k qps (of 180k)", 67.2))
    gauges.add_child(gauge("gauge-err", "error budget 11% remaining", 89.0))
    gauges_frame = framed("gauges-frame", "SLOs", gauges)

    # --- rollout task graph -------------------------------------------------
    graph = AgentGraph(WidgetConfig("rollout-graph"))
    for task_id, label, state, deps, detail in TASKS:
        graph.model.add_node(
            AgentGraphNode(
                task_id=task_id,
                label=label,
                state=state,
                dependencies=deps,
                detail=detail,
            )
        )
    graph_frame = framed(
        "rollout",
        "Rollout — dependency-ordered task graph",
        graph,
        "waiting-approval highlighted · Ctrl-N next task",
    )

    # --- diff review ---------------------------------------------------------
    diff = AgentDiffView(WidgetConfig("plan-diff"))
    diff.model.load_unified(DIFF, "rollout/plan.yaml", "trace-showcase")
    diff_frame = framed(
        "diff",
        "Plan change — unified diff review",
        diff,
        "1 file · +3 −1 · hunk navigation bounded",
    )

    left = SplitPane(WidgetConfig("left"), Axis.VERTICAL)
    left.set_weights([3, 2])
    left.add_child(fleet_frame)
    left.add_child(gauges_frame)

    center = SplitPane(WidgetConfig("center"), Axis.VERTICAL)
    center.set_weights([1, 1])
    center.add_child(graph_frame)
    center.add_child(diff_frame)

    workspace = SplitPane(WidgetConfig("workspace"), Axis.HORIZONTAL)
    workspace.set_weights([3, 2])
    workspace.set_minima([64, 48])
    workspace.add_child(left)
    workspace.add_child(center)

    status = StatusBar(WidgetConfig("status"))
    status.set_fields(
        [
            {"id": "view", "text": "mission control", "width": "auto"},
            {"id": "sources", "text": "4 model surfaces · 0 live providers", "width": "flex"},
            {
                "id": "engine",
                "text": "headless transaction",
                "width": "auto",
                "align": "right",
            },
        ]
    )

    root.set_edges([DockEdge.TOP, DockEdge.FILL, DockEdge.BOTTOM])
    root.set_extents([Length.cells(1), Length.fill(), Length.cells(1)])
    root.add_child(title)
    root.add_child(workspace)
    root.add_child(status)
    return root


def mount_and_render(application: Application, backend: Backend, root: Widget) -> None:
    pipeline = FramePipeline(backend, application.clock)
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            pipeline=pipeline,
            layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
            address_prefix="avui://app/avui-showcase/view/main/widget/",
        )
    )
    tree.mount_root(root)
    application.drain(4096)
    frame = pipeline.render_frame()
    if frame is None or not frame.commit_succeeded:
        raise RuntimeError("showcase frame did not commit")


def run_headless() -> None:
    clock = VirtualClock()
    application = Application("avui-showcase", clock)
    size = Size(120, 30)
    backend = HeadlessBackend(HeadlessConfig(size))
    backend.initialize()
    mount_and_render(application, backend, compose_scene())
    print(backend.plain_text())
    backend.shutdown()


def run_live() -> None:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("live=skipped reason=stdin-and-stdout-must-be-terminals")
        return
    from avui.backend import (
        AnsiVtBackend,
        AnsiVtConfig,
        make_posix_terminal_transport,
    )

    application = Application("avui-showcase")
    backend = AnsiVtBackend(
        make_posix_terminal_transport(),
        AnsiVtConfig(),
        clock=application.clock,
        seq_source=application.next_sequence,
    )
    backend.initialize()
    mount_and_render(application, backend, compose_scene())
    while not backend.take_shutdown_request():
        if not backend.wait_for_event(1000):
            continue
        event = backend.poll_event()
        if event is not None and event.type in (
            "input.key.pressed",
            "input.text",
        ):
            break
    backend.shutdown()
    print("live: rendered the showcase frame with terminal color; clean exit")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Render the deterministic AVUI showcase frame."
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="render on the real terminal with ANSI color (needs a TTY)",
    )
    arguments = parser.parse_args()
    if arguments.live:
        run_live()
        return
    run_headless()


if __name__ == "__main__":
    main()
