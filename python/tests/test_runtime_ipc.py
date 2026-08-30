"""Schema 4.1 bounded transport conformance (RUN-018/019/022/023)."""

from __future__ import annotations

import math

import pytest

from avui.runtime import (
    IpcCodecError,
    IpcCoalescing,
    IpcDeliveryQueue,
    IpcEnqueueResult,
    IpcErrorCode,
    IpcFrame,
    IpcFrameDecoder,
    IpcHandshakeConfig,
    IpcHandshakeError,
    IpcHandshakeErrorCode,
    IpcHello,
    IpcMessageType,
    IpcPayloadCodec,
    IpcPeerRole,
    IpcProtocolVersion,
    IpcQueuedFrame,
    IpcVmDelta,
    IpcVmRequest,
    IpcVmRequestReason,
    decode_ipc_json,
    encode_ipc_frame,
    encode_ipc_json,
    ipc_hello_from_json,
    ipc_hello_to_json,
    ipc_welcome_from_json,
    ipc_welcome_to_json,
    ipc_view_model_crc32,
    ipc_vm_delta_from_json,
    ipc_vm_delta_to_json,
    ipc_vm_full_from_json,
    ipc_vm_full_to_json,
    ipc_vm_request_from_json,
    ipc_vm_request_to_json,
    make_ipc_error_frame,
    make_ipc_vm_full,
    negotiate_ipc_hello,
)


def test_every_type_round_trips_under_arbitrary_chunking() -> None:
    message_types = tuple(IpcMessageType)
    wire = b"".join(
        encode_ipc_frame(
            IpcFrame(
                message_type,
                bytes((index, 0, 0xFF)),
                flags=index % 2,
            )
        )
        for index, message_type in enumerate(message_types)
    )
    for chunk_size in range(1, 20):
        decoder = IpcFrameDecoder()
        decoded: list[IpcFrame] = []
        for offset in range(0, len(wire), chunk_size):
            batch = decoder.feed(wire[offset : offset + chunk_size])
            assert not batch.errors
            decoded.extend(batch.frames)
        assert [frame.message_type for frame in decoded] == list(message_types)
        assert [frame.compressed for frame in decoded] == [
            index % 2 == 1 for index in range(len(message_types))
        ]
        assert [frame.payload for frame in decoded] == [
            bytes((index, 0, 0xFF)) for index in range(len(message_types))
        ]
        assert decoder.counters.frames_decoded == len(message_types)
        assert decoder.buffered_bytes == 0
        assert not decoder.fatal


def test_recoverable_malformed_frames_do_not_hide_the_next_frame() -> None:
    reserved = bytes((0, 0, 0, 2, 0x80, int(IpcMessageType.PING)))
    unknown = bytes((0, 0, 0, 2, 0, 0x7F))
    valid = encode_ipc_frame(IpcFrame(IpcMessageType.PONG, b"\x07"))
    decoder = IpcFrameDecoder()
    batch = decoder.feed(reserved + unknown + valid)

    assert len(batch.errors) == 2
    assert [error.code for error in batch.errors] == [
        IpcErrorCode.RESERVED_FLAGS,
        IpcErrorCode.UNKNOWN_TYPE,
    ]
    assert not any(error.fatal for error in batch.errors)
    assert len(batch.frames) == 1
    assert batch.frames[0].message_type is IpcMessageType.PONG
    assert decoder.counters.malformed == 2
    assert not decoder.fatal
    reply = make_ipc_error_frame(batch.errors[0])
    assert reply.message_type is IpcMessageType.ERROR
    assert decode_ipc_json(reply.payload)["kind"] == "reserved-flags"


def test_oversize_length_fails_before_allocating_the_body() -> None:
    decoder = IpcFrameDecoder(64)
    batch = decoder.feed((65).to_bytes(4, "big"))
    assert len(batch.errors) == 1
    assert batch.errors[0].code is IpcErrorCode.OVERSIZE_FRAME
    assert batch.errors[0].fatal
    assert decoder.fatal
    assert decoder.buffered_bytes == 4
    assert decoder.counters.oversize == 1
    assert not decoder.feed(b"ignored").frames


def test_json_codec_requires_exact_versioned_objects() -> None:
    payload = {"$schema": "avui.ipc.ping/v1", "nonce": 42, "ts_ms": 100}
    assert decode_ipc_json(encode_ipc_json(payload)) == payload
    with pytest.raises(IpcCodecError):
        encode_ipc_json({"nonce": 42})
    with pytest.raises(IpcCodecError):
        encode_ipc_json({"$schema": "x", "number": math.nan})
    with pytest.raises(IpcCodecError):
        decode_ipc_json(b"42")


def test_view_model_payloads_are_strict_revisioned_and_crc_checked() -> None:
    model = {"rows": [{"id": "a", "value": 1}]}
    full = make_ipc_vm_full("metrics", "table", 7, model)
    assert full.crc32 == 645_213_766
    assert ipc_view_model_crc32(model) == full.crc32
    assert ipc_vm_full_from_json(ipc_vm_full_to_json(full)) == full

    delta = IpcVmDelta(
        "metrics",
        "table",
        7,
        tuple({"op": operation} for operation in (
            "append",
            "replace",
            "upsert",
            "evict",
            "set",
            "index",
            "meta",
        )),
    )
    parsed_delta = ipc_vm_delta_from_json(ipc_vm_delta_to_json(delta))
    assert parsed_delta.base_revision == 7
    assert parsed_delta.revision == 8
    assert tuple(item["op"] for item in parsed_delta.operations) == tuple(
        item["op"] for item in delta.operations
    )

    for reason in IpcVmRequestReason:
        request = IpcVmRequest("metrics", "table", reason)
        assert ipc_vm_request_from_json(
            ipc_vm_request_to_json(request)
        ) == request

    corrupted = ipc_vm_full_to_json(full)
    corrupted["crc32"] = full.crc32 + 1
    with pytest.raises(IpcCodecError):
        ipc_vm_full_from_json(corrupted)
    with pytest.raises(IpcCodecError):
        IpcVmDelta("metrics", "table", 8, ())


def test_delivery_queue_coalesces_before_applying_backpressure() -> None:
    queue = IpcDeliveryQueue(2, 64)
    assert (
        queue.enqueue(
            IpcQueuedFrame(
                IpcFrame(IpcMessageType.METRIC, b"a"),
                IpcCoalescing.APPEND_CONCAT,
                "metrics",
            )
        )
        is IpcEnqueueResult.ACCEPTED
    )
    assert (
        queue.enqueue(
            IpcQueuedFrame(
                IpcFrame(IpcMessageType.CONTROL, b"1"),
                IpcCoalescing.LAST_VALUE,
                "refresh",
            )
        )
        is IpcEnqueueResult.ACCEPTED
    )
    assert (
        queue.enqueue(
            IpcQueuedFrame(
                IpcFrame(IpcMessageType.METRIC, b"b"),
                IpcCoalescing.APPEND_CONCAT,
                "metrics",
            )
        )
        is IpcEnqueueResult.COALESCED
    )
    assert (
        queue.enqueue(
            IpcQueuedFrame(
                IpcFrame(IpcMessageType.CONTROL, b"2"),
                IpcCoalescing.LAST_VALUE,
                "refresh",
            )
        )
        is IpcEnqueueResult.COALESCED
    )
    assert (
        queue.enqueue(IpcQueuedFrame(IpcFrame(IpcMessageType.LOG, b"x")))
        is IpcEnqueueResult.BACKPRESSURE
    )

    first = queue.take()
    second = queue.take()
    assert first is not None and first.frame.payload == b"ab"
    assert second is not None and second.frame.payload == b"2"
    assert queue.counters.accepted == 2
    assert queue.counters.coalesced == 2
    assert queue.counters.backpressure == 1
    assert queue.counters.dropped == 0


def test_hello_welcome_round_trip_is_strict_and_versioned() -> None:
    hello = IpcHello(
        IpcPeerRole.VIEW_WORKER,
        "view:metrics",
        4242,
        IpcProtocolVersion(1, 3),
        ("codec:json", "vm-delta", "future-feature"),
    )
    encoded_hello = ipc_hello_to_json(hello)
    assert ipc_hello_from_json(encoded_hello) == hello

    config = IpcHandshakeConfig(
        protocol=IpcProtocolVersion(1, 2),
        capabilities=("vm-delta", "future-feature"),
        capability_min_minor={"vm-delta": 1, "future-feature": 3},
        run_id="run-17",
        view_spec={"view": "metrics"},
        config_subset={"refresh_ms": 1000},
        theme_digest="sha256:theme",
    )
    welcome = negotiate_ipc_hello(hello, config)
    assert welcome.protocol == IpcProtocolVersion(1, 2)
    assert welcome.codec is IpcPayloadCodec.JSON
    assert welcome.capabilities == ("codec:json", "vm-delta")
    assert ipc_welcome_from_json(ipc_welcome_to_json(welcome)) == welcome

    encoded_hello["unknown"] = True
    with pytest.raises(IpcHandshakeError):
        ipc_hello_from_json(encoded_hello)


def test_handshake_rejects_major_mismatch_and_missing_codec() -> None:
    hello = IpcHello(
        IpcPeerRole.VIEW_WORKER,
        "view:logs",
        7,
        IpcProtocolVersion(2, 0),
        ("codec:json",),
    )
    config = IpcHandshakeConfig("run", "digest")
    with pytest.raises(IpcHandshakeError) as mismatch:
        negotiate_ipc_hello(hello, config)
    assert mismatch.value.code is IpcHandshakeErrorCode.MAJOR_MISMATCH

    no_codec = IpcHello(
        IpcPeerRole.VIEW_WORKER,
        "view:logs",
        7,
        IpcProtocolVersion(1, 0),
        ("codec:messagepack",),
    )
    with pytest.raises(IpcHandshakeError) as unsupported:
        negotiate_ipc_hello(no_codec, config)
    assert unsupported.value.code is IpcHandshakeErrorCode.NO_COMMON_CODEC
