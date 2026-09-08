"""MCP wire transports over the projection core (AVUI-MCP-013, MCP rows of
AVUI-CTL-019/020). Python mirror of cpp/include/avui/mcp/transport.hpp.

Transport matrix (file 10, Table 11.9):

- local server (default): newline-delimited JSON-RPC over stdio of a spawned
  child process; same-user implicit authentication with the spawned binary
  path verified by the parent; no socket is ever opened;
- remote server: Streamable HTTP (POST for requests, GET for the
  server-initiated event stream) with authentication before negotiation and
  TLS mandatory; WebSocket only when the selected MCP profile justifies it —
  the justification is required at construction and advertised so the
  capability profile can record it;
- remote client: Streamable HTTP over TLS with credentials resolved through
  the injected secret provider (never config literals, never logged).

Every network/TLS/credential service is an injected :class:`Protocol`; this
module owns only the framing codecs, the bounded HTTP/1.1 request parser,
and the transport state machines that drive ``McpServerCore`` /
``McpClientCore``. Disconnects converge on the C1 cleanup path through
``McpServerCore.close_peer`` (AVUI-CTL-014/020). Wire behavior is pinned
byte-for-byte with AVUI/C++ by tests/mcp/transport_frames_v1.json.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from avui.errors import ProtocolError

from avui.control import ClientIdentity

from .server import McpServerCore

__all__ = [
    "ClientCredentialProvider",
    "HttpRequestHead",
    "McpConnectionView",
    "McpHttpServerConfig",
    "McpStdioServerTransport",
    "McpStreamableHttpClientTransport",
    "McpStreamableHttpServerTransport",
    "McpTransportError",
    "McpTransportLimits",
    "PeerCredentialVerifier",
    "TlsTerminator",
    "TransportByteStream",
    "TransportConnector",
    "TransportListener",
    "WebSocketCodec",
    "WebSocketError",
    "WsInboundEvent",
    "encode_http_response",
    "http_content_length",
    "parse_http_request_head",
    "verify_spawned_server_binary",
    "websocket_accept_key",
]


class McpTransportError(ProtocolError):
    """Transport-level failure (framing, bounds, TLS, authentication)."""


# ---------------------------------------------------------------------------
# Injected service seams
# ---------------------------------------------------------------------------


class TransportByteStream(Protocol):
    """One ordered byte stream: socket, TLS-wrapped socket, stdio pipe, fake.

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


class TransportListener(Protocol):
    def accept(self) -> TransportByteStream | None: ...

    def close(self) -> None: ...

    def listen_description(self) -> str: ...


class TlsTerminator(Protocol):
    """Injected TLS service (AVUI-CTL-020)."""

    def wrap_server(self, stream: TransportByteStream) -> TransportByteStream: ...

    def wrap_client(
        self, stream: TransportByteStream, server_name: str
    ) -> TransportByteStream: ...

    def identity_label(self) -> str: ...


class PeerCredentialVerifier(Protocol):
    """Maps request credentials to a neutral client identity, or ``None``.

    Authentication completes before any MCP message is routed — before
    negotiation (AVUI-CTL-020).
    """

    def verify(
        self, headers: Mapping[str, str], peer_description: str
    ) -> ClientIdentity | None: ...


class ClientCredentialProvider(Protocol):
    """Resolves the Authorization header from the secret store at send time."""

    def authorization_header(self) -> str: ...


class TransportConnector(Protocol):
    """Injected dial seam for the remote client row."""

    def connect(self, host: str, port: int) -> TransportByteStream: ...


# ---------------------------------------------------------------------------
# Bounds
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class McpTransportLimits:
    max_message_bytes: int = 256 * 1024
    max_header_bytes: int = 8 * 1024
    max_body_bytes: int = 256 * 1024
    max_frame_bytes: int = 256 * 1024
    max_connections: int = 8
    max_requests_per_window: int = 64
    request_window_ms: int = 1_000
    idle_timeout_ms: int = 60_000
    # Backpressure: a connection stops being read while its pending output
    # exceeds the high-water mark.
    max_pending_output_bytes: int = 512 * 1024

    def __post_init__(self) -> None:
        ceilings = (
            self.max_message_bytes,
            self.max_header_bytes,
            self.max_body_bytes,
            self.max_frame_bytes,
        )
        if any(value <= 0 for value in ceilings):
            raise McpTransportError("MCP transport byte ceilings must be positive")
        if self.max_frame_bytes > self.max_message_bytes:
            raise McpTransportError(
                "MCP frame ceiling exceeds the message ceiling"
            )
        if self.max_connections <= 0:
            raise McpTransportError("MCP transport connection bound must be positive")
        if self.max_requests_per_window <= 0 or self.request_window_ms <= 0:
            raise McpTransportError("MCP transport rate window must be positive")
        if self.idle_timeout_ms <= 0:
            raise McpTransportError("MCP transport idle timeout must be positive")


# ---------------------------------------------------------------------------
# WebSocket framing codec (RFC 6455 server/client subset)
# ---------------------------------------------------------------------------


class WebSocketError(McpTransportError):
    """Protocol violation carrying the close code the peer must receive."""

    def __init__(self, close_code: int, message: str) -> None:
        super().__init__(message)
        self.close_code = close_code


@dataclass
class WsInboundEvent:
    kind: str  # "message" | "ping" | "pong" | "close"
    payload: bytes = b""
    close_code: int = 1000
    close_reason: str = ""


_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def websocket_accept_key(sec_websocket_key: str) -> str:
    """Sec-WebSocket-Accept for the upgrade handshake (RFC 6455 §1.3)."""
    digest = hashlib.sha1((sec_websocket_key + _WS_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


class WebSocketCodec:
    """Incremental frame decoder / message reassembler.

    The server role requires masked incoming frames and sends unmasked; the
    client role is the mirror. Control frames are RFC-bounded (125 bytes,
    never fragmented); fragmented messages reassemble under the message
    ceiling.
    """

    def __init__(
        self, role: str, max_frame_bytes: int, max_message_bytes: int
    ) -> None:
        if role not in {"server", "client"}:
            raise McpTransportError("websocket role must be 'server' or 'client'")
        if (
            max_frame_bytes <= 0
            or max_message_bytes <= 0
            or max_frame_bytes > max_message_bytes
        ):
            raise McpTransportError("invalid WebSocket codec bounds")
        self._role = role
        self._max_frame_bytes = max_frame_bytes
        self._max_message_bytes = max_message_bytes
        self._buffer = bytearray()
        self._fragmented = bytearray()
        self._fragmented_opcode = 0

    @property
    def message_in_progress(self) -> bool:
        return bool(self._fragmented)

    def feed(self, data: bytes) -> list[WsInboundEvent]:
        self._buffer += data
        if len(self._buffer) > self._max_frame_bytes + 14:
            raise WebSocketError(1009, "websocket frame exceeds the frame ceiling")
        events: list[WsInboundEvent] = []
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
                raise WebSocketError(1002, "websocket frame sets reserved bits")
            if masked != (self._role == "server"):
                raise WebSocketError(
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
                    raise WebSocketError(
                        1002, "websocket 64-bit length sets high bit"
                    )
                header += 8
            else:
                payload_length = length_tag
            if payload_length > self._max_frame_bytes:
                raise WebSocketError(
                    1009, "websocket frame exceeds the frame ceiling"
                )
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
                raise WebSocketError(1002, "websocket control frame is fragmented")
            if opcode == 0x0:
                if not self._fragmented_opcode:
                    raise WebSocketError(1002, "websocket continuation without start")
                if len(self._fragmented) + len(payload) > self._max_message_bytes:
                    raise WebSocketError(
                        1009, "websocket message exceeds the message ceiling"
                    )
                self._fragmented += payload
                if fin:
                    events.append(
                        WsInboundEvent("message", bytes(self._fragmented))
                    )
                    self._fragmented.clear()
                    self._fragmented_opcode = 0
            elif opcode in (0x1, 0x2):
                if self._fragmented_opcode:
                    raise WebSocketError(
                        1002, "websocket message interleaves frames"
                    )
                if len(payload) > self._max_message_bytes:
                    raise WebSocketError(
                        1009, "websocket message exceeds the message ceiling"
                    )
                if not fin:
                    self._fragmented = bytearray(payload)
                    self._fragmented_opcode = opcode
                else:
                    events.append(WsInboundEvent("message", payload))
            elif opcode == 0x8:
                if len(payload) == 1:
                    raise WebSocketError(
                        1002, "websocket close carries a lone byte"
                    )
                code = 1000
                reason = ""
                if len(payload) >= 2:
                    code = int.from_bytes(payload[:2], "big")
                    reason = payload[2:].decode("utf-8", "replace")
                events.append(
                    WsInboundEvent("close", b"", code, reason)
                )
            elif opcode == 0x9:
                events.append(WsInboundEvent("ping", payload))
            elif opcode == 0xA:
                events.append(WsInboundEvent("pong", payload))
            else:
                raise WebSocketError(1002, "websocket opcode is reserved")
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

    def encode_ping(self, payload: bytes = b"") -> bytes:
        return self._encode_frame(0x9, True, payload)

    def encode_pong(self, payload: bytes = b"") -> bytes:
        return self._encode_frame(0xA, True, payload)

    def encode_close(self, code: int, reason: str = "") -> bytes:
        return self._encode_frame(
            0x8, True, code.to_bytes(2, "big") + reason.encode("utf-8")[:123]
        )


# ---------------------------------------------------------------------------
# HTTP/1.1 request head parsing (Streamable HTTP, bounded)
# ---------------------------------------------------------------------------


@dataclass
class HttpRequestHead:
    method: str
    target: str
    headers: dict[str, str]  # names case-folded


_HTTP_TOKEN = frozenset(
    "!#$%&'*+-.^_`|~"
    + "abcdefghijklmnopqrstuvwxyz"
    + "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    + "0123456789"
)


def parse_http_request_head(head: str, max_header_bytes: int) -> HttpRequestHead:
    """Strict parse up to (excluding) the CRLFCRLF terminator."""
    if len(head.encode("utf-8")) > max_header_bytes:
        raise McpTransportError("headers-too-large")
    lines = head.split("\r\n")
    if not lines or not lines[0]:
        raise McpTransportError("malformed-request")
    parts = lines[0].split(" ")
    if len(parts) != 3 or parts[2] != "HTTP/1.1":
        raise McpTransportError("malformed-request")
    method, target, _ = parts
    if not method or not target or any(c not in _HTTP_TOKEN for c in method):
        raise McpTransportError("malformed-request")
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if not line:
            break
        name, separator, value = line.partition(":")
        if not separator or not name:
            raise McpTransportError("malformed-request")
        if any(c not in _HTTP_TOKEN for c in name):
            raise McpTransportError("malformed-request")
        folded = name.lower()
        if folded == "content-length" and folded in headers:
            raise McpTransportError("malformed-request")
        headers[folded] = value.strip(" \t")
    if "transfer-encoding" in headers:
        raise McpTransportError("unsupported-encoding")
    return HttpRequestHead(method, target, headers)


def http_content_length(head: HttpRequestHead) -> int:
    text = head.headers.get("content-length")
    if text is None or not text.isdigit():
        raise McpTransportError("malformed-request")
    return int(text)


def encode_http_response(
    status: int,
    reason: str,
    headers: tuple[tuple[str, str], ...] = (),
    body: bytes = b"",
) -> bytes:
    lines = [f"HTTP/1.1 {status} {reason}"]
    has_length = False
    for name, value in headers:
        lines.append(f"{name}: {value}")
        if name.lower() == "content-length":
            has_length = True
    if not has_length:
        lines.append(f"Content-Length: {len(body)}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("ascii") + body


# ---------------------------------------------------------------------------
# Local row: stdio server transport (default; no socket)
# ---------------------------------------------------------------------------


def verify_spawned_server_binary(binary: Path, allowed_prefix: Path) -> bool:
    """Verified same-user spawned binary path (Table 11.9, MCP local row).

    The resolved canonical path must live under the allowed prefix, be a
    regular file owned by the current effective user, and not be group- or
    world-writable. Returns ``False`` on any failure instead of partially
    trusting the path.
    """
    try:
        canonical_binary = binary.resolve(strict=True)
        canonical_prefix = allowed_prefix.resolve(strict=True)
    except OSError:
        return False
    if canonical_binary == canonical_prefix:
        return False
    if canonical_prefix not in canonical_binary.parents:
        return False
    if os.name != "posix":
        # No same-user ownership model to verify against on this platform;
        # the capability profile declares the deviation.
        return False
    try:
        info = canonical_binary.stat()
    except OSError:
        return False
    if not stat.S_ISREG(info.st_mode):
        return False
    if info.st_uid != os.geteuid():
        return False
    return not (info.st_mode & (stat.S_IWGRP | stat.S_IWOTH))


class McpStdioServerTransport:
    """Newline-delimited JSON-RPC over the child process's stdin/stdout."""

    def __init__(
        self,
        core: McpServerCore,
        identity: ClientIdentity,
        input_stream: TransportByteStream,
        output_stream: TransportByteStream,
        limits: McpTransportLimits | None = None,
    ) -> None:
        self._limits = limits or McpTransportLimits()
        self._core = core
        self._identity = ClientIdentity(
            identity.name, identity.version, "stdio", identity.origin
        )
        self._input = input_stream
        self._output = output_stream
        self._peer_id = f"stdio-{self._identity.name}"
        self._pending = b""
        self._opened = False
        self._closed = False

    @property
    def peer_id(self) -> str:
        return self._peer_id

    @property
    def closed(self) -> bool:
        return self._closed

    def origin_label(self) -> str:
        """Operator-visible origin: same-user stdio, identity, no socket."""
        return f"same-user stdio child {self._identity.name!r} (no socket)"

    def open(self) -> None:
        if self._closed:
            raise McpTransportError("stdio transport is closed")
        if not self._opened:
            self._core.open_peer(self._peer_id, self._identity)
            self._opened = True

    def poll(self) -> bool:
        """Service input, dispatch complete lines, drain completions.

        Returns ``False`` once the input reached EOF or the transport closed
        (pipe close → session teardown through the C1 seam).
        """
        if self._closed:
            return False
        while True:
            chunk = self._input.read(4096)
            if not chunk:
                break
            self._pending += chunk
            if (
                len(self._pending) > self._limits.max_message_bytes
                and b"\n" not in self._pending
            ):
                self.close("stdio message exceeds the message ceiling")
                return False
        while True:
            newline = self._pending.find(b"\n")
            if newline < 0:
                break
            line = self._pending[:newline].rstrip(b"\r")
            self._pending = self._pending[newline + 1 :]
            if len(line) > self._limits.max_message_bytes:
                self.close("stdio message exceeds the message ceiling")
                return False
            if line:
                self._dispatch_line(line)
        self._flush_ready()
        if self._input.at_eof():
            self.close("stdio eof")
            return False
        return True

    def close(self, reason: str = "stdio closed") -> None:
        if self._closed:
            return
        self._closed = True
        if self._opened:
            self._core.close_peer(self._peer_id, reason)
        self._input.close()
        self._output.close()

    def _dispatch_line(self, line: bytes) -> None:
        response = self._core.handle_message(self._peer_id, line)
        if response is not None:
            self._output.write(json.dumps(response).encode("utf-8") + b"\n")

    def _flush_ready(self) -> None:
        for peer, message in self._core.take_ready():
            if peer == self._peer_id:
                self._output.write(json.dumps(message).encode("utf-8") + b"\n")


# ---------------------------------------------------------------------------
# Remote row: Streamable HTTP server (+ justified WebSocket exception)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class McpHttpServerConfig:
    """Remote-row configuration.

    ``origin`` is the operator-visible endpoint label. WebSocket is the
    documented exception, never a parallel default (AVUI-MCP-013): enabling
    it requires the selected profile's justification, which is advertised
    for the capability profile record.
    """

    origin: str
    path: str = "/mcp"
    allow_websocket: bool = False
    websocket_profile_justification: str = ""

    def __post_init__(self) -> None:
        if not self.path.startswith("/"):
            raise McpTransportError("MCP HTTP path must be absolute")
        if not self.origin:
            raise McpTransportError("MCP HTTP origin label is required")
        if self.allow_websocket and not self.websocket_profile_justification:
            raise McpTransportError(
                "MCP WebSocket requires the selected profile's justification "
                "(AVUI-MCP-013)"
            )


@dataclass
class McpConnectionView:
    """One operator-visible connection row (never carries secrets)."""

    peer_id: str
    state: str  # "authenticating" | "connected" | "streaming"
    transport: str  # "streamable-http" | "websocket"
    origin: str
    identity_name: str = ""
    requests_in_window: int = 0

    def to_json(self) -> dict[str, object]:
        return {
            "peer_id": self.peer_id,
            "state": self.state,
            "transport": self.transport,
            "origin": self.origin,
            "identity": self.identity_name,
            "requests_in_window": self.requests_in_window,
        }


@dataclass
class _Connection:
    peer_id: str
    stream: TransportByteStream
    identity: ClientIdentity | None = None
    transport: str = "streamable-http"
    input_buffer: bytes = b""
    output_buffer: bytes = b""
    websocket: bool = False
    sse: bool = False
    closing: bool = False
    last_activity_ms: int = 0
    window_start_ms: int = 0
    requests_in_window: int = 0
    codec: WebSocketCodec | None = None


class McpStreamableHttpServerTransport:
    """Streamable HTTP server transport.

    Construction requires both the TLS terminator and the credential
    verifier — a remote row without either is not constructible
    (AVUI-CTL-020). Accepted plaintext streams are closed unread.
    """

    def __init__(
        self,
        core: McpServerCore,
        listener: TransportListener,
        tls: TlsTerminator,
        authenticator: PeerCredentialVerifier,
        config: McpHttpServerConfig,
        limits: McpTransportLimits | None = None,
    ) -> None:
        if tls is None:
            raise McpTransportError("MCP remote rows require TLS (AVUI-CTL-020)")
        if authenticator is None:
            raise McpTransportError(
                "MCP remote rows require credential verification (AVUI-CTL-020)"
            )
        self._core = core
        self._listener = listener
        self._tls = tls
        self._authenticator = authenticator
        self._config = config
        self._limits = limits or McpTransportLimits()
        self._connections: list[_Connection] = []
        self._next_connection = 0
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def advertised_transports(self) -> tuple[str, ...]:
        """The transport record for the capability profile."""
        transports = ["streamable-http"]
        if self._config.allow_websocket:
            transports.append(
                "websocket (profile-justified: "
                + self._config.websocket_profile_justification
                + ")"
            )
        return tuple(transports)

    def connection_count(self) -> int:
        return len(self._connections)

    def connections(self) -> list[McpConnectionView]:
        views = []
        for connection in self._connections:
            state = "connected" if connection.identity else "authenticating"
            if connection.sse or connection.websocket:
                state = "streaming"
            views.append(
                McpConnectionView(
                    peer_id=connection.peer_id,
                    state=state,
                    transport=connection.transport,
                    origin=(
                        self._config.origin
                        + " "
                        + connection.stream.peer_description()
                    ),
                    identity_name=(
                        connection.identity.name if connection.identity else ""
                    ),
                    requests_in_window=connection.requests_in_window,
                )
            )
        return views

    def poll(self, now_ms: int) -> None:
        if self._closed:
            return
        self._accept_pending(now_ms)
        self._flush_ready()
        index = 0
        while index < len(self._connections):
            connection = self._connections[index]
            drop = False
            reason = "connection closed"
            try:
                if len(connection.output_buffer) <= (
                    self._limits.max_pending_output_bytes
                ):
                    while len(connection.input_buffer) <= (
                        self._limits.max_message_bytes
                    ):
                        chunk = connection.stream.read(4096)
                        if not chunk:
                            break
                        connection.last_activity_ms = now_ms
                        connection.input_buffer += chunk
                if len(connection.input_buffer) > self._limits.max_message_bytes:
                    reason = "message exceeds the message ceiling"
                    drop = True
                else:
                    if connection.websocket:
                        self._service_websocket(connection, now_ms)
                    else:
                        self._service_http(connection, now_ms)
                    self._flush_output(connection)
            except WebSocketError as failure:
                try:
                    if connection.codec is not None:
                        connection.output_buffer += connection.codec.encode_close(
                            failure.close_code, str(failure)
                        )
                    self._flush_output(connection)
                except McpTransportError:
                    pass
                reason = str(failure)
                drop = True
            except McpTransportError as failure:
                try:
                    connection.output_buffer += encode_http_response(
                        400, "Bad Request", (), str(failure).encode("utf-8")
                    )
                    self._flush_output(connection)
                except McpTransportError:
                    pass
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
                self._drop_connection(index, reason)
            else:
                index += 1

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        while self._connections:
            self._drop_connection(len(self._connections) - 1, "transport closed")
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
                _Connection(
                    peer_id=f"http-{self._next_connection}",
                    stream=secured,
                    last_activity_ms=now_ms,
                    window_start_ms=now_ms,
                )
            )

    def _check_rate(self, connection: _Connection, now_ms: int) -> bool:
        if now_ms - connection.window_start_ms >= self._limits.request_window_ms:
            connection.window_start_ms = now_ms
            connection.requests_in_window = 0
        connection.requests_in_window += 1
        return (
            connection.requests_in_window <= self._limits.max_requests_per_window
        )

    def _flush_output(self, connection: _Connection) -> None:
        if connection.output_buffer:
            connection.stream.write(connection.output_buffer)
            connection.output_buffer = b""

    def _drop_connection(self, index: int, reason: str) -> None:
        connection = self._connections.pop(index)
        if connection.identity is not None:
            self._core.close_peer(connection.peer_id, reason)
        connection.stream.close()

    def _service_http(self, connection: _Connection, now_ms: int) -> None:
        # Drain every complete pipelined request in the buffer.
        while not connection.closing and not connection.websocket:
            head_end = connection.input_buffer.find(b"\r\n\r\n")
            if head_end < 0:
                if len(connection.input_buffer) > self._limits.max_header_bytes:
                    raise McpTransportError("headers-too-large")
                return
            head = parse_http_request_head(
                connection.input_buffer[: head_end + 2].decode(
                    "utf-8", "strict"
                ),
                self._limits.max_header_bytes,
            )
            body_length = 0
            if head.method == "POST":
                body_length = http_content_length(head)
                if body_length > self._limits.max_body_bytes:
                    raise McpTransportError("body-too-large")
            total = head_end + 4 + body_length
            if len(connection.input_buffer) < total:
                return  # partial body: wait for more bytes
            body = connection.input_buffer[head_end + 4 : total]
            connection.input_buffer = connection.input_buffer[total:]

            # Authentication before negotiation (AVUI-CTL-020).
            if connection.identity is None:
                identity = self._authenticator.verify(
                    head.headers, connection.stream.peer_description()
                )
                if identity is None:
                    connection.output_buffer += encode_http_response(
                        401,
                        "Unauthorized",
                        (("WWW-Authenticate", "Bearer"),),
                    )
                    connection.closing = True
                    return
                connection.identity = ClientIdentity(
                    identity.name,
                    identity.version,
                    connection.transport,
                    self._config.origin
                    + " "
                    + connection.stream.peer_description(),
                )
                self._core.open_peer(connection.peer_id, connection.identity)
            self._handle_request(connection, head, body, now_ms)

    def _handle_request(
        self, connection: _Connection, head: HttpRequestHead, body: bytes,
        now_ms: int,
    ) -> None:
        if not self._check_rate(connection, now_ms):
            connection.output_buffer += encode_http_response(
                429, "Too Many Requests"
            )
            connection.closing = True
            return
        if head.target != self._config.path:
            connection.output_buffer += encode_http_response(404, "Not Found")
            connection.closing = True
            return
        if head.method == "POST":
            content_type = head.headers.get("content-type", "")
            if not content_type.startswith("application/json"):
                connection.output_buffer += encode_http_response(
                    415, "Unsupported Media Type"
                )
                connection.closing = True
                return
            self._route_message(connection, body)
            return
        if head.method == "GET":
            if "upgrade" in head.headers:
                self._handle_upgrade(connection, head)
            else:
                connection.output_buffer += encode_http_response(
                    200,
                    "OK",
                    (
                        ("Content-Type", "text/event-stream"),
                        ("Cache-Control", "no-cache"),
                    ),
                )
                connection.sse = True
            return
        connection.output_buffer += encode_http_response(
            405, "Method Not Allowed", (("Allow", "GET, POST"),)
        )
        connection.closing = True

    def _handle_upgrade(
        self, connection: _Connection, head: HttpRequestHead
    ) -> None:
        if not self._config.allow_websocket:
            connection.output_buffer += encode_http_response(404, "Not Found")
            connection.closing = True
            return
        key = head.headers.get("sec-websocket-key")
        upgrade = head.headers.get("upgrade", "").lower()
        if key is None or upgrade != "websocket":
            connection.output_buffer += encode_http_response(400, "Bad Request")
            connection.closing = True
            return
        connection.output_buffer += encode_http_response(
            101,
            "Switching Protocols",
            (
                ("Upgrade", "websocket"),
                ("Connection", "Upgrade"),
                ("Sec-WebSocket-Accept", websocket_accept_key(key)),
            ),
        )
        connection.websocket = True
        connection.transport = "websocket"
        connection.codec = WebSocketCodec(
            "server",
            self._limits.max_frame_bytes,
            self._limits.max_message_bytes,
        )

    def _service_websocket(self, connection: _Connection, now_ms: int) -> None:
        assert connection.codec is not None
        events = connection.codec.feed(connection.input_buffer)
        connection.input_buffer = b""
        for event in events:
            if event.kind == "message":
                if not self._check_rate(connection, now_ms):
                    connection.output_buffer += connection.codec.encode_close(
                        1008, "rate limit exceeded"
                    )
                    connection.closing = True
                    return
                self._route_message(connection, event.payload)
            elif event.kind == "ping":
                connection.output_buffer += connection.codec.encode_pong(
                    event.payload
                )
            elif event.kind == "close":
                connection.output_buffer += connection.codec.encode_close(
                    event.close_code
                )
                connection.closing = True
                return

    def _route_message(self, connection: _Connection, payload: bytes) -> None:
        response = self._core.handle_message(connection.peer_id, payload)
        if connection.websocket:
            assert connection.codec is not None
            if response is not None:
                connection.output_buffer += connection.codec.encode_text(
                    json.dumps(response)
                )
            return
        if response is not None:
            connection.output_buffer += encode_http_response(
                200,
                "OK",
                (("Content-Type", "application/json"),),
                json.dumps(response).encode("utf-8"),
            )
        else:
            connection.output_buffer += encode_http_response(202, "Accepted")

    def _flush_ready(self) -> None:
        for peer, message in self._core.take_ready():
            for connection in self._connections:
                if connection.peer_id != peer:
                    continue
                encoded = json.dumps(message)
                if connection.websocket and connection.codec is not None:
                    connection.output_buffer += connection.codec.encode_text(
                        encoded
                    )
                elif connection.sse:
                    connection.output_buffer += (
                        f"data: {encoded}\n\n".encode("utf-8")
                    )


# ---------------------------------------------------------------------------
# Remote row: Streamable HTTP client transport
# ---------------------------------------------------------------------------


class McpStreamableHttpClientTransport:
    """Streamable HTTP client for ``McpClientCore``'s transport callable.

    The endpoint must be ``https://`` — a remote MCP client relationship
    never crosses a network boundary without TLS (Table 11.9). Each call
    performs one POST with one JSON-RPC message and returns the parsed JSON
    response; failures raise :class:`McpTransportError`, which the core
    surfaces through the provider lifecycle (AVUI-MCP-010).
    """

    def __init__(
        self,
        endpoint_url: str,
        connector: TransportConnector,
        credentials: ClientCredentialProvider,
        limits: McpTransportLimits | None = None,
    ) -> None:
        self._limits = limits or McpTransportLimits()
        if connector is None or credentials is None:
            raise McpTransportError(
                "MCP client transport requires a connector and credentials"
            )
        if not endpoint_url.startswith("https://"):
            raise McpTransportError(
                "MCP client endpoints require https:// (TLS is mandatory)"
            )
        authority_and_path = endpoint_url[len("https://") :]
        slash = authority_and_path.find("/")
        authority = (
            authority_and_path[:slash] if slash >= 0 else authority_and_path
        )
        self._path = authority_and_path[slash:] if slash >= 0 else "/mcp"
        if ":" in authority:
            self._host, _, port_text = authority.rpartition(":")
            try:
                self._port = int(port_text)
            except ValueError:
                raise McpTransportError("invalid MCP endpoint port") from None
            if not 0 < self._port <= 65535:
                raise McpTransportError("invalid MCP endpoint port")
        else:
            self._host = authority
            self._port = 443
        if not self._host:
            raise McpTransportError("MCP endpoint host is empty")
        self._origin_label = f"https://{authority}{self._path}"
        self._connector = connector
        self._credentials = credentials

    @property
    def origin_label(self) -> str:
        """Server origin for provenance labels (never secrets)."""
        return self._origin_label

    @property
    def path(self) -> str:
        return self._path

    def __call__(self, request: Mapping[str, Any]) -> dict[str, Any]:
        body = json.dumps(dict(request)).encode("utf-8")
        if len(body) > self._limits.max_body_bytes:
            raise McpTransportError("request body exceeds the body ceiling")
        stream = self._connector.connect(self._host, self._port)
        if not stream.tls_secured():
            stream.close()
            raise McpTransportError(
                "MCP client connector returned a plaintext stream "
                "(TLS is mandatory)"
            )
        try:
            wire = (
                f"POST {self._path} HTTP/1.1\r\n"
                f"Host: {self._host}\r\n"
                "Content-Type: application/json\r\n"
                "Accept: application/json\r\n"
                f"Content-Length: {len(body)}\r\n"
                # Resolved from the secret store at send time; never stored
                # on the transport or logged.
                f"Authorization: {self._credentials.authorization_header()}\r\n"
                "\r\n"
            ).encode("ascii") + body
            stream.write(wire)

            response = b""
            head_end = -1
            content_length = 0
            status = 0
            empty_reads = 0
            while True:
                if head_end < 0:
                    head_end = response.find(b"\r\n\r\n")
                    if head_end >= 0:
                        head_text = response[: head_end + 2].decode(
                            "utf-8", "strict"
                        )
                        status_line, _, header_lines = head_text.partition(
                            "\r\n"
                        )
                        parts = status_line.split(" ")
                        if len(parts) < 2 or not parts[1].isdigit():
                            raise McpTransportError("malformed response head")
                        status = int(parts[1])
                        if status in (401, 403):
                            raise McpTransportError("authentication failed")
                        if status // 100 != 2:
                            raise McpTransportError(
                                f"remote endpoint returned HTTP {status}"
                            )
                        if status == 202:
                            return {}
                        headers: dict[str, str] = {}
                        for line in header_lines.split("\r\n"):
                            name, separator, value = line.partition(":")
                            if separator and name:
                                headers[name.lower()] = value.strip()
                        length_text = headers.get("content-length")
                        if length_text is None or not length_text.isdigit():
                            raise McpTransportError("malformed-request")
                        content_length = int(length_text)
                        if content_length > self._limits.max_body_bytes:
                            raise McpTransportError(
                                "response body exceeds the body ceiling"
                            )
                if head_end >= 0 and len(response) >= head_end + 4 + (
                    content_length
                ):
                    break
                chunk = stream.read(4096)
                if not chunk:
                    if stream.at_eof():
                        break
                    empty_reads += 1
                    if empty_reads > 4096:
                        raise McpTransportError("response timed out")
                    continue
                response += chunk
                if len(response) > self._limits.max_header_bytes + (
                    self._limits.max_body_bytes
                ):
                    raise McpTransportError("response exceeds the size ceiling")
            if head_end < 0 or len(response) < head_end + 4 + content_length:
                raise McpTransportError(
                    "response ended before the body completed"
                )
            payload = response[head_end + 4 : head_end + 4 + content_length]
            try:
                decoded = json.loads(payload)
            except json.JSONDecodeError:
                raise McpTransportError(
                    "response body is not valid JSON"
                ) from None
            if not isinstance(decoded, dict):
                raise McpTransportError("response body is not a JSON object")
            return decoded
        finally:
            stream.close()
