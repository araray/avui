from __future__ import annotations

from typing import Any, cast

import pytest

from avui.commands import CommandContext, CommandRegistry, CommandResult, CommandStatus
from avui.core import Rect, Size
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.runtime import Application, EventEmitter, RuntimeQueue, Scheduler, VirtualClock
from avui.tags import (
    GroupOperations,
    Provenance,
    SelectionManager,
    Tag,
    TagAssignment,
    TagIndex,
)
from avui.widget import Widget, WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets.agent_graph import (
    AgentGraph,
    AgentGraphConfig,
    AgentGraphError,
    AgentGraphModel,
    AgentGraphNode,
    AgentGraphNodeKind,
    AgentTaskActionService,
    AgentTaskState,
)
from avui.widgets.builtins import register_agent_profile_widgets


def task(
    task_id: str,
    label: str,
    state: AgentTaskState,
    delegated_by: str | None = None,
    dependencies: tuple[str, ...] = (),
) -> AgentGraphNode:
    return AgentGraphNode(
        task_id,
        label,
        state=state,
        delegated_by=delegated_by,
        dependencies=dependencies,
        log_link=f"transcript:{task_id}",
        origin="local-session",
        approval_id=f"approval-{task_id}"
        if state is AgentTaskState.WAITING_APPROVAL
        else "",
        detail="Bounded task detail",
        tags=(
            TagAssignment(Tag.parse("agent:planner"), Provenance.CODE),
        ),
        started_ms=10,
    )


class Actions(AgentTaskActionService):
    def __init__(self) -> None:
        self.cancel_denied: set[str] = set()
        self.retry_denied: set[str] = set()
        self.cancelled: list[str] = []
        self.retried: list[str] = []
        self.logs: list[str] = []
        self.approvals: list[str] = []
        self.cancel_checks = 0
        self.retry_checks = 0

    def can_cancel(self, node: AgentGraphNode, context: CommandContext) -> bool:
        self.cancel_checks += 1
        return node.task_id not in self.cancel_denied

    def can_retry(self, node: AgentGraphNode, context: CommandContext) -> bool:
        self.retry_checks += 1
        return node.task_id not in self.retry_denied

    def can_open_log(self, node: AgentGraphNode, context: CommandContext) -> bool:
        return bool(node.log_link)

    def can_raise_approval(
        self, node: AgentGraphNode, context: CommandContext
    ) -> bool:
        return bool(node.approval_id)

    def cancel(self, node: AgentGraphNode, context: CommandContext) -> CommandResult:
        self.cancelled.append(node.task_id)
        return CommandResult.completed({"task_id": node.task_id})

    def retry(self, node: AgentGraphNode, context: CommandContext) -> CommandResult:
        self.retried.append(node.task_id)
        return CommandResult.completed({"task_id": node.task_id})

    def open_log(
        self, node: AgentGraphNode, context: CommandContext
    ) -> CommandResult:
        self.logs.append(node.task_id)
        return CommandResult.completed({"log": node.log_link})

    def raise_approval(
        self, node: AgentGraphNode, context: CommandContext
    ) -> CommandResult:
        self.approvals.append(node.task_id)
        return CommandResult.completed({"approval": node.approval_id})


def next_emitter(clock: VirtualClock, source: str) -> EventEmitter:
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    return EventEmitter(next_sequence, clock, source)


def widget_address(node: Any) -> str:
    if not isinstance(node, Widget):
        raise TypeError("agent graph selection requires Widget targets")
    return node.address


def test_model_preserves_hierarchy_validates_dag_states_and_bounds() -> None:
    model = AgentGraphModel()
    root = replace_kind(
        task("root", "Coordinator", AgentTaskState.RUNNING),
        AgentGraphNodeKind.AGENT,
    )
    assert model.add_node(root)
    assert model.add_node(
        task("plan", "Plan work", AgentTaskState.SUCCEEDED, "root")
    )
    assert model.add_node(
        task(
            "build",
            "Build change",
            AgentTaskState.RUNNING,
            "root",
            ("plan",),
        )
    )
    assert model.add_node(
        task(
            "approval",
            "Review write",
            AgentTaskState.WAITING_APPROVAL,
            "root",
            ("build",),
        )
    )
    assert len(model) == 4
    assert model.delegation_edges == 3
    assert model.dependency_edges == 2
    assert model.tree_model.children_of("root") == ("plan", "build", "approval")
    build_value = model.tree_model.get("build")
    assert build_value is not None
    build_label = build_value["label"]
    assert isinstance(build_label, str) and "[>] running" in build_label
    build = model.node("build")
    assert build is not None and model.duration_ms(build, 45) == 35

    plan = model.node("plan")
    assert plan is not None
    with pytest.raises(AgentGraphError, match="cycle"):
        model.replace_node(replace_dependencies(plan, ("approval",)))
    with pytest.raises(AgentGraphError, match="not found"):
        model.add_node(
            task(
                "missing",
                "Missing dependency",
                AgentTaskState.PENDING,
                dependencies=("absent",),
            )
        )

    assert model.set_state("build", AgentTaskState.FAILED, 50)
    build = model.node("build")
    assert build is not None and build.finished_ms == 50
    assert model.set_state("build", AgentTaskState.RUNNING, 70)
    build = model.node("build")
    assert build is not None and build.started_ms == 70
    with pytest.raises(AgentGraphError, match="terminal"):
        model.set_state("plan", AgentTaskState.RUNNING, 80)

    revision = model.revision
    assert model.remove_node("build") == 1
    assert model.revision == revision + 1
    approval = model.node("approval")
    assert approval is not None and approval.dependencies == ()
    states = cast(dict[str, int], model.inspect()["states"])
    assert states["waiting-approval"] == 1

    bounded = AgentGraphModel(
        AgentGraphConfig(
            max_nodes=1,
            max_edges=1,
            max_node_bytes=64,
            max_total_bytes=64,
        )
    )
    with pytest.raises(AgentGraphError, match="byte|exceeds"):
        bounded.add_node(task("too-large", "x" * 60, AgentTaskState.PENDING))
    assert bounded.rejected_nodes == 1
    assert len(bounded) == 0


def replace_kind(node: AgentGraphNode, kind: AgentGraphNodeKind) -> AgentGraphNode:
    from dataclasses import replace

    return replace(node, kind=kind)


def replace_dependencies(
    node: AgentGraphNode, dependencies: tuple[str, ...]
) -> AgentGraphNode:
    from dataclasses import replace

    return replace(node, dependencies=dependencies)


def test_commands_recheck_policy_and_keyboard_focuses_detail() -> None:
    clock = VirtualClock()
    queue = RuntimeQueue()
    emitter = next_emitter(clock, "agent-graph-test")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    scheduler = Scheduler(clock, queue)
    actions = Actions()
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            command_registry=commands,
            focus_manager=focus,
            router=router,
            agent_task_action_service=actions,
        )
    )
    view = AgentGraph(WidgetConfig("graph"))
    view.model.add_node(task("root", "Coordinator", AgentTaskState.RUNNING))
    view.model.add_node(
        task("failed", "Failed test", AgentTaskState.FAILED, "root")
    )
    view.model.add_node(
        task(
            "approval",
            "Needs approval",
            AgentTaskState.WAITING_APPROVAL,
            "root",
        )
    )
    tree.mount_root(view)
    view.measure(Size(90, 18))
    view.arrange(Rect.from_xywh(0, 0, 90, 18))
    focus.push_scope(ScopeConfig("main", view))
    queue.drain()
    assert focus.request_focus(view, "test") or focus.focused is view
    assert view.tree_view.expand("root")
    assert view.tree_view.move_cursor(1)
    assert view.selected_node is not None
    assert view.selected_node.task_id == "failed"

    context = CommandContext(target=view)
    assert commands.is_enabled("task.retry", context)
    checks = actions.retry_checks
    result = commands.invoke("task.retry", {}, context)
    assert result.status is CommandStatus.COMPLETED
    assert actions.retry_checks > checks
    assert actions.retried == ["failed"]

    router.dispatch_input(
        emitter.emit("input.key.pressed", {"key": "Enter", "repeat": False})
    )
    assert view.detail_focused
    assert focus.focused is view.detail_view
    assert "Failed test" in view.detail_view.export_text
    router.dispatch_input(
        emitter.emit("input.key.pressed", {"key": "Esc", "repeat": False})
    )
    assert not view.detail_focused
    assert focus.focused is view

    assert view.tree_view.move_cursor(1)
    assert view.selected_node is not None
    assert view.selected_node.task_id == "approval"
    assert (
        commands.invoke("task.approval.open", {}, context).status
        is CommandStatus.COMPLETED
    )
    assert actions.approvals == ["approval"]
    assert view.inspect()["accessibility"]["role"] == "tree"


def test_frozen_tag_selection_batch_retry_uses_per_target_checks() -> None:
    clock = VirtualClock()
    app = Application("agent-batch", clock)
    emitter = next_emitter(clock, "agent-graph-batch")
    commands = CommandRegistry(emitter)
    index = TagIndex()
    actions = Actions()
    actions.retry_denied.add("denied")
    tree = WidgetTree(
        WidgetTreeConfig(
            app.queue,
            tag_index=index,
            command_registry=commands,
            agent_task_action_service=actions,
            address_prefix="avui://app/agent-batch/view/main/widget/",
        )
    )
    view = AgentGraph(WidgetConfig("graph"))
    view.model.add_node(task("root", "Coordinator", AgentTaskState.RUNNING))
    view.model.add_node(
        task("retry-me", "Retry me", AgentTaskState.FAILED, "root")
    )
    view.model.add_node(
        task("denied", "Denied retry", AgentTaskState.FAILED, "root")
    )
    view.model.add_node(
        task("done", "Already done", AgentTaskState.SUCCEEDED, "root")
    )
    tree.mount_root(view)
    app.queue.drain()
    assert view.task_target("retry-me") is not None
    assert view.task_target("denied") is not None

    selections = SelectionManager(app, index, widget_address)
    failed = selections.freeze("failed-tasks", "task-state:failed")
    assert len(failed.members) == 2
    result = GroupOperations(tree).invoke_command(failed, "task.retry", {})
    assert (result.requested, result.applied, result.skipped, result.failed) == (
        2,
        1,
        1,
        0,
    )
    assert result.fully_accounted
    assert actions.retried == ["retry-me"]
    assert actions.retry_checks >= 3
    assert view.inspect()["tag_selection_interop"] is True


def test_builtin_registration_is_focusable_and_constructible() -> None:
    from avui.widget import WidgetRegistry

    registry = WidgetRegistry()
    assert register_agent_profile_widgets(registry).ok
    metadata = registry.lookup("agent-graph")
    assert metadata is not None
    assert metadata.focusable
    assert not metadata.child_container
    assert isinstance(registry.create("agent-graph", WidgetConfig("created")), AgentGraph)
