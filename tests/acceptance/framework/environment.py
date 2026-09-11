"""Exact environment records and drift detection (AVUI-TEST-038 foundations).

An environment record is complete only when it names the hardware class, OS
version, terminal or multiplexer, implementation build configuration, and
measurement-harness version; the closed shape below enforces every one of
those fields so an incomplete record cannot be emitted. The ``environment_id``
is a digest over the identity fields, so gate-style consumers can cite the ID
plus the commit under test (AVUI-TEST-039 foundations).
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import sys
from typing import Any

from .errors import ResultError

HARNESS_NAME = "avui-acceptance-framework"
HARNESS_VERSION = "1"

ENVIRONMENT_FIELDS = (
    "container",
    "dependencies",
    "hardware",
    "harness",
    "implementation",
    "limits",
    "os",
    "terminal",
)
# ``environment_id`` rides along in the record but is derived, never identity.
_IDENTITY_FIELDS = tuple(f for f in ENVIRONMENT_FIELDS if f != "environment_id")

_HARDWARE_FIELDS = ("class", "cores", "cpu", "memory_mib")
_OS_FIELDS = ("kernel", "name", "version")
_TERMINAL_FIELDS = ("multiplexer", "profile", "term")
_IMPLEMENTATION_FIELDS = ("build_configuration", "compiler", "language", "version")
_LIMIT_FIELDS = ("artifact_max_bytes", "artifact_max_files", "step_timeout_ms")
_HARNESS_FIELDS = ("name", "version")
_CONTAINER_FIELDS = ("digest", "image")
_DEPENDENCY_FIELDS = ("name", "version")

_LANGUAGES = ("cpp", "python")
LANGUAGES = _LANGUAGES
_MAX_DEPENDENCIES = 64
_MAX_STRING_LENGTH = 256
_MAX_ID_LENGTH = 12


def _bounded_text(value: object, where: str) -> str:
    if not isinstance(value, str) or not value or len(value) > _MAX_STRING_LENGTH:
        raise ResultError(f"environment.{where}: expected bounded non-empty string")
    return value


def _bounded_int(value: object, where: str, minimum: int) -> int:
    if type(value) is not int or value < minimum:
        raise ResultError(f"environment.{where}: expected integer >= {minimum}")
    return value


def _optional_text(value: object, where: str) -> str | None:
    if value is None:
        return None
    return _bounded_text(value, where)


def _closed_object(
    value: object,
    fields: tuple[str, ...],
    where: str,
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ResultError(f"environment.{where}: expected object")
    unknown = sorted(set(value) - set(fields))
    if unknown:
        raise ResultError(f"environment.{where}: unknown fields {unknown}")
    missing = sorted(set(fields) - set(value))
    if missing:
        raise ResultError(f"environment.{where}: missing fields {missing}")
    return value


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def _validate_dependencies(value: object) -> list[dict[str, str]]:
    if not isinstance(value, list):
        raise ResultError("environment.dependencies: expected array")
    if len(value) > _MAX_DEPENDENCIES:
        raise ResultError(
            f"environment.dependencies: exceeds the {_MAX_DEPENDENCIES}-entry bound",
        )
    names: list[str] = []
    for index, entry in enumerate(value):
        closed = _closed_object(entry, _DEPENDENCY_FIELDS, f"dependencies[{index}]")
        name = _bounded_text(closed["name"], f"dependencies[{index}].name")
        _bounded_text(closed["version"], f"dependencies[{index}].version")
        names.append(name)
    if names != sorted(names) or len(set(names)) != len(names):
        raise ResultError(
            "environment.dependencies: names must be unique and sorted",
        )
    return value  # type: ignore[return-value]


def validate_environment(value: object) -> list[str]:
    """Validate the closed environment shape; return human-readable failures.

    Unlike the raising builders, this mirrors :func:`validate_result` so a
    malformed environment can be reported as data instead of an exception.
    """

    failures: list[str] = []
    try:
        environment = _closed_object(
            value,
            (*ENVIRONMENT_FIELDS, "environment_id"),
            "",
        )
        _closed_object(environment["hardware"], _HARDWARE_FIELDS, "hardware")
        _closed_object(environment["os"], _OS_FIELDS, "os")
        _closed_object(environment["terminal"], _TERMINAL_FIELDS, "terminal")
        _closed_object(
            environment["implementation"], _IMPLEMENTATION_FIELDS, "implementation"
        )
        _closed_object(environment["limits"], _LIMIT_FIELDS, "limits")
        _closed_object(environment["harness"], _HARNESS_FIELDS, "harness")
        _bounded_text(environment["hardware"]["class"], "hardware.class")
        _bounded_int(environment["hardware"]["cores"], "hardware.cores", 1)
        _bounded_int(environment["hardware"]["memory_mib"], "hardware.memory_mib", 1)
        _bounded_text(environment["os"]["name"], "os.name")
        _bounded_text(environment["os"]["version"], "os.version")
        profile = _bounded_text(environment["terminal"]["profile"], "terminal.profile")
        if not profile.startswith("TP-"):
            failures.append("environment.terminal.profile: expected a TP- prefixed ID")
        language = _bounded_text(
            environment["implementation"]["language"],
            "implementation.language",
        )
        if language not in _LANGUAGES:
            failures.append(
                f"environment.implementation.language: expected one of {_LANGUAGES}"
            )
        _bounded_text(
            environment["implementation"]["build_configuration"],
            "implementation.build_configuration",
        )
        _bounded_int(environment["limits"]["step_timeout_ms"], "limits.step_timeout_ms", 1)
        _bounded_int(
            environment["limits"]["artifact_max_files"],
            "limits.artifact_max_files",
            1,
        )
        _bounded_int(
            environment["limits"]["artifact_max_bytes"],
            "limits.artifact_max_bytes",
            1,
        )
        _bounded_text(environment["harness"]["name"], "harness.name")
        _bounded_text(environment["harness"]["version"], "harness.version")
        _validate_dependencies(environment["dependencies"])
        container = environment["container"]
        if container is not None:
            closed = _closed_object(container, _CONTAINER_FIELDS, "container")
            _bounded_text(closed["image"], "container.image")
            _optional_text(closed["digest"], "container.digest")
        stored = environment.get("environment_id")
        if not isinstance(stored, str) or not stored.startswith("env-"):
            failures.append("environment.environment_id: expected an env- digest")
        elif stored != environment_id(environment):
            failures.append("environment.environment_id: digest does not match identity")
    except (KeyError, ResultError, TypeError) as error:
        failures.append(str(error))
    return failures


def environment_id(environment: dict[str, Any]) -> str:
    """Derive the stable environment ID from the identity fields."""

    identity = {field: environment[field] for field in _IDENTITY_FIELDS}
    digest = hashlib.sha256(_canonical_bytes(identity)).hexdigest()
    return f"env-{digest[:_MAX_ID_LENGTH]}"


def build_environment(
    *,
    hardware_class: str,
    cpu: str,
    cores: int,
    memory_mib: int,
    os_name: str,
    os_version: str,
    os_kernel: str,
    terminal_profile: str,
    terminal_multiplexer: str | None,
    terminal_term: str | None,
    language: str,
    implementation_version: str,
    build_configuration: str,
    compiler: str | None,
    dependencies: list[dict[str, str]],
    artifact_max_files: int,
    artifact_max_bytes: int,
    step_timeout_ms: int,
    container: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    """Build and validate one complete closed environment record."""

    environment: dict[str, Any] = {
        "container": container,
        "dependencies": sorted(
            dependencies,
            key=lambda entry: entry["name"],
        ),
        "hardware": {
            "class": hardware_class,
            "cores": cores,
            "cpu": cpu,
            "memory_mib": memory_mib,
        },
        "harness": {"name": HARNESS_NAME, "version": HARNESS_VERSION},
        "implementation": {
            "build_configuration": build_configuration,
            "compiler": compiler,
            "language": language,
            "version": implementation_version,
        },
        "limits": {
            "artifact_max_bytes": artifact_max_bytes,
            "artifact_max_files": artifact_max_files,
            "step_timeout_ms": step_timeout_ms,
        },
        "os": {
            "kernel": os_kernel,
            "name": os_name,
            "version": os_version,
        },
        "terminal": {
            "multiplexer": terminal_multiplexer,
            "profile": terminal_profile,
            "term": terminal_term,
        },
    }
    environment["environment_id"] = environment_id(environment)
    failures = validate_environment(environment)
    if failures:
        raise ResultError(f"environment record is malformed: {failures[0]}")
    return environment


def capture_local_environment(
    *,
    hardware_class: str,
    memory_mib: int,
    terminal_profile: str,
    terminal_multiplexer: str | None = None,
    terminal_term: str | None = None,
    build_configuration: str = "local",
    compiler: str | None = None,
    dependencies: list[dict[str, str]] | None = None,
    limits: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Capture the exact environment of the running interpreter."""

    selected_limits = {
        "artifact_max_bytes": 1_048_576,
        "artifact_max_files": 64,
        "step_timeout_ms": 10_000,
        **(limits or {}),
    }
    return build_environment(
        hardware_class=hardware_class,
        cpu=platform.machine() or "unknown",
        cores=os_cpu_count(),
        memory_mib=memory_mib,
        os_name=platform.system(),
        os_version=platform.release(),
        os_kernel=platform.version(),
        terminal_profile=terminal_profile,
        terminal_multiplexer=terminal_multiplexer,
        terminal_term=terminal_term,
        language="python",
        implementation_version=f"{sys.version_info.major}."
        f"{sys.version_info.minor}.{sys.version_info.micro}",
        build_configuration=build_configuration,
        compiler=compiler,
        dependencies=dependencies or [],
        container=None,
        **selected_limits,
    )


def os_cpu_count() -> int:
    """Return the CPU count as a positive integer."""

    return max(1, os.cpu_count() or 1)


def environment_drift(
    reference: dict[str, Any],
    current: dict[str, Any],
) -> list[str]:
    """Return the sorted identity paths where the two records disagree.

    An empty result means the environment is unchanged since the reference
    record; any other result is reportable drift (AVUI-TEST-038).
    """

    drift: list[str] = []
    for field in _IDENTITY_FIELDS:
        if field not in reference or field not in current:
            drift.append(field)
            continue
        if _canonical_bytes(reference[field]) != _canonical_bytes(current[field]):
            drift.append(field)
    return sorted(drift)


__all__ = [
    "ENVIRONMENT_FIELDS",
    "HARNESS_NAME",
    "HARNESS_VERSION",
    "LANGUAGES",
    "build_environment",
    "capture_local_environment",
    "environment_drift",
    "environment_id",
    "validate_environment",
]
