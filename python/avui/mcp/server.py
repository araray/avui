"""MCP server-mode projection core over the neutral control plane.

Every MCP request is translated into ordinary ``avui.control/v1`` envelopes
and dispatched through the neutral :class:`ControlDispatcher`, so capability
checks, consent routing, audit, sessions, and cancellation are never
duplicated or bypassed (AVUI-CTL-011, AVUI-MCP-002). The core owns only:

- protocol translation (2026-07-28 stateless baseline, optional declared
  2025-11-25 compat negotiated per request onto the same stateless path,
  AVUI-MCP-005/009);
- discovery/list pagination that is deterministic for a fixed registry
  generation and filtered by author exposure, not session grants
  (AVUI-MCP-006);
- structured errors, cancellation, and trace-correlated progress
  (AVUI-MCP-007);
- one neutral agent session per authenticated peer identity, correlated
  internally (AVUI-MCP-012).

Wire transports are batch B04-MT and are not part of this core.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
import json
from typing import Final

from avui.errors import ProtocolError
from avui.control import (
    AdapterSessionApi,
    CapabilityGrant,
    ClientIdentity,
    ControlDispatcher,
    ControlEnvelope,
    ControlErrorCode,
    ControlOutcome,
    SessionAdapter,
    SessionRecord,
    SessionRegistry,
    SessionState,
)
from avui.core import parse_address

from .protocol import (
    JSONRPC_INTERNAL_ERROR,
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    JSONRPC_METHOD_NOT_FOUND,
    MCP_BASELINE,
    MCP_COMPAT_CATALOG,
    McpLimits,
    McpProtocolError,
    control_error_data,
    decode_message,
    error_from_control,
    error_from_protocol_failure,
    error_response,
    is_notification,
    negotiate_version,
    request_protocol_version,
    result_response,
    session_metadata,
)
from .projection import (
    NON_TOOL_OPERATIONS,
    OPERATION_TOOL_PREFIX,
    _thaw_json,
    CommandToolSource,
    McpRegistryGeneration,
    McpServerExposure,
    command_tool_descriptor,
    decode_page_cursor,
    expand_prompt,
    operation_tool_descriptor,
    page_slice,
    prompt_descriptor,
    resource_descriptor,
    resource_read_operation,
    resource_watch_admitted,
    tool_result_payload,
)

ControlCompletion = Callable[[ControlOutcome], None]
GrantIssuer = Callable[[ClientIdentity, str], Iterable["CapabilityGrant"]]
Pump = Callable[[], object]
NotificationSink = Callable[[str, Mapping[str, object]], None]
CommandSourceProvider = Callable[[], tuple[CommandToolSource, ...]]

_INITIALIZE: Final = "initialize"
_DISCOVER: Final = "server/discover"
_PING: Final = "ping"
_TOOLS_LIST: Final = "tools/list"
_TOOLS_CALL: Final = "tools/call"
_RESOURCES_LIST: Final = "resources/list"
_RESOURCES_READ: Final = "resources/read"
_RESOURCES_SUBSCRIBE: Final = "resources/subscribe"
_RESOURCES_UNSUBSCRIBE: Final = "resources/unsubscribe"
_PROMPTS_LIST: Final = "prompts/list"
_PROMPTS_GET: Final = "prompts/get"
_CANCELLED_NOTIFICATION: Final = "notifications/cancelled"
_INITIALIZED_NOTIFICATION: Final = "notifications/initialized"
_RESOURCE_UPDATED_NOTIFICATION: Final = "notifications/resources/updated"
_PROGRESS_NOTIFICATION: Final = "notifications/progress"

# Operations that never become operation tools: command invocation is
# surfaced only through author-exposed command tools, and watch is the
# resource-subscription surface.
_MAX_TEXT: Final = 256
_MAX_TRACE: Final = 256


class McpServerError(ProtocolError):
    """The MCP server core received a request it cannot serve."""


@dataclass(slots=True)
class _Peer:
    identifier: str
    identity: ClientIdentity
    negotiated_version: str | None = None
    token: str | None = None
    subscriptions: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class _PendingCall:
    peer_id: str
    request_id: str | int | None
    name: str
    trace_id: str
    cancellation_token: str
    progress_events: int = 0


@dataclass(frozen=True, slots=True)
class _AddressedTool:
    method: str
    target: str | None
    is_command: bool


class McpServerCore:
    """Translate MCP requests into neutral control envelopes and back."""

    def __init__(
        self,
        *,
        dispatcher: ControlDispatcher | None = None,
        sessions: SessionRegistry | None = None,
        exposure: McpServerExposure,
        server_info: Mapping[str, str],
        limits: McpLimits | None = None,
        allow_compat: bool = False,
        app_address: str = "",
        grant_issuer: GrantIssuer | None = None,
        command_sources: CommandSourceProvider | None = None,
        pump: Pump | None = None,
        notification_sink: NotificationSink | None = None,
        session_api: AdapterSessionApi | None = None,
        cancel: Callable[[str], object] | None = None,
        reject: Callable[[str, str, str], object] | None = None,
    ) -> None:
        if session_api is None:
            if not isinstance(dispatcher, ControlDispatcher):
                raise TypeError("MCP server core requires a ControlDispatcher")
            if not isinstance(sessions, SessionRegistry):
                raise TypeError("MCP server core requires a SessionRegistry")
        else:
            if not isinstance(session_api, AdapterSessionApi):
                raise TypeError("session api must be an AdapterSessionApi")
            # Seam mode: the AdapterSessionApi is the only control authority
            # (C1). cancel/reject are narrow exposures of the neutral
            # dispatcher/session owners, which the seam explicitly permits.
            if cancel is not None and not callable(cancel):
                raise TypeError("cancel must be callable")
            if reject is not None and not callable(reject):
                raise TypeError("reject must be callable")
        if not isinstance(exposure, McpServerExposure):
            raise TypeError("MCP server core requires an McpServerExposure")
        if command_sources is not None and not callable(command_sources):
            raise TypeError("command source provider must be callable")
        for operation in exposure.operation_tools:
            if operation in NON_TOOL_OPERATIONS:
                raise McpServerError(
                    f"operation {operation!r} cannot be projected as a tool"
                )
        selected = limits if limits is not None else McpLimits()
        if not app_address.startswith("avui://app/"):
            raise McpServerError("server core requires a canonical application scope")
        self._app_address = app_address
        name = server_info.get("name")
        version = server_info.get("version")
        if not isinstance(name, str) or not name or len(name) > _MAX_TEXT:
            raise McpServerError("server info name must be bounded non-empty text")
        if not isinstance(version, str) or not version or len(version) > _MAX_TEXT:
            raise McpServerError("server info version must be bounded non-empty text")
        self._dispatcher = dispatcher
        self._sessions = sessions
        self._session_api = session_api
        self._cancel_fn = cancel
        self._reject_fn = reject
        self._exposure = exposure
        self._limits = selected
        self._allow_compat = allow_compat
        self._grant_issuer = grant_issuer
        self._command_sources = command_sources
        self._pump_fn = pump
        self._notification_sink = notification_sink
        self._server_info: dict[str, str] = {"name": name, "version": version}
        self._peers: dict[str, _Peer] = {}
        self._pending: dict[tuple[str, object], _PendingCall] = {}
        self._ready: list[tuple[str, dict[str, object]]] = []
        self._next_envelope = 0
        self._tool_generation = McpRegistryGeneration()
        self._resource_generation = McpRegistryGeneration()
        self._prompt_generation = McpRegistryGeneration()
        self._closed = False

    # -- lifecycle ---------------------------------------------------------

    def open_peer(
        self,
        peer_id: str,
        identity: ClientIdentity,
        *,
        transport_origin: str = "local",
    ) -> str:
        """Open the one neutral agent session for one client identity.

        Duplicate peer ids are refused so one peer can never hold two
        sessions (AVUI-MCP-012). The session is authenticated immediately:
        the identity is known at transport accept and grants are issued only
        at ``initialize`` activation.
        """

        if self._closed:
            raise McpServerError("MCP server core is closed")
        if not isinstance(identity, ClientIdentity):
            raise TypeError("peer identity must be a ClientIdentity")
        if peer_id in self._peers:
            raise McpServerError(f"peer {peer_id!r} already holds a session")
        if self._session_api is not None:
            self._session_api.connect(peer_id, identity, f"mcp-connect-{peer_id}")
            self._session_api.authenticate(peer_id, f"mcp-authenticate-{peer_id}")
        else:
            assert self._sessions is not None
            self._sessions.connect(
                peer_id,
                SessionAdapter.MCP,
                identity,
                f"mcp-connect-{peer_id}",
            )
            self._sessions.authenticate(peer_id, f"mcp-authenticate-{peer_id}")
        del transport_origin
        self._peers[peer_id] = _Peer(peer_id, identity)
        return peer_id

    def close_peer(self, peer_id: str, reason: str = "peer closed") -> None:
        """Tear the peer's session down through the neutral registry.

        Cleanup is the registry's state-attached teardown (cancel, drop
        subscriptions, withdraw pending approvals), executed identically for
        client goodbye, transport loss, and shutdown (AVUI-CTL-014).
        """

        peer = self._peers.pop(peer_id, None)
        if peer is None:
            return
        for token in list(peer.subscriptions.values()):
            self._cancel_token(token)
        peer.subscriptions.clear()
        self._cancel_pending(peer_id)
        record = self._find_session(peer_id)
        if record is None:
            return
        if self._session_api is not None:
            if record.state in {
                SessionState.ACTIVE,
                SessionState.PAUSED,
                SessionState.QUARANTINED,
            }:
                self._session_api.disconnect(
                    peer_id, f"mcp-disconnect-{peer_id}", reason
                )
            elif self._reject_fn is not None:
                # Pre-active sessions have no AdapterSessionApi verb;
                # rejection is a narrow SessionRegistry exposure.
                self._reject_fn(peer_id, f"mcp-reject-{peer_id}", reason)
            return
        assert self._sessions is not None
        if record.state in {SessionState.ACTIVE, SessionState.PAUSED}:
            self._sessions.disconnect(peer_id, f"mcp-disconnect-{peer_id}", reason)
        else:
            self._sessions.reject(peer_id, f"mcp-reject-{peer_id}", reason)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for peer_id in tuple(self._peers):
            self.close_peer(peer_id, "server closed")

    @property
    def closed(self) -> bool:
        return self._closed

    def take_ready(self) -> list[tuple[str, dict[str, object]]]:
        """Return and clear responses completed outside the calling request."""

        ready = self._ready
        self._ready = []
        return ready

    # -- session state -----------------------------------------------------

    def peer_state(self, peer_id: str) -> str | None:
        record = self._find_session(peer_id)
        return None if record is None else record.state.value

    def negotiated_version(self, peer_id: str) -> str | None:
        peer = self._peers.get(peer_id)
        return None if peer is None else peer.negotiated_version

    # -- request handling --------------------------------------------------

    def handle_message(
        self, peer_id: str, payload: bytes | str | Mapping[str, object]
    ) -> dict[str, object] | None:
        """Handle one JSON-RPC message; ``None`` means no immediate response.

        Deferred completions (consent-gated calls, long-running commands)
        surface later through :meth:`take_ready` and the notification sink.
        """

        if self._closed:
            raise McpServerError("MCP server core is closed")
        try:
            if isinstance(payload, Mapping):
                document = decode_message(json.dumps(dict(payload)).encode("utf-8"))
            else:
                document = decode_message(payload)
        except McpProtocolError as failure:
            return error_from_protocol_failure(None, failure)
        method = str(document["method"])
        identifier = document.get("id")
        if identifier is not None and not isinstance(identifier, (str, int)):
            return error_response(
                None,
                JSONRPC_INVALID_REQUEST,
                "MCP request id must be a string or integer",
            )
        request_id = identifier if isinstance(identifier, (str, int)) else None
        try:
            params = document.get("params", {})
            assert isinstance(params, dict)
            if is_notification(document):
                self._handle_notification(peer_id, method, params)
                return None
            self._require_peer(peer_id)
            handler = self._route(method)
            return handler(peer_id, request_id, params)
        except McpProtocolError as failure:
            return error_from_protocol_failure(request_id, failure)
        except Exception as failure:  # fail closed, never leak internals
            return error_response(
                request_id,
                JSONRPC_INTERNAL_ERROR,
                "MCP server core failed while handling the request",
                {"reason": str(failure)[:256]},
            )

    def _route(
        self, method: str
    ) -> Callable[[str, str | int | None, dict[str, object]], dict[str, object] | None]:
        handlers = {
            _INITIALIZE: self._handle_initialize,
            _DISCOVER: self._handle_discover,
            _PING: self._handle_ping,
            _TOOLS_LIST: self._handle_tools_list,
            _TOOLS_CALL: self._handle_tools_call,
            _RESOURCES_LIST: self._handle_resources_list,
            _RESOURCES_READ: self._handle_resources_read,
            _RESOURCES_SUBSCRIBE: self._handle_resources_subscribe,
            _RESOURCES_UNSUBSCRIBE: self._handle_resources_unsubscribe,
            _PROMPTS_LIST: self._handle_prompts_list,
            _PROMPTS_GET: self._handle_prompts_get,
        }
        selected = handlers.get(method)
        if selected is None:
            raise McpProtocolError(
                JSONRPC_METHOD_NOT_FOUND, f"unknown MCP method {method!r}"
            )
        return selected

    def _require_peer(self, peer_id: str) -> _Peer:
        peer = self._peers.get(peer_id)
        if peer is None:
            raise McpServerError(f"unknown peer {peer_id!r}")
        return peer

    def _require_active(self, peer_id: str) -> _Peer:
        peer = self._require_peer(peer_id)
        record = self._find_session(peer_id)
        if record is None or record.state is not SessionState.ACTIVE:
            raise McpProtocolError(
                JSONRPC_INVALID_REQUEST,
                "peer session is not active; initialize first",
                {"code": ControlErrorCode.SESSION_NOT_ACTIVE.value, "retryable": True},
            )
        return peer

    # -- notifications -----------------------------------------------------

    def _handle_notification(
        self, peer_id: str, method: str, params: Mapping[str, object]
    ) -> None:
        if method == _CANCELLED_NOTIFICATION:
            self._cancel_request(peer_id, params.get("requestId"))
            return None
        if method == _INITIALIZED_NOTIFICATION:
            return None
        # Unknown notifications are ignored within bounds; the core never
        # invents semantics for them.
        del params
        return None

    def _cancel_request(self, peer_id: str, request_id: object) -> None:
        call = self._pending.get((peer_id, request_id))
        if call is None:
            return
        self._cancel_token(call.cancellation_token)

    # -- initialize / discovery --------------------------------------------

    def _capabilities(self) -> dict[str, object]:
        return {
            "tools": {"listChanged": False},
            "resources": {"subscribe": True, "listChanged": False},
            "prompts": {"listChanged": False},
        }

    def _protocol_versions(self) -> list[str]:
        return [MCP_BASELINE] + (list(MCP_COMPAT_CATALOG) if self._allow_compat else [])

    def _server_description(self) -> dict[str, object]:
        return {
            "name": self._server_info["name"],
            "title": f"AVUI application {self._server_info['name']}",
            "version": self._server_info["version"],
        }

    def _handle_initialize(
        self, peer_id: str, request_id: str | int | None, params: Mapping[str, object]
    ) -> dict[str, object]:
        peer = self._require_peer(peer_id)
        record = self._find_session(peer_id)
        if record is None:
            raise McpServerError("peer session vanished")
        if peer.negotiated_version is not None:
            raise McpProtocolError(
                JSONRPC_INVALID_REQUEST,
                "peer already completed initialize",
            )
        ignored_session = session_metadata(params)
        del ignored_session
        negotiated = negotiate_version(
            request_protocol_version(params), allow_compat=self._allow_compat
        )
        grants = (
            tuple(self._grant_issuer(peer.identity, negotiated))
            if self._grant_issuer is not None
            else ()
        )
        if self._session_api is not None:
            activation = self._session_api.activate(
                peer_id, (negotiated,), grants, f"mcp-initialize-{peer_id}"
            )
        else:
            assert self._sessions is not None
            activation = self._sessions.activate(
                peer_id, (negotiated,), grants, f"mcp-initialize-{peer_id}"
            )
        peer.negotiated_version = negotiated
        peer.token = activation.token.value
        return result_response(
            request_id,
            {
                "protocolVersion": negotiated,
                "capabilities": self._capabilities(),
                "serverInfo": self._server_description(),
            },
        )

    def _handle_discover(
        self, peer_id: str, request_id: str | int | None, params: Mapping[str, object]
    ) -> dict[str, object]:
        self._require_active(peer_id)
        del params
        return result_response(
            request_id,
            {
                "serverInfo": self._server_description(),
                "protocolVersions": self._protocol_versions(),
                "capabilities": self._capabilities(),
            },
        )

    def _handle_ping(
        self, peer_id: str, request_id: str | int | None, params: Mapping[str, object]
    ) -> dict[str, object]:
        self._require_peer(peer_id)
        del params
        return result_response(request_id, {})

    # -- tools -------------------------------------------------------------

    def _tools_catalog(self) -> tuple[dict[str, object], ...]:
        sources: tuple[CommandToolSource, ...] = (
            tuple(self._command_sources()) if self._command_sources is not None else ()
        )
        descriptors = [command_tool_descriptor(source) for source in sources]
        for operation in sorted(self._exposure.operation_tools):
            descriptors.append(operation_tool_descriptor(operation))
        descriptors.sort(key=lambda tool: str(tool["name"]))
        return tuple(descriptors)

    def _handle_tools_list(
        self, peer_id: str, request_id: str | int | None, params: Mapping[str, object]
    ) -> dict[str, object]:
        self._require_active(peer_id)
        catalog = self._tools_catalog()
        generation = self._tool_generation.observe(
            tuple(json.dumps(tool, sort_keys=True) for tool in catalog)
        )
        cursor, offset = self._page_arguments(params)
        if cursor is not None:
            cursor_generation, offset = decode_page_cursor(cursor)
            if cursor_generation != generation:
                raise McpProtocolError(
                    JSONRPC_INVALID_PARAMS,
                    "registry generation advanced; re-list from the first page",
                    {"generation": generation, "cursorGeneration": cursor_generation},
                )
        page, next_cursor = page_slice(
            catalog,
            generation=generation,
            page_size=self._page_size(params),
            offset=offset,
            limits=self._limits,
        )
        result: dict[str, object] = {"tools": page}
        if next_cursor is not None:
            result["nextCursor"] = next_cursor
        return result_response(request_id, result)

    def _page_arguments(self, params: Mapping[str, object]) -> tuple[object, int]:
        cursor = params.get("cursor")
        if cursor is not None and not isinstance(cursor, str):
            raise McpProtocolError(JSONRPC_INVALID_PARAMS, "cursor must be a string")
        return cursor, 0

    def _page_size(self, params: Mapping[str, object]) -> int:
        size = params.get("pageSize")
        if size is None:
            return self._limits.max_list_page_items
        if type(size) is not int:
            raise McpProtocolError(
                JSONRPC_INVALID_PARAMS, "pageSize must be an integer"
            )
        return size

    def _resolve_tool(self, name: str) -> _AddressedTool:
        if name.startswith(OPERATION_TOOL_PREFIX):
            operation = name[len(OPERATION_TOOL_PREFIX) :]
            if operation not in self._exposure.operation_tools:
                raise McpProtocolError(JSONRPC_INVALID_PARAMS, f"unknown tool {name!r}")
            return _AddressedTool(operation, None, False)
        sources = (
            tuple(self._command_sources()) if self._command_sources is not None else ()
        )
        if any(source.identifier == name for source in sources):
            target = f"{self._app_address}/command/{_segment(name)}"
            return _AddressedTool("command.invoke", target, True)
        raise McpProtocolError(JSONRPC_INVALID_PARAMS, f"unknown tool {name!r}")

    def _handle_tools_call(
        self, peer_id: str, request_id: str | int | None, params: Mapping[str, object]
    ) -> dict[str, object] | None:
        peer = self._require_active(peer_id)
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise McpProtocolError(JSONRPC_INVALID_PARAMS, "tools/call requires name")
        arguments = params.get("arguments", {})
        if not isinstance(arguments, Mapping):
            raise McpProtocolError(
                JSONRPC_INVALID_PARAMS, "tools/call arguments must be an object"
            )
        tool = self._resolve_tool(name)
        self._next_envelope += 1
        sequence = self._next_envelope
        meta = params.get("_meta")
        meta = meta if isinstance(meta, Mapping) else {}
        trace_id = self._trace_id(meta.get("avuiTraceId"), f"mcp-trace-{sequence}")
        if tool.is_command:
            envelope_arguments: dict[str, object] = dict(arguments)
            envelope_target = tool.target
            assert envelope_target is not None
        else:
            target_argument = arguments.get("target")
            if not isinstance(target_argument, str) or not target_argument:
                raise McpProtocolError(
                    JSONRPC_INVALID_PARAMS, "operation tools require a target address"
                )
            try:
                parsed = parse_address(target_argument)
            except Exception as error:
                raise McpProtocolError(
                    JSONRPC_INVALID_PARAMS,
                    "operation tool target is not an avui:// address",
                ) from error
            app_scope = self._app_address
            if f"avui://app/{parsed.app}" != app_scope:
                raise McpProtocolError(
                    JSONRPC_INVALID_PARAMS,
                    "operation tool target escapes this application",
                )
            envelope_target = target_argument
            envelope_arguments = {
                key: value for key, value in arguments.items() if key != "target"
            }
        try:
            envelope = ControlEnvelope(
                id=f"mcp-{sequence}",
                method=tool.method,
                target=envelope_target,
                arguments=envelope_arguments,
                trace_id=trace_id,
                capability_token=peer.token,
                session_id=peer_id,
                cancellation_token=f"mcp-cancel-{sequence}",
                timeout_ms=self._timeout_ms(meta.get("avuiTimeoutMs")),
            )
        except Exception as error:
            raise McpProtocolError(
                JSONRPC_INVALID_PARAMS, f"tool call is not a valid envelope: {error}"
            ) from error
        call = _PendingCall(
            peer_id,
            request_id,
            name,
            trace_id,
            str(envelope.cancellation_token),
        )
        key = (peer_id, request_id)
        self._pending[key] = call

        def complete(outcome: ControlOutcome) -> None:
            if (
                outcome.error is not None
                and outcome.error.code is ControlErrorCode.CONSENT_REQUIRED
            ):
                # Non-terminal consent notification: report operator-consent
                # pending through trace-correlated progress. The pending call
                # stays registered so a later MCP cancellation can reach it.
                approval = ""
                context = outcome.error.context or {}
                if isinstance(context, Mapping):
                    approval = str(context.get("approval", ""))
                params: dict[str, object] = {
                    "progressToken": request_id,
                    "progress": 0,
                    "total": 1,
                    "message": "consent required",
                    "_meta": {
                        "avui.traceId": trace_id,
                        "avui.consent": approval,
                        "avui.capability": str(context.get("capability", ""))
                        if isinstance(context, Mapping)
                        else "",
                    },
                }
                self._notify("notifications/progress", params)
                return
            self._pending.pop(key, None)
            self._emit_progress(call, 1, "terminal")
            self._ready.append(
                (peer_id, self._tool_call_response(request_id, name, outcome))
            )

        self._emit_progress(call, 0, "accepted")
        self._submit(envelope, complete)
        self._pump()
        ready = self.take_ready()
        for index, (ready_peer, response) in enumerate(ready):
            if ready_peer == peer_id and response.get("id") == request_id:
                del ready[index]
                self._ready = ready
                return response
        self._ready = ready
        return None

    def _tool_call_response(
        self, request_id: str | int | None, name: str, outcome: ControlOutcome
    ) -> dict[str, object]:
        if outcome.ok and outcome.result is not None:
            payload = tool_result_payload(outcome.result, self._limits)
            return result_response(request_id, payload)
        error = outcome.error
        if error is None:
            return error_response(
                request_id,
                JSONRPC_INTERNAL_ERROR,
                f"tool {name!r} completed without a result",
            )
        response = error_from_control(request_id, error.to_json())
        # Tool-level failures surface as a successful JSON-RPC response with
        # isError set only when the envelope itself completed; structured
        # errors keep their code and retryable flag (AVUI-MCP-007).
        return response

    def _emit_progress(self, call: _PendingCall, progress: int, message: str) -> None:
        if self._notification_sink is None:
            return
        if call.progress_events >= self._limits.max_progress_events_per_call:
            return
        call.progress_events += 1
        params: dict[str, object] = {
            "progressToken": call.request_id,
            "progress": progress,
            "total": 1,
            "message": message,
            "_meta": {"avui.traceId": call.trace_id},
        }
        self._notification_sink(_PROGRESS_NOTIFICATION, params)

    def _trace_id(self, requested: object, fallback: str) -> str:
        if (
            isinstance(requested, str)
            and requested
            and "\x00" not in requested
            and len(requested) <= _MAX_TRACE
        ):
            return requested
        return fallback

    def _timeout_ms(self, requested: object) -> int | None:
        if type(requested) is int and 500 <= requested <= 300_000:
            return requested
        return None

    # -- resources ---------------------------------------------------------

    def _registry_addresses(self, peer: _Peer | None = None) -> tuple[str, ...]:
        app_scope = self._app_address
        page_size = min(1000, self._limits.max_list_page_items)
        # Seam mode submits through the per-request rechecked path, which
        # requires an owned active session on every envelope.
        session_id: str | None = None
        capability_token: str | None = None
        if self._session_api is not None:
            if peer is None:
                raise McpServerError("seam registry listing requires a peer")
            session_id = peer.identifier
            capability_token = peer.token
        addresses: list[str] = []
        cursor: str | None = None
        for _page in range(1_024):
            self._next_envelope += 1
            sequence = self._next_envelope
            arguments: dict[str, object] = {"pageSize": page_size}
            if cursor is not None:
                arguments["cursor"] = cursor
            envelope = ControlEnvelope(
                id=f"mcp-list-{sequence}",
                method="list",
                target=app_scope,
                arguments=arguments,
                trace_id=f"mcp-trace-list-{sequence}",
                session_id=session_id,
                capability_token=capability_token,
            )
            outcomes: list[ControlOutcome] = []

            def complete(outcome: ControlOutcome) -> None:
                outcomes.append(outcome)

            if not self._submit(envelope, complete):
                raise McpServerError("registry listing hit queue backpressure")
            self._pump()
            if not outcomes:
                raise McpServerError("registry listing did not complete")
            outcome = outcomes[0]
            if not outcome.ok or outcome.result is None:
                raise McpServerError("registry listing failed")
            page = outcome.result.get("addresses")
            if not isinstance(page, (list, tuple)):
                raise McpServerError("registry listing returned no addresses")
            addresses.extend(item for item in page if isinstance(item, str))
            next_cursor = outcome.result.get("cursor")
            cursor = next_cursor if isinstance(next_cursor, str) else None
            if cursor is None:
                break
        if len(addresses) > self._limits.max_list_items:
            addresses = addresses[: self._limits.max_list_items]
        catalog: list[str] = []
        for address in addresses:
            object_class = parse_address(address).object_class
            if not self._exposure.admits_resource_class(object_class):
                continue
            catalog.append(address)
            if object_class == "view" and len(catalog) < self._limits.max_list_items:
                catalog.extend(self._view_widgets(address, peer))
        return tuple(catalog[: self._limits.max_list_items])

    def _view_widgets(
        self, view_address: str, peer: _Peer | None = None
    ) -> tuple[str, ...]:
        session_id: str | None = None
        capability_token: str | None = None
        if self._session_api is not None:
            if peer is None:
                raise McpServerError("seam registry listing requires a peer")
            session_id = peer.identifier
            capability_token = peer.token
        self._next_envelope += 1
        sequence = self._next_envelope
        envelope = ControlEnvelope(
            id=f"mcp-list-{sequence}",
            method="list",
            target=view_address,
            arguments={"pageSize": min(1000, self._limits.max_list_page_items)},
            trace_id=f"mcp-trace-list-{sequence}",
            session_id=session_id,
            capability_token=capability_token,
        )
        outcomes: list[ControlOutcome] = []

        def complete(outcome: ControlOutcome) -> None:
            outcomes.append(outcome)

        if not self._submit(envelope, complete):
            return ()
        self._pump()
        if not outcomes or not outcome_ok(outcomes[0]) or outcomes[0].result is None:
            return ()
        page = outcomes[0].result.get("addresses")
        if not isinstance(page, (list, tuple)):
            return ()
        widgets: list[str] = []
        for item in page:
            if isinstance(item, str) and parse_address(item).object_class == "widget":
                widgets.append(item)
        return tuple(widgets)

    def _handle_resources_list(
        self, peer_id: str, request_id: str | int | None, params: Mapping[str, object]
    ) -> dict[str, object]:
        self._require_active(peer_id)
        addresses = self._registry_addresses(self._peers.get(peer_id))
        catalog = tuple(
            resource_descriptor(
                address,
                parse_address(address).object_class,
                f"AVUI {parse_address(address).object_class}",
            )
            for address in addresses
        )
        generation = self._resource_generation.observe(addresses)
        cursor, offset = self._page_arguments(params)
        if cursor is not None:
            cursor_generation, offset = decode_page_cursor(cursor)
            if cursor_generation != generation:
                raise McpProtocolError(
                    JSONRPC_INVALID_PARAMS,
                    "registry generation advanced; re-list from the first page",
                    {"generation": generation, "cursorGeneration": cursor_generation},
                )
        page, next_cursor = page_slice(
            catalog,
            generation=generation,
            page_size=self._page_size(params),
            offset=offset,
            limits=self._limits,
        )
        result: dict[str, object] = {"resources": page}
        if next_cursor is not None:
            result["nextCursor"] = next_cursor
        return result_response(request_id, result)

    def _dispatch_sync(
        self,
        *,
        method: str,
        target: str,
        arguments: Mapping[str, object],
        peer_id: str | None,
        token: str | None,
    ) -> ControlOutcome:
        self._next_envelope += 1
        sequence = self._next_envelope
        envelope = ControlEnvelope(
            id=f"mcp-{sequence}",
            method=method,
            target=target,
            arguments=dict(arguments),
            trace_id=f"mcp-trace-{sequence}",
            capability_token=token,
            session_id=peer_id,
        )
        outcomes: list[ControlOutcome] = []

        def complete(outcome: ControlOutcome) -> None:
            outcomes.append(outcome)

        if not self._submit(envelope, complete):
            raise McpServerError("control submission hit queue backpressure")
        self._pump()
        if not outcomes:
            raise McpServerError("control submission did not complete")
        return outcomes[0]

    def _handle_resources_read(
        self, peer_id: str, request_id: str | int | None, params: Mapping[str, object]
    ) -> dict[str, object]:
        peer = self._require_active(peer_id)
        uri = params.get("uri")
        object_class = self._resource_class(uri)
        assert isinstance(uri, str)
        operation = resource_read_operation(object_class)
        outcome = self._dispatch_sync(
            method=operation,
            target=uri,
            arguments={},
            peer_id=peer_id,
            token=peer.token,
        )
        if not outcome.ok or outcome.result is None:
            assert outcome.error is not None
            return error_from_control(request_id, outcome.error.to_json())
        contents = [
            {
                "uri": uri,
                "mimeType": "application/json",
                "text": json.dumps(
                    _thaw_json(dict(outcome.result)),
                    ensure_ascii=False,
                    separators=(",", ":"),
                )[: self._limits.max_content_text_characters],
            }
        ]
        return result_response(request_id, {"contents": contents})

    def _resource_class(self, uri: object) -> str:
        if not isinstance(uri, str) or not uri.startswith("avui://"):
            raise McpProtocolError(
                JSONRPC_INVALID_PARAMS, "resource uri must be an avui:// address"
            )
        try:
            parsed = parse_address(uri)
        except Exception as error:
            raise McpProtocolError(
                JSONRPC_INVALID_PARAMS, "resource uri is not an avui:// address"
            ) from error
        if f"avui://app/{parsed.app}" != self._app_address:
            raise McpProtocolError(
                JSONRPC_INVALID_PARAMS, "resource uri escapes this application"
            )
        if not self._exposure.admits_resource_class(parsed.object_class):
            raise McpProtocolError(
                JSONRPC_INVALID_PARAMS,
                f"resource class {parsed.object_class!r} is not author-exposed",
            )
        return parsed.object_class

    def _handle_resources_subscribe(
        self, peer_id: str, request_id: str | int | None, params: Mapping[str, object]
    ) -> dict[str, object] | None:
        peer = self._require_active(peer_id)
        uri = params.get("uri")
        object_class = self._resource_class(uri)
        assert isinstance(uri, str)
        if not resource_watch_admitted(object_class):
            raise McpProtocolError(
                JSONRPC_INVALID_PARAMS,
                f"class {object_class!r} does not admit watch subscriptions",
            )
        if uri in peer.subscriptions:
            raise McpProtocolError(
                JSONRPC_INVALID_PARAMS, "resource already subscribed"
            )
        if len(peer.subscriptions) >= self._limits.max_subscriptions_per_peer:
            raise McpProtocolError(
                JSONRPC_INVALID_PARAMS, "peer subscription bound is full"
            )
        self._next_envelope += 1
        sequence = self._next_envelope
        cancellation_token = f"mcp-watch-{sequence}"
        envelope = ControlEnvelope(
            id=f"mcp-watch-{sequence}",
            method="watch",
            target=uri,
            arguments={},
            trace_id=f"mcp-trace-watch-{sequence}",
            capability_token=peer.token,
            session_id=peer_id,
            cancellation_token=cancellation_token,
        )
        state = {"open": True}

        def complete(outcome: ControlOutcome) -> None:
            if state["open"]:
                state["open"] = False
                if not outcome_ok(outcome) or outcome.result is None:
                    assert outcome.error is not None
                    self._ready.append(
                        (
                            peer_id,
                            error_from_control(request_id, outcome.error.to_json()),
                        )
                    )
                    return
                self._ready.append((peer_id, result_response(request_id, {})))
                return
            if outcome_ok(outcome) and isinstance(outcome.result, Mapping):
                kind = outcome.result.get("kind")
                if kind == "changed":
                    self._notify(
                        _RESOURCE_UPDATED_NOTIFICATION,
                        {
                            "uri": uri,
                            "subscriptionId": outcome.result.get("subscriptionId"),
                        },
                    )

        if not self._submit(envelope, complete):
            raise McpServerError("resource subscription hit queue backpressure")
        self._pump()
        peer.subscriptions[uri] = cancellation_token
        ready = self.take_ready()
        for index, (ready_peer, response) in enumerate(ready):
            if ready_peer == peer_id and response.get("id") == request_id:
                del ready[index]
                self._ready = ready
                return response
        self._ready = ready
        return None

    def _handle_resources_unsubscribe(
        self, peer_id: str, request_id: str | int | None, params: Mapping[str, object]
    ) -> dict[str, object]:
        peer = self._require_active(peer_id)
        uri = params.get("uri")
        if not isinstance(uri, str) or uri not in peer.subscriptions:
            raise McpProtocolError(JSONRPC_INVALID_PARAMS, "unknown subscription")
        token = peer.subscriptions.pop(uri)
        self._cancel_token(token)
        self._pump()
        return result_response(request_id, {})

    # -- prompts -----------------------------------------------------------

    def _handle_prompts_list(
        self, peer_id: str, request_id: str | int | None, params: Mapping[str, object]
    ) -> dict[str, object]:
        self._require_active(peer_id)
        templates = sorted(self._exposure.prompts, key=lambda item: item.name)
        catalog = tuple(prompt_descriptor(template) for template in templates)
        generation = self._prompt_generation.observe(
            tuple(json.dumps(item, sort_keys=True) for item in catalog)
        )
        cursor, offset = self._page_arguments(params)
        if cursor is not None:
            cursor_generation, offset = decode_page_cursor(cursor)
            if cursor_generation != generation:
                raise McpProtocolError(
                    JSONRPC_INVALID_PARAMS,
                    "registry generation advanced; re-list from the first page",
                    {"generation": generation, "cursorGeneration": cursor_generation},
                )
        page, next_cursor = page_slice(
            catalog,
            generation=generation,
            page_size=self._page_size(params),
            offset=offset,
            limits=self._limits,
        )
        result: dict[str, object] = {"prompts": page}
        if next_cursor is not None:
            result["nextCursor"] = next_cursor
        return result_response(request_id, result)

    def _handle_prompts_get(
        self, peer_id: str, request_id: str | int | None, params: Mapping[str, object]
    ) -> dict[str, object]:
        self._require_active(peer_id)
        name = params.get("name")
        if not isinstance(name, str):
            raise McpProtocolError(JSONRPC_INVALID_PARAMS, "prompts/get requires name")
        template = next(
            (item for item in self._exposure.prompts if item.name == name), None
        )
        if template is None:
            raise McpProtocolError(JSONRPC_INVALID_PARAMS, f"unknown prompt {name!r}")
        arguments = params.get("arguments", {})
        if not isinstance(arguments, Mapping):
            raise McpProtocolError(
                JSONRPC_INVALID_PARAMS, "prompt arguments must be an object"
            )
        expansion = expand_prompt(template, arguments, self._limits)
        return result_response(request_id, expansion)

    # -- helpers -----------------------------------------------------------

    def _notify(self, method: str, params: Mapping[str, object]) -> None:
        if self._notification_sink is not None:
            self._notification_sink(method, params)

    def _pump(self) -> None:
        if self._pump_fn is not None:
            self._pump_fn()

    def _find_session(self, peer_id: str) -> SessionRecord | None:
        if self._session_api is not None:
            return self._session_api.find_session(peer_id)
        assert self._sessions is not None
        return self._sessions.find(peer_id)

    def _submit(self, envelope: ControlEnvelope, completion: ControlCompletion) -> bool:
        if self._session_api is not None:
            return self._session_api.submit(envelope, completion)
        assert self._dispatcher is not None
        return self._dispatcher.submit(envelope, completion)

    def _cancel_token(self, token: str) -> None:
        if self._session_api is not None:
            if self._cancel_fn is not None:
                self._cancel_fn(token)
            return
        assert self._dispatcher is not None
        self._dispatcher.cancel(token)

    def _cancel_pending(self, peer_id: str) -> None:
        for key in [key for key in self._pending if key[0] == peer_id]:
            call = self._pending.pop(key)
            self._cancel_token(call.cancellation_token)

    def control_error_summary(self, outcome: ControlOutcome) -> dict[str, object]:
        """Expose one structured error loss-free (test/parity helper)."""

        assert outcome.error is not None
        return control_error_data(outcome.error.to_json())


def outcome_ok(outcome: ControlOutcome) -> bool:
    return outcome.ok


def _segment(identifier: str) -> str:
    from avui.core import encode_segment

    return encode_segment(identifier)
