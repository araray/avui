"""Inert declarative trust/capability validation (Table 8.8 stage 9)."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, Iterable

from avui.config_schema import profile_matrix

from .composition import CompositionOptions
from .source import (
    Diagnostic,
    Severity,
    SourceDocument,
    SourceResult,
    child_path,
    index_path,
)
from .structure import StructuralValidationOptions
from .validation import (
    RegistryValidationOptions,
    SemanticValidationOptions,
    load_semantically_validated_app,
)

_CAPABILITY = "AVC-SECURITY-CAPABILITY"
_TRUST = "AVC-SECURITY-TRUST"
_SHELL = "AVC-SECURITY-SHELL"
_FILE_PERMISSION = "AVC-SECURITY-FILE-PERMISSION"
_PATH = "AVC-SECURITY-PATH"
_CONTROL = "AVC-SECURITY-CONTROL"
_DIAGNOSTIC_LIMIT = "AVC-DIAGNOSTIC-LIMIT"


class TrustStance(StrEnum):
    INSPECT_ONLY = "inspect-only"
    RESTRICTED = "restricted"
    TRUSTED = "trusted"


@dataclass(frozen=True, slots=True)
class SecurityClassification:
    executable_artifact: bool = False
    required_capabilities: frozenset[str] = frozenset()
    requested_capabilities: frozenset[str] = frozenset()

    def to_json(self) -> dict[str, bool | list[str]]:
        return {
            "executable_artifact": self.executable_artifact,
            "requested_capabilities": sorted(self.requested_capabilities),
            "required_capabilities": sorted(self.required_capabilities),
        }


@dataclass(frozen=True, slots=True)
class SecurityValidationOptions:
    trust: TrustStance = TrustStance.INSPECT_ONLY
    profile_override: str | None = None
    granted_capabilities: frozenset[str] = frozenset()
    no_shell: bool = False
    check_file_permissions: bool = True
    allowed_path_roots: tuple[Path, ...] = ()
    max_diagnostics: int = 256


@dataclass(frozen=True, slots=True)
class _CapabilityUse:
    capability: str
    object_path: str
    feature: str


@dataclass(frozen=True, slots=True)
class _FileSafety:
    known: bool = False
    owned_by_invoker: bool = True
    group_or_world_writable: bool = False

    @property
    def insecure(self) -> bool:
        return self.known and (
            not self.owned_by_invoker or self.group_or_world_writable
        )


class _SecuritySink:
    def __init__(self, document: SourceDocument, maximum: int) -> None:
        self.document = document
        self.maximum = maximum
        self.diagnostics: list[Diagnostic] = []
        self.limit_reported = False

    def add(
        self,
        code: str,
        message: str,
        object_path: str,
        suggestion: str | None = None,
        severity: Severity = Severity.ERROR,
    ) -> None:
        if len(self.diagnostics) < self.maximum:
            self.diagnostics.append(
                Diagnostic(
                    code,
                    severity,
                    message,
                    self.document.location_for(object_path),
                    object_path,
                    suggestion,
                    self.document.import_chain_for(object_path),
                )
            )
            return
        if not self.limit_reported:
            self.diagnostics.append(
                Diagnostic(
                    _DIAGNOSTIC_LIMIT,
                    Severity.ERROR,
                    f"security diagnostics exceed the configured ceiling of {self.maximum}",
                    self.document.location_for(""),
                    "",
                    import_chain=self.document.import_chain_for(""),
                )
            )
            self.limit_reported = True


def _mapping(value: Any) -> dict[str, Any] | None:
    return value if isinstance(value, dict) else None


def _string_value(value: dict[str, Any] | None, key: str, fallback: str = "") -> str:
    candidate = value.get(key) if value is not None else None
    return candidate if isinstance(candidate, str) else fallback


def _bool_value(value: dict[str, Any] | None, key: str, fallback: bool = False) -> bool:
    candidate = value.get(key) if value is not None else None
    return candidate if isinstance(candidate, bool) else fallback


def _active_profile(
    document: SourceDocument, options: SecurityValidationOptions
) -> tuple[str, dict[str, Any] | None]:
    profile_name = options.profile_override or ""
    root = _mapping(document.value)
    application = _mapping(root.get("application")) if root is not None else None
    if options.profile_override is None:
        profile_name = _string_value(application, "profile")
    profiles = profile_matrix().get("profiles", {})
    profile = profiles.get(profile_name) if isinstance(profiles, dict) else None
    return profile_name, profile if isinstance(profile, dict) else None


def _capability_matrix(profile: dict[str, Any] | None) -> dict[str, Any] | None:
    return _mapping(profile.get("capabilities")) if profile is not None else None


def _capability_policy(matrix: dict[str, Any] | None, capability: str) -> str | None:
    policy = matrix.get(capability) if matrix is not None else None
    return policy if isinstance(policy, str) else None


def _capability_uses(document: SourceDocument) -> list[_CapabilityUse]:
    uses: list[_CapabilityUse] = []
    root = _mapping(document.value)
    providers = _mapping(root.get("providers")) if root is not None else None
    if providers is not None:
        for provider_name in sorted(providers):
            provider = _mapping(providers[provider_name])
            if provider is None:
                continue
            object_path = child_path("/providers", provider_name)
            type_name = _string_value(provider, "type")
            if type_name in {"command", "command-stream"}:
                uses.append(
                    _CapabilityUse(
                        "process.execute",
                        child_path(object_path, "type"),
                        f"command provider '{provider_name}'",
                    )
                )
            if _bool_value(provider, "shell"):
                uses.append(
                    _CapabilityUse(
                        "process.shell",
                        child_path(object_path, "shell"),
                        f"shell provider '{provider_name}'",
                    )
                )
            if type_name in {"http", "stream-socket"}:
                uses.append(
                    _CapabilityUse(
                        "network.http",
                        child_path(object_path, "type"),
                        f"network provider '{provider_name}'",
                    )
                )

    commands = _mapping(root.get("commands")) if root is not None else None
    if commands is not None:
        for command_name in sorted(commands):
            command = _mapping(commands[command_name])
            capabilities = command.get("capabilities") if command is not None else None
            if not isinstance(capabilities, list):
                continue
            for capability_index, capability in enumerate(capabilities):
                if isinstance(capability, str):
                    uses.append(
                        _CapabilityUse(
                            capability,
                            index_path(
                                child_path(
                                    child_path("/commands", command_name),
                                    "capabilities",
                                ),
                                capability_index,
                            ),
                            f"command '{command_name}'",
                        )
                    )

    plugins = root.get("plugins") if root is not None else None
    if isinstance(plugins, list) and plugins:
        for index, plugin_value in enumerate(plugins):
            plugin_path = index_path("/plugins", index)
            uses.append(
                _CapabilityUse("plugins.load", plugin_path, "plugin declaration")
            )
            plugin = _mapping(plugin_value)
            capabilities = plugin.get("capabilities") if plugin is not None else None
            if not isinstance(capabilities, list):
                continue
            name = _string_value(plugin, "name", "<unnamed>")
            for capability_index, capability in enumerate(capabilities):
                if isinstance(capability, str):
                    uses.append(
                        _CapabilityUse(
                            capability,
                            index_path(
                                child_path(plugin_path, "capabilities"),
                                capability_index,
                            ),
                            f"plugin '{name}'",
                        )
                    )

    if document.secret_paths:
        uses.append(
            _CapabilityUse(
                "secrets.read", sorted(document.secret_paths)[0], "secret reference"
            )
        )

    control = _mapping(root.get("control")) if root is not None else None
    if control is not None:
        for adapter in ("mcp", "ahp"):
            endpoint = _mapping(control.get(adapter))
            if endpoint is not None and _bool_value(endpoint, "enabled"):
                object_path = child_path("/control", adapter)
                uses.append(
                    _CapabilityUse(
                        f"control.{adapter}",
                        child_path(object_path, "enabled"),
                        f"{adapter} control adapter",
                    )
                )
    return uses


def _requested_capabilities(document: SourceDocument) -> frozenset[str]:
    root = _mapping(document.value)
    settings = _mapping(root.get("settings")) if root is not None else None
    capabilities = settings.get("capabilities") if settings is not None else None
    return (
        frozenset(item for item in capabilities if isinstance(item, str))
        if isinstance(capabilities, list)
        else frozenset()
    )


def _restricted_capability(capability: str) -> bool:
    return capability in {
        "process.execute",
        "process.shell",
        "network.http",
        "plugins.load",
        "control.mcp",
        "control.ahp",
    }


def _validate_capability_use(
    sink: _SecuritySink,
    use: _CapabilityUse,
    matrix: dict[str, Any] | None,
    options: SecurityValidationOptions,
    profile_name: str,
) -> None:
    policy = _capability_policy(matrix, use.capability)
    if policy is None:
        if matrix is not None:
            sink.add(
                _CAPABILITY,
                f"{use.feature} requires unknown capability '{use.capability}'",
                use.object_path,
            )
        return
    if policy == "denied":
        sink.add(
            _CAPABILITY,
            f"{use.feature} requires capability '{use.capability}', denied by "
            f"profile '{profile_name}'",
            use.object_path,
            "remove the declaration or select an admitting profile",
        )
        return
    if options.trust is TrustStance.RESTRICTED and _restricted_capability(
        use.capability
    ):
        sink.add(
            _TRUST,
            f"{use.feature} is forbidden by the restricted trust stance",
            use.object_path,
            "remove the declaration or grant trusted posture",
        )
        return
    if options.trust is TrustStance.INSPECT_ONLY and use.capability in {
        "process.shell",
        "control.mcp",
        "control.ahp",
    }:
        sink.add(
            _SHELL if use.capability == "process.shell" else _CONTROL,
            f"{use.feature} requires a trusted document stance",
            use.object_path,
            "remove the declaration or grant trusted posture",
        )
        return
    if (
        options.trust is TrustStance.TRUSTED
        and policy == "allowlisted"
        and use.capability not in options.granted_capabilities
    ):
        sink.add(
            _CAPABILITY,
            f"{use.feature} requires an explicit grant for allowlisted capability "
            f"'{use.capability}'",
            use.object_path,
            f"grant {use.capability} explicitly",
        )


def _validate_document_requests(
    sink: _SecuritySink,
    document: SourceDocument,
    matrix: dict[str, Any] | None,
    profile_name: str,
) -> None:
    root = _mapping(document.value)
    settings = _mapping(root.get("settings")) if root is not None else None
    requests = settings.get("capabilities") if settings is not None else None
    if not isinstance(requests, list):
        return
    for index, capability in enumerate(requests):
        if not isinstance(capability, str):
            continue
        policy = _capability_policy(matrix, capability)
        object_path = index_path("/settings/capabilities", index)
        if policy is None:
            if matrix is not None:
                sink.add(
                    _CAPABILITY,
                    f"unknown requested capability '{capability}'",
                    object_path,
                )
        elif policy == "denied":
            sink.add(
                _CAPABILITY,
                f"requested capability '{capability}' is denied by profile "
                f"'{profile_name}'",
                object_path,
                "remove the request or select an admitting profile",
            )


def _validate_control_capabilities(
    sink: _SecuritySink,
    document: SourceDocument,
    matrix: dict[str, Any] | None,
    profile_name: str,
    options: SecurityValidationOptions,
) -> None:
    root = _mapping(document.value)
    control = _mapping(root.get("control")) if root is not None else None
    if control is None:
        return
    for adapter in ("mcp", "ahp"):
        endpoint = _mapping(control.get(adapter))
        capabilities = endpoint.get("capabilities") if endpoint is not None else None
        if not isinstance(capabilities, list):
            continue
        endpoint_path = child_path("/control", adapter)
        for index, capability in enumerate(capabilities):
            if not isinstance(capability, str):
                continue
            object_path = index_path(child_path(endpoint_path, "capabilities"), index)
            policy = _capability_policy(matrix, capability)
            if policy is None:
                if matrix is not None:
                    sink.add(
                        _CONTROL,
                        f"{adapter} lists unknown profile capability '{capability}'",
                        object_path,
                    )
                continue
            if policy == "denied":
                sink.add(
                    _CONTROL,
                    f"{adapter} lists capability '{capability}', denied by profile "
                    f"'{profile_name}'",
                    object_path,
                )
            elif (
                endpoint is not None
                and _bool_value(endpoint, "enabled")
                and options.trust is TrustStance.TRUSTED
                and policy == "allowlisted"
                and capability not in options.granted_capabilities
            ):
                sink.add(
                    _CONTROL,
                    f"{adapter} capability '{capability}' requires an explicit grant",
                    object_path,
                    f"grant {capability} explicitly",
                )


def _pseudo_source(file_name: str) -> bool:
    return not file_name or (file_name.startswith("<") and file_name.endswith(">"))


def _inspect_file(path: str | Path) -> _FileSafety:
    if os.name == "nt" or not hasattr(os, "geteuid"):
        return _FileSafety()
    try:
        status = os.stat(path)
    except OSError:
        return _FileSafety()
    return _FileSafety(
        True,
        status.st_uid == os.geteuid(),
        bool(status.st_mode & (stat.S_IWGRP | stat.S_IWOTH)),
    )


def _source_files(document: SourceDocument) -> dict[str, str]:
    files: dict[str, str] = {}
    for object_path in sorted(document.provenance):
        file_name = document.provenance[object_path].file
        if not _pseudo_source(file_name):
            files.setdefault(file_name, object_path)
    return files


def _validate_source_permissions(
    sink: _SecuritySink, document: SourceDocument
) -> dict[str, _FileSafety]:
    safety: dict[str, _FileSafety] = {}
    for file_name, object_path in sorted(_source_files(document).items()):
        status = _inspect_file(file_name)
        safety[file_name] = status
        if not status.insecure:
            continue
        reasons: list[str] = []
        if not status.owned_by_invoker:
            reasons.append("is not owned by the invoking user")
        if status.group_or_world_writable:
            reasons.append("is group- or world-writable")
        sink.add(
            _FILE_PERMISSION,
            f"configuration file '{file_name}' {' and '.join(reasons)}",
            object_path,
            "make the file owner-controlled before granting trust",
            Severity.WARNING,
        )
    return safety


def _normalized_absolute(path: str | Path) -> Path:
    return Path(path).resolve(strict=False)


def _within(candidate: Path, roots: Iterable[Path]) -> bool:
    return any(candidate == root or candidate.is_relative_to(root) for root in roots)


def _resolve_declared_path(
    document: SourceDocument, object_path: str, spelling: str
) -> Path:
    declared = Path(spelling)
    if declared.is_absolute():
        return _normalized_absolute(declared)
    source = document.location_for(object_path).file
    base = Path.cwd() if _pseudo_source(source) else _normalized_absolute(source).parent
    return _normalized_absolute(base / declared)


def _validate_one_path(
    sink: _SecuritySink,
    document: SourceDocument,
    options: SecurityValidationOptions,
    value: Any,
    object_path: str,
    plugin_path: bool,
) -> None:
    if not isinstance(value, str) or object_path in document.secret_paths:
        return
    resolved = _resolve_declared_path(document, object_path, value)
    roots = tuple(_normalized_absolute(root) for root in options.allowed_path_roots)
    if roots and not _within(resolved, roots):
        sink.add(
            _PATH,
            f"declared path '{resolved}' escapes all allowed roots",
            object_path,
            "choose a path within an explicitly allowed root",
        )
    if plugin_path:
        safety = _inspect_file(resolved)
        if safety.known and safety.group_or_world_writable:
            sink.add(
                _FILE_PERMISSION,
                f"plugin path '{resolved}' is group- or world-writable",
                object_path,
                "remove group/world write permission from the plugin path",
            )


def _validate_declared_paths(
    sink: _SecuritySink,
    document: SourceDocument,
    options: SecurityValidationOptions,
) -> None:
    root = _mapping(document.value)
    providers = _mapping(root.get("providers")) if root is not None else None
    if providers is not None:
        for provider_name in sorted(providers):
            provider = _mapping(providers[provider_name])
            if provider is None:
                continue
            provider_path = child_path("/providers", provider_name)
            for field_name in ("path", "cwd"):
                if field_name in provider:
                    _validate_one_path(
                        sink,
                        document,
                        options,
                        provider[field_name],
                        child_path(provider_path, field_name),
                        False,
                    )
    themes = root.get("themes") if root is not None else None
    if isinstance(themes, list):
        for index, theme_value in enumerate(themes):
            theme = _mapping(theme_value)
            if theme is not None and "path" in theme:
                _validate_one_path(
                    sink,
                    document,
                    options,
                    theme["path"],
                    child_path(index_path("/themes", index), "path"),
                    False,
                )
    persistence = _mapping(root.get("persistence")) if root is not None else None
    if persistence is not None and "path" in persistence:
        _validate_one_path(
            sink,
            document,
            options,
            persistence["path"],
            "/persistence/path",
            False,
        )
    plugins = root.get("plugins") if root is not None else None
    if isinstance(plugins, list):
        for index, plugin_value in enumerate(plugins):
            plugin = _mapping(plugin_value)
            if plugin is not None and "path" in plugin:
                _validate_one_path(
                    sink,
                    document,
                    options,
                    plugin["path"],
                    child_path(index_path("/plugins", index), "path"),
                    True,
                )


def _validate_shell_policy(
    sink: _SecuritySink,
    document: SourceDocument,
    options: SecurityValidationOptions,
    source_safety: dict[str, _FileSafety],
) -> None:
    root = _mapping(document.value)
    providers = _mapping(root.get("providers")) if root is not None else None
    if providers is None:
        return
    for provider_name in sorted(providers):
        provider = _mapping(providers[provider_name])
        if provider is None or not _bool_value(provider, "shell"):
            continue
        object_path = child_path(child_path("/providers", provider_name), "shell")
        if options.no_shell:
            sink.add(
                _SHELL,
                f"shell provider '{provider_name}' is forbidden by --no-shell",
                object_path,
                "use argv/cmd without shell mode",
            )
        if not options.check_file_permissions:
            continue
        source = document.location_for(object_path).file
        safety = source_safety.get(source)
        if safety is not None and safety.insecure:
            sink.add(
                _SHELL,
                f"shell provider '{provider_name}' comes from a file not controlled "
                "solely by the invoking user",
                object_path,
                "fix file ownership and group/world write permissions",
            )


def _validate_approval_policy(
    sink: _SecuritySink,
    document: SourceDocument,
    options: SecurityValidationOptions,
) -> None:
    root = _mapping(document.value)
    settings = _mapping(root.get("settings")) if root is not None else None
    approvals = _mapping(settings.get("approvals")) if settings is not None else None
    if approvals is None:
        return
    if _bool_value(approvals, "remembered"):
        if options.trust is not TrustStance.TRUSTED:
            sink.add(
                _TRUST,
                "remembered approvals require a trusted document stance",
                "/settings/approvals/remembered",
                "disable remembered approvals or grant trusted posture",
            )
        if settings is not None and settings.get("persist") is False:
            sink.add(
                _TRUST,
                "remembered approvals require persistence",
                "/settings/persist",
                "enable persistence or disable remembered approvals",
            )
    timeouts = _mapping(approvals.get("timeouts"))
    if timeouts is None:
        return
    for request_class, value in sorted(timeouts.items()):
        if request_class.startswith("x-"):
            continue
        rule = _mapping(value)
        if (
            rule is not None
            and rule.get("on_timeout") == "allow"
            and options.trust is not TrustStance.TRUSTED
        ):
            sink.add(
                _TRUST,
                "allow-on-timeout requires a trusted document stance",
                child_path(
                    child_path("/settings/approvals/timeouts", request_class),
                    "on_timeout",
                ),
                "use deny or grant trusted posture",
            )


def classify_app_security(document: SourceDocument) -> SecurityClassification:
    """Classify executable content and capabilities without granting them."""

    root = _mapping(document.value)
    commands = _mapping(root.get("commands")) if root is not None else None
    executable = bool(commands)
    providers = _mapping(root.get("providers")) if root is not None else None
    if providers is not None:
        executable = executable or any(
            _string_value(_mapping(value), "type") in {"command", "command-stream"}
            for value in providers.values()
        )
    return SecurityClassification(
        executable,
        frozenset(use.capability for use in _capability_uses(document)),
        _requested_capabilities(document),
    )


def validate_app_security(
    document: SourceDocument,
    options: SecurityValidationOptions | None = None,
) -> SourceResult:
    """Validate stage-9 trust/capability/path policy without execution."""

    settings = options or SecurityValidationOptions()
    sink = _SecuritySink(document, settings.max_diagnostics)
    profile_name, profile = _active_profile(document, settings)
    matrix = _capability_matrix(profile)
    _validate_document_requests(sink, document, matrix, profile_name)
    for use in _capability_uses(document):
        _validate_capability_use(sink, use, matrix, settings, profile_name)
    _validate_control_capabilities(sink, document, matrix, profile_name, settings)
    source_safety = (
        _validate_source_permissions(sink, document)
        if settings.check_file_permissions
        else {}
    )
    _validate_shell_policy(sink, document, settings, source_safety)
    _validate_declared_paths(sink, document, settings)
    _validate_approval_policy(sink, document, settings)
    return SourceResult(document, sink.diagnostics)


def load_security_validated_app(
    root_path: str | Path,
    composition_options: CompositionOptions | None = None,
    structural_options: StructuralValidationOptions = StructuralValidationOptions(),
    registry_options: RegistryValidationOptions | None = None,
    semantic_options: SemanticValidationOptions | None = None,
    security_options: SecurityValidationOptions | None = None,
) -> SourceResult:
    """Run inert stages 1-9 with one effective profile override."""

    registry = registry_options or RegistryValidationOptions()
    security = security_options or SecurityValidationOptions()
    if security.profile_override is not None:
        registry = replace(registry, profile_override=security.profile_override)
    elif registry.profile_override is not None:
        security = replace(security, profile_override=registry.profile_override)
    result = load_semantically_validated_app(
        root_path,
        composition_options,
        structural_options,
        registry,
        semantic_options,
    )
    if result.document is None:
        return result
    if not security.allowed_path_roots:
        security = replace(
            security,
            allowed_path_roots=(_normalized_absolute(root_path).parent,),
        )
    validated = validate_app_security(result.document, security)
    result.document = validated.document
    result.diagnostics.extend(validated.diagnostics)
    return result
