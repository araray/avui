"""Read-only environment diagnostics for the standalone Python CLI."""

from __future__ import annotations

import json
import os
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence, TextIO

from avui.backend import ActiveProbeResults, TerminfoHints, discover_profile
from avui.control import current_implementation_capability_profile
from avui.core import Size
from avui.persistence import (
    DEFAULT_MAX_SNAPSHOT_BYTES,
    DEFAULT_WRITE_INTERVAL_MS,
    MINIMUM_MAX_SNAPSHOT_BYTES,
    MINIMUM_WRITE_INTERVAL_MS,
    SNAPSHOT_SCHEMA,
)


@dataclass(frozen=True, slots=True)
class _PathTarget:
    name: str
    path: Path | None
    source: str
    warning: str | None = None


def _check(
    identifier: str,
    status: str,
    summary: str,
    details: Mapping[str, Any],
    remediations: Sequence[str] = (),
) -> dict[str, Any]:
    return {
        "id": identifier,
        "status": status,
        "summary": summary,
        "details": dict(details),
        "remediations": list(remediations),
    }


def _terminal_check() -> tuple[dict[str, Any], bool]:
    input_is_terminal = sys.stdin.isatty()
    output_is_terminal = sys.stdout.isatty()
    term = os.environ.get("TERM", "")
    interactive = input_is_terminal and output_is_terminal and term != "dumb"
    profile = discover_profile(
        environment=os.environ,
        terminfo=TerminfoHints(),
        probes=ActiveProbeResults(),
        size=Size(80, 24),
        backend_name="ansi-vt" if interactive else "headless",
        backend_version="1.0",
    )
    if interactive:
        summary = "standard input and output provide an interactive terminal"
        remediations: tuple[str, ...] = ()
    else:
        summary = "standard input and output do not provide an interactive terminal"
        remediations = (
            "run from a terminal with usable input/output, or use --render-once "
            "for plain text",
        )
    return (
        _check(
            "terminal.capabilities",
            "ok" if interactive else "warning",
            summary,
            {
                "input_is_terminal": input_is_terminal,
                "output_is_terminal": output_is_terminal,
                "interactive": interactive,
                "capabilities": profile.to_json(),
            },
            remediations,
        ),
        interactive,
    )


def _backend_check(interactive: bool) -> dict[str, Any]:
    backends = [
        {
            "name": "headless",
            "compiled": True,
            "usable": True,
            "detail": "deterministic in-memory backend",
        },
        {
            "name": "ansi-vt",
            "compiled": os.name == "posix",
            "usable": os.name == "posix" and interactive,
            "detail": (
                "interactive POSIX terminal backend is usable"
                if os.name == "posix" and interactive
                else "interactive POSIX terminal backend requires terminal input/output"
                if os.name == "posix"
                else "ANSI/VT backend is unavailable on this platform"
            ),
        },
        {
            "name": "windows-terminal",
            "compiled": os.name == "nt",
            "usable": os.name == "nt" and interactive,
            "detail": (
                "Windows terminal backend is usable"
                if os.name == "nt" and interactive
                else "Windows terminal backend requires terminal input/output"
                if os.name == "nt"
                else "Windows terminal backend is unavailable on this platform"
            ),
        },
    ]
    if interactive:
        return _check(
            "backend.availability",
            "ok",
            "an interactive backend and the headless backend are usable",
            {"backends": backends},
        )
    return _check(
        "backend.availability",
        "warning",
        "only the headless backend is currently usable",
        {"backends": backends},
        (
            "use the headless/render-once backend or attach standard input and "
            "output to a supported terminal",
        ),
    )


def _posix_target(name: str, variable: str, fallback: Path) -> _PathTarget:
    value = os.environ.get(variable)
    home = os.environ.get("HOME")
    if value:
        root = Path(value)
        if root.is_absolute():
            return _PathTarget(name, root / "avui", variable)
        if home:
            return _PathTarget(
                name,
                Path(home) / fallback / "avui",
                "HOME fallback",
                f"{variable} is relative and was ignored",
            )
        return _PathTarget(
            name,
            None,
            variable,
            f"{variable} is relative and HOME is unavailable",
        )
    if home:
        return _PathTarget(name, Path(home) / fallback / "avui", "HOME fallback")
    return _PathTarget(
        name,
        None,
        "environment",
        f"neither {variable} nor HOME is available",
    )


def _default_paths() -> tuple[_PathTarget, ...]:
    if os.name == "nt":
        profile = os.environ.get("USERPROFILE")
        appdata = os.environ.get("APPDATA")
        local = os.environ.get("LOCALAPPDATA")
        config = (
            _PathTarget("config", Path(appdata) / "avui", "APPDATA")
            if appdata
            else _PathTarget(
                "config",
                Path(profile) / "AppData" / "Roaming" / "avui",
                "USERPROFILE fallback",
            )
            if profile
            else _PathTarget(
                "config",
                None,
                "environment",
                "neither APPDATA nor USERPROFILE is available",
            )
        )
        state = (
            _PathTarget("state", Path(local) / "avui", "LOCALAPPDATA")
            if local
            else _PathTarget(
                "state",
                Path(profile) / "AppData" / "Local" / "avui",
                "USERPROFILE fallback",
            )
            if profile
            else _PathTarget(
                "state",
                None,
                "environment",
                "neither LOCALAPPDATA nor USERPROFILE is available",
            )
        )
        return config, state
    return (
        _posix_target("config", "XDG_CONFIG_HOME", Path(".config")),
        _posix_target("state", "XDG_STATE_HOME", Path(".local/state")),
    )


def _nearest_existing_ancestor(path: Path) -> Path | None:
    candidate = path
    while True:
        if candidate.exists():
            return candidate
        if candidate.parent == candidate:
            return None
        candidate = candidate.parent


def _permission_observation(target: _PathTarget) -> dict[str, Any]:
    result: dict[str, Any] = {
        "name": target.name,
        "source": target.source,
        "path": None,
        "exists": False,
        "directory": False,
        "readable": False,
        "writable": False,
        "searchable": False,
        "creatable": False,
        "nearest_existing_ancestor": None,
        "owned_by_invoker": None,
        "group_or_world_writable": None,
        "healthy": False,
    }
    if target.warning is not None:
        result["warning"] = target.warning
    if target.path is None:
        return result
    path = target.path.absolute()
    result["path"] = str(path)
    exists = path.exists()
    directory = path.is_dir()
    result["exists"] = exists
    result["directory"] = directory
    if exists:
        readable = os.access(path, os.R_OK)
        writable = os.access(path, os.W_OK)
        searchable = directory and (os.name == "nt" or os.access(path, os.X_OK))
        result.update(
            readable=readable,
            writable=writable,
            searchable=searchable,
        )
        controlled = True
        if os.name == "posix":
            metadata = path.stat()
            owned = metadata.st_uid == os.geteuid()
            broad_write = bool(metadata.st_mode & (stat.S_IWGRP | stat.S_IWOTH))
            result["owned_by_invoker"] = owned
            result["group_or_world_writable"] = broad_write
            controlled = owned and not broad_write
        result["healthy"] = (
            target.warning is None
            and directory
            and readable
            and writable
            and searchable
            and controlled
        )
        return result
    ancestor = _nearest_existing_ancestor(path.parent)
    if ancestor is None:
        return result
    result["nearest_existing_ancestor"] = str(ancestor)
    creatable = ancestor.is_dir() and os.access(ancestor, os.W_OK | os.X_OK)
    result["creatable"] = creatable
    result["healthy"] = target.warning is None and creatable
    return result


def _paths_check() -> dict[str, Any]:
    paths = [_permission_observation(target) for target in _default_paths()]
    healthy = all(bool(item["healthy"]) for item in paths)
    return _check(
        "paths.permissions",
        "ok" if healthy else "warning",
        "config and state paths are usable"
        if healthy
        else "one or more config/state paths are unusable",
        {"paths": paths},
        ()
        if healthy
        else (
            "set valid user-owned config/state base directories with read, write, "
            "and directory-search permission",
        ),
    )


def _persistence_check() -> dict[str, Any]:
    private_modes = os.name == "posix"
    return _check(
        "persistence.policy",
        "ok" if private_modes else "warning",
        "snapshot bounds and private POSIX storage policy are available"
        if private_modes
        else "snapshot bounds are available but private POSIX modes have no equivalent",
        {
            "schema": SNAPSHOT_SCHEMA,
            "default_max_size_bytes": DEFAULT_MAX_SNAPSHOT_BYTES,
            "minimum_max_size_bytes": MINIMUM_MAX_SNAPSHOT_BYTES,
            "default_write_interval_ms": DEFAULT_WRITE_INTERVAL_MS,
            "minimum_write_interval_ms": MINIMUM_WRITE_INTERVAL_MS,
            "atomic_replace": True,
            "last_known_good_backup": True,
            "advisory_lock": True,
            "state_override_flag": "--state",
            "disable_flag": "--no-persist",
            "private_file_mode": "0600" if private_modes else None,
            "private_directory_mode": "0700" if private_modes else None,
            "permission_equivalent_supported": private_modes,
            "permission_gap_recorded": not private_modes,
        },
        ()
        if private_modes
        else (
            "treat snapshot permissions as a documented platform capability gap",
        ),
    )


def _plugin_observation(spelling: Path) -> dict[str, Any]:
    path = spelling.absolute()
    exists = path.exists()
    directory = path.is_dir()
    readable = exists and os.access(path, os.R_OK)
    searchable = directory and (os.name == "nt" or os.access(path, os.X_OK))
    broad_write: bool | None = None
    safe = True
    if exists and os.name == "posix":
        broad_write = bool(path.stat().st_mode & (stat.S_IWGRP | stat.S_IWOTH))
        safe = not broad_write
    return {
        "path": str(path),
        "exists": exists,
        "directory": directory,
        "readable": readable,
        "searchable": searchable,
        "group_or_world_writable": broad_write,
        "healthy": exists and directory and readable and searchable and safe,
    }


def _plugins_check(plugin_paths: Sequence[Path]) -> dict[str, Any]:
    if not plugin_paths:
        return _check(
            "plugins.hygiene",
            "not-configured",
            "no plugin paths are configured",
            {"paths": []},
            ("pass --plugin-path only for user-controlled plugin directories",),
        )
    paths = [_plugin_observation(path) for path in plugin_paths]
    healthy = all(bool(item["healthy"]) for item in paths)
    return _check(
        "plugins.hygiene",
        "ok" if healthy else "warning",
        "all configured plugin paths are hygienic"
        if healthy
        else "one or more plugin paths are unsafe or unusable",
        {"paths": paths},
        ()
        if healthy
        else (
            "use existing readable directories and remove group/world write "
            "permission from every plugin path",
        ),
    )


def _secrets_check() -> dict[str, Any]:
    return _check(
        "secrets.reachability",
        "not-configured",
        "no process-wide secret provider is configured for the standalone CLI",
        {
            "configured": False,
            "reachable": False,
            "providers": [],
            "probe_performed": False,
        },
        (
            "inject and configure a secret provider before running documents that "
            "contain ${secret:provider/path} references",
        ),
    )


def _runtime_diagnostics_check(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """Summarize an injected runtime diagnostics snapshot (AVUI-OBS-006).

    Only a bounded structural summary is retained here; the full snapshot
    stays queryable through the neutral diagnostics API and the control
    plane, and the check stays strictly diagnostic-only.
    """

    application = snapshot.get("application")
    queue = snapshot.get("queue")
    provider_manager = snapshot.get("providerManager")
    workers = snapshot.get("workers")
    schema = snapshot.get("schema")
    details: dict[str, Any] = {
        "schema": schema,
        "application_state": (
            application.get("state") if isinstance(application, Mapping) else None
        ),
        "queue_total_depth": (
            queue.get("totalDepth") if isinstance(queue, Mapping) else None
        ),
        "provider_count": (
            len(provider_manager.get("providers", ()))
            if isinstance(provider_manager, Mapping)
            else 0
        ),
        "worker_count": (
            len(workers.get("workers", ())) if isinstance(workers, Mapping) else 0
        ),
        "collection_failures": snapshot.get("collectionFailures"),
    }
    healthy = (
        schema == "avui.runtime.diagnostics/v1"
        and details["application_state"] is not None
        and details["queue_total_depth"] is not None
    )
    return _check(
        "runtime.diagnostics",
        "ok" if healthy else "warning",
        "runtime diagnostics snapshot is available"
        if healthy
        else "runtime diagnostics snapshot is unavailable or not schema-versioned",
        details,
        ()
        if healthy
        else (
            "attach an observability-enabled runtime diagnostics collector to "
            "the embedding host",
        ),
    )


def build_doctor_report(
    plugin_paths: Sequence[Path] = (),
    *,
    runtime_diagnostics: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Inspect runtime prerequisites without creating or changing any paths.

    ``runtime_diagnostics`` is an optional schema-versioned runtime snapshot
    (``avui.runtime.diagnostics/v1``) injected by an embedding host; the
    standalone CLI passes none and never constructs a runtime (AVUI-CLI-011).
    """

    terminal, interactive = _terminal_check()
    checks = [
        terminal,
        _backend_check(interactive),
        _paths_check(),
        _persistence_check(),
        _plugins_check(plugin_paths),
        _secrets_check(),
    ]
    if runtime_diagnostics is not None:
        checks.append(_runtime_diagnostics_check(runtime_diagnostics))
    status = (
        "error"
        if any(item["status"] == "error" for item in checks)
        else "degraded"
        if any(item["status"] == "warning" for item in checks)
        else "ok"
    )
    return {
        "schema": "avui.doctor/v1",
        "status": status,
        "capability_profile": current_implementation_capability_profile().to_json(),
        "checks": checks,
    }


def write_doctor_report(
    report: Mapping[str, Any], stream: TextIO, *, json_format: bool
) -> None:
    """Write stable machine-readable or compact human-readable diagnostics."""

    if json_format:
        json.dump(report, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")
        return
    stream.write(f"AVUI doctor: {report['status']}\n")
    checks = report.get("checks", ())
    if not isinstance(checks, Sequence):
        return
    for value in checks:
        if not isinstance(value, Mapping):
            continue
        stream.write(
            f"[{value.get('status', '')}] {value.get('id', '')}: "
            f"{value.get('summary', '')}\n"
        )
        stream.write(
            "  details: "
            + json.dumps(
                value.get("details", {}),
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            )
            + "\n"
        )
        remediations = value.get("remediations", ())
        if isinstance(remediations, Sequence):
            for remediation in remediations:
                if isinstance(remediation, str):
                    stream.write(f"  remediation: {remediation}\n")


__all__ = ["build_doctor_report", "write_doctor_report"]
