from __future__ import annotations

import pytest

from avui.commands import CommandContext, CommandRegistry, CommandResult, CommandStatus
from avui.core import Lifecycle
from avui.events import EventRouter
from avui.runtime import EventEmitter, RuntimeQueue, Scheduler, VirtualClock
from avui.widget import WidgetConfig, WidgetRegistry, WidgetTree, WidgetTreeConfig
from avui.widgets import (
    AgentToolInspector,
    AgentToolInspectorConfig,
    AgentToolInspectorModel,
    AgentToolInspectorStream,
    ToolActionService,
    ToolCallRecord,
    ToolCallStatus,
    register_agent_profile_widgets,
)


class Actions(ToolActionService):
    def __init__(self) -> None:
        self.cancel_allowed = True
        self.retry_allowed = True
        self.cancel_checks = 0
        self.retry_checks = 0
        self.cancellations = 0
        self.retries = 0

    def can_cancel(self, call: ToolCallRecord, context: CommandContext) -> bool:
        self.cancel_checks += 1
        return self.cancel_allowed

    def can_retry(self, call: ToolCallRecord, context: CommandContext) -> bool:
        self.retry_checks += 1
        return self.retry_allowed

    def cancel(self, call: ToolCallRecord, context: CommandContext) -> CommandResult:
        self.cancellations += 1
        return CommandResult.completed({"call_id": call.call_id})

    def retry(self, call: ToolCallRecord, context: CommandContext) -> CommandResult:
        self.retries += 1
        return CommandResult.completed({"call_id": call.call_id})


def test_model_redacts_before_storage_bounds_and_tracks_duration() -> None:
    model = AgentToolInspectorModel(
        AgentToolInspectorConfig(
            capacity=2,
            preview_bytes=16,
            detail_bytes=64,
            max_total_bytes=1024,
        )
    )
    assert model.begin_call(
        "call-1",
        "shell",
        "tool.run",
        {"token": "secret", "path": "/tmp"},
        "trace-1",
        100,
    )
    assert model.append_stdout("call-1", "token=secret visible output")
    assert model.set_result("call-1", {"password": "secret"})
    assert model.finish_call("call-1", ToolCallStatus.SUCCEEDED, 135)
    selected = model.call("call-1")
    assert selected is not None
    assert selected.command_address == "command:tool.run"
    assert selected.arguments_redacted
    assert selected.arguments["token"] == "***REDACTED***"  # type: ignore[index]
    assert "***REDACTED***" in selected.stdout
    assert model.duration_ms(selected, 999) == 35
    assert not model.finish_call("call-1", ToolCallStatus.FAILED, 140)

    assert model.begin_call("call-2", "read", "file.read", {}, "trace-2", 200)
    assert model.begin_call("call-3", "write", "file.write", {}, "trace-3", 300)
    assert model.call("call-1") is None
    assert model.inspect()["dropped_calls"] == 1


# Covers AVUI-AGT-021: tool-call events traverse the generic bounded
# adapter and surface gap/drop loss accounting visibly.
def test_stream_uses_generic_bounded_adapter_and_surfaces_loss() -> None:
    model = AgentToolInspectorModel()
    stream = AgentToolInspectorStream(model, capacity=3)
    stream.feed_event(
        {
            "sequence": 1,
            "kind": "started",
            "call_id": "call-1",
            "tool_name": "shell",
            "command_address": "tool.run",
            "arguments": {"auth": "hidden"},
            "trace_id": "trace-1",
            "monotonic_ms": 10,
        }
    )
    assert stream.drain() == 1
    stream.feed_event(
        {"sequence": 3, "kind": "stdout", "call_id": "call-1", "text": "hello"}
    )
    stream.feed_event(
        {
            "sequence": 4,
            "kind": "succeeded",
            "call_id": "call-1",
            "monotonic_ms": 20,
        }
    )
    stream.finish()
    assert model.call("call-1").status is ToolCallStatus.SUCCEEDED  # type: ignore[union-attr]
    inspected = model.inspect()
    assert inspected["sequence_gaps"] == inspected["missing_sequences"] == 1

    flooded_model = AgentToolInspectorModel()
    flooded = AgentToolInspectorStream(flooded_model, capacity=2)
    for sequence in range(1, 6):
        flooded.feed_event(
            {"sequence": sequence, "kind": "stdout", "call_id": "missing", "text": "x"}
        )
    assert flooded_model.inspect()["stream_dropped"] == 3


def test_commands_recheck_host_capabilities_and_toggle_detail() -> None:
    clock = VirtualClock()
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "agent-tool-inspector-test")
    commands = CommandRegistry(emitter)
    actions = Actions()
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            command_registry=commands,
            tool_action_service=actions,
        )
    )
    inspector = AgentToolInspector(WidgetConfig("tools"))
    assert inspector.model.begin_call("call-1", "shell", "tool.run", {}, "trace-1", 0)
    tree.mount_root(inspector)
    queue.drain()
    context = CommandContext(target=inspector)

    assert commands.is_enabled("tool.cancel", context)
    checks = actions.cancel_checks
    result = commands.invoke("tool.cancel", {}, context)
    assert result.status is CommandStatus.COMPLETED
    assert actions.cancel_checks > checks
    assert actions.cancellations == 1

    assert inspector.model.finish_call("call-1", ToolCallStatus.FAILED, 25)
    assert commands.is_enabled("tool.retry", context)
    assert commands.invoke("tool.retry", {}, context).status is CommandStatus.COMPLETED
    assert actions.retries == 1
    assert commands.invoke("tool.detail.toggle", {}, context).value == {"open": True}
    assert inspector.detail_open
    assert inspector.inspect()["accessibility"]["role"] == "table"


def test_builtin_registration_is_focusable_and_constructible() -> None:
    registry = WidgetRegistry()
    assert register_agent_profile_widgets(registry).ok
    metadata = registry.lookup("agent-tool-inspector")
    assert metadata is not None and metadata.focusable
    assert isinstance(
        registry.create("agent-tool-inspector", WidgetConfig("created")),
        AgentToolInspector,
    )


def test_dispose_detaches_model_observer_after_hostile_removal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = AgentToolInspectorModel()
    inspector = AgentToolInspector(WidgetConfig("tools"), model)
    queue = RuntimeQueue()
    tree = WidgetTree(WidgetTreeConfig(queue))
    tree.mount_root(inspector)
    queue.drain()
    assert inspector._observer in model._observers
    remove_observer = model.remove_observer
    removals = 0

    def hostile_remove(identifier: int) -> bool:
        nonlocal removals
        removals += 1
        remove_observer(identifier)
        raise RuntimeError("tool observer cleanup failed")

    monkeypatch.setattr(model, "remove_observer", hostile_remove)
    with pytest.raises(BaseExceptionGroup, match="widget shutdown cleanup failed"):
        tree.shutdown_unmount_all()

    assert removals == 1
    assert inspector._observer == 0
    assert model._observers == {}
    assert inspector.lifecycle is Lifecycle.DISPOSED
    assert model.begin_call("late", "tool", "tool.run", {}, "trace", 0)


def test_unmount_attempts_timer_and_every_handler_after_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = VirtualClock()
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    emitter = EventEmitter(lambda: 1, clock, "tool-cleanup")
    commands = CommandRegistry(emitter)
    router = EventRouter(emitter, commands)
    inspector = AgentToolInspector(WidgetConfig("tools"))
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            command_registry=commands,
            router=router,
            tool_action_service=Actions(),
        )
    )
    tree.mount_root(inspector)
    queue.drain()
    handlers = tuple(inspector._handlers)
    child_command_handlers = (
        *inspector.table._command_handlers,
        *inspector.detail._command_handlers,
    )
    child_router_handlers = (
        *inspector.table._router_handlers,
        *inspector.detail._router_handlers,
    )
    timer = inspector._duration_timer
    assert handlers and child_command_handlers and child_router_handlers
    assert timer is not None
    cancel = scheduler.cancel
    remove_handler = commands.remove_handler
    remove_router_handler = router.remove_handler
    calls: list[str] = []

    def hostile_cancel(identifier: int) -> bool:
        calls.append(f"timer:{identifier}")
        cancel(identifier)
        raise RuntimeError("duration timer cleanup failed")

    def hostile_handler(identifier: int) -> bool:
        calls.append(f"handler:{identifier}")
        remove_handler(identifier)
        raise ValueError(f"tool handler {identifier} cleanup failed")

    def hostile_router_handler(identifier: int) -> bool:
        calls.append(f"router:{identifier}")
        remove_router_handler(identifier)
        raise LookupError(f"router handler {identifier} cleanup failed")

    monkeypatch.setattr(scheduler, "cancel", hostile_cancel)
    monkeypatch.setattr(commands, "remove_handler", hostile_handler)
    monkeypatch.setattr(router, "remove_handler", hostile_router_handler)
    with pytest.raises(BaseExceptionGroup, match="widget shutdown cleanup failed"):
        tree.shutdown_unmount_all()

    expected_calls = [
        f"timer:{timer}",
        *(f"handler:{identifier}" for identifier in handlers),
    ]
    assert [call for call in calls if call in expected_calls] == expected_calls
    assert inspector._duration_timer is None
    assert inspector._scheduler is None
    assert inspector._commands is None
    assert inspector._actions is None
    assert inspector._handlers == []
    assert commands._handlers == []
    assert router._handlers == []
    assert inspector.table._command_handlers == []
    assert inspector.table._router_handlers == []
    assert inspector.table._commands is None
    assert inspector.table._router is None
    assert inspector.table._model_subscription == 0
    assert inspector.detail._command_handlers == []
    assert inspector.detail._router_handlers == []
    assert inspector.detail._commands is None
    assert inspector.detail._router is None
    assert inspector.detail._buffer_observer == 0
    assert all(f"handler:{identifier}" in calls for identifier in child_command_handlers)
    assert all(f"router:{identifier}" in calls for identifier in child_router_handlers)
    assert inspector.model._observers == {}
    assert inspector.lifecycle is Lifecycle.DISPOSED
