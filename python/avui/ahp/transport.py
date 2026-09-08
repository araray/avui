"""AHP wire transports over the host/client adapter cores (AVUI-AHP-013, the
AHP rows of AVUI-CTL-019/020). Python mirror of cpp/include/avui/ahp/transport.hpp.

Transport matrix (file 10, Table 11.9):

- embedded host / local client (default local deployment): JSON-RPC over a
  same-user IPC / message-port stream with a peer-credential check at
  accept; no network listener is ever opened. The framing is a 4-byte
  big-endian length prefix; the platform binding is declared through
  :func:`ahp_ipc_platform_transport` for the capability profile;
- remote host / client: JSON-RPC over WebSocket with TLS mandatory (wss)
  and authentication at the upgrade request — before negotiation.

Network, TLS, and credential services are injected seams; this module owns
the framing codecs, the bounded upgrade-request parsing, and the
JSON-RPC ↔ adapter-core routing (initialize/subscribe/action/goodbye on
the host, ahp.message dispatch on the client). Disconnects converge on the
AHP core's reconnect-grace and C1 teardown paths (AVUI-AHP-014,
AVUI-CTL-020). The byte-stream/TLS/credential seam shapes and the
WebSocket codec deliberately mirror avui.mcp.transport — the two adapters
must stay independently removable — with wire behavior pinned
byte-for-byte by the shared corpora under tests/ahp and tests/mcp.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from avui.errors import ProtocolError
from avui.control import (
    AdapterHostError,
    CapabilityGrant,
    ClientIdentity,
    ControlErrorCode,
    StructuredControlError,
)

from .channel import ChannelCatchUp, PeerMessage
from .client import (
    AhpClientCore,
    AhpClientOpenResult,
    AhpHostHello,
    StreamResult,
)
from .host import AhpChannelDeclaration, AhpHostCore, AhpPeerHello
from .version import (
    AHP_PROTOCOL_VERSION,
    AhpError,
    SemanticVersion,
    VersionRange,
)

__all__ = [
    "AHP_RPC_ACTION",
    "AHP_RPC_GOODBYE",
    "AHP_RPC_INITIALIZE",
    "AHP_RPC_MESSAGE",
    "AHP_RPC_SUBSCRIBE",
    "AHP_RPC_UNSUBSCRIBE",
    "AhpByteStream",
    "AhpClientCredentials",
    "AhpClientWire",
    "AhpConnectionView",
    "AhpCredentialVerifier",
    "AhpGrantIssuer",
    "AhpIpcClientTransport",
    "AhpIpcFraming",
    "AhpIpcHostTransport",
    "AhpPeerCredentialCheck",
    "AhpStreamConnector",
    "AhpStreamListener",
    "AhpTlsTerminator",
    "AhpTransportError",
    "AhpTransportLimits",
    "AhpWsCodec",
    "AhpWsError",
    "AhpWsEvent",
    "AhpWssClientTransport",
    "AhpWssHostTransport",
    "ahp_ipc_platform_transport",
    "ahp_websocket_accept_key",
]


class AhpTransportError(ProtocolError):
    """Transport-level failure (framing, bounds, TLS, authentication)."""


# ---------------------------------------------------------------------------
# Injected service seams (mirror the MCP row; see the module docstring)
# ---------------------------------------------------------------------------


class AhpByteStream(Protocol):
    """One ordered byte stream: socket, TLS-wrapped socket, IPC pipe, fake.

    ``read`` is non-blocking: ``b""`` means no data available now;
    ``at_eof`` distinguishes orderly peer close. ``tls_secured`` reports the
    property asserted by the injected TLS service — remote transports refuse
    plaintext streams (AVUI-CTL-020).
    """

    def read(self, size: int) -> bytes: ...

    def write(self, data: bytes) -> None: ...

    def close(self) -> None: ...

    def at_eof(self) -> bool: ...

    def tls_secured(self) -> bool: ...

    def peer_description(self) -> str:
        """Operator-visible origin (address, credential class); no secrets."""
        ...


class AhpStreamListener(Protocol):
    def accept(self) -> AhpByteStream | None: ...

    def close(self) -> None: ...

    def listen_description(self) -> str: ...


class AhpTlsTerminator(Protocol):
    """Injected TLS service (AVUI-CTL-020)."""

    def wrap_server(self, stream: AhpByteStream) -> AhpByteStream: ...

    def wrap_client(self, stream: AhpByteStream, server_name: str) -> AhpByteStream: ...


class AhpCredentialVerifier(Protocol):
    """Maps upgrade-request credentials to a neutral client identity.

    Authentication completes at the upgrade request, before any AHP message
    is routed — before negotiation (AVUI-CTL-020). ``None`` refuses.
    """

    def verify(
        self, headers: Mapping[str, str], peer_description: str
    ) -> ClientIdentity | None: ...


class AhpClientCredentials(Protocol):
    """Resolves the Authorization header from the secret store at send time;
    the transport never stores or logs it."""

    def authorization_header(self) -> str: ...


class AhpPeerCredentialCheck(Protocol):
    """Local-row same-user check (Table 11.9, AHP embedded host): verifies
    the IPC peer runs as the expected user (SO_PEERCRED on POSIX). Injected
    so the platform binding is replaceable; mismatches are refused, never
    waived."""

    def same_user(self, stream: AhpByteStream) -> bool: ...


class AhpStreamConnector(Protocol):
    """Injected dial seam for the client rows."""

    def connect(self, host: str, port: int) -> AhpByteStream: ...

    def connect_local(self, endpoint: str) -> AhpByteStream: ...


def ahp_ipc_platform_transport() -> str:
    """The platform binding of the local row, recorded in the capability
    profile (AVUI-AHP-013 declares platform-specific IPC differences
    there)."""
    if sys.platform == "win32":
        return "windows-message-port"
    if os.name == "posix":
        return "unix-domain-socket"
    return "unsupported"


# ---------------------------------------------------------------------------
# Bounds
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AhpTransportLimits:
    max_frame_bytes: int = 256 * 1024
    max_message_bytes: int = 256 * 1024
    max_header_bytes: int = 8 * 1024
    max_connections: int = 8
    max_requests_per_window: int = 64
    request_window_ms: int = 1_000
    idle_timeout_ms: int = 60_000
    max_pending_output_bytes: int = 512 * 1024

    def __post_init__(self) -> None:
        if (
            self.max_frame_bytes <= 0
            or self.max_message_bytes <= 0
            or self.max_header_bytes <= 0
        ):
            raise AhpTransportError("AHP transport byte ceilings must be positive")
        if self.max_frame_bytes > self.max_message_bytes:
            raise AhpTransportError("AHP frame ceiling exceeds the message ceiling")
        if self.max_connections <= 0:
            raise AhpTransportError("AHP transport connection bound must be positive")
        if self.max_requests_per_window <= 0 or self.request_window_ms <= 0:
            raise AhpTransportError("AHP transport rate window must be positive")
        if self.idle_timeout_ms <= 0:
            raise AhpTransportError("AHP transport idle timeout must be positive")


# ---------------------------------------------------------------------------
# WebSocket framing codec (RFC 6455 subset; behavior pinned by tests/ahp)
# ---------------------------------------------------------------------------


class AhpWsError(AhpTransportError):
    """Protocol violation carrying the close code the peer must receive."""

    def __init__(self, close_code: int, message: str) -> None:
        super().__init__(message)
        self.close_code = close_code


@dataclass
class AhpWsEvent:
    kind: str  # "message" | "ping" | "pong" | "close"
    payload: bytes = b""
    close_code: int = 1000
    close_reason: str = ""


class AhpWsCodec:
    """Incremental frame decoder / message reassembler.

    The server role requires masked incoming frames and sends unmasked; the
    client role is the mirror. Control frames are RFC-bounded (125 bytes,
    never fragmented); fragmented messages reassemble under the message
    ceiling. Behavior is pinned byte-for-byte against the MCP row by the
    shared corpora; the codec is duplicated deliberately so the two adapters
    stay independently removable.
    """

    def __init__(self, role: str, max_frame_bytes: int, max_message_bytes: int) -> None:
        if role not in {"server", "client"}:
            raise AhpTransportError("websocket role must be 'server' or 'client'")
        if (
            max_frame_bytes <= 0
            or max_message_bytes <= 0
            or max_frame_bytes > max_message_bytes
        ):
            raise AhpTransportError("invalid AHP WebSocket codec bounds")
        self._role = role
        self._max_frame_bytes = max_frame_bytes
        self._max_message_bytes = max_message_bytes
        self._buffer = bytearray()
        self._fragmented = bytearray()
        self._fragmented_opcode = 0

    @property
    def message_in_progress(self) -> bool:
        return bool(self._fragmented)

    def feed(self, data: bytes) -> list[AhpWsEvent]:
        self._buffer += data
        if len(self._buffer) > self._max_frame_bytes + 14:
            raise AhpWsError(1009, "websocket frame exceeds the frame ceiling")
        events: list[AhpWsEvent] = []
        while True:
            available = len(self._buffer)
            if available < 2:
                break
            fin = bool(self._buffer[0] & 0x80)
            rsv = self._buffer[0] & 0x70
            opcode = self._buffer[0] & 0x0F
            masked = bool(self._buffer[1] & 0x80)
            length_tag = self._buffer[1] & 0x7F
            if rsv:
                raise AhpWsError(1002, "websocket frame sets reserved bits")
            if masked != (self._role == "server"):
                raise AhpWsError(
                    1002,
                    "client frame is not masked"
                    if self._role == "server"
                    else "server frame is masked",
                )
            header = 2
            if length_tag == 126:
                if available < header + 2:
                    break
                payload_length = int.from_bytes(self._buffer[2:4], "big")
                header += 2
            elif length_tag == 127:
                if available < header + 8:
                    break
                payload_length = int.from_bytes(self._buffer[2:10], "big")
                if payload_length & (1 << 63):
                    raise AhpWsError(1002, "websocket 64-bit length sets high bit")
                header += 8
            else:
                payload_length = length_tag
            if payload_length > self._max_frame_bytes:
                raise AhpWsError(1009, "websocket frame exceeds the frame ceiling")
            if masked:
                header += 4
            if available < header + payload_length:
                break  # partial frame: wait for more bytes
            payload = bytes(self._buffer[header : header + payload_length])
            if masked:
                key = self._buffer[header - 4 : header]
                payload = bytes(
                    value ^ key[index % 4] for index, value in enumerate(payload)
                )
            del self._buffer[: header + payload_length]

            if opcode & 0x8 and (not fin or payload_length > 125):
                raise AhpWsError(1002, "websocket control frame is fragmented")
            if opcode == 0x0:
                if not self._fragmented_opcode:
                    raise AhpWsError(1002, "websocket continuation without start")
                if len(self._fragmented) + len(payload) > self._max_message_bytes:
                    raise AhpWsError(
                        1009, "websocket message exceeds the message ceiling"
                    )
                self._fragmented += payload
                if fin:
                    events.append(AhpWsEvent("message", bytes(self._fragmented)))
                    self._fragmented.clear()
                    self._fragmented_opcode = 0
            elif opcode in (0x1, 0x2):
                if self._fragmented_opcode:
                    raise AhpWsError(1002, "websocket message interleaves frames")
                if len(payload) > self._max_message_bytes:
                    raise AhpWsError(
                        1009, "websocket message exceeds the message ceiling"
                    )
                if not fin:
                    self._fragmented = bytearray(payload)
                    self._fragmented_opcode = opcode
                else:
                    events.append(AhpWsEvent("message", payload))
            elif opcode == 0x8:
                if len(payload) == 1:
                    raise AhpWsError(1002, "websocket close carries a lone byte")
                code = 1000
                reason = ""
                if len(payload) >= 2:
                    code = int.from_bytes(payload[:2], "big")
                    reason = payload[2:].decode("utf-8", "replace")
                events.append(AhpWsEvent("close", b"", code, reason))
            elif opcode == 0x9:
                events.append(AhpWsEvent("ping", payload))
            elif opcode == 0xA:
                events.append(AhpWsEvent("pong", payload))
            else:
                raise AhpWsError(1002, "websocket opcode is reserved")
        return events

    def _encode_frame(self, opcode: int, fin: bool, payload: bytes) -> bytes:
        frame = bytearray()
        frame.append((0x80 if fin else 0x00) | (opcode & 0x0F))
        mask = self._role == "client"
        length = len(payload)
        if length < 126:
            frame.append((0x80 if mask else 0x00) | length)
        elif length <= 0xFFFF:
            frame.append((0x80 if mask else 0x00) | 126)
            frame += length.to_bytes(2, "big")
        else:
            frame.append((0x80 if mask else 0x00) | 127)
            frame += length.to_bytes(8, "big")
        if mask:
            key = os.urandom(4)
            frame += key
            frame += bytes(
                value ^ key[index % 4] for index, value in enumerate(payload)
            )
        else:
            frame += payload
        return bytes(frame)

    def encode_text(self, payload: str | bytes) -> bytes:
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        return self._encode_frame(0x1, True, payload)

    def encode_pong(self, payload: bytes = b"") -> bytes:
        return self._encode_frame(0xA, True, payload)

    def encode_close(self, code: int, reason: str = "") -> bytes:
        return self._encode_frame(
            0x8, True, code.to_bytes(2, "big") + reason.encode("utf-8")[:123]
        )


_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def ahp_websocket_accept_key(sec_websocket_key: str) -> str:
    """Sec-WebSocket-Accept for the upgrade handshake (RFC 6455 §1.3)."""
    digest = hashlib.sha1((sec_websocket_key + _WS_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


# ---------------------------------------------------------------------------
# Local row framing: 4-byte big-endian length-prefixed JSON documents
# ---------------------------------------------------------------------------


class AhpIpcFraming:
    """4-byte big-endian length-prefixed framing for the IPC row.

    :meth:`feed` harvests complete payloads from stream bytes and raises
    ``AhpTransportError("message-too-large" / "malformed-frame")`` on
    violations.
    """

    def __init__(self, max_frame_bytes: int) -> None:
        if max_frame_bytes <= 0:
            raise AhpTransportError("AHP IPC frame ceiling must be positive")
        self._max_frame_bytes = max_frame_bytes
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list[bytes]:
        self._buffer += data
        if len(self._buffer) > self._max_frame_bytes + 4:
            raise AhpTransportError("message-too-large")
        messages: list[bytes] = []
        while True:
            if len(self._buffer) < 4:
                break
            declared = int.from_bytes(self._buffer[:4], "big")
            if declared == 0:
                raise AhpTransportError("malformed-frame")
            if declared > self._max_frame_bytes:
                raise AhpTransportError("message-too-large")
            if len(self._buffer) < 4 + declared:
                break
            messages.append(bytes(self._buffer[4 : 4 + declared]))
            del self._buffer[: 4 + declared]
        return messages

    def encode(self, payload: str | bytes) -> bytes:
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        if not payload or len(payload) > self._max_frame_bytes:
            raise AhpTransportError("message-too-large")
        return len(payload).to_bytes(4, "big") + payload


# ---------------------------------------------------------------------------
# JSON-RPC vocabulary (corpus-pinned by tests/ahp/transport_frames_v1.json)
# ---------------------------------------------------------------------------

AHP_RPC_INITIALIZE = "ahp.initialize"
AHP_RPC_SUBSCRIBE = "ahp.subscribe"
AHP_RPC_UNSUBSCRIBE = "ahp.unsubscribe"
AHP_RPC_ACTION = "ahp.action"
AHP_RPC_GOODBYE = "ahp.goodbye"
AHP_RPC_MESSAGE = "ahp.message"

_INVALID_REQUEST = -32600
_METHOD_NOT_FOUND = -32601
_INVALID_PARAMS = -32602
_SERVER_ERROR = -32000

_Json = dict[str, Any]


def _dumps(document: Mapping[str, Any]) -> str:
    return json.dumps(document, separators=(",", ":"))


def _rpc_error(request_id: Any, code: int, message: str) -> _Json:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": message},
    }


def _rpc_result(request_id: Any, result: Mapping[str, Any]) -> _Json:
    return {"jsonrpc": "2.0", "id": request_id, "result": dict(result)}


def _json_uint(document: Mapping[str, Any], key: str) -> int | None:
    value = document.get(key)
    if type(value) is not int or value < 0:
        return None
    return value


def _error_payload(error: StructuredControlError) -> _Json:
    return {
        "code": error.code.value,
        "message": error.message,
        "retryable": error.retryable,
    }


@dataclass
class _UpgradeHead:
    method: str
    target: str
    headers: dict[str, str]  # names case-folded


def _parse_upgrade_head(head: str, max_header_bytes: int) -> _UpgradeHead:
    """Bounded HTTP/1.1 GET head for the WebSocket upgrade request (the only
    HTTP the AHP remote row speaks)."""
    if len(head.encode("utf-8")) > max_header_bytes:
        raise AhpTransportError("headers-too-large")
    lines = head.split("\r\n")
    parts = lines[0].split(" ") if lines and lines[0] else []
    if len(parts) != 3:
        raise AhpTransportError("malformed-request")
    method, target, version = parts
    if method != "GET" or not target or version != "HTTP/1.1":
        raise AhpTransportError("malformed-request")
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if not line:
            break
        name, separator, value = line.partition(":")
        if not separator or not name:
            raise AhpTransportError("malformed-request")
        headers[name.lower()] = value.strip(" \t")
    return _UpgradeHead(method, target, headers)


def _http_error_response(status: int, reason: str) -> bytes:
    body = reason.encode("utf-8")
    return (
        f"HTTP/1.1 {status} {reason}\r\nContent-Length: {len(body)}\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii") + body


# ---------------------------------------------------------------------------
# Host-side shared pieces
# ---------------------------------------------------------------------------

# Issues the channel-scoped grants the session is activated with after a
# successful negotiation (Table 11.9, channel-scoped grants at initialize).
AhpGrantIssuer = Callable[[ClientIdentity, str], tuple[CapabilityGrant, ...]]


@dataclass
class AhpConnectionView:
    """Operator-visible connection projection row: who is connected, from
    where, over which transport (never carries secrets)."""

    peer_key: str
    client_id: str
    state: str  # "authenticating" | "negotiating" | "connected"
    transport: str  # "wss" | "ipc"
    origin: str
    identity_name: str

    def to_json(self) -> dict[str, object]:
        return {
            "peer_key": self.peer_key,
            "client_id": self.client_id,
            "state": self.state,
            "transport": self.transport,
            "origin": self.origin,
            "identity": self.identity_name,
        }


@dataclass
class _PeerLink:
    verified_identity: ClientIdentity | None
    peer_origin: str
    session_identity: ClientIdentity | None = None
    client_id: str = ""
    initialized: bool = False


class _AhpHostPeerRouter:
    """Routes bounded JSON-RPC documents into AhpHostCore and renders the
    core's PeerMessage sink stream as ahp.message notifications. Shared by
    the wss and IPC host rows; transport-specific code supplies the per-peer
    send callback and the connection origin."""

    def __init__(
        self,
        core: AhpHostCore,
        grant_issuer: AhpGrantIssuer | None,
        origin: str,
        transport_label: str,
    ) -> None:
        self._core = core
        self._grant_issuer = grant_issuer
        self._origin = origin
        self._transport_label = transport_label
        self._links: dict[str, _PeerLink] = {}
        self._senders: dict[str, Callable[[_Json], None]] = {}
        self._by_client: dict[str, str] = {}

        def sink(client_id: str, message: dict[str, Any]) -> None:
            peer_key = self._by_client.get(client_id)
            if peer_key is None:
                return
            sender = self._senders.get(peer_key)
            if sender is None:
                return
            sender(
                {"jsonrpc": "2.0", "method": AHP_RPC_MESSAGE, "params": message}
            )

        core.set_peer_sink(sink)

    def attach(
        self,
        peer_key: str,
        sender: Callable[[_Json], None],
        verified_identity: ClientIdentity | None,
        peer_origin: str,
    ) -> None:
        self._links[peer_key] = _PeerLink(verified_identity, peer_origin)
        self._senders[peer_key] = sender

    def detach(self, peer_key: str, now_ms: int, reason: str) -> None:
        """Stream loss: an initialized peer enters the core's reconnect
        grace."""
        link = self._links.get(peer_key)
        if link is not None and link.initialized:
            self._core.peer_transport_lost(
                link.client_id, now_ms, f"transport-{peer_key}", reason
            )
            self._by_client.pop(link.client_id, None)
        self._links.pop(peer_key, None)
        self._senders.pop(peer_key, None)

    def detach_all(self, now_ms: int, reason: str) -> None:
        while self._links:
            self.detach(next(iter(self._links)), now_ms, reason)

    def client_id_of(self, peer_key: str) -> str | None:
        link = self._links.get(peer_key)
        if link is None or not link.initialized:
            return None
        return link.client_id

    def handle(
        self, peer_key: str, document: Any, now_ms: int
    ) -> _Json | None:
        if not isinstance(document, Mapping):
            return _rpc_error(None, _INVALID_REQUEST, "invalid-request")
        if (
            document.get("jsonrpc") != "2.0"
            or not isinstance(document.get("method"), str)
        ):
            return _rpc_error(
                document.get("id"), _INVALID_REQUEST, "invalid-request"
            )
        method = document["method"]
        request_id = document.get("id")
        notification = "id" not in document
        params = document.get("params", {})
        if not isinstance(params, Mapping):
            return _rpc_error(request_id, _INVALID_PARAMS, "invalid-params")

        if method == AHP_RPC_GOODBYE:
            self._handle_goodbye(peer_key)
            return None
        if notification:
            return None  # unknown notifications are bounded drops
        try:
            if method == AHP_RPC_INITIALIZE:
                return self._handle_initialize(peer_key, request_id, params, now_ms)
            if method == AHP_RPC_SUBSCRIBE:
                return self._handle_subscribe(peer_key, request_id, params)
            if method == AHP_RPC_UNSUBSCRIBE:
                return self._handle_unsubscribe(peer_key, request_id, params)
            if method == AHP_RPC_ACTION:
                return self._handle_action(peer_key, request_id, params)
            return _rpc_error(request_id, _METHOD_NOT_FOUND, "method-not-found")
        except AhpError as failure:
            return _rpc_error(request_id, _INVALID_PARAMS, str(failure))
        except AdapterHostError as failure:
            return _rpc_error(request_id, _SERVER_ERROR, str(failure))
        except ValueError as failure:
            return _rpc_error(request_id, _INVALID_PARAMS, str(failure))

    # -- internals ----------------------------------------------------------

    def _require_link(self, peer_key: str) -> _PeerLink:
        link = self._links.get(peer_key)
        if link is None:
            raise AhpTransportError("unknown transport peer")
        return link

    def _require_initialized(self, peer_key: str) -> _PeerLink:
        link = self._require_link(peer_key)
        if not link.initialized:
            raise AhpError("initialize must be the first request")
        return link

    def _handle_goodbye(self, peer_key: str) -> None:
        link = self._links.get(peer_key)
        if link is None or not link.initialized:
            return
        client_id = link.client_id
        self._by_client.pop(client_id, None)
        link.initialized = False
        self._core.disconnect_peer(client_id, f"transport-{peer_key}", "peer goodbye")

    def _handle_initialize(
        self, peer_key: str, request_id: Any, params: Mapping[str, Any], now_ms: int
    ) -> _Json:
        link = self._require_link(peer_key)
        if link.initialized:
            return _rpc_error(request_id, _INVALID_REQUEST, "already initialized")
        client_id = params.get("clientId", "")
        supported = params.get("supported")
        if (
            not isinstance(client_id, str)
            or not client_id
            or not isinstance(supported, Mapping)
        ):
            return _rpc_error(request_id, _INVALID_PARAMS, "invalid-params")
        minimum = supported.get("minimum", "")
        maximum = supported.get("maximum", "")
        version_range = VersionRange(
            SemanticVersion.parse(minimum if isinstance(minimum, str) else ""),
            SemanticVersion.parse(maximum if isinstance(maximum, str) else ""),
        )

        # Reconnect inside grace rides the ordered reconnect path for the
        # same C1 session; a fresh peer negotiates a new session.
        in_grace = any(
            view.client_id == client_id and view.in_grace
            for view in self._core.peers()
        )

        trace_id = f"transport-{peer_key}"
        if in_grace:
            result = self._core.reconnect_peer(
                client_id, version_range, now_ms, trace_id
            )
        else:
            verified = link.verified_identity
            if verified is None:
                name = ""
                version = ""
                client = params.get("client")
                if isinstance(client, Mapping):
                    if isinstance(client.get("name"), str):
                        name = client["name"]
                    if isinstance(client.get("version"), str):
                        version = client["version"]
                identity = ClientIdentity(
                    name,
                    version,
                    self._transport_label,
                    f"{self._origin} {link.peer_origin}",
                )
            else:
                identity = ClientIdentity(
                    verified.name,
                    verified.version,
                    self._transport_label,
                    verified.origin or f"{self._origin} {link.peer_origin}",
                )
            link.session_identity = identity
            result = self._core.connect_peer(
                AhpPeerHello(identity, client_id, version_range), trace_id
            )
        if not result.accepted:
            error = (
                _error_payload(result.error) if result.error is not None else {}
            )
            return _rpc_result(request_id, {"accepted": False, "error": error})
        if not in_grace:
            grants: tuple[CapabilityGrant, ...] = ()
            if self._grant_issuer is not None:
                issued_for = link.session_identity
                assert issued_for is not None
                grants = tuple(self._grant_issuer(issued_for, client_id))
            self._core.activate_peer(client_id, grants, trace_id)
        link.client_id = client_id
        link.initialized = True
        self._by_client[client_id] = peer_key
        return _rpc_result(
            request_id,
            {
                "accepted": True,
                "negotiatedVersion": (
                    ""
                    if result.negotiated_version is None
                    else str(result.negotiated_version)
                ),
                "sessionId": result.session_id,
                "channels": [channel.to_json() for channel in result.channels],
            },
        )

    def _handle_subscribe(
        self, peer_key: str, request_id: Any, params: Mapping[str, Any]
    ) -> _Json:
        link = self._require_initialized(peer_key)
        channel = params.get("channel", "")
        last_accepted = _json_uint(params, "lastAccepted")
        if (
            not isinstance(channel, str)
            or not channel
            or last_accepted is None
        ):
            return _rpc_error(request_id, _INVALID_PARAMS, "invalid-params")
        catch_up = self._core.subscribe_peer(link.client_id, channel, last_accepted)
        return _rpc_result(request_id, {"catchUp": catch_up.to_json()})

    def _handle_unsubscribe(
        self, peer_key: str, request_id: Any, params: Mapping[str, Any]
    ) -> _Json:
        link = self._require_initialized(peer_key)
        channel = params.get("channel", "")
        if not isinstance(channel, str) or not channel:
            return _rpc_error(request_id, _INVALID_PARAMS, "invalid-params")
        self._core.unsubscribe_peer(link.client_id, channel)
        return _rpc_result(request_id, {})

    def _handle_action(
        self, peer_key: str, request_id: Any, params: Mapping[str, Any]
    ) -> _Json:
        link = self._require_initialized(peer_key)
        channel = params.get("channel", "")
        kind = params.get("kind", "")
        ordinal = _json_uint(params, "ordinal")
        base_sequence = _json_uint(params, "baseSequence")
        payload = params.get("payload")
        if (
            not isinstance(channel, str)
            or not channel
            or not isinstance(kind, str)
            or not kind
            or ordinal is None
            or base_sequence is None
            or not isinstance(payload, Mapping)
        ):
            return _rpc_error(request_id, _INVALID_PARAMS, "invalid-params")
        trace_id = params.get("traceId", "")
        outcome = self._core.submit_peer_action(
            link.client_id,
            channel,
            kind,
            payload,
            ordinal,
            base_sequence,
            trace_id if isinstance(trace_id, str) and trace_id else f"transport-{peer_key}",
        )
        result: _Json = {
            "accepted": outcome.accepted,
            "duplicate": outcome.duplicate,
            "sequence": outcome.sequence,
        }
        if not outcome.accepted and not outcome.duplicate and outcome.error is not None:
            result["error"] = _error_payload(outcome.error)
        return _rpc_result(request_id, result)


# ---------------------------------------------------------------------------
# Remote host row: JSON-RPC over WebSocket, TLS mandatory
# ---------------------------------------------------------------------------


@dataclass
class _WssConnection:
    peer_key: str
    stream: AhpByteStream
    identity: ClientIdentity | None = None
    input_buffer: bytes = b""
    output_buffer: bytes = b""
    upgraded: bool = False
    closing: bool = False
    last_activity_ms: int = 0
    window_start_ms: int = 0
    requests_in_window: int = 0
    codec: AhpWsCodec | None = None


class AhpWssHostTransport:
    """JSON-RPC over WebSocket, TLS mandatory.

    Construction requires the TLS terminator and the credential verifier;
    accepted plaintext streams are closed unread; authentication completes
    at the upgrade request, before initialize (AVUI-CTL-020). Socket close
    enters the core's reconnect grace; a new initialize for the same client
    id inside the grace window rides the ordered reconnect path; grace
    exhaustion is swept through the ordinary C1 teardown (AVUI-AHP-014).
    """

    def __init__(
        self,
        core: AhpHostCore,
        listener: AhpStreamListener,
        tls: AhpTlsTerminator,
        authenticator: AhpCredentialVerifier,
        origin: str,
        grant_issuer: AhpGrantIssuer | None = None,
        limits: AhpTransportLimits | None = None,
    ) -> None:
        self._limits = limits or AhpTransportLimits()
        if not origin:
            raise AhpTransportError("AHP wss origin label is required")
        if listener is None:
            raise AhpTransportError("AHP wss transport requires a listener")
        if tls is None:
            raise AhpTransportError("AHP remote rows require TLS (AVUI-CTL-020)")
        if authenticator is None:
            raise AhpTransportError(
                "AHP remote rows require credential verification (AVUI-CTL-020)"
            )
        self._core = core
        self._listener = listener
        self._tls = tls
        self._authenticator = authenticator
        self._origin = origin
        self._router = _AhpHostPeerRouter(core, grant_issuer, origin, "wss")
        self._connections: list[_WssConnection] = []
        self._next_connection = 0
        self._closed = False

    @property
    def origin(self) -> str:
        return self._origin

    @property
    def closed(self) -> bool:
        return self._closed

    def connection_count(self) -> int:
        return len(self._connections)

    def connections(self) -> list[AhpConnectionView]:
        views = []
        for connection in self._connections:
            state = "connected" if connection.identity is not None else "authenticating"
            client_id = self._router.client_id_of(connection.peer_key)
            if client_id is None:
                client_id = ""
                if state == "connected":
                    state = "negotiating"
            views.append(
                AhpConnectionView(
                    peer_key=connection.peer_key,
                    client_id=client_id,
                    state=state,
                    transport="wss",
                    origin=(
                        self._origin + " " + connection.stream.peer_description()
                    ),
                    identity_name=(
                        connection.identity.name if connection.identity else ""
                    ),
                )
            )
        return views

    def poll(self, now_ms: int) -> None:
        if self._closed:
            return
        self._core.sweep_grace(now_ms)
        self._accept_pending(now_ms)
        index = 0
        while index < len(self._connections):
            connection = self._connections[index]
            drop = False
            reason = "connection closed"
            try:
                if (
                    len(connection.output_buffer)
                    <= self._limits.max_pending_output_bytes
                ):
                    while True:
                        chunk = connection.stream.read(4096)
                        if not chunk:
                            break
                        connection.last_activity_ms = now_ms
                        connection.input_buffer += chunk
                if len(connection.input_buffer) > self._limits.max_message_bytes:
                    reason = "message exceeds the message ceiling"
                    drop = True
                else:
                    self._service(connection, now_ms)
                    if connection.output_buffer:
                        connection.stream.write(connection.output_buffer)
                        connection.output_buffer = b""
            except AhpWsError as failure:
                try:
                    if connection.codec is not None:
                        connection.stream.write(
                            connection.codec.encode_close(
                                failure.close_code, str(failure)
                            )
                        )
                except AhpTransportError:
                    pass
                reason = str(failure)
                drop = True
            except AhpTransportError as failure:
                reason = str(failure)
                drop = True
            if not drop and connection.stream.at_eof():
                reason = "transport eof"
                drop = True
            if (
                not drop
                and now_ms - connection.last_activity_ms
                > self._limits.idle_timeout_ms
            ):
                reason = "idle timeout"
                drop = True
            if not drop and connection.closing:
                drop = True
            if drop:
                self._drop_connection(index, now_ms, reason)
            else:
                index += 1

    def close(self) -> None:
        """Idempotent: every peer is disconnected through the core's
        ordinary teardown and every stream closes."""
        if self._closed:
            return
        self._closed = True
        for connection in reversed(self._connections):
            client_id = self._router.client_id_of(connection.peer_key)
            if client_id is not None:
                self._router.detach(connection.peer_key, 0, "transport closing")
                self._core.disconnect_peer(
                    client_id, "transport-close", "transport closed"
                )
            connection.stream.close()
        self._connections.clear()
        self._core.set_peer_sink(None)
        self._listener.close()

    # -- internals ----------------------------------------------------------

    def _accept_pending(self, now_ms: int) -> None:
        while len(self._connections) < self._limits.max_connections:
            accepted = self._listener.accept()
            if accepted is None:
                break
            secured = self._tls.wrap_server(accepted)
            if not secured.tls_secured():
                # Plaintext on a remote row: closed unread (AVUI-CTL-020).
                secured.close()
                continue
            self._next_connection += 1
            self._connections.append(
                _WssConnection(
                    peer_key=f"wss-{self._next_connection}",
                    stream=secured,
                    last_activity_ms=now_ms,
                    window_start_ms=now_ms,
                )
            )

    def _drop_connection(self, index: int, now_ms: int, reason: str) -> None:
        connection = self._connections.pop(index)
        self._router.detach(connection.peer_key, now_ms, reason)
        connection.stream.close()

    def _service(self, connection: _WssConnection, now_ms: int) -> None:
        if now_ms - connection.window_start_ms >= self._limits.request_window_ms:
            connection.window_start_ms = now_ms
            connection.requests_in_window = 0
        if not connection.upgraded:
            head_end = connection.input_buffer.find(b"\r\n\r\n")
            if head_end < 0:
                if len(connection.input_buffer) > self._limits.max_header_bytes:
                    raise AhpTransportError("headers-too-large")
                return
            head = _parse_upgrade_head(
                connection.input_buffer[: head_end + 2].decode("utf-8", "strict"),
                self._limits.max_header_bytes,
            )
            connection.input_buffer = connection.input_buffer[head_end + 4 :]
            key = head.headers.get("sec-websocket-key")
            upgrade = head.headers.get("upgrade", "")
            if key is None or upgrade.lower() != "websocket":
                connection.output_buffer += _http_error_response(400, "Bad Request")
                connection.closing = True
                return
            # Authentication before negotiation (AVUI-CTL-020).
            verified = self._authenticator.verify(
                head.headers, connection.stream.peer_description()
            )
            if verified is None:
                connection.output_buffer += _http_error_response(
                    401, "Unauthorized"
                )
                connection.closing = True
                return
            connection.identity = ClientIdentity(
                verified.name,
                verified.version,
                "wss",
                self._origin + " " + connection.stream.peer_description(),
            )
            connection.output_buffer += (
                "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                "Connection: Upgrade\r\nSec-WebSocket-Accept: "
                + ahp_websocket_accept_key(key)
                + "\r\n\r\n"
            ).encode("ascii")
            connection.upgraded = True
            connection.codec = AhpWsCodec(
                "server",
                self._limits.max_frame_bytes,
                self._limits.max_message_bytes,
            )
            peer_key = connection.peer_key

            def send(message: _Json, *, _peer_key: str = peer_key) -> None:
                if self._closed:
                    return
                for candidate in self._connections:
                    if candidate.peer_key == _peer_key and candidate.codec:
                        candidate.output_buffer += candidate.codec.encode_text(
                            _dumps(message)
                        )
                        return

            self._router.attach(
                peer_key,
                send,
                connection.identity,
                connection.stream.peer_description(),
            )
        if not connection.upgraded:
            return
        assert connection.codec is not None
        events = connection.codec.feed(connection.input_buffer)
        connection.input_buffer = b""
        for event in events:
            if event.kind == "message":
                connection.requests_in_window += 1
                if (
                    connection.requests_in_window
                    > self._limits.max_requests_per_window
                ):
                    connection.output_buffer += connection.codec.encode_close(
                        1008, "rate limit exceeded"
                    )
                    connection.closing = True
                    return
                try:
                    document = json.loads(event.payload)
                except ValueError:
                    connection.output_buffer += connection.codec.encode_text(
                        _dumps(_rpc_error(None, _INVALID_REQUEST, "invalid-request"))
                    )
                    continue
                response = self._router.handle(connection.peer_key, document, now_ms)
                if response is not None:
                    connection.output_buffer += connection.codec.encode_text(
                        _dumps(response)
                    )
            elif event.kind == "ping":
                connection.output_buffer += connection.codec.encode_pong(
                    event.payload
                )
            elif event.kind == "close":
                connection.output_buffer += connection.codec.encode_close(
                    event.close_code, ""
                )
                connection.closing = True
                return


# ---------------------------------------------------------------------------
# Local host row: same-user IPC/message-port, never a network socket
# ---------------------------------------------------------------------------


@dataclass
class _IpcConnection:
    peer_key: str
    stream: AhpByteStream
    framing: AhpIpcFraming
    output_buffer: bytes = b""
    closing: bool = False
    last_activity_ms: int = 0
    window_start_ms: int = 0
    requests_in_window: int = 0


class AhpIpcHostTransport:
    """JSON-RPC over a same-user IPC/message-port listener (AF_UNIX or
    platform message port; never a network socket). The peer credential
    check runs at accept; refusal closes the stream unread."""

    def __init__(
        self,
        core: AhpHostCore,
        listener: AhpStreamListener,
        peer_check: AhpPeerCredentialCheck,
        origin: str = "same-user",
        grant_issuer: AhpGrantIssuer | None = None,
        limits: AhpTransportLimits | None = None,
    ) -> None:
        self._limits = limits or AhpTransportLimits()
        if not origin:
            raise AhpTransportError("AHP IPC origin label is required")
        if listener is None:
            raise AhpTransportError("AHP IPC transport requires a listener")
        if peer_check is None:
            raise AhpTransportError(
                "AHP local rows require a same-user peer credential check"
            )
        self._core = core
        self._listener = listener
        self._peer_check = peer_check
        self._origin = origin
        self._router = _AhpHostPeerRouter(core, grant_issuer, origin, "ipc")
        self._connections: list[_IpcConnection] = []
        self._next_connection = 0
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def connection_count(self) -> int:
        return len(self._connections)

    def connections(self) -> list[AhpConnectionView]:
        views = []
        for connection in self._connections:
            client_id = self._router.client_id_of(connection.peer_key) or ""
            views.append(
                AhpConnectionView(
                    peer_key=connection.peer_key,
                    client_id=client_id,
                    state="connected" if client_id else "negotiating",
                    transport="ipc",
                    origin=(
                        self._origin + " " + connection.stream.peer_description()
                    ),
                    identity_name="",
                )
            )
        return views

    def poll(self, now_ms: int) -> None:
        if self._closed:
            return
        self._core.sweep_grace(now_ms)
        self._accept_pending(now_ms)
        index = 0
        while index < len(self._connections):
            connection = self._connections[index]
            drop = False
            reason = "connection closed"
            try:
                self._service(connection, now_ms)
            except AhpTransportError as failure:
                reason = str(failure)
                drop = True
            if not drop and connection.stream.at_eof():
                reason = "transport eof"
                drop = True
            if (
                not drop
                and now_ms - connection.last_activity_ms
                > self._limits.idle_timeout_ms
            ):
                reason = "idle timeout"
                drop = True
            if not drop and connection.closing:
                drop = True
            if drop:
                self._drop_connection(index, now_ms, reason)
            else:
                index += 1

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for connection in reversed(self._connections):
            client_id = self._router.client_id_of(connection.peer_key)
            if client_id is not None:
                self._router.detach(connection.peer_key, 0, "transport closing")
                self._core.disconnect_peer(
                    client_id, "transport-close", "transport closed"
                )
            connection.stream.close()
        self._connections.clear()
        self._core.set_peer_sink(None)
        self._listener.close()

    # -- internals ----------------------------------------------------------

    def _accept_pending(self, now_ms: int) -> None:
        while len(self._connections) < self._limits.max_connections:
            accepted = self._listener.accept()
            if accepted is None:
                break
            # Same-user peer credential check before any byte is read
            # (Table 11.9).
            if not self._peer_check.same_user(accepted):
                accepted.close()
                continue
            self._next_connection += 1
            peer_key = f"ipc-{self._next_connection}"
            origin = self._origin + " " + accepted.peer_description()

            def send(message: _Json, *, _peer_key: str = peer_key) -> None:
                if self._closed:
                    return
                for candidate in self._connections:
                    if candidate.peer_key == _peer_key:
                        candidate.output_buffer += candidate.framing.encode(
                            _dumps(message)
                        )
                        return

            self._router.attach(peer_key, send, None, origin)
            self._connections.append(
                _IpcConnection(
                    peer_key=peer_key,
                    stream=accepted,
                    framing=AhpIpcFraming(self._limits.max_message_bytes),
                    last_activity_ms=now_ms,
                    window_start_ms=now_ms,
                )
            )

    def _drop_connection(self, index: int, now_ms: int, reason: str) -> None:
        connection = self._connections.pop(index)
        self._router.detach(connection.peer_key, now_ms, reason)
        connection.stream.close()

    def _service(self, connection: _IpcConnection, now_ms: int) -> None:
        if now_ms - connection.window_start_ms >= self._limits.request_window_ms:
            connection.window_start_ms = now_ms
            connection.requests_in_window = 0
        while True:
            chunk = connection.stream.read(4096)
            if not chunk:
                break
            connection.last_activity_ms = now_ms
            messages = connection.framing.feed(chunk)
            for payload in messages:
                connection.requests_in_window += 1
                if (
                    connection.requests_in_window
                    > self._limits.max_requests_per_window
                ):
                    connection.closing = True
                    return
                try:
                    document = json.loads(payload)
                except ValueError:
                    connection.output_buffer += connection.framing.encode(
                        _dumps(_rpc_error(None, _INVALID_REQUEST, "invalid-request"))
                    )
                    continue
                response = self._router.handle(connection.peer_key, document, now_ms)
                if response is not None:
                    connection.output_buffer += connection.framing.encode(
                        _dumps(response)
                    )
        if (
            connection.output_buffer
            and len(connection.output_buffer) <= self._limits.max_pending_output_bytes
        ):
            connection.stream.write(connection.output_buffer)
            connection.output_buffer = b""


# ---------------------------------------------------------------------------
# Client wire (shared JSON-RPC driver for the wss and IPC client rows)
# ---------------------------------------------------------------------------


class AhpClientWire:
    """Drives the client side of the JSON-RPC vocabulary into AhpClientCore:
    initialize (SemVer negotiation through open_host_session), ahp.message
    dispatch (snapshot/action/catch-up/rejection/degradation), action
    proposals as write-ahead ahp.action requests, and ordered reconnect with
    per-channel last-accepted heads presented at initialize."""

    def __init__(
        self,
        core: AhpClientCore,
        host_identity: ClientIdentity,
        grants: tuple[CapabilityGrant, ...],
        send: Callable[[_Json], None],
    ) -> None:
        if send is None:
            raise AhpTransportError("AHP client wire requires a send callback")
        self._core = core
        self._host_identity = host_identity
        self._grants = grants
        self._send = send
        self._next_request = 0
        self._open_started = False
        self._open_id: int | None = None
        self._open_result: AhpClientOpenResult | None = None
        self._degraded_channels: list[str] = []

    @property
    def open_started(self) -> bool:
        return self._open_started

    @property
    def open_result(self) -> AhpClientOpenResult | None:
        return self._open_result

    @property
    def degraded_channels(self) -> tuple[str, ...]:
        """ahp.channel-degraded notifications surfaced for the transcript."""
        return tuple(self._degraded_channels)

    def _request(self, method: str, params: Mapping[str, Any]) -> _Json:
        self._next_request += 1
        return {
            "jsonrpc": "2.0",
            "id": self._next_request,
            "method": method,
            "params": dict(params),
        }

    def begin_open(self, trace_id: str) -> None:
        """Begin the initialize exchange: sends ahp.initialize declaring the
        client's supported range and the per-channel last-accepted heads."""
        if self._open_started:
            raise AhpTransportError("AHP client open already started")
        self._open_started = True
        document = self._request(
            AHP_RPC_INITIALIZE,
            {
                "client": {"name": "avui-ahp-client", "version": "1.0"},
                "clientId": self._core.own_client_id,
                "supported": {
                    "minimum": AHP_PROTOCOL_VERSION,
                    "maximum": AHP_PROTOCOL_VERSION,
                },
                "lastAccepted": dict(self._core.last_accepted_sequences()),
                "traceId": trace_id,
            },
        )
        self._open_id = self._next_request
        self._send(document)

    def handle(self, document: Any, trace_id: str) -> None:
        """Feed one inbound document. Completes open_host_session on the
        initialize result; dispatches ahp.message notifications into the
        core."""
        if not isinstance(document, Mapping):
            return
        request_id = document.get("id")
        if (
            type(request_id) is int
            and self._open_id is not None
            and request_id == self._open_id
            and self._open_result is None
        ):
            self._handle_open_response(document, trace_id)
            return
        result = document.get("result")
        if isinstance(result, Mapping) and "catchUp" in result:
            self._handle_catch_up(result["catchUp"], trace_id)
            return
        if document.get("method") != AHP_RPC_MESSAGE:
            return
        params = document.get("params")
        if not isinstance(params, Mapping):
            return
        try:
            message = PeerMessage.from_json(params)
        except (AhpError, ValueError):
            return  # malformed peer document: bounded drop
        self._dispatch_message(message, trace_id)

    def propose(
        self,
        channel: str,
        kind: str,
        payload: Mapping[str, Any],
        trace_id: str,
    ) -> bool:
        """Write-ahead optimistic action: returns False when the core
        refused the proposal (unknown/degraded channel, pending bound
        full)."""
        action = self._core.propose_action(channel, kind, payload)
        if action is None:
            return False
        self._send(
            self._request(
                AHP_RPC_ACTION,
                {
                    "channel": channel,
                    "kind": action.kind,
                    "payload": dict(action.payload),
                    "ordinal": action.origin.ordinal,
                    "baseSequence": action.base_sequence,
                    "traceId": trace_id,
                },
            )
        )
        return True

    def send_goodbye(self, trace_id: str) -> None:
        self._send(
            {
                "jsonrpc": "2.0",
                "method": AHP_RPC_GOODBYE,
                "params": {"traceId": trace_id},
            }
        )

    # -- internals ----------------------------------------------------------

    def _handle_open_response(self, document: Mapping[str, Any], trace_id: str) -> None:
        error = document.get("error")
        if isinstance(error, Mapping):
            message = error.get("message", "initialize failed")
            self._open_result = AhpClientOpenResult(
                False,
                None,
                "",
                (),
                StructuredControlError(
                    ControlErrorCode.VALIDATION_FAILED,
                    "protocol",
                    False,
                    str(message)[:1024],
                ),
            )
            return
        payload = document.get("result")
        if not isinstance(payload, Mapping):
            return
        if not payload.get("accepted", False):
            detail = payload.get("error")
            message = "negotiation failed"
            if isinstance(detail, Mapping) and isinstance(
                detail.get("message"), str
            ):
                message = detail["message"]
            self._open_result = AhpClientOpenResult(
                False,
                None,
                "",
                (),
                StructuredControlError(
                    ControlErrorCode.UNSUPPORTED_VERSION,
                    "protocol",
                    False,
                    message[:1024],
                ),
            )
            return
        hello = AhpHostHello()
        negotiated = payload.get("negotiatedVersion", "")
        channels: list[AhpChannelDeclaration] = []
        if isinstance(negotiated, str) and negotiated:
            try:
                hello = AhpHostHello(
                    supported=VersionRange.pinned(SemanticVersion.parse(negotiated))
                )
            except AhpError:
                hello = AhpHostHello()
        served = payload.get("channels")
        if isinstance(served, list):
            for entry in served:
                if not isinstance(entry, Mapping):
                    continue
                uri = entry.get("uri", "")
                stability = entry.get("stabilityIndex", 0)
                degraded = entry.get("degraded", False)
                channels.append(
                    AhpChannelDeclaration(
                        uri if isinstance(uri, str) else "",
                        stability if type(stability) is int else 0,
                        degraded if type(degraded) is bool else False,
                    )
                )
        hello = AhpHostHello(supported=hello.supported, channels=tuple(channels))
        self._open_result = self._core.open_host_session(
            self._host_identity, hello, self._grants, trace_id
        )
        # Snapshot catch-up on join (§11.5.3): subscribe every attached
        # channel at its last-accepted head.
        if self._open_result.accepted:
            for uri, head in self._core.last_accepted_sequences().items():
                self._send(
                    self._request(
                        AHP_RPC_SUBSCRIBE,
                        {"channel": uri, "lastAccepted": head},
                    )
                )

    def _handle_catch_up(self, document: Any, trace_id: str) -> None:
        """Subscribe responses carry the channel catch-up document."""
        try:
            catch_up = ChannelCatchUp.from_json(document)
        except (AhpError, ValueError):
            return
        resubmit = self._core.apply_catch_up(catch_up)
        if resubmit is None:
            return
        for action in resubmit:
            self._send(
                self._request(
                    AHP_RPC_ACTION,
                    {
                        "channel": catch_up.snapshot.uri,
                        "kind": action.kind,
                        "payload": dict(action.payload),
                        "ordinal": action.origin.ordinal,
                        "baseSequence": action.base_sequence,
                        "traceId": trace_id,
                    },
                )
            )

    def _dispatch_message(self, message: PeerMessage, trace_id: str) -> None:
        if message.type == PeerMessage.TYPE_ACTION and message.action is not None:
            applied = self._core.apply_authoritative_action(
                message.channel, message.action
            )
            if applied == StreamResult.GAP:
                # Ordered catch-up: resubscribe from the current head
                # (§11.5.3).
                self._send(
                    self._request(
                        AHP_RPC_SUBSCRIBE,
                        {
                            "channel": message.channel,
                            "lastAccepted": self._core.channel_head(
                                message.channel
                            ),
                        },
                    )
                )
        elif (
            message.type == PeerMessage.TYPE_REJECTED
            and message.origin is not None
            and message.error is not None
        ):
            self._core.apply_rejection(
                message.channel,
                message.origin,
                message.error,
                message.trace_id or trace_id,
            )
        elif message.type == PeerMessage.TYPE_SNAPSHOT and message.snapshot is not None:
            self._core.apply_snapshot(message.snapshot)
        elif (
            message.type == PeerMessage.TYPE_CATCH_UP
            and message.catch_up is not None
        ):
            resubmit = self._core.apply_catch_up(message.catch_up)
            if resubmit is not None:
                for action in resubmit:
                    self._send(
                        self._request(
                            AHP_RPC_ACTION,
                            {
                                "channel": message.channel,
                                "kind": action.kind,
                                "payload": dict(action.payload),
                                "ordinal": action.origin.ordinal,
                                "baseSequence": action.base_sequence,
                                "traceId": trace_id,
                            },
                        )
                    )
        elif message.type == PeerMessage.TYPE_CHANNEL_DEGRADED:
            if message.channel not in self._degraded_channels:
                self._degraded_channels.append(message.channel)


# ---------------------------------------------------------------------------
# Remote client row: wss only (TLS is mandatory)
# ---------------------------------------------------------------------------


class AhpWssClientTransport:
    """wss client: the endpoint URL must use the wss:// scheme and the
    dialed stream must report tls_secured() (AVUI-CTL-020)."""

    def __init__(
        self,
        core: AhpClientCore,
        endpoint_url: str,
        connector: AhpStreamConnector,
        tls: AhpTlsTerminator,
        credentials: AhpClientCredentials,
        grants: tuple[CapabilityGrant, ...],
        limits: AhpTransportLimits | None = None,
    ) -> None:
        self._limits = limits or AhpTransportLimits()
        if connector is None or tls is None or credentials is None:
            raise AhpTransportError(
                "AHP wss client requires connector, TLS, and credentials"
            )
        scheme = "wss://"
        if not endpoint_url.startswith(scheme):
            raise AhpTransportError(
                "AHP remote endpoints require wss:// (TLS is mandatory)"
            )
        remainder = endpoint_url[len(scheme) :]
        slash = remainder.find("/")
        authority = remainder if slash < 0 else remainder[:slash]
        self._path = "/" if slash < 0 else remainder[slash:]
        self._port = 443
        colon = authority.rfind(":")
        if colon >= 0:
            self._host = authority[:colon]
            try:
                port = int(authority[colon + 1 :])
            except ValueError:
                raise AhpTransportError("invalid AHP endpoint port") from None
            if not 1 <= port <= 65535:
                raise AhpTransportError("invalid AHP endpoint port")
            self._port = port
        else:
            self._host = authority
        if not self._host:
            raise AhpTransportError("AHP endpoint host is empty")
        self._origin_label = f"wss://{authority}{self._path}"
        self._core = core
        self._endpoint_url = endpoint_url
        self._connector = connector
        self._tls = tls
        self._credentials = credentials
        self._stream: AhpByteStream | None = None
        self._codec: AhpWsCodec | None = None
        self._input_buffer = b""
        self._handshake_key = ""
        self._pending_trace = ""
        self._upgraded = False
        self._closed = False
        host_identity = ClientIdentity(
            self._host, "remote", "wss", self._origin_label
        )
        self._wire = AhpClientWire(core, host_identity, grants, self._send_json)

    @property
    def origin_label(self) -> str:
        """Operator-visible origin of the remote host (never secrets)."""
        return self._origin_label

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def wire(self) -> AhpClientWire:
        return self._wire

    def open_result(self) -> AhpClientOpenResult | None:
        return self._wire.open_result

    def _send_json(self, document: _Json) -> None:
        if self._stream is None or self._closed or self._codec is None:
            raise AhpTransportError("AHP wss client is not connected")
        self._stream.write(self._codec.encode_text(_dumps(document)))

    def begin_open(self, trace_id: str) -> None:
        """Connects, performs the WebSocket upgrade with the credential
        header, and begins initialize. Raises AhpTransportError on
        transport/auth failure (authentication before negotiation)."""
        if self._stream is not None:
            raise AhpTransportError("AHP wss client open already started")
        dialed = self._connector.connect(self._host, self._port)
        if dialed is None:
            raise AhpTransportError("AHP wss connector refused the connection")
        stream = self._tls.wrap_client(dialed, self._host)
        if not stream.tls_secured():
            stream.close()
            raise AhpTransportError(
                "AHP wss client got a plaintext stream (TLS is mandatory)"
            )
        self._stream = stream
        self._codec = AhpWsCodec(
            "client", self._limits.max_frame_bytes, self._limits.max_message_bytes
        )
        # RFC 6455 example key: deterministic, handshake only.
        self._handshake_key = "x3JJHMbDL1EzLkh9GBhXDw=="
        stream.write(
            (
                f"GET {self._path} HTTP/1.1\r\nHost: {self._host}\r\n"
                "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                "Sec-WebSocket-Version: 13\r\n"
                f"Sec-WebSocket-Key: {self._handshake_key}\r\n"
                f"Authorization: {self._credentials.authorization_header()}\r\n\r\n"
            ).encode("ascii")
        )
        self._pending_trace = trace_id

    def poll(self) -> bool:
        """Services inbound frames; returns True once open_result() is
        set."""
        if self._stream is None or self._closed:
            return self._wire.open_result is not None
        while True:
            chunk = self._stream.read(4096)
            if not chunk:
                break
            self._input_buffer += chunk
            if len(self._input_buffer) > self._limits.max_message_bytes:
                raise AhpTransportError(
                    "inbound message exceeds the message ceiling"
                )
        if not self._upgraded:
            head_end = self._input_buffer.find(b"\r\n\r\n")
            if head_end < 0:
                return False
            head = self._input_buffer[: head_end + 2].decode("utf-8", "replace")
            self._input_buffer = self._input_buffer[head_end + 4 :]
            status_line = head.split("\r\n", 1)[0]
            if " 401" in status_line or " 403" in status_line:
                self.close("authentication failed")
                raise AhpTransportError("authentication failed")
            if " 101" not in status_line:
                self.close("upgrade refused")
                raise AhpTransportError("websocket upgrade refused")
            expected = (
                "sec-websocket-accept: "
                + ahp_websocket_accept_key(self._handshake_key)
            )
            if expected.lower() not in head.lower():
                self.close("bad accept key")
                raise AhpTransportError("websocket accept key mismatch")
            self._upgraded = True
            self._wire.begin_open(self._pending_trace)
        assert self._codec is not None
        try:
            events = self._codec.feed(self._input_buffer)
            self._input_buffer = b""
            for event in events:
                if event.kind == "message":
                    try:
                        document = json.loads(event.payload)
                    except ValueError:
                        continue  # malformed inbound doc: bounded drop
                    self._wire.handle(document, self._pending_trace)
                elif event.kind == "ping":
                    self._stream.write(self._codec.encode_pong(event.payload))
                elif event.kind == "close":
                    self._stream.write(self._codec.encode_close(event.close_code, ""))
                    self.close("host closed")
                    return self._wire.open_result is not None
        except AhpWsError as failure:
            try:
                self._stream.write(
                    self._codec.encode_close(failure.close_code, "")
                )
            except AhpTransportError:
                pass
            self.close(str(failure))
            raise
        if self._stream is not None and self._stream.at_eof():
            self.close("transport eof")
        return self._wire.open_result is not None

    def propose(
        self,
        channel: str,
        kind: str,
        payload: Mapping[str, Any],
        trace_id: str,
    ) -> bool:
        return self._wire.propose(channel, kind, payload, trace_id)

    def close(self, reason: str = "client closed") -> None:
        if self._closed:
            return
        if self._stream is not None:
            try:
                result = self._wire.open_result
                if result is not None and result.accepted:
                    self._wire.send_goodbye(reason)
            except AhpTransportError:
                pass
            self._stream.close()
        self._closed = True
        self._core.stop()


# ---------------------------------------------------------------------------
# Local client row: same-user IPC/message-port, no TLS and no network
# ---------------------------------------------------------------------------


class AhpIpcClientTransport:
    """Same-user IPC/message-port client: no TLS and no network."""

    def __init__(
        self,
        core: AhpClientCore,
        endpoint: str,
        connector: AhpStreamConnector,
        grants: tuple[CapabilityGrant, ...],
        limits: AhpTransportLimits | None = None,
    ) -> None:
        self._limits = limits or AhpTransportLimits()
        if not endpoint:
            raise AhpTransportError("AHP IPC endpoint is required")
        if connector is None:
            raise AhpTransportError("AHP IPC client requires a connector")
        self._core = core
        self._endpoint = endpoint
        self._origin_label = f"same-user ipc {endpoint}"
        self._connector = connector
        self._stream: AhpByteStream | None = None
        self._framing: AhpIpcFraming | None = None
        self._closed = False
        host_identity = ClientIdentity(
            endpoint, "local", "ipc", self._origin_label
        )
        self._wire = AhpClientWire(core, host_identity, grants, self._send_json)

    @property
    def origin_label(self) -> str:
        return self._origin_label

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def wire(self) -> AhpClientWire:
        return self._wire

    def open_result(self) -> AhpClientOpenResult | None:
        return self._wire.open_result

    def _send_json(self, document: _Json) -> None:
        if self._stream is None or self._closed or self._framing is None:
            raise AhpTransportError("AHP IPC client is not connected")
        self._stream.write(self._framing.encode(_dumps(document)))

    def begin_open(self, trace_id: str) -> None:
        if self._stream is not None:
            raise AhpTransportError("AHP IPC client open already started")
        stream = self._connector.connect_local(self._endpoint)
        if stream is None:
            raise AhpTransportError("AHP IPC connector refused the connection")
        self._stream = stream
        self._framing = AhpIpcFraming(self._limits.max_message_bytes)
        self._wire.begin_open(trace_id)

    def poll(self) -> bool:
        if self._stream is None or self._closed:
            return self._wire.open_result is not None
        assert self._framing is not None
        while True:
            chunk = self._stream.read(4096)
            if not chunk:
                break
            try:
                messages = self._framing.feed(chunk)
                for payload in messages:
                    try:
                        document = json.loads(payload)
                    except ValueError:
                        continue
                    self._wire.handle(document, "ipc")
            except AhpTransportError:
                self.close("ipc framing failure")
                raise
        if self._stream is not None and self._stream.at_eof():
            self.close("transport eof")
        return self._wire.open_result is not None

    def propose(
        self,
        channel: str,
        kind: str,
        payload: Mapping[str, Any],
        trace_id: str,
    ) -> bool:
        return self._wire.propose(channel, kind, payload, trace_id)

    def close(self, reason: str = "client closed") -> None:
        if self._closed:
            return
        if self._stream is not None:
            try:
                result = self._wire.open_result
                if result is not None and result.accepted:
                    self._wire.send_goodbye(reason)
            except AhpTransportError:
                pass
            self._stream.close()
        self._closed = True
        self._core.stop()
