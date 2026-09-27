"""Transport scenography for AC-13: stdio pairs and a loopback-only HTTP row.

The stdio probes run over in-memory byte streams (no socket at all, which is
itself the assertion for the local row). The Streamable HTTP row runs real
HTTP/1.1 bytes over a loopback-only TCP listener bound to ``127.0.0.1`` on
an ephemeral port; TLS is the injected termination seam both adapters
require, so conformance proves the mandatory-TLS *policy* (plaintext closed
unread, ``https://``-only client endpoints) rather than one TLS library.
No listener other than the explicit loopback one is ever created
(AVUI-CTL-020).
"""

from __future__ import annotations

import json
import select
import socket
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from avui.control import ClientIdentity
from avui.mcp import (
    McpHttpServerConfig,
    McpServerCore,
    McpStdioServerTransport,
    McpStreamableHttpServerTransport,
)
from avui.mcp.transport import (
    PeerCredentialVerifier,
)

STDIO_IDENTITY = ClientIdentity("orchestrator", "1.0", "stdio", "same-user")
_LOOPBACK_READ_TIMEOUT_S = 2.0


# ---------------------------------------------------------------------------
# stdio: in-memory byte streams, no socket
# ---------------------------------------------------------------------------


class MemoryStream:
    """A TransportByteStream over an in-memory buffer."""

    def __init__(self, *, tls: bool = False, description: str = "memory") -> None:
        self.inbound = bytearray()
        self.outbound = bytearray()
        self.closed = False
        self.eof = False
        self.tls = tls
        self.description = description

    def read(self, size: int) -> bytes:
        if not self.inbound:
            return b""
        chunk = bytes(self.inbound[:size])
        del self.inbound[:size]
        return chunk

    def write(self, data: bytes) -> None:
        if self.closed:
            return
        self.outbound += data

    def close(self) -> None:
        self.closed = True
        self.eof = True

    def at_eof(self) -> bool:
        return self.eof

    def tls_secured(self) -> bool:
        return self.tls

    def peer_description(self) -> str:
        return self.description


@dataclass
class StdioTranscript:
    responses: list[dict[str, Any]] = field(default_factory=list)
    close_reason: str = ""
    closed: bool = False


def probe_stdio(
    harness: Any, *, oversized: bool = False
) -> StdioTranscript:
    """Drive the stdio transport: initialize, discover, then EOF/oversize."""

    core: McpServerCore = harness.core()
    downstream = MemoryStream(description="agent stdin")
    upstream = MemoryStream(description="agent stdout")
    transport = McpStdioServerTransport(core, STDIO_IDENTITY, downstream, upstream)
    transport.open()
    transcript = StdioTranscript()

    if oversized:
        downstream.inbound += b"a" * 300_000 + b"\n"
        transport.poll()
        transcript.closed = transport.closed
        transcript.close_reason = _last_disconnect_status(harness)
        transport.close("scenario end")
        return transcript

    for identifier, method in ((1, "initialize"), (2, "server/discover")):
        message = {
            "jsonrpc": "2.0",
            "id": identifier,
            "method": method,
            "params": (
                {
                    "protocolVersion": "2026-07-28",
                    "capabilities": {},
                    "clientInfo": {"name": "ac13-stdio", "version": "1"},
                }
                if method == "initialize"
                else {}
            ),
        }
        downstream.inbound += json.dumps(message).encode("utf-8") + b"\n"
        transport.poll()
    for line in bytes(upstream.outbound).splitlines():
        if line:
            transcript.responses.append(json.loads(line))
    downstream.eof = True
    transport.poll()
    transcript.closed = transport.closed
    transcript.close_reason = _last_disconnect_status(harness)
    if not transport.closed:
        transport.close("scenario end")
    return transcript


def _last_disconnect_status(harness: Any) -> str:
    for record in reversed(list(harness.audit.records)):
        if record.event == "session.disconnected":
            return record.status
    return ""


# ---------------------------------------------------------------------------
# Streamable HTTP: loopback-only listener and seams
# ---------------------------------------------------------------------------


class SocketStream:
    """A TransportByteStream over an accepted (or connected) TCP socket."""

    def __init__(self, sock: socket.socket, description: str) -> None:
        self._socket = sock
        self._socket.setblocking(False)
        self.closed = False
        self.eof = False
        self.tls = False
        self.description = description

    def read(self, size: int) -> bytes:
        if self.closed:
            return b""
        try:
            chunk = self._socket.recv(size)
        except (BlockingIOError, InterruptedError):
            return b""
        except OSError:
            self.eof = True
            return b""
        if not chunk:
            self.eof = True
        return chunk

    def write(self, data: bytes) -> None:
        if self.closed or not data:
            return
        try:
            self._socket.sendall(data)
        except OSError:
            self.closed = True

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.eof = True
        try:
            self._socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._socket.close()

    def at_eof(self) -> bool:
        return self.eof

    def tls_secured(self) -> bool:
        return self.tls

    def peer_description(self) -> str:
        return self.description


class LoopbackListener:
    """A real TCP listener bound to 127.0.0.1 on an ephemeral port."""

    def __init__(self) -> None:
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._socket.bind(("127.0.0.1", 0))
        self._socket.listen(16)
        self._socket.setblocking(False)
        self.host, self.port = self._socket.getsockname()
        self.closed = False

    def accept(self) -> SocketStream | None:
        try:
            sock, peer = self._socket.accept()
        except (BlockingIOError, InterruptedError):
            return None
        return SocketStream(sock, f"tcp://{peer[0]}:{peer[1]}")

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._socket.close()

    def listen_description(self) -> str:
        return f"tcp://{self.host}:{self.port}"


class LoopbackTls:
    """TLS termination seam: marks accepted loopback streams as secured.

    The wire stays plaintext on loopback; the adapter's contract is that it
    refuses any stream the terminator did not secure, which the plaintext
    probe exercises through :class:`RefusingTls`.
    """

    def wrap_server(self, stream: SocketStream) -> SocketStream:
        stream.tls = True
        return stream

    def wrap_client(self, stream: SocketStream, server_name: str) -> SocketStream:
        del server_name
        stream.tls = True
        return stream

    def identity_label(self) -> str:
        return "loopback-test-terminator"


class RefusingTls:
    """A terminator that never secures: plaintext must be closed unread."""

    def wrap_server(self, stream: SocketStream) -> SocketStream:
        stream.tls = False
        return stream

    def wrap_client(self, stream: SocketStream, server_name: str) -> SocketStream:
        del server_name
        stream.tls = False
        return stream

    def identity_label(self) -> str:
        return "refusing-test-terminator"


class TokenAuthenticator(PeerCredentialVerifier):
    """Bearer-token verification before negotiation (AVUI-CTL-020)."""

    def __init__(self, token: str) -> None:
        self.token = token
        self.client = _ClientCredentials(token)

    def verify(
        self, headers: Mapping[str, str], peer_description: str
    ) -> ClientIdentity | None:
        del peer_description
        if headers.get("authorization") != f"Bearer {self.token}":
            return None
        return ClientIdentity("orchestrator", "1.0", "https", "verified")


class _ClientCredentials:
    def __init__(self, token: str) -> None:
        self._token = token

    def authorization_header(self) -> str:
        return f"Bearer {self._token}"


def _post(
    path: str,
    body: bytes,
    *,
    token: str | None,
    content_type: str = "application/json",
    method: str = "POST",
) -> bytes:
    headers = [f"{method} {path} HTTP/1.1", "Host: ac13.test"]
    if token is not None:
        headers.append(f"Authorization: Bearer {token}")
    headers.append(f"Content-Type: {content_type}")
    headers.append(f"Content-Length: {len(body)}")
    return ("\r\n".join(headers) + "\r\n\r\n").encode("ascii") + body


def _read_response(sock: socket.socket) -> tuple[int, bytes]:
    """Read one complete HTTP response; returns (status, body)."""

    deadline = time.monotonic() + _LOOPBACK_READ_TIMEOUT_S
    buffer = b""
    while time.monotonic() < deadline:
        chunks, _, _ = select.select([sock], [], [], 0.05)
        if chunks:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buffer += chunk
            head_end = buffer.find(b"\r\n\r\n")
            if head_end >= 0:
                head = buffer[:head_end].decode("ascii", "replace")
                length = 0
                for line in head.split("\r\n")[1:]:
                    name, separator, value = line.partition(":")
                    if separator and name.strip().lower() == "content-length":
                        length = int(value.strip())
                if len(buffer) >= head_end + 4 + length:
                    status_line = head.split("\r\n")[0]
                    status = int(status_line.split(" ")[1])
                    return status, buffer[head_end + 4 : head_end + 4 + length]
    if not buffer:
        return 0, b""
    head_end = buffer.find(b"\r\n\r\n")
    status_line = buffer[:head_end].decode("ascii", "replace").split("\r\n")[0]
    return int(status_line.split(" ")[1]), b""


def _read_all_statuses(sock: socket.socket) -> list[int]:
    """Read every complete HTTP response currently pending on the socket."""

    deadline = time.monotonic() + _LOOPBACK_READ_TIMEOUT_S
    buffer = b""
    statuses: list[int] = []
    quiet_rounds = 0
    while time.monotonic() < deadline and quiet_rounds < 5:
        readable, _, _ = select.select([sock], [], [], 0.05)
        if not readable:
            quiet_rounds += 1
            continue
        quiet_rounds = 0
        chunk = sock.recv(65536)
        if not chunk:
            break
        buffer += chunk
        while True:
            head_end = buffer.find(b"\r\n\r\n")
            if head_end < 0:
                break
            head = buffer[:head_end].decode("ascii", "replace")
            length = 0
            for line in head.split("\r\n")[1:]:
                label, separator, value = line.partition(":")
                if separator and label.strip().lower() == "content-length":
                    length = int(value.strip())
            if len(buffer) < head_end + 4 + length:
                break
            statuses.append(int(head.split("\r\n")[0].split(" ")[1]))
            buffer = buffer[head_end + 4 + length :]
    return statuses


class HttpExchange:
    """Deterministic sequence of probes against one server transport."""

    def __init__(self, harness: Any, transport: McpStreamableHttpServerTransport,
                 listener: LoopbackListener, tls: Any, auth: TokenAuthenticator,
                 virtual_ms: list[int]) -> None:
        self.harness = harness
        self.transport = transport
        self.listener = listener
        self.tls = tls
        self.auth = auth
        self.virtual_ms = virtual_ms
        self._results: dict[str, tuple[int, bytes]] = {}
        self._pipelined: dict[str, list[tuple[int, bytes]]] = {}
        self._live_during: dict[str, list[str | None]] = {}
        self.plaintext_outcome = ("", False)
        self.live_session_states: list[str | None] = []
        self.flood_statuses: list[int] = []

    def session_states_during(self, name: str) -> list[str | None]:
        return self._live_during.get(name, [])

    def _tick(self) -> int:
        if not self.virtual_ms:
            self.virtual_ms.append(1_000)
        value = self.virtual_ms[-1]
        self.virtual_ms.append(value + 100)
        return value

    def _connect(self) -> socket.socket:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.connect((self.listener.host, self.listener.port))
        return sock

    def probe(self, name: str, wire: bytes) -> tuple[int, bytes]:
        sock = self._connect()
        try:
            sock.sendall(wire)
            self.transport.poll(self._tick())
            status, body = _read_response(sock)
        finally:
            sock.close()
        self.transport.poll(self._tick())
        self._results[name] = (status, body)
        return status, body

    def probe_pipeline(self, name: str, wires: list[bytes]) -> list[tuple[int, bytes]]:
        """Send several pipelined requests on one connection.

        The stateless 2026-07-28 model still yields one internal session per
        *connection*, so a follow-up request rides the same TCP stream.
        """

        sock = self._connect()
        outcomes: list[tuple[int, bytes]] = []
        try:
            for wire in wires:
                sock.sendall(wire)
            self.transport.poll(self._tick())
            remaining = len(wires)
            buffer = b""
            deadline = time.monotonic() + _LOOPBACK_READ_TIMEOUT_S
            while remaining and time.monotonic() < deadline:
                readable, _, _ = select.select([sock], [], [], 0.05)
                if not readable:
                    continue
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buffer += chunk
                while remaining:
                    head_end = buffer.find(b"\r\n\r\n")
                    if head_end < 0:
                        break
                    head = buffer[:head_end].decode("ascii", "replace")
                    length = 0
                    for line in head.split("\r\n")[1:]:
                        label, separator, value = line.partition(":")
                        if separator and label.strip().lower() == "content-length":
                            length = int(value.strip())
                    if len(buffer) < head_end + 4 + length:
                        break
                    status = int(head.split("\r\n")[0].split(" ")[1])
                    body = buffer[head_end + 4 : head_end + 4 + length]
                    outcomes.append((status, body))
                    buffer = buffer[head_end + 4 + length :]
                    remaining -= 1
        finally:
            sock.close()
        self._live_during[name] = [
            (
                self.harness.sessions.find(identifier).state.value
                if self.harness.sessions.find(identifier) is not None
                else None
            )
            for identifier in self.harness.sessions.identifiers
        ]
        self.transport.poll(self._tick())
        self._pipelined[name] = outcomes
        return outcomes

    def status_for(self, name: str) -> int:
        return self._results[name][0]

    def json_response(self, name: str, index: int = 0) -> Any:
        if name in self._pipelined:
            return json.loads(self._pipelined[name][index][1])
        return json.loads(self._results[name][1])


def run_http_exchange(
    harness: Any,
    tls: Any,
    auth: TokenAuthenticator,
    *,
    plaintext: bool = False,
    flood: bool = False,
) -> HttpExchange:
    """Run the fixed HTTP probe sequence over one fresh loopback listener.

    Each exchange owns its listener so closing the transport at the end
    (which closes the listener) never poisons later exchanges.
    """

    listener = LoopbackListener()
    if plaintext:
        tls = RefusingTls()
    config = McpHttpServerConfig(origin="https://ac13.test")
    transport = McpStreamableHttpServerTransport(
        harness.core(), listener, tls, auth, config
    )
    exchange = HttpExchange(harness, transport, listener, tls, auth, [])
    initialize = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2026-07-28",
                "capabilities": {},
                "clientInfo": {"name": "ac13-http", "version": "1"},
            },
        }
    ).encode("utf-8")
    discover = json.dumps(
        {"jsonrpc": "2.0", "id": 2, "method": "server/discover", "params": {}}
    ).encode("utf-8")

    if plaintext:
        sock = exchange._connect()
        try:
            sock.sendall(_post("/mcp", initialize, token=auth.token))
            exchange.transport.poll(exchange._tick())
            deadline = time.monotonic() + _LOOPBACK_READ_TIMEOUT_S
            received = b""
            while time.monotonic() < deadline:
                chunks, _, _ = select.select([sock], [], [], 0.05)
                if chunks:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    received += chunk
        finally:
            sock.close()
        exchange.transport.poll(exchange._tick())
        exchange.plaintext_outcome = (received.decode("utf-8", "replace"), True)
        transport.close()
        return exchange

    exchange.probe("noauth", _post("/mcp", initialize, token=None))
    exchange.probe("badpath", _post("/wrong", initialize, token=auth.token))
    exchange.probe("badmethod", _post("/mcp", b"", token=auth.token, method="DELETE"))
    exchange.probe(
        "badtype",
        _post("/mcp", initialize, token=auth.token, content_type="text/plain"),
    )
    exchange.probe("initialize", _post("/mcp", initialize, token=auth.token))
    exchange.probe_pipeline(
        "discover",
        [
            _post("/mcp", initialize, token=auth.token),
            _post("/mcp", discover, token=auth.token),
        ],
    )

    if flood:
        sock = exchange._connect()
        try:
            for index in range(70):
                sock.sendall(
                    _post(
                        "/mcp",
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "id": index,
                                "method": "ping",
                                "params": {},
                            }
                        ).encode("utf-8"),
                        token=auth.token,
                    )
                )
            exchange.transport.poll(exchange._tick())
            statuses = _read_all_statuses(sock)
        finally:
            sock.close()
        exchange.transport.poll(exchange._tick())
        exchange._results["flood"] = (statuses[-1] if statuses else 0, b"")
        exchange.flood_statuses = statuses

    exchange.live_session_states = [
        (
            harness.sessions.find(identifier).state.value
            if harness.sessions.find(identifier) is not None
            else None
        )
        for identifier in harness.sessions.identifiers
    ]
    transport.close()
    return exchange


__all__ = [
    "STDIO_IDENTITY",
    "HttpExchange",
    "LoopbackListener",
    "LoopbackTls",
    "MemoryStream",
    "RefusingTls",
    "StdioTranscript",
    "TokenAuthenticator",
    "probe_stdio",
    "run_http_exchange",
]
