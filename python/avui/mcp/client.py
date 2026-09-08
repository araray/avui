"""MCP client-mode projection core: importing external servers.

Each authenticated external MCP server relationship is represented as one
neutral agent session (AVUI-MCP-012), and imports are projected through the
provider/command paths: external tools become typed command declarations on a
provider-backed surface, resources become provider-backed model descriptors,
and prompts become workflow templates. Importing a server changes discovery,
never authority: imported tools are invoked as ``command.invoke`` under the
profile's own trust stance and approval overlay (AVUI-MCP-010).

Risk labels are assigned by the local import policy as a closed-set label
derived from the server's declared trust — never copied from
server-supplied annotations (AVUI-MCP-011). Provenance carries server
identity, transport, origin, and the negotiated protocol version.

Wire transports are batch B04-MT: the core speaks JSON-RPC through an
injected transport callable.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

from avui.errors import ProtocolError
from avui.control import (
    AdapterSessionApi,
    ClientIdentity,
    SessionAdapter,
    SessionRegistry,
    SessionState,
)

from .protocol import (
    MCP_BASELINE,
    McpLimits,
    McpProtocolError,
    negotiate_version,
)
from .projection import CommandToolField

Transport = Callable[[Mapping[str, object]], Mapping[str, object]]

IMPORT_RISK_CATALOG: Final = ("low", "moderate", "high")


class McpClientError(ProtocolError):
    """An external MCP server relationship failed or is misdeclared."""


@dataclass(frozen=True, slots=True)
class McpServerDescriptor:
    """The operator-declared identity of one external MCP server."""

    identifier: str
    name: str
    version: str
    transport: str
    origin: str
    requested_version: str = MCP_BASELINE
    trust_risk: str = "moderate"

    def __post_init__(self) -> None:
        for value, maximum in (
            (self.identifier, 128),
            (self.name, 256),
            (self.version, 128),
            (self.transport, 128),
            (self.origin, 256),
            (self.requested_version, 32),
            (self.trust_risk, 16),
        ):
            if (
                not isinstance(value, str)
                or not value
                or "\x00" in value
                or len(value) > maximum
            ):
                raise ValueError("server descriptor fields must be bounded text")
        if self.trust_risk not in IMPORT_RISK_CATALOG:
            raise ValueError(
                f"server trust risk {self.trust_risk!r} is outside the closed set"
            )


class McpImportPolicy:
    """Assign closed-set risk labels; server annotations never set them.

    The policy is a deterministic function of the operator-declared server
    trust posture alone. Tool descriptions, titles, and MCP annotations
    supplied by the remote server are untrusted presentation hints and are
    deliberately not inputs (AVUI-MCP-008, AVUI-MCP-011).
    """

    def assign_risk(
        self,
        tool: Mapping[str, object],
        descriptor: McpServerDescriptor,
    ) -> str:
        del tool  # server-supplied metadata is never an input
        return descriptor.trust_risk


@dataclass(frozen=True, slots=True)
class ImportedTool:
    """One external tool projected onto the provider/command path."""

    name: str
    description: str
    provenance: Mapping[str, str]
    risk: str
    input_schema: tuple[CommandToolField, ...]

    def command_declaration(self) -> tuple[str, tuple[CommandToolField, ...]]:
        """The typed command declaration for the host command registry."""

        return self.name, self.input_schema

    def to_json(self) -> dict[str, object]:
        return {
            "name": self.name,
            "description": self.description,
            "provenance": dict(self.provenance),
            "risk": self.risk,
            "inputSchema": [
                {"name": item.name, "kind": item.kind, "required": item.required}
                for item in self.input_schema
            ],
        }


@dataclass(frozen=True, slots=True)
class ImportedResource:
    name: str
    uri: str
    description: str
    provenance: Mapping[str, str]
    risk: str

    def to_json(self) -> dict[str, object]:
        return {
            "name": self.name,
            "uri": self.uri,
            "description": self.description,
            "provenance": dict(self.provenance),
            "risk": self.risk,
        }


@dataclass(frozen=True, slots=True)
class ImportedPrompt:
    name: str
    description: str
    provenance: Mapping[str, str]

    def to_json(self) -> dict[str, object]:
        return {
            "name": self.name,
            "description": self.description,
            "provenance": dict(self.provenance),
        }


@dataclass(slots=True)
class _ClientState:
    negotiated_version: str | None = None
    session_open: bool = False
    status: "McpClientStatus" = field(default_factory=lambda: McpClientStatus())


class McpClientStatus:
    """Provider-lifecycle mirror for one external server relationship."""

    _TRANSITIONS: Final[dict[str, tuple[str, ...]]] = {
        "starting": ("running", "failed"),
        "running": ("failed", "disconnected"),
        "failed": ("starting", "disconnected"),
        "disconnected": ("starting",),
    }

    def __init__(self) -> None:
        self._state = "starting"

    @property
    def state(self) -> str:
        return self._state

    def transition(self, to: str) -> None:
        if to not in self._TRANSITIONS.get(self._state, ()):
            raise McpClientError(
                f"provider lifecycle cannot move {self._state!r} to {to!r}"
            )
        self._state = to


_SCHEMA_KINDS: Final = {"string", "integer", "number", "boolean", "object", "array"}


def _fields_from_schema(schema: object) -> tuple[CommandToolField, ...]:
    if not isinstance(schema, Mapping):
        return ()
    properties = schema.get("properties")
    required = schema.get("required")
    required_names = (
        {item for item in required if isinstance(item, str)}
        if isinstance(required, Sequence)
        and not isinstance(required, str)
        and isinstance(required, (list, tuple, set))
        else set()
    )
    if not isinstance(properties, Mapping):
        return ()
    fields: list[CommandToolField] = []
    for name, body in properties.items():
        if not isinstance(name, str):
            continue
        kind = "any"
        if isinstance(body, Mapping):
            declared = body.get("type")
            if isinstance(declared, str) and declared in _SCHEMA_KINDS:
                kind = declared
        fields.append(
            CommandToolField(
                name,
                kind,
                name in required_names,
            )
        )
    return tuple(fields)


class McpClientCore:
    """Import one external MCP server through a neutral control session."""

    def __init__(
        self,
        *,
        descriptor: McpServerDescriptor,
        transport: Transport,
        sessions: SessionRegistry | None = None,
        policy: McpImportPolicy | None = None,
        limits: McpLimits | None = None,
        allow_compat: bool = False,
        session_api: AdapterSessionApi | None = None,
        reject: Callable[[str, str, str], object] | None = None,
    ) -> None:
        if not callable(transport):
            raise TypeError("MCP client core requires a transport callable")
        if not isinstance(descriptor, McpServerDescriptor):
            raise TypeError("MCP client core requires an McpServerDescriptor")
        if sessions is not None and not isinstance(sessions, SessionRegistry):
            raise TypeError("client sessions must be a SessionRegistry")
        if session_api is not None and not isinstance(session_api, AdapterSessionApi):
            raise TypeError("client session api must be an AdapterSessionApi")
        if reject is not None and not callable(reject):
            raise TypeError("reject must be callable")
        if policy is not None and not isinstance(policy, McpImportPolicy):
            raise TypeError("client policy must be an McpImportPolicy")
        self._descriptor = descriptor
        self._transport = transport
        self._sessions = sessions
        self._session_api = session_api
        self._reject_fn = reject
        self._policy = policy if policy is not None else McpImportPolicy()
        self._limits = limits if limits is not None else McpLimits()
        self._allow_compat = allow_compat
        self._state = _ClientState()
        self._state.status = McpClientStatus()
        self._next_request = 0

    # -- session correlation ----------------------------------------------

    @property
    def session_api(self) -> AdapterSessionApi | None:
        return self._session_api

    def attach_session_api(
        self,
        api: AdapterSessionApi,
        *,
        reject: Callable[[str, str, str], object] | None = None,
    ) -> None:
        # Attach the C1 seam handle (called by McpClientAdapter.start).
        if not isinstance(api, AdapterSessionApi):
            raise TypeError("client session api must be an AdapterSessionApi")
        if self._session_api is not None:
            raise McpClientError("client session api is already attached")
        if reject is not None and not callable(reject):
            raise TypeError("reject must be callable")
        self._session_api = api
        if reject is not None:
            self._reject_fn = reject

    @property
    def descriptor(self) -> McpServerDescriptor:
        return self._descriptor

    @property
    def status(self) -> str:
        return self._state.status.state

    @property
    def negotiated_version(self) -> str | None:
        return self._state.negotiated_version

    def peer_session_id(self) -> str:
        return f"mcp-client-{self._descriptor.identifier}"

    def connect(self) -> str:
        """Run the stateless initialize handshake and open the peer session.

        One neutral session is opened for the peer; the request itself stays
        stateless and carries its own protocol-version metadata, so no
        session handshake is required or honored from the protocol side
        (AVUI-MCP-012).
        """

        if self._state.session_open:
            raise McpClientError("client is already connected")
        self._state.status.transition("running")
        try:
            negotiated = self._handshake()
        except McpClientError:
            self.fail("unsupported negotiated version")
            raise
        self._state.negotiated_version = negotiated
        if self._session_api is not None:
            session_id = self.peer_session_id()
            if self._session_api.find_session(session_id) is None:
                self._session_api.connect(
                    session_id,
                    ClientIdentity(
                        self._descriptor.name,
                        self._descriptor.version,
                        self._descriptor.transport,
                        self._descriptor.origin,
                    ),
                    f"mcp-client-connect-{self._descriptor.identifier}",
                )
                self._session_api.authenticate(
                    session_id, f"mcp-client-authenticate-{self._descriptor.identifier}"
                )
                self._session_api.activate(
                    session_id,
                    (negotiated,),
                    (),
                    f"mcp-client-active-{self._descriptor.identifier}",
                )
        elif self._sessions is not None:
            session_id = self.peer_session_id()
            if self._sessions.find(session_id) is None:
                self._sessions.connect(
                    session_id,
                    SessionAdapter.MCP,
                    ClientIdentity(
                        self._descriptor.name,
                        self._descriptor.version,
                        self._descriptor.transport,
                        self._descriptor.origin,
                    ),
                    f"mcp-client-connect-{self._descriptor.identifier}",
                )
                self._sessions.authenticate(
                    session_id, f"mcp-client-authenticate-{self._descriptor.identifier}"
                )
                self._sessions.activate(
                    session_id,
                    (negotiated,),
                    (),
                    f"mcp-client-active-{self._descriptor.identifier}",
                )
        self._state.session_open = True
        return negotiated

    def close(self, reason: str = "client closed") -> None:
        if self._state.session_open and self._session_api is not None:
            session_id = self.peer_session_id()
            record = self._session_api.find_session(session_id)
            if record is not None and record.state is not SessionState.DISCONNECTED:
                if record.state in {
                    SessionState.ACTIVE,
                    SessionState.PAUSED,
                    SessionState.QUARANTINED,
                }:
                    self._session_api.disconnect(
                        session_id,
                        f"mcp-client-disconnect-{self._descriptor.identifier}",
                        reason,
                    )
                elif self._reject_fn is not None:
                    self._reject_fn(
                        session_id,
                        f"mcp-client-reject-{self._descriptor.identifier}",
                        reason,
                    )
        elif self._state.session_open and self._sessions is not None:
            session_id = self.peer_session_id()
            record = self._sessions.find(session_id)
            if record is not None and record.state is not SessionState.DISCONNECTED:
                if record.state in {SessionState.ACTIVE, SessionState.PAUSED}:
                    self._sessions.disconnect(
                        session_id,
                        f"mcp-client-disconnect-{self._descriptor.identifier}",
                        reason,
                    )
                else:
                    self._sessions.reject(
                        session_id,
                        f"mcp-client-reject-{self._descriptor.identifier}",
                        reason,
                    )
        self._state.session_open = False
        if self._state.status.state == "running":
            self._state.status.transition("disconnected")

    def fail(self, reason: str) -> None:
        """Surface a client failure through the provider lifecycle.

        Connection loss, protocol failure, and invocation failure all move
        the relationship into the provider-failed state and tear the neutral
        session down with the same state-attached cleanup as any disconnect
        (AVUI-MCP-010, AVUI-CTL-014).
        """

        if not reason or len(reason) > 1_024:
            raise ValueError("failure reason must be bounded text")
        if self._state.status.state in {"running", "starting"}:
            self._state.status.transition("failed")
        self.close(f"provider failed: {reason}")

    def _handshake(self) -> str:
        response = self._request(
            "initialize",
            {
                "protocolVersion": self._descriptor.requested_version,
                "capabilities": {},
                "clientInfo": {
                    "name": "avui",
                    "version": self._descriptor.version,
                },
            },
        )
        result = response.get("result")
        if not isinstance(result, Mapping):
            raise McpClientError("initialize response carries no result")
        try:
            return negotiate_version(
                result.get("protocolVersion"), allow_compat=self._allow_compat
            )
        except McpProtocolError as error:
            raise McpClientError(
                f"server negotiated an unsupported version: {error}"
            ) from error

    # -- JSON-RPC plumbing -------------------------------------------------

    def _request(
        self, method: str, params: Mapping[str, object]
    ) -> Mapping[str, object]:
        if self._state.status.state != "running":
            raise McpClientError(
                f"client relationship is {self._state.status.state}; not running"
            )
        self._next_request += 1
        request: dict[str, object] = {
            "jsonrpc": "2.0",
            "id": self._next_request,
            "method": method,
            "params": dict(params),
        }
        try:
            response = self._transport(request)
        except Exception as error:
            self.fail(f"transport failure: {error}")
            raise McpClientError(f"transport failure during {method!r}") from error
        if not isinstance(response, Mapping):
            self.fail("transport returned a non-object response")
            raise McpClientError("transport returned a non-object response")
        if "error" in response:
            self.fail(f"remote rejected {method!r}")
            raise McpClientError(f"remote rejected {method!r}: {response['error']}")
        return response

    # -- import ------------------------------------------------------------

    def import_surface(
        self,
    ) -> tuple[list[ImportedTool], list[ImportedResource], list[ImportedPrompt]]:
        """Import tools, resources, and prompts with provenance and risk."""

        provenance = {
            "server": self._descriptor.name,
            "serverVersion": self._descriptor.version,
            "transport": self._descriptor.transport,
            "origin": self._descriptor.origin,
            "protocolVersion": self._state.negotiated_version
            or self._descriptor.requested_version,
        }
        tools: list[ImportedTool] = []
        response = self._request("tools/list", {})
        result = response.get("result")
        if not isinstance(result, Mapping):
            raise McpClientError("tools/list response carries no result")
        declared = result.get("tools")
        if (
            not isinstance(declared, list)
            or len(declared) > self._limits.max_list_items
        ):
            raise McpClientError("tools/list response is unbounded or malformed")
        for tool in declared:
            if not isinstance(tool, Mapping):
                continue
            name = tool.get("name")
            if not isinstance(name, str) or not name:
                continue
            description = tool.get("description")
            tools.append(
                ImportedTool(
                    name,
                    description if isinstance(description, str) else "",
                    provenance,
                    self._policy.assign_risk(tool, self._descriptor),
                    _fields_from_schema(tool.get("inputSchema")),
                )
            )
        resources: list[ImportedResource] = []
        response = self._request("resources/list", {})
        result = response.get("result")
        if isinstance(result, Mapping):
            declared = result.get("resources")
            if (
                isinstance(declared, list)
                and len(declared) <= self._limits.max_list_items
            ):
                for resource in declared:
                    if not isinstance(resource, Mapping):
                        continue
                    name = resource.get("name")
                    uri = resource.get("uri")
                    if not isinstance(name, str) or not isinstance(uri, str):
                        continue
                    description = resource.get("description")
                    resources.append(
                        ImportedResource(
                            name,
                            uri,
                            description if isinstance(description, str) else "",
                            provenance,
                            self._policy.assign_risk(resource, self._descriptor),
                        )
                    )
        prompts: list[ImportedPrompt] = []
        response = self._request("prompts/list", {})
        result = response.get("result")
        if isinstance(result, Mapping):
            declared = result.get("prompts")
            if (
                isinstance(declared, list)
                and len(declared) <= self._limits.max_list_items
            ):
                for prompt in declared:
                    if not isinstance(prompt, Mapping):
                        continue
                    name = prompt.get("name")
                    if not isinstance(name, str):
                        continue
                    description = prompt.get("description")
                    prompts.append(
                        ImportedPrompt(
                            name,
                            description if isinstance(description, str) else "",
                            provenance,
                        )
                    )
        return tools, resources, prompts

    def invoke_tool(
        self, name: str, arguments: Mapping[str, object]
    ) -> Mapping[str, object]:
        """Invoke one imported tool through the provider command path.

        The invocation is the local ``command.invoke`` projection point: the
        host resolves the imported typed command, applies its own trust
        stance, capability policy, and approval overlay, and only then calls
        this method. Remote failures surface as provider lifecycle failures,
        never as silent results.
        """

        if not isinstance(name, str) or not name:
            raise ValueError("tool name must be bounded text")
        if not isinstance(arguments, Mapping):
            raise ValueError("tool arguments must be an object")
        response = self._request(
            "tools/call", {"name": name, "arguments": dict(arguments)}
        )
        result = response.get("result")
        if not isinstance(result, Mapping):
            self.fail("tool response carries no result")
            raise McpClientError("tool response carries no result")
        return result

    def read_resource(self, uri: str) -> Mapping[str, object]:
        if not isinstance(uri, str) or not uri:
            raise ValueError("resource uri must be text")
        response = self._request("resources/read", {"uri": uri})
        result = response.get("result")
        if not isinstance(result, Mapping):
            self.fail("resource response carries no result")
            raise McpClientError("resource response carries no result")
        return result
