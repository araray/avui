"""Generated-schema structural validation (Table 8.8 stage 5)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from jsonschema.exceptions import (  # type: ignore[import-untyped]
    SchemaError,
    ValidationError,
)

from avui.config_schema import app_schema

from .composition import CompositionOptions, load_composed_app
from .source import (
    Diagnostic,
    Severity,
    SourceDocument,
    SourceResult,
    child_path,
    index_path,
)

_TYPE = "AVC-STRUCTURE-TYPE"
_REQUIRED = "AVC-STRUCTURE-REQUIRED"
_ENUM = "AVC-STRUCTURE-ENUM"
_PATTERN = "AVC-STRUCTURE-PATTERN"
_RANGE = "AVC-STRUCTURE-RANGE"
_UNKNOWN = "AVC-STRUCTURE-UNKNOWN"
_UNIQUE = "AVC-STRUCTURE-UNIQUE"
_SCHEMA = "AVC-STRUCTURE-SCHEMA"
_LIMIT = "AVC-DIAGNOSTIC-LIMIT"


@dataclass(frozen=True, slots=True)
class StructuralValidationOptions:
    strict_unknown_keys: bool = False
    max_diagnostics: int = 256


def _value_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    if isinstance(value, str):
        return "string"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    return "unknown"


def _path(segments: Iterable[Any], prefix: str = "") -> str:
    result = prefix
    for segment in segments:
        result = (
            index_path(result, segment)
            if isinstance(segment, int)
            else child_path(result, str(segment))
        )
    return result


def _edit_distance(left: str, right: str) -> int:
    previous = list(range(len(right) + 1))
    for left_index, left_char in enumerate(left, 1):
        current = [left_index]
        for right_index, right_char in enumerate(right, 1):
            current.append(
                min(
                    current[-1] + 1,
                    previous[right_index] + 1,
                    previous[right_index - 1] + (left_char != right_char),
                )
            )
        previous = current
    return previous[-1]


def _closest_property(key: str, properties: dict[str, Any]) -> str | None:
    if not properties:
        return None
    closest = min(properties, key=lambda candidate: _edit_distance(key, candidate))
    distance = _edit_distance(key, closest)
    return closest if distance <= max(2, len(key) // 3) else None


def _unknown_keys(error: ValidationError) -> list[str]:
    if not isinstance(error.instance, dict):
        return []
    properties = error.schema.get("properties", {})
    patterns = error.schema.get("patternProperties", {})
    compiled: list[re.Pattern[str]] = []
    for pattern in patterns:
        try:
            compiled.append(re.compile(pattern))
        except re.error:
            continue
    return [
        key
        for key in error.instance
        if key not in properties
        and not any(pattern.fullmatch(key) for pattern in compiled)
    ]


def _required_name(error: ValidationError) -> str:
    match = re.match(r"^'(.+)' is a required property$", error.message)
    return match.group(1) if match else "required"


def _duplicate_index(values: list[Any]) -> int | None:
    for index, value in enumerate(values):
        if any(value == earlier for earlier in values[:index]):
            return index
    return None


def _diagnostics_for_error(
    document: SourceDocument,
    error: ValidationError,
    prefix: str,
    unknown_severity: Severity,
) -> list[Diagnostic]:
    path = _path(error.absolute_path, prefix)
    validator = error.validator
    if validator == "additionalProperties":
        properties = error.schema.get("properties", {})
        diagnostics: list[Diagnostic] = []
        for key in _unknown_keys(error):
            item_path = child_path(path, key)
            closest = _closest_property(key, properties)
            diagnostics.append(
                Diagnostic(
                    _UNKNOWN,
                    unknown_severity,
                    f"unknown key '{key}'",
                    document.location_for(item_path),
                    item_path,
                    f"did you mean '{closest}'?" if closest else None,
                    document.import_chain_for(item_path),
                )
            )
        return diagnostics

    if validator == "required":
        name = _required_name(error)
        code = _REQUIRED
        message = f"required key '{name}' is missing"
        suggestion = f"add '{name}'"
    elif validator == "type":
        expected = error.validator_value
        expected_text = (
            " or ".join(str(item) for item in expected)
            if isinstance(expected, list)
            else str(expected)
        )
        code = _TYPE
        message = f"expected type '{expected_text}', got {_value_type(error.instance)}"
        suggestion = None
    elif validator == "const":
        code = _ENUM
        message = f"value must equal {json.dumps(error.validator_value)}"
        suggestion = None
    elif validator == "enum":
        code = _ENUM
        message = "value is not one of the generated schema enum choices"
        suggestion = None
    elif validator == "pattern":
        code = _PATTERN
        message = "string does not match the generated schema pattern"
        suggestion = None
        if "propertyNames" in error.absolute_schema_path and isinstance(
            error.instance, str
        ):
            path = child_path(path, error.instance)
    elif validator == "uniqueItems":
        code = _UNIQUE
        message = "array items must be unique"
        suggestion = None
        if isinstance(error.instance, list):
            duplicate = _duplicate_index(error.instance)
            if duplicate is not None:
                path = index_path(path, duplicate)
    elif validator in {
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
    }:
        code = _RANGE
        message = "value is outside the generated schema range"
        suggestion = None
    else:
        code = _SCHEMA
        message = f"unsupported generated schema constraint '{validator}'"
        suggestion = None
    return [
        Diagnostic(
            code,
            Severity.ERROR,
            message,
            document.location_for(path),
            path,
            suggestion,
            document.import_chain_for(path),
        )
    ]


def validate_schema_fragment(
    document: SourceDocument,
    value: Any,
    schema: dict[str, Any],
    object_path: str = "",
    options: StructuralValidationOptions = StructuralValidationOptions(),
) -> list[Diagnostic]:
    """Validate a value against one self-contained registered schema."""

    settings = (
        document.value.get("settings", {}) if isinstance(document.value, dict) else {}
    )
    warn_unknown = (
        not options.strict_unknown_keys
        and isinstance(settings, dict)
        and settings.get("unknown_keys") == "warn"
    )
    unknown_severity = Severity.WARNING if warn_unknown else Severity.ERROR
    try:
        Draft202012Validator.check_schema(schema)
        errors = list(Draft202012Validator(schema).iter_errors(value))
    except SchemaError as schema_error:
        return [
            Diagnostic(
                _SCHEMA,
                Severity.ERROR,
                f"generated schema is invalid: {schema_error.message}",
                document.location_for(object_path),
                object_path,
                import_chain=document.import_chain_for(object_path),
            )
        ]

    errors.sort(
        key=lambda error: (
            tuple(str(item) for item in error.absolute_path),
            str(error.validator),
            error.message,
        )
    )
    diagnostics: list[Diagnostic] = []
    truncated = False
    for validation_error in errors:
        for diagnostic in _diagnostics_for_error(
            document, validation_error, object_path, unknown_severity
        ):
            if len(diagnostics) >= options.max_diagnostics:
                truncated = True
                break
            diagnostics.append(diagnostic)
        if truncated:
            break
    if truncated:
        diagnostics.append(
            Diagnostic(
                _LIMIT,
                Severity.ERROR,
                "structural diagnostics exceed the configured ceiling of "
                f"{options.max_diagnostics}",
                document.location_for(""),
                "",
                import_chain=document.import_chain_for(""),
            )
        )
    return diagnostics


def validate_app_structure(
    document: SourceDocument,
    options: StructuralValidationOptions = StructuralValidationOptions(),
) -> SourceResult:
    """Validate one parsed/composed app against the shared generated schema."""

    return SourceResult(
        document,
        validate_schema_fragment(document, document.value, app_schema(), "", options),
    )


def load_structurally_validated_app(
    root_path: str | Path,
    composition_options: CompositionOptions | None = None,
    validation_options: StructuralValidationOptions = StructuralValidationOptions(),
) -> SourceResult:
    """Compose and structurally validate an app without executing it."""

    result = load_composed_app(root_path, composition_options)
    if result.document is None:
        return result
    structural = validate_app_structure(result.document, validation_options)
    result.document = structural.document
    result.diagnostics.extend(structural.diagnostics)
    return result
