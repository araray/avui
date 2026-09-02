"""Opt-in stable-ID persistence capture and sensitivity enforcement."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from avui.core import PersistenceField, Sensitivity
from avui.core.persistence import JsonValue, exact_json_value
from avui.errors import PersistenceError

from .snapshot import SnapshotSection


class CaptureErrorCode(str, Enum):
    INVALID_DECLARATION = "invalid-declaration"
    INVALID_VALUE = "invalid-value"
    REDACTOR_REQUIRED = "redactor-required"
    SECRET_VALUE = "secret-value"
    DUPLICATE_STABLE_ID = "duplicate-stable-id"


class CaptureError(PersistenceError):
    """Declared state could not be safely projected into a snapshot."""

    def __init__(self, code: CaptureErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class CaptureContext:
    stable_id: str
    field: PersistenceField


@dataclass(frozen=True, slots=True)
class RedactionResult:
    """A sensitive value is either retained in safe form or excluded."""

    excluded: bool
    value: JsonValue = None

    @classmethod
    def keep(cls, value: object) -> RedactionResult:
        return cls(False, exact_json_value(value, context="redacted persistence value"))

    @classmethod
    def exclude(cls) -> RedactionResult:
        return cls(True)


Redactor = Callable[[CaptureContext, JsonValue], RedactionResult]


@dataclass(frozen=True, slots=True)
class PersistenceObject:
    """Current declared values for exactly one stable object identity."""

    stable_id: str
    declarations: tuple[PersistenceField, ...]
    values: Mapping[str, object]

    def __post_init__(self) -> None:
        if (
            not isinstance(self.stable_id, str)
            or not self.stable_id
            or "\x00" in self.stable_id
            or len(self.stable_id.encode("utf-8")) > 256
        ):
            raise CaptureError(
                CaptureErrorCode.INVALID_DECLARATION,
                "persistence object stable ID must be non-empty bounded text",
            )
        if not isinstance(self.declarations, tuple) or any(
            not isinstance(item, PersistenceField) for item in self.declarations
        ):
            raise TypeError("persistence declarations must be a tuple of fields")
        if not isinstance(self.values, Mapping) or any(
            not isinstance(key, str) for key in self.values
        ):
            raise TypeError("persistence values must be a string-keyed mapping")
        object.__setattr__(self, "values", MappingProxyType(dict(self.values)))


def _matches_type(value: JsonValue, declared_type: str) -> bool:
    if declared_type not in {
        "string",
        "integer",
        "number",
        "boolean",
        "object",
        "array",
        "null",
        "float",
        "session-id",
        "string-ring",
        "layout-state",
        "column-widths",
    }:
        raise CaptureError(
            CaptureErrorCode.INVALID_DECLARATION,
            f"persistence field has unsupported declared type {declared_type!r}",
        )
    # Null is the common "not yet available" sentinel for declared fields;
    # the recovered examples use it for session IDs, layout state, cursor keys,
    # and composer drafts.
    if value is None:
        return True
    if declared_type == "string":
        return isinstance(value, str)
    if declared_type == "integer":
        return type(value) is int
    if declared_type == "number":
        return type(value) in {int, float}
    if declared_type == "boolean":
        return type(value) is bool
    if declared_type == "object":
        return isinstance(value, dict)
    if declared_type == "array":
        return isinstance(value, list)
    if declared_type == "null":
        return False
    if declared_type == "float":
        return type(value) in {int, float}
    if declared_type == "session-id":
        return isinstance(value, str)
    if declared_type == "string-ring":
        return isinstance(value, list) and all(isinstance(item, str) for item in value)
    if declared_type == "layout-state":
        return isinstance(value, dict)
    if declared_type == "column-widths":
        return isinstance(value, dict) or value == "auto"
    return False


def validate_declared_value(field: PersistenceField, raw: object) -> JsonValue:
    """Validate and detach a value against one persistence declaration."""

    if not isinstance(field, PersistenceField):
        raise TypeError("persistence value validation requires a PersistenceField")
    try:
        selected = exact_json_value(
            raw, context=f"persistence field {field.key!r} value"
        )
    except ValueError as error:
        raise CaptureError(CaptureErrorCode.INVALID_VALUE, str(error)) from error
    if not _matches_type(selected, field.type):
        raise CaptureError(
            CaptureErrorCode.INVALID_VALUE,
            f"persistence field {field.key!r} does not match type {field.type!r}",
        )
    return selected


def capture_declared_fields(
    object_state: PersistenceObject,
    *,
    redactor: Redactor | None = None,
) -> dict[str, JsonValue]:
    """Capture only declared fields, applying Table 14.1 before output."""

    if not isinstance(object_state, PersistenceObject):
        raise TypeError("capture requires a PersistenceObject")
    output: dict[str, JsonValue] = {}
    seen: set[str] = set()
    for field in object_state.declarations:
        if field.key in seen:
            raise CaptureError(
                CaptureErrorCode.INVALID_DECLARATION,
                f"duplicate persistence field {field.key!r}",
            )
        seen.add(field.key)
        present = field.key in object_state.values
        if field.sensitivity is Sensitivity.SECRET:
            if present:
                raise CaptureError(
                    CaptureErrorCode.SECRET_VALUE,
                    f"secret field {field.key!r} reached snapshot capture",
                )
            continue
        selected = validate_declared_value(
            field,
            object_state.values[field.key] if present else field.default,
        )
        if field.sensitivity is Sensitivity.SENSITIVE:
            if redactor is None:
                raise CaptureError(
                    CaptureErrorCode.REDACTOR_REQUIRED,
                    f"sensitive field {field.key!r} requires redaction",
                )
            result = redactor(CaptureContext(object_state.stable_id, field), selected)
            if not isinstance(result, RedactionResult):
                raise TypeError("persistence redactor must return RedactionResult")
            if result.excluded:
                continue
            selected = validate_declared_value(field, result.value)
        output[field.key] = selected
    return output


def capture_snapshot_section(
    schema: str,
    version: int,
    objects: Sequence[PersistenceObject],
    *,
    redactor: Redactor | None = None,
) -> SnapshotSection:
    """Capture objects under stable-ID keys into one versioned section."""

    fields: dict[str, object] = {}
    for object_state in objects:
        if not isinstance(object_state, PersistenceObject):
            raise TypeError("capture objects must be PersistenceObject values")
        if object_state.stable_id in fields:
            raise CaptureError(
                CaptureErrorCode.DUPLICATE_STABLE_ID,
                f"duplicate persistence stable ID {object_state.stable_id!r}",
            )
        fields[object_state.stable_id] = capture_declared_fields(
            object_state, redactor=redactor
        )
    return SnapshotSection(schema, version, fields)


__all__ = [
    "CaptureContext",
    "CaptureError",
    "CaptureErrorCode",
    "PersistenceObject",
    "RedactionResult",
    "Redactor",
    "capture_declared_fields",
    "capture_snapshot_section",
    "validate_declared_value",
]
