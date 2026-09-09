"""Machine-readable acceptance result records (``avui.acceptance-result/v1``).

Every scenario run emits one closed-shape canonical JSON result naming the
scenario ID, the exact requirement IDs it evidences, the environment or
terminal profile, and pass/fail with first-difference evidence on failure
(AVUI-TEST-032). Integrity is a sha256 digest over the canonical
serialization with ``integrity`` removed, mirroring the recording envelope.
The JSON Schema document is generated from this module; committed copies in
``schemas/`` and ``python/avui/schemas/`` are drift-checked by self-tests.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .environment import (
    HARNESS_NAME,
    HARNESS_VERSION,
    ENVIRONMENT_FIELDS,
    LANGUAGES,
    validate_environment,
)
from .errors import ResultError
from .identifiers import REQUIREMENT_ID_PATTERN

SCHEMA_ID = "avui.acceptance-result/v1"

STATUS_PASS = "pass"
STATUS_FAIL = "fail"
STATUS_SKIP = "skip"
STATUS_QUARANTINED = "quarantined"
STATUSES = (STATUS_PASS, STATUS_FAIL, STATUS_SKIP, STATUS_QUARANTINED)

# Permitted reasons; a skip or quarantine outside this closed set is malformed.
SKIP_REASONS = ("cancelled", "missing-implementation", "unsupported-capability")
QUARANTINE_REASONS = ("nondeterministic-failure",)

FAILURE_KINDS = (
    "assertion",
    "cleanup",
    "environment-drift",
    "error",
    "timeout",
)

IMPLEMENTATIONS = ("cpp", "python")

RECORDING_SCHEMA_ID = "avui.record/v1"

_TOP_LEVEL_FIELDS = (
    "artifacts",
    "commit",
    "environment",
    "failure",
    "first_difference",
    "implementation",
    "integrity",
    "metrics",
    "provisional",
    "quarantine",
    "recording",
    "scenario",
    "schema",
    "skip_reason",
    "status",
    "steps",
)
# ``metrics`` and ``recording`` are additive-optional (the same additive-minor
# rule the recording envelope uses) so earlier evidence stays byte-valid.
_REQUIRED_TOP_LEVEL_FIELDS = tuple(
    field for field in _TOP_LEVEL_FIELDS if field not in ("metrics", "recording")
)

_SCENARIO_FIELDS = ("family", "id", "profile", "requirements", "title")
_FAILURE_FIELDS = ("cleanup_error", "kind", "message", "step")
_QUARANTINE_FIELDS = ("defect", "expires_milestone", "reason")
_FIRST_DIFFERENCE_FIELDS = ("artifact", "expected", "observed", "path")
_METRICS_FIELDS = ("metric_id", "p50", "p95", "provisional", "runs", "threshold", "unit")
_RECORDING_FIELDS = ("artifact", "frames", "reason", "schema", "verified")
_STEP_FIELDS = ("assertions", "id", "status")
_ASSERTION_FIELDS = ("expected", "id", "observed", "passed")
_ARTIFACT_FIELDS = ("bytes", "name", "sha256")

_MAX_STRING_LENGTH = 1024
_MAX_DOCUMENT_DEPTH = 12
_MAX_LIST_LENGTH = 4096
_MAX_STEPS = 64
_MAX_ASSERTIONS = 64
_MAX_ARTIFACTS = 64
_MAX_DEPENDENCIES = 64
_SHA256_PATTERN_PREFIX = "sha256:"


def canonical_result_json(document: dict[str, Any]) -> str:
    """Serialize one result document in canonical form.

    Canonical JSON is sorted-key, no-insignificant-whitespace, exact-finite
    JSON; two runs of the same scenario must produce identical bytes.
    """

    if not isinstance(document, dict):
        raise ResultError("acceptance result document must be an object")
    try:
        return json.dumps(
            document,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
            allow_nan=False,
        )
    except (TypeError, ValueError, UnicodeError) as error:
        raise ResultError("acceptance result content must be exact finite JSON") from error


def write_result(document: dict[str, Any], path: str | Path) -> Path:
    """Write the canonical result document plus a trailing newline."""

    target = Path(path)
    payload = canonical_result_json(document) + "\n"
    target.write_text(payload, encoding="utf-8")
    return target


def result_digest(document: dict[str, Any]) -> str:
    """Digest the canonical document with ``integrity`` removed."""

    selected = {key: value for key, value in document.items() if key != "integrity"}
    encoded = canonical_result_json(selected).encode("utf-8")
    return f"{_SHA256_PATTERN_PREFIX}{hashlib.sha256(encoded).hexdigest()}"


def finalize_result(document: dict[str, Any]) -> dict[str, Any]:
    """Stamp the integrity digest and validate the closed document shape."""

    document["integrity"] = {
        "algorithm": "sha256",
        "digest": result_digest(document),
        "scope": "canonical JSON of the document with integrity removed",
    }
    failures = validate_result(document)
    if failures:
        raise ResultError(f"result document is malformed: {failures[0]}")
    return document


def verify_result_integrity(document: dict[str, Any]) -> bool:
    """Return whether the stamped digest matches the document content."""

    integrity = document.get("integrity")
    if not isinstance(integrity, dict):
        raise ResultError("result document carries no integrity block")
    digest = integrity.get("digest")
    if not isinstance(digest, str) or not digest.startswith(_SHA256_PATTERN_PREFIX):
        raise ResultError("integrity.digest: expected a sha256: prefixed digest")
    return digest == result_digest(document)


def first_difference_path(expected: Any, observed: Any, prefix: str = "") -> str | None:
    """Return the dotted path of the first difference between two values."""

    if isinstance(expected, dict) and isinstance(observed, dict):
        for key in sorted(set(expected) | set(observed)):
            child = f"{prefix}.{key}" if prefix else str(key)
            difference = first_difference_path(
                expected.get(key),
                observed.get(key),
                child,
            )
            if difference is not None:
                return difference
        return None
    if isinstance(expected, list) and isinstance(observed, list):
        for index in range(max(len(expected), len(observed))):
            difference = first_difference_path(
                expected[index] if index < len(expected) else None,
                observed[index] if index < len(observed) else None,
                f"{prefix}[{index}]",
            )
            if difference is not None:
                return difference
        return None
    if _json_safe(expected) == _json_safe(observed):
        return None
    return prefix or "$"


def _json_safe(value: Any) -> Any:
    try:
        canonical_result_json({"value": value})
    except ResultError:
        return repr(value)
    return value


def _validate_string(value: Any, where: str, failures: list[str]) -> None:
    if not isinstance(value, str) or not value or len(value) > _MAX_STRING_LENGTH:
        failures.append(f"{where}: expected bounded non-empty string")


def _validate_depth(value: Any, where: str, failures: list[str], depth: int = 0) -> None:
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


def _closed(
    value: Any,
    fields: tuple[str, ...],
    where: str,
    failures: list[str],
    *,
    required: bool = True,
) -> dict[str, Any] | None:
    if value is None and not required:
        return None
    if not isinstance(value, dict):
        failures.append(f"{where}: expected object")
        return None
    unknown = sorted(set(value) - set(fields))
    if unknown:
        failures.append(f"{where}: unknown fields {unknown}")
    if required:
        missing = sorted(set(fields) - set(value))
        if missing:
            failures.append(f"{where}: missing fields {missing}")
    return value


def validate_result(document: Any) -> list[str]:
    """Validate the closed ``avui.acceptance-result/v1`` shape; return failures."""

    failures: list[str] = []
    if not isinstance(document, dict):
        return ["document: expected object"]
    if document.get("schema") != SCHEMA_ID:
        failures.append(f"schema: expected {SCHEMA_ID!r}")
    unknown = sorted(set(document) - set(_TOP_LEVEL_FIELDS))
    if unknown:
        failures.append(f"document: unknown top-level fields {unknown}")
    missing = sorted(set(_REQUIRED_TOP_LEVEL_FIELDS) - set(document))
    if missing:
        failures.append(f"document: missing top-level fields {missing}")

    status = document.get("status") if "status" in document else None
    if status not in STATUSES:
        failures.append(f"status: expected one of {STATUSES}")
    if document.get("implementation") not in IMPLEMENTATIONS:
        failures.append(f"implementation: expected one of {IMPLEMENTATIONS}")

    scenario = _closed(document.get("scenario"), _SCENARIO_FIELDS, "scenario", failures)
    if scenario is not None:
        _validate_string(scenario.get("id"), "scenario.id", failures)
        _validate_string(scenario.get("title"), "scenario.title", failures)
        _validate_string(scenario.get("family"), "scenario.family", failures)
        _validate_string(scenario.get("profile"), "scenario.profile", failures)
        requirements = scenario.get("requirements")
        if not isinstance(requirements, list) or not requirements:
            failures.append("scenario.requirements: expected a non-empty array")
        else:
            for index, requirement in enumerate(requirements):
                if not isinstance(requirement, str) or not REQUIREMENT_ID_PATTERN.fullmatch(
                    requirement
                ):
                    failures.append(
                        f"scenario.requirements[{index}]: expected an exact requirement ID"
                    )

    quarantine = _closed(
        document.get("quarantine"),
        _QUARANTINE_FIELDS,
        "quarantine",
        failures,
        required=False,
    )
    skip_reason = document.get("skip_reason")
    failure = _closed(
        document.get("failure"),
        _FAILURE_FIELDS,
        "failure",
        failures,
        required=False,
    )
    if status == STATUS_PASS:
        if failure is not None:
            failures.append("failure: expected null for a passing run")
        if skip_reason is not None:
            failures.append("skip_reason: expected null for a passing run")
        if quarantine is not None:
            failures.append("quarantine: expected null for a passing run")
    elif status == STATUS_FAIL:
        if failure is None:
            failures.append("failure: expected an object for a failed run")
        elif failure.get("kind") not in FAILURE_KINDS:
            failures.append(f"failure.kind: expected one of {FAILURE_KINDS}")
        else:
            _validate_string(failure.get("message"), "failure.message", failures)
        if skip_reason is not None:
            failures.append("skip_reason: expected null for a failed run")
        if quarantine is not None:
            failures.append("quarantine: expected null for a failed run")
    elif status == STATUS_SKIP:
        if skip_reason not in SKIP_REASONS:
            failures.append(f"skip_reason: expected one of {SKIP_REASONS}")
        if failure is not None:
            failures.append("failure: expected null for a skipped run")
        if quarantine is not None:
            failures.append("quarantine: expected null for a skipped run")
    elif status == STATUS_QUARANTINED:
        if quarantine is None:
            failures.append("quarantine: expected an object for a quarantined run")
        else:
            if quarantine.get("reason") not in QUARANTINE_REASONS:
                failures.append(f"quarantine.reason: expected one of {QUARANTINE_REASONS}")
            _validate_string(quarantine.get("defect"), "quarantine.defect", failures)
            _validate_string(
                quarantine.get("expires_milestone"),
                "quarantine.expires_milestone",
                failures,
            )
        if failure is not None:
            failures.append("failure: expected null for a quarantined run")
        if skip_reason is not None:
            failures.append("skip_reason: expected null for a quarantined run")

    steps = document.get("steps")
    if not isinstance(steps, list):
        failures.append("steps: expected array")
    else:
        if len(steps) > _MAX_STEPS:
            failures.append(f"steps: exceeds the {_MAX_STEPS}-step bound")
        for index, step in enumerate(steps):
            closed = _closed(step, _STEP_FIELDS, f"steps[{index}]", failures)
            if closed is None:
                continue
            _validate_string(closed.get("id"), f"steps[{index}].id", failures)
            if closed.get("status") not in ("fail", "pass", "skipped"):
                failures.append(f"steps[{index}].status: expected fail, pass, or skipped")
            assertions = closed.get("assertions")
            if not isinstance(assertions, list):
                failures.append(f"steps[{index}].assertions: expected array")
                continue
            if len(assertions) > _MAX_ASSERTIONS:
                failures.append(
                    f"steps[{index}].assertions: exceeds the {_MAX_ASSERTIONS}-item bound"
                )
            for position, assertion in enumerate(assertions):
                where = f"steps[{index}].assertions[{position}]"
                closed_assertion = _closed(assertion, _ASSERTION_FIELDS, where, failures)
                if closed_assertion is None:
                    continue
                _validate_string(closed_assertion.get("id"), f"{where}.id", failures)
                if not isinstance(closed_assertion.get("passed"), bool):
                    failures.append(f"{where}.passed: expected boolean")

    first_difference = _closed(
        document.get("first_difference"),
        _FIRST_DIFFERENCE_FIELDS,
        "first_difference",
        failures,
        required=False,
    )
    if first_difference is not None and status == STATUS_PASS:
        failures.append("first_difference: expected null for a passing run")
    if first_difference is not None:
        _validate_string(first_difference.get("path"), "first_difference.path", failures)

    metrics = _closed(
        document.get("metrics"),
        _METRICS_FIELDS,
        "metrics",
        failures,
        required=False,
    )
    if metrics is not None:
        _validate_string(metrics.get("metric_id"), "metrics.metric_id", failures)
        _validate_string(metrics.get("unit"), "metrics.unit", failures)
        if type(metrics.get("runs")) is not int or metrics["runs"] < 1:
            failures.append("metrics.runs: expected integer >= 1")
        if not isinstance(metrics.get("provisional"), bool):
            failures.append("metrics.provisional: expected boolean")
        for name in ("p50", "p95"):
            value = metrics.get(name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                failures.append(f"metrics.{name}: expected a number")

    recording = _closed(
        document.get("recording"),
        _RECORDING_FIELDS,
        "recording",
        failures,
        required=False,
    )
    if recording is not None:
        if recording.get("schema") != RECORDING_SCHEMA_ID:
            failures.append(f"recording.schema: expected {RECORDING_SCHEMA_ID!r}")
        if not isinstance(recording.get("verified"), bool):
            failures.append("recording.verified: expected boolean")
        if type(recording.get("frames")) is not int or recording["frames"] < 0:
            failures.append("recording.frames: expected integer >= 0")

    artifacts = document.get("artifacts")
    if not isinstance(artifacts, list):
        failures.append("artifacts: expected array")
    else:
        if len(artifacts) > _MAX_ARTIFACTS:
            failures.append(f"artifacts: exceeds the {_MAX_ARTIFACTS}-entry bound")
        for index, artifact in enumerate(artifacts):
            where = f"artifacts[{index}]"
            closed = _closed(artifact, _ARTIFACT_FIELDS, where, failures)
            if closed is None:
                continue
            _validate_string(closed.get("name"), f"{where}.name", failures)
            digest = closed.get("sha256")
            if not isinstance(digest, str) or not digest.startswith(_SHA256_PATTERN_PREFIX):
                failures.append(f"{where}.sha256: expected a sha256: prefixed digest")
            if type(closed.get("bytes")) is not int or closed["bytes"] < 1:
                failures.append(f"{where}.bytes: expected integer >= 1")

    if document.get("provisional") is not True and document.get("provisional") is not False:
        failures.append("provisional: expected boolean")
    commit = document.get("commit")
    if commit is not None and (
        not isinstance(commit, str)
        or len(commit) < 7
        or len(commit) > 64
        or any(character not in "0123456789abcdef" for character in commit)
    ):
        failures.append("commit: expected lowercase hex commit of 7..64 characters")

    integrity = document.get("integrity")
    if not isinstance(integrity, dict):
        failures.append("integrity: expected object")
    else:
        if integrity.get("algorithm") != "sha256":
            failures.append("integrity.algorithm: expected 'sha256'")
        digest = integrity.get("digest")
        if not isinstance(digest, str) or not digest.startswith(_SHA256_PATTERN_PREFIX):
            failures.append("integrity.digest: expected a sha256: prefixed digest")

    environment = document.get("environment")
    if environment is not None:
        failures.extend(
            f"environment.{failure}" for failure in validate_environment(environment)
        )
    _validate_depth(document, "document", failures)
    return failures


def schema_document() -> dict[str, Any]:
    """Return the canonical JSON Schema for ``avui.acceptance-result/v1``."""

    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": SCHEMA_ID,
        "title": "AVUI local acceptance result record",
        "description": (
            "Closed-shape result record for local acceptance scenario runs "
            "(AVUI-TEST-032): scenario identity, exact requirement IDs, "
            "environment/profile, status with permitted reasons, "
            "first-difference evidence, and integrity over canonical JSON."
        ),
        "type": "object",
        "additionalProperties": False,
        "required": list(_REQUIRED_TOP_LEVEL_FIELDS),
        "properties": {
            "schema": {"const": SCHEMA_ID},
            "implementation": {"enum": list(IMPLEMENTATIONS)},
            "status": {"enum": list(STATUSES)},
            "skip_reason": {"enum": [None, *SKIP_REASONS]},
            "provisional": {"type": "boolean"},
            "commit": {
                "type": ["string", "null"],
                "pattern": "^[0-9a-f]{7,64}$",
            },
            "scenario": {
                "type": "object",
                "additionalProperties": False,
                "required": list(_SCENARIO_FIELDS),
                "properties": {
                    "id": {"type": "string", "pattern": "^AC-[A-Z0-9-]{1,63}$"},
                    "title": {"type": "string", "minLength": 1},
                    "family": {"type": "string", "minLength": 1},
                    "profile": {"type": "string", "minLength": 1},
                    "requirements": {
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "type": "string",
                            "pattern": REQUIREMENT_ID_PATTERN.pattern,
                        },
                    },
                },
            },
            "failure": {
                "type": ["object", "null"],
                "additionalProperties": False,
                "required": list(_FAILURE_FIELDS),
                "properties": {
                    "kind": {"enum": list(FAILURE_KINDS)},
                    "message": {"type": "string"},
                    "step": {"type": ["string", "null"]},
                    "cleanup_error": {"type": ["string", "null"]},
                },
            },
            "quarantine": {
                "type": ["object", "null"],
                "additionalProperties": False,
                "required": list(_QUARANTINE_FIELDS),
                "properties": {
                    "reason": {"enum": list(QUARANTINE_REASONS)},
                    "defect": {"type": "string", "minLength": 1},
                    "expires_milestone": {"type": "string", "minLength": 1},
                },
            },
            "steps": {
                "type": "array",
                "maxItems": _MAX_STEPS,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": list(_STEP_FIELDS),
                    "properties": {
                        "id": {"type": "string"},
                        "status": {"enum": ["fail", "pass", "skipped"]},
                        "assertions": {
                            "type": "array",
                            "maxItems": _MAX_ASSERTIONS,
                            "items": {
                                "type": "object",
                                "additionalProperties": False,
                                "required": list(_ASSERTION_FIELDS),
                                "properties": {
                                    "id": {"type": "string"},
                                    "expected": {},
                                    "observed": {},
                                    "passed": {"type": "boolean"},
                                },
                            },
                        },
                    },
                },
            },
            "first_difference": {
                "type": ["object", "null"],
                "additionalProperties": False,
                "required": list(_FIRST_DIFFERENCE_FIELDS),
                "properties": {
                    "path": {"type": "string"},
                    "expected": {},
                    "observed": {},
                    "artifact": {"type": ["string", "null"]},
                },
            },
            "metrics": {
                "type": ["object", "null"],
                "additionalProperties": False,
                "required": list(_METRICS_FIELDS),
                "description": (
                    "Optional gate evidence: p50/p95 published with the "
                    "environment ID and commit cited at the top level "
                    "(AVUI-TEST-039); provisional baselines stay labeled "
                    "provisional (AVUI-TEST-040)."
                ),
                "properties": {
                    "metric_id": {"type": "string"},
                    "unit": {"type": "string"},
                    "runs": {"type": "integer", "minimum": 1},
                    "p50": {"type": "number"},
                    "p95": {"type": "number"},
                    "threshold": {"type": ["string", "null"]},
                    "provisional": {"type": "boolean"},
                },
            },
            "recording": {
                "type": ["object", "null"],
                "additionalProperties": False,
                "required": list(_RECORDING_FIELDS),
                "description": (
                    "Optional B02 recording evidence captured during the run "
                    "in the avui.record/v1 envelope."
                ),
                "properties": {
                    "schema": {"const": RECORDING_SCHEMA_ID},
                    "verified": {"type": "boolean"},
                    "frames": {"type": "integer", "minimum": 0},
                    "artifact": {"type": ["string", "null"]},
                    "reason": {"type": ["string", "null"]},
                },
            },
            "artifacts": {
                "type": "array",
                "maxItems": _MAX_ARTIFACTS,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": list(_ARTIFACT_FIELDS),
                    "properties": {
                        "name": {"type": "string"},
                        "bytes": {"type": "integer", "minimum": 1},
                        "sha256": {"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"},
                    },
                },
            },
            "environment": {"$ref": "#/$defs/environment"},
            "integrity": {
                "type": "object",
                "additionalProperties": False,
                "required": ["algorithm", "digest", "scope"],
                "properties": {
                    "algorithm": {"const": "sha256"},
                    "digest": {"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"},
                    "scope": {"type": "string"},
                },
            },
        },
        "$defs": {
            "environment": {
                "title": "AVUI exact environment record (AVUI-TEST-038)",
                "description": (
                    f"Captured by {HARNESS_NAME} {HARNESS_VERSION}: hardware "
                    "class, OS identity, terminal or multiplexer, implementation "
                    "build configuration, dependency versions, container image "
                    "and digest where used, harness identity, and local limits."
                ),
                "type": "object",
                "additionalProperties": False,
                "required": [*ENVIRONMENT_FIELDS, "environment_id"],
                "properties": {
                    "environment_id": {
                        "type": "string",
                        "pattern": "^env-[0-9a-f]{12}$",
                    },
                    "hardware": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["class", "cores", "cpu", "memory_mib"],
                        "properties": {
                            "class": {"type": "string", "minLength": 1},
                            "cpu": {"type": "string", "minLength": 1},
                            "cores": {"type": "integer", "minimum": 1},
                            "memory_mib": {"type": "integer", "minimum": 1},
                        },
                    },
                    "os": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["kernel", "name", "version"],
                        "properties": {
                            "name": {"type": "string", "minLength": 1},
                            "version": {"type": "string", "minLength": 1},
                            "kernel": {"type": "string", "minLength": 1},
                        },
                    },
                    "terminal": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["multiplexer", "profile", "term"],
                        "properties": {
                            "profile": {"type": "string", "pattern": "^TP-"},
                            "multiplexer": {"type": ["string", "null"]},
                            "term": {"type": ["string", "null"]},
                        },
                    },
                    "implementation": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": [
                            "build_configuration",
                            "compiler",
                            "language",
                            "version",
                        ],
                        "properties": {
                            "language": {"enum": list(LANGUAGES)},
                            "version": {"type": "string", "minLength": 1},
                            "build_configuration": {"type": "string", "minLength": 1},
                            "compiler": {"type": ["string", "null"]},
                        },
                    },
                    "dependencies": {
                        "type": "array",
                        "maxItems": _MAX_DEPENDENCIES,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["name", "version"],
                            "properties": {
                                "name": {"type": "string", "minLength": 1},
                                "version": {"type": "string", "minLength": 1},
                            },
                        },
                    },
                    "container": {
                        "type": ["object", "null"],
                        "additionalProperties": False,
                        "required": ["digest", "image"],
                        "properties": {
                            "image": {"type": "string", "minLength": 1},
                            "digest": {"type": ["string", "null"]},
                        },
                    },
                    "harness": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["name", "version"],
                        "properties": {
                            "name": {"const": HARNESS_NAME},
                            "version": {"const": HARNESS_VERSION},
                        },
                    },
                    "limits": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": [
                            "artifact_max_bytes",
                            "artifact_max_files",
                            "step_timeout_ms",
                        ],
                        "properties": {
                            "artifact_max_files": {"type": "integer", "minimum": 1},
                            "artifact_max_bytes": {"type": "integer", "minimum": 1},
                            "step_timeout_ms": {"type": "integer", "minimum": 1},
                        },
                    },
                },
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
    "IMPLEMENTATIONS",
    "QUARANTINE_REASONS",
    "RECORDING_SCHEMA_ID",
    "SCHEMA_ID",
    "SKIP_REASONS",
    "STATUSES",
    "STATUS_FAIL",
    "STATUS_PASS",
    "STATUS_QUARANTINED",
    "STATUS_SKIP",
    "canonical_result_json",
    "finalize_result",
    "first_difference_path",
    "result_digest",
    "schema_document",
    "schema_json",
    "validate_result",
    "verify_result_integrity",
    "write_result",
]
