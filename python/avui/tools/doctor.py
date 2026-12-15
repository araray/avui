"""Read-only environment diagnostics for the standalone Python CLI.

``doctor`` is diagnostic-only (AVUI-CLI-011; AVUI-OBS-006): building a
report never creates, repairs, or rewrites a path, never acquires a
terminal, never imports a plugin, and never starts a provider. Everything
the report says about attached runtimes, plugin registries, and secret
providers is injected by the embedding host — the standalone CLI passes
none of it and the checks answer "not configured" truthfully.
"""

from __future__ import annotations

import json
import os
import platform
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence, TextIO

from avui import __version__
from avui.backend import ActiveProbeResults, TerminfoHints, discover_profile
from avui.cli_l10n import write_line
from avui.observability.telemetry_projection import (
    projection_summary,
)
from avui.control import current_implementation_capability_profile
from avui.core import Size
from avui.persistence import (
    DEFAULT_MAX_SNAPSHOT_BYTES,
    DEFAULT_WRITE_INTERVAL_MS,
    MINIMUM_MAX_SNAPSHOT_BYTES,
    MINIMUM_WRITE_INTERVAL_MS,
    SNAPSHOT_SCHEMA,
)
from avui.text import UNICODE_VERSION

MAX_REGISTRY_ENTRIES: int = 2048
MAX_PROVIDERS: int = 64
MAX_SECRET_PROVIDERS: int = 32
MAX_ENV_TEXT_BYTES: int = 128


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


def _bounded_env_text(value: object) -> str | None:
    """Bounded, sanitized single-line text for a terminal environment value."""

    if not isinstance(value, str) or not value:
        return None
    cleaned = "".join(
        character if character.isprintable() else "\ufffd"
        for character in value
    )[:MAX_ENV_TEXT_BYTES]
    return cleaned or None


def _terminal_dimensions() -> dict[str, Any]:
    """Real terminal dimensions, read-only (never resizes or acquires).

    Uses the window-size ioctl on an attached stdout/stderr, then the
    COLUMNS/LINES environment, then reports "unknown" truthfully.
    """

    columns: int | None = None
    rows: int | None = None
    source = "unknown"
    if os.name == "posix":
        import fcntl
        import struct
        import termios

        for stream in (sys.stdout, sys.stderr):
            if not hasattr(stream, "fileno"):
                continue
            try:
                if not os.isatty(stream.fileno()):
                    continue
                packed = fcntl.ioctl(
                    stream.fileno(), termios.TIOCGWINSZ, b"\0" * 8
                )
                rows, columns = struct.unpack("HHHH", packed)[:2]
                if rows and columns:
                    source = "window-size ioctl"
                    break
                rows = columns = None
            except (OSError, ValueError):
                continue
    if columns is None or rows is None:
        try:
            env_columns = int(os.environ.get("COLUMNS", ""))
            env_rows = int(os.environ.get("LINES", ""))
        except ValueError:
            env_columns = env_rows = 0
        if env_columns > 0 and env_rows > 0:
            columns, rows = env_columns, env_rows
            source = "COLUMNS/LINES environment"
    return {
        "columns": columns,
        "rows": rows,
        "source": source,
        "size_env_overridden": bool(os.environ.get("COLUMNS"))
        or bool(os.environ.get("LINES")),
    }


def _environment_section() -> dict[str, Any]:
    """Exact implementation/framework/OS/locale/Unicode identity.

    Read-only standard-library facts only: no environment variable values
    beyond the terminal identifiers, no hostname, no user data.
    """

    profile = current_implementation_capability_profile().to_json()
    raw_implementation = profile.get("implementation")
    implementation: Mapping[str, Any] = (
        raw_implementation if isinstance(raw_implementation, Mapping) else {}
    )
    preferred_encoding: str | None = None
    try:
        import locale

        preferred_encoding = locale.getpreferredencoding(False)
    except (ImportError, ValueError, OSError):  # pragma: no cover - exotic
        preferred_encoding = None
    from avui.text import _unicode

    ucd = _unicode.ucd
    unicode_source = "unicodedataplus"
    selected = getattr(ucd, "__name__", None)
    if isinstance(selected, str) and selected:
        unicode_source = selected
    return {
        "schema": "avui.doctor-environment/v1",
        "implementation": {
            "name": implementation.get("name"),
            "version": implementation.get("version"),
            "package_version": __version__,
            "runtime": implementation.get("runtime"),
        },
        "framework": {
            "unicode_version": UNICODE_VERSION,
            "unicode_data_source": unicode_source,
            "unicode_data_version": ucd.unidata_version,
        },
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "version": platform.version(),
            "machine": platform.machine(),
            "platform": platform.platform(terse=True),
            "python": sys.version.split()[0],
            "python_implementation": platform.python_implementation(),
        },
        "locale": {
            "preferred_encoding": preferred_encoding,
            "filesystem_encoding": sys.getfilesystemencoding(),
            "stdout_encoding": _bounded_env_text(
                getattr(sys.stdout, "encoding", None)
            ),
            "filesystem_encoding_is_ascii": sys.getfilesystemencoding().lower()
            == "ascii",
        },
        "terminal_environment": {
            "term": _bounded_env_text(os.environ.get("TERM")),
            "colorterm": _bounded_env_text(os.environ.get("COLORTERM")),
            "term_program": _bounded_env_text(
                os.environ.get("TERM_PROGRAM")
            ),
        },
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
                "dimensions": _terminal_dimensions(),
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
            # PORT-011: each tier reports its own truth with a reason.
            "tiers": [
                {
                    "name": "vt",
                    "usable": os.name == "nt" and interactive,
                    "detail": (
                        "virtual-terminal tier is the preferred interactive tier"
                        if os.name == "nt" and interactive
                        else "virtual-terminal tier requires terminal input/output"
                        if os.name == "nt"
                        else "virtual-terminal tier is unavailable on this platform"
                    ),
                },
                {
                    "name": "legacy",
                    "usable": os.name == "nt" and interactive,
                    "detail": (
                        "legacy Console tier is the semantic fallback"
                        if os.name == "nt" and interactive
                        else "legacy Console tier requires terminal input/output"
                        if os.name == "nt"
                        else "legacy Console tier is unavailable on this platform"
                    ),
                },
            ],
        },
    ]
    if interactive:
        return _check(
            "backend.availability",
            "ok",
            "an interactive backend and the headless backend are usable",
            {
                "backends": backends,
                "capabilities": {
                    "headless_deterministic": True,
                    "ansi_vt": os.name == "posix",
                    "windows_terminal": os.name == "nt",
                    "render_once": True,
                },
                "profile_cache": {
                    "terminfo_hints": "available",
                    "environment_driven": True,
                },
            },
        )
    return _check(
        "backend.availability",
        "warning",
        "only the headless backend is currently usable",
        {
            "backends": backends,
            "capabilities": {
                "headless_deterministic": True,
                "ansi_vt": os.name == "posix",
                "windows_terminal": os.name == "nt",
                "render_once": True,
            },
            "profile_cache": {
                "terminfo_hints": "available",
                "environment_driven": True,
            },
        },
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


def _cache_target() -> _PathTarget:
    value = os.environ.get("XDG_CACHE_HOME")
    home = os.environ.get("HOME")
    if value:
        root = Path(value)
        if root.is_absolute():
            return _PathTarget("cache", root / "avui", "XDG_CACHE_HOME")
        if home:
            return _PathTarget(
                "cache",
                Path(home) / ".cache" / "avui",
                "HOME fallback",
                "XDG_CACHE_HOME is relative and was ignored",
            )
        return _PathTarget(
            "cache",
            None,
            "XDG_CACHE_HOME",
            "XDG_CACHE_HOME is relative and HOME is unavailable",
        )
    if home:
        return _PathTarget("cache", Path(home) / ".cache" / "avui", "HOME fallback")
    return _PathTarget(
        "cache",
        None,
        "environment",
        "neither XDG_CACHE_HOME nor HOME is available",
    )


def _cache_writability() -> dict[str, Any]:
    observation = _permission_observation(_cache_target())
    return {
        "path": observation["path"],
        "writable": observation["writable"],
        "creatable": observation["creatable"],
        "healthy": observation["healthy"],
        "warning": observation.get("warning"),
    }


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
            "cache_writability": _cache_writability(),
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


def _secrets_check(
    secret_providers: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Secret-provider reachability, reported from injected status only.

    ``doctor`` never starts a provider and never performs a probe that
    could have side effects: the host supplies the reachability verdict.
    """

    if secret_providers is None:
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
    providers = [
        {
            "name": _bounded_env_text(provider.get("name")) or "unknown",
            "reachable": bool(provider.get("reachable")),
            "detail": _bounded_env_text(provider.get("detail")),
        }
        for provider in list(secret_providers)[:MAX_SECRET_PROVIDERS]
    ]
    configured = True
    reachable = all(bool(provider["reachable"]) for provider in providers)
    return _check(
        "secrets.reachability",
        "ok" if reachable else "warning",
        "every configured secret provider is reachable"
        if reachable
        else "one or more configured secret providers are unreachable",
        {
            "configured": configured,
            "reachable": reachable,
            "providers": providers,
            "probe_performed": False,
            "providers_truncated": max(
                0, len(list(secret_providers)) - MAX_SECRET_PROVIDERS
            ),
        },
        ()
        if reachable
        else (
            "check the secret provider configuration and its local endpoint; "
            "doctor never starts providers itself",
        ),
    )


def _registry_check(
    registry_inspection: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """All registry entries with origins/trust/status (AVUI-PLG-015).

    Consumes an injected inspection projection — the P7
    ``avui.registry-inspection/v1`` document, a P2 ``PluginManager``
    inspection/snapshot, or the P3 ``PluginManager::inspection()`` JSON.
    The projection is data: ``doctor`` never imports a plugin and never
    executes a factory. Third-party names outside the reverse-domain
    convention are linted as bounded misconfiguration warnings.
    """

    if registry_inspection is None:
        return None
    raw_entries: Sequence[Mapping[str, Any]] = ()
    if isinstance(registry_inspection.get("entries"), Sequence):
        raw_entries = registry_inspection["entries"]
    else:
        # Registry-kind mapping shape ({"widgets": {name: {...}}, ...}).
        collected: list[Mapping[str, Any]] = []
        for kind_entries in registry_inspection.values():
            if not isinstance(kind_entries, Mapping):
                continue
            for value in kind_entries.values():
                if isinstance(value, Mapping):
                    collected.append(value)
        raw_entries = collected
    warnings: list[str] = []
    entries: list[dict[str, Any]] = []
    dropped = 0
    for item in list(raw_entries)[:MAX_REGISTRY_ENTRIES]:
        name = _bounded_env_text(item.get("name")) or "unknown"
        origin = item.get("origin")
        package = ""
        if isinstance(origin, Mapping):
            package = _bounded_env_text(origin.get("package")) or ""
        elif isinstance(origin, str):
            package = _bounded_env_text(origin) or ""
        entry: dict[str, Any] = {
            "name": name,
            "kind": _bounded_env_text(item.get("kind")) or "",
            "version": _bounded_env_text(item.get("version")) or "",
            "origin_package": package,
            "trust": _bounded_env_text(
                item.get("trust_isolation") or item.get("trustIsolation")
            )
            or "",
            "status": _bounded_env_text(
                item.get("status")
            )
            or "",
        }
        entries.append(entry)
        # §14.3.1: doctor lints non-conforming third-party names.
        third_party = package not in ("", "avui-core")
        name_segment = name.split(":", 1)[-1]
        if third_party and "." not in name_segment:
            warnings.append(
                f"{name}: third-party origin '{package}' should use the "
                "reverse-domain name convention"
            )
        if entry["trust"] == "out-of-process-isolated":
            warnings.append(
                f"{name}: out-of-process isolation is an unimplemented "
                "optional absence (ADR-0006); loading is refused"
            )
    warnings = warnings[:MAX_REGISTRY_ENTRIES]
    dropped = max(0, len(raw_entries) - len(entries))
    if dropped:
        warnings.append(f"{dropped} registry entries omitted by the report bound")
    healthy = dropped == 0
    return _check(
        "plugins.registry",
        "ok" if healthy else "warning",
        "registry entries listed with origin, trust, and status"
        if healthy
        else "registry listing exceeded the report bound",
        {
            "schema": "avui.registry-inspection/v1",
            "entry_count": len(entries),
            "entries": entries,
            "warnings": warnings,
        },
        ()
        if healthy
        else ("reduce the number of registered entries or raise the bound",),
    )


def _provider_health_check(snapshot: Mapping[str, Any]) -> dict[str, Any] | None:
    """Live provider health where attached (AVUI-OBS-009).

    Projects the provider health of the injected runtime diagnostics
    snapshot: state, latency, errors, staleness, retries. Bounded with a
    visible truncation counter; strictly read-only.
    """

    provider_manager = snapshot.get("providerManager")
    if not isinstance(provider_manager, Mapping):
        return None
    providers = provider_manager.get("providers")
    if not isinstance(providers, Sequence) or not providers:
        return None
    projected = []
    for provider in list(providers)[:MAX_PROVIDERS]:
        if not isinstance(provider, Mapping):
            continue
        projected.append(
            {
                "id": _bounded_env_text(provider.get("id"))
                or _bounded_env_text(provider.get("name"))
                or "unknown",
                "state": _bounded_env_text(provider.get("state")) or "",
                "latency_ms": provider.get("latencyMs"),
                "errors": provider.get("errorCount", provider.get("errors")),
                "stale": provider.get("stale", provider.get("staleness")),
                "retries": provider.get("retryCount", provider.get("retries")),
            }
        )
    truncated = max(0, len(providers) - len(projected))
    degraded = any(
        provider["state"] not in ("ready", "ok", "idle", "", None)
        for provider in projected
    )
    return _check(
        "providers.health",
        "warning" if degraded else "ok",
        "provider health projected from the attached runtime"
        if not truncated
        else "provider health projected with visible truncation",
        {
            "providers": projected,
            "truncated": truncated,
        },
        ()
        if not degraded
        else ("inspect the degraded providers through the control plane",),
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


def _telemetry_check(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """Summarize an injected tag-telemetry snapshot (AVUI-OBS-017/TAG-026).

    Projects the bounded query/overlay summary — the same projection the
    dev-inspector tags view renders — so doctor, the inspector, and the
    control plane read one projection. Strictly diagnostic-only: nothing is
    emitted and no engine state is touched.
    """

    try:
        summary = projection_summary(snapshot)
    except Exception:
        return _check(
            "telemetry",
            "warning",
            "telemetry snapshot is not the canonical avui.telemetry/v1 shape",
            {"schema": snapshot.get("schema") if isinstance(snapshot, Mapping) else None},
            (
                "pass the engine's avui.telemetry/v1 snapshot document",
            ),
        )
    query_errors = summary.get("query_errors")
    healthy = summary.get("schema") == "avui.telemetry-projection/v1"
    return _check(
        "telemetry",
        "ok" if healthy and not query_errors else "warning",
        "tag telemetry projection is available"
        if healthy and not query_errors
        else "tag telemetry projection reports query errors"
        if healthy
        else "tag telemetry projection is unavailable",
        {
            "schema": summary.get("schema"),
            "active_queries": summary.get("active_queries"),
            "queries_truncated": summary.get("queries_truncated"),
            "overlay_labels": summary.get("overlay_labels"),
            "overlay_labels_omitted": summary.get("overlay_labels_omitted"),
            "query_errors": query_errors,
            "error_overflow": summary.get("error_overflow"),
        },
        ()
        if healthy and not query_errors
        else (
            "inspect the engine's bounded query error history through the "
            "control plane",
        )
        if healthy
        else (
            "pass the engine's avui.telemetry/v1 snapshot document",
        ),
    )


def build_doctor_report(
    plugin_paths: Sequence[Path] = (),
    *,
    runtime_diagnostics: Mapping[str, Any] | None = None,
    registry_inspection: Mapping[str, Any] | None = None,
    secret_providers: Sequence[Mapping[str, Any]] | None = None,
    telemetry: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Inspect runtime prerequisites without creating or changing any paths.

    ``runtime_diagnostics`` is an optional schema-versioned runtime snapshot
    (``avui.runtime.diagnostics/v1``) injected by an embedding host; the
    standalone CLI passes none and never constructs a runtime (AVUI-CLI-011).
    ``registry_inspection`` is an injected plugin-registry projection (P2/P3
    inspection surface or the P7 ``avui.registry-inspection/v1`` document);
    ``secret_providers`` is the host-reported secret-provider status;
    ``telemetry`` is an optional ``avui.telemetry/v1`` snapshot projected
    onto the bounded doctor telemetry summary. All are data only: this
    function never imports a plugin, starts a provider, or performs any
    reachability probe with side effects.
    """

    terminal, interactive = _terminal_check()
    checks = [
        terminal,
        _backend_check(interactive),
        _paths_check(),
        _persistence_check(),
        _plugins_check(plugin_paths),
        _secrets_check(secret_providers),
    ]
    registry = _registry_check(registry_inspection)
    if registry is not None:
        checks.append(registry)
    if runtime_diagnostics is not None:
        checks.append(_runtime_diagnostics_check(runtime_diagnostics))
        provider_health = _provider_health_check(runtime_diagnostics)
        if provider_health is not None:
            checks.append(provider_health)
    if telemetry is not None:
        checks.append(_telemetry_check(telemetry))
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
        "environment": _environment_section(),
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
    write_line(stream, "doctor.report.header", status=str(report["status"]))
    environment = report.get("environment")
    if isinstance(environment, Mapping):
        write_line(
            stream,
            "doctor.report.environment",
            body=json.dumps(
                dict(environment),
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            ),
        )
    checks = report.get("checks", ())
    if not isinstance(checks, Sequence):
        return
    for value in checks:
        if not isinstance(value, Mapping):
            continue
        write_line(
            stream,
            "doctor.report.check",
            status=str(value.get("status", "")),
            id=str(value.get("id", "")),
            summary=str(value.get("summary", "")),
        )
        write_line(
            stream,
            "doctor.report.details",
            body=json.dumps(
                value.get("details", {}),
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            ),
        )
        remediations = value.get("remediations", ())
        if isinstance(remediations, Sequence):
            for remediation in remediations:
                if isinstance(remediation, str):
                    write_line(
                        stream, "doctor.report.remediation", detail=remediation
                    )


__all__ = ["build_doctor_report", "write_doctor_report"]
