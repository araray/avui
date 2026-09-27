"""Bounded Schema 4.1 framed-envelope transport primitives."""

from __future__ import annotations

from collections import deque
from copy import deepcopy
from dataclasses import dataclass, field
from enum import Enum, IntEnum
import json
import math
import re
from types import MappingProxyType
from typing import Final, Mapping
import zlib

from avui.errors import ProtocolError


DEFAULT_MAX_FRAME: Final = 32 * 1024 * 1024
ABSOLUTE_MAX_FRAME: Final = 0xFFFF_FFFF
DEFAULT_QUEUE_CAPACITY: Final = 256
MAX_QUEUE_CAPACITY: Final = 65_536
COMPRESSED_FLAG: Final = 0x01
_PROTOCOL: Final = re.compile(r"([0-9]{1,5})\.([0-9]{1,5})")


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


class IpcCodecError(ProtocolError):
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


class IpcVmRequestReason(str, Enum):
    DESYNC = "desync"
    REVIVE = "revive"
    RESIZE = "resize"


_VM_OPERATIONS: Final = frozenset(
    {"append", "replace", "upsert", "evict", "set", "index", "meta"}
)


def _vm_token(value: object, field: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or "\x00" in value
        or len(value.encode("utf-8")) > 256
    ):
        raise IpcCodecError(
            IpcErrorCode.INVALID_PAYLOAD,
            f"IPC View-model {field} must be bounded text",
        )
    return value


def _vm_revision(value: object, field: str) -> int:
    if type(value) is not int or not 0 <= value <= 2**64 - 1:
        raise IpcCodecError(
            IpcErrorCode.INVALID_PAYLOAD,
            f"IPC View-model {field} must be uint64",
        )
    return value


def _canonical_json_value(value: object) -> bytes:
    _validate_json_value(value, 0, 64, [0], 100_000)
    try:
        return json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as error:
        raise IpcCodecError(
            IpcErrorCode.INVALID_PAYLOAD,
            "IPC View-model value cannot be serialized",
        ) from error


def ipc_view_model_crc32(model: object) -> int:
    """Return the Schema 4.1 CRC32 over canonical exact JSON bytes."""

    return zlib.crc32(_canonical_json_value(model)) & 0xFFFF_FFFF


@dataclass(frozen=True, slots=True)
class IpcVmFull:
    view_id: str
    component: str
    revision: int
    model: object
    crc32: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "view_id", _vm_token(self.view_id, "View ID"))
        object.__setattr__(
            self, "component", _vm_token(self.component, "component")
        )
        object.__setattr__(
            self, "revision", _vm_revision(self.revision, "revision")
        )
        selected_model = deepcopy(self.model)
        expected = ipc_view_model_crc32(selected_model)
        if type(self.crc32) is not int or self.crc32 != expected:
            raise IpcCodecError(
                IpcErrorCode.INVALID_PAYLOAD,
                "IPC VM_FULL CRC32 mismatch",
            )
        object.__setattr__(self, "model", selected_model)


@dataclass(frozen=True, slots=True)
class IpcVmDelta:
    view_id: str
    component: str
    base_revision: int
    operations: tuple[Mapping[str, object], ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "view_id", _vm_token(self.view_id, "View ID"))
        object.__setattr__(
            self, "component", _vm_token(self.component, "component")
        )
        base_revision = _vm_revision(self.base_revision, "base revision")
        if base_revision == 2**64 - 1:
            raise IpcCodecError(
                IpcErrorCode.INVALID_PAYLOAD,
                "IPC VM_DELTA revision would overflow",
            )
        if not isinstance(self.operations, tuple) or not self.operations:
            raise IpcCodecError(
                IpcErrorCode.INVALID_PAYLOAD,
                "IPC VM_DELTA operations must be a non-empty tuple",
            )
        copied_operations: list[dict[str, object]] = []
        for operation in self.operations:
            if not isinstance(operation, Mapping):
                raise IpcCodecError(
                    IpcErrorCode.INVALID_PAYLOAD,
                    "IPC VM_DELTA operation must be an object",
                )
            copied = deepcopy(dict(operation))
            if copied.get("op") not in _VM_OPERATIONS:
                raise IpcCodecError(
                    IpcErrorCode.INVALID_PAYLOAD,
                    "IPC VM_DELTA operation name is invalid",
                )
            copied_operations.append(copied)
        _validate_json_value(copied_operations, 0, 64, [0], 100_000)
        selected = tuple(
            MappingProxyType(operation) for operation in copied_operations
        )
        object.__setattr__(self, "base_revision", base_revision)
        object.__setattr__(self, "operations", selected)

    @property
    def revision(self) -> int:
        return self.base_revision + 1


@dataclass(frozen=True, slots=True)
class IpcVmRequest:
    view_id: str
    component: str
    reason: IpcVmRequestReason

    def __post_init__(self) -> None:
        object.__setattr__(self, "view_id", _vm_token(self.view_id, "View ID"))
        object.__setattr__(
            self, "component", _vm_token(self.component, "component")
        )
        if not isinstance(self.reason, IpcVmRequestReason):
            raise IpcCodecError(
                IpcErrorCode.INVALID_PAYLOAD,
                "IPC VM_REQUEST reason must be typed",
            )


def make_ipc_vm_full(
    view_id: str, component: str, revision: int, model: object
) -> IpcVmFull:
    selected = deepcopy(model)
    return IpcVmFull(
        view_id,
        component,
        revision,
        selected,
        ipc_view_model_crc32(selected),
    )


def ipc_vm_full_to_json(value: IpcVmFull) -> dict[str, object]:
    if not isinstance(value, IpcVmFull):
        raise TypeError("VM_FULL encoder requires IpcVmFull")
    return {
        "$schema": "avui.ipc.vm-full/v1",
        "view": value.view_id,
        "component": value.component,
        "revision": value.revision,
        "model": deepcopy(value.model),
        "crc32": value.crc32,
    }


def ipc_vm_full_from_json(payload: object) -> IpcVmFull:
    selected = _validate_json_object(payload)
    if set(selected) != {
        "$schema",
        "view",
        "component",
        "revision",
        "model",
        "crc32",
    } or selected["$schema"] != "avui.ipc.vm-full/v1":
        raise IpcCodecError(
            IpcErrorCode.INVALID_PAYLOAD, "invalid VM_FULL payload"
        )
    return IpcVmFull(
        _vm_token(selected["view"], "View ID"),
        _vm_token(selected["component"], "component"),
        _vm_revision(selected["revision"], "revision"),
        selected["model"],
        _vm_revision(selected["crc32"], "CRC32"),
    )


def ipc_vm_delta_to_json(value: IpcVmDelta) -> dict[str, object]:
    if not isinstance(value, IpcVmDelta):
        raise TypeError("VM_DELTA encoder requires IpcVmDelta")
    return {
        "$schema": "avui.ipc.vm-delta/v1",
        "view": value.view_id,
        "component": value.component,
        "base_revision": value.base_revision,
        "operations": [dict(operation) for operation in value.operations],
    }


def ipc_vm_delta_from_json(payload: object) -> IpcVmDelta:
    selected = _validate_json_object(payload)
    if set(selected) != {
        "$schema",
        "view",
        "component",
        "base_revision",
        "operations",
    } or selected["$schema"] != "avui.ipc.vm-delta/v1":
        raise IpcCodecError(
            IpcErrorCode.INVALID_PAYLOAD, "invalid VM_DELTA payload"
        )
    operations = selected["operations"]
    if not isinstance(operations, list):
        raise IpcCodecError(
            IpcErrorCode.INVALID_PAYLOAD,
            "VM_DELTA operations must be an array",
        )
    parsed_operations: list[Mapping[str, object]] = []
    for operation in operations:
        if not isinstance(operation, dict):
            raise IpcCodecError(
                IpcErrorCode.INVALID_PAYLOAD,
                "VM_DELTA operation must be an object",
            )
        parsed_operations.append(operation)
    return IpcVmDelta(
        _vm_token(selected["view"], "View ID"),
        _vm_token(selected["component"], "component"),
        _vm_revision(selected["base_revision"], "base revision"),
        tuple(parsed_operations),
    )


def ipc_vm_request_to_json(value: IpcVmRequest) -> dict[str, object]:
    if not isinstance(value, IpcVmRequest):
        raise TypeError("VM_REQUEST encoder requires IpcVmRequest")
    return {
        "$schema": "avui.ipc.vm-request/v1",
        "view": value.view_id,
        "component": value.component,
        "reason": value.reason.value,
    }


def ipc_vm_request_from_json(payload: object) -> IpcVmRequest:
    selected = _validate_json_object(payload)
    if set(selected) != {"$schema", "view", "component", "reason"} or selected[
        "$schema"
    ] != "avui.ipc.vm-request/v1":
        raise IpcCodecError(
            IpcErrorCode.INVALID_PAYLOAD, "invalid VM_REQUEST payload"
        )
    try:
        reason = IpcVmRequestReason(selected["reason"])
    except (TypeError, ValueError) as error:
        raise IpcCodecError(
            IpcErrorCode.INVALID_PAYLOAD, "invalid VM_REQUEST reason"
        ) from error
    return IpcVmRequest(
        _vm_token(selected["view"], "View ID"),
        _vm_token(selected["component"], "component"),
        reason,
    )


@dataclass(frozen=True, slots=True, order=True)
class IpcProtocolVersion:
    major: int = 1
    minor: int = 0

    def __post_init__(self) -> None:
        if (
            type(self.major) is not int
            or type(self.minor) is not int
            or not 0 <= self.major <= 0xFFFF
            or not 0 <= self.minor <= 0xFFFF
        ):
            raise ValueError("IPC protocol components must be uint16 values")

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}"

    @classmethod
    def parse(cls, value: str) -> IpcProtocolVersion:
        if not isinstance(value, str):
            raise TypeError("IPC protocol version must be text")
        matched = _PROTOCOL.fullmatch(value)
        if matched is None:
            raise ValueError("IPC protocol version must be major.minor")
        return cls(int(matched.group(1)), int(matched.group(2)))


class IpcPeerRole(str, Enum):
    VIEW_WORKER = "view-worker"
    PROVIDER_WORKER = "provider-worker"
    HOST_CLIENT = "host-client"


class IpcPayloadCodec(str, Enum):
    MESSAGEPACK = "messagepack"
    CBOR = "cbor"
    JSON = "json"


def _validate_token(value: object, field: str, max_bytes: int) -> str:
    if (
        not isinstance(value, str)
        or not value
        or "\x00" in value
        or len(value.encode("utf-8")) > max_bytes
    ):
        raise IpcHandshakeError(
            IpcHandshakeErrorCode.INVALID_PAYLOAD,
            f"IPC {field} must be non-empty bounded text",
        )
    return value


def _validate_capabilities(capabilities: object) -> tuple[str, ...]:
    if not isinstance(capabilities, (list, tuple)) or len(capabilities) > 256:
        raise IpcHandshakeError(
            IpcHandshakeErrorCode.INVALID_PAYLOAD,
            "IPC capabilities must contain at most 256 entries",
        )
    selected = tuple(
        _validate_token(capability, "capability", 128)
        for capability in capabilities
    )
    if len(set(selected)) != len(selected):
        raise IpcHandshakeError(
            IpcHandshakeErrorCode.INVALID_PAYLOAD,
            "IPC capabilities must be unique",
        )
    return selected


@dataclass(frozen=True, slots=True)
class IpcHello:
    role: IpcPeerRole
    peer_id: str
    pid: int
    protocol: IpcProtocolVersion = IpcProtocolVersion()
    capabilities: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.role, IpcPeerRole):
            raise TypeError("IPC HELLO role must be typed")
        object.__setattr__(
            self, "peer_id", _validate_token(self.peer_id, "peer_id", 256)
        )
        if type(self.pid) is not int or self.pid <= 0:
            raise IpcHandshakeError(
                IpcHandshakeErrorCode.INVALID_PAYLOAD,
                "IPC HELLO pid must be positive",
            )
        if not isinstance(self.protocol, IpcProtocolVersion):
            raise TypeError("IPC HELLO protocol must be typed")
        object.__setattr__(
            self, "capabilities", _validate_capabilities(self.capabilities)
        )


@dataclass(frozen=True, slots=True)
class IpcWelcome:
    protocol: IpcProtocolVersion
    codec: IpcPayloadCodec
    compression: bool
    run_id: str
    view_spec: Mapping[str, object]
    config_subset: Mapping[str, object]
    theme_digest: str
    capabilities: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.protocol, IpcProtocolVersion):
            raise TypeError("IPC WELCOME protocol must be typed")
        if not isinstance(self.codec, IpcPayloadCodec):
            raise TypeError("IPC WELCOME codec must be typed")
        if type(self.compression) is not bool:
            raise TypeError("IPC WELCOME compression must be boolean")
        object.__setattr__(
            self, "run_id", _validate_token(self.run_id, "run_id", 256)
        )
        object.__setattr__(
            self,
            "theme_digest",
            _validate_token(self.theme_digest, "theme_digest", 512),
        )
        selected_view = _handshake_object(self.view_spec, "view_spec")
        selected_config = _handshake_object(self.config_subset, "config_subset")
        object.__setattr__(self, "view_spec", MappingProxyType(selected_view))
        object.__setattr__(
            self, "config_subset", MappingProxyType(selected_config)
        )
        object.__setattr__(
            self, "capabilities", _validate_capabilities(self.capabilities)
        )


class IpcHandshakeErrorCode(str, Enum):
    INVALID_PAYLOAD = "invalid-payload"
    MAJOR_MISMATCH = "major-mismatch"
    NO_COMMON_CODEC = "no-common-codec"


class IpcHandshakeError(ProtocolError):
    def __init__(self, code: IpcHandshakeErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class IpcHandshakeConfig:
    run_id: str
    theme_digest: str
    protocol: IpcProtocolVersion = IpcProtocolVersion()
    codecs: tuple[IpcPayloadCodec, ...] = (IpcPayloadCodec.JSON,)
    capabilities: tuple[str, ...] = ()
    capability_min_minor: Mapping[str, int] = field(
        default_factory=lambda: MappingProxyType({})
    )
    compression: bool = False
    view_spec: Mapping[str, object] = field(
        default_factory=lambda: MappingProxyType({})
    )
    config_subset: Mapping[str, object] = field(
        default_factory=lambda: MappingProxyType({})
    )

    def __post_init__(self) -> None:
        if not isinstance(self.protocol, IpcProtocolVersion):
            raise TypeError("IPC handshake protocol must be typed")
        selected_codecs = tuple(self.codecs)
        if not selected_codecs or any(
            not isinstance(codec, IpcPayloadCodec)
            or codec is not IpcPayloadCodec.JSON
            for codec in selected_codecs
        ):
            raise IpcHandshakeError(
                IpcHandshakeErrorCode.NO_COMMON_CODEC,
                "IPC runtime must enable an implemented safe codec",
            )
        if len(set(selected_codecs)) != len(selected_codecs):
            raise IpcHandshakeError(
                IpcHandshakeErrorCode.INVALID_PAYLOAD,
                "IPC enabled codecs must be unique",
            )
        if type(self.compression) is not bool:
            raise TypeError("IPC compression availability must be boolean")
        selected_capabilities = _validate_capabilities(self.capabilities)
        minimums: dict[str, int] = {}
        for capability, minor in self.capability_min_minor.items():
            selected = _validate_token(capability, "capability", 128)
            if type(minor) is not int or not 0 <= minor <= 0xFFFF:
                raise IpcHandshakeError(
                    IpcHandshakeErrorCode.INVALID_PAYLOAD,
                    "IPC capability minimum minor must be uint16",
                )
            minimums[selected] = minor
        object.__setattr__(self, "codecs", selected_codecs)
        object.__setattr__(self, "capabilities", selected_capabilities)
        object.__setattr__(
            self, "capability_min_minor", MappingProxyType(minimums)
        )
        object.__setattr__(
            self, "run_id", _validate_token(self.run_id, "run_id", 256)
        )
        object.__setattr__(
            self,
            "theme_digest",
            _validate_token(self.theme_digest, "theme_digest", 512),
        )
        object.__setattr__(
            self,
            "view_spec",
            MappingProxyType(_handshake_object(self.view_spec, "view_spec")),
        )
        object.__setattr__(
            self,
            "config_subset",
            MappingProxyType(
                _handshake_object(self.config_subset, "config_subset")
            ),
        )


def _handshake_object(value: object, field: str) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise IpcHandshakeError(
            IpcHandshakeErrorCode.INVALID_PAYLOAD,
            f"IPC {field} must be an object",
        )
    selected = deepcopy(dict(value))
    _validate_json_value(selected, 0, 64, [0], 100_000)
    return selected


def ipc_hello_to_json(hello: IpcHello) -> dict[str, object]:
    if not isinstance(hello, IpcHello):
        raise TypeError("IPC HELLO encoder requires an IpcHello")
    return {
        "$schema": "avui.ipc.hello/v1",
        "role": hello.role.value,
        "peer_id": hello.peer_id,
        "pid": hello.pid,
        "protocol": str(hello.protocol),
        "capabilities": list(hello.capabilities),
    }


def ipc_hello_from_json(payload: object) -> IpcHello:
    expected = {
        "$schema",
        "role",
        "peer_id",
        "pid",
        "protocol",
        "capabilities",
    }
    if not isinstance(payload, dict) or set(payload) != expected:
        raise IpcHandshakeError(
            IpcHandshakeErrorCode.INVALID_PAYLOAD,
            "IPC HELLO payload shape is invalid",
        )
    if payload["$schema"] != "avui.ipc.hello/v1":
        raise IpcHandshakeError(
            IpcHandshakeErrorCode.INVALID_PAYLOAD,
            "IPC HELLO schema is unsupported",
        )
    try:
        role = IpcPeerRole(payload["role"])
        protocol = IpcProtocolVersion.parse(payload["protocol"])
    except (TypeError, ValueError) as error:
        raise IpcHandshakeError(
            IpcHandshakeErrorCode.INVALID_PAYLOAD,
            "IPC HELLO role or protocol is invalid",
        ) from error
    capabilities = _validate_capabilities(payload["capabilities"])
    return IpcHello(role, payload["peer_id"], payload["pid"], protocol, capabilities)


def ipc_welcome_to_json(welcome: IpcWelcome) -> dict[str, object]:
    if not isinstance(welcome, IpcWelcome):
        raise TypeError("IPC WELCOME encoder requires an IpcWelcome")
    return {
        "$schema": "avui.ipc.welcome/v1",
        "protocol": str(welcome.protocol),
        "codec": welcome.codec.value,
        "compression": welcome.compression,
        "run_id": welcome.run_id,
        "view_spec": dict(welcome.view_spec),
        "config_subset": dict(welcome.config_subset),
        "theme_digest": welcome.theme_digest,
        "capabilities": list(welcome.capabilities),
    }


def ipc_welcome_from_json(payload: object) -> IpcWelcome:
    expected = {
        "$schema",
        "protocol",
        "codec",
        "compression",
        "run_id",
        "view_spec",
        "config_subset",
        "theme_digest",
        "capabilities",
    }
    if not isinstance(payload, dict) or set(payload) != expected:
        raise IpcHandshakeError(
            IpcHandshakeErrorCode.INVALID_PAYLOAD,
            "IPC WELCOME payload shape is invalid",
        )
    if payload["$schema"] != "avui.ipc.welcome/v1":
        raise IpcHandshakeError(
            IpcHandshakeErrorCode.INVALID_PAYLOAD,
            "IPC WELCOME schema is unsupported",
        )
    try:
        protocol = IpcProtocolVersion.parse(payload["protocol"])
        codec = IpcPayloadCodec(payload["codec"])
    except (TypeError, ValueError) as error:
        raise IpcHandshakeError(
            IpcHandshakeErrorCode.INVALID_PAYLOAD,
            "IPC WELCOME protocol or codec is invalid",
        ) from error
    return IpcWelcome(
        protocol,
        codec,
        payload["compression"],
        payload["run_id"],
        payload["view_spec"],
        payload["config_subset"],
        payload["theme_digest"],
        _validate_capabilities(payload["capabilities"]),
    )


def negotiate_ipc_hello(
    hello: IpcHello, config: IpcHandshakeConfig
) -> IpcWelcome:
    if not isinstance(hello, IpcHello) or not isinstance(
        config, IpcHandshakeConfig
    ):
        raise TypeError("IPC negotiation requires typed HELLO and configuration")
    if hello.protocol.major != config.protocol.major:
        raise IpcHandshakeError(
            IpcHandshakeErrorCode.MAJOR_MISMATCH,
            "IPC protocol major versions do not match",
        )
    selected_codec = next(
        (
            codec
            for codec in config.codecs
            if f"codec:{codec.value}" in hello.capabilities
        ),
        None,
    )
    if selected_codec is None:
        raise IpcHandshakeError(
            IpcHandshakeErrorCode.NO_COMMON_CODEC,
            "IPC peers share no safe payload codec",
        )
    accepted_minor = min(hello.protocol.minor, config.protocol.minor)
    enabled = sorted(
        capability
        for capability in config.capabilities
        if capability in hello.capabilities
        and config.capability_min_minor.get(capability, 0) <= accepted_minor
    )
    selected_capability = f"codec:{selected_codec.value}"
    if selected_capability not in enabled:
        enabled.append(selected_capability)
        enabled.sort()
    compression = config.compression and "compression:zstd" in enabled
    return IpcWelcome(
        IpcProtocolVersion(config.protocol.major, accepted_minor),
        selected_codec,
        compression,
        config.run_id,
        config.view_spec,
        config.config_subset,
        config.theme_digest,
        tuple(enabled),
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
    "IpcHandshakeConfig",
    "IpcHandshakeError",
    "IpcHandshakeErrorCode",
    "IpcHello",
    "IpcMessageType",
    "IpcPayloadCodec",
    "IpcPeerRole",
    "IpcProtocolVersion",
    "IpcQueueCounters",
    "IpcQueuedFrame",
    "IpcWelcome",
    "decode_ipc_json",
    "encode_ipc_frame",
    "encode_ipc_json",
    "make_ipc_error_frame",
    "ipc_hello_from_json",
    "ipc_hello_to_json",
    "ipc_welcome_from_json",
    "ipc_welcome_to_json",
    "negotiate_ipc_hello",
]
