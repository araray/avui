from __future__ import annotations

from dataclasses import dataclass

from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandExposure,
    CommandExposureKind,
    CommandRegistry,
    CommandResult,
    CommandStatus,
    HandlerTier,
)
from avui.runtime import Event, EventEmitter, VirtualClock


@dataclass
class Target:
    identifier: str
    redacts_text_input: bool = False


class Harness:
    def __init__(self) -> None:
        self.clock = VirtualClock()
        self.seq = 0
        self.events: list[Event] = []

        def next_seq() -> int:
            self.seq += 1
            return self.seq

        self.registry = CommandRegistry(
            EventEmitter(next_seq, self.clock, "command-router")
        )
        self.registry.set_event_sink(self.events.append)
        self.target = Target("ok")

    def context(self) -> CommandContext:
        return CommandContext(target=self.target, view_id="main", scope_id="main")


def test_command_registration_argument_validation_and_precedence() -> None:
    harness = Harness()
    registry = harness.registry
    assert registry.register_command(
        "table.sort",
        "Sort",
        (
            ArgField("column", ArgKind.STRING, required=True),
            ArgField("ascending", ArgKind.BOOLEAN),
        ),
    )
    assert not registry.register_command("table.sort", "Duplicate")
    assert not registry.register_command("noNamespace", "Invalid")

    fired: list[str] = []
    registry.add_handler(
        "table.sort",
        HandlerTier.WIDGET_LOCAL,
        "ok",
        None,
        lambda _context: fired.append("widget") or CommandResult.completed(),
    )
    registry.add_handler(
        "table.sort",
        HandlerTier.APPLICATION,
        "",
        None,
        lambda _context: fired.append("app") or CommandResult.completed(),
    )
    assert (
        registry.invoke(
            "table.sort", {"column": "name", "ascending": False}, harness.context()
        ).status
        is CommandStatus.COMPLETED
    )
    assert fired == ["app"]
    assert (
        registry.invoke("table.sort", {"ascending": True}, harness.context()).status
        is CommandStatus.FAILED
    )
    assert harness.events[-1].type == "command.failed"
    assert (
        registry.invoke("table.sort", {"column": 3}, harness.context()).status
        is CommandStatus.FAILED
    )
    assert (
        registry.invoke(
            "table.sort", {"column": "x", "bogus": 1}, harness.context()
        ).status
        is CommandStatus.FAILED
    )


def test_enablement_queries_do_not_execute_handlers() -> None:
    harness = Harness()
    registry = harness.registry
    assert registry.register_command("view.next", "Next view")
    predicate_calls = 0
    handler_calls = 0

    def enabled(_context: CommandContext) -> bool:
        nonlocal predicate_calls
        predicate_calls += 1
        return False

    def handler(_context: CommandContext) -> CommandResult:
        nonlocal handler_calls
        handler_calls += 1
        return CommandResult.completed()

    registry.add_handler(
        "view.next",
        HandlerTier.APPLICATION,
        "",
        enabled,
        handler,
        lambda _context: "missing capability network.http",
    )
    enablement = registry.query_enablement("view.next", harness.context())
    assert not enablement.enabled
    assert enablement.reason == "missing capability network.http"
    assert predicate_calls == 1 and handler_calls == 0
    assert (
        registry.invoke("view.next", None, harness.context()).status
        is CommandStatus.DISABLED
    )
    assert handler_calls == 0 and not harness.events
    assert (
        registry.query_enablement("missing.command", harness.context()).reason
        == "unregistered command 'missing.command'"
    )
    assert registry.register_command("view.only", "View only")
    registry.add_handler(
        "view.only",
        HandlerTier.VIEW_SCOPE,
        "main",
        None,
        lambda _context: CommandResult.completed(),
    )
    other = CommandContext(
        target=harness.target, view_id="settings", scope_id="settings"
    )
    assert registry.query_enablement("view.only", other).reason == "wrong focus scope"


def test_aliases_merge_override_target_validate_and_detect_cycles() -> None:
    harness = Harness()
    registry = harness.registry
    assert registry.register_command(
        "app.capture",
        "Capture",
        (
            ArgField("message", ArgKind.STRING, required=True),
            ArgField("count", ArgKind.INTEGER),
        ),
    )
    received: list[CommandContext] = []
    registry.add_handler(
        "app.capture",
        HandlerTier.WIDGET_LOCAL,
        "ok",
        None,
        lambda context: received.append(context) or CommandResult.completed(),
    )
    assert registry.register_alias(
        "capture-now",
        "app.capture",
        {"message": "fixed"},
        lambda: harness.target,
    )
    assert registry.validate_alias("capture-now") == (True, "")
    assert (
        registry.invoke("capture-now", {"count": 2}, CommandContext()).status
        is CommandStatus.COMPLETED
    )
    assert received[0].args == {"message": "fixed", "count": 2}
    assert received[0].target is harness.target
    assert [event.payload["command"] for event in harness.events] == [
        "capture-now",
        "capture-now",
    ]

    assert registry.register_alias("cycle-a", "cycle-b")
    assert registry.register_alias("cycle-b", "cycle-a")
    valid, error = registry.validate_alias("cycle-a")
    assert not valid and "cycle" in error


def test_command_records_redact_but_handlers_receive_original_values() -> None:
    harness = Harness()
    registry = harness.registry
    assert registry.register_command(
        "text.insert",
        "Insert",
        (
            ArgField("text", ArgKind.STRING, required=True, sensitive=True),
            ArgField("source", ArgKind.STRING),
        ),
    )
    received: list[dict[str, object]] = []
    registry.add_handler(
        "text.insert",
        HandlerTier.APPLICATION,
        "",
        None,
        lambda context: received.append(context.args) or CommandResult.completed(),
    )
    result = registry.invoke(
        "text.insert",
        {"text": "secret", "source": "keyboard"},
        harness.context(),
    )
    assert result.status is CommandStatus.COMPLETED
    assert received == [{"text": "secret", "source": "keyboard"}]
    assert harness.events[0].payload["args"] == {
        "text": "[REDACTED]",
        "source": "keyboard",
    }


def test_async_lifecycle_observers_completion_cancellation_and_exceptions() -> None:
    harness = Harness()
    registry = harness.registry
    assert registry.register_command("provider.refresh", "Refresh")
    registry.add_handler(
        "provider.refresh",
        HandlerTier.APPLICATION,
        "",
        None,
        lambda _context: CommandResult.pending(),
    )
    observed: list[str] = []
    observer = registry.add_observer(lambda event: observed.append(event.type))
    pending = registry.invoke("provider.refresh", None, harness.context())
    assert pending.status is CommandStatus.PENDING
    assert registry.pending_count == 1
    assert registry.complete(
        pending.correlation_id, CommandResult.completed({"rows": 3})
    )
    assert harness.events[-1].payload["result"] == {"rows": 3}
    second = registry.invoke("provider.refresh", None, harness.context())
    assert registry.cancel(second.correlation_id, "user aborted")
    assert harness.events[-1].type == "command.cancelled"
    assert observed == [
        "command.invoked",
        "command.completed",
        "command.invoked",
        "command.cancelled",
    ]
    assert registry.remove_observer(observer)
    assert not registry.remove_observer(observer)

    assert registry.register_command("app.crash", "Crash")

    def crash(_context: CommandContext) -> CommandResult:
        raise RuntimeError("handler blew up")

    registry.add_handler("app.crash", HandlerTier.APPLICATION, "", None, crash)
    failed = registry.invoke("app.crash", None, harness.context())
    assert failed.status is CommandStatus.FAILED
    assert failed.error == "handler blew up"
    assert harness.events[-1].type == "command.failed"


def test_event_sink_can_detach_itself_safely() -> None:
    harness = Harness()
    registry = harness.registry
    assert registry.register_command("app.quit", "Quit")
    registry.add_handler(
        "app.quit",
        HandlerTier.APPLICATION,
        "",
        None,
        lambda _context: CommandResult.completed(),
    )
    calls = 0

    def sink(_event: Event) -> None:
        nonlocal calls
        registry.set_event_sink(None)
        calls += 1

    registry.set_event_sink(sink)
    assert (
        registry.invoke("app.quit", None, harness.context()).status
        is CommandStatus.COMPLETED
    )
    assert calls == 1


def test_lifecycle_observer_delivery_uses_a_stable_snapshot() -> None:
    harness = Harness()
    registry = harness.registry
    assert registry.register_command("app.quit", "Quit")
    registry.add_handler(
        "app.quit",
        HandlerTier.APPLICATION,
        "",
        None,
        lambda _context: CommandResult.completed(),
    )

    try:
        registry.add_observer(None)  # type: ignore[arg-type]
    except TypeError as error:
        assert "observer must be callable" in str(error)
    else:
        raise AssertionError("empty command observer was accepted")

    second_events: list[str] = []
    late_events: list[str] = []
    second = 0

    def first(event: Event) -> None:
        if event.type == "command.invoked":
            assert registry.remove_observer(second)
            registry.add_observer(lambda late: late_events.append(late.type))

    registry.add_observer(first)
    second = registry.add_observer(lambda event: second_events.append(event.type))
    assert (
        registry.invoke("app.quit", None, harness.context()).status
        is CommandStatus.COMPLETED
    )
    assert second_events == ["command.invoked"]
    assert late_events == ["command.completed"]


def test_invocation_owns_a_stable_handler_snapshot() -> None:
    harness = Harness()
    registry = harness.registry
    assert registry.register_command("app.quit", "Quit")
    try:
        registry.add_handler(
            "app.quit",
            HandlerTier.APPLICATION,
            "",
            None,
            None,  # type: ignore[arg-type]
        )
    except TypeError as error:
        assert "handler must be callable" in str(error)
    else:
        raise AssertionError("empty command handler was accepted")

    calls = 0

    def execute(_context: CommandContext) -> CommandResult:
        nonlocal calls
        calls += 1
        return CommandResult.completed()

    handler = registry.add_handler(
        "app.quit", HandlerTier.APPLICATION, "", None, execute
    )

    def detach(event: Event) -> None:
        if event.type == "command.invoked":
            assert registry.remove_handler(handler)

    registry.add_observer(detach)
    assert (
        registry.invoke("app.quit", None, harness.context()).status
        is CommandStatus.COMPLETED
    )
    assert calls == 1
    assert (
        registry.invoke("app.quit", None, harness.context()).status
        is CommandStatus.DISABLED
    )


def test_agent_exposure_is_explicit_typed_and_admission_safe() -> None:
    harness = Harness()
    registry = harness.registry
    assert registry.register_command(
        "app.search",
        "Search",
        (
            ArgField("query", ArgKind.STRING, required=True, sensitive=True),
            ArgField("limit", ArgKind.INTEGER),
        ),
        CommandExposure.safe(),
    )
    assert registry.register_alias(
        "search-now",
        "app.search",
        {"limit": 5},
        title="Search now",
        exposure=CommandExposure.provider("search-provider"),
    )

    safe = registry.prepare_agent_invocation(
        "app.search", {"query": "private", "limit": 2}
    )
    assert safe.exposure.kind is CommandExposureKind.SAFE
    assert safe.effective_args == {"query": "private", "limit": 2}
    assert safe.redacted_args == {"query": "[REDACTED]", "limit": 2}

    provider = registry.prepare_agent_invocation("search-now", {"query": "private"})
    assert provider.exposure == CommandExposure.provider("search-provider")
    assert provider.effective_args == {"query": "private", "limit": 5}
    assert provider.redacted_args == {"query": "[REDACTED]", "limit": 5}

    assert registry.register_command("app.local", "Local")
    try:
        registry.prepare_agent_invocation("app.local", None)
    except ValueError as error:
        assert "not agent-exposable" in str(error)
    else:
        raise AssertionError("local command was agent-exposable")
    assert registry.set_agent_exposure("app.local", CommandExposure.safe())
    assert registry.prepare_agent_invocation("app.local", None).effective_args == {}
    assert not registry.set_agent_exposure("missing.command", CommandExposure.safe())


def test_local_invocation_plan_adds_alias_capabilities_and_redacts() -> None:
    harness = Harness()
    registry = harness.registry
    assert registry.register_command(
        "process.run",
        "Run process",
        (ArgField("token", ArgKind.STRING, sensitive=True),),
        capabilities=("process.execute",),
    )
    assert registry.register_alias(
        "run-networked",
        "process.run",
        capabilities=("network.http",),
    )
    plan = registry.prepare_invocation("run-networked", {"token": "private"})
    assert plan.effective_args == {"token": "private"}
    assert plan.redacted_args == {"token": "[REDACTED]"}
    assert plan.capabilities == ("network.http", "process.execute")
    assert not registry.register_command(
        "process.bad", "Bad", capabilities=("Process.Execute",)
    )
    assert not registry.register_alias(
        "bad-capability", "process.run", capabilities=("network.http",) * 2
    )


def test_pending_observer_receives_exactly_one_terminal_result() -> None:
    harness = Harness()
    registry = harness.registry
    assert registry.register_command("app.async", "Async")
    registry.add_handler(
        "app.async",
        HandlerTier.APPLICATION,
        "",
        None,
        lambda _context: CommandResult.pending(),
    )
    observed: list[CommandResult] = []
    pending = registry.invoke("app.async", None, harness.context())
    assert registry.observe_pending(pending.correlation_id, observed.append)
    assert not registry.observe_pending(pending.correlation_id, observed.append)
    assert registry.complete(
        pending.correlation_id, CommandResult.completed({"done": True})
    )
    assert observed == [
        CommandResult(
            CommandStatus.COMPLETED,
            {"done": True},
            correlation_id=pending.correlation_id,
        )
    ]

    cancelled = registry.invoke("app.async", None, harness.context())
    assert registry.observe_pending(cancelled.correlation_id, observed.append)
    assert registry.cancel(cancelled.correlation_id, "stopped")
    assert observed[-1] == CommandResult(
        CommandStatus.CANCELLED,
        error="stopped",
        correlation_id=cancelled.correlation_id,
    )
