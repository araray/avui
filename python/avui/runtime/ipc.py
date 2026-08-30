"""Bounded Schema 4.1 framed-envelope transport primitives."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from enum import Enum, IntEnum
import json
import math
from typing import Final


DEFAULT_MAX_FRAME: Final = 32 * 1024 * 1024
ABSOLUTE_MAX_FRAME: Final = 0xFFFF_FFFF
DEFAULT_QUEUE_CAPACITY: Final = 256
MAX_QUEUE_CAPACITY: Final = 65_536
COMPRESSED_FLAG: Final = 0x01


class IpcMessageType(IntEnum):
    HELLO = 0x01
    WELCOME = 0x02
    PING = 0x03
    PONG = 0x04
    VM_FULL = 0x10
    VM_DELTA = 0x11
    VM_REQUEST = 0x12
    EVENT = 0x20
    SUBSCRIBE = 0x21
    CONTROL = 0x30
    STATE_SAVE = 0x31
    STATE_LOAD = 0x32
    LOG = 0x40
    METRIC = 0x41
    ERROR = 0x50
    HOST_OP = 0x60


@dataclass(frozen=True, slots=True)
class IpcFrame:
    message_type: IpcMessageType
    payload: bytes = b""
    flags: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.message_type, IpcMessageType):
            raise TypeError("IPC message type must be typed")
        if not isinstance(self.payload, bytes):
            raise TypeError("IPC payload must be bytes")
        if type(self.flags) is not int or not 0 <= self.flags <= 0xFF:
            raise ValueError("IPC flags must be one byte")

    @property
    def compressed(self) -> bool:
        return bool(self.flags & COMPRESSED_FLAG)


class IpcErrorCode(str, Enum):
    INVALID_LENGTH = "invalid-length"
    OVERSIZE_FRAME = "oversize-frame"
    RESERVED_FLAGS = "reserved-flags"
    UNKNOWN_TYPE = "unknown-type"
    INVALID_PAYLOAD = "invalid-payload"


@dataclass(frozen=True, slots=True)
class IpcDecodeError:
    code: IpcErrorCode
    fatal: bool = False


@dataclass(slots=True)
class IpcDecoderCounters:
    bytes_received: int = 0
    frames_decoded: int = 0
    malformed: int = 0
    oversize: int = 0
    reserved_flags: int = 0
    unknown_types: int = 0


@dataclass(frozen=True, slots=True)
class IpcDecodeBatch:
    frames: tuple[IpcFrame, ...]
    errors: tuple[IpcDecodeError, ...]


class IpcCodecError(RuntimeError):
    def __init__(self, code: IpcErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


def _validate_max_frame(max_frame: int) -> None:
    if type(max_frame) is not int or not 2 <= max_frame <= ABSOLUTE_MAX_FRAME:
        raise IpcCodecError(
            IpcErrorCode.OVERSIZE_FRAME,
            "IPC max_frame must be in [2, 4294967295] bytes",
        )


def _validate_frame(frame: IpcFrame, max_frame: int) -> None:
    if not isinstance(frame, IpcFrame):
        raise TypeError("IPC codec requires an IpcFrame")
    _validate_max_frame(max_frame)
    if frame.flags & ~COMPRESSED_FLAG:
        raise IpcCodecError(
            IpcErrorCode.RESERVED_FLAGS, "IPC frame uses reserved flag bits"
        )
    if len(frame.payload) > max_frame - 2:
        raise IpcCodecError(
            IpcErrorCode.OVERSIZE_FRAME, "IPC payload exceeds max_frame"
        )


def encode_ipc_frame(
    frame: IpcFrame, *, max_frame: int = DEFAULT_MAX_FRAME
) -> bytes:
    _validate_frame(frame, max_frame)
    length = len(frame.payload) + 2
    return (
        length.to_bytes(4, "big")
        + bytes((frame.flags, int(frame.message_type)))
        + frame.payload
    )


class IpcFrameDecoder:
    """Incrementally decode frames without buffering beyond one max frame."""

    __slots__ = (
        "_body",
        "_declared_length",
        "_fatal",
        "_header",
        "_max_frame",
        "counters",
    )

    def __init__(self, max_frame: int = DEFAULT_MAX_FRAME) -> None:
        _validate_max_frame(max_frame)
        self._max_frame = max_frame
        self._header = bytearray()
        self._declared_length = 0
        self._body = bytearray()
        self._fatal = False
        self.counters = IpcDecoderCounters()

    @property
    def max_frame(self) -> int:
        return self._max_frame

    @property
    def fatal(self) -> bool:
        return self._fatal

    @property
    def buffered_bytes(self) -> int:
        return len(self._header) + len(self._body)

    def feed(self, data: bytes) -> IpcDecodeBatch:
        if not isinstance(data, bytes):
            raise TypeError("IPC decoder input must be bytes")
        if self._fatal or not data:
            return IpcDecodeBatch((), ())
        self.counters.bytes_received += len(data)
        frames: list[IpcFrame] = []
        errors: list[IpcDecodeError] = []
        offset = 0
        while offset < len(data) and not self._fatal:
            if len(self._header) < 4:
                amount = min(4 - len(self._header), len(data) - offset)
                self._header.extend(data[offset : offset + amount])
                offset += amount
                if len(self._header) < 4:
                    continue
                self._declared_length = int.from_bytes(self._header, "big")
                if self._declared_length < 2:
                    self.counters.malformed += 1
                    self._fatal = True
                    errors.append(
                        IpcDecodeError(IpcErrorCode.INVALID_LENGTH, fatal=True)
                    )
                    continue
                if self._declared_length > self._max_frame:
                    self.counters.malformed += 1
                    self.counters.oversize += 1
                    self._fatal = True
                    errors.append(
                        IpcDecodeError(IpcErrorCode.OVERSIZE_FRAME, fatal=True)
                    )
                    continue

            amount = min(
                self._declared_length - len(self._body), len(data) - offset
            )
            self._body.extend(data[offset : offset + amount])
            offset += amount
            if len(self._body) == self._declared_length:
                self._finish_frame(frames, errors)
                self._header.clear()
                self._declared_length = 0
                self._body.clear()
        return IpcDecodeBatch(tuple(frames), tuple(errors))

    def _finish_frame(
        self, frames: list[IpcFrame], errors: list[IpcDecodeError]
    ) -> None:
        flags = self._body[0]
        if flags & ~COMPRESSED_FLAG:
            self.counters.malformed += 1
            self.counters.reserved_flags += 1
            errors.append(IpcDecodeError(IpcErrorCode.RESERVED_FLAGS))
            return
        try:
            message_type = IpcMessageType(self._body[1])
        except ValueError:
            self.counters.malformed += 1
            self.counters.unknown_types += 1
            errors.append(IpcDecodeError(IpcErrorCode.UNKNOWN_TYPE))
            return
        frames.append(IpcFrame(message_type, bytes(self._body[2:]), flags))
        self.counters.frames_decoded += 1


def _validate_json_value(
    value: object, depth: int, max_depth: int, nodes: list[int], max_nodes: int
) -> None:
    nodes[0] += 1
    if nodes[0] > max_nodes or depth > max_depth:
        raise IpcCodecError(
            IpcErrorCode.INVALID_PAYLOAD,
            "IPC JSON payload exceeds structural bounds",
        )
    if value is None or type(value) in {bool, str}:
        return
    if type(value) is int:
        if not -(2**63) <= value <= 2**64 - 1:
            raise IpcCodecError(
                IpcErrorCode.INVALID_PAYLOAD, "IPC JSON integer is out of range"
            )
        return
    if type(value) is float:
        if not math.isfinite(value):
            raise IpcCodecError(
                IpcErrorCode.INVALID_PAYLOAD, "IPC JSON number must be finite"
            )
        return
    if isinstance(value, list):
        for item in value:
            _validate_json_value(item, depth + 1, max_depth, nodes, max_nodes)
        return
    if isinstance(value, dict):
        if not all(isinstance(key, str) for key in value):
            raise IpcCodecError(
                IpcErrorCode.INVALID_PAYLOAD,
                "IPC JSON object keys must be strings",
            )
        for item in value.values():
            _validate_json_value(item, depth + 1, max_depth, nodes, max_nodes)
        return
    raise IpcCodecError(
        IpcErrorCode.INVALID_PAYLOAD, "IPC payload must contain exact JSON values"
    )


def _validate_json_object(
    payload: object, *, max_depth: int = 64, max_nodes: int = 100_000
) -> dict[str, object]:
    if type(max_depth) is not int or type(max_nodes) is not int:
        raise TypeError("IPC JSON structural bounds must be integers")
    if max_depth <= 0 or max_nodes <= 0:
        raise IpcCodecError(
            IpcErrorCode.INVALID_PAYLOAD,
            "IPC JSON structural bounds must be positive",
        )
    if not isinstance(payload, dict):
        raise IpcCodecError(
            IpcErrorCode.INVALID_PAYLOAD, "IPC JSON payload must be an object"
        )
    schema = payload.get("$schema")
    if not isinstance(schema, str) or not schema:
        raise IpcCodecError(
            IpcErrorCode.INVALID_PAYLOAD,
            "IPC JSON payload requires a non-empty $schema",
        )
    _validate_json_value(payload, 0, max_depth, [0], max_nodes)
    return payload


def encode_ipc_json(
    payload: object, *, max_payload: int = DEFAULT_MAX_FRAME - 2
) -> bytes:
    if type(max_payload) is not int or max_payload < 0:
        raise ValueError("IPC JSON payload bound must be non-negative")
    selected = _validate_json_object(payload)
    try:
        encoded = json.dumps(
            selected,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as error:
        raise IpcCodecError(
            IpcErrorCode.INVALID_PAYLOAD, "IPC JSON payload cannot be serialized"
        ) from error
    if len(encoded) > max_payload:
        raise IpcCodecError(
            IpcErrorCode.OVERSIZE_FRAME, "IPC JSON payload exceeds its bound"
        )
    return encoded


def decode_ipc_json(
    payload: bytes, *, max_depth: int = 64, max_nodes: int = 100_000
) -> dict[str, object]:
    if not isinstance(payload, bytes):
        raise TypeError("IPC JSON decoder input must be bytes")
    try:
        decoded = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise IpcCodecError(
            IpcErrorCode.INVALID_PAYLOAD, "IPC JSON payload is malformed"
        ) from error
    return _validate_json_object(
        decoded, max_depth=max_depth, max_nodes=max_nodes
    )


def make_ipc_error_frame(error: IpcDecodeError) -> IpcFrame:
    if not isinstance(error, IpcDecodeError):
        raise TypeError("IPC error reply requires an IpcDecodeError")
    return IpcFrame(
        IpcMessageType.ERROR,
        encode_ipc_json(
            {
                "$schema": "avui.ipc.error/v1",
                "source": "transport",
                "kind": error.code.value,
                "message": "malformed IPC frame",
                "traceback_digest": None,
                "fatal": error.fatal,
            }
        ),
    )


class IpcCoalescing(str, Enum):
    NONE = "none"
    APPEND_CONCAT = "append-concat"
    LAST_VALUE = "last-value"


class IpcEnqueueResult(str, Enum):
    ACCEPTED = "accepted"
    COALESCED = "coalesced"
    BACKPRESSURE = "backpressure"


@dataclass(frozen=True, slots=True)
class IpcQueuedFrame:
    frame: IpcFrame
    coalescing: IpcCoalescing = IpcCoalescing.NONE
    key: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.frame, IpcFrame):
            raise TypeError("IPC queued item requires an IpcFrame")
        if not isinstance(self.coalescing, IpcCoalescing):
            raise TypeError("IPC coalescing policy must be typed")
        if not isinstance(self.key, str):
            raise TypeError("IPC coalescing key must be text")
        if self.coalescing is not IpcCoalescing.NONE and not self.key:
            raise ValueError("coalesced IPC frames require a key")


@dataclass(slots=True)
class IpcQueueCounters:
    accepted: int = 0
    coalesced: int = 0
    backpressure: int = 0
    dropped: int = 0


class IpcDeliveryQueue:
    __slots__ = ("_capacity", "_max_frame", "_queue", "counters")

    def __init__(
        self,
        capacity: int = DEFAULT_QUEUE_CAPACITY,
        max_frame: int = DEFAULT_MAX_FRAME,
    ) -> None:
        if (
            type(capacity) is not int
            or not 1 <= capacity <= MAX_QUEUE_CAPACITY
        ):
            raise ValueError("IPC queue capacity is out of range")
        _validate_max_frame(max_frame)
        self._capacity = capacity
        self._max_frame = max_frame
        self._queue: deque[IpcQueuedFrame] = deque()
        self.counters = IpcQueueCounters()

    @property
    def size(self) -> int:
        return len(self._queue)

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def full(self) -> bool:
        return len(self._queue) == self._capacity

    def enqueue(self, item: IpcQueuedFrame) -> IpcEnqueueResult:
        if not isinstance(item, IpcQueuedFrame):
            raise TypeError("IPC queue requires an IpcQueuedFrame")
        _validate_frame(item.frame, self._max_frame)
        if item.coalescing is not IpcCoalescing.NONE:
            for index in range(len(self._queue) - 1, -1, -1):
                candidate = self._queue[index]
                if (
                    candidate.coalescing is not item.coalescing
                    or candidate.key != item.key
                    or candidate.frame.message_type is not item.frame.message_type
                    or candidate.frame.flags != item.frame.flags
                ):
                    continue
                if item.coalescing is IpcCoalescing.LAST_VALUE:
                    self._queue[index] = item
                    self.counters.coalesced += 1
                    return IpcEnqueueResult.COALESCED
                combined = candidate.frame.payload + item.frame.payload
                if len(combined) <= self._max_frame - 2:
                    self._queue[index] = IpcQueuedFrame(
                        IpcFrame(
                            candidate.frame.message_type,
                            combined,
                            candidate.frame.flags,
                        ),
                        candidate.coalescing,
                        candidate.key,
                    )
                    self.counters.coalesced += 1
                    return IpcEnqueueResult.COALESCED
                break
        if len(self._queue) == self._capacity:
            self.counters.backpressure += 1
            return IpcEnqueueResult.BACKPRESSURE
        self._queue.append(item)
        self.counters.accepted += 1
        return IpcEnqueueResult.ACCEPTED

    def take(self) -> IpcQueuedFrame | None:
        return self._queue.popleft() if self._queue else None


__all__ = [
    "ABSOLUTE_MAX_FRAME",
    "COMPRESSED_FLAG",
    "DEFAULT_MAX_FRAME",
    "DEFAULT_QUEUE_CAPACITY",
    "MAX_QUEUE_CAPACITY",
    "IpcCodecError",
    "IpcCoalescing",
    "IpcDecodeBatch",
    "IpcDecodeError",
    "IpcDecoderCounters",
    "IpcDeliveryQueue",
    "IpcEnqueueResult",
    "IpcErrorCode",
    "IpcFrame",
    "IpcFrameDecoder",
    "IpcMessageType",
    "IpcQueueCounters",
    "IpcQueuedFrame",
    "decode_ipc_json",
    "encode_ipc_frame",
    "encode_ipc_json",
    "make_ipc_error_frame",
]
