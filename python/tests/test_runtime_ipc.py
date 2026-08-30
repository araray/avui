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
    IpcMessageType,
    IpcQueuedFrame,
    decode_ipc_json,
    encode_ipc_frame,
    encode_ipc_json,
    make_ipc_error_frame,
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
