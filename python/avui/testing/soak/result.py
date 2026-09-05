"""Machine-readable soak result documents (``avui.soak-result/v1``).

The result document is canonical JSON: sorted keys, no insignificant
whitespace, bounded float precision, and a closed field set enforced by
:func:`validate_result`. The canonical JSON Schema copy ships beside this
module; promoting it into the shared ``schemas/`` directory is an
integrator decision recorded in the batch handoff.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from avui.errors import ValidationError

SCHEMA_ID = "avui.soak-result/v1"

_TOP_LEVEL_FIELDS = (
    "accounting",
    "checks",
    "config",
    "deadline_watchdog",
    "duration_s",
    "environment",
    "events",
    "input",
    "mode",
    "sample_overflow",
    "samples",
    "schema",
    "shutdown",
    "teardown_resources",
    "verdict",
    "verdict_failures",
)
# Fields every document must carry; ``deadline_watchdog`` is additive-optional
# so committed evidence recorded before independent deadline supervision
# stays byte-valid (the same additive-minor rule the record envelope uses).
_REQUIRED_TOP_LEVEL_FIELDS = tuple(
    field for field in _TOP_LEVEL_FIELDS if field != "deadline_watchdog"
)

_CHECK_FIELDS = ("description", "id", "observed", "passed", "threshold")

_MAX_STRING_LENGTH = 1024
_MAX_DOCUMENT_DEPTH = 12
# Every list in a result document is evidence, and evidence is bounded: this
# covers the samples array (whose retained length is config-bounded to the
# same value) plus every nested list in accounting/checks/environment.
_MAX_LIST_LENGTH = 4096


def canonical_result_json(document: dict[str, Any]) -> str:
    """Serialize one result document in canonical form."""

    if not isinstance(document, dict):
        raise ValidationError(
            "soak result document must be an object",
            code="testing.soak_result_not_object",
            context={"actual_type": type(document).__name__},
        )
    return json.dumps(
        document,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
        allow_nan=False,
    )


def write_result(document: dict[str, Any], path: str | Path) -> Path:
    """Write the canonical result document plus a trailing newline."""

    target = Path(path)
    payload = canonical_result_json(document) + "\n"
    target.write_text(payload, encoding="utf-8")
    return target


def _validate_string(value: Any, where: str, failures: list[str]) -> None:
    if not isinstance(value, str) or not value or len(value) > _MAX_STRING_LENGTH:
        failures.append(f"{where}: expected bounded non-empty string")


def _validate_depth(
    value: Any, where: str, failures: list[str], depth: int = 0
) -> None:
    if depth > _MAX_DOCUMENT_DEPTH:
        failures.append(f"{where}: document exceeds the depth bound")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                failures.append(f"{where}: object keys must be strings")
                return
            _validate_depth(item, f"{where}.{key}", failures, depth + 1)
    elif isinstance(value, list):
        for index, item in enumerate(value[:_MAX_LIST_LENGTH]):
            _validate_depth(item, f"{where}[{index}]", failures, depth + 1)
        if len(value) > _MAX_LIST_LENGTH:
            failures.append(
                f"{where}: list exceeds the {_MAX_LIST_LENGTH}-item evidence bound"
            )


def validate_result(document: Any) -> list[str]:
    """Validate the closed ``avui.soak-result/v1`` shape; return failures."""

    failures: list[str] = []
    if not isinstance(document, dict):
        return ["document: expected object"]
    schema = document.get("schema")
    if schema != SCHEMA_ID:
        failures.append(f"schema: expected {SCHEMA_ID!r}")
    unknown = sorted(set(document) - set(_TOP_LEVEL_FIELDS))
    if unknown:
        failures.append(f"document: unknown top-level fields {unknown}")
    missing = sorted(set(_REQUIRED_TOP_LEVEL_FIELDS) - set(document))
    if missing:
        failures.append(f"document: missing top-level fields {missing}")
    if document.get("verdict") not in ("pass", "fail"):
        failures.append("verdict: expected 'pass' or 'fail'")
    if document.get("mode") not in ("normative", "developer"):
        failures.append("mode: expected 'normative' or 'developer'")
    checks = document.get("checks")
    if not isinstance(checks, list) or not checks:
        failures.append("checks: expected a non-empty array")
    else:
        for index, check in enumerate(checks):
            if not isinstance(check, dict):
                failures.append(f"checks[{index}]: expected object")
                continue
            for field in _CHECK_FIELDS:
                if field not in check:
                    failures.append(f"checks[{index}]: missing {field}")
            if "passed" in check and not isinstance(check["passed"], bool):
                failures.append(f"checks[{index}].passed: expected boolean")
    failures_at = document.get("verdict_failures")
    if not isinstance(failures_at, list):
        failures.append("verdict_failures: expected array")
    samples = document.get("samples")
    if not isinstance(samples, list):
        failures.append("samples: expected array")
    shutdown = document.get("shutdown")
    if shutdown is not None and not isinstance(shutdown, dict):
        failures.append("shutdown: expected object or null")
    _validate_depth(document, "document", failures)
    return failures


def schema_document() -> dict[str, Any]:
    """Return the canonical JSON Schema for ``avui.soak-result/v1``."""

    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "avui.soak-result/v1",
        "title": "AVUI local soak acceptance result",
        "type": "object",
        "additionalProperties": False,
        "required": list(_REQUIRED_TOP_LEVEL_FIELDS),
        "properties": {
            "schema": {"const": SCHEMA_ID},
            "mode": {"enum": ["normative", "developer"]},
            "verdict": {"enum": ["pass", "fail"]},
            "duration_s": {"type": "number", "minimum": 0},
            "environment": {"type": "object"},
            "config": {"type": "object"},
            "events": {"type": "array", "items": {"type": "object"}},
            "samples": {
                "type": "array",
                "items": {"type": "object"},
                "description": "Bounded resource/counter samples; overflow is counted.",
            },
            "sample_overflow": {"type": "integer", "minimum": 0},
            "accounting": {"type": "object"},
            "input": {"type": "object"},
            "shutdown": {"type": ["object", "null"]},
            "deadline_watchdog": {
                "type": "object",
                "description": (
                    "Independent-thread deadline supervision evidence; the "
                    "watchdog cannot be starved by the supervised writer loop."
                ),
                "properties": {
                    "independent": {"type": "boolean"},
                    "fired": {"type": "boolean"},
                    "stop_requested": {"type": "boolean"},
                    "hook_error": {"type": ["string", "null"]},
                },
                "additionalProperties": False,
                "required": ["fired", "hook_error", "independent", "stop_requested"],
            },
            "teardown_resources": {"type": "object"},
            "checks": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "required": list(_CHECK_FIELDS),
                    "properties": {
                        "id": {"type": "string"},
                        "description": {"type": "string"},
                        "threshold": {"type": "string"},
                        "observed": {},
                        "passed": {"type": "boolean"},
                    },
                },
            },
            "verdict_failures": {
                "type": "array",
                "items": {"type": "string"},
            },
        },
    }


def schema_json() -> str:
    return (
        json.dumps(
            schema_document(),
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )


__all__ = [
    "SCHEMA_ID",
    "canonical_result_json",
    "schema_document",
    "schema_json",
    "validate_result",
    "write_result",
]
