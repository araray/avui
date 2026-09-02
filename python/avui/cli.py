"""Standalone AVUI declarative command-line interface."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Sequence, TextIO, cast

import yaml  # type: ignore[import-untyped]

from avui import __version__
from avui.backend import BackendError
from avui.config_schema import (
    app_schema,
    lint_catalog,
    profile_matrix,
    published_schema_text,
)

from .config import (
    CompositionOptions,
    ConfigMigrationError,
    ConstructionPlanOptions,
    ConstructionResult,
    DeclarativeRuntimeHost,
    LayoutContentError,
    LayoutExplanationError,
    LayoutSelectorError,
    MIGRATION_REPORT_SCHEMA,
    PlainRenderError,
    RegistryValidationOptions,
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
    load_data_source,
    layout_explanation_text,
    normalize_app_document,
    migrate_legacy_document,
    render_plain_frame,
)
from .control import current_implementation_capability_profile
from .doctor import build_doctor_report, write_doctor_report
from .persistence.crash_report import (
    build_crash_report,
    load_crash_report,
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
    load_recording,
    verify_recording,
)
from .runtime import RuntimeSessionConfig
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
            raise ValueError("--set requires a non-empty KEY=VALUE")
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
    result: ConstructionResult, config: Path, stream: TextIO
) -> None:
    _write_diagnostics(result, config, stream)
    classification = _classification(result)
    artifact = "executable" if classification["executable_artifact"] else "inert"
    required = cast(list[str], classification["required_capabilities"])
    requested = cast(list[str], classification["requested_capabilities"])
    stream.write(f"classification: {artifact}\n")
    stream.write(
        f"required capabilities: {', '.join(required) if required else 'none'}\n"
    )
    stream.write(
        f"requested capabilities: {', '.join(requested) if requested else 'none'}\n"
    )
    stream.write(f"{'valid' if result.ok else 'invalid'}: {config}\n")


def _write_diagnostics(
    result: ConstructionResult, config: Path, stream: TextIO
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


def _validate(args: argparse.Namespace) -> int:
    try:
        result = _load(args)
    except ValueError as error:
        sys.stderr.write(f"avui: {error}\n")
        return 2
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
        _write_validation_text(result, args.config, sys.stdout)
    return _exit_code(result)


def _write_inspection_text(report: dict[str, Any], stream: TextIO) -> None:
    classification = report["classification"]
    artifact = "executable" if classification["executable_artifact"] else "inert"
    stream.write(f"inspection: {report['config']}\n")
    stream.write(f"status: {'valid' if report['ok'] else 'invalid'}\n")
    stream.write(f"profile: {report['profile'] or 'unresolved'}\n")
    stream.write(f"trust: {report['trust']}\n")
    stream.write(f"classification: {artifact}\n")
    sections = report["sections"]
    stream.write(f"sections ({len(sections)}):\n")
    for section in sections:
        stream.write(f"  {section['name']}: {section['kind']} ({section['size']})\n")
    references = report["references"]
    stream.write(f"references ({len(references)}):\n")
    for reference in references:
        target = reference["target"] or "unresolved"
        property_path = reference["property_path"]
        suffix = f".{property_path}" if property_path else ""
        stream.write(
            f"  {reference['object_path']}: {reference['spelling']} -> "
            f"{reference['namespace'] or 'invalid'}:{target}{suffix}\n"
        )
    graphs = report["graphs"]
    stream.write(
        "graph: "
        f"{len(graphs['providers']['nodes'])} providers / "
        f"{len(graphs['providers']['edges'])} dependencies, "
        f"{len(graphs['models']['nodes'])} models / "
        f"{len(graphs['models']['edges'])} host edges, "
        f"{len(graphs['bindings']['edges'])} bindings\n"
    )
    files = {
        item["location"]["file"]
        for item in report["provenance"]
        if item["location"]["file"]
    }
    stream.write(
        f"provenance: {len(report['provenance'])} nodes across {len(files)} files\n"
    )


def _inspect(args: argparse.Namespace) -> int:
    try:
        result = _load(args)
    except ValueError as error:
        sys.stderr.write(f"avui: {error}\n")
        return 2
    report = build_app_inspection(result, args.config, TrustStance.INSPECT_ONLY)
    report["capability_profile"] = current_implementation_capability_profile().to_json()
    if args.output_format == "json":
        json.dump(report, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
        sys.stdout.write("\n")
    else:
        _write_inspection_text(report, sys.stdout)
        _write_diagnostics(result, args.config, sys.stdout)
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
    loaders = {
        "app": app_schema,
        "profiles": profile_matrix,
        "lints": lint_catalog,
    }
    artifact = loaders[args.kind]()
    if args.output_format == "json":
        sys.stdout.write(published_schema_text(args.kind))
        return 0
    identifier = _artifact_identifier(args.kind, artifact)
    sys.stdout.write(f"kind: {args.kind}\nschema: {identifier}\n")
    if args.kind == "profiles":
        profiles = artifact.get("profiles")
        count = len(profiles) if isinstance(profiles, dict) else 0
        sys.stdout.write(f"profiles: {count}\n")
    elif args.kind == "lints":
        lints = artifact.get("lints")
        count = len(lints) if isinstance(lints, list) else 0
        sys.stdout.write(f"lints: {count}\n")
    return 0


def _version_report() -> dict[str, Any]:
    return {
        "schema": _VERSION_SCHEMA,
        "tool": {"name": "avui", "version": __version__},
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
    report = _version_report()
    if args.output_format == "json":
        json.dump(report, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
        sys.stdout.write("\n")
        return 0
    artifacts = report["artifacts"]
    abi = report["abi"]
    sys.stdout.write(f"avui {report['tool']['version']}\n")
    sys.stdout.write(f"application schema: {artifacts['app']}\n")
    sys.stdout.write(f"profile matrix: {artifacts['profiles']}\n")
    sys.stdout.write(f"lint catalog: {artifacts['lints']}\n")
    sys.stdout.write(f"ABI: {abi['status']}\n")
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
    if args.out is not None and args.out.resolve(strict=False) == args.config.resolve(
        strict=False
    ):
        sys.stderr.write("avui: config normalize refuses to overwrite its input\n")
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
            _write_validation_text(result, args.config, sys.stderr)
        return _exit_code(result)
    try:
        contents = _canonical_text(normalize_app_document(result), args.output_format)
        if args.out is None:
            sys.stdout.write(contents)
        else:
            _atomic_write(args.out, contents)
    except (OSError, UnicodeError, ValueError) as error:
        sys.stderr.write(f"avui: cannot write normalized configuration: {error}\n")
        return 2
    for diagnostic in result.source.diagnostics:
        if diagnostic.severity.value != "error":
            location = diagnostic.location
            sys.stderr.write(
                f"{location.file}:{location.line}:{location.column}: "
                f"{diagnostic.severity.value} {diagnostic.code}: "
                f"{diagnostic.message}\n"
            )
    return 0


def _migration_output(source: Path, selected: Path | None) -> Path:
    if selected is not None:
        return selected
    suffix = ".json" if source.suffix.lower() == ".json" else ".yaml"
    return source.with_name(f"{source.stem}.avui{suffix}")


def _write_migration_report(
    report: dict[str, object], output_format: str, stream: TextIO
) -> None:
    if output_format == "json":
        json.dump(report, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")
        return
    summary = cast(dict[str, object], report["summary"])
    stream.write(f"migrated: {report['source']} -> {report['output']}\n")
    stream.write(f"dialect: {report['dialect']}\n")
    stream.write(f"target: {report['target']}\n")
    stream.write("validation: valid\n")
    stream.write(
        f"actions: {summary['automatic']} automatic, {summary['manual']} manual\n"
    )
    for action in cast(list[dict[str, object]], report["actions"]):
        if action["manual"]:
            stream.write(
                f"manual [{action['confidence']}] {action['object_path'] or '/'}: "
                f"{action['message']}\n"
            )


def _migrate(args: argparse.Namespace) -> int:
    destination = _migration_output(args.config, args.out)
    if destination.resolve(strict=False) == args.config.resolve(strict=False):
        sys.stderr.write("avui: config migrate refuses to overwrite its input\n")
        return 2
    if destination.exists():
        sys.stderr.write(
            f"avui: config migrate refuses to overwrite existing output: {destination}\n"
        )
        return 2
    source_result = load_data_source(args.config)
    if source_result.document is None or source_result.has_errors:
        for diagnostic in source_result.diagnostics:
            location = diagnostic.location
            sys.stderr.write(
                f"{location.file}:{location.line}:{location.column}: "
                f"{diagnostic.severity.value} {diagnostic.code}: {diagnostic.message}\n"
            )
        return 2 if source_result.environment_error else 1
    try:
        migrated = migrate_legacy_document(
            source_result.document.value,
            source=str(args.config),
            target=args.target,
        )
        serialization_format = (
            "json" if destination.suffix.lower() == ".json" else "text"
        )
        contents = _canonical_text(migrated.document, serialization_format)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=destination.parent,
            prefix=f".{destination.name}.validation.",
            suffix=destination.suffix,
            delete=False,
        ) as stream:
            validation_path = Path(stream.name)
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            validation = load_fully_validated_app(
                validation_path,
                structural_options=StructuralValidationOptions(
                    strict_unknown_keys=True
                ),
                semantic_options=SemanticValidationOptions(strict=False),
                security_options=SecurityValidationOptions(
                    trust=TrustStance.INSPECT_ONLY,
                    no_shell=True,
                ),
                construction_options=ConstructionPlanOptions(strict_unknown_keys=True),
            )
        finally:
            validation_path.unlink(missing_ok=True)
        if not validation.ok:
            sys.stderr.write("avui: migrated output failed current v1 validation\n")
            _write_validation_text(validation, destination, sys.stderr)
            return 1
        contents = _canonical_text(
            normalize_app_document(validation), serialization_format
        )
        _atomic_write_new(destination, contents)
    except ConfigMigrationError as error:
        if args.output_format == "json":
            json.dump(
                {
                    "schema": MIGRATION_REPORT_SCHEMA,
                    "ok": False,
                    "source": str(args.config),
                    "target": args.target,
                    "error": error.to_record(),
                },
                sys.stderr,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            sys.stderr.write("\n")
        else:
            sys.stderr.write(f"avui: {error}\n")
            sys.stderr.write(f"  remediation: {error.remediation}\n")
        return 1
    except (OSError, UnicodeError, ValueError) as error:
        sys.stderr.write(
            f"avui: cannot migrate configuration: {_safe_cli_text(error)}\n"
        )
        return 2
    report = migrated.report.to_json(output=str(destination))
    report["ok"] = True
    report["validation"] = {"schema": migrated.document["schema"], "ok": True}
    _write_migration_report(report, args.output_format, sys.stdout)
    return 0


def _declared_count(value: Any, key: str) -> int:
    if not isinstance(value, dict):
        return 0
    declared = value.get(key)
    return len(declared) if isinstance(declared, (dict, list)) else 0


def _run_safe_mode(args: argparse.Namespace) -> int:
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
        sys.stderr.write(f"avui: {error}\n")
        return 2
    if not result.ok or result.plan is None:
        _write_diagnostics(result, args.config, sys.stderr)
        return _exit_code(result)

    plan = result.plan.to_json()
    application = plan.get("application")
    declarations = plan.get("declarations")
    if not isinstance(application, dict):
        sys.stderr.write("avui: construction plan has no application metadata\n")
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
    crash_line = "crash report: none"
    crash_summary_line = "crash summary: none"
    if crash_path.exists():
        try:
            crash_report = load_crash_report(crash_path)
            summary = summarize_crash_report(crash_path, crash_report)
            crash_line = f"crash report: {_safe_cli_text(summary.path)}"
            crash_summary_line = f"crash summary: {summary.kind}: {summary.summary}"
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
            crash_line = "crash report: unreadable"
            crash_summary_line = "crash summary: unavailable"
    diagnostics_line = "diagnostics export: not requested"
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
            diagnostics_line = f"diagnostics export: {_safe_cli_text(exported)}"
        except (OSError, UnicodeError, ValueError) as error:
            sys.stderr.write(
                f"avui: cannot export diagnostics: {_safe_cli_text(error)}\n"
            )
            return 2
    try:
        sys.stdout.write(
            "AVUI safe mode\n"
            "configuration: valid\n"
            f"application: {application.get('id', '')}\n"
            f"profile: {application.get('profile', '')}\n"
            f"classification: {artifact}\n"
            f"views: {_declared_count(plan, 'views')}\n"
            f"widgets: {_declared_count(plan, 'widgets')}\n"
            "providers: disabled "
            f"({_declared_count(plan, 'provider_order')} declared)\n"
            "commands: disabled "
            f"({_declared_count(plan, 'command_order')} declared)\n"
            "plugins: disabled "
            f"({_declared_count(declarations, 'plugins')} declared)\n"
            "control transports: disabled\n"
            "terminal: not acquired\n"
            f"{crash_line}\n"
            f"{crash_summary_line}\n"
            f"{diagnostics_line}\n"
        )
    except (OSError, UnicodeError) as error:
        sys.stderr.write(f"avui: cannot write safe-mode report: {error}\n")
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
    suffix = " (truncated at the configured size limit)" if metadata.truncated else ""
    sys.stdout.write(
        f"recording: {metadata.path}\n"
        f"frames: {metadata.frames}; input events: {metadata.input_events}; "
        f"provider samples: {metadata.provider_samples}{suffix}\n"
        f"redaction applied: {'yes' if metadata.redaction_applied else 'no'}\n"
    )


def _replay(args: argparse.Namespace) -> int:
    try:
        recording = load_recording(args.replay)
        result = verify_recording(recording)
    except RecordingIOError as error:
        sys.stderr.write(f"avui: cannot read recording: {error}\n")
        return 2
    except RecordingError as error:
        sys.stderr.write(f"avui: invalid recording: {error}\n")
        return 1
    try:
        if args.output_format == "json":
            json.dump(
                result.to_json(),
                sys.stdout,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            sys.stdout.write("\n")
        else:
            state = "verified" if result.ok else "diverged"
            sys.stdout.write(
                f"replay: {state}\n"
                f"recording: {result.recording.path}\n"
                f"frames verified: {result.frames_verified}\n"
            )
            if result.truncated:
                sys.stdout.write("recording truncated: yes\n")
            if result.reason is not None:
                sys.stdout.write(f"reason: {_safe_cli_text(result.reason)}\n")
    except (OSError, UnicodeError) as error:
        sys.stderr.write(f"avui: cannot write replay report: {error}\n")
        return 2
    return 0 if result.ok else 1


def _record(args: argparse.Namespace) -> int:
    args.record = args.record_path
    args.replay = None
    return _run(args)


def _run(args: argparse.Namespace) -> int:
    replay_path = getattr(args, "replay", None)
    recording_path = getattr(args, "record", None)
    if replay_path is not None:
        if args.config is not None or recording_path is not None:
            sys.stderr.write(
                "avui: replay cannot be combined with a configuration or --record\n"
            )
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
            sys.stderr.write(
                "avui: run --replay accepts only replay PATH, --ascii, "
                "--colors, and --format\n"
            )
            return 2
        return _replay(args)
    if args.config is None:
        sys.stderr.write("avui: run requires CONFIG unless --replay is used\n")
        return 2
    if recording_path is not None and (args.render_once or args.safe_mode):
        sys.stderr.write(
            "avui: recording cannot be combined with --render-once or --safe-mode\n"
        )
        return 2
    if (args.crash_report is not None or args.export_diagnostics is not None) and not (
        args.safe_mode
    ):
        sys.stderr.write(
            "avui: --crash-report and --export-diagnostics require --safe-mode\n"
        )
        return 2
    if args.safe_mode:
        return _run_safe_mode(args)
    dumb_terminal = os.environ.get("TERM") == "dumb"
    if recording_path is not None and dumb_terminal:
        sys.stderr.write("avui: recording requires an interactive terminal\n")
        return 2
    if args.render_once or dumb_terminal:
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
            sys.stderr.write(
                f"avui: --profile {args.profile!r} requires explicit --trust; "
                "using restricted\n"
            )
        try:
            result = _load(argparse.Namespace(**values))
        except ValueError as error:
            sys.stderr.write(f"avui: {error}\n")
            return 2
        if not result.ok or result.plan is None or result.source.document is None:
            _write_diagnostics(result, args.config, sys.stderr)
            return _exit_code(result)
        _write_diagnostics(result, args.config, sys.stderr)
        sys.stderr.write(
            f"avui: {'TERM=dumb; ' if dumb_terminal else ''}"
            "using render-once/plain-text mode\n"
        )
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
        except PlainRenderError as error:
            sys.stderr.write(f"avui: cannot render application: {error}\n")
            return 2 if error.environment_error else 1
        except (OSError, UnicodeError) as error:
            sys.stderr.write(f"avui: cannot write plain-text frame: {error}\n")
            return 2
    explicit_trust = args.trust is not None
    values = vars(args).copy()
    values.update(
        trust=args.trust or TrustStance.RESTRICTED.value,
        profile=args.profile if explicit_trust else "restricted",
        allow_optional_plugin_declarations=True,
    )
    if not explicit_trust and args.profile is not None and args.profile != "restricted":
        sys.stderr.write(
            f"avui: --profile {args.profile!r} requires explicit --trust; "
            "using restricted\n"
        )
    load_args = argparse.Namespace(**values)
    try:
        result = _load(load_args)
    except ValueError as error:
        sys.stderr.write(f"avui: {error}\n")
        return 2
    if not result.ok or result.plan is None or result.source.document is None:
        _write_diagnostics(result, args.config, sys.stderr)
        return _exit_code(result)
    _write_diagnostics(result, args.config, sys.stderr)
    repl_adapters, agent_completions, adapter_diagnostics = _load_repl_adapter_plugins(
        load_args, result.source.document
    )
    for diagnostic in adapter_diagnostics:
        path = f" [{diagnostic.path}]" if diagnostic.path else ""
        sys.stderr.write(
            f"avui: optional adapter disabled: {diagnostic.message}{path}\n"
        )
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
            sys.stderr.write(f"avui: cannot initialize recording: {error}\n")
            return 1

    def finish(exit_code: int) -> int:
        if recording is None or recording_path is None:
            return exit_code
        try:
            metadata = recording.finalize(recording_path)
            _write_recording_metadata(metadata, args.output_format)
        except RecordingIOError as error:
            sys.stderr.write(f"avui: cannot write recording: {error}\n")
            return 2
        except (RecordingError, OSError, UnicodeError) as error:
            sys.stderr.write(f"avui: cannot finalize recording: {error}\n")
            return 1
        return exit_code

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
            sys.stderr.write(f"avui: cannot run application: {error}\n")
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
            sys.stderr.write(f"avui: terminal environment failure: {error}\n")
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
            sys.stderr.write(f"avui: terminal environment failure: {error}\n")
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
            sys.stderr.write(f"avui: runtime failure: {error}\n")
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
            sys.stderr.write(f"avui: runtime failure: {error}\n")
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
        sys.stderr.write("avui: fatal error; crash report unavailable\n")
    else:
        sys.stderr.write(
            f"avui: fatal error; crash report: {_safe_cli_text(written)}\n"
        )
    return exit_code


def _explain_layout(args: argparse.Namespace) -> int:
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
        sys.stderr.write(f"avui: {error}\n")
        return 2
    if not result.ok or result.plan is None:
        _write_diagnostics(result, args.config, sys.stderr)
        return _exit_code(result)
    try:
        report = build_layout_explanation(result.plan, args.config, args.widget)
        if args.output_format == "json":
            json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
            sys.stdout.write("\n")
        else:
            sys.stdout.write(layout_explanation_text(report))
    except LayoutSelectorError as error:
        sys.stderr.write(f"avui: {error}\n")
        return 2
    except (LayoutContentError, LayoutExplanationError) as error:
        sys.stderr.write(f"avui: {error}\n")
        return 1
    except (OSError, UnicodeError) as error:
        sys.stderr.write(f"avui: cannot write layout explanation: {error}\n")
        return 2
    return 0


def _doctor(args: argparse.Namespace) -> int:
    try:
        report = build_doctor_report(args.plugin_paths)
        write_doctor_report(
            report,
            sys.stdout,
            json_format=args.output_format == "json",
        )
        return 0
    except (OSError, UnicodeError, ValueError) as error:
        sys.stderr.write(f"avui: cannot inspect runtime environment: {error}\n")
        return 2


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
    parser.add_argument("--fps", type=int)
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
    schema.add_argument("--kind", choices=("app", "profiles", "lints"), default="app")
    schema.add_argument(
        "--format", dest="output_format", choices=("text", "json"), default="json"
    )
    schema.set_defaults(handler=_schema)

    version = commands.add_parser("version")
    version.add_argument(
        "--format", dest="output_format", choices=("text", "json"), default="text"
    )
    version.set_defaults(handler=_version)

    inspect = commands.add_parser("inspect")
    _add_inspection_flags(inspect)
    inspect.set_defaults(handler=_inspect)

    explain_layout = commands.add_parser("explain-layout")
    _add_explain_layout_flags(explain_layout)
    explain_layout.set_defaults(handler=_explain_layout)

    doctor = commands.add_parser("doctor")
    _add_doctor_flags(doctor)
    doctor.set_defaults(handler=_doctor)

    run = commands.add_parser("run")
    _add_run_flags(run, config_optional=True)
    run.set_defaults(handler=_run)

    record = commands.add_parser("record")
    _add_run_flags(record, recording_flags=False)
    record.add_argument("record_path", type=Path, metavar="PATH")
    record.set_defaults(handler=_record)

    replay = commands.add_parser("replay")
    replay.add_argument("replay", type=Path, metavar="PATH")
    replay.add_argument("--ascii", action="store_true")
    replay.add_argument(
        "--colors",
        choices=("auto", "truecolor", "256", "16", "8", "mono"),
        default="auto",
    )
    replay.add_argument(
        "--format", dest="output_format", choices=("text", "json"), default="text"
    )
    replay.set_defaults(handler=_replay)

    validate = commands.add_parser("validate", aliases=["check"])
    _add_loading_flags(validate)
    validate.set_defaults(handler=_validate)

    config = commands.add_parser("config")
    config_commands = config.add_subparsers(dest="config_command", required=True)
    normalize = config_commands.add_parser("normalize")
    normalize.add_argument("config", type=Path)
    normalize.add_argument("--out", type=Path)
    normalize.add_argument(
        "--format", dest="output_format", choices=("text", "json"), default="json"
    )
    normalize.set_defaults(handler=_normalize)
    migrate = config_commands.add_parser("migrate")
    migrate.add_argument("config", type=Path)
    migrate.add_argument("--to", dest="target", required=True)
    migrate.add_argument("--out", type=Path)
    migrate.add_argument(
        "--format", dest="output_format", choices=("text", "json"), default="text"
    )
    migrate.set_defaults(handler=_migrate)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return its stable AVUI-CLI-003 exit status."""

    parser = _build_parser()
    args = parser.parse_args(argv)
    handler = args.handler
    return int(handler(args))
