"""AHP wire transport tests (AVUI-AHP-013, AVUI-CTL-019/020): the shared
corpus of tests/ahp/transport_frames_v1.json consumed byte-for-byte with
AVUI/C++, the IPC host row (same-user gate, JSON-RPC vocabulary, reconnect
grace), the wss host row (TLS and authentication before negotiation), and
both client rows in loopback against the host transports.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from avui.ahp import (
    AhpChannelExpectation,
    AhpClientCore,
    AhpHostCore,
    AhpHostOptions,
)
from avui.ahp.transport import (
    AhpIpcClientTransport,
    AhpIpcFraming,
    AhpIpcHostTransport,
    AhpTransportError,
    AhpTransportLimits,
    AhpWsCodec,
    AhpWsError,
    AhpWssClientTransport,
    AhpWssHostTransport,
    ahp_ipc_platform_transport,
    ahp_websocket_accept_key,
)
from avui.control import ClientIdentity

from test_ahp_adapter import (
    CHANNEL,
    Harness,
    transcript_precondition,
    transcript_reducer,
)

CORPUS_DIR = Path(__file__).resolve().parents[2] / "tests" / "ahp"


def load_corpus() -> dict[str, Any]:
    document: dict[str, Any] = json.loads(
        (CORPUS_DIR / "transport_frames_v1.json").read_text(encoding="utf-8")
    )
    return document


def synthesize(spec: object) -> bytes:
    """Corpus generators, identical to the C++ synthesizer: string chunks
    are hex; object form carries hex/hexPrefix/prefix/fill+count/mask/text/
    suffix/segments."""
    if isinstance(spec, str):
        return bytes.fromhex(spec)
    assert isinstance(spec, Mapping)
    out = bytearray()
    if "hex" in spec:
        out += bytes.fromhex(str(spec["hex"]))
    if "hexPrefix" in spec:
        out += bytes.fromhex(str(spec["hexPrefix"]))
    if "prefix" in spec:
        out += str(spec["prefix"]).encode("utf-8")
    if "fill" in spec:
        payload = bytearray(
            str(spec["fill"])[0].encode("utf-8") * int(spec["count"])
        )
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
    def __init__(self, description: str = "fake-peer", tls: bool = False) -> None:
        self.inbound = bytearray()
        self.outbound = bytearray()
        self.closed = False
        self.eof = False
        self.tls = tls
        self.description = description
        self.peer: FakeStream | None = None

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
    def __init__(self, description: str = "unix:/run/user/1000/avui/ahp.sock") -> None:
        self.pending: list[FakeStream] = []
        self.description = description
        self.closed = False

    def accept(self) -> FakeStream | None:
        return self.pending.pop(0) if self.pending else None

    def close(self) -> None:
        self.closed = True

    def listen_description(self) -> str:
        return self.description


class FakePeerCheck:
    def __init__(self, same_user: bool = True) -> None:
        self.same = same_user

    def same_user(self, stream: FakeStream) -> bool:
        return self.same


class FakeTls:
    """wrap marks the stream TLS-secured unless constructed passthrough."""

    def __init__(self, secures: bool = True) -> None:
        self.secures = secures

    def wrap_server(self, stream: FakeStream) -> FakeStream:
        stream.tls = self.secures
        return stream

    def wrap_client(self, stream: FakeStream, server_name: str) -> FakeStream:
        stream.tls = self.secures
        return stream


class FakeAuthenticator:
    def __init__(self, accepts: bool = True) -> None:
        self.accepts = accepts

    def verify(
        self, headers: Mapping[str, str], peer_description: str
    ) -> ClientIdentity | None:
        if not self.accepts:
            return None
        if headers.get("authorization") != "Bearer test-token":
            return None
        return ClientIdentity("canvas-host-ui", "1.0", "wss", "wss://canvas.example:9443")


class FakeCredentials:
    def authorization_header(self) -> str:
        return "Bearer test-token"


class FakeConnector:
    def __init__(self) -> None:
        self.stream: FakeStream | None = None
        self.local_stream: FakeStream | None = None

    def connect(self, host: str, port: int) -> FakeStream:
        assert self.stream is not None
        return self.stream

    def connect_local(self, endpoint: str) -> FakeStream:
        assert self.local_stream is not None
        return self.local_stream


def frame(document: object) -> bytes:
    return AhpIpcFraming(256 * 1024).encode(json.dumps(document))


def parse_frames(data: bytes) -> list[dict[str, Any]]:
    framing = AhpIpcFraming(256 * 1024)
    return [json.loads(payload) for payload in framing.feed(data)]


def initialize_request(request_id: int = 1, client_id: str = "canvas-1") -> _Json:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "ahp.initialize",
        "params": {
            "client": {"name": "canvas", "version": "1.4"},
            "clientId": client_id,
            "supported": {"minimum": "0.8.0", "maximum": "0.8.0"},
            "lastAccepted": {},
        },
    }


_Json = dict[str, Any]


class HostFixture:
    def __init__(
        self,
        options: AhpHostOptions | None = None,
        limits: AhpTransportLimits | None = None,
    ) -> None:
        self.harness = Harness()
        self.core = AhpHostCore(options)
        self.core.add_channel(
            CHANNEL,
            0,
            transcript_reducer,
            transcript_precondition,
            {"messages": [], "system": []},
        )
        self.harness.enable_and_start(self.core)
        self.listener = FakeListener()
        self.peer_check = FakePeerCheck()
        self.transport = AhpIpcHostTransport(
            self.core, self.listener, self.peer_check, "same-user", limits=limits
        )
        self.now = 0

    def poll(self) -> None:
        self.now += 1
        self.transport.poll(self.now)


def upgrade_request() -> bytes:
    return (
        "GET /ahp HTTP/1.1\r\nHost: canvas.example\r\nUpgrade: websocket\r\n"
        "Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
        "Sec-WebSocket-Key: x3JJHMbDL1EzLkh9GBhXDw==\r\n"
        "Authorization: Bearer test-token\r\n\r\n"
    ).encode("ascii")


# ---------------------------------------------------------------------------
# Shared corpus
# ---------------------------------------------------------------------------


def test_websocket_corpus_frame_cases() -> None:
    corpus = load_corpus()
    for case in corpus["websocket"]["frames"]:
        name = case["name"]
        limit = int(case.get("limit_bytes", 256 * 1024))
        codec = AhpWsCodec(case["role"], limit, limit)
        messages: list[bytes] = []
        failure: AhpWsError | None = None
        try:
            for chunk in case["chunks"]:
                for event in codec.feed(synthesize(chunk)):
                    if event.kind == "message":
                        messages.append(event.payload)
                    if event.kind == "ping":
                        codec.encode_pong(event.payload)
        except AhpWsError as error:
            failure = error
        expect = case["expect"]
        if expect == "messages":
            assert failure is None, f"{name}: {failure}"
            expected = [expected_message(item) for item in case["messages"]]
            assert messages == expected, name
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


def test_ipc_corpus_framing_cases() -> None:
    corpus = load_corpus()
    for case in corpus["ipc"]["cases"]:
        name = case["name"]
        limit = int(case.get("limit_bytes", 256 * 1024))
        framing = AhpIpcFraming(limit)
        messages: list[bytes] = []
        failure: AhpTransportError | None = None
        try:
            messages = framing.feed(synthesize(case["input"]))
        except AhpTransportError as error:
            failure = error
        expect = case["expect"]
        if expect == "messages":
            assert failure is None, f"{name}: {failure}"
            expected = [item.encode("utf-8") for item in case["messages"]]
            assert messages == expected, name
        elif expect == "pending":
            assert failure is None, name
            assert messages == [], name
        elif expect == "error":
            assert failure is not None, name
            assert str(failure) == case["error"], name
        else:
            raise AssertionError(f"{name}: unknown expectation {expect}")


# ---------------------------------------------------------------------------
# IPC host row
# ---------------------------------------------------------------------------


def test_ipc_platform_binding_is_declared() -> None:
    # The local-row platform binding is recorded for the capability profile
    # (AVUI-AHP-013): the unix-domain-socket row on POSIX, the
    # windows-message-port row on Windows.
    import sys

    expected = "windows-message-port" if sys.platform == "win32" else (
        "unix-domain-socket"
    )
    assert ahp_ipc_platform_transport() == expected


def test_ipc_peer_credential_check_gates_accept() -> None:
    fixture = HostFixture()
    fixture.peer_check.same = False
    refused = FakeStream()
    fixture.listener.pending.append(refused)
    fixture.poll()
    assert refused.closed
    assert bytes(refused.inbound) == b""  # closed unread
    assert fixture.transport.connection_count() == 0
    fixture.peer_check.same = True
    accepted = FakeStream()
    fixture.listener.pending.append(accepted)
    fixture.poll()
    assert not accepted.closed
    assert fixture.transport.connection_count() == 1


def test_ipc_initialize_subscribe_action_goodbye() -> None:
    fixture = HostFixture()
    stream = FakeStream()
    fixture.listener.pending.append(stream)
    fixture.poll()

    stream.inbound += frame(initialize_request())
    fixture.poll()
    responses = parse_frames(bytes(stream.outbound))
    initialize_response = next(doc for doc in responses if doc.get("id") == 1)
    result = initialize_response["result"]
    assert result["accepted"] is True
    assert result["negotiatedVersion"] == "0.8.0"
    assert [channel["uri"] for channel in result["channels"]] == [CHANNEL]
    view = fixture.transport.connections()[0]
    assert view.state == "connected"
    assert view.client_id == "canvas-1"
    assert view.transport == "ipc"

    stream.outbound.clear()
    stream.inbound += frame(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "ahp.subscribe",
            "params": {"channel": CHANNEL, "lastAccepted": 0},
        }
    )
    fixture.poll()
    responses = parse_frames(bytes(stream.outbound))
    subscribe_response = next(doc for doc in responses if doc.get("id") == 2)
    assert subscribe_response["result"]["catchUp"]["snapshot"]["channel"] == CHANNEL

    stream.outbound.clear()
    stream.inbound += frame(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "ahp.action",
            "params": {
                "channel": CHANNEL,
                "kind": "message.append",
                "payload": {"id": "m1", "text": "hello"},
                "ordinal": 1,
                "baseSequence": 0,
                "traceId": "trace-1",
            },
        }
    )
    fixture.poll()
    responses = parse_frames(bytes(stream.outbound))
    action_response = next(doc for doc in responses if doc.get("id") == 3)
    assert action_response["result"]["accepted"] is True
    assert action_response["result"]["sequence"] == 1
    # The host broadcast rides the same connection as an ahp.message
    # notification.
    notification = next(
        doc for doc in responses if doc.get("method") == "ahp.message"
    )
    assert notification["params"]["type"] == "ahp.action"
    assert notification["params"]["action"]["origin"] == {
        "clientId": "canvas-1",
        "ordinal": 1,
    }

    stream.outbound.clear()
    stream.inbound += frame(
        {"jsonrpc": "2.0", "method": "ahp.goodbye", "params": {}}
    )
    fixture.poll()
    assert fixture.core.peers() == ()


def test_ipc_corpus_jsonrpc_vocabulary() -> None:
    corpus = load_corpus()
    for case in corpus["jsonrpc"]["documents"]:
        name = case["name"]
        fixture = HostFixture()
        stream = FakeStream()
        fixture.listener.pending.append(stream)
        fixture.poll()

        document = case["document"]
        if (
            name != "initialize-request"
            and isinstance(document, Mapping)
            and document.get("method") != "ahp.initialize"
        ):
            # Valid non-initialize requests run after a completed handshake.
            stream.inbound += frame(initialize_request(100, "corpus-peer"))
            fixture.poll()
            stream.outbound.clear()
        stream.inbound += frame(document)
        fixture.poll()
        responses = parse_frames(bytes(stream.outbound))

        if case["expect"] == "valid":
            if name == "host-message-notification":
                assert responses == [], name
            else:
                # A valid document is routed: a result (possibly an
                # application-level rejection such as a stale action) comes
                # back, never a JSON-RPC shape error.
                got_result = False
                for response in responses:
                    assert "error" not in response, f"{name}: {response}"
                    if "result" in response:
                        got_result = True
                assert got_result, name
        else:
            assert len(responses) == 1, name
            assert "error" in responses[0], name
            code = responses[0]["error"]["code"]
            tag = case["error"]
            expected = {
                "invalid-request": -32600,
                "method-not-found": -32601,
                "invalid-params": -32602,
            }.get(tag)
            assert expected is not None, f"{name}: unknown error tag {tag}"
            assert code == expected, name


def test_ipc_corrupt_partial_and_oversized_frames() -> None:
    fixture = HostFixture()
    stream = FakeStream()
    fixture.listener.pending.append(stream)
    fixture.poll()

    # Oversized declared length: connection closed, no response.
    big = FakeStream()
    fixture.listener.pending.append(big)
    fixture.poll()
    big.inbound += b"\xff\xff\xff\xff"
    fixture.poll()
    assert big.closed
    assert fixture.transport.connection_count() == 1

    # Corrupt JSON inside a valid frame: error response, connection lives.
    stream.inbound += frame("__not json__")
    fixture.poll()
    responses = parse_frames(bytes(stream.outbound))
    assert len(responses) == 1
    assert responses[0]["error"]["code"] == -32600
    assert fixture.transport.connection_count() == 1

    # Zero declared length: malformed frame, connection drops.
    zero = FakeStream()
    fixture.listener.pending.append(zero)
    fixture.poll()
    zero.inbound += b"\x00\x00\x00\x00"
    fixture.poll()
    assert zero.closed

    # Partial frame: buffered, no response, connection lives.
    stream.outbound.clear()
    stream.inbound += b"\x00\x00"
    fixture.poll()
    assert not stream.closed
    assert bytes(stream.outbound) == b""


def test_ipc_reconnect_grace_and_exhaustion() -> None:
    fixture = HostFixture(AhpHostOptions(reconnect_grace_ms=30_000))
    first = FakeStream()
    fixture.listener.pending.append(first)
    fixture.poll()
    first.inbound += frame(initialize_request())
    fixture.poll()
    assert fixture.core.peers()[0].in_grace is False

    # Transport loss enters reconnect grace; the session stays.
    first.eof = True
    fixture.poll()
    peers = fixture.core.peers()
    assert len(peers) == 1
    assert peers[0].in_grace is True

    # A new connection for the same client id inside grace rides the
    # ordered reconnect path for the same C1 session.
    second = FakeStream()
    fixture.listener.pending.append(second)
    fixture.poll()
    second.inbound += frame(initialize_request(request_id=9))
    fixture.poll()
    responses = parse_frames(bytes(second.outbound))
    resumed = next(doc for doc in responses if doc.get("id") == 9)
    assert resumed["result"]["accepted"] is True
    peers = fixture.core.peers()
    assert len(peers) == 1
    assert peers[0].in_grace is False

    # Grace exhaustion sweeps through the ordinary C1 teardown.
    second.eof = True
    fixture.poll()
    assert fixture.core.peers()[0].in_grace is True
    fixture.now += 31_000
    fixture.poll()
    assert fixture.core.peers() == ()


def test_ipc_rate_and_connection_bounds() -> None:
    fixture = HostFixture(
        limits=AhpTransportLimits(max_connections=1, max_requests_per_window=2)
    )
    first = FakeStream()
    second = FakeStream()
    fixture.listener.pending.extend([first, second])
    fixture.poll()
    assert fixture.transport.connection_count() == 1
    assert not second.closed  # still pending in the listener

    first.inbound += frame(initialize_request())
    fixture.poll()
    for request_id in (2, 3, 4):
        first.inbound += frame(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "ahp.subscribe",
                "params": {"channel": CHANNEL, "lastAccepted": 0},
            }
        )
    fixture.poll()
    assert first.closed  # rate window exceeded → connection closed


# ---------------------------------------------------------------------------
# wss host row
# ---------------------------------------------------------------------------


class WssFixture:
    def __init__(self, *, secures: bool = True, accepts: bool = True) -> None:
        self.harness = Harness()
        self.core = AhpHostCore()
        self.core.add_channel(
            CHANNEL,
            0,
            transcript_reducer,
            transcript_precondition,
            {"messages": [], "system": []},
        )
        self.harness.enable_and_start(self.core)
        self.listener = FakeListener("tcp://0.0.0.0:9443")
        self.tls = FakeTls(secures)
        self.authenticator = FakeAuthenticator(accepts)
        self.transport = AhpWssHostTransport(
            self.core,
            self.listener,
            self.tls,
            self.authenticator,
            "wss://canvas.example:9443",
        )
        self.now = 0

    def poll(self) -> None:
        self.now += 1
        self.transport.poll(self.now)


def test_wss_requires_tls_and_authenticator() -> None:
    fixture = WssFixture()
    with pytest.raises(AhpTransportError):
        AhpWssHostTransport(
            fixture.core, fixture.listener, None, fixture.authenticator, "wss://x"  # type: ignore[arg-type]
        )
    with pytest.raises(AhpTransportError):
        AhpWssHostTransport(
            fixture.core, fixture.listener, fixture.tls, None, "wss://x"  # type: ignore[arg-type]
        )
    with pytest.raises(AhpTransportError):
        AhpWssHostTransport(
            fixture.core,
            fixture.listener,
            fixture.tls,
            fixture.authenticator,
            "",
        )


def test_wss_plaintext_and_auth_failure_before_negotiation() -> None:
    plaintext = WssFixture(secures=False)
    stream = FakeStream()
    plaintext.listener.pending.append(stream)
    plaintext.poll()
    assert stream.closed
    assert bytes(stream.inbound) == b""  # closed unread
    assert plaintext.transport.connection_count() == 0

    refused = WssFixture(accepts=False)
    stream = FakeStream()
    refused.listener.pending.append(stream)
    refused.poll()
    stream.inbound += upgrade_request()
    refused.poll()
    assert b" 401 " in bytes(stream.outbound)
    refused.poll()
    assert stream.closed
    # Authentication failed before negotiation: no peer was ever connected.
    assert refused.core.peers() == ()


def test_wss_upgrade_initialize_and_origin_display() -> None:
    fixture = WssFixture()
    stream = FakeStream()
    fixture.listener.pending.append(stream)
    fixture.poll()
    assert fixture.transport.connections()[0].state == "authenticating"

    stream.inbound += upgrade_request()
    fixture.poll()
    head = bytes(stream.outbound)
    assert head.startswith(b"HTTP/1.1 101 Switching Protocols\r\n")
    expected_accept = ahp_websocket_accept_key("x3JJHMbDL1EzLkh9GBhXDw==")
    assert f"Sec-WebSocket-Accept: {expected_accept}".encode() in head
    view = fixture.transport.connections()[0]
    assert view.state == "negotiating"
    assert view.identity_name == "canvas-host-ui"
    assert view.transport == "wss"
    assert view.origin.startswith("wss://canvas.example:9443 ")

    codec = AhpWsCodec("client", 256 * 1024, 256 * 1024)
    stream.inbound += codec.encode_text(json.dumps(initialize_request()))
    fixture.poll()
    # The client-role codec decodes the server's unmasked frames.
    events = AhpWsCodec("client", 256 * 1024, 256 * 1024).feed(
        bytes(stream.outbound)[len(head) :]
    )
    documents = [json.loads(event.payload) for event in events]
    response = next(doc for doc in documents if doc.get("id") == 1)
    assert response["result"]["accepted"] is True
    view = fixture.transport.connections()[0]
    assert view.state == "connected"
    assert view.client_id == "canvas-1"


# ---------------------------------------------------------------------------
# Client rows in loopback
# ---------------------------------------------------------------------------


def make_client_core(harness: Harness, client_id: str) -> AhpClientCore:
    core = AhpClientCore(
        None, harness.queue, endpoint_origin="test", own_client_id=client_id
    )
    core.attach_channel(AhpChannelExpectation(CHANNEL, 0, transcript_reducer, 1))
    harness.enable_and_start(core)
    return core


def pump_until_open(client: object, host: object, now: list[int]) -> bool:
    for _ in range(32):
        now[0] += 1
        host.poll(now[0])  # type: ignore[attr-defined]
        if client.poll():  # type: ignore[attr-defined]
            return True
        now[0] += 1
        host.poll(now[0])  # type: ignore[attr-defined]
        if client.poll():  # type: ignore[attr-defined]
            return True
    return client.open_result() is not None  # type: ignore[attr-defined]


def test_loopback_ipc_client_host_round_trip() -> None:
    harness = Harness()
    host_core = AhpHostCore()
    host_core.add_channel(
        CHANNEL, 0, transcript_reducer, transcript_precondition,
        {"messages": [], "system": []},
    )
    harness.enable_and_start(host_core)
    listener = FakeListener()
    host_transport = AhpIpcHostTransport(
        host_core, listener, FakePeerCheck(), "same-user"
    )

    client_core = make_client_core(harness, "canvas-1")
    client_side = FakeStream("ipc client")
    server_side = FakeStream("ipc host")
    client_side.peer = server_side
    server_side.peer = client_side
    listener.pending.append(server_side)
    connector = FakeConnector()
    connector.local_stream = client_side
    client = AhpIpcClientTransport(client_core, "unix:/run/user/1000/avui/ahp.sock", connector, ())
    client.begin_open("trace-open")
    now = [0]
    assert pump_until_open(client, host_transport, now)
    result = client.open_result()
    assert result is not None and result.accepted
    assert str(result.negotiated_version) == "0.8.0"

    assert client.propose(
        CHANNEL, "message.append", {"id": "m1", "text": "hello"}, "trace-1"
    )
    for _ in range(8):
        now[0] += 1
        host_transport.poll(now[0])
        client.poll()
    state = client_core.channel_state(CHANNEL)
    assert state is not None
    messages = state["messages"]
    assert [message["id"] for message in messages] == ["m1"]

    client.close("test done")
    now[0] += 1
    host_transport.poll(now[0])
    assert host_core.peers() == ()


def test_loopback_wss_client_host_round_trip() -> None:
    fixture = WssFixture()
    harness = fixture.harness
    client_core = make_client_core(harness, "canvas-1")
    client_side = FakeStream("wss client")
    server_side = FakeStream("wss host")
    client_side.peer = server_side
    server_side.peer = client_side
    fixture.listener.pending.append(server_side)
    connector = FakeConnector()
    connector.stream = client_side
    client = AhpWssClientTransport(
        client_core,
        "wss://canvas.example:9443/ahp",
        connector,
        FakeTls(),
        FakeCredentials(),
        (),
    )
    assert client.origin_label == "wss://canvas.example:9443/ahp"
    client.begin_open("trace-open")
    now = [fixture.now]
    assert pump_until_open(client, fixture.transport, now)
    result = client.open_result()
    assert result is not None and result.accepted

    assert client.propose(
        CHANNEL, "message.append", {"id": "m1", "text": "over wss"}, "trace-2"
    )
    for _ in range(8):
        now[0] += 1
        fixture.transport.poll(now[0])
        client.poll()
    state = client_core.channel_state(CHANNEL)
    assert state is not None
    messages = state["messages"]
    assert [message["id"] for message in messages] == ["m1"]
    client.close("test done")


def test_client_wss_scheme_and_tls_mandatory() -> None:
    harness = Harness()
    core = make_client_core(harness, "canvas-1")
    connector = FakeConnector()
    connector.stream = FakeStream()
    with pytest.raises(AhpTransportError):
        AhpWssClientTransport(
            core, "ws://plain.example/ahp", connector, FakeTls(), FakeCredentials(), ()
        )
    transport = AhpWssClientTransport(
        core,
        "wss://canvas.example/ahp",
        connector,
        FakeTls(secures=False),
        FakeCredentials(),
        (),
    )
    with pytest.raises(AhpTransportError):
        transport.begin_open("trace")
