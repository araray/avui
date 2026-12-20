"""Standalone AVUI declarative command-line interface."""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import os
import stat
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Sequence, TextIO, cast

import yaml  # type: ignore[import-untyped]

from avui import agent_ui_profile
from avui._agent_profile import release_identity_verdict
from avui._release_identity import distribution_version
from avui.backend import BackendError, HeadlessBackend, HeadlessConfig
from avui.config_schema import (
    app_schema,
    lint_catalog,
    profile_matrix,
    published_schema_text,
)
from avui.core import Size

from .config import (
    CompositionOptions,
    ConstructionPlanOptions,
    ConstructionResult,
    DeclarativeRuntimeHost,
    LayoutContentError,
    LayoutExplanationError,
    LayoutSelectorError,
    PlainRenderError,
    RegistryValidationOptions,
    RuntimeConstructionError,
    RuntimeHostConfig,
    RuntimeHostError,
    SecurityValidationOptions,
    SemanticValidationOptions,
    StructuralValidationOptions,
    TrustStance,
    build_app_inspection,
    build_layout_explanation,
    classify_app_security,
    load_fully_validated_app,
    layout_explanation_text,
    normalize_app_document,
    render_plain_frame,
)
from .cli_migration import configure_migrate_parser, dispatch_config_migrate_command
from .cli_l10n import translate, write_line
from .cli_recording import (
    RecordingContentFault,
    RecordingUsageFault,
    configure_record_parser,
    configure_replay_parser,
    fps_value,
    handle_replay,
    install_recording_runner,
    write_recording_metadata,
)
from .control import current_implementation_capability_profile
from .control.reload_client import (
    ReloadTransport,
    prepare_reload_document,
    send_reload_request,
)
from .config.reload import ReloadValidationError
from .doctor import build_doctor_report, write_doctor_report
from .errors import AvuiError, ErrorCategory
from .observability import LogCategory, LogLevel, ObservabilityConfig, ObservabilitySession
from .observability.logs import LogRecord
from .persistence.crash_report import (
    build_crash_report,
    load_crash_report,
    render_crash_chain,
    resolve_crash_report_path,
    summarize_crash_report,
    write_crash_report,
    write_diagnostics_export,
)
from .persistence.recording import (
    ApplicationRecorder,
    RecordingError,
    RecordingIOError,
    RecordingMetadata,
)
from .runtime import AppState, RuntimeSessionConfig, VirtualClock
from .text import ControlPolicy, SanitizeOptions, sanitize
from .widgets import (
    AgentCompletionRegistry,
    ReplAdapterDiagnostic,
    ReplAdapterDiscoveryOptions,
    ReplAdapterKind,
    ReplAdapterPluginLoader,
    ReplAdapterRegistry,
)

_VALIDATION_SCHEMA = "avui.validation/v1"
_VERSION_SCHEMA = "avui.version/v1"
_CLI_TEXT_OPTIONS = SanitizeOptions(control=ControlPolicy.DROP)


def _safe_cli_text(value: object) -> str:
    return sanitize(str(value), _CLI_TEXT_OPTIONS).replace("\n", " ").strip()


class CliEnvironmentError(AvuiError):
    """A CLI environment fault that stops the command before any action."""

    default_code = "cli.environment"
    default_category = ErrorCategory.IO
    default_remediation = (
        "Correct the environment fault (path, permissions, terminal) and retry."
    )


_LOG_LINE_MAX_BYTES = 512
_LOG_LINE_MAX_COUNT = 4096
_LOG_TRUNCATION_MARKER = (
    f"[avui log truncated after {_LOG_LINE_MAX_COUNT} lines]"
)
_LOG_LEVEL_CHOICES = tuple(item.value for item in LogLevel)
_DEFAULT_LOG_LEVEL = "info"
_LOG_LEVELS_BY_SEVERITY = {
    "info": LogLevel.INFO,
    "warning": LogLevel.WARNING,
    "error": LogLevel.ERROR,
}


class _LogFileSink:
    """Bounded, sanitized, append-only ``--log`` file sink (C1 parity).

    Every line is control-sanitized and truncated to 512 bytes; the file is
    capped at 4096 lines with one visible truncation marker. The sink never
    writes stdout/stderr, so routing stays terminal-safe while a backend
    owns the screen.
    """

    def __init__(self, path: Path) -> None:
        self._handle = path.open("a", encoding="utf-8")
        self._lines = 0
        self._overflowed = False

    def __call__(self, record: LogRecord) -> None:
        self.write_line(f"{record.level.value} {record.message}")

    def write_line(self, line: str) -> None:
        if self._handle.closed:
            return
        if self._lines >= _LOG_LINE_MAX_COUNT:
            if not self._overflowed:
                self._overflowed = True
                self._handle.write(_LOG_TRUNCATION_MARKER + "\n")
            return
        self._handle.write(_safe_cli_text(line[:_LOG_LINE_MAX_BYTES]) + "\n")
        self._lines += 1

    def close(self) -> None:
        self._handle.close()


class _CliLogRouter:
    """Routes CLI diagnostics through the O1 observability session.

    Records flow through one bounded ``ObservabilitySession`` whose only
    sink is the injected ``--log`` file: publication is writer-owned, sink
    failures are contained by the session, and no record ever touches
    stdout/stderr — there is no global handler anywhere on this path.
    """

    def __init__(self, path: Path, level: str) -> None:
        self._threshold = LogLevel(level)
        self._sink = _LogFileSink(path)
        self._session = ObservabilitySession(
            ObservabilityConfig(log_default_level=LogLevel.DEBUG),
            sinks=(self._sink,),
        )

    @property
    def threshold(self) -> LogLevel:
        return self._threshold

    def command_started(self, command: str) -> None:
        self._emit(
            LogLevel.INFO,
            LogCategory.LIFECYCLE,
            f"command {command} started",
            {"command": command},
        )

    def command_finished(self, command: str, exit_code: int) -> None:
        self._emit(
            LogLevel.INFO if exit_code == 0 else LogLevel.ERROR,
            LogCategory.LIFECYCLE,
            f"command {command} finished",
            {"command": command, "exit": exit_code},
        )

    def diagnostic(
        self,
        *,
        severity: str,
        code: str,
        message: str,
        object_path: str,
        file: str,
        line: int,
        column: int,
    ) -> None:
        level = _LOG_LEVELS_BY_SEVERITY.get(severity, LogLevel.INFO)
        if level.rank < self._threshold.rank:
            return
        composed = f"{code}: {message}"
        if object_path:
            composed += f" [{object_path}]"
        composed += f" ({file}:{line}:{column})"
        fields: dict[str, Any] = {"code": code, "file": file, "line": line, "column": column}
        if object_path:
            fields["objectPath"] = object_path
        self._emit(level, LogCategory.CONFIG, composed, fields)

    def fault(self, message: str) -> None:
        # C1 LogSink parity: mirrored human-facing diagnostics are
        # warning-class and suppressed only at `--log-level error`.
        if self._threshold is LogLevel.ERROR:
            return
        self._emit(LogLevel.WARNING, LogCategory.LIFECYCLE, f"avui: {message}")

    def close(self) -> None:
        self._session.close()

    def _emit(
        self,
        level: LogLevel,
        category: LogCategory,
        message: str,
        fields: dict[str, Any] | None = None,
    ) -> None:
        if level.rank < self._threshold.rank:
            return
        self._session.emit_log(category, level, message, fields)
        self._session.publish()


def _open_log_router(args: argparse.Namespace) -> _CliLogRouter | None:
    """Open the injected ``--log`` sink, or return None when logging is off.

    Runs before any handler so an unopenable log target is an environment
    fault (exit 2) before terminal acquisition, and ``--log-level`` is
    validated even without a ``--log`` target.
    """

    level = getattr(args, "log_level", None) or _DEFAULT_LOG_LEVEL
    if level not in _LOG_LEVEL_CHOICES:
        raise CliEnvironmentError(
            translate("cli.log_level.invalid"),
            context={"flag": "--log-level"},
        )
    path = getattr(args, "log", None)
    if path is None:
        return None
    try:
        return _CliLogRouter(Path(path), level)
    except OSError:
        raise CliEnvironmentError(
            translate("cli.log.unopenable", path=_safe_cli_text(str(path))),
            context={"flag": "--log"},
        ) from None


def _stderr_fault(router: _CliLogRouter | None, message: str) -> None:
    """Write one human-facing fault line to stderr and mirror it into the log."""

    sys.stderr.write(f"avui: {message}\n")
    if router is not None:
        router.fault(message)


def _plugin_path_hygiene_fault(paths: Sequence[Path]) -> str | None:
    """Return the first AVUI-SEC-007 plugin-path hygiene violation, if any."""

    for spelling in paths:
        path = Path(spelling)
        rendered = _safe_cli_text(str(path))
        if not path.is_dir():
            return translate("cli.plugin_path.not_directory", path=rendered)
        if os.name == "posix":
            details = path.stat()
            if details.st_uid != os.getuid():
                return translate(
                    "cli.plugin_path.not_owned", path=rendered
                )
            if details.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                return translate(
                    "cli.plugin_path.group_writable", path=rendered
                )
        elif _windows_plugin_path_world_writable(path):
            return translate(
                "cli.plugin_path.group_writable", path=rendered
            )
    return None


def _windows_plugin_path_world_writable(path: Path) -> bool:
    """Windows form of the world-writable plugin-path rule (Everyone-write
    DACL grant), mirroring avui.plugins.discovery."""
    from avui.plugins.discovery import _windows_everyone_writable

    return _windows_everyone_writable(path)


def _require_plugin_path_hygiene(
    router: _CliLogRouter | None, paths: Sequence[Path]
) -> int:
    fault = _plugin_path_hygiene_fault(paths)
    if fault is None:
        return 0
    _stderr_fault(router, fault)
    return 2


class _Parser(argparse.ArgumentParser):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)


def _argument_value(spelling: str) -> Any:
    try:
        return json.loads(spelling)
    except json.JSONDecodeError:
        return spelling


def _arguments(assignments: list[str]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for assignment in assignments:
        name, separator, spelling = assignment.partition("=")
        if not separator or not name:
            raise ValueError(translate("cli.set.invalid"))
        values[name] = _argument_value(spelling)
    return values


def _trusted_capabilities() -> frozenset[str]:
    grants: set[str] = set()
    profiles = profile_matrix().get("profiles")
    if not isinstance(profiles, dict):
        return frozenset()
    for profile in profiles.values():
        capabilities = (
            profile.get("capabilities") if isinstance(profile, dict) else None
        )
        if not isinstance(capabilities, dict):
            continue
        grants.update(
            name for name, policy in capabilities.items() if policy == "allowlisted"
        )
    return frozenset(grants)


def _plugin_path(document: object, config: Path, index: int, spelling: str) -> Path:
    selected = Path(spelling)
    if selected.is_absolute():
        return selected
    source = ""
    location_for = getattr(document, "location_for", None)
    if callable(location_for):
        location = location_for(f"/plugins/{index}/path")
        source = getattr(location, "file", "")
    base = (
        Path(source).parent
        if isinstance(source, str) and source and not source.startswith("<")
        else config.parent
    )
    return (base / selected).resolve(strict=False)


def _load_repl_adapter_plugins(
    args: argparse.Namespace, document: object
) -> tuple[
    ReplAdapterRegistry | None,
    AgentCompletionRegistry | None,
    tuple[ReplAdapterDiagnostic, ...],
]:
    value = getattr(document, "value", None)
    declarations = value.get("plugins") if isinstance(value, dict) else None
    if not isinstance(declarations, list) or not declarations:
        return None, None, ()
    allowlist: set[str] = set()
    roots: list[Path] = list(args.plugin_paths)
    explicit: list[Path] = []
    versions: list[tuple[str, str]] = []
    capabilities: list[tuple[str, frozenset[str]]] = []
    for index, declaration in enumerate(declarations):
        if not isinstance(declaration, dict):
            continue
        name = declaration.get("name")
        if not isinstance(name, str):
            continue
        allowlist.add(name)
        version = declaration.get("version")
        if isinstance(version, str):
            versions.append((name, version))
        selected_capabilities = declaration.get("capabilities")
        capabilities.append(
            (
                name,
                frozenset(
                    item for item in selected_capabilities if isinstance(item, str)
                )
                if isinstance(selected_capabilities, list)
                else frozenset(),
            )
        )
        path = declaration.get("path")
        if not isinstance(path, str):
            continue
        resolved = _plugin_path(document, args.config, index, path)
        if resolved.name.endswith(".avui-repl-plugin.json") or resolved.is_file():
            explicit.append(resolved)
            roots.append(resolved.parent)
        else:
            roots.append(resolved)
    unique_roots = tuple(dict.fromkeys(path.resolve(strict=False) for path in roots))
    registry = ReplAdapterRegistry()
    trusted = (
        frozenset(allowlist) if args.trust == TrustStance.TRUSTED.value else frozenset()
    )
    try:
        report = ReplAdapterPluginLoader(registry).discover(
            ReplAdapterDiscoveryOptions(
                unique_roots,
                frozenset(allowlist),
                trusted,
                _trusted_capabilities() if trusted else frozenset(),
                hardened=args.hardened_plugins,
                explicit_manifests=tuple(explicit),
                selected_versions=tuple(versions),
                declared_capabilities=tuple(capabilities),
            )
        )
    except Exception as error:
        return (
            registry,
            None,
            (
                ReplAdapterDiagnostic(
                    "agent-adapter.options",
                    " ".join(str(error).split())[:512],
                    str(args.config),
                ),
            ),
        )
    diagnostics = list(report.diagnostics)
    missing = sorted(allowlist - set(report.loaded_plugins))
    for name in missing:
        diagnostics.append(
            ReplAdapterDiagnostic(
                "agent-adapter.missing",
                f"selected optional adapter package {name!r} did not load",
                str(args.config),
            )
        )
    completions = AgentCompletionRegistry()
    for name in report.loaded_adapters:
        registration = registry.lookup(name)
        if (
            registration is None
            or registration.descriptor.kind is not ReplAdapterKind.COMPLETION
        ):
            continue
        try:
            registry.install_completion(name, {}, completions)
        except Exception as error:
            diagnostics.append(
                ReplAdapterDiagnostic(
                    "agent-adapter.install",
                    " ".join(str(error).split())[:512],
                    registration.descriptor.origin.path_or_uri,
                )
            )
    return registry, completions, tuple(diagnostics)


def _load(args: argparse.Namespace) -> ConstructionResult:
    arguments = _arguments(args.assignments)
    trust = TrustStance(args.trust)
    grants = _trusted_capabilities() if trust is TrustStance.TRUSTED else frozenset()
    return load_fully_validated_app(
        args.config,
        CompositionOptions(arguments=arguments),
        StructuralValidationOptions(strict_unknown_keys=args.strict),
        RegistryValidationOptions(
            profile_override=args.profile,
            allow_optional_plugin_declarations=getattr(
                args, "allow_optional_plugin_declarations", False
            ),
        ),
        SemanticValidationOptions(strict=args.strict),
        SecurityValidationOptions(
            trust=trust,
            profile_override=args.profile,
            granted_capabilities=grants,
            no_shell=args.no_shell,
        ),
        ConstructionPlanOptions(
            profile_override=args.profile,
            strict_unknown_keys=args.strict,
        ),
    )


def _classification(result: ConstructionResult) -> dict[str, bool | list[str]]:
    if result.source.document is None:
        return {
            "executable_artifact": False,
            "requested_capabilities": [],
            "required_capabilities": [],
        }
    return classify_app_security(result.source.document).to_json()


def _exit_code(result: ConstructionResult) -> int:
    if result.source.environment_error:
        return 2
    return 1 if result.has_errors else 0


def _validation_json(
    result: ConstructionResult, config: Path, trust: str
) -> dict[str, Any]:
    return {
        "schema": _VALIDATION_SCHEMA,
        "ok": result.ok,
        "environment_error": result.source.environment_error,
        "config": str(config),
        "trust": trust,
        "classification": _classification(result),
        "diagnostics": [item.to_json() for item in result.source.diagnostics],
    }


def _write_validation_text(
    result: ConstructionResult,
    config: Path,
    stream: TextIO,
    router: _CliLogRouter | None = None,
) -> None:
    _write_diagnostics(result, config, stream, router)
    classification = _classification(result)
    artifact = "executable" if classification["executable_artifact"] else "inert"
    required = cast(list[str], classification["required_capabilities"])
    requested = cast(list[str], classification["requested_capabilities"])
    write_line(stream, "cli.validation.classification", artifact=artifact)
    write_line(
        stream,
        "cli.validation.required_capabilities"
        if required
        else "cli.validation.required_capabilities_none",
        capabilities=", ".join(required),
    )
    write_line(
        stream,
        "cli.validation.requested_capabilities"
        if requested
        else "cli.validation.requested_capabilities_none",
        capabilities=", ".join(requested),
    )
    write_line(
        stream,
        "cli.validation.verdict",
        verdict="valid" if result.ok else "invalid",
        config=str(config),
    )


def _write_diagnostics(
    result: ConstructionResult,
    config: Path,
    stream: TextIO,
    router: _CliLogRouter | None = None,
) -> None:
    for diagnostic in result.source.diagnostics:
        location = diagnostic.location
        file_name = location.file or str(config)
        stream.write(
            f"{file_name}:{location.line}:{location.column}: "
            f"{diagnostic.severity.value} {diagnostic.code}: {diagnostic.message}"
        )
        if diagnostic.object_path:
            stream.write(f" [{diagnostic.object_path}]")
        stream.write("\n")
        if diagnostic.suggestion:
            stream.write(f"  suggestion: {diagnostic.suggestion}\n")
        if router is not None:
            router.diagnostic(
                severity=diagnostic.severity.value,
                code=diagnostic.code,
                message=diagnostic.message,
                object_path=diagnostic.object_path,
                file=file_name,
                line=location.line,
                column=location.column,
            )


def _validate(args: argparse.Namespace) -> int:
    router = getattr(args, "log_router", None)
    usage = _require_plugin_path_hygiene(router, args.plugin_paths)
    if usage:
        return usage
    try:
        result = _load(args)
    except ValueError as error:
        _stderr_fault(router, str(error))
        return 2
    try:
        if args.output_format == "json":
            json.dump(
                _validation_json(result, args.config, args.trust),
                sys.stdout,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            sys.stdout.write("\n")
        else:
            _write_validation_text(result, args.config, sys.stdout, router)
    except (OSError, UnicodeError) as error:
        _stderr_fault(
            router,
            translate("cli.validation.write_failed", reason=_safe_cli_text(error)),
        )
        return 2
    return _exit_code(result)


def _write_inspection_text(report: dict[str, Any], stream: TextIO) -> None:
    classification = report["classification"]
    artifact = "executable" if classification["executable_artifact"] else "inert"
    write_line(stream, "cli.inspection.header", config=str(report["config"]))
    write_line(
        stream, "cli.inspection.status", verdict="valid" if report["ok"] else "invalid"
    )
    write_line(
        stream,
        "cli.inspection.profile",
        profile=str(report["profile"] or "unresolved"),
    )
    write_line(stream, "cli.inspection.trust", stance=str(report["trust"]))
    write_line(stream, "cli.validation.classification", artifact=artifact)
    sections = report["sections"]
    write_line(stream, "cli.inspection.sections", count=len(sections))
    for section in sections:
        write_line(
            stream,
            "cli.inspection.section",
            name=str(section["name"]),
            kind=str(section["kind"]),
            size=str(section["size"]),
        )
    references = report["references"]
    write_line(stream, "cli.inspection.references", count=len(references))
    for reference in references:
        target = reference["target"] or "unresolved"
        property_path = reference["property_path"]
        suffix = f".{property_path}" if property_path else ""
        write_line(
            stream,
            "cli.inspection.reference",
            object_path=str(reference["object_path"]),
            spelling=str(reference["spelling"]),
            namespace=str(reference["namespace"] or "invalid"),
            target=f"{target}{suffix}",
        )
    graphs = report["graphs"]
    write_line(
        stream,
        "cli.inspection.graph",
        providers=len(graphs["providers"]["nodes"]),
        provider_edges=len(graphs["providers"]["edges"]),
        models=len(graphs["models"]["nodes"]),
        model_edges=len(graphs["models"]["edges"]),
        bindings=len(graphs["bindings"]["edges"]),
    )
    files = {
        item["location"]["file"]
        for item in report["provenance"]
        if item["location"]["file"]
    }
    write_line(
        stream,
        "cli.inspection.provenance",
        nodes=len(report["provenance"]),
        files=len(files),
    )


def _inspect(args: argparse.Namespace) -> int:
    router = getattr(args, "log_router", None)
    usage = _require_plugin_path_hygiene(router, args.plugin_paths)
    if usage:
        return usage
    try:
        result = _load(args)
    except ValueError as error:
        _stderr_fault(router, str(error))
        return 2
    report = build_app_inspection(result, args.config, TrustStance.INSPECT_ONLY)
    report["capability_profile"] = current_implementation_capability_profile().to_json()
    try:
        if args.output_format == "json":
            json.dump(report, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
            sys.stdout.write("\n")
        else:
            _write_inspection_text(report, sys.stdout)
            _write_diagnostics(result, args.config, sys.stdout, router)
    except (OSError, UnicodeError) as error:
        _stderr_fault(
            router,
            translate("cli.inspection.write_failed", reason=_safe_cli_text(error)),
        )
        return 2
    return _exit_code(result)


def _canonical_text(value: dict[str, Any], output_format: str) -> str:
    if output_format == "json":
        return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    return cast(
        str,
        yaml.safe_dump(
            value,
            allow_unicode=True,
            default_flow_style=False,
            sort_keys=True,
        ),
    )


def _artifact_identifier(kind: str, artifact: dict[str, Any]) -> str:
    field = "x-avui-schema" if kind == "app" else "schema"
    identifier = artifact.get(field)
    if not isinstance(identifier, str):
        raise ValueError(f"published {kind} artifact has no version identifier")
    return identifier


def _schema(args: argparse.Namespace) -> int:
    router = getattr(args, "log_router", None)
    loaders = {
        "app": app_schema,
        "profiles": profile_matrix,
        "lints": lint_catalog,
    }
    try:
        artifact = loaders[args.kind]()
        if args.output_format == "json":
            sys.stdout.write(published_schema_text(args.kind))
            return 0
        identifier = _artifact_identifier(args.kind, artifact)
        write_line(sys.stdout, "cli.schema.kind", kind=str(args.kind))
        write_line(sys.stdout, "cli.schema.identity", identifier=identifier)
        if args.kind == "profiles":
            profiles = artifact.get("profiles")
            count = len(profiles) if isinstance(profiles, dict) else 0
            write_line(sys.stdout, "cli.schema.profiles", count=count)
        elif args.kind == "lints":
            lints = artifact.get("lints")
            count = len(lints) if isinstance(lints, list) else 0
            write_line(sys.stdout, "cli.schema.lints", count=count)
    except (OSError, UnicodeError) as error:
        _stderr_fault(
            router, translate("cli.schema.write_failed", reason=_safe_cli_text(error))
        )
        return 2
    return 0


def _version_report() -> dict[str, Any]:
    version = distribution_version()
    build_identity = agent_ui_profile().build_identity
    verdict = release_identity_verdict(version, build_identity)
    return {
        "schema": _VERSION_SCHEMA,
        "tool": {"name": "avui", "version": version},
        "identity": {
            "version": version,
            "buildIdentity": build_identity,
            "status": verdict.status,
            "promotable": verdict.promotable,
            "reasons": list(verdict.reasons),
        },
        "artifacts": {
            "app": _artifact_identifier("app", app_schema()),
            "profiles": _artifact_identifier("profiles", profile_matrix()),
            "lints": _artifact_identifier("lints", lint_catalog()),
        },
        "abi": {
            "status": "not-published",
            "version": None,
        },
    }


def _version(args: argparse.Namespace) -> int:
    router = getattr(args, "log_router", None)
    report = _version_report()
    try:
        if args.output_format == "json":
            json.dump(report, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
            sys.stdout.write("\n")
            return 0
        artifacts = report["artifacts"]
        abi = report["abi"]
        identity = report["identity"]
        write_line(
            sys.stdout, "cli.version.banner", version=str(report["tool"]["version"])
        )
        write_line(
            sys.stdout,
            "cli.version.identity",
            version=str(identity["version"]),
            status=str(identity["status"]),
        )
        write_line(
            sys.stdout, "cli.version.application_schema", identifier=str(artifacts["app"])
        )
        write_line(
            sys.stdout,
            "cli.version.profile_matrix",
            identifier=str(artifacts["profiles"]),
        )
        write_line(
            sys.stdout, "cli.version.lint_catalog", identifier=str(artifacts["lints"])
        )
        write_line(sys.stdout, "cli.version.abi", status=str(abi["status"]))
    except (OSError, UnicodeError) as error:
        _stderr_fault(
            router, translate("cli.version.write_failed", reason=_safe_cli_text(error))
        )
        return 2
    return 0


def _profile(args: argparse.Namespace) -> int:
    """AGT-034: the pipe-runnable, terminal-free profile probe."""

    router = getattr(args, "log_router", None)
    profile = agent_ui_profile()
    try:
        if args.output_format == "json":
            json.dump(
                profile.to_json(), sys.stdout, ensure_ascii=False, indent=2, sort_keys=True
            )
            sys.stdout.write("\n")
            return 0
        write_line(
            sys.stdout,
            "cli.profile.banner",
            name=profile.profile_name,
            revision=profile.profile_revision,
        )
        write_line(
            sys.stdout, "cli.profile.identity", version=profile.distribution_version
        )
        write_line(
            sys.stdout,
            "cli.profile.build",
            identity=profile.build_identity if profile.build_identity else "none",
        )
        write_line(sys.stdout, "cli.profile.widgets", count=len(profile.widgets))
        write_line(
            sys.stdout, "cli.profile.operations", count=len(profile.operations)
        )
        write_line(
            sys.stdout, "cli.profile.backends", names=", ".join(profile.backends)
        )
        write_line(
            sys.stdout,
            "cli.profile.claims",
            bounded="supported (test-backed)" if profile.bounded_queues
            else "unsupported",
        )
        write_line(
            sys.stdout,
            "cli.profile.cancellation",
            cancellation="supported (test-backed)" if profile.cancellation
            else "unsupported",
        )
    except (OSError, UnicodeError) as error:
        _stderr_fault(
            router, translate("cli.profile.write_failed", reason=_safe_cli_text(error))
        )
        return 2
    return 0


def _atomic_write(path: Path, contents: str) -> None:
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary_name = stream.name
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
        temporary_name = None
    finally:
        if temporary_name is not None:
            try:
                Path(temporary_name).unlink()
            except OSError:
                pass


def _atomic_write_new(path: Path, contents: str) -> None:
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary_name = stream.name
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary_name, path)
    finally:
        if temporary_name is not None:
            try:
                Path(temporary_name).unlink()
            except OSError:
                pass


def _normalize(args: argparse.Namespace) -> int:
    router = getattr(args, "log_router", None)
    if args.out is not None and args.out.resolve(strict=False) == args.config.resolve(
        strict=False
    ):
        _stderr_fault(router, translate("cli.normalize.refuses_overwrite"))
        return 2
    load_args = argparse.Namespace(
        config=args.config,
        assignments=[],
        strict=False,
        profile=None,
        trust=TrustStance.INSPECT_ONLY.value,
        no_shell=False,
    )
    result = _load(load_args)
    if not result.ok:
        if args.output_format == "json":
            json.dump(
                _validation_json(result, args.config, load_args.trust),
                sys.stderr,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            sys.stderr.write("\n")
        else:
            _write_validation_text(result, args.config, sys.stderr, router)
        return _exit_code(result)
    try:
        contents = _canonical_text(normalize_app_document(result), args.output_format)
        if args.out is None:
            sys.stdout.write(contents)
        else:
            _atomic_write(args.out, contents)
    except (OSError, UnicodeError, ValueError) as error:
        _stderr_fault(
            router,
            translate(
                "cli.normalize.write_failed", reason=_safe_cli_text(error)
            ),
        )
        return 2
    for diagnostic in result.source.diagnostics:
        if diagnostic.severity.value != "error":
            location = diagnostic.location
            sys.stderr.write(
                f"{location.file}:{location.line}:{location.column}: "
                f"{diagnostic.severity.value} {diagnostic.code}: "
                f"{diagnostic.message}\n"
            )
            if router is not None:
                router.diagnostic(
                    severity=diagnostic.severity.value,
                    code=diagnostic.code,
                    message=diagnostic.message,
                    object_path=diagnostic.object_path,
                    file=location.file or str(args.config),
                    line=location.line,
                    column=location.column,
                )
    return 0


def _migrate(args: argparse.Namespace) -> int:
    """Route ``config migrate`` through the integrated B02-M3 adapter.

    The adapter (``avui.cli_migration``) owns the option model, the
    no-clobber pipeline, and the stable exit classes; the central CLI owns
    the stream routing: the document stream always goes to stdout, the
    report goes to stdout (or stderr when the document occupies stdout),
    and every failure carries its diagnostic on stderr.
    """

    router = getattr(args, "log_router", None)
    arguments = [
        "migrate",
        str(args.config),
        "--to",
        str(args.target),
        *(["--out", str(args.out)] if getattr(args, "out", None) else []),
        *(["--dry-run"] if getattr(args, "dry_run", False) else []),
        *(["--report", str(args.report)] if getattr(args, "report", None) else []),
        *(["--force"] if getattr(args, "force", False) else []),
        *(["--format", str(args.format)] if getattr(args, "format", None) else []),
    ]
    report = dispatch_config_migrate_command(arguments)
    json_format = getattr(args, "format", "text") == "json"
    if report.document_text is not None:
        sys.stdout.write(report.document_text)
    success = report.exit_code == 0
    stream = sys.stderr if (not success or report.report_to_stderr) else sys.stdout
    if json_format and report.machine is not None:
        json.dump(
            report.machine,
            stream,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        stream.write("\n")
    elif not json_format:
        stream.write(report.human)
        stream.flush()
    if not success and router is not None:
        router.fault(report.human.splitlines()[0] if report.human else "error")
    return report.exit_code


def _declared_count(value: Any, key: str) -> int:
    if not isinstance(value, dict):
        return 0
    declared = value.get(key)
    return len(declared) if isinstance(declared, (dict, list)) else 0


def _run_safe_mode(args: argparse.Namespace) -> int:
    router = getattr(args, "log_router", None)
    values = vars(args).copy()
    values.update(
        trust=TrustStance.INSPECT_ONLY.value,
        no_shell=True,
        allow_optional_plugin_declarations=True,
    )
    load_args = argparse.Namespace(**values)
    try:
        result = _load(load_args)
    except ValueError as error:
        _stderr_fault(router, str(error))
        return 2
    if not result.ok or result.plan is None:
        _write_diagnostics(result, args.config, sys.stderr, router)
        return _exit_code(result)

    plan = result.plan.to_json()
    application = plan.get("application")
    declarations = plan.get("declarations")
    if not isinstance(application, dict):
        _stderr_fault(router, "construction plan has no application metadata")
        return 2
    classification = _classification(result)
    artifact = "executable" if classification["executable_artifact"] else "inert"
    application_id = str(application.get("id", ""))
    crash_path = (
        args.crash_report
        if args.crash_report is not None
        else resolve_crash_report_path(application_id)
    )
    crash_report: dict[str, object] | None = None
    crash_line = translate("cli.safe_mode.crash_report_absent")
    crash_summary_line = translate("cli.safe_mode.crash_summary_absent")
    crash_chain_lines: tuple[str, ...] = ()
    if crash_path.exists():
        try:
            crash_report = load_crash_report(crash_path)
            summary = summarize_crash_report(crash_path, crash_report)
            crash_line = translate(
                "cli.safe_mode.crash_report", path=_safe_cli_text(summary.path)
            )
            crash_summary_line = translate(
                "cli.safe_mode.crash_summary",
                kind=str(summary.kind),
                summary=str(summary.summary),
            )
            # The displayed surface is the exported artifact, byte for
            # byte: render_crash_chain renders exactly what
            # write_crash_text_export writes (OBS-033).
            crash_chain_lines = tuple(
                render_crash_chain(crash_report).splitlines()
            )
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
            crash_line = translate("cli.safe_mode.crash_report_unreadable")
            crash_summary_line = translate("cli.safe_mode.crash_summary_unavailable")
            crash_chain_lines = ()
    diagnostics_line = translate("cli.safe_mode.diagnostics_not_requested")
    if args.export_diagnostics is not None:
        try:
            exported = write_diagnostics_export(
                args.export_diagnostics,
                application=application,
                configuration={
                    "valid": True,
                    "profile": application.get("profile", ""),
                    "classification": artifact,
                    "views": _declared_count(plan, "views"),
                    "widgets": _declared_count(plan, "widgets"),
                    "providers": _declared_count(plan, "provider_order"),
                    "commands": _declared_count(plan, "command_order"),
                    "plugins": _declared_count(declarations, "plugins"),
                },
                crash_report=crash_report,
            )
            diagnostics_line = translate(
                "cli.safe_mode.diagnostics_export", path=_safe_cli_text(exported)
            )
        except (OSError, UnicodeError, ValueError) as error:
            _stderr_fault(
                router,
                translate(
                    "cli.safe_mode.export_failed", reason=_safe_cli_text(error)
                ),
            )
            return 2
    try:
        sys.stdout.write(
            "\n".join(
                (
                    translate("cli.safe_mode.header"),
                    translate("cli.safe_mode.configuration"),
                    translate(
                        "cli.safe_mode.application",
                        id=str(application.get("id", "")),
                    ),
                    translate(
                        "cli.safe_mode.profile",
                        profile=str(application.get("profile", "")),
                    ),
                    translate("cli.validation.classification", artifact=artifact),
                    translate(
                        "cli.safe_mode.views",
                        count=_declared_count(plan, "views"),
                    ),
                    translate(
                        "cli.safe_mode.widgets",
                        count=_declared_count(plan, "widgets"),
                    ),
                    translate(
                        "cli.safe_mode.providers",
                        count=_declared_count(plan, "provider_order"),
                    ),
                    translate(
                        "cli.safe_mode.commands",
                        count=_declared_count(plan, "command_order"),
                    ),
                    translate(
                        "cli.safe_mode.plugins",
                        count=_declared_count(declarations, "plugins"),
                    ),
                    translate("cli.safe_mode.transports"),
                    translate("cli.safe_mode.terminal"),
                    crash_line,
                    crash_summary_line,
                    *crash_chain_lines,
                    diagnostics_line,
                )
            )
            + "\n"
        )
    except (OSError, UnicodeError) as error:
        _stderr_fault(
            router,
            translate("cli.safe_mode.write_failed", reason=_safe_cli_text(error)),
        )
        return 2
    return 0


def _host_crash_context(host: object) -> tuple[str, tuple[object, ...]]:
    application = getattr(host, "application", None)
    state = getattr(application, "state", None)
    lifecycle = getattr(state, "value", "unknown")
    diagnostics = getattr(host, "diagnostics", ())
    if not isinstance(diagnostics, (list, tuple)):
        diagnostics = ()
    return str(lifecycle), tuple(
        {"type": "diagnostic", "summary": message}
        for message in diagnostics
        if isinstance(message, str)
    )


def _write_recording_metadata(metadata: RecordingMetadata, output_format: str) -> None:
    if output_format == "json":
        json.dump(
            metadata.to_json(),
            sys.stdout,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        sys.stdout.write("\n")
        return
    suffix = (
        translate("cli.recording.truncated_suffix") if metadata.truncated else ""
    )
    sys.stdout.write(
        translate("cli.recording.summary", path=str(metadata.path)) + "\n"
    )
    sys.stdout.write(
        translate(
            "cli.recording.counts",
            frames=metadata.frames,
            events=metadata.input_events,
            samples=metadata.provider_samples,
            truncated=suffix,
        )
        + "\n"
    )
    sys.stdout.write(
        translate(
            "cli.recording.redaction",
            state="yes" if metadata.redaction_applied else "no",
        )
        + "\n"
    )


def _replay(args: argparse.Namespace) -> int:
    """Route ``replay``/``run --replay`` through the B02-R4 adapter.

    The adapter owns the real reconstruction engines (``--replay-mode``,
    ``--trust``, interactive scrub) and the stable AVUI-CLI-003 exits; the
    central run parser spells ``--format`` as ``output_format``, which the
    adapter reads as ``format``.
    """

    if not hasattr(args, "format"):
        args.format = getattr(args, "output_format", "text")
    return handle_replay(args)


_RELOAD_COMMAND_SCHEMA = "avui.control.config.reload/v1"
_RELOAD_REQUEST_ID = "reload-1"
_RELOAD_TRACE_ID = "reload-cli-1"

ReloadTransportFactory = Callable[[str], ReloadTransport]

_RELOAD_TRANSPORT_FACTORY: ReloadTransportFactory | None = None


def install_reload_transport_factory(factory: ReloadTransportFactory) -> None:
    """Install the production reload transport (host wiring, ADR-0002 D6.3).

    Without an installed factory the ``reload`` command fails closed at the
    connect step after the local validation pass — there is no ambient
    transport and no ambient discovery.
    """

    global _RELOAD_TRANSPORT_FACTORY
    _RELOAD_TRANSPORT_FACTORY = factory


def _reload_failure_machine(step: str, diagnostic: str) -> dict[str, object]:
    return {
        "schema": _RELOAD_COMMAND_SCHEMA,
        "failure": {"step": step, "diagnostic": diagnostic},
    }


def _reload(args: argparse.Namespace) -> int:
    """Route ``reload`` through the integrated L2P reload client.

    The option model mirrors the native ``config reload`` adapter: explicit
    ``--control`` only (no ambient discovery), full inert local validation
    before any transmission (D3), and the stable D10 exit classes with the
    step-named diagnostics.
    """

    router = getattr(args, "log_router", None)
    endpoint = args.control
    if "://" in endpoint:
        _stderr_fault(router, translate("cli.reload.scheme_refused"))
        return 2
    if not endpoint:
        _stderr_fault(router, translate("cli.reload.no_endpoint"))
        return 2
    try:
        source_text = Path(args.config).read_text(encoding="utf-8")
        document = yaml.safe_load(source_text)
    except (OSError, UnicodeError, yaml.YAMLError) as error:
        _stderr_fault(
            router,
            translate("cli.reload.config_unreadable", reason=_safe_cli_text(error)),
        )
        return 1
    try:
        candidate = prepare_reload_document(document, source_name=str(args.config))
    except ReloadValidationError as error:
        _stderr_fault(
            router,
            translate(
                "cli.reload.local_validation_failed", reason=_safe_cli_text(error)
            ),
        )
        return 1
    application = candidate.document.get("application")
    application_id = (
        application.get("id") if isinstance(application, dict) else None
    )
    if not isinstance(application_id, str) or not application_id:
        _stderr_fault(router, translate("cli.reload.no_application_id"))
        return 1
    factory = _RELOAD_TRANSPORT_FACTORY
    if factory is None:
        diagnostic = (
            "no production reload transport is installed in this executable "
            "(control endpoint serving is host wiring, ADR-0002 D6.3)"
        )
        _stderr_fault(
            router,
            translate("cli.reload.connect_failed", diagnostic=str(diagnostic)),
        )
        return 2
    result = send_reload_request(
        factory(endpoint),
        endpoint,
        candidate,
        target=f"avui://app/{application_id}",
        id=_RELOAD_REQUEST_ID,
        trace_id=_RELOAD_TRACE_ID,
        allow_provider_restart=args.allow_provider_restart,
        allow_view_rebuild=args.allow_view_rebuild,
    )
    if result.result is not None:
        machine: dict[str, object] = {
            "schema": _RELOAD_COMMAND_SCHEMA,
            "endpoint": result.endpoint,
            "traceId": result.trace_id,
            "result": result.result,
        }
        human = _render_reload_result(result.result)
    else:
        failure = result.failure
        assert failure is not None  # exactly one of result/failure (L2P)
        machine = _reload_failure_machine(failure.step, failure.message)
        human = (
            translate(
                "cli.reload.failure", step=str(failure.step), message=str(failure.message)
            )
            + "\n"
        )
    if result.exit_code == 0:
        stream = sys.stdout
    else:
        stream = sys.stderr
        if router is not None:
            router.fault(human.splitlines()[0] if human else "reload failed")
    if args.format == "json":
        json.dump(machine, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")
    else:
        stream.write(human)
    return int(result.exit_code)


def _render_reload_result(result: dict[str, object]) -> str:
    lines: list[str] = []
    applied = result.get("applied")
    if isinstance(applied, list):
        for entry in applied:
            if isinstance(entry, dict):
                lines.append(
                    translate(
                        "cli.reload.applied",
                        path=str(entry.get("path")),
                        classification=str(entry.get("classification")),
                    )
                )
    rejected = result.get("rejected")
    if isinstance(rejected, list):
        for entry in rejected:
            if isinstance(entry, dict):
                lines.append(
                    translate(
                        "cli.reload.rejected",
                        path=str(entry.get("path")),
                        classification=str(entry.get("classification")),
                    )
                )
    lines.append(
        translate(
            "cli.reload.outcome",
            outcome=str(result.get("outcome")),
            generation=str(result.get("generation")),
        )
    )
    return "\n".join(lines) + "\n"


def _recording_runner(namespace: argparse.Namespace) -> RecordingMetadata:
    """Execute ``run`` with recording enabled on behalf of ``record``.

    The recording command is defined as exactly ``run CONFIG --record PATH``
    (Table 8.10); the capture itself stays the central run path, which owns
    terminal acquisition and the recorder lifecycle. The finalized metadata
    is handed back to the adapter's renderer instead of being written
    twice. Usage faults (exit 2) surface as :class:`RecordingUsageFault`
    so the record command mirrors the run spelling's already-reported
    diagnostic exactly. Content faults (exit 1) surface as
    :class:`RecordingContentFault` the same way — and because the run
    flow's ``finish`` finalizes the capture on every reachable exit, a
    fault that landed after capture has already printed the metadata
    report on the run spelling while this runner's sink suppressed it,
    so the runner renders that report here (with the same renderer and
    report format the record command uses on success) before mirroring
    the exit category: both spellings then print the same diagnostics,
    the same report, and no extra line.
    """

    values: dict[str, Any] = {**_RECORD_RUN_DEFAULTS, **vars(namespace)}
    run_args = argparse.Namespace(**values)
    run_args.record = namespace.record_path
    run_args.replay = None
    captured: list[RecordingMetadata] = []
    run_args.recording_metadata_sink = captured.append
    exit_code = _run(run_args)
    if exit_code == 0 and captured:
        return captured[0]
    if exit_code != 0:
        if captured:
            # Validation faults return before the recorder exists, so an
            # empty capture means the run spelling printed no report
            # either; a non-empty one means finish finalized the partial
            # recording and the run spelling printed the report through
            # finish's else-branch, so render it here before raising.
            write_recording_metadata(
                captured[0], getattr(namespace, "format", "text") or "text"
            )
        if exit_code == 2:
            raise RecordingUsageFault(f"recording run failed (exit {exit_code})")
        raise RecordingContentFault(f"recording run failed (exit {exit_code})")
    raise RecordingError("the recording run produced no recording metadata")


_RECORD_RUN_DEFAULTS: dict[str, Any] = {
    "assignments": [],
    "no_shell": False,
    "profile": None,
    "trust": None,
    "strict": False,
    "strict_stdio": False,
    "fps": None,
    "theme": None,
    "state": None,
    "no_persist": False,
    "plugin_paths": [],
    "hardened_plugins": False,
    "ascii": False,
    "render_once": False,
    "safe_mode": False,
    "crash_report": None,
    "export_diagnostics": None,
    "colors": "auto",
    "output_format": "text",
}

_HEADLESS_SETTLE_PUMPS = 8
_HEADLESS_SETTLE_STEP_MS = 10
_HEADLESS_DRAIN_BOUND = 4096
_HEADLESS_QUIET_CYCLES = 64
_HEADLESS_MAX_CYCLES = 4096


@contextmanager
def _recording_application_clock(clock: VirtualClock) -> Iterator[None]:
    """Scope the runtime Application default clock to a headless capture.

    TRANSITIONAL SEAM (mirroring the replay engine's
    ``_application_default_clock``): the ordinary declarative host cannot
    yet accept a caller-supplied clock, so headless capture installs its
    virtual clock through this scoped substitution of the Application
    default-clock symbol, restored before the block returns. Only the
    ``DeclarativeRuntimeHost(...)`` constructor needs to run inside it
    (the Application captures the clock at construction).
    """

    application_module = importlib.import_module("avui.runtime.application")
    original_system_clock = getattr(application_module, "SystemClock")

    def capture_system_clock() -> VirtualClock:
        return clock

    setattr(application_module, "SystemClock", capture_system_clock)
    try:
        yield
    finally:
        setattr(application_module, "SystemClock", original_system_clock)


async def _drive_headless_capture(
    host: DeclarativeRuntimeHost, clock: VirtualClock
) -> None:
    """Drive one headless capture session to a clean shutdown.

    Mirrors the repo record harnesses: a bounded asyncio settle burst lands
    provider samples and the startup frame, then the session runs until
    quiet and the shutdown handshake ends it. No input is ever injected,
    so the recording carries only the startup streams (AVUI-BCK-010: a
    dumb or non-terminal context never enters interactive terminal
    acquisition).
    """

    host.start()
    for _ in range(_HEADLESS_SETTLE_PUMPS):
        await asyncio.sleep(0)
        clock.advance(_HEADLESS_SETTLE_STEP_MS)
        host.application.drain(_HEADLESS_DRAIN_BOUND)
    quiet = 0
    for _ in range(_HEADLESS_MAX_CYCLES):
        await asyncio.sleep(0)
        if host.application.state is not AppState.RUNNING:
            break
        cycle = host.session.run_cycle()
        if cycle.did_work:
            quiet = 0
            continue
        quiet += 1
        if quiet >= _HEADLESS_QUIET_CYCLES:
            break
    host.session.request_shutdown("recording complete")
    for _ in range(_HEADLESS_MAX_CYCLES):
        await asyncio.sleep(0)
        if host.application.state is AppState.TERMINATED:
            return
        host.session.run_cycle()


def _run(args: argparse.Namespace) -> int:
    router = getattr(args, "log_router", None)
    replay_path = getattr(args, "replay", None)
    recording_path = getattr(args, "record", None)
    if replay_path is not None:
        if args.config is not None or recording_path is not None:
            _stderr_fault(router, translate("cli.run.replay_conflict"))
            return 2
        replay_incompatible = (
            bool(args.assignments)
            or args.no_shell
            or args.profile is not None
            or args.trust is not None
            or args.strict
            or args.strict_stdio
            or args.fps is not None
            or args.theme is not None
            or args.state is not None
            or args.no_persist
            or bool(args.plugin_paths)
            or args.hardened_plugins
            or args.render_once
            or args.safe_mode
            or args.crash_report is not None
            or args.export_diagnostics is not None
        )
        if replay_incompatible:
            _stderr_fault(router, translate("cli.run.replay_incompatible"))
            return 2
        return _replay(args)
    if args.config is None:
        _stderr_fault(router, translate("cli.run.requires_config"))
        return 2
    if recording_path is not None and (args.render_once or args.safe_mode):
        _stderr_fault(router, translate("cli.run.recording_incompatible"))
        return 2
    if (args.crash_report is not None or args.export_diagnostics is not None) and not (
        args.safe_mode
    ):
        _stderr_fault(router, translate("cli.run.crash_flags_require_safe_mode"))
        return 2
    if args.safe_mode:
        return _run_safe_mode(args)
    dumb_terminal = os.environ.get("TERM") == "dumb"
    headless_recording = recording_path is not None and (
        dumb_terminal or not (sys.stdin.isatty() and sys.stdout.isatty())
    )
    if args.render_once or (dumb_terminal and not headless_recording):
        explicit_trust = args.trust is not None
        values = vars(args).copy()
        values.update(
            trust=args.trust or TrustStance.RESTRICTED.value,
            profile=args.profile if explicit_trust else "restricted",
            allow_optional_plugin_declarations=True,
        )
        if (
            not explicit_trust
            and args.profile is not None
            and args.profile != "restricted"
        ):
            notice = translate(
                "cli.run.profile_requires_trust", profile=repr(args.profile)
            )
            sys.stderr.write(f"avui: {notice}\n")
            if router is not None:
                router.fault(notice)
        try:
            result = _load(argparse.Namespace(**values))
        except ValueError as error:
            _stderr_fault(router, str(error))
            return 2
        if not result.ok or result.plan is None or result.source.document is None:
            _write_diagnostics(result, args.config, sys.stderr, router)
            return _exit_code(result)
        _write_diagnostics(result, args.config, sys.stderr, router)
        render_notice = translate(
            "cli.run.render_once_notice_dumb"
            if dumb_terminal
            else "cli.run.render_once_notice"
        )
        sys.stderr.write(f"avui: {render_notice}\n")
        if router is not None:
            router.fault(render_notice)
        try:
            frame = render_plain_frame(
                result.plan,
                result.source.document,
                args.config,
                force_ascii=args.ascii or dumb_terminal,
                theme=args.theme,
                target_fps=args.fps,
            )
            sys.stdout.write(frame + "\n")
            return 0
        except RuntimeConstructionError as error:
            # A validated declaration that cannot form a live widget is a
            # content fault, like the native CLI's construction report: the
            # widget id and object path stay visible through the error's
            # own bounded single-line summary, and no traceback escapes.
            _stderr_fault(
                router,
                translate("cli.run.construct_failed", reason=error.summary),
            )
            return 1
        except PlainRenderError as error:
            _stderr_fault(
                router, translate("cli.run.render_failed", reason=str(error))
            )
            return 2 if error.environment_error else 1
        except (OSError, UnicodeError) as error:
            _stderr_fault(
                router,
                translate("cli.run.frame_write_failed", reason=_safe_cli_text(error)),
            )
            return 2
    explicit_trust = args.trust is not None
    values = vars(args).copy()
    values.update(
        trust=args.trust or TrustStance.RESTRICTED.value,
        profile=args.profile if explicit_trust else "restricted",
        allow_optional_plugin_declarations=True,
    )
    if not explicit_trust and args.profile is not None and args.profile != "restricted":
        message = translate(
            "cli.run.profile_requires_trust", profile=repr(args.profile)
        )
        sys.stderr.write(f"avui: {message}\n")
        if router is not None:
            router.fault(message)
    load_args = argparse.Namespace(**values)
    try:
        result = _load(load_args)
    except ValueError as error:
        _stderr_fault(router, str(error))
        return 2
    if not result.ok or result.plan is None or result.source.document is None:
        _write_diagnostics(result, args.config, sys.stderr, router)
        return _exit_code(result)
    _write_diagnostics(result, args.config, sys.stderr, router)
    repl_adapters, agent_completions, adapter_diagnostics = _load_repl_adapter_plugins(
        load_args, result.source.document
    )
    for diagnostic in adapter_diagnostics:
        path = f" [{diagnostic.path}]" if diagnostic.path else ""
        message = translate(
            "cli.run.adapter_disabled",
            message=str(diagnostic.message),
            path=str(path),
        )
        sys.stderr.write(f"avui: {message}\n")
        if router is not None:
            router.fault(message)
    recording: ApplicationRecorder | None = None
    if recording_path is not None:
        application = result.plan.to_json().get("application")
        metadata = application if isinstance(application, dict) else {}
        try:
            recording = ApplicationRecorder(
                application_id=str(metadata.get("id", "avui")),
                application_version=str(metadata.get("version", "0")),
                configuration=normalize_app_document(result),
            )
        except (TypeError, ValueError) as error:
            _stderr_fault(
                router,
                translate("cli.recording.init_failed", reason=str(error)),
            )
            return 1

    def finish(exit_code: int) -> int:
        if recording is None or recording_path is None:
            return exit_code
        try:
            metadata = recording.finalize(recording_path)
            sink = getattr(args, "recording_metadata_sink", None)
            if sink is not None:
                # The `record` command's runner receives the finalized
                # metadata and renders it (single machine report).
                sink(metadata)
            else:
                _write_recording_metadata(metadata, args.output_format)
        except RecordingIOError as error:
            _stderr_fault(
                router,
                translate(
                    "cli.recording.write_failed",
                    reason=str(error).removeprefix("cannot write recording: "),
                ),
            )
            return 2
        except (RecordingError, OSError, UnicodeError) as error:
            _stderr_fault(
                router,
                translate("cli.recording.finalize_failed", reason=str(error)),
            )
            return 1
        return exit_code

    if headless_recording:
        capture_host: DeclarativeRuntimeHost | None = None
        try:
            clock = VirtualClock()
            capture_backend = HeadlessBackend(HeadlessConfig(Size(80, 24)))
            with _recording_application_clock(clock):
                capture_host = DeclarativeRuntimeHost(
                    result.plan,
                    result.source.document,
                    args.config,
                    RuntimeHostConfig(
                        target_fps=args.fps,
                        theme=args.theme,
                        force_ascii=args.ascii,
                        colors=args.colors,
                        persistence_enabled=(
                            False if args.no_persist else None
                        ),
                        state_path=args.state,
                        approval_trusted=(
                            values["trust"] == TrustStance.TRUSTED.value
                        ),
                        agent_completion_registry=agent_completions,
                        repl_adapter_registry=repl_adapters,
                        recording=recording,
                        session=RuntimeSessionConfig(
                            strict_stdio=args.strict_stdio
                        ),
                    ),
                    capture_backend,
                )
            asyncio.run(_drive_headless_capture(capture_host, clock))
        except RuntimeHostError as error:
            _stderr_fault(
                router, translate("cli.run.host_start_failed", reason=str(error))
            )
            return finish(2 if error.environment_error else 1)
        except (OSError, UnicodeError) as error:
            _stderr_fault(
                router,
                translate("cli.run.terminal_failure", reason=_safe_cli_text(error)),
            )
            return finish(2)
        finally:
            if capture_host is not None:
                capture_host.close()
        return finish(0)

    host: DeclarativeRuntimeHost | None = None
    lifecycle_state = "constructing"
    recent_events: tuple[object, ...] = ()
    try:
        with DeclarativeRuntimeHost(
            result.plan,
            result.source.document,
            args.config,
            RuntimeHostConfig(
                target_fps=args.fps,
                theme=args.theme,
                force_ascii=args.ascii,
                colors=args.colors,
                persistence_enabled=False if args.no_persist else None,
                state_path=args.state,
                approval_trusted=(values["trust"] == TrustStance.TRUSTED.value),
                agent_completion_registry=agent_completions,
                repl_adapter_registry=repl_adapters,
                recording=recording,
                session=RuntimeSessionConfig(strict_stdio=args.strict_stdio),
            ),
        ) as active_host:
            host = active_host
            try:
                host.run()
            except Exception:
                lifecycle_state, recent_events = _host_crash_context(host)
                raise
            lifecycle_state, recent_events = _host_crash_context(host)
        return finish(0)
    except RuntimeHostError as error:
        if host is None:
            _stderr_fault(
                router, translate("cli.run.host_start_failed", reason=str(error))
            )
            return finish(2 if error.environment_error else 1)
        return finish(
            _write_fatal_crash_report(
                args,
                result.plan.to_json(),
                error,
                lifecycle_state=lifecycle_state,
                recent_events=recent_events,
                exit_code=2 if error.environment_error else 1,
            )
        )
    except BackendError as error:
        if host is None:
            _stderr_fault(
                router, translate("cli.run.terminal_failure", reason=str(error))
            )
            return finish(2)
        return finish(
            _write_fatal_crash_report(
                args,
                result.plan.to_json(),
                error,
                lifecycle_state=lifecycle_state,
                recent_events=recent_events,
                exit_code=2,
            )
        )
    except (OSError, UnicodeError) as error:
        if host is None:
            _stderr_fault(
                router, translate("cli.run.terminal_failure", reason=str(error))
            )
            return finish(2)
        return finish(
            _write_fatal_crash_report(
                args,
                result.plan.to_json(),
                error,
                lifecycle_state=lifecycle_state,
                recent_events=recent_events,
                exit_code=2,
            )
        )
    except (TypeError, ValueError, RuntimeError) as error:
        if host is None:
            _stderr_fault(
                router, translate("cli.run.runtime_failure", reason=str(error))
            )
            return finish(1)
        return finish(
            _write_fatal_crash_report(
                args,
                result.plan.to_json(),
                error,
                lifecycle_state=lifecycle_state,
                recent_events=recent_events,
                exit_code=1,
            )
        )
    except Exception as error:
        if host is None:
            _stderr_fault(
                router, translate("cli.run.runtime_failure", reason=str(error))
            )
            return finish(1)
        return finish(
            _write_fatal_crash_report(
                args,
                result.plan.to_json(),
                error,
                lifecycle_state=lifecycle_state,
                recent_events=recent_events,
                exit_code=1,
            )
        )


def _write_fatal_crash_report(
    args: argparse.Namespace,
    plan: dict[str, object],
    error: BaseException,
    *,
    lifecycle_state: str,
    recent_events: Sequence[object],
    exit_code: int,
) -> int:
    application = plan.get("application")
    metadata = application if isinstance(application, dict) else {}
    application_id = str(metadata.get("id", "avui"))
    application_version = str(metadata.get("version", "0.0.0"))
    router = getattr(args, "log_router", None)
    try:
        path = resolve_crash_report_path(application_id, state_path=args.state)
        report = build_crash_report(
            application_id=application_id,
            application_version=application_version,
            lifecycle_state=lifecycle_state,
            error=error,
            terminal_profile=os.environ.get("TERM_PROGRAM", "ansi-vt"),
            recent_events=recent_events,
        )
        written = write_crash_report(path, report)
    except BaseException:
        _stderr_fault(router, translate("cli.crash.report_unavailable"))
    else:
        _stderr_fault(
            router,
            translate("cli.crash.report_written", path=_safe_cli_text(written)),
        )
    return exit_code


def _explain_layout(args: argparse.Namespace) -> int:
    router = getattr(args, "log_router", None)
    try:
        result = _load(
            argparse.Namespace(
                config=args.config,
                assignments=[],
                strict=False,
                profile=None,
                trust=TrustStance.INSPECT_ONLY.value,
                no_shell=False,
            )
        )
    except ValueError as error:
        _stderr_fault(router, str(error))
        return 2
    if not result.ok or result.plan is None:
        _write_diagnostics(result, args.config, sys.stderr, router)
        return _exit_code(result)
    try:
        report = build_layout_explanation(
            result.plan, args.config, args.widget, view_id=args.view
        )
        if args.output_format == "json":
            json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
            sys.stdout.write("\n")
        else:
            sys.stdout.write(layout_explanation_text(report))
    except LayoutSelectorError as error:
        _stderr_fault(router, str(error))
        return 2
    except (LayoutContentError, LayoutExplanationError, RuntimeConstructionError) as error:
        _stderr_fault(router, str(error))
        return 1
    except (OSError, UnicodeError) as error:
        _stderr_fault(
            router,
            translate("cli.layout.write_failed", reason=_safe_cli_text(error)),
        )
        return 2
    return 0


def _doctor(args: argparse.Namespace) -> int:
    router = getattr(args, "log_router", None)
    try:
        report = build_doctor_report(args.plugin_paths)
        write_doctor_report(
            report,
            sys.stdout,
            json_format=args.output_format == "json",
        )
        return 0
    except (OSError, UnicodeError, ValueError) as error:
        _stderr_fault(
            router,
            translate("cli.doctor.inspect_failed", reason=_safe_cli_text(error)),
        )
        return 2


def _add_plugin_path_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--plugin-path",
        dest="plugin_paths",
        type=Path,
        action="append",
        default=[],
        metavar="PATH",
    )


def _add_log_flags(parser: argparse.ArgumentParser) -> None:
    """Add the Table 8.11 global diagnostic flags (applies to every command)."""

    parser.add_argument("--log", type=Path, default=None, metavar="PATH")
    parser.add_argument(
        "--log-level",
        choices=_LOG_LEVEL_CHOICES,
        default=None,
        metavar="LEVEL",
    )


def _add_loading_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("config", type=Path)
    parser.add_argument(
        "--set",
        dest="assignments",
        metavar="KEY=VALUE",
        action="append",
        default=[],
    )
    parser.add_argument("--no-shell", action="store_true")
    parser.add_argument("--profile")
    parser.add_argument(
        "--trust",
        choices=[item.value for item in TrustStance],
        default=TrustStance.INSPECT_ONLY.value,
    )
    parser.add_argument("--strict", action="store_true")
    _add_plugin_path_flags(parser)
    parser.add_argument(
        "--format", dest="output_format", choices=("text", "json"), default="text"
    )


def _add_inspection_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("config", type=Path)
    parser.add_argument(
        "--set",
        dest="assignments",
        metavar="KEY=VALUE",
        action="append",
        default=[],
    )
    parser.add_argument("--no-shell", action="store_true")
    _add_plugin_path_flags(parser)
    parser.add_argument(
        "--format", dest="output_format", choices=("text", "json"), default="text"
    )
    parser.set_defaults(
        profile=None,
        trust=TrustStance.INSPECT_ONLY.value,
        strict=False,
    )


def _add_run_flags(
    parser: argparse.ArgumentParser,
    *,
    config_optional: bool = False,
    recording_flags: bool = True,
) -> None:
    parser.add_argument("config", type=Path, nargs="?" if config_optional else None)
    parser.add_argument(
        "--set",
        dest="assignments",
        metavar="KEY=VALUE",
        action="append",
        default=[],
    )
    parser.add_argument("--no-shell", action="store_true")
    parser.add_argument("--profile")
    parser.add_argument(
        "--trust",
        choices=[item.value for item in TrustStance],
        default=None,
    )
    parser.add_argument("--strict", action="store_true")
    parser.add_argument(
        "--strict-stdio",
        action="store_true",
        help="fail on stdout/stderr writes while the terminal is active",
    )
    parser.add_argument("--fps", type=fps_value)
    parser.add_argument("--theme")
    parser.add_argument("--state", type=Path)
    parser.add_argument("--no-persist", action="store_true")
    parser.add_argument(
        "--plugin-path",
        dest="plugin_paths",
        type=Path,
        action="append",
        default=[],
    )
    parser.add_argument("--hardened-plugins", action="store_true")
    parser.add_argument("--ascii", action="store_true")
    execution = parser.add_mutually_exclusive_group()
    execution.add_argument("--render-once", action="store_true")
    execution.add_argument("--safe-mode", action="store_true")
    parser.add_argument("--crash-report", type=Path)
    parser.add_argument("--export-diagnostics", type=Path)
    parser.add_argument(
        "--colors",
        choices=("auto", "truecolor", "256", "16", "8", "mono"),
        default="auto",
    )
    parser.add_argument(
        "--format", dest="output_format", choices=("text", "json"), default="text"
    )
    if recording_flags:
        capture = parser.add_mutually_exclusive_group()
        capture.add_argument("--record", type=Path)
        capture.add_argument("--replay", type=Path)


def _add_explain_layout_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("config", type=Path)
    parser.add_argument("--view", metavar="ID")
    parser.add_argument("--widget")
    parser.add_argument(
        "--format", dest="output_format", choices=("text", "json"), default="text"
    )


def _add_doctor_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--plugin-path",
        dest="plugin_paths",
        type=Path,
        action="append",
        default=[],
    )
    parser.add_argument(
        "--format", dest="output_format", choices=("text", "json"), default="text"
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="avui")
    commands = parser.add_subparsers(dest="command", required=True)

    schema = commands.add_parser("schema")
    _add_log_flags(schema)
    schema.add_argument("--kind", choices=("app", "profiles", "lints"), default="app")
    schema.add_argument(
        "--format", dest="output_format", choices=("text", "json"), default="json"
    )
    schema.set_defaults(handler=_schema)

    version = commands.add_parser("version")
    _add_log_flags(version)
    version.add_argument(
        "--format", dest="output_format", choices=("text", "json"), default="text"
    )
    version.set_defaults(handler=_version)

    profile = commands.add_parser("profile")
    _add_log_flags(profile)
    profile.add_argument(
        "--format", dest="output_format", choices=("text", "json"), default="text"
    )
    profile.set_defaults(handler=_profile)

    inspect = commands.add_parser("inspect")
    _add_log_flags(inspect)
    _add_inspection_flags(inspect)
    inspect.set_defaults(handler=_inspect)

    explain_layout = commands.add_parser("explain-layout")
    _add_log_flags(explain_layout)
    _add_explain_layout_flags(explain_layout)
    explain_layout.set_defaults(handler=_explain_layout)

    doctor = commands.add_parser("doctor")
    _add_log_flags(doctor)
    _add_doctor_flags(doctor)
    doctor.set_defaults(handler=_doctor)

    run = commands.add_parser("run")
    _add_log_flags(run)
    _add_run_flags(run, config_optional=True)
    run.set_defaults(handler=_run)

    record = commands.add_parser("record")
    _add_log_flags(record)
    configure_record_parser(record)

    replay = commands.add_parser("replay")
    _add_log_flags(replay)
    configure_replay_parser(replay)

    reload = commands.add_parser("reload")
    _add_log_flags(reload)
    reload.add_argument("config", type=Path, metavar="CONFIG")
    reload.add_argument(
        "--control", metavar="ENDPOINT", default="", help="explicit control endpoint"
    )
    reload.add_argument("--allow-provider-restart", action="store_true")
    reload.add_argument("--allow-view-rebuild", action="store_true")
    reload.add_argument(
        "--format", dest="format", choices=("text", "json"), default="text"
    )
    reload.set_defaults(handler=_reload)

    validate = commands.add_parser("validate", aliases=["check"])
    _add_log_flags(validate)
    _add_loading_flags(validate)
    validate.set_defaults(handler=_validate)

    config = commands.add_parser("config")
    config_commands = config.add_subparsers(dest="config_command", required=True)
    normalize = config_commands.add_parser("normalize")
    _add_log_flags(normalize)
    normalize.add_argument("config", type=Path)
    normalize.add_argument("--out", type=Path)
    normalize.add_argument(
        "--format", dest="output_format", choices=("text", "json"), default="json"
    )
    normalize.set_defaults(handler=_normalize)
    migrate = config_commands.add_parser("migrate")
    _add_log_flags(migrate)
    configure_migrate_parser(migrate)
    migrate.set_defaults(handler=_migrate)
    return parser


def _command_label(args: argparse.Namespace) -> str:
    command = str(getattr(args, "command", ""))
    subcommand = getattr(args, "config_command", None)
    if subcommand:
        return f"{command} {subcommand}"
    return command


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return its stable AVUI-CLI-003 exit status.

    The global ``--log``/``--log-level`` flags open the injected O1
    observability sink before any handler runs, so an unopenable log target
    is a usage/environment fault (exit 2) before terminal acquisition and
    every command's diagnostics are routed through the bounded session
    rather than global log handlers.
    """

    parser = _build_parser()
    args = parser.parse_args(argv)
    install_recording_runner(_recording_runner)
    try:
        router = _open_log_router(args)
    except CliEnvironmentError as error:
        sys.stderr.write(f"avui: {error}\n")
        return 2
    args.log_router = router
    command = _command_label(args)
    if router is None:
        return int(args.handler(args))
    router.command_started(command)
    try:
        exit_code = int(args.handler(args))
    except BaseException:
        router.close()
        raise
    router.command_finished(command, exit_code)
    router.close()
    return exit_code
