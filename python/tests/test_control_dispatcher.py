from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic
import json
from pathlib import Path
from collections.abc import Generator

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
import pytest

from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandExposure,
    CommandRegistry,
    CommandResult,
    HandlerTier,
)

from avui.control import (
    ApprovalOrigin,
    ApprovalOriginKind,
    ApprovalRegistry,
    ApprovalRequest,
    ApprovalRisk,
    ApprovalScope,
    ApprovalVerdict,
    AuditLog,
    AuthorizationResult,
    CapabilityGrant,
    CapabilityPolicyDecision,
    CapabilityPolicyEngine,
    CapabilityPolicyRequest,
    ControlDispatcher,
    ControlEnvelope,
    ControlEnvelopeError,
    ControlErrorCode,
    ControlOutcome,
    RuntimeControlObjectResolver,
    RuntimeSnapshotRecord,
    ClientIdentity,
    GrantId,
    RememberedPolicyRegistry,
    SessionAdapter,
    SessionRegistry,
    SessionState,
)
from avui.runtime import (
    SHUTDOWN_STEPS,
    AppState,
    Application,
    EventEmitter,
    Lane,
    Message,
    PostResult,
    VirtualClock,
    lane_capacity,
)
from avui.core import Availability, Visibility
from avui.data import (
    BindingContext,
    BindingDeclaration,
    BindingDirection,
    BindingEngine,
    ColumnMeta,
    KeyedListModel,
    MergePolicy,
    ModelRegistry,
    ObjectModel,
    ProviderConfig,
    ProviderManager,
    StaticProvider,
    TableModel,
    TreeModel,
)
from avui.focus import FocusManager, ScopeConfig
from avui.events import EventRouter
from avui.tags import Provenance, SelectionManager, SelectionMode, TagIndex
from avui.widget import (
    Property,
    PropertyDeclaration,
    Widget,
    WidgetConfig,
    WidgetTree,
    WidgetTreeConfig,
)
from avui.widgets import (
    ListSelectionMode,
    ListView,
    ScrollView,
    Table,
    TableSelectionMode,
    TextArea,
    TextInput,
    TextLocation,
    TextView,
    TextWrap,
    TreeView,
)
from avui.widgets.table import LazyTableModel

ROOT = Path(__file__).resolve().parents[2]


def _envelope(
    method: str,
    target: str,
    arguments: dict[str, object] | None = None,
    *,
    identifier: str = "request-1",
    timeout_ms: int | None = None,
    session_id: str | None = None,
    capability_token: str | None = None,
    cancellation_token: str | None = None,
    idempotency_key: str | None = None,
) -> ControlEnvelope:
    document: dict[str, object] = {
        "envelope": "avui.control/v1",
        "id": identifier,
        "method": method,
        "target": target,
        "arguments": arguments or {},
        "traceId": f"trace-{identifier}",
    }
    if timeout_ms is not None:
        document["timeoutMs"] = timeout_ms
    if session_id is not None:
        document["sessionId"] = session_id
    if capability_token is not None:
        document["capabilityToken"] = capability_token
    if cancellation_token is not None:
        document["cancellationToken"] = cancellation_token
    if idempotency_key is not None:
        document["idempotencyKey"] = idempotency_key
    return ControlEnvelope.from_json(document)


class RuntimeFixture:
    def __init__(self) -> None:
        self.clock = VirtualClock()
        self.application = Application("demo", self.clock)
        self.application.views.add("main")
        self.application.views.add("metrics")
        self.providers = ProviderManager(self.application)
        self.models = ModelRegistry(self.application)
        self.bindings = BindingEngine(
            self.application,
            BindingContext(self.providers, self.models, None),
        )
        self.event_sequence = 0

        def next_event_sequence() -> int:
            self.event_sequence += 1
            return self.event_sequence

        self.emitter = EventEmitter(next_event_sequence, self.clock, "control-test")
        self.commands = CommandRegistry(self.emitter)
        self.focus = FocusManager(self.emitter)
        self.router = EventRouter(self.emitter, self.commands)
        self.router.set_focus_manager(self.focus)
        self.tree = WidgetTree(
            WidgetTreeConfig(
                self.application.queue,
                address_prefix="avui://app/demo/view/main/widget/",
                focus_manager=self.focus,
                router=self.router,
            )
        )
        root = Widget(WidgetConfig("root", type_name="Stack"))
        root.set_focusable(True)
        child = Widget(WidgetConfig("child", type_name="Label"))
        child.set_focusable(True)
        self.child_text = Property(
            child.properties,
            "text",
            PropertyDeclaration(str, "ready", normalize=lambda value: f"[{value}]"),
        )
        root.add_child(child)
        self.tree.mount_root(root)
        self.application.queue.drain(4096)
        self.diagnostics: list[str] = []
        self.snapshots: list[RuntimeSnapshotRecord] = []
        self.audit = AuditLog(timestamp_factory=lambda: "2026-09-01T10:14:03.512Z")
        self.approvals = ApprovalRegistry(
            "avui://app/demo",
            self.application.scheduler,
            self.emitter,
            audit=self.audit,
        )
        self.sessions = SessionRegistry(
            "avui://app/demo",
            self.application.scheduler,
            self.emitter,
            approvals=self.approvals,
            audit=self.audit,
        )
        self.resolver = RuntimeControlObjectResolver(
            self.application,
            self.tree,
            "main",
            providers=self.providers,
            models=self.models,
            bindings=self.bindings,
            commands=self.commands,
            approvals=self.approvals,
            sessions=self.sessions,
            diagnostics=self.diagnostics,
            snapshots=self.snapshots,
        )
        self.dispatcher = ControlDispatcher(
            self.application.queue,
            self.application.scheduler,
            self.resolver,
            self.sessions,
            self.approvals,
            self.audit,
        )

    def close(self) -> None:
        self.dispatcher.close()
        self.bindings.close()
        self.models.close()
        self.providers.shutdown()
        self.sessions.close()
        self.approvals.close()
        self.audit.close()
        self.child_text.close()
        self.tree.close()
        self.application.queue.drain(4096)


@pytest.fixture
def runtime() -> Generator[RuntimeFixture, None, None]:
    selected = RuntimeFixture()
    try:
        yield selected
    finally:
        selected.close()


def test_introspection_schema_is_packaged_and_results_validate(
    runtime: RuntimeFixture,
) -> None:
    published = (ROOT / "schemas/avui.control.introspection.v1.schema.json").read_text(
        encoding="utf-8"
    )
    packaged = (
        ROOT / "python/avui/schemas/avui.control.introspection.v1.schema.json"
    ).read_text(encoding="utf-8")
    assert packaged == published
    schema = json.loads(published)
    Draft202012Validator.check_schema(schema)

    outcomes: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope("inspect", "avui://app/demo"), outcomes.append
    )
    assert outcomes == []
    assert runtime.application.queue.drain(4096) == 1
    result = outcomes[0].to_json()["result"]
    Draft202012Validator(schema["$defs"]["InspectionReport"]).validate(result)
    assert result == {
        "class": "app",
        "id": "demo",
        "summary": "application demo [CREATED]",
        "childAddresses": [
            "avui://app/demo/semantree/main",
            "avui://app/demo/view/main",
            "avui://app/demo/view/metrics",
        ],
    }


def test_model_export_writes_all_and_visible_projections_with_audit(
    runtime: RuntimeFixture, tmp_path: Path
) -> None:
    model = runtime.models.add(
        TableModel(
            "jobs",
            "id",
            (
                ColumnMeta("id", "int"),
                ColumnMeta("name", "string"),
                ColumnMeta("status", "string"),
            ),
        )
    )
    assert isinstance(model, TableModel)
    model.apply_merge(
        [
            {"id": 1, "name": "compile", "status": "running"},
            {"id": 2, "name": "test", "status": "done"},
        ],
        MergePolicy.REPLACE,
    )
    table = Table(WidgetConfig("jobs-table", type_name="table"), model)
    table.set_filter("running")
    runtime.tree.mount_root(table)
    runtime.application.queue.drain(4096)

    def export(arguments: dict[str, object], identifier: str) -> ControlOutcome:
        completed = Event()
        outcomes: list[ControlOutcome] = []

        def finish(outcome: ControlOutcome) -> None:
            outcomes.append(outcome)
            completed.set()

        assert runtime.dispatcher.submit(
            _envelope(
                "model.export",
                model.address,
                arguments,
                identifier=identifier,
                session_id="internal",
                capability_token="internal",
            ),
            finish,
        )
        deadline = monotonic() + 15
        while not completed.is_set() and monotonic() < deadline:
            runtime.application.queue.drain(4096)
            completed.wait(0.005)
        runtime.application.queue.drain(4096)
        assert completed.is_set(), identifier
        return outcomes[0]

    all_path = tmp_path / "all.jsonl"
    all_outcome = export(
        {
            "format": "jsonl",
            "destination": str(all_path),
            "scope": "export-all",
            "force": False,
        },
        "export-all",
    )
    assert all_outcome.ok
    assert all_outcome.result is not None
    assert all_outcome.result["rowCount"] == 2
    assert len(all_path.read_text(encoding="utf-8").splitlines()) == 2

    visible_path = tmp_path / "visible.csv"
    visible_outcome = export(
        {
            "format": "csv",
            "destination": str(visible_path),
            "scope": "export-what-I-see",
            "force": False,
            "presentation": table.address,
        },
        "export-visible",
    )
    assert visible_outcome.ok
    assert visible_outcome.result is not None
    assert visible_outcome.result["rowCount"] == 1
    visible = visible_path.read_text(encoding="utf-8")
    assert "compile" in visible
    assert "test" not in visible
    export_audit = next(
        record
        for record in runtime.audit.records
        if record.trace_id == "trace-export-visible" and record.event == "data.export"
    )
    assert export_audit.target == model.address
    assert export_audit.status == "succeeded"


def test_model_export_writes_visible_window_for_lazy_table(
    runtime: RuntimeFixture, tmp_path: Path
) -> None:
    model = runtime.models.add(
        LazyTableModel(
            "lazy-jobs",
            "id",
            (
                ColumnMeta("id", "int"),
                ColumnMeta("name", "string"),
                ColumnMeta("status", "string"),
            ),
            6,
            lambda row: {
                "id": row + 1,
                "name": f"job-{row + 1}",
                "status": "running" if row % 2 == 0 else "done",
            },
            lambda row: row + 1,
            lambda key: (
                key - 1 if isinstance(key, int) and 1 <= key <= 6 else None
            ),
        )
    )
    table = Table(WidgetConfig("lazy-jobs-table", type_name="table"), model)
    runtime.tree.mount_root(table)
    runtime.application.queue.drain(4096)

    destination = tmp_path / "lazy-visible.json"
    completed = Event()
    outcomes: list[ControlOutcome] = []

    def finish(outcome: ControlOutcome) -> None:
        outcomes.append(outcome)
        completed.set()

    assert runtime.dispatcher.submit(
        _envelope(
            "model.export",
            model.address,
            {
                "format": "json",
                "destination": str(destination),
                "scope": "export-what-I-see",
                "force": False,
                "presentation": table.address,
            },
            identifier="export-lazy-visible",
            session_id="internal",
            capability_token="internal",
        ),
        finish,
    )
    runtime.application.queue.drain(4096)
    assert completed.wait(5)
    outcome = outcomes[0]
    assert outcome.ok
    assert outcome.result is not None
    assert outcome.result["rowCount"] == 6
    assert json.loads(destination.read_text(encoding="utf-8")) == [
        {
            "id": index,
            "name": f"job-{index}",
            "status": "running" if index % 2 == 1 else "done",
        }
        for index in range(1, 7)
    ]
    lazy_audit = next(
        record
        for record in runtime.audit.records
        if record.trace_id == "trace-export-lazy-visible"
        and record.event == "data.export"
    )
    assert lazy_audit.target == model.address
    assert lazy_audit.status == "succeeded"


def test_model_export_rejects_ambiguous_visible_scope(
    runtime: RuntimeFixture, tmp_path: Path
) -> None:
    model = runtime.models.add(ObjectModel("settings", {"mode": "safe"}))
    with pytest.raises(ControlEnvelopeError, match="explicit presentation"):
        runtime.dispatcher.submit(
            _envelope(
                "model.export",
                model.address,
                {
                    "format": "json",
                    "destination": str(tmp_path / "settings.json"),
                    "scope": "export-what-I-see",
                    "force": False,
                },
                session_id="internal",
                capability_token="internal",
            ),
            lambda _outcome: None,
        )


def test_command_invoke_uses_typed_router_and_rejects_local_exposure(
    runtime: RuntimeFixture,
) -> None:
    assert runtime.commands.register_command(
        "app.greet",
        "Greet",
        (
            ArgField("name", ArgKind.STRING, required=True),
            ArgField("secret", ArgKind.STRING, sensitive=True),
        ),
        CommandExposure.safe(),
    )
    calls = 0

    def greet(context: CommandContext) -> CommandResult:
        nonlocal calls
        calls += 1
        assert context.view_id == "main"
        assert context.trace_id == "trace-command-greet"
        args = context.args
        assert args["secret"] == "hidden"
        return CommandResult.completed({"message": f"hello {args['name']}"})

    runtime.commands.add_handler("app.greet", HandlerTier.APPLICATION, "", None, greet)
    outcomes: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "command.invoke",
            "avui://app/demo/command/app.greet",
            {"name": "Ada", "secret": "hidden"},
            identifier="command-greet",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[0].to_json()["result"] == {
        "status": "completed",
        "correlationId": "trace-command-greet",
        "value": {"message": "hello Ada"},
        "diagnostic": None,
    }
    assert calls == 1
    invoked = next(
        record
        for record in runtime.audit.records
        if record.trace_id == "trace-command-greet"
        and record.event == "operation.invoke"
    )
    assert "arguments.secret" in invoked.redaction_fields

    assert runtime.commands.register_command("app.local", "Local")
    with pytest.raises(ControlEnvelopeError):
        runtime.dispatcher.submit(
            _envelope(
                "command.invoke",
                "avui://app/demo/command/app.local",
                identifier="command-local",
                session_id="internal",
                capability_token="internal",
            ),
            lambda _outcome: None,
        )


def test_command_invoke_deduplicates_retries_and_cancels(
    runtime: RuntimeFixture,
) -> None:
    assert runtime.commands.register_command(
        "app.slow",
        "Slow",
        (ArgField("value", ArgKind.INTEGER, required=True),),
        CommandExposure.safe(),
    )
    calls = 0

    def pending(_context: CommandContext) -> CommandResult:
        nonlocal calls
        calls += 1
        return CommandResult.pending()

    runtime.commands.add_handler("app.slow", HandlerTier.APPLICATION, "", None, pending)
    first: list[ControlOutcome] = []
    second: list[ControlOutcome] = []
    for identifier, output, cancellation in (
        ("slow-first", first, "cancel-slow"),
        ("slow-second", second, None),
    ):
        assert runtime.dispatcher.submit(
            _envelope(
                "command.invoke",
                "avui://app/demo/command/app.slow",
                {"value": 7},
                identifier=identifier,
                session_id="internal",
                capability_token="internal",
                cancellation_token=cancellation,
                idempotency_key="retry-slow",
            ),
            output.append,
        )
    runtime.application.queue.drain(4096)
    assert calls == 1
    assert not first and not second
    assert runtime.commands.complete(
        "trace-slow-first", CommandResult.completed({"done": True})
    )
    runtime.application.queue.drain(4096)
    assert first[0].to_json()["result"]["value"] == {"done": True}
    assert second[0].to_json()["result"]["correlationId"] == "trace-slow-first"

    cached: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "command.invoke",
            "avui://app/demo/command/app.slow",
            {"value": 7},
            identifier="slow-third",
            session_id="internal",
            capability_token="internal",
            idempotency_key="retry-slow",
        ),
        cached.append,
    )
    runtime.application.queue.drain(4096)
    assert cached and calls == 1

    conflict: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "command.invoke",
            "avui://app/demo/command/app.slow",
            {"value": 8},
            identifier="slow-conflict",
            session_id="internal",
            capability_token="internal",
            idempotency_key="retry-slow",
        ),
        conflict.append,
    )
    runtime.application.queue.drain(4096)
    assert conflict[0].error is not None
    assert conflict[0].error.code is ControlErrorCode.VALIDATION_FAILED

    cancelled: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "command.invoke",
            "avui://app/demo/command/app.slow",
            {"value": 9},
            identifier="slow-cancel",
            session_id="internal",
            capability_token="internal",
            cancellation_token="cancel-now",
        ),
        cancelled.append,
    )
    runtime.application.queue.drain(4096)
    assert runtime.dispatcher.cancel("cancel-now")
    runtime.application.queue.drain(4096)
    assert cancelled[0].error is not None
    assert cancelled[0].error.code is ControlErrorCode.OPERATION_CANCELLED
    assert runtime.commands.pending_count == 0

    timed_out: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "command.invoke",
            "avui://app/demo/command/app.slow",
            {"value": 10},
            identifier="slow-timeout",
            timeout_ms=1_000,
            session_id="internal",
            capability_token="internal",
            cancellation_token="timeout-command",
        ),
        timed_out.append,
    )
    runtime.application.queue.drain(4096)
    runtime.clock.advance_ms(1_000)
    runtime.application.scheduler.run_due()
    runtime.application.queue.drain(4096)
    assert timed_out[0].error is not None
    assert timed_out[0].error.code is ControlErrorCode.OPERATION_TIMEOUT
    assert runtime.commands.pending_count == 0
    assert runtime.dispatcher.counters.command_timed_out == 1

    closed: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "command.invoke",
            "avui://app/demo/command/app.slow",
            {"value": 11},
            identifier="slow-close",
            session_id="internal",
            capability_token="internal",
        ),
        closed.append,
    )
    runtime.application.queue.drain(4096)
    runtime.dispatcher.close()
    assert closed[0].error is not None
    assert closed[0].error.code is ControlErrorCode.OPERATION_CANCELLED
    assert runtime.commands.pending_count == 0
    assert any(
        record.trace_id == "trace-slow-close"
        and record.event == "operation.result"
        and record.error_code == "operation.cancelled"
        for record in runtime.audit.records
    )


def test_provider_command_requires_consent_and_rechecks_exposure(
    runtime: RuntimeFixture,
) -> None:
    runtime.providers.add(StaticProvider(ProviderConfig("feed"), {"value": 1}))
    assert runtime.commands.register_command(
        "entry.append",
        "Append",
        (ArgField("secret", ArgKind.STRING, required=True, sensitive=True),),
        CommandExposure.provider("feed"),
    )
    calls = 0

    def append(_context: CommandContext) -> CommandResult:
        nonlocal calls
        calls += 1
        return CommandResult.completed({"appended": True})

    runtime.commands.add_handler(
        "entry.append", HandlerTier.APPLICATION, "", None, append
    )
    runtime.sessions.connect(
        "agent-command",
        SessionAdapter.MCP,
        ClientIdentity("agent", "1", "stdio", "same-user"),
        "trace-connect-agent-command",
    )
    runtime.sessions.authenticate("agent-command", "trace-auth-agent-command")
    token = runtime.sessions.activate(
        "agent-command", ("2026-07-28",), (), "trace-active-agent-command"
    ).token.value

    changed: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "command.invoke",
            "avui://app/demo/command/entry.append",
            {"secret": "private"},
            identifier="provider-command-changed",
            session_id="agent-command",
            capability_token=token,
        ),
        changed.append,
    )
    runtime.application.queue.drain(4096)
    assert changed[0].error is not None
    assert changed[0].error.code is ControlErrorCode.CONSENT_REQUIRED
    first_approval = runtime.approvals.find("control-1")
    assert first_approval is not None
    assert first_approval.request.capability == "provider.exec"
    assert first_approval.request.arguments["secret"] == "[REDACTED]"
    assert runtime.commands.set_agent_exposure(
        "entry.append", CommandExposure.local_only()
    )
    runtime.approvals.present("control-1")
    runtime.approvals.decide_operator(
        "control-1", ApprovalVerdict.ALLOW, ApprovalScope.ONCE
    )
    runtime.application.queue.drain(4096)
    assert changed[-1].error is not None
    assert changed[-1].error.code is ControlErrorCode.VALIDATION_FAILED
    assert calls == 0

    assert runtime.commands.set_agent_exposure(
        "entry.append", CommandExposure.provider("feed")
    )
    allowed: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "command.invoke",
            "avui://app/demo/command/entry.append",
            {"secret": "private"},
            identifier="provider-command-allowed",
            session_id="agent-command",
            capability_token=token,
        ),
        allowed.append,
    )
    runtime.application.queue.drain(4096)
    runtime.approvals.present("control-2")
    runtime.approvals.decide_operator(
        "control-2", ApprovalVerdict.ALLOW, ApprovalScope.ONCE
    )
    runtime.application.queue.drain(4096)
    assert allowed[-1].ok
    assert calls == 1


def test_input_inject_routes_normalized_events_and_rejects_partial_scope_escape(
    runtime: RuntimeFixture,
) -> None:
    root = runtime.tree.find("root")
    child = runtime.tree.find("child")
    assert root is not None and child is not None
    runtime.focus.push_scope(ScopeConfig("main", root))
    assert runtime.focus.request_focus(child, "input-test")
    journal: list[object] = []
    runtime.router.set_journal(journal.append)
    batch = {
        "events": [
            {
                "type": "input.key.pressed",
                "payload": {"key": "Enter", "text": None, "repeat": False},
                "modifiers": [],
            },
            {
                "type": "input.text",
                "payload": {"text": "é"},
                "modifiers": [],
            },
            {
                "type": "input.paste",
                "payload": {"text": "ok", "size": 2, "truncated": False},
                "modifiers": [],
            },
            {
                "type": "input.mouse.pressed",
                "payload": {
                    "x": 0,
                    "y": 0,
                    "button": "left",
                    "delta_x": 0,
                    "delta_y": 0,
                    "capture": False,
                },
                "modifiers": [],
            },
            {
                "type": "input.mouse.moved",
                "payload": {
                    "x": 1,
                    "y": 1,
                    "button": "left",
                    "delta_x": 0,
                    "delta_y": 0,
                    "capture": False,
                },
                "modifiers": [],
            },
            {
                "type": "input.mouse.released",
                "payload": {
                    "x": 1,
                    "y": 1,
                    "button": "left",
                    "delta_x": 0,
                    "delta_y": 0,
                    "capture": False,
                },
                "modifiers": [],
            },
            {
                "type": "input.mouse.wheel",
                "payload": {
                    "x": 1,
                    "y": 1,
                    "button": "none",
                    "delta_x": 0,
                    "delta_y": -1,
                    "capture": False,
                },
                "modifiers": [],
            },
        ]
    }
    outcomes: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "input.inject",
            "avui://app/demo/view/main",
            batch,
            identifier="input-batch",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[0].result == {
        "eventsDelivered": 7,
        "target": "avui://app/demo/view/main",
    }
    assert len(journal) >= 7
    assert all(getattr(event, "trace_id") == "trace-input-batch" for event in journal)
    assert any(
        record.trace_id == "trace-input-batch" and record.event == "input.inject"
        for record in runtime.audit.records
    )

    before = len(journal)
    escaped = {
        "events": [
            {
                "type": "input.text",
                "payload": {"text": "x"},
                "modifiers": [],
            },
            {
                "type": "input.mouse.pressed",
                "payload": {
                    "x": 0,
                    "y": 0,
                    "button": "left",
                    "delta_x": 0,
                    "delta_y": 0,
                    "capture": False,
                },
                "modifiers": [],
            },
        ]
    }
    outcomes.clear()
    assert runtime.dispatcher.submit(
        _envelope(
            "input.inject",
            child.address,
            escaped,
            identifier="input-escaped",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[0].error is not None
    assert outcomes[0].error.code is ControlErrorCode.VALIDATION_FAILED
    assert len(journal) == before

    depth = runtime.application.queue.depth(Lane.INTERNAL)
    with pytest.raises(ControlEnvelopeError):
        runtime.dispatcher.submit(
            _envelope(
                "input.inject",
                child.address,
                {
                    "events": [
                        {
                            "type": "input.text",
                            "payload": {"text": "ab"},
                            "modifiers": [],
                        }
                    ]
                },
                identifier="input-invalid",
                session_id="internal",
                capability_token="internal",
            ),
            lambda _outcome: None,
        )
    assert runtime.application.queue.depth(Lane.INTERNAL) == depth


def test_input_inject_requires_consent_and_rechecks_exact_widget_scope(
    runtime: RuntimeFixture,
) -> None:
    root = runtime.tree.find("root")
    child = runtime.tree.find("child")
    assert root is not None and child is not None
    runtime.focus.push_scope(ScopeConfig("main", root))
    assert runtime.focus.request_focus(child, "input-consent")
    journal: list[object] = []
    runtime.router.set_journal(journal.append)
    runtime.sessions.connect(
        "agent-input",
        SessionAdapter.MCP,
        ClientIdentity("agent", "1", "stdio", "same-user"),
        "trace-connect-agent-input",
    )
    runtime.sessions.authenticate("agent-input", "trace-auth-agent-input")
    token = runtime.sessions.activate(
        "agent-input", ("2026-07-28",), (), "trace-active-agent-input"
    ).token.value
    arguments = {
        "events": [
            {
                "type": "input.text",
                "payload": {"text": "z"},
                "modifiers": [],
            }
        ]
    }

    changed: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "input.inject",
            child.address,
            arguments,
            identifier="input-changed",
            session_id="agent-input",
            capability_token=token,
        ),
        changed.append,
    )
    runtime.application.queue.drain(4096)
    assert changed[0].error is not None
    assert changed[0].error.code is ControlErrorCode.CONSENT_REQUIRED
    input_approval = runtime.approvals.find("control-1")
    assert input_approval is not None
    assert input_approval.request.arguments["events"][0]["payload"]["text"] == (
        "[REDACTED]"
    )
    assert runtime.focus.request_focus(root, "input-focus-changed")
    runtime.approvals.present("control-1")
    runtime.approvals.decide_operator(
        "control-1", ApprovalVerdict.ALLOW, ApprovalScope.ONCE
    )
    runtime.application.queue.drain(4096)
    assert changed[-1].error is not None
    assert changed[-1].error.code is ControlErrorCode.VALIDATION_FAILED
    assert not any(getattr(event, "source") == "control:input" for event in journal)

    assert runtime.focus.request_focus(child, "input-focus-restored")
    allowed: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "input.inject",
            child.address,
            arguments,
            identifier="input-allowed",
            session_id="agent-input",
            capability_token=token,
        ),
        allowed.append,
    )
    runtime.application.queue.drain(4096)
    runtime.approvals.present("control-2")
    runtime.approvals.decide_operator(
        "control-2", ApprovalVerdict.ALLOW, ApprovalScope.ONCE
    )
    runtime.application.queue.drain(4096)
    assert allowed[-1].ok
    assert journal
    assert getattr(journal[-1], "source") == "control:input"
    assert getattr(journal[-1], "trace_id") == "trace-input-allowed"


def test_resolver_exposes_live_view_and_widget_hierarchy(
    runtime: RuntimeFixture,
) -> None:
    view = runtime.resolver.inspect("avui://app/demo/view/main")
    assert view is not None
    assert view.to_json()["childAddresses"] == ["avui://app/demo/view/main/widget/root"]
    root = runtime.resolver.inspect("avui://app/demo/view/main/widget/root")
    assert root is not None
    assert root.object_class == "widget"
    assert root.to_json()["childAddresses"] == [
        "avui://app/demo/view/main/widget/child"
    ]
    assert runtime.resolver.list("avui://app/demo/view/main") == (
        "avui://app/demo/view/main/widget/root",
        "avui://app/demo/view/main/widget/child",
    )
    assert runtime.resolver.inspect("avui://app/other") is None
    semantic = runtime.resolver.inspect("avui://app/demo/semantree/main")
    assert semantic is not None
    assert semantic.summary == "semantic tree main [2 nodes]"
    assert semantic.child_addresses == ("avui://app/demo/view/main/widget/root",)
    assert runtime.resolver.inspect("avui://app/demo/semantree/metrics") is None


def test_resolver_exposes_live_overlay_scope_and_bounded_diagnostics(
    runtime: RuntimeFixture,
) -> None:
    overlay = Widget(WidgetConfig("palette", type_name="Dialog"))
    overlay.add_child(Widget(WidgetConfig("choice", type_name="Label")))
    runtime.tree.mount_overlay_root(overlay)
    runtime.diagnostics.append("provider payload was excluded")
    runtime.snapshots.append(RuntimeSnapshotRecord("snap-1", 42, 1))
    runtime.application.queue.drain(4096)

    app = runtime.resolver.inspect("avui://app/demo")
    assert app is not None
    assert "avui://app/demo/overlay/palette" in app.child_addresses
    assert "avui://app/demo/diagnostic/d1" in app.child_addresses
    assert "avui://app/demo/snapshot/snap-1" in app.child_addresses

    view = runtime.resolver.inspect("avui://app/demo/view/main")
    assert view is not None
    assert view.child_addresses == ("avui://app/demo/view/main/widget/root",)
    assert runtime.resolver.list("avui://app/demo/view/main") == (
        "avui://app/demo/view/main/widget/root",
        "avui://app/demo/view/main/widget/child",
    )

    report = runtime.resolver.inspect("avui://app/demo/overlay/palette")
    assert report is not None
    assert report.to_json() == {
        "class": "overlay",
        "id": "palette",
        "summary": "overlay palette [mounted]",
        "childAddresses": ["avui://app/demo/overlay/palette/widget/palette"],
    }
    assert runtime.resolver.list("avui://app/demo/overlay/palette") == (
        "avui://app/demo/overlay/palette/widget/palette",
        "avui://app/demo/overlay/palette/widget/choice",
    )
    choice = runtime.resolver.inspect("avui://app/demo/overlay/palette/widget/choice")
    assert choice is not None
    assert choice.object_class == "widget"
    diagnostic = runtime.resolver.inspect("avui://app/demo/diagnostic/d1")
    assert diagnostic is not None
    assert diagnostic.summary == "diagnostic d1 [recorded]"
    assert "payload" not in diagnostic.summary
    assert runtime.resolver.inspect("avui://app/demo/diagnostic/d01") is None
    diagnostic_state = runtime.resolver.get("avui://app/demo/diagnostic/d1")
    assert diagnostic_state is not None
    assert diagnostic_state.to_json()["state"] == {
        "message": "provider payload was excluded"
    }
    snapshot = runtime.resolver.inspect("avui://app/demo/snapshot/snap-1")
    assert snapshot is not None
    assert snapshot.summary == "snapshot snap-1 [created 42; 1 sections]"
    assert runtime.resolver.list("avui://app/demo/snapshot/snap-1") == ()


def test_resolver_exposes_approval_lifecycle_without_arguments(
    runtime: RuntimeFixture,
) -> None:
    runtime.approvals.create(
        ApprovalRequest(
            identifier="apr-1",
            capability="filesystem.write",
            operation="command.invoke",
            target="avui://app/demo/command/files.write",
            arguments={"content": "[redacted]"},
            origin=ApprovalOrigin(ApprovalOriginKind.EXTERNAL, "agent"),
            risk=ApprovalRisk.HIGH,
            trace_id="trace-apr-1",
            consequences="Writes a file.",
        )
    )
    report = runtime.resolver.inspect("avui://app/demo/approval/apr-1")
    assert report is not None
    assert report.summary == "approval apr-1 [REQUESTED; risk high]"
    assert "content" not in report.summary
    app = runtime.resolver.inspect("avui://app/demo")
    assert app is not None
    assert "avui://app/demo/approval/apr-1" in app.child_addresses
    state = runtime.resolver.get("avui://app/demo/approval/apr-1")
    assert state is not None
    assert state.to_json()["state"] == {
        "status": "REQUESTED",
        "createdMs": 0,
        "updatedMs": 0,
        "verdict": None,
        "scope": None,
        "via": None,
        "rememberedPolicyId": None,
        "request": {
            "capability": "filesystem.write",
            "operation": "command.invoke",
            "target": "avui://app/demo/command/files.write",
            "arguments": {"content": "[redacted]"},
            "origin": {
                "kind": "external",
                "name": "agent",
                "version": "",
                "transport": "",
                "adapter": "host",
                "origin": "local",
            },
            "risk": "high",
            "traceId": "trace-apr-1",
            "consequences": "Writes a file.",
            "previewRef": "",
            "dataLeaving": False,
            "timeoutMs": 60_000,
            "timeoutDefault": "deny",
            "sessionId": "",
        },
    }


def test_resolver_exposes_live_session_without_bearer_token(
    runtime: RuntimeFixture,
) -> None:
    runtime.sessions.connect(
        "ses-1",
        SessionAdapter.MCP,
        ClientIdentity("orchestrator", "0.4", "stdio", "same-user"),
        "trace-session-connect",
    )
    report = runtime.resolver.inspect("avui://app/demo/session/ses-1")
    assert report is not None
    assert report.summary == (
        "mcp session ses-1 [CONNECTING; 0 grants; client orchestrator]"
    )
    assert "capt_" not in report.summary
    app = runtime.resolver.inspect("avui://app/demo")
    assert app is not None
    assert "avui://app/demo/session/ses-1" in app.child_addresses


def test_list_is_sorted_paginated_and_schema_valid(runtime: RuntimeFixture) -> None:
    outcomes: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope("list", "avui://app/demo", {"pageSize": 1}),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    first = outcomes.pop().to_json()["result"]
    assert first == {
        "addresses": ["avui://app/demo/semantree/main"],
        "cursor": "1",
    }

    assert runtime.dispatcher.submit(
        _envelope(
            "list",
            "avui://app/demo",
            {"pageSize": 1, "cursor": "1"},
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    second = outcomes.pop().to_json()["result"]
    assert second == {
        "addresses": ["avui://app/demo/view/main"],
        "cursor": "2",
    }
    schema = json.loads(
        (ROOT / "schemas/avui.control.introspection.v1.schema.json").read_text(
            encoding="utf-8"
        )
    )
    Draft202012Validator(schema["$defs"]["AddressPage"]).validate(second)


def test_external_session_rechecks_state_and_filters_all_read_membership(
    runtime: RuntimeFixture,
) -> None:
    runtime.sessions.connect(
        "external",
        SessionAdapter.MCP,
        ClientIdentity("agent", "1", "stdio", "same-user"),
        "trace-connect",
    )
    runtime.sessions.authenticate("external", "trace-auth")
    runtime.sessions.activate("external", ("2026-07-28",), (), "trace-active")

    outcomes: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "list",
            "avui://app/demo",
            {"pageSize": 100},
            identifier="external-list",
            session_id="external",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[0].to_json()["result"] == {
        "addresses": [
            "avui://app/demo/session/external",
            "avui://app/demo/view/main",
            "avui://app/demo/view/metrics",
        ],
        "cursor": None,
    }

    outcomes.clear()
    assert runtime.dispatcher.submit(
        _envelope(
            "inspect",
            "avui://app/demo/view/main/widget/root",
            identifier="external-denied",
            session_id="external",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[0].error is not None
    assert outcomes[0].error.code is ControlErrorCode.CAPABILITY_DENIED

    runtime.sessions.grant(
        "external",
        CapabilityGrant(
            GrantId.STATE_READ,
            "avui://app/demo/view/main/widget/*",
        ),
    )
    outcomes.clear()
    assert runtime.dispatcher.submit(
        _envelope(
            "inspect",
            "avui://app/demo/view/main",
            identifier="external-view",
            session_id="external",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    result = outcomes[0].to_json()["result"]
    assert isinstance(result, dict)
    assert result["childAddresses"] == ["avui://app/demo/view/main/widget/root"]

    outcomes.clear()
    assert runtime.dispatcher.submit(
        _envelope(
            "inspect",
            "avui://app/demo",
            identifier="paused-before-execute",
            session_id="external",
        ),
        outcomes.append,
    )
    runtime.sessions.pause("external", "trace-pause", "operator")
    runtime.application.queue.drain(4096)
    assert outcomes[0].error is not None
    assert outcomes[0].error.code is ControlErrorCode.SESSION_NOT_ACTIVE


# Covers AVUI-A11Y-004: semantic tree served via the control plane
# only under a live scoped tree.read grant.
# AVUI-SEC-026: grant/revocation rechecked at execution, verdicts audited.
def test_get_requires_live_scoped_token_and_returns_typed_object_state(
    runtime: RuntimeFixture,
) -> None:
    runtime.sessions.connect(
        "reader",
        SessionAdapter.MCP,
        ClientIdentity("agent", "1", "stdio", "same-user"),
        "trace-connect",
    )
    runtime.sessions.authenticate("reader", "trace-auth")
    activation = runtime.sessions.activate(
        "reader",
        ("2026-07-28",),
        (
            CapabilityGrant(
                GrantId.TREE_READ,
                "avui://app/demo/semantree/main",
            ),
            CapabilityGrant(
                GrantId.STATE_READ,
                "avui://app/demo/view/main/widget/*",
            ),
        ),
        "trace-active",
        token_ttl_ms=1_000,
    )
    outcomes: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "get",
            "avui://app/demo/semantree/main",
            identifier="get-tree",
            session_id="reader",
            capability_token=activation.token.value,
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    result = outcomes.pop().to_json()["result"]
    assert isinstance(result, dict)
    assert result["class"] == "semantree"
    assert result["state"]["$schema"] == "avui.semantic/v1"
    assert result["state"]["nodeCount"] == 2
    audit_chain = [
        record
        for record in runtime.audit.records
        if record.trace_id == "trace-get-tree"
    ]
    assert [record.event for record in audit_chain] == [
        "operation.invoke",
        "capability.check",
        "operation.result",
    ]
    assert audit_chain[1].capability_check is not None
    assert audit_chain[1].capability_check.to_json() == {
        "grant": "tree.read",
        "result": "granted",
    }
    assert [record.sequence for record in audit_chain] == sorted(
        record.sequence for record in audit_chain
    )
    assert "capabilityToken" in audit_chain[0].redaction_fields
    assert activation.token.value not in json.dumps(
        [record.to_json() for record in audit_chain],
        sort_keys=True,
    )

    assert runtime.dispatcher.submit(
        _envelope(
            "get",
            "avui://app/demo/view/main/widget/root",
            identifier="get-widget",
            session_id="reader",
            capability_token=activation.token.value,
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    widget = outcomes.pop().to_json()["result"]
    assert isinstance(widget, dict)
    assert widget["class"] == "widget"
    assert widget["state"]["id"] == "root"

    depth_before_denial = runtime.application.queue.depth(Lane.INTERNAL)
    assert runtime.dispatcher.submit(
        _envelope(
            "get",
            "avui://app/demo/view/main/widget/root",
            identifier="bad-token",
            session_id="reader",
            capability_token="capt_invalid_bearer",
        ),
        outcomes.append,
    )
    denied = outcomes.pop()
    assert runtime.application.queue.depth(Lane.INTERNAL) == depth_before_denial
    assert denied.error is not None
    assert denied.error.code is ControlErrorCode.CAPABILITY_DENIED
    assert denied.error.context is not None
    assert denied.error.context["authorization"] == "token-invalid"
    denied_audit = [
        record
        for record in runtime.audit.records
        if record.trace_id == "trace-bad-token"
    ]
    assert [record.event for record in denied_audit] == [
        "operation.invoke",
        "capability.check",
        "operation.result",
    ]
    assert denied_audit[1].status == "denied"
    assert denied_audit[2].error_code == "capability.denied"

    internal: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "get",
            "avui://app/demo/semantree/main",
            identifier="internal-get",
            session_id="internal",
            capability_token="internal",
        ),
        internal.append,
    )
    runtime.application.queue.drain(4096)
    assert internal[0].ok

    expired: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "get",
            "avui://app/demo/semantree/main",
            identifier="expired-before-execute",
            session_id="reader",
            capability_token=activation.token.value,
        ),
        expired.append,
    )
    runtime.clock.advance_ms(1_000)
    runtime.application.queue.drain(4096)
    assert expired[0].error is not None
    assert expired[0].error.code is ControlErrorCode.CAPABILITY_DENIED
    assert expired[0].error.retryable
    assert expired[0].error.context is not None
    assert expired[0].error.context["authorization"] == "token-expired"
    expired_audit = [
        record
        for record in runtime.audit.records
        if record.trace_id == "trace-expired-before-execute"
    ]
    assert [record.event for record in expired_audit] == [
        "operation.invoke",
        "capability.check",
        "capability.check",
        "operation.result",
    ]
    assert [record.status for record in expired_audit[1:3]] == [
        "granted",
        "denied",
    ]

    schema = json.loads(
        (ROOT / "schemas/avui.control.introspection.v1.schema.json").read_text(
            encoding="utf-8"
        )
    )
    Draft202012Validator(schema["$defs"]["ObjectState"]).validate(result)


def test_property_set_validates_normalizes_and_keeps_rejections_atomic(
    runtime: RuntimeFixture,
) -> None:
    audit_before = runtime.audit.count
    depth_before = runtime.application.queue.depth(Lane.INTERNAL)
    for arguments, message in (
        ({"property": "text"}, "value is required"),
        ({"property": "", "value": "x"}, "bounded non-empty text"),
        ({"property": "text", "value": "x", "extra": True}, "unknown field"),
    ):
        with pytest.raises(ControlEnvelopeError, match=message):
            runtime.dispatcher.submit(
                _envelope(
                    "property.set",
                    "avui://app/demo/view/main/widget/child",
                    arguments,
                    session_id="internal",
                    capability_token="internal",
                ),
                lambda _outcome: None,
            )
    assert runtime.audit.count == audit_before
    assert runtime.application.queue.depth(Lane.INTERNAL) == depth_before

    outcomes: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "property.set",
            "avui://app/demo/view/main/widget/child",
            {"property": "text", "value": "synced"},
            identifier="set-text",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[-1].to_json()["result"] == {
        "appliedValue": "[synced]",
        "validationDiagnostics": [],
    }
    assert runtime.child_text.get() == "[synced]"

    assert runtime.dispatcher.submit(
        _envelope(
            "property.set",
            "avui://app/demo/view/main/widget/child",
            {"property": "text", "value": 7},
            identifier="set-invalid",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    rejected = outcomes[-1]
    assert rejected.error is not None
    assert rejected.error.code is ControlErrorCode.VALIDATION_FAILED
    assert rejected.error.category == "property"
    assert rejected.error.context is not None
    assert rejected.error.context["property"] == "text"
    assert rejected.error.context["validationDiagnostics"]
    assert runtime.child_text.get() == "[synced]"

    assert runtime.dispatcher.submit(
        _envelope(
            "property.set",
            "avui://app/demo/view/main/widget/missing",
            {"property": "text", "value": "ignored"},
            identifier="set-missing-widget",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[-1].error is not None
    assert outcomes[-1].error.code is ControlErrorCode.ADDRESS_UNRESOLVABLE


def test_focus_set_targets_widget_or_selected_view_and_reports_prior_focus(
    runtime: RuntimeFixture,
) -> None:
    root = runtime.tree.find("root")
    child = runtime.tree.find("child")
    assert root is not None
    assert child is not None
    runtime.focus.push_scope(ScopeConfig("main", root))
    assert runtime.focus.focused is root

    with pytest.raises(ControlEnvelopeError, match="arguments must be empty"):
        runtime.dispatcher.submit(
            _envelope(
                "focus.set",
                child.address,
                {"unexpected": True},
                session_id="internal",
                capability_token="internal",
            ),
            lambda _outcome: None,
        )

    outcomes: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "focus.set",
            child.address,
            identifier="focus-child",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[-1].to_json()["result"] == {
        "focusedAddress": child.address,
        "priorFocus": root.address,
    }
    assert runtime.focus.focused is child

    assert runtime.dispatcher.submit(
        _envelope(
            "focus.set",
            "avui://app/demo/view/main",
            identifier="focus-view",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[-1].to_json()["result"] == {
        "focusedAddress": root.address,
        "priorFocus": child.address,
    }
    assert runtime.focus.focused is root

    assert runtime.dispatcher.submit(
        _envelope(
            "focus.set",
            "avui://app/demo/view/metrics",
            identifier="focus-inactive-view",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[-1].error is not None
    assert outcomes[-1].error.code is ControlErrorCode.VALIDATION_FAILED
    assert runtime.focus.focused is root


def test_focus_set_requires_scoped_write_grant_and_rechecks_at_execution(
    runtime: RuntimeFixture,
) -> None:
    root = runtime.tree.find("root")
    child = runtime.tree.find("child")
    assert root is not None
    assert child is not None
    runtime.focus.push_scope(ScopeConfig("main", root))
    tokens: dict[str, str] = {}
    for identifier, grants in (
        ("denied-focus", ()),
        (
            "focus-writer",
            (CapabilityGrant(GrantId.PROPERTY_WRITE, child.address),),
        ),
    ):
        runtime.sessions.connect(
            identifier,
            SessionAdapter.MCP,
            ClientIdentity("agent", "1", "stdio", "same-user"),
            f"trace-connect-{identifier}",
        )
        runtime.sessions.authenticate(identifier, f"trace-auth-{identifier}")
        tokens[identifier] = runtime.sessions.activate(
            identifier,
            ("2026-07-28",),
            grants,
            f"trace-active-{identifier}",
        ).token.value

    denied: list[ControlOutcome] = []
    depth_before = runtime.application.queue.depth(Lane.INTERNAL)
    assert runtime.dispatcher.submit(
        _envelope(
            "focus.set",
            child.address,
            identifier="focus-denied",
            session_id="denied-focus",
            capability_token=tokens["denied-focus"],
        ),
        denied.append,
    )
    assert runtime.application.queue.depth(Lane.INTERNAL) == depth_before
    assert denied[0].error is not None
    assert denied[0].error.code is ControlErrorCode.CAPABILITY_DENIED
    assert runtime.focus.focused is root

    revoked: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "focus.set",
            child.address,
            identifier="focus-revoked",
            session_id="focus-writer",
            capability_token=tokens["focus-writer"],
        ),
        revoked.append,
    )
    assert runtime.sessions.revoke("focus-writer", GrantId.PROPERTY_WRITE)
    runtime.application.queue.drain(4096)
    assert revoked[0].error is not None
    assert revoked[0].error.code is ControlErrorCode.CAPABILITY_DENIED
    assert runtime.focus.focused is root

    runtime.sessions.grant(
        "focus-writer", CapabilityGrant(GrantId.PROPERTY_WRITE, child.address)
    )
    granted: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "focus.set",
            child.address,
            identifier="focus-granted",
            session_id="focus-writer",
            capability_token=tokens["focus-writer"],
        ),
        granted.append,
    )
    runtime.application.queue.drain(4096)
    assert granted[0].ok
    assert runtime.focus.focused is child


def test_scroll_to_applies_offsets_and_stable_anchors_across_view_surfaces(
    runtime: RuntimeFixture,
) -> None:
    overlay = TextView(WidgetConfig("overlay-log", type_name="TextView"))
    overlay.set_text("overlay-zero\noverlay-one\noverlay-two")
    runtime.tree.mount_overlay_root(overlay)
    text = TextView(WidgetConfig("log", type_name="TextView"))
    text.set_wrap(TextWrap.NONE)
    text.set_text("zero\none\ntwo\nthree")
    runtime.tree.mount_root(text)
    model = KeyedListModel("items", "id")
    model.replace_all([{"id": "a"}, {"id": "b"}, {"id": "c"}])
    listing = ListView(WidgetConfig("items", type_name="ListView"), model)
    runtime.tree.mount_root(listing)
    table_model = TableModel(
        "rows",
        "id",
        (
            ColumnMeta("id", "string", "fixed(3)", True, True),
            ColumnMeta("name", "string", "fixed(8)", True, True),
        ),
        buffer_capacity=100,
    )
    assert table_model.apply_merge(
        [
            {"id": "a", "name": "alpha"},
            {"id": "b", "name": "beta"},
            {"id": "c", "name": "gamma"},
        ],
        MergePolicy.REPLACE,
    ).ok
    table = Table(WidgetConfig("rows", type_name="Table"), table_model)
    runtime.tree.mount_root(table)
    tree_model = TreeModel("nodes", "id")
    assert tree_model.add_node({"id": "a", "label": "alpha"})
    assert tree_model.add_node({"id": "b", "label": "beta"})
    assert tree_model.add_node({"id": "c", "label": "gamma"})
    tree_view = TreeView(WidgetConfig("nodes", type_name="TreeView"), tree_model)
    runtime.tree.mount_root(tree_view)
    runtime.application.queue.drain(4096)

    with pytest.raises(ControlEnvelopeError, match="exactly one offset or anchor"):
        runtime.dispatcher.submit(
            _envelope(
                "scroll.to",
                text.address,
                {"offset": {"row": 1}, "anchor": "a"},
                session_id="internal",
                capability_token="internal",
            ),
            lambda _outcome: None,
        )

    outcomes: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "scroll.to",
            "avui://app/demo/view/main",
            {"offset": {"row": 2, "column": 4}},
            identifier="scroll-view",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    result = outcomes[-1].to_json()["result"]
    assert result["offset"] == {"row": 2, "column": 4}
    assert result["anchor"] == text.scroll_anchor
    assert overlay.scroll_line == 0

    plain_scroll = ScrollView(WidgetConfig("plain-scroll", type_name="ScrollView"))
    runtime.tree.mount_root(plain_scroll)
    runtime.application.queue.drain(4096)
    assert runtime.dispatcher.submit(
        _envelope(
            "scroll.to",
            plain_scroll.address,
            {"offset": {"row": 8, "column": 5}},
            identifier="scroll-plain",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[-1].to_json()["result"] == {
        "offset": {"row": 0, "column": 0},
        "anchor": None,
    }

    assert runtime.dispatcher.submit(
        _envelope(
            "scroll.to",
            listing.address,
            {"anchor": "c"},
            identifier="scroll-list-anchor",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[-1].to_json()["result"] == {
        "offset": {"row": 2, "column": 0},
        "anchor": "c",
    }

    assert runtime.dispatcher.submit(
        _envelope(
            "scroll.to",
            listing.address,
            {"anchor": "missing"},
            identifier="scroll-list-missing-anchor",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[-1].error is not None
    assert outcomes[-1].error.code is ControlErrorCode.VALIDATION_FAILED
    assert listing.scroll_row == 2

    assert runtime.dispatcher.submit(
        _envelope(
            "scroll.to",
            table.address,
            {"anchor": "b", "column": 3},
            identifier="scroll-table-anchor",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[-1].to_json()["result"] == {
        "offset": {"row": 1, "column": 3},
        "anchor": "b",
    }

    assert runtime.dispatcher.submit(
        _envelope(
            "scroll.to",
            tree_view.address,
            {"anchor": "c"},
            identifier="scroll-tree-anchor",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[-1].to_json()["result"] == {
        "offset": {"row": 2, "column": 0},
        "anchor": "c",
    }

    first_line = text.buffer.line(0).id
    assert runtime.dispatcher.submit(
        _envelope(
            "scroll.to",
            text.address,
            {"anchor": {"lineId": first_line, "wrapRow": 0}, "column": 2},
            identifier="scroll-text-anchor",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[-1].to_json()["result"]["offset"] == {
        "row": 0,
        "column": 2,
    }

    assert runtime.dispatcher.submit(
        _envelope(
            "scroll.to",
            "avui://app/demo/view/main/widget/root",
            {"offset": {"row": 1}},
            identifier="scroll-not-scrollable",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[-1].error is not None
    assert outcomes[-1].error.code is ControlErrorCode.VALIDATION_FAILED


def test_selection_apply_replaces_every_widget_shape(
    runtime: RuntimeFixture,
) -> None:
    overlay = TextView(WidgetConfig("overlay-selection", type_name="TextView"))
    overlay.set_selectable(True)
    overlay.set_text("overlay")
    overlay_line = overlay.buffer.line(0).id
    overlay.set_selection(TextLocation(overlay_line), TextLocation(overlay_line, 1))
    runtime.tree.mount_overlay_root(overlay)

    list_model = KeyedListModel("selection-items", "id")
    list_model.replace_all([{"id": "a"}, {"id": "b"}, {"id": "c"}])
    listing = ListView(WidgetConfig("selection-list", type_name="ListView"), list_model)
    listing.set_selection_mode(ListSelectionMode.MULTI)
    runtime.tree.mount_root(listing)

    table_model = TableModel(
        "selection-rows",
        "id",
        (
            ColumnMeta("id", "string", "fixed(3)", True, True),
            ColumnMeta("name", "string", "fixed(8)", True, True),
        ),
        buffer_capacity=100,
    )
    assert table_model.apply_merge(
        [{"id": "a", "name": "alpha"}, {"id": "b", "name": "beta"}],
        MergePolicy.REPLACE,
    ).ok
    table = Table(WidgetConfig("selection-table", type_name="Table"), table_model)
    table.set_selection_mode(TableSelectionMode.CELL)
    runtime.tree.mount_root(table)

    tree_model = TreeModel("selection-tree-model", "id")
    assert tree_model.add_node({"id": "a", "label": "alpha"})
    assert tree_model.add_node({"id": "c", "label": "gamma"})
    tree = TreeView(WidgetConfig("selection-tree", type_name="TreeView"), tree_model)
    runtime.tree.mount_root(tree)

    text_input = TextInput(WidgetConfig("selection-input", type_name="TextInput"))
    text_input.set_value("A👍B")
    runtime.tree.mount_root(text_input)

    area = TextArea(WidgetConfig("selection-area", type_name="TextArea"))
    area.set_selectable(True)
    area.set_text("first\nsecond")
    runtime.tree.mount_root(area)

    text = TextView(WidgetConfig("selection-text", type_name="TextView"))
    text.set_selectable(True)
    text.set_text("zero\none")
    runtime.tree.mount_root(text)

    runtime.application.queue.drain(4096)

    with pytest.raises(ControlEnvelopeError, match="exactly ranges"):
        runtime.dispatcher.submit(
            _envelope(
                "selection.apply",
                listing.address,
                {"ranges": [], "unexpected": True},
                session_id="internal",
                capability_token="internal",
            ),
            lambda _outcome: None,
        )

    outcomes: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "selection.apply",
            listing.address,
            {"ranges": [{"key": "c"}, {"key": "a"}]},
            identifier="selection-list",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[-1].to_json()["result"] == {
        "ranges": [{"key": "a"}, {"key": "c"}],
        "memberCount": 1,
    }

    assert runtime.dispatcher.submit(
        _envelope(
            "selection.apply",
            "avui://app/demo/view/main",
            {"ranges": [{"key": "b"}]},
            identifier="selection-view",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert listing.selection.keys == ("b",)
    assert overlay.has_selection

    assert runtime.dispatcher.submit(
        _envelope(
            "selection.apply",
            listing.address,
            {"ranges": [{"key": "missing"}]},
            identifier="selection-invalid",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[-1].error is not None
    assert outcomes[-1].error.code is ControlErrorCode.VALIDATION_FAILED
    assert listing.selection.keys == ("b",)

    assert runtime.dispatcher.submit(
        _envelope(
            "selection.apply",
            table.address,
            {"ranges": [{"row": "b", "column": "name"}]},
            identifier="selection-table",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[-1].to_json()["result"]["ranges"] == [
        {"row": "b", "column": "name"}
    ]

    assert runtime.dispatcher.submit(
        _envelope(
            "selection.apply",
            tree.address,
            {"ranges": [{"key": "c"}]},
            identifier="selection-tree",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert tree.selection.keys == ("c",)

    assert runtime.dispatcher.submit(
        _envelope(
            "selection.apply",
            text_input.address,
            {"ranges": [{"start": 1, "end": 2}]},
            identifier="selection-input",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[-1].to_json()["result"]["ranges"] == [{"start": 1, "end": 2}]

    area_first = area.buffer.line(0).id
    area_second = area.buffer.line(1).id
    assert runtime.dispatcher.submit(
        _envelope(
            "selection.apply",
            area.address,
            {
                "ranges": [
                    {
                        "start": {"lineId": area_first, "grapheme": 1},
                        "end": {"lineId": area_second, "grapheme": 2},
                    }
                ]
            },
            identifier="selection-area",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert area.selection == (
        TextLocation(area_first, 1),
        TextLocation(area_second, 2),
    )

    text_first = text.buffer.line(0).id
    text_second = text.buffer.line(1).id
    assert runtime.dispatcher.submit(
        _envelope(
            "selection.apply",
            text.address,
            {
                "ranges": [
                    {
                        "start": {"lineId": text_first, "grapheme": 1},
                        "end": {"lineId": text_second, "grapheme": 2},
                    }
                ]
            },
            identifier="selection-text",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert text.selection == (
        TextLocation(text_first, 1),
        TextLocation(text_second, 2),
    )


def test_selection_apply_isolates_heterogeneous_named_set_members(
    runtime: RuntimeFixture,
) -> None:
    local_tags = TagIndex()
    local_tree = WidgetTree(
        WidgetTreeConfig(
            runtime.application.queue,
            address_prefix="avui://app/demo/view/main/widget/",
            tag_index=local_tags,
        )
    )
    first_model = KeyedListModel("named-first-model", "id")
    first_model.replace_all([{"id": "a"}, {"id": "b"}])
    first = ListView(WidgetConfig("named-first", type_name="ListView"), first_model)
    first.set_selection_mode(ListSelectionMode.MULTI)
    local_tree.mount_root(first)
    second_model = KeyedListModel("named-second-model", "id")
    second_model.replace_all([{"id": "b"}, {"id": "c"}])
    second = ListView(WidgetConfig("named-second", type_name="ListView"), second_model)
    second.set_selection_mode(ListSelectionMode.MULTI)
    local_tree.mount_root(second)
    text = TextView(WidgetConfig("named-text", type_name="TextView"))
    text.set_selectable(True)
    text.set_text("named")
    local_tree.mount_root(text)
    for widget in (first, second, text):
        widget.assign_tag("selection-batch", Provenance.CODE)
    runtime.application.queue.drain(4096)

    selections = SelectionManager(
        runtime.application,
        local_tags,
        lambda node: node.address,  # type: ignore[attr-defined]
    )
    named = selections.create(
        "selection-set",
        "selection-set",
        SelectionMode.FROZEN,
        "selection-batch",
    )
    resolver = RuntimeControlObjectResolver(
        runtime.application,
        local_tree,
        "main",
        tags=local_tags,
        selections=selections,
        approvals=runtime.approvals,
        sessions=runtime.sessions,
        diagnostics=runtime.diagnostics,
        snapshots=runtime.snapshots,
    )
    dispatcher = ControlDispatcher(
        runtime.application.queue,
        runtime.application.scheduler,
        resolver,
        runtime.sessions,
        runtime.approvals,
        runtime.audit,
    )
    outcomes: list[ControlOutcome] = []
    try:
        assert dispatcher.submit(
            _envelope(
                "selection.apply",
                named.address,
                {"ranges": [{"key": "b"}]},
                identifier="selection-named",
                session_id="internal",
                capability_token="internal",
            ),
            outcomes.append,
        )
        runtime.application.queue.drain(4096)
        assert outcomes[-1].to_json()["result"]["memberCount"] == 2
        assert first.selection.keys == ("b",)
        assert second.selection.keys == ("b",)

        assert dispatcher.submit(
            _envelope(
                "selection.apply",
                named.address,
                {"ranges": [{"key": "missing"}]},
                identifier="selection-named-invalid",
                session_id="internal",
                capability_token="internal",
            ),
            outcomes.append,
        )
        runtime.application.queue.drain(4096)
        assert outcomes[-1].error is not None
        assert outcomes[-1].error.code is ControlErrorCode.VALIDATION_FAILED
        assert first.selection.keys == ("b",)

        assert dispatcher.submit(
            _envelope(
                "selection.apply",
                named.address,
                {"ranges": []},
                identifier="selection-named-clear",
                session_id="internal",
                capability_token="internal",
            ),
            outcomes.append,
        )
        runtime.application.queue.drain(4096)
        assert outcomes[-1].to_json()["result"]["memberCount"] == 3
        assert first.selection.empty
        assert second.selection.empty
    finally:
        dispatcher.close()
        selections.close()
        local_tree.close()
        runtime.application.queue.drain(4096)


def test_selection_apply_requires_scoped_write_grant_and_rechecks_at_execution(
    runtime: RuntimeFixture,
) -> None:
    model = KeyedListModel("selection-auth-items", "id")
    model.replace_all([{"id": "a"}, {"id": "b"}])
    listing = ListView(WidgetConfig("selection-auth-list", type_name="ListView"), model)
    listing.set_selection_mode(ListSelectionMode.MULTI)
    runtime.tree.mount_root(listing)
    runtime.application.queue.drain(4096)
    tokens: dict[str, str] = {}
    for identifier, grants in (
        ("denied-selection", ()),
        (
            "selection-writer",
            (CapabilityGrant(GrantId.PROPERTY_WRITE, listing.address),),
        ),
    ):
        runtime.sessions.connect(
            identifier,
            SessionAdapter.MCP,
            ClientIdentity("agent", "1", "stdio", "same-user"),
            f"trace-connect-{identifier}",
        )
        runtime.sessions.authenticate(identifier, f"trace-auth-{identifier}")
        tokens[identifier] = runtime.sessions.activate(
            identifier,
            ("2026-07-28",),
            grants,
            f"trace-active-{identifier}",
        ).token.value

    denied: list[ControlOutcome] = []
    depth_before = runtime.application.queue.depth(Lane.INTERNAL)
    assert runtime.dispatcher.submit(
        _envelope(
            "selection.apply",
            listing.address,
            {"ranges": [{"key": "a"}]},
            identifier="selection-denied",
            session_id="denied-selection",
            capability_token=tokens["denied-selection"],
        ),
        denied.append,
    )
    assert runtime.application.queue.depth(Lane.INTERNAL) == depth_before
    assert denied[0].error is not None
    assert denied[0].error.code is ControlErrorCode.CAPABILITY_DENIED
    assert listing.selection.empty

    revoked: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "selection.apply",
            listing.address,
            {"ranges": [{"key": "a"}]},
            identifier="selection-revoked",
            session_id="selection-writer",
            capability_token=tokens["selection-writer"],
        ),
        revoked.append,
    )
    assert runtime.sessions.revoke("selection-writer", GrantId.PROPERTY_WRITE)
    runtime.application.queue.drain(4096)
    assert revoked[0].error is not None
    assert revoked[0].error.code is ControlErrorCode.CAPABILITY_DENIED
    assert listing.selection.empty

    runtime.sessions.grant(
        "selection-writer",
        CapabilityGrant(GrantId.PROPERTY_WRITE, listing.address),
    )
    granted: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "selection.apply",
            listing.address,
            {"ranges": [{"key": "b"}]},
            identifier="selection-granted",
            session_id="selection-writer",
            capability_token=tokens["selection-writer"],
        ),
        granted.append,
    )
    runtime.application.queue.drain(4096)
    assert granted[0].ok
    assert listing.selection.keys == ("b",)


def test_scroll_to_requires_scoped_write_grant_and_rechecks_at_execution(
    runtime: RuntimeFixture,
) -> None:
    text = TextView(WidgetConfig("log", type_name="TextView"))
    text.set_wrap(TextWrap.NONE)
    text.set_text("zero\none\ntwo")
    runtime.tree.mount_root(text)
    runtime.application.queue.drain(4096)
    tokens: dict[str, str] = {}
    for identifier, grants in (
        ("denied-scroll", ()),
        (
            "scroll-writer",
            (CapabilityGrant(GrantId.PROPERTY_WRITE, text.address),),
        ),
    ):
        runtime.sessions.connect(
            identifier,
            SessionAdapter.MCP,
            ClientIdentity("agent", "1", "stdio", "same-user"),
            f"trace-connect-{identifier}",
        )
        runtime.sessions.authenticate(identifier, f"trace-auth-{identifier}")
        tokens[identifier] = runtime.sessions.activate(
            identifier,
            ("2026-07-28",),
            grants,
            f"trace-active-{identifier}",
        ).token.value

    denied: list[ControlOutcome] = []
    depth_before = runtime.application.queue.depth(Lane.INTERNAL)
    assert runtime.dispatcher.submit(
        _envelope(
            "scroll.to",
            text.address,
            {"offset": {"row": 1}},
            identifier="scroll-denied",
            session_id="denied-scroll",
            capability_token=tokens["denied-scroll"],
        ),
        denied.append,
    )
    assert runtime.application.queue.depth(Lane.INTERNAL) == depth_before
    assert denied[0].error is not None
    assert denied[0].error.code is ControlErrorCode.CAPABILITY_DENIED
    assert text.scroll_line == 0

    revoked: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "scroll.to",
            text.address,
            {"offset": {"row": 1}},
            identifier="scroll-revoked",
            session_id="scroll-writer",
            capability_token=tokens["scroll-writer"],
        ),
        revoked.append,
    )
    assert runtime.sessions.revoke("scroll-writer", GrantId.PROPERTY_WRITE)
    runtime.application.queue.drain(4096)
    assert revoked[0].error is not None
    assert revoked[0].error.code is ControlErrorCode.CAPABILITY_DENIED
    assert text.scroll_line == 0

    runtime.sessions.grant(
        "scroll-writer", CapabilityGrant(GrantId.PROPERTY_WRITE, text.address)
    )
    granted: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "scroll.to",
            text.address,
            {"offset": {"row": 2}},
            identifier="scroll-granted",
            session_id="scroll-writer",
            capability_token=tokens["scroll-writer"],
        ),
        granted.append,
    )
    runtime.application.queue.drain(4096)
    assert granted[0].ok
    assert text.scroll_line == 2


def test_provider_refresh_returns_typed_run_status_and_rejects_bad_targets(
    runtime: RuntimeFixture,
) -> None:
    runtime.providers.add(StaticProvider(ProviderConfig("feed"), {"value": 7}))
    target = "avui://app/demo/provider/feed"

    with pytest.raises(ControlEnvelopeError, match="arguments must be empty"):
        runtime.dispatcher.submit(
            _envelope(
                "provider.refresh",
                target,
                {"unexpected": True},
                session_id="internal",
                capability_token="internal",
            ),
            lambda _outcome: None,
        )

    outcomes: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "provider.refresh",
            target,
            identifier="refresh-feed",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[-1].to_json()["result"] == {
        "runId": "refresh-feed",
        "status": "accepted",
        "diagnostics": ["provider 'feed' refreshed"],
    }
    provider = runtime.providers.lookup("feed")
    assert provider is not None
    assert provider.counters.polls == 1

    assert runtime.dispatcher.submit(
        _envelope(
            "provider.refresh",
            "avui://app/demo/provider/missing",
            identifier="refresh-missing",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[-1].error is not None
    assert outcomes[-1].error.code is ControlErrorCode.ADDRESS_UNRESOLVABLE


def test_provider_refresh_requires_scoped_exec_grant_and_rechecks_at_execution(
    runtime: RuntimeFixture,
) -> None:
    runtime.providers.add(StaticProvider(ProviderConfig("feed"), {"value": 7}))
    target = "avui://app/demo/provider/feed"
    tokens: dict[str, str] = {}
    for identifier, grants in (
        ("denied-provider", ()),
        (
            "provider-runner",
            (CapabilityGrant(GrantId.PROVIDER_EXEC, target),),
        ),
    ):
        runtime.sessions.connect(
            identifier,
            SessionAdapter.MCP,
            ClientIdentity("agent", "1", "stdio", "same-user"),
            f"trace-connect-{identifier}",
        )
        runtime.sessions.authenticate(identifier, f"trace-auth-{identifier}")
        tokens[identifier] = runtime.sessions.activate(
            identifier,
            ("2026-07-28",),
            grants,
            f"trace-active-{identifier}",
        ).token.value

    denied: list[ControlOutcome] = []
    depth_before = runtime.application.queue.depth(Lane.INTERNAL)
    assert runtime.dispatcher.submit(
        _envelope(
            "provider.refresh",
            target,
            identifier="refresh-denied",
            session_id="denied-provider",
            capability_token=tokens["denied-provider"],
        ),
        denied.append,
    )
    assert runtime.application.queue.depth(Lane.INTERNAL) == depth_before
    assert denied[0].error is not None
    assert denied[0].error.code is ControlErrorCode.CAPABILITY_DENIED
    provider = runtime.providers.lookup("feed")
    assert provider is not None
    assert provider.counters.polls == 0

    revoked: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "provider.refresh",
            target,
            identifier="refresh-revoked",
            session_id="provider-runner",
            capability_token=tokens["provider-runner"],
        ),
        revoked.append,
    )
    assert runtime.sessions.revoke("provider-runner", GrantId.PROVIDER_EXEC)
    runtime.application.queue.drain(4096)
    assert revoked[0].error is not None
    assert revoked[0].error.code is ControlErrorCode.CAPABILITY_DENIED
    assert provider.counters.polls == 0

    runtime.sessions.grant(
        "provider-runner", CapabilityGrant(GrantId.PROVIDER_EXEC, target)
    )
    granted: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "provider.refresh",
            target,
            identifier="refresh-granted",
            session_id="provider-runner",
            capability_token=tokens["provider-runner"],
        ),
        granted.append,
    )
    runtime.application.queue.drain(4096)
    assert granted[0].ok
    assert provider.counters.polls == 1


def test_binding_update_reevaluates_live_binding_and_reports_revision(
    runtime: RuntimeFixture,
) -> None:
    source = ObjectModel("binding-source", {"value": 7})
    target_model = ObjectModel("binding-target", {"value": 0})
    runtime.models.add(source)
    runtime.models.add(target_model)
    binding = runtime.bindings.add(
        BindingDeclaration(
            "copy",
            "model:binding-source.value",
            "model:binding-target.value",
            type="int",
        )
    )

    with pytest.raises(ControlEnvelopeError, match="arguments must be empty"):
        runtime.dispatcher.submit(
            _envelope(
                "binding.update",
                binding.address,
                {"unexpected": True},
                session_id="internal",
                capability_token="internal",
            ),
            lambda _outcome: None,
        )

    outcomes: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "binding.update",
            binding.address,
            identifier="binding-copy",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[-1].to_json()["result"] == {
        "revision": 1,
        "outcome": "queued",
    }
    assert target_model.value_at("value") == 0
    runtime.application.queue.drain(4096)
    assert target_model.value_at("value") == 7
    assert source.value_at("value") == 7
    state = runtime.resolver.get(binding.address)
    assert state is not None
    assert state.state["revision"] == 1
    assert state.state["lastReevaluationOutcome"] == "queued"

    binding.detach()
    assert runtime.dispatcher.submit(
        _envelope(
            "binding.update",
            binding.address,
            identifier="binding-disabled",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[-1].to_json()["result"] == {
        "revision": 2,
        "outcome": "disabled",
    }

    reverse_source = ObjectModel("reverse-source", {"value": 1})
    reverse_target = ObjectModel("reverse-target", {"value": 13})
    runtime.models.add(reverse_source)
    runtime.models.add(reverse_target)
    reverse = runtime.bindings.add(
        BindingDeclaration(
            "reverse-copy",
            "model:reverse-source.value",
            "model:reverse-target.value",
            type="int",
            direction=BindingDirection.ONE_WAY_TO_SOURCE,
        )
    )
    assert runtime.dispatcher.submit(
        _envelope(
            "binding.update",
            reverse.address,
            identifier="binding-reverse",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[-1].to_json()["result"] == {
        "revision": 1,
        "outcome": "applied",
    }
    assert reverse_source.value_at("value") == 13

    runtime.providers.add(StaticProvider(ProviderConfig("dormant"), {"value": 9}))
    dormant = runtime.bindings.add(
        BindingDeclaration(
            "dormant-copy",
            "provider:dormant.value",
            "model:binding-target.value",
            type="int",
        )
    )
    assert runtime.dispatcher.submit(
        _envelope(
            "binding.update",
            dormant.address,
            identifier="binding-dormant",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[-1].to_json()["result"] == {
        "revision": 1,
        "outcome": "no-source-value",
    }
    assert target_model.value_at("value") == 7

    assert runtime.dispatcher.submit(
        _envelope(
            "binding.update",
            "avui://app/demo/binding/missing",
            identifier="binding-missing",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[-1].error is not None
    assert outcomes[-1].error.code is ControlErrorCode.ADDRESS_UNRESOLVABLE


def test_binding_update_requires_scoped_write_grant_and_execution_recheck(
    runtime: RuntimeFixture,
) -> None:
    runtime.models.add(ObjectModel("binding-source", {"value": 7}))
    target_model = ObjectModel("binding-target", {"value": 0})
    runtime.models.add(target_model)
    binding = runtime.bindings.add(
        BindingDeclaration(
            "copy",
            "model:binding-source.value",
            "model:binding-target.value",
            type="int",
        )
    )
    target = binding.address

    tokens: dict[str, str] = {}
    for identifier, grants in (
        ("denied-writer", ()),
        (
            "binding-writer",
            (CapabilityGrant(GrantId.PROPERTY_WRITE, target),),
        ),
    ):
        runtime.sessions.connect(
            identifier,
            SessionAdapter.MCP,
            ClientIdentity("agent", "1", "stdio", "same-user"),
            f"trace-connect-{identifier}",
        )
        runtime.sessions.authenticate(identifier, f"trace-auth-{identifier}")
        tokens[identifier] = runtime.sessions.activate(
            identifier,
            ("2026-07-28",),
            grants,
            f"trace-active-{identifier}",
        ).token.value

    denied: list[ControlOutcome] = []
    depth_before = runtime.application.queue.depth(Lane.INTERNAL)
    assert runtime.dispatcher.submit(
        _envelope(
            "binding.update",
            target,
            identifier="binding-denied",
            session_id="denied-writer",
            capability_token=tokens["denied-writer"],
        ),
        denied.append,
    )
    assert runtime.application.queue.depth(Lane.INTERNAL) == depth_before
    assert denied[0].error is not None
    assert denied[0].error.code is ControlErrorCode.CAPABILITY_DENIED
    assert binding.reevaluation_revision == 0

    revoked: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "binding.update",
            target,
            identifier="binding-revoked",
            session_id="binding-writer",
            capability_token=tokens["binding-writer"],
        ),
        revoked.append,
    )
    assert runtime.sessions.revoke("binding-writer", GrantId.PROPERTY_WRITE)
    runtime.application.queue.drain(4096)
    assert revoked[0].error is not None
    assert revoked[0].error.code is ControlErrorCode.CAPABILITY_DENIED
    assert binding.reevaluation_revision == 0
    assert target_model.value_at("value") == 0

    runtime.sessions.grant(
        "binding-writer", CapabilityGrant(GrantId.PROPERTY_WRITE, target)
    )
    granted: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "binding.update",
            target,
            identifier="binding-granted",
            session_id="binding-writer",
            capability_token=tokens["binding-writer"],
        ),
        granted.append,
    )
    runtime.application.queue.drain(4096)
    assert granted[0].ok
    assert binding.reevaluation_revision == 1
    runtime.application.queue.drain(4096)
    assert target_model.value_at("value") == 7


# Covers AVUI-CTL-012 (dispatcher leg): mutating operations are
# submitted to the central queue and applied by the single writer,
# with authority rechecked at execution time.
def test_property_set_requires_scoped_write_grant_and_rechecks_at_execution(
    runtime: RuntimeFixture,
) -> None:
    tokens: dict[str, str] = {}
    for identifier, grants in (
        ("denied-writer", ()),
        (
            "writer",
            (
                CapabilityGrant(
                    GrantId.PROPERTY_WRITE,
                    "avui://app/demo/view/main/widget/child",
                ),
            ),
        ),
    ):
        runtime.sessions.connect(
            identifier,
            SessionAdapter.MCP,
            ClientIdentity("agent", "1", "stdio", "same-user"),
            f"trace-connect-{identifier}",
        )
        runtime.sessions.authenticate(identifier, f"trace-auth-{identifier}")
        tokens[identifier] = runtime.sessions.activate(
            identifier,
            ("2026-07-28",),
            grants,
            f"trace-active-{identifier}",
        ).token.value

    denied: list[ControlOutcome] = []
    depth_before = runtime.application.queue.depth(Lane.INTERNAL)
    assert runtime.dispatcher.submit(
        _envelope(
            "property.set",
            "avui://app/demo/view/main/widget/child",
            {"property": "text", "value": "denied"},
            identifier="denied-set",
            session_id="denied-writer",
            capability_token=tokens["denied-writer"],
        ),
        denied.append,
    )
    assert runtime.application.queue.depth(Lane.INTERNAL) == depth_before
    assert denied[0].error is not None
    assert denied[0].error.code is ControlErrorCode.CAPABILITY_DENIED
    assert runtime.child_text.get() == "ready"

    applied: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "property.set",
            "avui://app/demo/view/main/widget/child",
            {"property": "text", "value": "queued"},
            identifier="revoked-before-set",
            session_id="writer",
            capability_token=tokens["writer"],
        ),
        applied.append,
    )
    assert runtime.sessions.revoke("writer", GrantId.PROPERTY_WRITE)
    runtime.application.queue.drain(4096)
    assert applied[0].error is not None
    assert applied[0].error.code is ControlErrorCode.CAPABILITY_DENIED
    assert runtime.child_text.get() == "ready"

    runtime.sessions.grant(
        "writer",
        CapabilityGrant(
            GrantId.PROPERTY_WRITE,
            "avui://app/demo/view/main/widget/child",
        ),
    )
    applied.clear()
    assert runtime.dispatcher.submit(
        _envelope(
            "property.set",
            "avui://app/demo/view/main/widget/child",
            {"property": "text", "value": "granted"},
            identifier="granted-set",
            session_id="writer",
            capability_token=tokens["writer"],
        ),
        applied.append,
    )
    runtime.application.queue.drain(4096)
    assert applied[0].ok
    assert runtime.child_text.get() == "[granted]"


def test_property_set_consent_allow_once_mutates_only_the_parked_request(
    runtime: RuntimeFixture,
) -> None:
    runtime.sessions.connect(
        "consent-writer",
        SessionAdapter.MCP,
        ClientIdentity("agent", "1", "stdio", "same-user"),
        "trace-connect-consent-writer",
    )
    runtime.sessions.authenticate("consent-writer", "trace-auth-consent-writer")
    token = runtime.sessions.activate(
        "consent-writer", ("2026-07-28",), (), "trace-active-consent-writer"
    ).token.value

    def resolve(request: CapabilityPolicyRequest) -> CapabilityPolicyDecision:
        if request.grant is GrantId.PROPERTY_WRITE:
            return CapabilityPolicyDecision.consent(
                ApprovalRisk.MODERATE,
                "Changes one validated widget property.",
            )
        return CapabilityPolicyDecision.denied()

    runtime.dispatcher.close()
    runtime.dispatcher = ControlDispatcher(
        runtime.application.queue,
        runtime.application.scheduler,
        runtime.resolver,
        runtime.sessions,
        runtime.approvals,
        runtime.audit,
        CapabilityPolicyEngine(resolve),
    )
    first: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "property.set",
            "avui://app/demo/view/main/widget/child",
            {"property": "text", "value": "allowed"},
            identifier="consent-set-once",
            session_id="consent-writer",
            capability_token=token,
        ),
        first.append,
    )
    runtime.application.queue.drain(4096)
    assert first[0].error is not None
    assert first[0].error.code is ControlErrorCode.CONSENT_REQUIRED
    assert runtime.child_text.get() == "ready"
    request = runtime.approvals.find("control-1")
    assert request is not None
    assert request.request.capability == "property.write"
    runtime.approvals.present("control-1")
    runtime.approvals.decide_operator(
        "control-1", ApprovalVerdict.ALLOW, ApprovalScope.ONCE
    )
    runtime.application.queue.drain(4096)
    assert first[-1].ok
    assert runtime.child_text.get() == "[allowed]"

    repeated: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "property.set",
            "avui://app/demo/view/main/widget/child",
            {"property": "text", "value": "denied"},
            identifier="consent-set-again",
            session_id="consent-writer",
            capability_token=token,
        ),
        repeated.append,
    )
    runtime.application.queue.drain(4096)
    assert repeated[0].error is not None
    assert repeated[0].error.code is ControlErrorCode.CONSENT_REQUIRED
    assert runtime.child_text.get() == "[allowed]"
    runtime.approvals.present("control-2")
    runtime.approvals.decide_operator("control-2", ApprovalVerdict.DENY)
    runtime.application.queue.drain(4096)
    assert repeated[-1].error is not None
    assert repeated[-1].error.code is ControlErrorCode.CONSENT_DENIED
    assert runtime.child_text.get() == "[allowed]"


def test_revoked_remembered_consent_cannot_execute_parked_mutation(
    runtime: RuntimeFixture,
) -> None:
    remembered = RememberedPolicyRegistry(
        trusted=True,
        default_ttl_ms=60_000,
        wall_time_ms=lambda: 0,
    )
    approvals = ApprovalRegistry(
        "avui://app/demo",
        runtime.application.scheduler,
        runtime.emitter,
        audit=runtime.audit,
        trusted=True,
        remembered_allowed=True,
        remembered_policy=remembered,
    )
    sessions = SessionRegistry(
        "avui://app/demo",
        runtime.application.scheduler,
        runtime.emitter,
        approvals=approvals,
        audit=runtime.audit,
    )
    sessions.connect(
        "remembered-writer",
        SessionAdapter.MCP,
        ClientIdentity("agent", "1", "stdio", "same-user"),
        "trace-connect-remembered-writer",
    )
    sessions.authenticate("remembered-writer", "trace-auth-remembered-writer")
    token = sessions.activate(
        "remembered-writer",
        ("2026-07-28",),
        (),
        "trace-active-remembered-writer",
    ).token.value
    resolver = RuntimeControlObjectResolver(
        runtime.application,
        runtime.tree,
        "main",
        providers=runtime.providers,
        models=runtime.models,
        bindings=runtime.bindings,
        commands=runtime.commands,
        approvals=approvals,
        sessions=sessions,
        diagnostics=runtime.diagnostics,
        snapshots=runtime.snapshots,
    )

    def resolve(request: CapabilityPolicyRequest) -> CapabilityPolicyDecision:
        if request.grant is GrantId.PROPERTY_WRITE:
            return CapabilityPolicyDecision.consent(
                ApprovalRisk.MODERATE,
                "Changes one validated widget property.",
            )
        return CapabilityPolicyDecision.denied()

    dispatcher = ControlDispatcher(
        runtime.application.queue,
        runtime.application.scheduler,
        resolver,
        sessions,
        approvals,
        runtime.audit,
        CapabilityPolicyEngine(resolve, remembered=remembered),
    )
    outcomes: list[ControlOutcome] = []
    assert dispatcher.submit(
        _envelope(
            "property.set",
            "avui://app/demo/view/main/widget/child",
            {"property": "text", "value": "blocked"},
            identifier="remembered-set",
            session_id="remembered-writer",
            capability_token=token,
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert len(outcomes) == 1
    assert outcomes[0].error is not None
    assert outcomes[0].error.code is ControlErrorCode.CONSENT_REQUIRED
    approvals.present("control-1")
    decided = approvals.decide_operator(
        "control-1", ApprovalVerdict.ALLOW, ApprovalScope.REMEMBERED
    )
    assert decided.remembered_policy_id is not None
    assert approvals.revoke_remembered_policy(decided.remembered_policy_id)
    runtime.application.queue.drain(4096)
    assert len(outcomes) == 2
    assert outcomes[-1].error is not None
    assert outcomes[-1].error.code is ControlErrorCode.CAPABILITY_DENIED
    assert runtime.child_text.get() == "ready"

    dispatcher.close()
    sessions.close()
    approvals.close()


def test_external_producer_admission_uses_published_authority_snapshot(
    runtime: RuntimeFixture,
) -> None:
    runtime.sessions.connect(
        "producer",
        SessionAdapter.MCP,
        ClientIdentity("agent", "1", "stdio", "same-user"),
        "trace-connect-producer",
    )
    runtime.sessions.authenticate("producer", "trace-auth-producer")
    activation = runtime.sessions.activate(
        "producer",
        ("2026-07-28",),
        (
            CapabilityGrant(
                GrantId.STATE_READ,
                "avui://app/demo/view/main/widget/*",
            ),
        ),
        "trace-active-producer",
    )
    outcomes: list[ControlOutcome] = []
    with ThreadPoolExecutor(max_workers=1) as executor:
        submitted = executor.submit(
            runtime.dispatcher.submit,
            _envelope(
                "get",
                "avui://app/demo/view/main/widget/root",
                identifier="producer-get",
                session_id="producer",
                capability_token=activation.token.value,
            ),
            outcomes.append,
        ).result()

    assert submitted
    assert outcomes == []
    admitted_audit = [
        record
        for record in runtime.audit.records
        if record.trace_id == "trace-producer-get"
    ]
    assert [record.event for record in admitted_audit] == [
        "operation.invoke",
        "capability.check",
    ]
    assert admitted_audit[1].status == "granted"

    runtime.application.queue.drain(4096)
    assert len(outcomes) == 1
    assert outcomes[0].ok


def test_watch_stream_renews_suspends_resumes_and_rechecks_grants(
    runtime: RuntimeFixture,
) -> None:
    runtime.sessions.connect(
        "watcher",
        SessionAdapter.MCP,
        ClientIdentity("agent", "1", "stdio", "same-user"),
        "trace-connect",
    )
    runtime.sessions.authenticate("watcher", "trace-auth")
    activation = runtime.sessions.activate(
        "watcher",
        ("2026-07-28",),
        (
            CapabilityGrant(
                GrantId.STATE_READ,
                "avui://app/demo/view/main/widget/*",
            ),
        ),
        "trace-active",
    )
    stream: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "watch",
            "avui://app/demo/view/main/widget/root",
            identifier="watch-root",
            timeout_ms=500,
            session_id="watcher",
            capability_token=activation.token.value,
            cancellation_token="cancel-watch-root",
        ),
        stream.append,
    )
    runtime.application.queue.drain(4096)
    assert len(stream) == 1
    initial = stream[0].to_json()["result"]
    assert isinstance(initial, dict)
    assert initial["kind"] == "snapshot"
    assert initial["sequence"] == 1
    assert initial["generation"] == 0
    assert initial["diff"]["value"]["class"] == "widget"
    schema = json.loads(
        (ROOT / "schemas/avui.control.introspection.v1.schema.json").read_text(
            encoding="utf-8"
        )
    )
    Draft202012Validator(
        {"$ref": "#/$defs/ChangeEvent", "$defs": schema["$defs"]}
    ).validate(initial)

    root = runtime.tree.find("root")
    assert root is not None
    assert root.set_availability(Availability.UNAVAILABLE)
    runtime.clock.advance_ms(50)
    assert runtime.application.scheduler.run_due() == 1
    runtime.application.queue.drain(4096)
    assert len(stream) == 2
    changed = stream[-1].to_json()["result"]
    assert isinstance(changed, dict)
    assert changed["kind"] == "changed"
    assert changed["sequence"] == 2
    assert changed["generation"] == 1
    assert changed["diff"]["value"]["state"]["availability"] == "UNAVAILABLE"

    renewals: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "watch",
            "avui://app/demo/view/main/widget/root",
            identifier="renew-root",
            timeout_ms=1_000,
            session_id="watcher",
            capability_token=activation.token.value,
            cancellation_token="cancel-watch-root",
        ),
        renewals.append,
    )
    runtime.application.queue.drain(4096)
    assert len(renewals) == 1
    renewal = renewals[0].to_json()["result"]
    assert isinstance(renewal, dict)
    assert renewal["kind"] == "renewed"
    assert renewal["subscriptionId"] == initial["subscriptionId"]
    assert runtime.dispatcher.counters.active_subscriptions == 1

    runtime.sessions.pause("watcher", "trace-pause", "operator")
    assert root.set_visibility(Visibility.HIDDEN)
    runtime.clock.advance_ms(50)
    assert runtime.application.scheduler.run_due() == 1
    runtime.application.queue.drain(4096)
    assert len(stream) == 2

    runtime.sessions.resume("watcher", "trace-resume")
    runtime.clock.advance_ms(50)
    assert runtime.application.scheduler.run_due() == 1
    runtime.application.queue.drain(4096)
    resumed = stream[-1].to_json()["result"]
    assert isinstance(resumed, dict)
    assert resumed["kind"] == "resumed"
    assert resumed["sequence"] == 3
    assert resumed["generation"] == 2
    assert resumed["diff"]["value"]["state"]["visibility"] == "HIDDEN"

    assert root.set_availability(Availability.ERROR)
    runtime.clock.advance_ms(50)
    assert runtime.application.scheduler.run_due() == 1
    assert runtime.application.queue.drain(1) == 1
    assert runtime.sessions.revoke("watcher", GrantId.STATE_READ)
    runtime.application.queue.drain(4096)
    assert stream[-1].error is not None
    assert stream[-1].error.code is ControlErrorCode.CAPABILITY_DENIED
    assert runtime.dispatcher.counters.active_subscriptions == 0


def test_watch_requires_cancel_key_and_ends_on_cancel_or_expiry(
    runtime: RuntimeFixture,
) -> None:
    with pytest.raises(ControlEnvelopeError, match="cancellationToken"):
        runtime.dispatcher.submit(
            _envelope(
                "watch",
                "avui://app/demo/view/main",
                identifier="missing-cancel",
                capability_token="internal",
                session_id="internal",
            ),
            lambda _outcome: None,
        )

    cancelled: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "watch",
            "avui://app/demo/view/main",
            identifier="cancelled-watch",
            timeout_ms=500,
            capability_token="internal",
            session_id="internal",
            cancellation_token="cancel-view",
        ),
        cancelled.append,
    )
    runtime.application.queue.drain(4096)
    assert cancelled[0].ok
    assert runtime.dispatcher.cancel("cancel-view")
    runtime.application.queue.drain(4096)
    assert cancelled[-1].error is not None
    assert cancelled[-1].error.code is ControlErrorCode.OPERATION_CANCELLED

    expired: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "watch",
            "avui://app/demo/semantree/main",
            identifier="expired-watch",
            timeout_ms=500,
            capability_token="internal",
            session_id="internal",
            cancellation_token="expire-tree",
        ),
        expired.append,
    )
    runtime.application.queue.drain(4096)
    runtime.clock.advance_ms(500)
    assert runtime.application.scheduler.run_due() == 1
    runtime.application.queue.drain(4096)
    assert expired[-1].error is not None
    assert expired[-1].error.code is ControlErrorCode.OPERATION_CANCELLED
    assert expired[-1].error.retryable
    counters = runtime.dispatcher.counters
    assert counters.watch_cancelled == 1
    assert counters.watch_expired == 1
    assert counters.active_subscriptions == 0


def test_watch_coalesces_to_latest_state_under_queue_backpressure(
    runtime: RuntimeFixture,
) -> None:
    stream: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "watch",
            "avui://app/demo/view/main/widget/root",
            identifier="backpressured-watch",
            capability_token="internal",
            session_id="internal",
            cancellation_token="cancel-backpressured-watch",
        ),
        stream.append,
    )
    runtime.application.queue.drain(4096)
    root = runtime.tree.find("root")
    assert root is not None
    for _index in range(lane_capacity(Lane.INTERNAL)):
        assert (
            runtime.application.queue.post(Message(Lane.INTERNAL, lambda: None))
            is PostResult.ACCEPTED
        )

    assert root.set_availability(Availability.LOADING)
    runtime.clock.advance_ms(50)
    assert runtime.application.scheduler.run_due() == 1
    assert runtime.application.queue.drain(65) == 65
    assert len(stream) == 1

    assert root.set_visibility(Visibility.COLLAPSED)
    runtime.clock.advance_ms(50)
    assert runtime.application.scheduler.run_due() == 1
    assert runtime.application.queue.drain(65) == 65
    assert len(stream) == 1
    assert runtime.dispatcher.counters.watch_events_coalesced == 1

    while runtime.application.queue.drain(4096):
        pass
    assert len(stream) == 2
    latest = stream[-1].to_json()["result"]
    assert isinstance(latest, dict)
    assert latest["sequence"] == 3
    assert latest["generation"] == 2
    assert latest["droppedEvents"] == 1
    assert latest["diff"]["value"]["state"]["availability"] == "LOADING"
    assert latest["diff"]["value"]["state"]["visibility"] == "COLLAPSED"

    for _index in range(lane_capacity(Lane.INTERNAL)):
        assert (
            runtime.application.queue.post(Message(Lane.INTERNAL, lambda: None))
            is PostResult.ACCEPTED
        )
    assert root.set_availability(Availability.AVAILABLE)
    runtime.clock.advance_ms(50)
    assert runtime.application.scheduler.run_due() == 1
    assert runtime.application.queue.drain(65) == 65
    runtime.clock.advance_ms(50)
    assert runtime.application.scheduler.run_due() == 1
    assert runtime.application.queue.drain(65) == 65
    while runtime.application.queue.drain(4096):
        pass
    assert len(stream) == 3
    recovered = stream[-1].to_json()["result"]
    assert isinstance(recovered, dict)
    assert recovered["sequence"] == 4
    assert recovered["generation"] == 3
    assert recovered["droppedEvents"] == 1
    assert recovered["diff"]["value"]["state"]["availability"] == "AVAILABLE"


def test_watch_enforces_the_per_session_subscription_bound(
    runtime: RuntimeFixture,
) -> None:
    outcomes: list[ControlOutcome] = []
    for index in range(65):
        assert runtime.dispatcher.submit(
            _envelope(
                "watch",
                "avui://app/demo/view/main",
                identifier=f"bounded-watch-{index}",
                capability_token="internal",
                session_id="internal",
                cancellation_token=f"cancel-bounded-watch-{index}",
            ),
            outcomes.append,
        )
    while runtime.application.queue.drain(4096):
        pass
    assert len(outcomes) == 65
    assert sum(outcome.ok for outcome in outcomes) == 64
    assert outcomes[-1].error is not None
    assert outcomes[-1].error.code is ControlErrorCode.VALIDATION_FAILED
    assert outcomes[-1].error.retryable
    assert runtime.dispatcher.counters.active_subscriptions == 64


def test_approval_decide_is_scoped_idempotent_and_issues_live_grant(
    runtime: RuntimeFixture,
) -> None:
    published = (ROOT / "schemas/avui.control.approval.v1.schema.json").read_text(
        encoding="utf-8"
    )
    packaged = (
        ROOT / "python/avui/schemas/avui.control.approval.v1.schema.json"
    ).read_text(encoding="utf-8")
    assert packaged == published
    approval_schema = json.loads(published)
    Draft202012Validator.check_schema(approval_schema)
    tokens: dict[str, str] = {}
    for identifier, grants in (
        (
            "manager",
            (CapabilityGrant(GrantId.APPROVAL_MANAGE, "filesystem.*"),),
        ),
        ("requester", ()),
    ):
        runtime.sessions.connect(
            identifier,
            SessionAdapter.MCP,
            ClientIdentity(identifier, "1", "stdio", "same-user"),
            f"trace-connect-{identifier}",
        )
        runtime.sessions.authenticate(identifier, f"trace-auth-{identifier}")
        activation = runtime.sessions.activate(
            identifier,
            ("2026-07-28",),
            grants,
            f"trace-active-{identifier}",
        )
        tokens[identifier] = activation.token.value

    runtime.approvals.create(
        ApprovalRequest(
            "apr-grant",
            "filesystem.write",
            "command.invoke",
            "avui://app/demo/model/output",
            {"path": "[redacted]"},
            ApprovalOrigin(ApprovalOriginKind.EXTERNAL, "requester"),
            ApprovalRisk.HIGH,
            "trace-request",
            "Writes the selected output.",
            session_id="requester",
        )
    )
    runtime.approvals.present("apr-grant")
    decisions: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "approval.decide",
            "avui://app/demo/approval/apr-grant",
            {"outcome": "allow", "scope": "scoped"},
            identifier="decide-grant",
            session_id="manager",
            capability_token=tokens["manager"],
        ),
        decisions.append,
    )
    runtime.application.queue.drain(4096)
    assert decisions[0].to_json()["result"] == {
        "outcome": "allow",
        "scope": "scoped",
        "traceId": "trace-request",
    }
    Draft202012Validator(approval_schema["$defs"]["ApprovalResult"]).validate(
        decisions[0].to_json()["result"]
    )
    assert (
        runtime.sessions.authorize(
            "requester",
            tokens["requester"],
            GrantId.FS_WRITE,
            "avui://app/demo/model/output",
        )
        is AuthorizationResult.GRANTED
    )
    assert (
        runtime.sessions.authorize(
            "requester",
            tokens["requester"],
            GrantId.FS_WRITE,
            "avui://app/demo/model/other",
        )
        is AuthorizationResult.OUT_OF_SCOPE
    )

    duplicate: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "approval.decide",
            "avui://app/demo/approval/apr-grant",
            {"outcome": "deny"},
            identifier="decide-duplicate",
            session_id="manager",
            capability_token=tokens["manager"],
        ),
        duplicate.append,
    )
    runtime.application.queue.drain(4096)
    assert duplicate[0].to_json()["result"] == decisions[0].to_json()["result"]
    assert [
        record.event
        for record in runtime.audit.records
        if record.trace_id == "trace-request"
    ] == [
        "approval.requested",
        "approval.presented",
        "approval.decided",
    ]
    decision_audit = [
        record
        for record in runtime.audit.records
        if record.trace_id == "trace-decide-grant"
    ]
    assert [record.event for record in decision_audit] == [
        "operation.invoke",
        "capability.check",
        "operation.result",
    ]
    assert all(
        record.approval_ref == "avui://app/demo/approval/apr-grant"
        for record in decision_audit
    )


def test_approval_decide_rejects_self_approval_and_wrong_capability_scope(
    runtime: RuntimeFixture,
) -> None:
    runtime.sessions.connect(
        "self",
        SessionAdapter.MCP,
        ClientIdentity("self", "1", "stdio", "same-user"),
        "trace-connect-self",
    )
    runtime.sessions.authenticate("self", "trace-auth-self")
    activation = runtime.sessions.activate(
        "self",
        ("2026-07-28",),
        (CapabilityGrant(GrantId.APPROVAL_MANAGE, "network.*"),),
        "trace-active-self",
    )
    for identifier, session_id in (("self-request", "self"), ("wrong-scope", "")):
        runtime.approvals.create(
            ApprovalRequest(
                identifier,
                "filesystem.write",
                "command.invoke",
                "avui://app/demo/model/output",
                {},
                ApprovalOrigin(ApprovalOriginKind.EXTERNAL, "agent"),
                ApprovalRisk.HIGH,
                f"trace-{identifier}",
                "Writes output.",
                session_id=session_id,
            )
        )
        runtime.approvals.present(identifier)
        outcomes: list[ControlOutcome] = []
        assert runtime.dispatcher.submit(
            _envelope(
                "approval.decide",
                f"avui://app/demo/approval/{identifier}",
                {"outcome": "allow", "scope": "once"},
                identifier=f"decide-{identifier}",
                session_id="self",
                capability_token=activation.token.value,
            ),
            outcomes.append,
        )
        runtime.application.queue.drain(4096)
        assert outcomes[0].error is not None
        assert outcomes[0].error.code is ControlErrorCode.CAPABILITY_DENIED


def test_consent_required_parks_and_allow_once_resumes_only_one_envelope(
    runtime: RuntimeFixture,
) -> None:
    runtime.sessions.connect(
        "requester",
        SessionAdapter.MCP,
        ClientIdentity("agent", "1", "stdio", "same-user"),
        "trace-connect",
    )
    runtime.sessions.authenticate("requester", "trace-auth")
    activation = runtime.sessions.activate(
        "requester", ("2026-07-28",), (), "trace-active"
    )

    def resolve(request: CapabilityPolicyRequest) -> CapabilityPolicyDecision:
        if (
            request.grant is GrantId.STATE_READ
            and request.authorization is AuthorizationResult.DENIED
        ):
            return CapabilityPolicyDecision.consent(
                ApprovalRisk.MODERATE,
                "Reads the selected live widget state.",
            )
        return (
            CapabilityPolicyDecision.granted()
            if request.authorization is AuthorizationResult.GRANTED
            else CapabilityPolicyDecision.denied()
        )

    policy = CapabilityPolicyEngine(resolve)
    assert policy.redact_arguments({"apiToken": "secret", "plain": "visible"}) == {
        "apiToken": "***REDACTED***",
        "plain": "visible",
    }
    runtime.dispatcher.close()
    runtime.dispatcher = ControlDispatcher(
        runtime.application.queue,
        runtime.application.scheduler,
        runtime.resolver,
        runtime.sessions,
        runtime.approvals,
        runtime.audit,
        policy,
    )
    outcomes: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "get",
            "avui://app/demo/view/main/widget/root",
            identifier="get-once",
            session_id="requester",
            capability_token=activation.token.value,
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert len(outcomes) == 1
    assert outcomes[0].error is not None
    assert outcomes[0].error.code is ControlErrorCode.CONSENT_REQUIRED
    assert outcomes[0].error.context is not None
    assert outcomes[0].error.context["approval"] == "avui://app/demo/approval/control-1"
    assert runtime.dispatcher.counters.active_parked == 1
    requested = runtime.approvals.find("control-1")
    assert requested is not None
    assert requested.request.risk is ApprovalRisk.MODERATE
    assert requested.request.session_id == "requester"

    runtime.approvals.present("control-1")
    runtime.approvals.decide_operator(
        "control-1", ApprovalVerdict.ALLOW, ApprovalScope.ONCE
    )
    runtime.application.queue.drain(4096)
    assert len(outcomes) == 2
    assert outcomes[-1].ok
    assert (
        runtime.sessions.authorize(
            "requester",
            activation.token.value,
            GrantId.STATE_READ,
            "avui://app/demo/view/main/widget/root",
        )
        is AuthorizationResult.DENIED
    )

    repeated: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "get",
            "avui://app/demo/view/main/widget/root",
            identifier="get-again",
            session_id="requester",
            capability_token=activation.token.value,
        ),
        repeated.append,
    )
    runtime.application.queue.drain(4096)
    assert len(repeated) == 1
    assert repeated[0].error is not None
    assert repeated[0].error.code is ControlErrorCode.CONSENT_REQUIRED
    runtime.approvals.present("control-2")
    runtime.approvals.decide_operator("control-2", ApprovalVerdict.DENY)
    runtime.application.queue.drain(4096)
    assert len(repeated) == 2
    assert repeated[-1].error is not None
    assert repeated[-1].error.code is ControlErrorCode.CONSENT_DENIED

    correlated = [
        record
        for record in runtime.audit.records
        if record.trace_id == "trace-get-once"
    ]
    assert [record.event for record in correlated] == [
        "operation.invoke",
        "capability.check",
        "approval.requested",
        "approval.presented",
        "approval.decided",
        "operation.result",
    ]
    assert correlated[1].capability_check is not None
    assert correlated[1].capability_check.result == "consent-required"
    assert correlated[-1].approval_ref == "avui://app/demo/approval/control-1"
    counters = runtime.dispatcher.counters
    assert counters.active_parked == 0
    assert counters.consent_required == 2
    assert counters.consent_resumed == 1
    assert counters.consent_denied == 1


def test_consent_timeout_and_close_race_finish_parked_envelope_once(
    runtime: RuntimeFixture,
) -> None:
    runtime.sessions.connect(
        "requester",
        SessionAdapter.MCP,
        ClientIdentity("agent", "1", "stdio", "same-user"),
        "trace-connect",
    )
    runtime.sessions.authenticate("requester", "trace-auth")
    activation = runtime.sessions.activate(
        "requester", ("2026-07-28",), (), "trace-active"
    )
    runtime.dispatcher.close()
    runtime.dispatcher = ControlDispatcher(
        runtime.application.queue,
        runtime.application.scheduler,
        runtime.resolver,
        runtime.sessions,
        runtime.approvals,
        runtime.audit,
        CapabilityPolicyEngine(
            lambda _request: CapabilityPolicyDecision.consent(
                ApprovalRisk.LOW,
                "Reads one live object.",
                timeout_ms=1_000,
            )
        ),
    )
    timed: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "get",
            "avui://app/demo/view/main/widget/root",
            identifier="timed",
            session_id="requester",
            capability_token=activation.token.value,
        ),
        timed.append,
    )
    runtime.application.queue.drain(4096)
    assert len(timed) == 1
    runtime.clock.advance_ms(1_000)
    assert runtime.application.scheduler.run_due() == 1
    runtime.application.queue.drain(4096)
    assert len(timed) == 2
    assert timed[-1].error is not None
    assert timed[-1].error.code is ControlErrorCode.CONSENT_DENIED
    timed_record = runtime.approvals.find("control-1")
    assert timed_record is not None
    assert timed_record.state.value == "TIMED_OUT"

    raced: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "get",
            "avui://app/demo/view/main/widget/root",
            identifier="raced",
            session_id="requester",
            capability_token=activation.token.value,
        ),
        raced.append,
    )
    runtime.application.queue.drain(4096)
    runtime.approvals.present("control-2")
    runtime.approvals.decide_operator(
        "control-2", ApprovalVerdict.ALLOW, ApprovalScope.ONCE
    )
    runtime.dispatcher.close()
    assert len(raced) == 2
    assert raced[-1].error is not None
    assert raced[-1].error.code is ControlErrorCode.OPERATION_CANCELLED
    runtime.application.queue.drain(4096)
    assert len(raced) == 2
    assert runtime.dispatcher.counters.cancelled_on_close == 1


def test_consent_continuation_rejection_finishes_parked_envelope_once(
    runtime: RuntimeFixture,
) -> None:
    runtime.sessions.connect(
        "requester",
        SessionAdapter.MCP,
        ClientIdentity("agent", "1", "stdio", "same-user"),
        "trace-connect",
    )
    runtime.sessions.authenticate("requester", "trace-auth")
    activation = runtime.sessions.activate(
        "requester", ("2026-07-28",), (), "trace-active"
    )
    runtime.dispatcher.close()
    runtime.dispatcher = ControlDispatcher(
        runtime.application.queue,
        runtime.application.scheduler,
        runtime.resolver,
        runtime.sessions,
        runtime.approvals,
        runtime.audit,
        CapabilityPolicyEngine(
            lambda _request: CapabilityPolicyDecision.consent(
                ApprovalRisk.LOW,
                "Reads one live object.",
            )
        ),
    )
    outcomes: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "get",
            "avui://app/demo/view/main/widget/root",
            identifier="rejected-continuation",
            session_id="requester",
            capability_token=activation.token.value,
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert len(outcomes) == 1
    for _ in range(lane_capacity(Lane.INTERNAL)):
        assert (
            runtime.application.queue.post(Message(Lane.INTERNAL))
            is PostResult.ACCEPTED
        )
    runtime.approvals.present("control-1")
    runtime.approvals.decide_operator(
        "control-1", ApprovalVerdict.ALLOW, ApprovalScope.ONCE
    )
    assert len(outcomes) == 2
    assert outcomes[-1].error is not None
    assert outcomes[-1].error.code is ControlErrorCode.OPERATION_CANCELLED
    counters = runtime.dispatcher.counters
    assert counters.active_parked == 0
    assert counters.consent_continuation_rejected == 1
    while runtime.application.queue.depth(Lane.INTERNAL):
        runtime.application.queue.drain(4096)
    assert len(outcomes) == 2


def test_consent_parking_has_a_hard_bound(runtime: RuntimeFixture) -> None:
    runtime.sessions.connect(
        "requester",
        SessionAdapter.MCP,
        ClientIdentity("agent", "1", "stdio", "same-user"),
        "trace-connect",
    )
    runtime.sessions.authenticate("requester", "trace-auth")
    activation = runtime.sessions.activate(
        "requester", ("2026-07-28",), (), "trace-active"
    )
    runtime.dispatcher.close()
    runtime.dispatcher = ControlDispatcher(
        runtime.application.queue,
        runtime.application.scheduler,
        runtime.resolver,
        runtime.sessions,
        runtime.approvals,
        runtime.audit,
        CapabilityPolicyEngine(
            lambda _request: CapabilityPolicyDecision.consent(
                ApprovalRisk.LOW,
                "Reads one live object.",
            )
        ),
    )
    maximum = 64
    outcomes: list[list[ControlOutcome]] = [[] for _ in range(maximum + 1)]
    for index in range(maximum):
        assert runtime.dispatcher.submit(
            _envelope(
                "get",
                "avui://app/demo/view/main/widget/root",
                identifier=f"bounded-{index}",
                session_id="requester",
                capability_token=activation.token.value,
            ),
            outcomes[index].append,
        )
        runtime.application.queue.drain(4096)
        assert len(outcomes[index]) == 1
        assert outcomes[index][0].error is not None
        assert outcomes[index][0].error.code is ControlErrorCode.CONSENT_REQUIRED
    assert runtime.dispatcher.submit(
        _envelope(
            "get",
            "avui://app/demo/view/main/widget/root",
            identifier="bounded-overflow",
            session_id="requester",
            capability_token=activation.token.value,
        ),
        outcomes[-1].append,
    )
    runtime.application.queue.drain(4096)
    assert len(outcomes[-1]) == 1
    assert outcomes[-1][0].error is not None
    assert outcomes[-1][0].error.code is ControlErrorCode.CONSENT_DENIED
    counters = runtime.dispatcher.counters
    assert counters.active_parked == maximum
    assert counters.consent_required == maximum
    assert counters.consent_denied == 1
    assert runtime.approvals.find("control-65") is None


def test_live_resolution_and_deadline_are_checked_when_queue_executes(
    runtime: RuntimeFixture,
) -> None:
    outcomes: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope("inspect", "avui://app/demo/view/main/widget/root"),
        outcomes.append,
    )
    assert runtime.tree.unmount("root") is not None
    runtime.application.queue.drain(4096)
    assert outcomes[0].error is not None
    assert outcomes[0].error.code is ControlErrorCode.ADDRESS_UNRESOLVABLE

    outcomes.clear()
    assert runtime.dispatcher.submit(
        _envelope(
            "inspect",
            "avui://app/demo",
            identifier="timeout",
            timeout_ms=500,
        ),
        outcomes.append,
    )
    runtime.clock.advance_ms(500)
    runtime.application.queue.drain(4096)
    assert outcomes[0].error is not None
    assert outcomes[0].error.code is ControlErrorCode.OPERATION_TIMEOUT


def test_lifecycle_control_uses_view_and_session_owners_and_audits(
    runtime: RuntimeFixture,
) -> None:
    def run(request: ControlEnvelope) -> ControlOutcome:
        outcomes: list[ControlOutcome] = []
        assert runtime.dispatcher.submit(request, outcomes.append)
        runtime.application.queue.drain(4096)
        assert len(outcomes) == 1
        return outcomes[0]

    stopped_view = run(
        _envelope(
            "lifecycle.control",
            "avui://app/demo/view/metrics",
            {"action": "stop", "reason": "operator closed metrics"},
            identifier="lifecycle-view",
            session_id="internal",
            capability_token="internal",
        )
    )
    assert stopped_view.to_json()["result"] == {
        "action": "stop",
        "from": "INACTIVE",
        "to": "TERMINATED",
    }

    runtime.sessions.connect(
        "worker",
        SessionAdapter.MCP,
        ClientIdentity("worker", "1", "stdio", "same-user"),
        "trace-connect-worker",
    )
    runtime.sessions.authenticate("worker", "trace-auth-worker")
    runtime.sessions.activate(
        "worker", ("2026-07-28",), (), "trace-active-worker"
    )
    target = "avui://app/demo/session/worker"
    for action, source, destination in (
        ("pause", "ACTIVE", "PAUSED"),
        ("resume", "PAUSED", "ACTIVE"),
        ("quarantine", "ACTIVE", "QUARANTINED"),
        ("stop", "QUARANTINED", "DISCONNECTED"),
    ):
        outcome = run(
            _envelope(
                "lifecycle.control",
                target,
                {"action": action},
                identifier=f"lifecycle-{action}",
                session_id="internal",
                capability_token="internal",
            )
        )
        assert outcome.to_json()["result"] == {
            "action": action,
            "from": source,
            "to": destination,
        }
    assert runtime.sessions.find("worker") is None
    assert len(
        [
            record
            for record in runtime.audit.records
            if record.event == "lifecycle.control" and record.status == "succeeded"
        ]
    ) == 5


def test_lifecycle_control_stops_application_through_ordered_shutdown(
    runtime: RuntimeFixture,
) -> None:
    runtime.application.set_step_hook(
        "commit_first_frame",
        lambda app: app.confirm_first_frame_committed(),
    )
    runtime.application.run_startup()
    assert runtime.application.state is AppState.RUNNING
    outcomes: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "lifecycle.control",
            "avui://app/demo",
            {"action": "stop", "reason": "agent requested stop"},
            identifier="lifecycle-app-stop",
            session_id="internal",
            capability_token="internal",
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert outcomes[0].to_json()["result"] == {
        "action": "stop",
        "from": "RUNNING",
        "to": "TERMINATED",
    }
    assert runtime.application.state is AppState.TERMINATED
    assert runtime.application.shutdown_reason == "agent requested stop"
    assert set(SHUTDOWN_STEPS).issubset(runtime.application.executed_steps)


def test_lifecycle_control_requires_consent_and_rejects_self_control(
    runtime: RuntimeFixture,
) -> None:
    runtime.sessions.connect(
        "controller",
        SessionAdapter.MCP,
        ClientIdentity("controller", "1", "stdio", "same-user"),
        "trace-connect-controller",
    )
    runtime.sessions.authenticate("controller", "trace-auth-controller")
    token = runtime.sessions.activate(
        "controller", ("2026-07-28",), (), "trace-active-controller"
    ).token.value
    runtime.sessions.connect(
        "target",
        SessionAdapter.MCP,
        ClientIdentity("target", "1", "stdio", "same-user"),
        "trace-connect-target",
    )
    runtime.sessions.authenticate("target", "trace-auth-target")
    runtime.sessions.activate(
        "target", ("2026-07-28",), (), "trace-active-target"
    )

    outcomes: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "lifecycle.control",
            "avui://app/demo/session/target",
            {"action": "pause", "reason": "operator review"},
            identifier="lifecycle-consent",
            session_id="controller",
            capability_token=token,
        ),
        outcomes.append,
    )
    runtime.application.queue.drain(4096)
    assert len(outcomes) == 1
    assert outcomes[0].error is not None
    assert outcomes[0].error.code is ControlErrorCode.CONSENT_REQUIRED
    request = runtime.approvals.find("control-1")
    assert request is not None
    assert request.request.capability == "lifecycle.control"
    assert request.request.arguments == {
        "action": "pause",
        "reason": "operator review",
    }
    runtime.approvals.present("control-1")
    runtime.approvals.decide_operator(
        "control-1", ApprovalVerdict.ALLOW, ApprovalScope.ONCE
    )
    runtime.application.queue.drain(4096)
    assert len(outcomes) == 2
    assert outcomes[-1].result is not None
    assert outcomes[-1].result["to"] == "PAUSED"
    target = runtime.sessions.find("target")
    assert target is not None and target.state is SessionState.PAUSED

    self_outcomes: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "lifecycle.control",
            "avui://app/demo/session/controller",
            {"action": "stop"},
            identifier="lifecycle-self",
            session_id="controller",
            capability_token=token,
        ),
        self_outcomes.append,
    )
    assert len(self_outcomes) == 1
    assert self_outcomes[0].error is not None
    assert self_outcomes[0].error.code is ControlErrorCode.CAPABILITY_DENIED
    assert runtime.approvals.find("control-2") is None
    controller = runtime.sessions.find("controller")
    assert controller is not None and controller.state is SessionState.ACTIVE

    runtime.sessions.connect(
        "recheck",
        SessionAdapter.MCP,
        ClientIdentity("recheck", "1", "stdio", "same-user"),
        "trace-connect-recheck",
    )
    runtime.sessions.authenticate("recheck", "trace-auth-recheck")
    runtime.sessions.activate(
        "recheck", ("2026-07-28",), (), "trace-active-recheck"
    )
    recheck_target = "avui://app/demo/session/recheck"
    runtime.sessions.grant(
        "controller", CapabilityGrant(GrantId.LIFECYCLE_CONTROL, recheck_target)
    )
    runtime.dispatcher.close()
    runtime.dispatcher = ControlDispatcher(
        runtime.application.queue,
        runtime.application.scheduler,
        runtime.resolver,
        runtime.sessions,
        runtime.approvals,
        runtime.audit,
        CapabilityPolicyEngine(
            lambda request: (
                CapabilityPolicyDecision.granted()
                if request.authorization is AuthorizationResult.GRANTED
                else CapabilityPolicyDecision.denied()
            )
        ),
    )

    revoked: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "lifecycle.control",
            recheck_target,
            {"action": "pause"},
            identifier="lifecycle-revoked",
            session_id="controller",
            capability_token=token,
        ),
        revoked.append,
    )
    assert runtime.sessions.revoke("controller", GrantId.LIFECYCLE_CONTROL)
    runtime.application.queue.drain(4096)
    assert revoked[0].error is not None
    assert revoked[0].error.code is ControlErrorCode.CAPABILITY_DENIED
    recheck = runtime.sessions.find("recheck")
    assert recheck is not None and recheck.state is SessionState.ACTIVE

    runtime.sessions.grant(
        "controller", CapabilityGrant(GrantId.LIFECYCLE_CONTROL, recheck_target)
    )
    granted: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope(
            "lifecycle.control",
            recheck_target,
            {"action": "pause"},
            identifier="lifecycle-granted",
            session_id="controller",
            capability_token=token,
        ),
        granted.append,
    )
    runtime.application.queue.drain(4096)
    assert granted[0].ok
    recheck = runtime.sessions.find("recheck")
    assert recheck is not None and recheck.state is SessionState.PAUSED


def test_invalid_arguments_fail_before_queue_admission(runtime: RuntimeFixture) -> None:
    depth = runtime.application.queue.depth(Lane.INTERNAL)
    with pytest.raises(ControlEnvelopeError):
        runtime.dispatcher.submit(
            _envelope("inspect", "avui://app/demo", {"depth": 1}),
            lambda _outcome: None,
        )
    with pytest.raises(ControlEnvelopeError):
        runtime.dispatcher.submit(
            _envelope("list", "avui://app/demo", {"pageSize": 0}),
            lambda _outcome: None,
        )
    with pytest.raises(ControlEnvelopeError):
        runtime.dispatcher.submit(
            _envelope(
                "get",
                "avui://app/demo/semantree/main",
                {"depth": 1},
                capability_token="internal",
            ),
            lambda _outcome: None,
        )
    with pytest.raises(ControlEnvelopeError):
        runtime.dispatcher.submit(
            _envelope("list", "avui://app/demo", {"cursor": "1" * 257}),
            lambda _outcome: None,
        )
    with pytest.raises(ControlEnvelopeError):
        runtime.dispatcher.submit(
            _envelope("snapshot.capture", "avui://app/demo", {"force": True}),
            lambda _outcome: None,
        )
    with pytest.raises(ControlEnvelopeError):
        runtime.dispatcher.submit(
            _envelope("snapshot.restore", "avui://app/demo"),
            lambda _outcome: None,
        )
    with pytest.raises(ControlEnvelopeError):
        runtime.dispatcher.submit(
            _envelope(
                "snapshot.restore",
                "avui://app/demo",
                {"snapshot": "avui://app/other/snapshot/snap-1"},
            ),
            lambda _outcome: None,
        )
    with pytest.raises(ControlEnvelopeError):
        runtime.dispatcher.submit(
            _envelope("lifecycle.control", "avui://app/demo"),
            lambda _outcome: None,
        )
    with pytest.raises(ControlEnvelopeError):
        runtime.dispatcher.submit(
            _envelope(
                "lifecycle.control",
                "avui://app/demo/view/main",
                {"action": "pause"},
            ),
            lambda _outcome: None,
        )
    with pytest.raises(ControlEnvelopeError):
        runtime.dispatcher.submit(
            _envelope(
                "lifecycle.control",
                "avui://app/demo/session/missing",
                {"action": "stop", "extra": True},
            ),
            lambda _outcome: None,
        )
    assert runtime.application.queue.depth(Lane.INTERNAL) == depth


def test_close_cancels_pending_and_leaves_queued_callback_inert(
    runtime: RuntimeFixture,
) -> None:
    outcomes: list[ControlOutcome] = []
    assert runtime.dispatcher.submit(
        _envelope("inspect", "avui://app/demo", identifier="closing"),
        outcomes.append,
    )
    runtime.dispatcher.close()
    assert len(outcomes) == 1
    assert outcomes[0].id == "closing"
    assert outcomes[0].trace_id == "trace-closing"
    assert outcomes[0].error is not None
    assert outcomes[0].error.code is ControlErrorCode.OPERATION_CANCELLED
    runtime.application.queue.drain(4096)
    assert len(outcomes) == 1
    assert runtime.dispatcher.counters.cancelled_on_close == 1


def test_queue_backpressure_and_completion_failure_are_contained(
    runtime: RuntimeFixture,
) -> None:
    rejected: list[ControlOutcome] = []
    for _ in range(lane_capacity(Lane.INTERNAL)):
        assert (
            runtime.application.queue.post(Message(Lane.INTERNAL))
            is PostResult.ACCEPTED
        )
    assert not runtime.dispatcher.submit(
        _envelope("inspect", "avui://app/demo", identifier="rejected"),
        rejected.append,
    )
    assert runtime.dispatcher.counters.rejected == 1
    assert rejected == []
    rejected_audit = [
        record
        for record in runtime.audit.records
        if record.trace_id == "trace-rejected"
    ]
    assert [record.event for record in rejected_audit] == [
        "operation.invoke",
        "operation.result",
    ]
    assert rejected_audit[1].error_code == "operation.cancelled"
    while runtime.application.queue.depth(Lane.INTERNAL):
        runtime.application.queue.drain(4096)

    def fail_completion(_outcome: object) -> None:
        raise RuntimeError("consumer failed")

    assert runtime.dispatcher.submit(
        _envelope("inspect", "avui://app/demo", identifier="callback"),
        fail_completion,
    )
    runtime.application.queue.drain(4096)
    counters = runtime.dispatcher.counters
    assert counters.completed == 1
    assert counters.completion_failures == 1
