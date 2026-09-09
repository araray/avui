"""Machine-readable benchmark result documents (``avui.bench-result/v1``).

Canonical JSON with a closed field set enforced by :func:`validate_result`,
modeled on the soak result contract. Every record is explicitly labeled
provisional (``gate`` is always ``false``): per AVUI-PERF-006/TEST-040 these
thresholds are local engineering evidence until reproduced in a recorded
Table 16.10 reference environment.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from avui.errors import ValidationError

SCHEMA_ID = "avui.bench-result/v1"

_TOP_LEVEL_FIELDS = (
    "benchmark",
    "comparison",
    "dataset",
    "environment",
    "gate",
    "mode",
    "ops_per_sample",
    "profile",
    "rationale",
    "requirement_ids",
    "runs",
    "runtime",
    "schema",
    "statistics",
    "threshold",
    "unit",
    "verdict",
    "verdict_failures",
)
_REQUIRED_TOP_LEVEL_FIELDS = tuple(
    field for field in _TOP_LEVEL_FIELDS if field != "comparison"
)

_STATISTICS_FIELDS = (
    "count",
    "max_s",
    "mean_s",
    "min_s",
    "p50_s",
    "p95_s",
    "stdev_s",
    "warmup_discarded",
)
_COMPARISON_FIELDS = (
    "baseline_identifier",
    "delta_p50_s",
    "overhead_ratio",
)

_MAX_STRING_LENGTH = 1024
_MAX_DOCUMENT_DEPTH = 12
_MAX_LIST_LENGTH = 4096


def canonical_result_json(document: dict[str, Any]) -> str:
    """Serialize one result document in canonical form."""

    if not isinstance(document, dict):
        raise ValidationError(
            "bench result document must be an object",
            code="testing.bench_result_not_object",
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
    """Validate the closed ``avui.bench-result/v1`` shape; return failures."""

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
    if document.get("runtime") not in ("python", "cpp"):
        failures.append("runtime: expected 'python' or 'cpp'")
    if document.get("mode") not in ("normative", "developer"):
        failures.append("mode: expected 'normative' or 'developer'")
    if document.get("profile") != "headless-deterministic":
        failures.append("profile: expected 'headless-deterministic'")
    if document.get("gate") is not False:
        failures.append("gate: local records are never gates; expected false")
    if document.get("verdict") not in ("pass", "fail"):
        failures.append("verdict: expected 'pass' or 'fail'")
    if not isinstance(document.get("verdict_failures"), list):
        failures.append("verdict_failures: expected array")
    for field in ("benchmark", "unit", "rationale"):
        value = document.get(field)
        if not isinstance(value, str) or not value:
            failures.append(f"{field}: expected bounded non-empty string")
    requirement_ids = document.get("requirement_ids")
    if (
        not isinstance(requirement_ids, list)
        or not requirement_ids
        or any(not isinstance(item, str) for item in requirement_ids)
    ):
        failures.append("requirement_ids: expected non-empty string array")
    if not isinstance(document.get("dataset"), dict):
        failures.append("dataset: expected object")
    if not isinstance(document.get("environment"), dict):
        failures.append("environment: expected object")
    ops = document.get("ops_per_sample")
    if isinstance(ops, bool) or not isinstance(ops, int) or ops < 1:
        failures.append("ops_per_sample: expected positive integer")
    runs = document.get("runs")
    if isinstance(runs, bool) or not isinstance(runs, int) or runs < 1:
        failures.append("runs: expected positive integer")
    statistics = document.get("statistics")
    if not isinstance(statistics, dict):
        failures.append("statistics: expected object")
    else:
        for field in _STATISTICS_FIELDS:
            if field not in statistics:
                failures.append(f"statistics: missing {field}")
        for field in ("p50_s", "p95_s", "mean_s", "min_s", "max_s", "stdev_s"):
            value = statistics.get(field)
            if field in statistics and (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or value != value
                or value in (float("inf"), float("-inf"))
            ):
                failures.append(f"statistics.{field}: expected finite number")
    threshold = document.get("threshold")
    if not isinstance(threshold, dict):
        failures.append("threshold: expected object")
    else:
        if threshold.get("status") != "provisional":
            failures.append("threshold.status: expected 'provisional'")
        if not isinstance(threshold.get("basis"), str) or not threshold["basis"]:
            failures.append("threshold.basis: expected bounded non-empty string")
        value = threshold.get("p95_s")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            failures.append("threshold.p95_s: expected positive number")
    comparison = document.get("comparison")
    if comparison is not None:
        if not isinstance(comparison, dict):
            failures.append("comparison: expected object or null")
        else:
            for field in _COMPARISON_FIELDS:
                if field not in comparison:
                    failures.append(f"comparison: missing {field}")
    _validate_depth(document, "document", failures)
    return failures


def schema_document() -> dict[str, Any]:
    """Return the canonical JSON Schema for ``avui.bench-result/v1``."""

    def _number() -> dict[str, Any]:
        return {"type": "number"}

    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": SCHEMA_ID,
        "title": "AVUI local performance benchmark result",
        "type": "object",
        "additionalProperties": False,
        "required": list(_REQUIRED_TOP_LEVEL_FIELDS),
        "properties": {
            "schema": {"const": SCHEMA_ID},
            "benchmark": {"type": "string"},
            "runtime": {"enum": ["python", "cpp"]},
            "mode": {"enum": ["normative", "developer"]},
            "profile": {"const": "headless-deterministic"},
            "unit": {"type": "string"},
            "ops_per_sample": {"type": "integer", "minimum": 1},
            "runs": {"type": "integer", "minimum": 1},
            "requirement_ids": {
                "type": "array",
                "minItems": 1,
                "items": {"type": "string"},
            },
            "dataset": {"type": "object"},
            "threshold": {
                "type": "object",
                "additionalProperties": False,
                "required": ["p95_s", "status", "basis"],
                "properties": {
                    "p95_s": _number(),
                    "status": {"const": "provisional"},
                    "basis": {"type": "string"},
                },
            },
            "gate": {"const": False},
            "statistics": {
                "type": "object",
                "additionalProperties": False,
                "required": list(_STATISTICS_FIELDS),
                "properties": {
                    "count": {"type": "integer", "minimum": 1},
                    "warmup_discarded": {"type": "integer", "minimum": 0},
                    "p50_s": _number(),
                    "p95_s": _number(),
                    "mean_s": _number(),
                    "min_s": _number(),
                    "max_s": _number(),
                    "stdev_s": _number(),
                },
            },
            "comparison": {
                "type": "object",
                "additionalProperties": False,
                "required": list(_COMPARISON_FIELDS),
                "properties": {
                    "baseline_identifier": {"type": "string"},
                    "delta_p50_s": _number(),
                    "overhead_ratio": _number(),
                },
            },
            "verdict": {"enum": ["pass", "fail"]},
            "verdict_failures": {"type": "array", "items": {"type": "string"}},
            "environment": {"type": "object"},
            "rationale": {"type": "string"},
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
