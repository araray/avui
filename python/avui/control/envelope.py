"""Strict, bounded ``avui.control/v1`` operation-envelope codec."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from enum import Enum
import json
import math
from types import MappingProxyType
from typing import Final, Mapping, Never, cast

from avui.core import AddressError, canonicalize_address, parse_address
from avui.errors import ProtocolError

from .capabilities import CONTROL_ENVELOPE, DEFAULT_MAX_ENVELOPE_BYTES
from .operation_catalog import OperationDescriptor, operation_catalog

_MAX_JSON_DEPTH: Final = 64
_MAX_JSON_NODES: Final = 100_000
_MAX_TEXT_CHARACTERS: Final = 256
_MAX_TARGET_CHARACTERS: Final = 4096
_MAX_INT64: Final = 2**63 - 1
_MAX_UINT64: Final = 2**64 - 1


class ControlErrorCode(str, Enum):
    ADDRESS_UNRESOLVABLE = "address.unresolvable"
    CAPABILITY_DENIED = "capability.denied"
    CONSENT_REQUIRED = "consent.required"
    CONSENT_DENIED = "consent.denied"
    SESSION_NOT_ACTIVE = "session.not-active"
    OPERATION_TIMEOUT = "operation.timeout"
    OPERATION_CANCELLED = "operation.cancelled"
    VALIDATION_FAILED = "validation.failed"
    UNSUPPORTED_VERSION = "envelope.unsupported-version"
    ACTION_STALE = "action.stale"
    CONFIG_RELOAD_FAILED = "config.reload.failed"


class ControlEnvelopeError(ProtocolError):
    """A control envelope is malformed, unsupported, or inadmissible."""

    def __init__(self, code: ControlErrorCode, message: str) -> None:
        if not isinstance(code, ControlErrorCode):
            raise TypeError("control error code must be a ControlErrorCode")
        super().__init__(message, code=code.value)
        self.code = code


def _fail(code: ControlErrorCode, message: str) -> Never:
    raise ControlEnvelopeError(code, message)


def _text(value: object, field: str, *, maximum: int = _MAX_TEXT_CHARACTERS) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        _fail(ControlErrorCode.VALIDATION_FAILED, f"{field} must be non-empty text")
    if len(value) > maximum:
        _fail(
            ControlErrorCode.VALIDATION_FAILED,
            f"{field} exceeds {maximum} characters",
        )
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeError as error:
        raise ControlEnvelopeError(
            ControlErrorCode.VALIDATION_FAILED,
            f"{field} must be valid Unicode",
        ) from error
    return value


def _validate_json(
    value: object,
    depth: int = 0,
    nodes: list[int] | None = None,
) -> None:
    selected_nodes = [0] if nodes is None else nodes
    selected_nodes[0] += 1
    if depth > _MAX_JSON_DEPTH or selected_nodes[0] > _MAX_JSON_NODES:
        _fail(ControlErrorCode.VALIDATION_FAILED, "envelope JSON exceeds bounds")
    if value is None or type(value) in {bool, str}:
        if isinstance(value, str):
            try:
                value.encode("utf-8", errors="strict")
            except UnicodeError as error:
                raise ControlEnvelopeError(
                    ControlErrorCode.VALIDATION_FAILED,
                    "envelope JSON contains invalid Unicode",
                ) from error
        return
    if type(value) is int:
        if not -_MAX_INT64 - 1 <= value <= _MAX_UINT64:
            _fail(ControlErrorCode.VALIDATION_FAILED, "JSON integer is out of range")
        return
    if type(value) is float:
        if not math.isfinite(value):
            _fail(ControlErrorCode.VALIDATION_FAILED, "JSON number must be finite")
        return
    if isinstance(value, list):
        for item in value:
            _validate_json(item, depth + 1, selected_nodes)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                _fail(
                    ControlErrorCode.VALIDATION_FAILED,
                    "JSON object keys must be strings",
                )
            _validate_json(item, depth + 1, selected_nodes)
        return
    _fail(ControlErrorCode.VALIDATION_FAILED, "value is outside the JSON domain")


def _freeze_json(value: object) -> object:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze_json(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze_json(item) for item in value)
    return value


def _thaw_json(value: object) -> object:
    if isinstance(value, Mapping):
        return {key: _thaw_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_json(item) for item in value]
    return deepcopy(value)


def _optional_text(value: object, field: str) -> str | None:
    return None if value is None else _text(value, field)


@dataclass(frozen=True, slots=True)
class ControlEnvelope:
    id: str
    method: str
    target: str
    arguments: Mapping[str, object]
    trace_id: str
    capability_token: str | None = None
    session_id: str | None = None
    timeout_ms: int | None = None
    cancellation_token: str | None = None
    idempotency_key: str | None = None

    def __post_init__(self) -> None:
        identifier = _text(self.id, "id")
        method = _text(self.method, "method")
        try:
            descriptor = operation_catalog().descriptor(method)
        except ValueError as error:
            raise ControlEnvelopeError(
                ControlErrorCode.VALIDATION_FAILED,
                f"unknown control operation {method!r}",
            ) from error
        target = _text(self.target, "target", maximum=_MAX_TARGET_CHARACTERS)
        try:
            parsed_target = parse_address(target)
            target = canonicalize_address(target)
        except (AddressError, TypeError) as error:
            raise ControlEnvelopeError(
                ControlErrorCode.ADDRESS_UNRESOLVABLE,
                f"control target is not a valid avui address: {target}",
            ) from error
        if not descriptor.admits_target(parsed_target.object_class):
            _fail(
                ControlErrorCode.VALIDATION_FAILED,
                f"operation {method!r} does not admit target class "
                f"{parsed_target.object_class!r}",
            )
        if not isinstance(self.arguments, Mapping):
            _fail(ControlErrorCode.VALIDATION_FAILED, "arguments must be an object")
        selected_arguments = deepcopy(dict(self.arguments))
        _validate_json(selected_arguments)
        capability_token = _optional_text(self.capability_token, "capabilityToken")
        if method not in {"inspect", "list"} and capability_token is None:
            _fail(
                ControlErrorCode.CAPABILITY_DENIED,
                f"operation {method!r} requires a capability token",
            )
        timeout_ms = self.timeout_ms
        if timeout_ms is not None:
            if type(timeout_ms) is not int or not 500 <= timeout_ms <= 300_000:
                _fail(
                    ControlErrorCode.VALIDATION_FAILED,
                    "timeoutMs must be an integer in [500, 300000]",
                )
            timeout_ms = descriptor.timeout.clamp(timeout_ms)
        object.__setattr__(self, "id", identifier)
        object.__setattr__(self, "method", method)
        object.__setattr__(self, "target", target)
        object.__setattr__(
            self,
            "arguments",
            cast(Mapping[str, object], _freeze_json(selected_arguments)),
        )
        object.__setattr__(self, "trace_id", _text(self.trace_id, "traceId"))
        object.__setattr__(self, "capability_token", capability_token)
        object.__setattr__(
            self, "session_id", _optional_text(self.session_id, "sessionId")
        )
        object.__setattr__(self, "timeout_ms", timeout_ms)
        object.__setattr__(
            self,
            "cancellation_token",
            _optional_text(self.cancellation_token, "cancellationToken"),
        )
        object.__setattr__(
            self,
            "idempotency_key",
            _optional_text(self.idempotency_key, "idempotencyKey"),
        )

    @property
    def descriptor(self) -> OperationDescriptor:
        return operation_catalog().descriptor(self.method)

    @property
    def effective_timeout_ms(self) -> int:
        return (
            self.descriptor.timeout.default_ms
            if self.timeout_ms is None
            else self.timeout_ms
        )

    def to_json(self) -> dict[str, object]:
        document: dict[str, object] = {
            "envelope": CONTROL_ENVELOPE,
            "id": self.id,
            "method": self.method,
            "target": self.target,
            "arguments": _thaw_json(self.arguments),
            "traceId": self.trace_id,
        }
        for key, value in (
            ("capabilityToken", self.capability_token),
            ("sessionId", self.session_id),
            ("timeoutMs", self.timeout_ms),
            ("cancellationToken", self.cancellation_token),
            ("idempotencyKey", self.idempotency_key),
        ):
            if value is not None:
                document[key] = value
        return document

    @classmethod
    def from_json(cls, value: object) -> ControlEnvelope:
        if not isinstance(value, dict):
            _fail(ControlErrorCode.VALIDATION_FAILED, "envelope must be an object")
        _validate_json(value)
        if value.get("envelope") != CONTROL_ENVELOPE:
            _fail(
                ControlErrorCode.UNSUPPORTED_VERSION,
                f"unsupported envelope; supported versions: {CONTROL_ENVELOPE}",
            )
        required = {"id", "method", "target", "arguments", "traceId"}
        if not required.issubset(value):
            missing = sorted(required.difference(value))
            _fail(
                ControlErrorCode.VALIDATION_FAILED,
                f"envelope is missing required field {missing[0]!r}",
            )
        arguments = value["arguments"]
        if not isinstance(arguments, dict):
            _fail(ControlErrorCode.VALIDATION_FAILED, "arguments must be an object")
        timeout = value.get("timeoutMs")
        if timeout is not None and type(timeout) is not int:
            _fail(ControlErrorCode.VALIDATION_FAILED, "timeoutMs must be an integer")
        return cls(
            id=_text(value["id"], "id"),
            method=_text(value["method"], "method"),
            target=_text(value["target"], "target", maximum=_MAX_TARGET_CHARACTERS),
            arguments=arguments,
            trace_id=_text(value["traceId"], "traceId"),
            capability_token=_optional_text(
                value.get("capabilityToken"), "capabilityToken"
            ),
            session_id=_optional_text(value.get("sessionId"), "sessionId"),
            timeout_ms=timeout,
            cancellation_token=_optional_text(
                value.get("cancellationToken"), "cancellationToken"
            ),
            idempotency_key=_optional_text(
                value.get("idempotencyKey"), "idempotencyKey"
            ),
        )


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            _fail(
                ControlErrorCode.VALIDATION_FAILED,
                f"envelope JSON contains duplicate key {key!r}",
            )
        result[key] = value
    return result


def _reject_nonfinite(spelling: str) -> Never:
    _fail(
        ControlErrorCode.VALIDATION_FAILED,
        f"envelope JSON contains non-finite number {spelling}",
    )


def decode_control_envelope(
    payload: str | bytes,
    *,
    max_bytes: int = DEFAULT_MAX_ENVELOPE_BYTES,
) -> ControlEnvelope:
    """Reject oversize input before parsing, then decode one envelope."""

    if type(max_bytes) is not int or max_bytes < 1024:
        raise ValueError("max_bytes must be an integer of at least 1024")
    try:
        octets = payload.encode("utf-8", errors="strict") if isinstance(payload, str) else bytes(payload)
    except (TypeError, UnicodeError) as error:
        raise ControlEnvelopeError(
            ControlErrorCode.VALIDATION_FAILED,
            "envelope is not valid UTF-8 JSON",
        ) from error
    if len(octets) > max_bytes:
        _fail(
            ControlErrorCode.VALIDATION_FAILED,
            f"envelope size {len(octets)} exceeds ceiling {max_bytes}",
        )
    try:
        text = octets.decode("utf-8", errors="strict")
        value = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_nonfinite,
        )
    except ControlEnvelopeError:
        raise
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ControlEnvelopeError(
            ControlErrorCode.VALIDATION_FAILED,
            "envelope is not valid UTF-8 JSON",
        ) from error
    return ControlEnvelope.from_json(value)


def encode_control_envelope(
    envelope: ControlEnvelope,
    *,
    max_bytes: int = DEFAULT_MAX_ENVELOPE_BYTES,
) -> bytes:
    """Encode one canonical compact envelope under the configured ceiling."""

    if not isinstance(envelope, ControlEnvelope):
        raise TypeError("envelope must be a ControlEnvelope")
    if type(max_bytes) is not int or max_bytes < 1024:
        raise ValueError("max_bytes must be an integer of at least 1024")
    try:
        payload = json.dumps(
            envelope.to_json(),
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as error:
        raise ControlEnvelopeError(
            ControlErrorCode.VALIDATION_FAILED,
            "envelope cannot be serialized as JSON",
        ) from error
    if len(payload) > max_bytes:
        _fail(
            ControlErrorCode.VALIDATION_FAILED,
            f"envelope size {len(payload)} exceeds ceiling {max_bytes}",
        )
    return payload
