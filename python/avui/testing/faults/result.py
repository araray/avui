"""Machine-readable fault-result documents (``avui.fault-result/v1``).

The result document is canonical JSON like the soak result: sorted keys, no
insignificant whitespace, bounded float precision, and a closed field set
enforced by :func:`validate_result`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from avui.errors import ValidationError

from .config import MODES

SCHEMA_ID = "avui.fault-result/v1"

_TOP_LEVEL_FIELDS = (
    "checks",
    "config",
    "duration_s",
    "environment",
    "mode",
    "scenario_max_duration_s",
    "scenarios",
    "schema",
    "verdict",
    "verdict_failures",
)

_SCENARIO_FIELDS = (
    "checks",
    "counters",
    "duration_s",
    "events",
    "events_overflow",
    "resources_after",
    "resources_before",
    "scenario",
    "title",
    "verdict",
    "verdict_failures",
)

_CHECK_FIELDS = ("description", "id", "observed", "passed", "threshold")

_MAX_STRING_LENGTH = 1024
_MAX_DOCUMENT_DEPTH = 12
_MAX_LIST_LENGTH = 4096


def canonical_result_json(document: dict[str, Any]) -> str:
    """Serialize one result document in canonical form."""

    if not isinstance(document, dict):
        raise ValidationError(
            "fault result document must be an object",
            code="testing.fault_result_not_object",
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
    """Validate the closed ``avui.fault-result/v1`` shape; return failures."""

    failures: list[str] = []
    if not isinstance(document, dict):
        return ["document: expected object"]
    if document.get("schema") != SCHEMA_ID:
        failures.append(f"schema: expected {SCHEMA_ID!r}")
    unknown = sorted(set(document) - set(_TOP_LEVEL_FIELDS))
    if unknown:
        failures.append(f"document: unknown top-level fields {unknown}")
    missing = sorted(set(_TOP_LEVEL_FIELDS) - set(document))
    if missing:
        failures.append(f"document: missing top-level fields {missing}")
    if document.get("verdict") not in ("pass", "fail"):
        failures.append("verdict: expected 'pass' or 'fail'")
    if document.get("mode") not in MODES:
        failures.append(f"mode: expected one of {list(MODES)}")
    scenarios = document.get("scenarios")
    if not isinstance(scenarios, list) or not scenarios:
        failures.append("scenarios: expected a non-empty array")
    else:
        for index, scenario in enumerate(scenarios):
            if not isinstance(scenario, dict):
                failures.append(f"scenarios[{index}]: expected object")
                continue
            unknown_scenario = sorted(set(scenario) - set(_SCENARIO_FIELDS))
            if unknown_scenario:
                failures.append(
                    f"scenarios[{index}]: unknown fields {unknown_scenario}"
                )
            if scenario.get("verdict") not in ("pass", "fail"):
                failures.append(f"scenarios[{index}].verdict: expected pass/fail")
            checks = scenario.get("checks")
            if not isinstance(checks, list) or not checks:
                failures.append(f"scenarios[{index}].checks: expected non-empty array")
                continue
            for check_index, check in enumerate(checks):
                if not isinstance(check, dict):
                    failures.append(
                        f"scenarios[{index}].checks[{check_index}]: expected object"
                    )
                    continue
                for field in _CHECK_FIELDS:
                    if field not in check:
                        failures.append(
                            f"scenarios[{index}].checks[{check_index}]: missing {field}"
                        )
                if "passed" in check and not isinstance(check["passed"], bool):
                    failures.append(
                        f"scenarios[{index}].checks[{check_index}].passed: expected boolean"
                    )
    verdict_failures = document.get("verdict_failures")
    if not isinstance(verdict_failures, list):
        failures.append("verdict_failures: expected array")
    _validate_depth(document, "document", failures)
    return failures


def schema_document() -> dict[str, Any]:
    """Return the canonical JSON Schema for ``avui.fault-result/v1``."""

    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": SCHEMA_ID,
        "title": "AVUI local fault-injection result",
        "type": "object",
        "additionalProperties": False,
        "required": list(_TOP_LEVEL_FIELDS),
        "properties": {
            "schema": {"const": SCHEMA_ID},
            "mode": {"enum": list(MODES)},
            "verdict": {"enum": ["pass", "fail"]},
            "duration_s": {"type": "number", "minimum": 0},
            "scenario_max_duration_s": {"type": "number", "minimum": 0},
            "environment": {"type": "object"},
            "config": {"type": "object"},
            "scenarios": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "required": list(_SCENARIO_FIELDS),
                    "properties": {
                        "scenario": {"type": "string"},
                        "title": {"type": "string"},
                        "verdict": {"enum": ["pass", "fail"]},
                        "duration_s": {"type": "number", "minimum": 0},
                        "events": {"type": "array"},
                        "events_overflow": {"type": "integer", "minimum": 0},
                        "counters": {"type": "object"},
                        "resources_before": {"type": "object"},
                        "resources_after": {"type": "object"},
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
                    "additionalProperties": False,
                },
            },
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
            "verdict_failures": {"type": "array", "items": {"type": "string"}},
        },
    }


def schema_json() -> str:
    return (
        json.dumps(schema_document(), ensure_ascii=False, indent=2, sort_keys=True)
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
