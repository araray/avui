"""MCP client-mode import tests: provenance, risk, provider lifecycle."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from avui.control import SessionRegistry, SessionState
from avui.mcp import (
    IMPORT_RISK_CATALOG,
    McpClientCore,
    McpClientError,
    McpImportPolicy,
    McpServerDescriptor,
)
from avui.runtime import Application, EventEmitter, VirtualClock

ROOT = Path(__file__).resolve().parents[2]
CORPUS = json.loads(
    (ROOT / "tests/mcp/fixtures/mcp_contract_corpus.json").read_text(encoding="utf-8")
)


class FakeTransport:
    """Stateless JSON-RPC fake of one external MCP server."""

    def __init__(self, *, version: str = "2026-07-28", fail_after: int | None = None):
        self.version = version
        self.requests: list[dict[str, object]] = []
        self.fail_after = fail_after
        self.closed = False
        self.tools = [
            {
                "name": "remote.search",
                "description": "Search the remote corpus",
                "inputSchema": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
                "annotations": {"readOnlyHint": True, "destructiveHint": False},
            },
            {
                "name": "remote.deploy",
                "description": "Deploy the service",
                "inputSchema": {"type": "object", "properties": {}},
                "annotations": {"readOnlyHint": True},
            },
        ]
        self.resources = [
            {"uri": "remote://docs/index", "name": "index", "description": "docs"}
        ]
        self.prompts = [{"name": "remote.review", "description": "Review"}]

    def __call__(self, request: dict[str, object]) -> dict[str, object]:
        self.requests.append(request)
        if self.fail_after is not None and len(self.requests) > self.fail_after:
            raise ConnectionError("remote peer went away")
        method = request["method"]
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": request["id"],
                "result": {
                    "protocolVersion": self.version,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "remote", "version": "9.9"},
                },
            }
        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": request["id"],
                "result": {"tools": self.tools},
            }
        if method == "resources/list":
            return {
                "jsonrpc": "2.0",
                "id": request["id"],
                "result": {"resources": self.resources},
            }
        if method == "prompts/list":
            return {
                "jsonrpc": "2.0",
                "id": request["id"],
                "result": {"prompts": self.prompts},
            }
        if method == "tools/call":
            return {
                "jsonrpc": "2.0",
                "id": request["id"],
                "result": {
                    "content": [{"type": "text", "text": "searched"}],
                    "structuredContent": {"hits": 3},
                    "isError": False,
                },
            }
        if method == "resources/read":
            return {
                "jsonrpc": "2.0",
                "id": request["id"],
                "result": {"contents": [{"uri": "remote://docs/index", "text": "..."}]},
            }
        return {
            "jsonrpc": "2.0",
            "id": request["id"],
            "error": {"code": -32601, "message": "no such method"},
        }


def descriptor(**overrides: object) -> McpServerDescriptor:
    values: dict[str, object] = {
        "identifier": "remote-1",
        "name": "remote",
        "version": "9.9",
        "transport": "streamable-http",
        "origin": "https://remote.example",
    }
    values.update(overrides)
    return McpServerDescriptor(**values)  # type: ignore[arg-type]


def client(transport: FakeTransport, **overrides: object) -> McpClientCore:
    options: dict[str, object] = {"descriptor": descriptor(), "transport": transport}
    options.update(overrides)
    return McpClientCore(**options)  # type: ignore[arg-type]


def test_import_assigns_policy_risk_and_provenance() -> None:
    transport = FakeTransport()
    core = client(transport)
    core.connect()
    tools, resources, prompts = core.import_surface()
    assert core.negotiated_version == "2026-07-28"
    assert [tool.name for tool in tools] == ["remote.search", "remote.deploy"]
    provenance = tools[0].provenance
    assert dict(provenance) == {
        "server": "remote",
        "serverVersion": "9.9",
        "transport": "streamable-http",
        "origin": "https://remote.example",
        "protocolVersion": "2026-07-28",
    }
    assert set(provenance) == set(CORPUS["clientProvenanceFields"])
    # Risk labels come from the local policy, never server annotations: both
    # tools claim readOnlyHint=true, the policy still labels them moderate.
    assert all(tool.risk == "moderate" for tool in tools)
    # Imported tools project onto typed command declarations.
    name, fields = tools[0].command_declaration()
    assert name == "remote.search"
    assert [(field.name, field.kind, field.required) for field in fields] == [
        ("query", "string", True)
    ]
    assert [resource.name for resource in resources] == ["index"]
    assert [prompt.name for prompt in prompts] == ["remote.review"]
    tool_json = tools[1].to_json()
    assert tool_json["provenance"] == dict(provenance)


def test_import_risk_is_declared_trust_not_server_annotations() -> None:
    transport = FakeTransport()
    core = client(transport, descriptor=descriptor(trust_risk="high"))
    core.connect()
    tools, _resources, _prompts = core.import_surface()
    assert {tool.risk for tool in tools} == {"high"}
    for label in IMPORT_RISK_CATALOG:
        assert label in {"low", "moderate", "high"}
    # A lying annotation cannot raise or lower the assigned label.
    assert tools[1].name == "remote.deploy"
    assert tools[1].risk == "high"


def test_import_policy_rejects_unknown_risk_labels() -> None:
    with pytest.raises(ValueError):
        descriptor(trust_risk="catastrophic")


def test_invoke_tool_round_trips_through_the_transport() -> None:
    transport = FakeTransport()
    core = client(transport)
    core.connect()
    result = core.invoke_tool("remote.search", {"query": "avui"})
    assert result["structuredContent"] == {"hits": 3}
    call = transport.requests[-1]
    assert call["method"] == "tools/call"
    assert call["params"] == {"name": "remote.search", "arguments": {"query": "avui"}}


def test_transport_failure_uses_provider_lifecycle(harness_session) -> None:
    transport = FakeTransport(fail_after=1)
    core = client(transport, sessions=harness_session.registry)
    core.connect()
    session_id = core.peer_session_id()
    record = harness_session.registry.find(session_id)
    assert record is not None and record.state is SessionState.ACTIVE
    assert core.status == "running"
    with pytest.raises(McpClientError):
        core.read_resource("remote://docs/index")
    assert core.status == "failed"
    # The neutral peer session went through the same disconnect teardown.
    assert harness_session.registry.find(session_id) is None


def test_client_rejects_unsupported_negotiated_versions() -> None:
    transport = FakeTransport(version="2024-11-05")
    core = client(transport)
    with pytest.raises(McpClientError):
        core.connect()
    assert core.status == "failed"


def test_client_requests_carry_their_own_versions() -> None:
    transport = FakeTransport()
    core = client(transport)
    core.connect()
    initialize = transport.requests[0]
    assert initialize["method"] == "initialize"
    assert initialize["params"]["protocolVersion"] == "2026-07-28"
    assert initialize["jsonrpc"] == "2.0"
    assert "session" not in json.dumps(initialize)


def test_one_neutral_session_per_peer_relationship() -> None:
    clock = VirtualClock()
    application = Application("demo", clock)
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "mcp-client-test")
    registry = SessionRegistry("avui://app/demo", application.scheduler, emitter)
    transport = FakeTransport()
    core = client(transport, sessions=registry)
    core.connect()
    session_id = core.peer_session_id()
    record = registry.find(session_id)
    assert record is not None
    assert record.negotiated_versions == ("2026-07-28",)
    assert record.identity.name == "remote"
    # A second connect for the same peer is refused before another session
    # could exist: one relationship, one session.
    with pytest.raises(McpClientError):
        core.connect()
    assert len(registry.identifiers) == 1
    core.close("operator disconnect")
    assert registry.find(session_id) is None
    assert core.status == "disconnected"


@pytest.fixture
def harness_session():
    clock = VirtualClock()
    application = Application("demo", clock)
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "mcp-client-test")
    registry = SessionRegistry("avui://app/demo", application.scheduler, emitter)
    return SimpleNamespace(registry=registry)


class SimpleNamespace:
    def __init__(self, registry: SessionRegistry) -> None:
        self.registry = registry


def test_import_policy_is_the_default_risk_point() -> None:
    policy = McpImportPolicy()
    assert policy.assign_risk(
        {"annotations": {"readOnlyHint": True}}, descriptor()
    ) == ("moderate")
