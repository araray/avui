"""MCP adapters wired through the C1 adapter-host seam.

Every flow registers the adapter with the application-scoped AdapterHost,
starts it only after explicit enablement, and drives the projection core
through the AdapterSessionApi: one neutral session per peer, and every
envelope re-entering the seam's per-request rechecks (AVUI-CTL-008…018,
AVUI-MCP-012).
"""

from __future__ import annotations

from collections.abc import Generator

import pytest

from avui.control import (
    AdapterHost,
    AdapterHostError,
    ApprovalRegistry,
    AuditLog,
    CapabilityGrant,
    ClientIdentity,
    CommandInvocationAdmission,
    CommandInvocationResult,
    CommandInvocationStart,
    ControlDispatcher,
    GrantId,
    InspectionReport,
    ObjectState,
    PropertySetResult,
    SessionAdapter,
    SessionRegistry,
    SessionState,
    WatchSnapshot,
)
from avui.mcp import (
    MCP_BASELINE,
    CommandToolField,
    CommandToolSource,
    McpClientAdapter,
    McpPromptArgument,
    McpPromptTemplate,
    McpServerAdapter,
    McpServerDescriptor,
    McpServerError,
    McpServerExposure,
)
from avui.runtime import Event, EventEmitter, RuntimeQueue, Scheduler, VirtualClock

IDENTITY = ClientIdentity("orchestrator", "1.0", "stdio", "same-user")


class FakeResolver:
    """Canned resolver: these tests prove seam wiring, not resolver behavior."""

    def inspect(self, canonical_target: str) -> InspectionReport:
        return InspectionReport("view", "main", "fake inspection", ())

    def list(self, canonical_scope: str) -> tuple[str, ...]:
        if canonical_scope == "avui://app/demo":
            return ("avui://app/demo/view/main",)
        if canonical_scope == "avui://app/demo/view/main":
            return ("avui://app/demo/view/main/widget/status",)
        return ()

    def get(self, canonical_target: str) -> ObjectState:
        return ObjectState("widget", "status", canonical_target, {"value": "ok"})

    def watch_snapshot(self, canonical_target: str) -> WatchSnapshot:
        return WatchSnapshot("widget", "status", canonical_target, {"value": "ok"})

    def command_invocation_admission(
        self, canonical_target: str, arguments: dict[str, object]
    ) -> CommandInvocationAdmission:
        return CommandInvocationAdmission("command.invoke", canonical_target, arguments)

    def property_set(self, canonical_target, property_name, value):
        return PropertySetResult(value)

    def focus_set(self, canonical_target):
        return None

    def provider_refresh(self, canonical_target, run_id):
        return None

    def binding_update(self, canonical_target):
        return None

    def scroll_to(self, canonical_target, row, column, anchor):
        return None

    def selection_apply(self, canonical_target, ranges):
        return None

    def input_inject(self, canonical_target, events, trace_id):
        return None

    def command_invoke(
        self, canonical_target, arguments, trace_id, admission, completion
    ):
        return CommandInvocationStart(
            "corr-1", CommandInvocationResult("completed", "corr-1")
        )

    def command_cancel(self, correlation_id, reason):
        return True

    def model_export(self, canonical_target, request, correlation_id, completion):
        return None

    def model_export_cancel(self, correlation_id, reason):
        return True

    def snapshot_capture(self, canonical_target, correlation_id, completion):
        return None

    def snapshot_restore(
        self, canonical_target, snapshot_address, correlation_id, completion
    ):
        return None

    def snapshot_cancel(self, correlation_id, reason):
        return True

    def lifecycle_control(self, canonical_target, action, reason, trace_id):
        return None


class Harness:
    def __init__(self) -> None:
        self.queue = RuntimeQueue()
        self.clock = VirtualClock()
        self.scheduler = Scheduler(self.clock, self.queue)
        self.sequence = 0
        self.events: list[Event] = []
        self.next_token = 0

        def next_sequence() -> int:
            self.sequence += 1
            return self.sequence

        def token_factory() -> str:
            self.next_token += 1
            return f"capt_deterministic_token_{self.next_token:04d}"

        self.emitter = EventEmitter(next_sequence, self.clock, "mcp-adapter-test")
        self.audit = AuditLog()
        self.approvals = ApprovalRegistry(
            "avui://app/demo",
            self.scheduler,
            self.emitter,
            self.events.append,
            audit=self.audit,
        )
        self.sessions = SessionRegistry(
            "avui://app/demo",
            self.scheduler,
            self.emitter,
            self.events.append,
            approvals=self.approvals,
            token_factory=token_factory,
            audit=self.audit,
        )
        self.resolver = FakeResolver()
        self.dispatcher = ControlDispatcher(
            self.queue,
            self.scheduler,
            self.resolver,
            sessions=self.sessions,
            approvals=self.approvals,
            audit=self.audit,
        )
        self.host = AdapterHost(
            "avui://app/demo",
            self.queue,
            self.scheduler,
            self.sessions,
            self.approvals,
            self.dispatcher,
            audit=self.audit,
        )
        self.notifications: list[tuple[str, dict[str, object]]] = []
        self.adapter = McpServerAdapter(
            app_address="avui://app/demo",
            exposure=McpServerExposure(
                resource_classes=("view", "widget"),
                operation_tools=("property.set",),
                prompts=(
                    McpPromptTemplate(
                        "triage-provider",
                        "Triage a failing provider",
                        "Inspect provider {provider} and report the last "
                        "{limit} diagnostics.",
                        (
                            McpPromptArgument("provider", "provider id", True),
                            McpPromptArgument("limit", "diagnostic count", False),
                        ),
                    ),
                ),
            ),
            server_info={"name": "demo", "version": "1.0.0"},
            grant_issuer=lambda _identity, _version: (
                CapabilityGrant(GrantId.TREE_READ, "*"),
                CapabilityGrant(GrantId.STATE_READ, "*"),
                CapabilityGrant(GrantId.PROPERTY_WRITE, "*"),
            ),
            command_sources=lambda: (
                CommandToolSource(
                    "note.append",
                    "Append a note",
                    "Append one note",
                    (CommandToolField("text", "string", True),),
                ),
            ),
            pump=self.drain,
            notification_sink=lambda method, params: self.notifications.append(
                (method, dict(params))
            ),
            cancel=self.dispatcher.cancel,
            reject=self.sessions.reject,
        )
        self.host.register_adapter(self.adapter)

    def drain(self) -> None:
        self.queue.drain(4096)

    def start(self):
        self.host.set_enabled("mcp", True, "author")
        self.host.start("mcp")
        core = self.adapter.core
        assert core is not None
        return core

    def connect(self, peer_id: str = "peer-1"):
        core = self.start()
        core.open_peer(peer_id, IDENTITY)
        response = core.handle_message(
            peer_id,
            {
                "jsonrpc": "2.0",
                "id": 0,
                "method": "initialize",
                "params": {
                    "protocolVersion": MCP_BASELINE,
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1"},
                },
            },
        )
        assert response is not None and "result" in response
        return core

    def call(self, core, arguments, request_id=1, peer_id="peer-1"):
        return core.handle_message(
            peer_id,
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "tools/call",
                "params": {"name": "avui:property.set", "arguments": arguments},
            },
        )

    def close(self) -> None:
        self.host.close()
        self.dispatcher.close()
        self.sessions.close()
        self.approvals.close()
        self.audit.close()
        self.queue.drain(4096)


@pytest.fixture
def harness() -> Generator[Harness, None, None]:
    selected = Harness()
    try:
        yield selected
    finally:
        selected.close()


def test_registration_start_stop_through_the_host(harness: Harness) -> None:
    assert harness.host.is_enabled("mcp") is False
    assert harness.host.is_running("mcp") is False
    assert harness.adapter.core is None
    with pytest.raises(AdapterHostError):
        harness.host.start("mcp")
    assert harness.adapter.core is None

    core = harness.connect()
    assert harness.host.is_running("mcp") is True
    assert harness.adapter.core is core

    harness.host.stop("mcp")
    assert harness.host.is_running("mcp") is False
    assert harness.adapter.core is None
    # stop() is idempotent and tears the peer session down through the
    # ordinary path.
    assert harness.sessions.find("peer-1") is None
    harness.host.stop("mcp")


def test_one_c1_session_per_peer(harness: Harness) -> None:
    core = harness.connect()
    record = harness.sessions.find("peer-1")
    assert record is not None
    assert record.state is SessionState.ACTIVE
    assert record.adapter is SessionAdapter.MCP
    with pytest.raises(McpServerError):
        core.open_peer("peer-1", IDENTITY)
    snapshot = harness.host.snapshot("mcp")
    assert [view.identifier for view in snapshot.sessions] == ["peer-1"]


def test_requests_flow_through_the_rechecked_seam(harness: Harness) -> None:
    core = harness.connect()
    listed = core.handle_message(
        "peer-1", {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    )
    assert listed is not None
    names = [tool["name"] for tool in listed["result"]["tools"]]
    assert names == ["avui:property.set", "note.append"]

    applied = harness.call(
        core,
        {
            "target": "avui://app/demo/view/main/widget/status",
            "property": "text",
            "value": "changed",
        },
        request_id=2,
    )
    assert applied is not None
    assert applied["result"]["isError"] is False

    read = core.handle_message(
        "peer-1",
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "resources/read",
            "params": {"uri": "avui://app/demo/view/main/widget/status"},
        },
    )
    assert read is not None
    assert '"value":"ok"' in read["result"]["contents"][0]["text"]

    expanded = core.handle_message(
        "peer-1",
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "prompts/get",
            "params": {
                "name": "triage-provider",
                "arguments": {"provider": "ingest", "limit": 5},
            },
        },
    )
    assert expanded is not None
    assert (
        expanded["result"]["messages"][0]["content"]["text"]
        == "Inspect provider ingest and report the last 5 diagnostics."
    )


def test_paused_session_fails_per_request_recheck(harness: Harness) -> None:
    core = harness.connect()
    harness.sessions.pause("peer-1", "trace-pause", "operator pause")
    denied = harness.call(
        core,
        {
            "target": "avui://app/demo/view/main/widget/status",
            "property": "text",
            "value": "nope",
        },
        request_id=5,
    )
    assert denied is not None and "error" in denied
    harness.sessions.resume("peer-1", "trace-resume")
    restored = harness.call(
        core,
        {
            "target": "avui://app/demo/view/main/widget/status",
            "property": "text",
            "value": "ok",
        },
        request_id=6,
    )
    assert restored is not None and "result" in restored


def test_rate_overflow_quarantines_through_the_seam(harness: Harness) -> None:
    core = harness.connect()
    # The virtual clock never advances, so every request lands in one window.
    for index in range(70):
        harness.call(
            core,
            {
                "target": "avui://app/demo/view/main/widget/status",
                "property": "text",
                "value": index,
            },
            request_id=index + 1,
        )
    harness.drain()
    record = harness.sessions.find("peer-1")
    assert record is not None
    assert record.state is SessionState.QUARANTINED


def test_pre_active_peer_close_rejects_through_the_registry(harness: Harness) -> None:
    core = harness.start()
    core.open_peer("peer-1", IDENTITY)
    assert harness.sessions.find("peer-1") is not None
    core.close_peer("peer-1", "transport lost before initialize")
    assert harness.sessions.find("peer-1") is None
    # Reentrant close is a no-op.
    core.close_peer("peer-1")


def test_closed_core_fails_closed(harness: Harness) -> None:
    core = harness.connect()
    harness.host.stop("mcp")
    with pytest.raises(McpServerError):
        core.open_peer("peer-2", IDENTITY)
    with pytest.raises(McpServerError):
        core.handle_message(
            "peer-1", {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}}
        )


def test_client_adapter_session_through_the_seam(harness: Harness) -> None:
    requests: list[dict[str, object]] = []

    def transport(request: dict[str, object]) -> dict[str, object]:
        requests.append(request)
        method = request["method"]
        if method == "initialize":
            result: dict[str, object] = {
                "protocolVersion": MCP_BASELINE,
                "capabilities": {},
                "serverInfo": {"name": "remote-tools", "version": "2.1"},
            }
        elif method == "tools/list":
            result = {"tools": []}
        elif method == "resources/list":
            result = {"resources": []}
        else:
            result = {"prompts": []}
        return {"jsonrpc": "2.0", "id": request["id"], "result": result}

    adapter = McpClientAdapter(
        server=McpServerDescriptor(
            "remote-tools",
            "remote-tools",
            "2.1",
            "streamable-http",
            "https://tools.example.test/mcp",
        ),
        transport=transport,
        reject=harness.sessions.reject,
    )
    harness.host.register_adapter(adapter)
    with pytest.raises(AdapterHostError):
        harness.host.start("mcp-client")
    harness.host.set_enabled("mcp-client", True, "operator")
    harness.host.start("mcp-client")

    assert adapter.core.connect() == MCP_BASELINE
    session_id = adapter.core.peer_session_id()
    record = harness.sessions.find(session_id)
    assert record is not None
    assert record.state is SessionState.ACTIVE
    assert record.adapter is SessionAdapter.MCP
    assert record.identity.name == "remote-tools"

    harness.host.stop("mcp-client")
    harness.host.stop("mcp-client")
    assert harness.sessions.find(session_id) is None
    assert adapter.core.status == "disconnected"
