"""Render a live agent task graph and batch-retry failed tagged tasks."""

from __future__ import annotations

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.commands import (
    CommandContext,
    CommandRegistry,
    CommandResult,
    CommandStatus,
)
from avui.core import Size
from avui.layout import LayoutEngine, LayoutEngineConfig
from avui.render import FramePipeline
from avui.runtime import Application, EventEmitter, VirtualClock
from avui.tags import GroupOperations, SelectionManager, TagIndex
from avui.widget import Widget, WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import (
    AgentGraph,
    AgentGraphNode,
    AgentGraphNodeKind,
    AgentTaskActionService,
    AgentTaskState,
)


class DemoTaskActions(AgentTaskActionService):
    """A host policy: retry tests, but require a human to retry docs."""

    def __init__(self) -> None:
        self.retried: list[str] = []

    def can_cancel(self, node: AgentGraphNode, context: CommandContext) -> bool:
        return node.state in {
            AgentTaskState.PENDING,
            AgentTaskState.RUNNING,
            AgentTaskState.WAITING_APPROVAL,
        }

    def can_retry(self, node: AgentGraphNode, context: CommandContext) -> bool:
        return node.task_id != "docs"

    def can_open_log(self, node: AgentGraphNode, context: CommandContext) -> bool:
        return bool(node.log_link)

    def can_raise_approval(
        self, node: AgentGraphNode, context: CommandContext
    ) -> bool:
        return bool(node.approval_id)

    def cancel(self, node: AgentGraphNode, context: CommandContext) -> CommandResult:
        return CommandResult.completed({"cancelled": node.task_id})

    def retry(self, node: AgentGraphNode, context: CommandContext) -> CommandResult:
        self.retried.append(node.task_id)
        return CommandResult.completed({"retried": node.task_id})

    def open_log(
        self, node: AgentGraphNode, context: CommandContext
    ) -> CommandResult:
        return CommandResult.completed({"filter": node.log_link})

    def raise_approval(
        self, node: AgentGraphNode, context: CommandContext
    ) -> CommandResult:
        return CommandResult.completed({"approval": node.approval_id})


def task(
    task_id: str,
    label: str,
    state: AgentTaskState,
    *,
    parent: str | None = "coordinator",
    dependencies: tuple[str, ...] = (),
    kind: AgentGraphNodeKind = AgentGraphNodeKind.TASK,
) -> AgentGraphNode:
    return AgentGraphNode(
        task_id,
        label,
        kind=kind,
        state=state,
        delegated_by=parent,
        dependencies=dependencies,
        log_link=f"transcript:{task_id}",
        origin="agent:planner",
        approval_id="approval:filesystem-write"
        if state is AgentTaskState.WAITING_APPROVAL
        else "",
        detail="This retained detail pane is independently scrollable.",
        started_ms=20,
        finished_ms=90
        if state
        in {
            AgentTaskState.SUCCEEDED,
            AgentTaskState.FAILED,
            AgentTaskState.CANCELLED,
        }
        else None,
    )


def address(node: object) -> str:
    if not isinstance(node, Widget):
        raise TypeError("task selection contains a non-widget target")
    return node.address


def main() -> None:
    clock = VirtualClock()
    app = Application("agent-graph-example", clock)
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "agent-graph-example")
    commands = CommandRegistry(emitter)
    tags = TagIndex()
    actions = DemoTaskActions()
    size = Size(112, 15)
    backend = HeadlessBackend(HeadlessConfig(size))
    backend.initialize()
    pipeline = FramePipeline(backend, clock)
    tree = WidgetTree(
        WidgetTreeConfig(
            app.queue,
            command_registry=commands,
            tag_index=tags,
            agent_task_action_service=actions,
            pipeline=pipeline,
            layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
            address_prefix="avui://app/agent-graph-example/view/main/widget/",
        )
    )

    graph = AgentGraph(WidgetConfig("delivery-graph"))
    for node in (
        task(
            "coordinator",
            "Coordinate delivery",
            AgentTaskState.RUNNING,
            parent=None,
            kind=AgentGraphNodeKind.AGENT,
        ),
        task("discovery", "Inspect repository", AgentTaskState.SUCCEEDED),
        task(
            "plan",
            "Plan implementation",
            AgentTaskState.SUCCEEDED,
            dependencies=("discovery",),
        ),
        task(
            "approval",
            "Approve fixture update",
            AgentTaskState.WAITING_APPROVAL,
            dependencies=("plan",),
        ),
        task(
            "implementation",
            "Implement task graph",
            AgentTaskState.RUNNING,
            dependencies=("plan",),
        ),
        task(
            "tests",
            "Repair integration tests",
            AgentTaskState.FAILED,
            dependencies=("implementation",),
        ),
        task(
            "docs",
            "Reconcile documentation",
            AgentTaskState.FAILED,
            dependencies=("plan",),
        ),
        task(
            "release",
            "Publish verified build",
            AgentTaskState.PENDING,
            dependencies=("tests", "docs"),
        ),
        task(
            "obsolete",
            "Discard obsolete probe",
            AgentTaskState.CANCELLED,
            dependencies=("discovery",),
        ),
    ):
        graph.model.add_node(node)

    graph.tree_view.expand("coordinator")
    tree.mount_root(graph)
    app.queue.drain()
    first = pipeline.render_frame()
    if first is None or not first.commit_succeeded:
        raise RuntimeError("initial graph frame did not commit")

    # Navigate through the graph's semantic command surface so the detail pane
    # follows the failed integration-test node in the next committed frame.
    result = commands.invoke(
        "task.cursor.move", {"delta": 5}, CommandContext(target=graph)
    )
    if result.status is not CommandStatus.COMPLETED:
        raise RuntimeError(result.error)
    app.queue.drain()
    clock.advance_ms(34)
    second = pipeline.render_frame()
    if second is None or not second.commit_succeeded:
        raise RuntimeError("selected graph frame did not commit")

    print(backend.plain_text())

    # Logical task targets participate in the ordinary tag index. Freeze the
    # current failed set, then execute one batch command with per-target policy
    # checks; the denied docs retry is accounted as skipped, not lost.
    selection = SelectionManager(app, tags, address).freeze(
        "failed-tasks", "task-state:failed"
    )
    batch = GroupOperations(tree).invoke_command(selection, "task.retry", {})
    print(
        "\nfrozen failed tasks: "
        f"requested={batch.requested} applied={batch.applied} "
        f"skipped={batch.skipped} failed={batch.failed}"
    )
    print(f"host retried: {', '.join(actions.retried)}")
    state = graph.inspect()
    print(
        f"nodes={state['model']['node_count']} "
        f"dependency-edges={state['model']['dependency_edges']} "
        f"logical-targets={state['logical_targets']}"
    )
    backend.shutdown()


if __name__ == "__main__":
    main()
