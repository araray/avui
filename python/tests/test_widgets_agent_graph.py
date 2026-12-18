from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any, cast

import pytest

import avui.widgets.agent_graph as agent_graph_module
from avui import Application as PublicApplication
from avui.backend import HeadlessBackend
from avui.commands import CommandContext, CommandRegistry, CommandResult, CommandStatus
from avui.core import Lifecycle, Rect, Size
from avui.data import TreeModel
from avui.errors import ArgumentError, LifecycleError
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


class HostileTuple(tuple[object, ...]):
    def __iter__(self) -> Iterator[object]:
        raise AssertionError("hostile tuple iteration must not run")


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


@pytest.mark.asyncio
async def test_public_application_binds_the_hosts_graph_action_service() -> None:
    actions = Actions()
    graph = AgentGraph(WidgetConfig("approval-graph"))
    graph.model.add_node(task("review", "Review patch", AgentTaskState.WAITING_APPROVAL))
    app = PublicApplication(backend=HeadlessBackend(), agent_task_action_service=actions)
    app.set_root(graph)
    running = asyncio.create_task(app.run_until_stopped())
    try:
        async with asyncio.timeout(5):
            while not graph.mounted:
                await asyncio.sleep(0)
        result = app.commands.invoke(
            "task.approval.open", {"task_ids": ["review"]}, CommandContext(target=graph)
        )
        assert result.status is CommandStatus.COMPLETED
        assert actions.approvals == ["review"]
    finally:
        app.stop(reason="test complete")
        assert await running == 0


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


def test_public_records_are_structured_bounded_sanitized_and_owned() -> None:
    node = AgentGraphNode(
        "task\x1b]52;c;secret\x07-id",
        "Safe\x1b]0;hidden\x07 label",
        origin="local\x1b]0;hidden\x07-origin",
        dependencies=("dependency",),
    )
    assert node.task_id == "task-id"
    assert node.label == "Safe label"
    assert node.origin == "local-origin"

    with pytest.raises(ArgumentError) as hostile_dependencies:
        AgentGraphNode(
            "task",
            "Task",
            dependencies=cast(tuple[str, ...], HostileTuple()),
        )
    assert hostile_dependencies.value.context["parameter"] == "dependencies"

    with pytest.raises(ArgumentError) as oversized_identity:
        AgentGraphNode("x" * 4097, "Task")
    assert oversized_identity.value.context == {
        "maximum_bytes": 4096,
        "parameter": "task_id",
        "source": "avui.widgets.AgentGraphNode",
    }

    with pytest.raises(ArgumentError) as invalid_timestamp:
        AgentGraphNode("task", "Task", started_ms=1 << 63)
    assert invalid_timestamp.value.context["parameter"] == "started_ms"

    with pytest.raises(ArgumentError) as invalid_config:
        AgentGraphConfig(max_edges=0)
    assert invalid_config.value.context["parameter"] == "max_edges"


def test_model_public_boundary_and_observer_resources_are_exactly_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ArgumentError) as invalid_marker:
        agent_graph_module.agent_task_state_marker("running")  # type: ignore[arg-type]
    assert invalid_marker.value.context["parameter"] == "state"

    with pytest.raises(ArgumentError) as invalid_model_config:
        AgentGraphModel(object())  # type: ignore[arg-type]
    assert invalid_model_config.value.context["parameter"] == "config"

    model = AgentGraphModel()
    with pytest.raises(ArgumentError) as invalid_node:
        model.add_node(object())  # type: ignore[arg-type]
    assert invalid_node.value.context["parameter"] == "node"
    assert model.rejected_nodes == 1
    with pytest.raises(ArgumentError):
        model.node([])  # type: ignore[arg-type]
    with pytest.raises(ArgumentError):
        model.duration_ms(object(), 0)  # type: ignore[arg-type]
    with pytest.raises(ArgumentError):
        model.duration_ms(AgentGraphNode("task", "Task"), -1)
    with pytest.raises(ArgumentError):
        model.remove_observer("1")  # type: ignore[arg-type]

    monkeypatch.setattr(agent_graph_module, "_MAX_MODEL_OBSERVERS", 1)
    observer = model.add_observer(lambda: None)
    inspected = model.inspect()
    assert inspected["observer_count"] == 1
    assert cast(dict[str, int], inspected["bounds"])["max_observers"] == 1
    with pytest.raises(LifecycleError) as capacity:
        model.add_observer(lambda: None)
    assert capacity.value.code == "runtime.agent_graph_observer_capacity"
    assert model.remove_observer(observer)

    model.add_node(AgentGraphNode("root", "Root"))
    model._revision = agent_graph_module._MAX_UNSIGNED_64
    before_nodes = model.nodes
    before_tree = model.tree_model.size
    with pytest.raises(LifecycleError) as exhausted:
        model.add_node(AgentGraphNode("next", "Next"))
    assert exhausted.value.code == "runtime.agent_graph_counter_exhausted"
    assert model.nodes == before_nodes
    assert model.tree_model.size == before_tree

    hierarchy = AgentGraphModel()
    hierarchy.add_node(AgentGraphNode("root", "Root"))
    hierarchy.add_node(AgentGraphNode("child", "Child", delegated_by="root"))
    hierarchy.add_node(AgentGraphNode("leaf", "Leaf", delegated_by="child"))
    assert hierarchy.remove_node("root") == 3
    assert hierarchy.nodes == ()
    assert hierarchy.tree_model.size == 0


def test_widget_boundary_and_explicit_command_target_limit_are_structured() -> None:
    with pytest.raises(ArgumentError) as invalid_config:
        AgentGraph(object())  # type: ignore[arg-type]
    assert invalid_config.value.context["parameter"] == "config"

    model = AgentGraphModel(
        AgentGraphConfig(
            max_nodes=1,
            max_edges=1,
            max_node_bytes=128,
            max_total_bytes=128,
        )
    )
    model.add_node(AgentGraphNode("root", "Root"))
    view = AgentGraph(WidgetConfig("graph"), model)
    with pytest.raises(ArgumentError) as invalid_target:
        view.task_target([])  # type: ignore[arg-type]
    assert invalid_target.value.context["parameter"] == "task_id"
    assert view._command_targets(
        CommandContext(target=view, args={"task_ids": ["root", "root"]})
    ) == ()


# Covers AVUI-AGT-015: nodes keep the closed state set with validated
# dependency edges and bounds.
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
    router.dispatch_input(emitter.emit("input.text", {"text": "a"}))
    assert actions.approvals == ["approval", "approval"]
    router.dispatch_input(emitter.emit("input.paste", {"text": "a"}))
    assert actions.approvals == ["approval", "approval"]
    assert view.focus_detail()
    router.dispatch_input(emitter.emit("input.text", {"text": "a"}))
    assert actions.approvals == ["approval", "approval"]
    assert view.inspect()["accessibility"]["role"] == "tree"


def test_shutdown_exhausts_graph_children_targets_and_observers_after_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    remove_graph_observer = AgentGraphModel.remove_observer
    unsubscribe_tree = TreeModel.unsubscribe

    def hostile_graph_observer(
        model: AgentGraphModel, identifier: int
    ) -> bool:
        calls.append(f"graph-model:{identifier}")
        remove_graph_observer(model, identifier)
        raise OSError(f"graph model observer {identifier} cleanup failed")

    def hostile_tree_observer(model: TreeModel, identifier: int) -> bool:
        calls.append(f"tree-model:{identifier}")
        unsubscribe_tree(model, identifier)
        raise RuntimeError(f"tree model observer {identifier} cleanup failed")

    monkeypatch.setattr(
        AgentGraphModel, "remove_observer", hostile_graph_observer
    )
    monkeypatch.setattr(TreeModel, "unsubscribe", hostile_tree_observer)
    clock = VirtualClock()
    queue = RuntimeQueue()
    emitter = next_emitter(clock, "agent-graph-cleanup")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    scheduler = Scheduler(clock, queue)
    model = AgentGraphModel()
    model.add_node(task("root", "Coordinator", AgentTaskState.RUNNING))
    model.add_node(task("stale", "Stale task", AgentTaskState.FAILED, "root"))
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            command_registry=commands,
            focus_manager=focus,
            router=router,
            agent_task_action_service=Actions(),
        )
    )
    view = AgentGraph(WidgetConfig("graph"), model)
    stale_target = view.task_target("stale")
    assert stale_target is not None
    tree.mount_root(view)
    view.measure(Size(90, 18))
    view.arrange(Rect.from_xywh(0, 0, 90, 18))
    focus.push_scope(ScopeConfig("main", view))
    queue.drain()
    assert focus.request_focus(view, "test") or focus.focused is view
    assert view.focus_detail()

    assert model.remove_node("stale") == 1
    queue.drain()
    assert stale_target.lifecycle is Lifecycle.DISPOSED
    assert stale_target._scope is None
    assert view.task_target("stale") is None

    targets = tuple(view._task_targets.values())
    duration_timer = view._duration_timer
    graph_handlers = tuple(view._command_handlers)
    graph_router_handlers = tuple(view._router_handlers)
    detail_handlers = tuple(view.detail_view._command_handlers)
    detail_router_handlers = tuple(view.detail_view._router_handlers)
    graph_observer = view._model_observer
    tree_observer = view.tree_view._model_subscription
    assert targets and duration_timer is not None
    assert graph_handlers and graph_router_handlers
    assert detail_handlers and detail_router_handlers
    assert graph_observer and tree_observer
    cancel_timer = scheduler.cancel
    remove_command = commands.remove_handler
    remove_router = router.remove_handler
    set_detail_focusable = view.detail_view.set_focusable
    set_detail_interaction = view.set_interaction

    def hostile_timer(identifier: int) -> bool:
        calls.append(f"timer:{identifier}")
        cancel_timer(identifier)
        raise ValueError(f"timer {identifier} cleanup failed")

    def hostile_command(identifier: int) -> bool:
        calls.append(f"command:{identifier}")
        remove_command(identifier)
        raise LookupError(f"command {identifier} cleanup failed")

    def hostile_router(identifier: int) -> bool:
        calls.append(f"router:{identifier}")
        remove_router(identifier)
        raise ArithmeticError(f"router {identifier} cleanup failed")

    def hostile_focusable(focusable: bool) -> bool:
        calls.append("detail:focusable")
        set_detail_focusable(focusable)
        raise AssertionError("detail focusability cleanup failed")

    def hostile_interaction(dimension: str, value: str) -> bool:
        calls.append("detail:interaction")
        set_detail_interaction(dimension, value)
        raise AssertionError("detail interaction cleanup failed")

    monkeypatch.setattr(scheduler, "cancel", hostile_timer)
    monkeypatch.setattr(commands, "remove_handler", hostile_command)
    monkeypatch.setattr(router, "remove_handler", hostile_router)
    monkeypatch.setattr(view.detail_view, "set_focusable", hostile_focusable)
    monkeypatch.setattr(view, "set_interaction", hostile_interaction)
    with pytest.raises(BaseExceptionGroup, match="widget shutdown cleanup failed"):
        tree.shutdown_unmount_all()

    assert calls == [
        f"timer:{duration_timer}",
        *(f"command:{identifier}" for identifier in graph_handlers),
        *(f"router:{identifier}" for identifier in graph_router_handlers),
        "detail:focusable",
        "detail:interaction",
        f"graph-model:{graph_observer}",
        *(f"command:{identifier}" for identifier in detail_handlers),
        *(f"router:{identifier}" for identifier in detail_router_handlers),
        f"tree-model:{tree_observer}",
    ]
    assert scheduler._timers == {}
    assert commands._handlers == []
    assert router._handlers == []
    assert view._duration_timer is None
    assert view._scheduler is None
    assert view._command_handlers == []
    assert view._router_handlers == []
    assert view._commands is None
    assert view._router is None
    assert view._focus is None
    assert view._actions is None
    assert not view._detail_focused
    assert not view.detail_view.focusable
    assert view.interaction("detail") == "inactive"
    assert view._task_targets == {}
    assert view._target_tasks == {}
    assert view._model_observer == 0
    assert model._observers == {}
    assert view.tree_view._model_subscription == 0
    assert model.tree_model._observers == []
    assert view.detail_view._buffer_observer == 0
    assert view.detail_buffer._observers == []
    assert view.lifecycle is Lifecycle.DISPOSED
    assert view.tree_view.lifecycle is Lifecycle.DISPOSED
    assert view.detail_view.lifecycle is Lifecycle.DISPOSED
    assert all(target.lifecycle is Lifecycle.DISPOSED for target in targets)
    assert all(target._scope is None for target in targets)
    assert tree.preorder() == ()

    assert model.add_node(task("late", "Late task", AgentTaskState.PENDING))
    assert view.task_target("late") is None


# Covers AVUI-AGT-015: frozen tag batches reach task retry/cancel with
# per-target capability checks.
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
