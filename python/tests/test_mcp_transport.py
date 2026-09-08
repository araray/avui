"""MCP wire transport tests (AVUI-MCP-013, AVUI-CTL-019/020): the shared
corpus of tests/mcp/transport_frames_v1.json consumed byte-for-byte with
AVUI/C++, the stdio local row (verified spawned binary, NDJSON framing,
EOF teardown through the C1 seam), the Streamable HTTP remote row (TLS and
authentication before negotiation, rate/connection bounds, the justified
WebSocket exception, SSE), and the remote client row including a full
loopback through the server transport.
"""

from __future__ import annotations

import json
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from avui.control import ClientIdentity
from avui.mcp import (
    MCP_BASELINE,
    McpServerAdapter,
    McpServerCore,
    McpServerExposure,
)
from avui.mcp.transport import (
    McpHttpServerConfig,
    McpStdioServerTransport,
    McpStreamableHttpClientTransport,
    McpStreamableHttpServerTransport,
    McpTransportError,
    McpTransportLimits,
    WebSocketCodec,
    WebSocketError,
    encode_http_response,
    http_content_length,
    parse_http_request_head,
    verify_spawned_server_binary,
    websocket_accept_key,
)

from test_ahp_adapter import Harness

CORPUS_DIR = Path(__file__).resolve().parents[2] / "tests" / "mcp"
STDIO_IDENTITY = ClientIdentity("orchestrator", "1.0", "stdio", "same-user")


def load_corpus() -> dict[str, Any]:
    document: dict[str, Any] = json.loads(
        (CORPUS_DIR / "transport_frames_v1.json").read_text(encoding="utf-8")
    )
    return document


def synthesize(spec: object, *, hex_strings: bool) -> bytes:
    """Corpus generators, identical to the C++ synthesizer: string chunks
    are hex (websocket) or literal text (stdio/HTTP); object form carries
    hex/hexPrefix/prefix/fill+count/mask/text/suffix/segments."""
    if isinstance(spec, str):
        return bytes.fromhex(spec) if hex_strings else spec.encode("utf-8")
    assert isinstance(spec, Mapping)
    out = bytearray()
    if "hex" in spec:
        out += bytes.fromhex(str(spec["hex"]))
    if "hexPrefix" in spec:
        out += bytes.fromhex(str(spec["hexPrefix"]))
    if "prefix" in spec:
        out += str(spec["prefix"]).encode("utf-8")
    if "fill" in spec:
        payload = bytearray(str(spec["fill"])[0].encode("utf-8") * int(spec["count"]))
        if "mask" in spec:
            key = bytes.fromhex(str(spec["mask"]))
            for index in range(len(payload)):
                payload[index] ^= key[index % 4]
        out += payload
    if "text" in spec:
        out += str(spec["text"]).encode("utf-8")
    if "suffix" in spec:
        out += str(spec["suffix"]).encode("utf-8")
    if "segments" in spec:
        for segment in spec["segments"]:
            if "hex" in segment:
                out += bytes.fromhex(str(segment["hex"]))
            if "text" in segment:
                out += str(segment["text"]).encode("utf-8")
    return bytes(out)


def expected_message(spec: object) -> bytes:
    if isinstance(spec, str):
        return spec.encode("utf-8")
    assert isinstance(spec, Mapping)
    return str(spec["fill"])[0].encode("utf-8") * int(spec["count"])


# ---------------------------------------------------------------------------
# Fake injected services
# ---------------------------------------------------------------------------


class FakeStream:
    def __init__(self, description: str = "fake-peer", tls: bool = True) -> None:
        self.inbound = bytearray()
        self.outbound = bytearray()
        self.closed = False
        self.eof = False
        self.tls = tls
        self.description = description
        self.peer: FakeStream | None = None
        self.on_write: Any = None

    def read(self, size: int) -> bytes:
        if not self.inbound:
            return b""
        chunk = bytes(self.inbound[:size])
        del self.inbound[:size]
        return chunk

    def write(self, data: bytes) -> None:
        self.outbound += data
        if self.peer is not None:
            self.peer.inbound += data
        if self.on_write is not None:
            self.on_write()

    def close(self) -> None:
        self.closed = True
        if self.peer is not None:
            self.peer.eof = True

    def at_eof(self) -> bool:
        return self.eof

    def tls_secured(self) -> bool:
        return self.tls

    def peer_description(self) -> str:
        return self.description


class FakeListener:
    def __init__(self, description: str = "tcp://0.0.0.0:8443") -> None:
        self.pending: list[FakeStream] = []
        self.description = description
        self.closed = False

    def accept(self) -> FakeStream | None:
        return self.pending.pop(0) if self.pending else None

    def close(self) -> None:
        self.closed = True

    def listen_description(self) -> str:
        return self.description


class FakeTls:
    def __init__(self, secures: bool = True) -> None:
        self.secures = secures

    def wrap_server(self, stream: FakeStream) -> FakeStream:
        stream.tls = self.secures
        return stream

    def wrap_client(self, stream: FakeStream, server_name: str) -> FakeStream:
        stream.tls = self.secures
        return stream

    def identity_label(self) -> str:
        return "fake-tls"


class FakeAuthenticator:
    def __init__(self, accepts: bool = True) -> None:
        self.accepts = accepts

    def verify(
        self, headers: Mapping[str, str], peer_description: str
    ) -> ClientIdentity | None:
        if not self.accepts:
            return None
        if headers.get("authorization") != "Bearer opaque-test-token":
            return None
        return ClientIdentity("orchestrator", "1.0", "https", "verified")


class FakeCredentials:
    def authorization_header(self) -> str:
        return "Bearer opaque-test-token"


class FakeConnector:
    def __init__(self, stream: FakeStream | None = None) -> None:
        self.stream = stream
        self.seen_host = ""
        self.seen_port = 0

    def connect(self, host: str, port: int) -> FakeStream:
        self.seen_host = host
        self.seen_port = port
        assert self.stream is not None
        return self.stream


def make_core(harness: Harness) -> McpServerCore:
    adapter = McpServerAdapter(
        app_address="avui://app/demo",
        exposure=McpServerExposure(),
        server_info={"name": "demo", "version": "1.0.0"},
    )
    harness.enable_and_start(adapter)
    assert adapter.core is not None
    return adapter.core


def initialize_body() -> str:
    return json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": MCP_BASELINE,
                "capabilities": {},
                "clientInfo": {"name": "canvas", "version": "1.0"},
            },
        }
    )


def post_request(body: str, token: str = "opaque-test-token") -> bytes:
    encoded = body.encode("utf-8")
    return (
        f"POST /mcp HTTP/1.1\r\nHost: cpanel.example\r\n"
        f"Authorization: Bearer {token}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(encoded)}\r\n\r\n"
    ).encode("ascii") + encoded


# ---------------------------------------------------------------------------
# Shared corpus
# ---------------------------------------------------------------------------


def test_websocket_accept_key_examples() -> None:
    corpus = load_corpus()
    for example in corpus["websocket"]["acceptExamples"]:
        assert websocket_accept_key(example["key"]) == example["accept"]


def test_websocket_frame_cases() -> None:
    corpus = load_corpus()
    for case in corpus["websocket"]["frames"]:
        name = case["name"]
        limit = int(case.get("limit_bytes", 256 * 1024))
        codec = WebSocketCodec(case["role"], limit, limit)
        messages: list[bytes] = []
        pongs = 0
        failure: WebSocketError | None = None
        close_code: int | None = None
        try:
            for chunk in case["chunks"]:
                for event in codec.feed(synthesize(chunk, hex_strings=True)):
                    if event.kind == "message":
                        messages.append(event.payload)
                    if event.kind == "ping":
                        codec.encode_pong(event.payload)
                        pongs += 1
                    if event.kind == "close":
                        close_code = event.close_code
        except WebSocketError as error:
            failure = error
        expect = case["expect"]
        if expect == "messages":
            assert failure is None, f"{name}: {failure}"
            expected = [expected_message(item) for item in case["messages"]]
            assert messages == expected, name
            if "pongs" in case:
                assert pongs == int(case["pongs"]), name
        elif expect == "close":
            assert failure is None, f"{name}: {failure}"
            assert close_code == int(case["closeCode"]), name
        elif expect == "pending":
            assert failure is None, name
            assert messages == [], name
        elif expect == "error":
            assert failure is not None, name
            tag = case["error"]
            code = {"protocol": 1002, "too-large": 1009}.get(tag)
            assert code is not None, f"{name}: unknown error tag {tag}"
            assert failure.close_code == code, name
            if "closeCode" in case:
                assert failure.close_code == int(case["closeCode"]), name
        else:
            raise AssertionError(f"{name}: unknown expectation {expect}")


def test_http_request_head_cases() -> None:
    corpus = load_corpus()
    default_limit = int(corpus["http"]["maxHeaderBytes"])
    for case in corpus["http"]["requests"]:
        name = case["name"]
        limit = int(case.get("limit_bytes", default_limit))
        head_input = synthesize(case["input"], hex_strings=False).decode("utf-8")
        if case["expect"] == "head":
            head = parse_http_request_head(head_input, limit)
            assert head.method == case["method"], name
            if "target" in case:
                assert head.target == case["target"], name
            for key, value in case.get("headers", {}).items():
                assert head.headers[key] == value, name
        else:
            # Error cases may fail either at head parse or at the
            # Content-Length check that immediately follows it.
            with pytest.raises(McpTransportError) as caught:
                head = parse_http_request_head(head_input, limit)
                if head.method == "POST":
                    http_content_length(head)
            assert str(caught.value) == case["error"], name


def test_stdio_framing_cases() -> None:
    corpus = load_corpus()
    for case in corpus["stdio"]["cases"]:
        name = case["name"]
        harness = Harness()
        core = make_core(harness)
        limits = None
        if "limit_bytes" in case:
            limit = int(case["limit_bytes"])
            limits = McpTransportLimits(
                max_message_bytes=limit, max_frame_bytes=limit, max_body_bytes=limit
            )
        input_stream = FakeStream("stdio-in", tls=False)
        output_stream = FakeStream("stdio-out", tls=False)
        input_stream.inbound += synthesize(case["input"], hex_strings=False)
        transport = McpStdioServerTransport(
            core, STDIO_IDENTITY, input_stream, output_stream, limits
        )
        transport.open()

        expect = case["expect"]
        if expect == "messages":
            assert transport.poll(), name
            # Every dispatched request line produces exactly one NDJSON
            # response.
            lines = [
                line
                for line in bytes(output_stream.outbound).split(b"\n")
                if line
            ]
            assert len(lines) == len(case["messages"]), name
            for line in lines:
                assert json.loads(line)["jsonrpc"] == "2.0", name
            assert not transport.closed, name
        elif expect == "pending":
            assert transport.poll(), name
            assert bytes(output_stream.outbound) == b"", name
            assert not transport.closed, name
        elif expect == "error":
            assert not transport.poll(), name
            assert transport.closed, name
            # Oversized input converges on the ordinary disconnect path.
            assert core.peer_state(transport.peer_id) != "ACTIVE", name
        else:
            raise AssertionError(f"{name}: unknown expectation {expect}")


# ---------------------------------------------------------------------------
# stdio local row
# ---------------------------------------------------------------------------


def test_stdio_round_trip_and_disconnect_teardown() -> None:
    harness = Harness()
    core = make_core(harness)
    input_stream = FakeStream("stdio-in", tls=False)
    output_stream = FakeStream("stdio-out", tls=False)
    transport = McpStdioServerTransport(
        core, STDIO_IDENTITY, input_stream, output_stream
    )
    assert "(no socket)" in transport.origin_label()
    transport.open()
    assert core.peer_state(transport.peer_id) == "NEGOTIATING"

    input_stream.inbound += (initialize_body() + "\n").encode("utf-8")
    assert transport.poll()
    response = json.loads(bytes(output_stream.outbound).split(b"\n")[0])
    assert response["result"]["protocolVersion"] == MCP_BASELINE
    assert response["result"]["serverInfo"]["name"] == "demo"
    assert core.peer_state(transport.peer_id) == "ACTIVE"

    # Pipe EOF tears the session down through the ordinary C1 cleanup path.
    input_stream.eof = True
    assert not transport.poll()
    assert transport.closed
    assert core.peer_state(transport.peer_id) != "ACTIVE"


def test_verify_spawned_server_binary(tmp_path: Path) -> None:
    prefix = tmp_path / "allowed"
    prefix.mkdir()
    binary = prefix / "mcp-server"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    # Pin ownership/writability the way a packaged install would.
    binary.chmod(0o755)
    assert verify_spawned_server_binary(binary, prefix)
    # The prefix itself is not a binary.
    assert not verify_spawned_server_binary(prefix, prefix)
    # Outside the allowed prefix.
    outsider = tmp_path / "other"
    outsider.write_text("#!/bin/sh\n", encoding="utf-8")
    assert not verify_spawned_server_binary(outsider, prefix)
    # Group/world-writable binaries are not trusted.
    binary.chmod(binary.stat().st_mode | stat.S_IWGRP | stat.S_IWOTH)
    assert not verify_spawned_server_binary(binary, prefix)
    binary.chmod(0o755)
    # Missing files fail closed.
    assert not verify_spawned_server_binary(prefix / "missing", prefix)
    assert not verify_spawned_server_binary(binary, tmp_path / "missing")


# ---------------------------------------------------------------------------
# Streamable HTTP remote row
# ---------------------------------------------------------------------------


class HttpFixture:
    def __init__(
        self,
        *,
        secures: bool = True,
        accepts: bool = True,
        config: McpHttpServerConfig | None = None,
        limits: McpTransportLimits | None = None,
    ) -> None:
        self.harness = Harness()
        self.core = make_core(self.harness)
        self.listener = FakeListener()
        self.tls = FakeTls(secures)
        self.authenticator = FakeAuthenticator(accepts)
        self.config = config or McpHttpServerConfig(
            origin="https://cpanel.example:8443"
        )
        self.transport = McpStreamableHttpServerTransport(
            self.core,
            self.listener,
            self.tls,
            self.authenticator,
            self.config,
            limits,
        )
        self.now = 0

    def poll(self) -> None:
        self.now += 1
        self.transport.poll(self.now)


def test_http_requires_tls_and_authenticator() -> None:
    fixture = HttpFixture()
    with pytest.raises(McpTransportError):
        McpStreamableHttpServerTransport(
            fixture.core,
            fixture.listener,
            None,  # type: ignore[arg-type]
            fixture.authenticator,
            fixture.config,
        )
    with pytest.raises(McpTransportError):
        McpStreamableHttpServerTransport(
            fixture.core,
            fixture.listener,
            fixture.tls,
            None,  # type: ignore[arg-type]
            fixture.config,
        )
    assert fixture.transport.advertised_transports() == ("streamable-http",)


def test_http_plaintext_connection_closed_unread() -> None:
    fixture = HttpFixture(secures=False)
    stream = FakeStream()
    stream.inbound += post_request(initialize_body())
    fixture.listener.pending.append(stream)
    fixture.poll()
    assert stream.closed
    # Closed unread: the request bytes are still sitting in the stream.
    assert stream.inbound.startswith(b"POST /mcp")
    assert fixture.transport.connection_count() == 0


def test_http_authentication_before_negotiation() -> None:
    fixture = HttpFixture(accepts=False)
    stream = FakeStream()
    stream.inbound += post_request(initialize_body())
    fixture.listener.pending.append(stream)
    fixture.poll()
    assert b" 401 " in bytes(stream.outbound)
    fixture.poll()
    assert stream.closed
    # Authentication failed before negotiation: no session was opened.
    assert fixture.core.peer_state("http-1") is None


def test_http_authenticated_round_trip_and_origin_display() -> None:
    fixture = HttpFixture()
    stream = FakeStream("203.0.113.7:5150")
    stream.inbound += post_request(initialize_body())
    fixture.listener.pending.append(stream)
    fixture.poll()
    outbound = bytes(stream.outbound)
    assert outbound.startswith(b"HTTP/1.1 200 OK\r\n")
    body = json.loads(outbound.split(b"\r\n\r\n", 1)[1])
    assert body["result"]["serverInfo"]["name"] == "demo"
    view = fixture.transport.connections()[0]
    assert view.state == "connected"
    assert view.identity_name == "orchestrator"
    assert view.transport == "streamable-http"
    assert view.origin == "https://cpanel.example:8443 203.0.113.7:5150"
    assert core_peer_state(fixture, "http-1") == "ACTIVE"


def core_peer_state(fixture: HttpFixture, peer_id: str) -> str | None:
    return fixture.core.peer_state(peer_id)


def test_http_oversized_headers_rejected() -> None:
    fixture = HttpFixture(limits=McpTransportLimits(max_header_bytes=1024))
    stream = FakeStream()
    stream.inbound += (
        b"POST /mcp HTTP/1.1\r\nX-Pad: " + b"A" * 4096 + b"\r\n\r\n"
    )
    fixture.listener.pending.append(stream)
    fixture.poll()
    assert b" 400 " in bytes(stream.outbound)
    fixture.poll()
    assert stream.closed


def test_http_rate_window_closes_abusive_connection() -> None:
    fixture = HttpFixture(limits=McpTransportLimits(max_requests_per_window=1))
    stream = FakeStream()
    stream.inbound += post_request(initialize_body())
    stream.inbound += post_request(
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping", "params": {}})
    )
    fixture.listener.pending.append(stream)
    fixture.poll()
    assert b" 429 " in bytes(stream.outbound)
    fixture.poll()
    assert stream.closed


def test_http_connection_bound_refuses_excess() -> None:
    fixture = HttpFixture(limits=McpTransportLimits(max_connections=1))
    first = FakeStream()
    second = FakeStream()
    fixture.listener.pending.extend([first, second])
    fixture.poll()
    assert fixture.transport.connection_count() == 1
    assert not second.closed  # still pending in the listener


def test_http_websocket_requires_profile_justification() -> None:
    with pytest.raises(McpTransportError):
        McpHttpServerConfig(
            origin="https://cpanel.example:8443",
            allow_websocket=True,
        )
    fixture = HttpFixture()
    stream = FakeStream()
    stream.inbound += (
        "GET /mcp HTTP/1.1\r\nHost: cpanel.example\r\n"
        "Authorization: Bearer opaque-test-token\r\n"
        "Upgrade: websocket\r\nConnection: Upgrade\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        "Sec-WebSocket-Key: x3JJHMbDL1EzLkh9GBhXDw==\r\n\r\n"
    ).encode("ascii")
    fixture.listener.pending.append(stream)
    fixture.poll()
    # WebSocket is the documented exception, never a parallel default:
    # without a profile justification the upgrade is a plain 404.
    assert b" 404 " in bytes(stream.outbound)


def test_http_websocket_round_trip_with_justification() -> None:
    config = McpHttpServerConfig(
        origin="https://cpanel.example:8443",
        allow_websocket=True,
        websocket_profile_justification="collaborative canvas profile",
    )
    fixture = HttpFixture(config=config)
    advertised = fixture.transport.advertised_transports()
    assert advertised[0] == "streamable-http"
    assert "collaborative canvas profile" in advertised[1]

    stream = FakeStream()
    stream.inbound += (
        "GET /mcp HTTP/1.1\r\nHost: cpanel.example\r\n"
        "Authorization: Bearer opaque-test-token\r\n"
        "Upgrade: websocket\r\nConnection: Upgrade\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        "Sec-WebSocket-Key: x3JJHMbDL1EzLkh9GBhXDw==\r\n\r\n"
    ).encode("ascii")
    fixture.listener.pending.append(stream)
    fixture.poll()
    head = bytes(stream.outbound)
    assert head.startswith(b"HTTP/1.1 101 Switching Protocols\r\n")
    expected = websocket_accept_key("x3JJHMbDL1EzLkh9GBhXDw==")
    assert f"Sec-WebSocket-Accept: {expected}".encode() in head
    assert fixture.transport.connections()[0].transport == "websocket"

    head_length = len(head)
    client_codec = WebSocketCodec("client", 256 * 1024, 256 * 1024)
    stream.inbound += client_codec.encode_text(initialize_body())
    fixture.poll()
    events = client_codec.feed(bytes(stream.outbound)[head_length:])
    documents = [
        json.loads(event.payload) for event in events if event.kind == "message"
    ]
    assert documents[0]["result"]["protocolVersion"] == MCP_BASELINE


def test_http_sse_stream_receives_out_of_request_completions() -> None:
    fixture = HttpFixture()
    stream = FakeStream()
    stream.inbound += post_request(initialize_body())
    fixture.listener.pending.append(stream)
    fixture.poll()
    stream.inbound += (
        "GET /mcp HTTP/1.1\r\nHost: cpanel.example\r\n"
        "Accept: text/event-stream\r\n\r\n"
    ).encode("ascii")
    fixture.poll()
    assert b"text/event-stream" in bytes(stream.outbound)
    assert fixture.transport.connections()[0].state == "streaming"


# ---------------------------------------------------------------------------
# Streamable HTTP client row
# ---------------------------------------------------------------------------


def test_client_requires_https_and_credentials() -> None:
    connector = FakeConnector(FakeStream())
    credentials = FakeCredentials()
    with pytest.raises(McpTransportError):
        McpStreamableHttpClientTransport(
            "http://plain.example/mcp", connector, credentials
        )
    with pytest.raises(McpTransportError):
        McpStreamableHttpClientTransport(
            "https://ok.example/mcp",
            None,  # type: ignore[arg-type]
            credentials,
        )
    with pytest.raises(McpTransportError):
        McpStreamableHttpClientTransport(
            "https://ok.example/mcp",
            connector,
            None,  # type: ignore[arg-type]
        )
    transport = McpStreamableHttpClientTransport(
        "https://ok.example:8443/mcp", connector, credentials
    )
    assert transport.origin_label == "https://ok.example:8443/mcp"


def test_client_posts_authenticated_json_over_tls() -> None:
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"ok": True}})
    stream = FakeStream()
    stream.inbound += encode_http_response(
        200, "OK", (("Content-Type", "application/json"),), body.encode("utf-8")
    )
    connector = FakeConnector(stream)
    transport = McpStreamableHttpClientTransport(
        "https://mcp.example/mcp", connector, FakeCredentials()
    )
    response = transport(
        {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}}
    )
    assert response["result"]["ok"] is True
    assert connector.seen_host == "mcp.example"
    assert connector.seen_port == 443
    assert b"Bearer opaque-test-token" in bytes(stream.outbound)
    # The credential is sent on the wire but never kept on the transport.
    assert "opaque-test-token" not in transport.origin_label


def test_client_plaintext_stream_refused() -> None:
    connector = FakeConnector(FakeStream(tls=False))
    transport = McpStreamableHttpClientTransport(
        "https://mcp.example/mcp", connector, FakeCredentials()
    )
    with pytest.raises(McpTransportError):
        transport({"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}})


def test_client_auth_failure_surfaces_as_transport_error() -> None:
    stream = FakeStream()
    stream.inbound += encode_http_response(
        401, "Unauthorized", (("WWW-Authenticate", "Bearer"),)
    )
    connector = FakeConnector(stream)
    transport = McpStreamableHttpClientTransport(
        "https://mcp.example/mcp", connector, FakeCredentials()
    )
    with pytest.raises(McpTransportError, match="authentication failed"):
        transport({"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}})


def test_client_loopback_through_server_transport() -> None:
    fixture = HttpFixture()

    class LoopbackConnector:
        def __init__(self) -> None:
            self.stream: FakeStream | None = None

        def connect(self, host: str, port: int) -> FakeStream:
            client_side = FakeStream("loopback client")
            server_side = FakeStream("loopback server")
            client_side.peer = server_side
            server_side.peer = client_side

            def pump() -> None:
                fixture.poll()

            client_side.on_write = pump
            fixture.listener.pending.append(server_side)
            self.stream = client_side
            return client_side

    client = McpStreamableHttpClientTransport(
        "https://cpanel.example:8443/mcp", LoopbackConnector(), FakeCredentials()
    )
    response = client(json.loads(initialize_body()))
    assert "result" in response
    assert fixture.core.peer_state("http-1") == "ACTIVE"
