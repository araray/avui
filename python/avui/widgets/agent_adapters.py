"""Controlled optional REPL adapter packages (AVUI-AGT-022)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import stat
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from types import MappingProxyType, ModuleType
from typing import Any, cast

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from jsonschema.exceptions import SchemaError, ValidationError  # type: ignore[import-untyped]

from avui.errors import ArgumentError, PluginError

from .agent_composer import (
    AgentCompletionRegistration,
    AgentCompletionRegistry,
    AgentComposer,
    CompletionAdapter,
)

REPL_ADAPTER_PLUGIN_SCHEMA = "avui.repl-adapter-plugin/v1"
REPL_ADAPTER_PLUGIN_SUFFIX = ".avui-repl-plugin.json"
DEFAULT_FRAMEWORK_VERSION = "0.0.0"
MAX_ADAPTERS = 256
MAX_PLUGIN_ROOTS = 32
MAX_PLUGIN_MANIFESTS = 128
MAX_PLUGIN_ADAPTERS = 64
MAX_PLUGIN_MANIFEST_BYTES = 256 * 1024
MAX_PLUGIN_MODULE_BYTES = 64 * 1024 * 1024
MAX_PLUGIN_TEXT = 512

_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9._/-]{0,127}$")
_CAPABILITY = re.compile(r"^[a-z0-9_-]+(?:\.[a-z0-9_-]+)*$")
_SEMVER = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)
_COMPARATOR = re.compile(r"^(<=|>=|<|>|=|==)?(.+)$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_DISCOVERY_SOURCE = "avui.widgets.ReplAdapterPluginLoader.discover"


def _adapter_argument(
    message: str,
    parameter: str,
    source: str,
    *,
    context: Mapping[str, object] | None = None,
) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
        context=context,
    )


class ReplAdapterKind(Enum):
    LINE_EDITING = "line-editing"
    COMPLETION = "completion"
    HISTORY_IMPORT = "history-import"
    EVENT_STREAM = "event-stream"


@dataclass(frozen=True, slots=True)
class ReplAdapterOrigin:
    package: str
    publisher: str
    path_or_uri: str
    content_hash: str = ""

    def __post_init__(self) -> None:
        for name, value in (
            ("package", self.package),
            ("publisher", self.publisher),
            ("path-or-uri", self.path_or_uri),
        ):
            if not isinstance(value, str) or not 0 < len(value) <= MAX_PLUGIN_TEXT:
                raise _adapter_argument(
                    f"adapter origin {name} must be bounded text",
                    name.replace("-", "_"),
                    "avui.widgets.ReplAdapterOrigin",
                    context={"maximum_characters": MAX_PLUGIN_TEXT},
                )
        if not isinstance(self.content_hash, str) or (
            self.content_hash and not _SHA256.fullmatch(self.content_hash)
        ):
            raise _adapter_argument(
                "adapter origin hash must be lowercase SHA-256",
                "content_hash",
                "avui.widgets.ReplAdapterOrigin",
            )


@dataclass(frozen=True, slots=True)
class ReplAdapterDescriptor:
    name: str
    kind: ReplAdapterKind
    schema: Mapping[str, Any]
    version: str
    capabilities: tuple[str, ...]
    origin: ReplAdapterOrigin
    framework: str

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not _NAME.fullmatch(self.name):
            raise _adapter_argument(
                "adapter descriptor requires a stable name",
                "name",
                "avui.widgets.ReplAdapterDescriptor",
            )
        if not isinstance(self.kind, ReplAdapterKind):
            raise _adapter_argument(
                "adapter descriptor requires a typed kind",
                "kind",
                "avui.widgets.ReplAdapterDescriptor",
            )
        if not isinstance(self.schema, Mapping):
            raise _adapter_argument(
                "adapter descriptor schema must be a mapping",
                "schema",
                "avui.widgets.ReplAdapterDescriptor",
            )
        try:
            Draft202012Validator.check_schema(dict(self.schema))
        except SchemaError as error:
            raise _adapter_argument(
                f"adapter descriptor schema is invalid: {error.message}",
                "schema",
                "avui.widgets.ReplAdapterDescriptor",
            ) from error
        _parse_semver(
            self.version,
            source="avui.widgets.ReplAdapterDescriptor",
            parameter="version",
        )
        if not isinstance(self.capabilities, tuple):
            raise _adapter_argument(
                "adapter capabilities must be a tuple",
                "capabilities",
                "avui.widgets.ReplAdapterDescriptor",
            )
        if len(self.capabilities) > 64:
            raise _adapter_argument(
                "adapter capabilities must be bounded and unique",
                "capabilities",
                "avui.widgets.ReplAdapterDescriptor",
                context={"maximum_items": 64},
            )
        if any(
            not isinstance(value, str)
            or len(value) > 64
            or not _CAPABILITY.fullmatch(value)
            for value in self.capabilities
        ):
            raise _adapter_argument(
                "adapter capability ID is invalid",
                "capabilities",
                "avui.widgets.ReplAdapterDescriptor",
            )
        if len(set(self.capabilities)) != len(self.capabilities):
            raise _adapter_argument(
                "adapter capabilities must be bounded and unique",
                "capabilities",
                "avui.widgets.ReplAdapterDescriptor",
                context={"maximum_items": 64},
            )
        if not isinstance(self.origin, ReplAdapterOrigin):
            raise _adapter_argument(
                "adapter descriptor requires typed origin metadata",
                "origin",
                "avui.widgets.ReplAdapterDescriptor",
            )
        if not isinstance(self.framework, str) or not 0 < len(self.framework) <= 128:
            raise _adapter_argument(
                "adapter framework range must be bounded text",
                "framework",
                "avui.widgets.ReplAdapterDescriptor",
                context={"maximum_characters": 128},
            )
        _validate_version_range(
            self.framework,
            source="avui.widgets.ReplAdapterDescriptor",
            parameter="framework",
        )


ReplAdapterFactory = Callable[[Mapping[str, Any]], object]


@dataclass(frozen=True, slots=True)
class ReplAdapterRegistration:
    descriptor: ReplAdapterDescriptor
    factory: ReplAdapterFactory

    def __post_init__(self) -> None:
        if not isinstance(self.descriptor, ReplAdapterDescriptor):
            raise _adapter_argument(
                "adapter registration requires a descriptor",
                "descriptor",
                "avui.widgets.ReplAdapterRegistration",
            )
        if not callable(self.factory):
            raise _adapter_argument(
                "adapter registration requires a factory",
                "factory",
                "avui.widgets.ReplAdapterRegistration",
            )


@dataclass(frozen=True, slots=True)
class ReplAdapterRegistrationResult:
    ok: bool
    diagnostic: str = ""


class ReplAdapterRegistry:
    """Application-scoped adapter registry; unknown names never import code."""

    def __init__(self) -> None:
        self._entries: dict[str, ReplAdapterRegistration] = {}

    def add(
        self, registration: ReplAdapterRegistration, *, override: bool = False
    ) -> ReplAdapterRegistrationResult:
        if not isinstance(registration, ReplAdapterRegistration):
            raise _adapter_argument(
                "adapter registry requires a typed registration",
                "registration",
                "avui.widgets.ReplAdapterRegistry.add",
            )
        name = registration.descriptor.name
        existing = self._entries.get(name)
        if existing is not None:
            origins = (
                f"existing origin {existing.descriptor.origin.package!r}, "
                f"incoming origin {registration.descriptor.origin.package!r}"
            )
            if not override:
                return ReplAdapterRegistrationResult(
                    False,
                    f"agent-adapter.duplicate: {name!r} is already registered "
                    f"({origins})",
                )
            self._entries[name] = registration
            return ReplAdapterRegistrationResult(
                True,
                f"agent-adapter.override: {name!r} replaced ({origins})",
            )
        if len(self._entries) >= MAX_ADAPTERS:
            return ReplAdapterRegistrationResult(
                False,
                f"agent-adapter.limit: registry exceeds {MAX_ADAPTERS} entries",
            )
        self._entries[name] = registration
        return ReplAdapterRegistrationResult(True)

    def remove(self, name: str) -> bool:
        if not isinstance(name, str):
            raise _adapter_argument(
                "adapter registry name must be text",
                "name",
                "avui.widgets.ReplAdapterRegistry.remove",
            )
        return self._entries.pop(name, None) is not None

    def lookup(self, name: str) -> ReplAdapterRegistration | None:
        if not isinstance(name, str):
            raise _adapter_argument(
                "adapter registry name must be text",
                "name",
                "avui.widgets.ReplAdapterRegistry.lookup",
            )
        return self._entries.get(name)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._entries))

    def create(self, name: str, config: Mapping[str, Any]) -> object:
        registration = self.lookup(name)
        if registration is None:
            raise _adapter_argument(
                f"agent-adapter.unknown: {name!r}",
                "name",
                "avui.widgets.ReplAdapterRegistry.create",
                context={"adapter": name},
            )
        if not isinstance(config, Mapping):
            raise _adapter_argument(
                "adapter configuration must be a mapping",
                "config",
                "avui.widgets.ReplAdapterRegistry.create",
            )
        selected = dict(config)
        try:
            Draft202012Validator(dict(registration.descriptor.schema)).validate(
                selected
            )
        except ValidationError as error:
            path = "/".join(str(value) for value in error.absolute_path)
            suffix = f" at {path}" if path else ""
            raise _adapter_argument(
                f"agent-adapter.config: {name!r}{suffix}: {error.message}",
                "config",
                "avui.widgets.ReplAdapterRegistry.create",
                context={"adapter": name, "path": path},
            ) from error
        adapter = registration.factory(MappingProxyType(selected))
        if not callable(adapter):
            raise _adapter_argument(
                f"agent-adapter.factory: {name!r} returned a non-callable adapter",
                "name",
                "avui.widgets.ReplAdapterRegistry.create",
                context={"adapter": name},
            )
        return adapter

    def install_completion(
        self,
        name: str,
        config: Mapping[str, Any],
        completions: AgentCompletionRegistry,
    ) -> None:
        registration = self.lookup(name)
        if registration is None:
            raise _adapter_argument(
                f"agent-adapter.unknown: {name!r}",
                "name",
                "avui.widgets.ReplAdapterRegistry.install_completion",
                context={"adapter": name},
            )
        if registration.descriptor.kind is not ReplAdapterKind.COMPLETION:
            raise _adapter_argument(
                f"agent-adapter.kind: {name!r} is not completion",
                "name",
                "avui.widgets.ReplAdapterRegistry.install_completion",
                context={"adapter": name},
            )
        if not isinstance(completions, AgentCompletionRegistry):
            raise _adapter_argument(
                "completion installation requires a completion registry",
                "completions",
                "avui.widgets.ReplAdapterRegistry.install_completion",
            )
        adapter = cast(CompletionAdapter, self.create(name, config))
        completions.add(
            AgentCompletionRegistration(
                name,
                registration.descriptor.origin.package,
                adapter,
            )
        )

    def import_history(
        self,
        name: str,
        config: Mapping[str, Any],
        composer: AgentComposer,
        diagnose: Callable[[str], None],
    ) -> int:
        """Run one optional import; every adapter failure is diagnostic-only."""

        if not isinstance(composer, AgentComposer):
            raise _adapter_argument(
                "history import requires an AgentComposer",
                "composer",
                "avui.widgets.ReplAdapterRegistry.import_history",
            )
        if not callable(diagnose):
            raise _adapter_argument(
                "history import requires a diagnostic sink",
                "diagnose",
                "avui.widgets.ReplAdapterRegistry.import_history",
            )
        try:
            registration = self.lookup(name)
            if registration is None:
                raise _adapter_argument(
                    f"unknown registered adapter {name!r}",
                    "name",
                    "avui.widgets.ReplAdapterRegistry.import_history",
                    context={"adapter": name},
                )
            if registration.descriptor.kind is not ReplAdapterKind.HISTORY_IMPORT:
                raise _adapter_argument(
                    f"adapter {name!r} is not a history import",
                    "name",
                    "avui.widgets.ReplAdapterRegistry.import_history",
                    context={"adapter": name},
                )
            source = cast(Callable[[], object], self.create(name, config))
            entries = source()
            if isinstance(entries, (str, bytes)) or not isinstance(entries, Sequence):
                raise _adapter_argument(
                    "history adapter must return a sequence of strings",
                    "name",
                    "avui.widgets.ReplAdapterRegistry.import_history",
                    context={"adapter": name},
                )
            return composer.import_history(cast(Sequence[str], entries))
        except Exception as error:
            diagnose(f"agent-adapter.history: {error}")
            return 0

    def _can_add_all(self, registrations: Sequence[ReplAdapterRegistration]) -> str:
        names = [registration.descriptor.name for registration in registrations]
        if len(names) != len(set(names)):
            return "plugin registered duplicate adapter names"
        conflict = next((name for name in names if name in self._entries), None)
        if conflict is not None:
            existing = self._entries[conflict]
            incoming = next(
                registration
                for registration in registrations
                if registration.descriptor.name == conflict
            )
            return (
                f"adapter {conflict!r} conflicts with existing origin "
                f"{existing.descriptor.origin.package!r}; incoming origin "
                f"{incoming.descriptor.origin.package!r}"
            )
        if len(self._entries) + len(registrations) > MAX_ADAPTERS:
            return f"registry would exceed {MAX_ADAPTERS} entries"
        return ""


@dataclass(frozen=True, slots=True)
class ReplAdapterDiscoveryOptions:
    roots: tuple[Path, ...]
    allowlist: frozenset[str]
    trusted_plugins: frozenset[str]
    granted_capabilities: frozenset[str]
    hardened: bool = False
    explicit_manifests: tuple[Path, ...] = ()
    framework_version: str = DEFAULT_FRAMEWORK_VERSION
    max_manifests: int = MAX_PLUGIN_MANIFESTS
    selected_versions: tuple[tuple[str, str], ...] = ()
    declared_capabilities: tuple[tuple[str, frozenset[str]], ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.roots, tuple) or any(
            not isinstance(path, Path) for path in self.roots
        ):
            raise _adapter_argument(
                "adapter discovery roots must be a tuple of paths",
                "roots",
                "avui.widgets.ReplAdapterDiscoveryOptions",
            )
        if len(self.roots) > MAX_PLUGIN_ROOTS:
            raise _adapter_argument(
                f"adapter discovery permits at most {MAX_PLUGIN_ROOTS} roots",
                "roots",
                "avui.widgets.ReplAdapterDiscoveryOptions",
                context={"maximum_items": MAX_PLUGIN_ROOTS},
            )
        if not all(
            isinstance(values, frozenset)
            and all(isinstance(value, str) for value in values)
            for values in (
                self.allowlist,
                self.trusted_plugins,
                self.granted_capabilities,
            )
        ):
            raise _adapter_argument(
                "adapter discovery allowlists and grants must be frozensets",
                "allowlist/trusted_plugins/granted_capabilities",
                "avui.widgets.ReplAdapterDiscoveryOptions",
            )
        if not isinstance(self.hardened, bool):
            raise _adapter_argument(
                "adapter hardened mode must be boolean",
                "hardened",
                "avui.widgets.ReplAdapterDiscoveryOptions",
            )
        if not isinstance(self.explicit_manifests, tuple) or any(
            not isinstance(path, Path) for path in self.explicit_manifests
        ):
            raise _adapter_argument(
                "explicit adapter manifests must be a tuple of paths",
                "explicit_manifests",
                "avui.widgets.ReplAdapterDiscoveryOptions",
            )
        _parse_semver(
            self.framework_version,
            source="avui.widgets.ReplAdapterDiscoveryOptions",
            parameter="framework_version",
        )
        if (
            type(self.max_manifests) is not int
            or not 1 <= self.max_manifests <= MAX_PLUGIN_MANIFESTS
        ):
            raise _adapter_argument(
                f"adapter manifest limit must be within 1..{MAX_PLUGIN_MANIFESTS}",
                "max_manifests",
                "avui.widgets.ReplAdapterDiscoveryOptions",
                context={"minimum": 1, "maximum": MAX_PLUGIN_MANIFESTS},
            )
        if not isinstance(self.selected_versions, tuple) or any(
            not isinstance(item, tuple) or len(item) != 2
            for item in self.selected_versions
        ):
            raise _adapter_argument(
                "selected adapter versions must be name/range pairs",
                "selected_versions",
                "avui.widgets.ReplAdapterDiscoveryOptions",
            )
        selected_names: set[str] = set()
        for name, selected_range in self.selected_versions:
            if not isinstance(name, str) or not _NAME.fullmatch(name):
                raise _adapter_argument(
                    "selected adapter package name is invalid",
                    "selected_versions",
                    "avui.widgets.ReplAdapterDiscoveryOptions",
                )
            if name in selected_names:
                raise _adapter_argument(
                    "selected adapter package version is duplicated",
                    "selected_versions",
                    "avui.widgets.ReplAdapterDiscoveryOptions",
                    context={"package": name},
                )
            selected_names.add(name)
            if not isinstance(selected_range, str):
                raise _adapter_argument(
                    "selected adapter package version range must be text",
                    "selected_versions",
                    "avui.widgets.ReplAdapterDiscoveryOptions",
                    context={"package": name},
                )
            _validate_version_range(
                selected_range,
                source="avui.widgets.ReplAdapterDiscoveryOptions",
                parameter="selected_versions",
            )
        if not isinstance(self.declared_capabilities, tuple) or any(
            not isinstance(item, tuple) or len(item) != 2
            for item in self.declared_capabilities
        ):
            raise _adapter_argument(
                "declared adapter capabilities must be package/set pairs",
                "declared_capabilities",
                "avui.widgets.ReplAdapterDiscoveryOptions",
            )
        capability_names: set[str] = set()
        for name, capabilities in self.declared_capabilities:
            if not isinstance(name, str) or not _NAME.fullmatch(name):
                raise _adapter_argument(
                    "declared adapter package name is invalid",
                    "declared_capabilities",
                    "avui.widgets.ReplAdapterDiscoveryOptions",
                )
            if name in capability_names or not isinstance(capabilities, frozenset):
                raise _adapter_argument(
                    "declared adapter package capabilities are malformed",
                    "declared_capabilities",
                    "avui.widgets.ReplAdapterDiscoveryOptions",
                    context={"package": name},
                )
            capability_names.add(name)
            if any(
                not isinstance(value, str)
                or len(value) > 64
                or not _CAPABILITY.fullmatch(value)
                for value in capabilities
            ):
                raise _adapter_argument(
                    "declared adapter package capability is invalid",
                    "declared_capabilities",
                    "avui.widgets.ReplAdapterDiscoveryOptions",
                    context={"package": name},
                )


@dataclass(frozen=True, slots=True)
class ReplAdapterDiagnostic:
    code: str
    message: str
    path: str


@dataclass(frozen=True, slots=True)
class ReplAdapterDiscoveryReport:
    loaded_plugins: tuple[str, ...]
    loaded_adapters: tuple[str, ...]
    diagnostics: tuple[ReplAdapterDiagnostic, ...]
    discovered_manifests: int


@dataclass(frozen=True, slots=True)
class _ManifestAdapter:
    name: str
    kind: ReplAdapterKind
    schema: Mapping[str, Any]
    capabilities: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _PluginManifest:
    name: str
    version: str
    publisher: str
    framework: str
    module: Path
    capabilities: tuple[str, ...]
    sha256: str
    adapters: tuple[_ManifestAdapter, ...]


class _PluginRegistrar:
    def __init__(self, expected: Mapping[str, _ManifestAdapter]) -> None:
        self._expected = expected
        self._factories: dict[str, ReplAdapterFactory] = {}

    def register(self, name: str, factory: ReplAdapterFactory) -> None:
        if not isinstance(name, str) or name not in self._expected:
            raise _adapter_argument(
                f"plugin attempted undeclared adapter registration {name!r}",
                "name",
                "avui.widgets.agent_adapters._PluginRegistrar.register",
            )
        if not callable(factory):
            raise _adapter_argument(
                f"plugin adapter factory for {name!r} is not callable",
                "factory",
                "avui.widgets.agent_adapters._PluginRegistrar.register",
                context={"adapter": name},
            )
        if name in self._factories:
            raise _adapter_argument(
                f"plugin registered adapter {name!r} twice",
                "name",
                "avui.widgets.agent_adapters._PluginRegistrar.register",
                context={"adapter": name},
            )
        self._factories[name] = factory

    @property
    def factories(self) -> Mapping[str, ReplAdapterFactory]:
        return MappingProxyType(self._factories)


class ReplAdapterPluginLoader:
    """Discover and load trusted Python adapter packages from explicit roots."""

    def __init__(self, registry: ReplAdapterRegistry) -> None:
        if not isinstance(registry, ReplAdapterRegistry):
            raise _adapter_argument(
                "adapter plugin loader requires a registry",
                "registry",
                "avui.widgets.ReplAdapterPluginLoader",
            )
        self._registry = registry

    def discover(
        self, options: ReplAdapterDiscoveryOptions
    ) -> ReplAdapterDiscoveryReport:
        if not isinstance(options, ReplAdapterDiscoveryOptions):
            raise _adapter_argument(
                "adapter discovery requires typed options",
                "options",
                "avui.widgets.ReplAdapterPluginLoader.discover",
            )
        diagnostics: list[ReplAdapterDiagnostic] = []
        roots = self._resolve_roots(options.roots, diagnostics)
        candidates = self._manifest_candidates(options, roots, diagnostics)
        loaded_plugins: list[str] = []
        loaded_adapters: list[str] = []
        for manifest_path, root in candidates:
            try:
                manifest = _read_manifest(manifest_path, root)
                _authorize_manifest(manifest, options)
                registrations = _load_python_plugin(
                    manifest_path,
                    manifest,
                    options.framework_version,
                )
                conflict = self._registry._can_add_all(registrations)
                if conflict:
                    raise _adapter_argument(
                        conflict,
                        "options",
                        "avui.widgets.ReplAdapterPluginLoader.discover",
                        context={"manifest": str(manifest_path)},
                    )
                for registration in registrations:
                    result = self._registry.add(registration)
                    if not result.ok:
                        raise PluginError(
                            result.diagnostic,
                            code="capability.plugin_registration_failed",
                            context={
                                "plugin": manifest.name,
                                "adapter": registration.descriptor.name,
                                "manifest": str(manifest_path),
                            },
                            remediation="Correct the adapter registration conflict and reload the plugin.",
                        )
                loaded_plugins.append(manifest.name)
                loaded_adapters.extend(
                    registration.descriptor.name for registration in registrations
                )
            except Exception as error:
                diagnostics.append(
                    ReplAdapterDiagnostic(
                        "agent-adapter.load",
                        _bounded_diagnostic(error),
                        str(manifest_path),
                    )
                )
        return ReplAdapterDiscoveryReport(
            tuple(loaded_plugins),
            tuple(loaded_adapters),
            tuple(diagnostics),
            len(candidates),
        )

    @staticmethod
    def _resolve_roots(
        spellings: Sequence[Path], diagnostics: list[ReplAdapterDiagnostic]
    ) -> tuple[Path, ...]:
        roots: list[Path] = []
        for spelling in spellings:
            try:
                root = spelling.resolve(strict=True)
                if not root.is_dir():
                    raise _adapter_argument(
                        "configured plugin root is not a directory",
                        "roots",
                        "avui.widgets.ReplAdapterPluginLoader.discover",
                        context={"path": str(spelling)},
                    )
                _require_safe_directory(root)
                if root not in roots:
                    roots.append(root)
            except Exception as error:
                diagnostics.append(
                    ReplAdapterDiagnostic(
                        "agent-adapter.root",
                        _bounded_diagnostic(error),
                        str(spelling),
                    )
                )
        return tuple(roots)

    @staticmethod
    def _manifest_candidates(
        options: ReplAdapterDiscoveryOptions,
        roots: Sequence[Path],
        diagnostics: list[ReplAdapterDiagnostic],
    ) -> tuple[tuple[Path, Path], ...]:
        explicit = {path.resolve(strict=False) for path in options.explicit_manifests}
        candidates: dict[Path, Path] = {}
        if not options.hardened:
            for root in roots:
                try:
                    for path in root.rglob(f"*{REPL_ADAPTER_PLUGIN_SUFFIX}"):
                        resolved = path.resolve(strict=False)
                        if _within(resolved, root):
                            candidates[resolved] = root
                        if len(candidates) >= options.max_manifests:
                            break
                except OSError as error:
                    diagnostics.append(
                        ReplAdapterDiagnostic(
                            "agent-adapter.scan",
                            _bounded_diagnostic(error),
                            str(root),
                        )
                    )
                if len(candidates) >= options.max_manifests:
                    break
        for path in sorted(explicit):
            selected_root = next(
                (value for value in roots if _within(path, value)), None
            )
            if selected_root is None:
                diagnostics.append(
                    ReplAdapterDiagnostic(
                        "agent-adapter.root",
                        "explicit manifest is outside every configured plugin root",
                        str(path),
                    )
                )
                continue
            if len(candidates) >= options.max_manifests and path not in candidates:
                diagnostics.append(
                    ReplAdapterDiagnostic(
                        "agent-adapter.limit",
                        f"manifest count exceeds {options.max_manifests}",
                        str(path),
                    )
                )
                continue
            candidates[path] = selected_root
        return tuple(sorted(candidates.items(), key=lambda item: str(item[0])))


def _parse_semver(
    value: str,
    *,
    source: str = "avui.widgets.agent_adapters._parse_semver",
    parameter: str = "value",
) -> tuple[int, int, int, tuple[str, ...]]:
    if not isinstance(value, str):
        raise _adapter_argument("semantic version must be text", parameter, source)
    match = _SEMVER.fullmatch(value)
    if match is None:
        raise _adapter_argument(
            f"invalid semantic version {value!r}", parameter, source
        )
    prerelease = tuple(match.group(4).split(".")) if match.group(4) else ()
    for identifier in prerelease:
        if identifier.isdigit() and len(identifier) > 1 and identifier.startswith("0"):
            raise _adapter_argument(
                f"invalid semantic version {value!r}", parameter, source
            )
    return int(match.group(1)), int(match.group(2)), int(match.group(3)), prerelease


def _compare_semver(
    left: str,
    right: str,
    *,
    source: str = "avui.widgets.agent_adapters._compare_semver",
    left_parameter: str = "left",
    right_parameter: str = "right",
) -> int:
    lhs = _parse_semver(left, source=source, parameter=left_parameter)
    rhs = _parse_semver(right, source=source, parameter=right_parameter)
    if lhs[:3] != rhs[:3]:
        return -1 if lhs[:3] < rhs[:3] else 1
    left_pre, right_pre = lhs[3], rhs[3]
    if not left_pre or not right_pre:
        if left_pre == right_pre:
            return 0
        return -1 if left_pre else 1
    for left_item, right_item in zip(left_pre, right_pre):
        if left_item == right_item:
            continue
        left_numeric = left_item.isdigit()
        right_numeric = right_item.isdigit()
        if left_numeric and right_numeric:
            return -1 if int(left_item) < int(right_item) else 1
        if left_numeric != right_numeric:
            return -1 if left_numeric else 1
        return -1 if left_item < right_item else 1
    if len(left_pre) == len(right_pre):
        return 0
    return -1 if len(left_pre) < len(right_pre) else 1


def _range_parts(
    value: str,
    *,
    source: str = "avui.widgets.agent_adapters._range_parts",
    parameter: str = "value",
) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, str):
        raise _adapter_argument(
            "semantic version range must be text", parameter, source
        )
    selected = value.strip()
    if not selected:
        raise _adapter_argument(
            "semantic version range must not be empty", parameter, source
        )
    if selected in {"*", "x", "X"}:
        return ()
    if selected.startswith("^") or selected.startswith("~"):
        operator = selected[0]
        version = selected[1:]
        major, minor, patch, _ = _parse_semver(
            version, source=source, parameter=parameter
        )
        if operator == "~":
            upper = f"{major}.{minor + 1}.0"
        elif major > 0:
            upper = f"{major + 1}.0.0"
        elif minor > 0:
            upper = f"0.{minor + 1}.0"
        else:
            upper = f"0.0.{patch + 1}"
        return ((">=", version), ("<", upper))
    values: list[tuple[str, str]] = []
    for token in selected.replace(",", " ").split():
        wildcard = re.fullmatch(r"(0|[1-9][0-9]*)\.(x|X|\*)", token)
        if wildcard is not None:
            major = int(wildcard.group(1))
            values.extend(((">=", f"{major}.0.0"), ("<", f"{major + 1}.0.0")))
            continue
        wildcard = re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(x|X|\*)", token)
        if wildcard is not None:
            major, minor = int(wildcard.group(1)), int(wildcard.group(2))
            values.extend(
                ((">=", f"{major}.{minor}.0"), ("<", f"{major}.{minor + 1}.0"))
            )
            continue
        match = _COMPARATOR.fullmatch(token)
        if match is None:
            raise _adapter_argument(
                f"invalid semantic version range {value!r}", parameter, source
            )
        version = match.group(2)
        _parse_semver(version, source=source, parameter=parameter)
        values.append((match.group(1) or "=", version))
    return tuple(values)


def _validate_version_range(
    value: str,
    *,
    source: str = "avui.widgets.agent_adapters._validate_version_range",
    parameter: str = "value",
) -> None:
    if not isinstance(value, str):
        raise _adapter_argument(
            "semantic version range must be text", parameter, source
        )
    alternatives = value.split("||")
    if any(not alternative.strip() for alternative in alternatives):
        raise _adapter_argument(
            f"invalid semantic version range {value!r}", parameter, source
        )
    for alternative in alternatives:
        _range_parts(alternative, source=source, parameter=parameter)


def _version_satisfies(
    version: str,
    selected_range: str,
    *,
    source: str = "avui.widgets.agent_adapters._version_satisfies",
    version_parameter: str = "version",
    range_parameter: str = "selected_range",
) -> bool:
    _parse_semver(version, source=source, parameter=version_parameter)
    _validate_version_range(selected_range, source=source, parameter=range_parameter)
    for alternative in selected_range.split("||"):
        accepted = True
        for operator, target in _range_parts(
            alternative, source=source, parameter=range_parameter
        ):
            compared = _compare_semver(
                version,
                target,
                source=source,
                left_parameter=version_parameter,
                right_parameter=range_parameter,
            )
            accepted = (
                accepted
                and {
                    "=": compared == 0,
                    "==": compared == 0,
                    ">": compared > 0,
                    ">=": compared >= 0,
                    "<": compared < 0,
                    "<=": compared <= 0,
                }[operator]
            )
        if accepted:
            return True
    return False


def _bounded_diagnostic(error: object) -> str:
    clean = " ".join(str(error).split()) or type(error).__name__
    return clean[:MAX_PLUGIN_TEXT]


def _within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _require_safe_directory(path: Path) -> None:
    status = path.stat()
    if not stat.S_ISDIR(status.st_mode):
        raise _adapter_argument(
            "plugin path is not a directory",
            "options.roots",
            _DISCOVERY_SOURCE,
            context={"path": str(path)},
        )
    if os.name != "nt":
        if status.st_uid != os.geteuid():
            raise PermissionError("plugin directory is not owned by the invoking user")
        if status.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise PermissionError("plugin directory is group- or world-writable")


def _require_safe_file(path: Path) -> None:
    status = path.stat()
    if not stat.S_ISREG(status.st_mode):
        raise _adapter_argument(
            "plugin artifact is not a regular file",
            "manifest",
            _DISCOVERY_SOURCE,
            context={"path": str(path)},
        )
    if os.name != "nt":
        if status.st_uid != os.geteuid():
            raise PermissionError("plugin artifact is not owned by the invoking user")
        if status.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise PermissionError("plugin artifact is group- or world-writable")


def _require_safe_directory_chain(root: Path, directory: Path) -> None:
    relative = directory.relative_to(root)
    current = root
    _require_safe_directory(current)
    for component in relative.parts:
        current /= component
        _require_safe_directory(current)


def _strict_json(document: str) -> Mapping[str, Any]:
    def pairs(values: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in values:
            if key in result:
                raise _adapter_argument(
                    f"duplicate manifest key {key!r}",
                    "manifest",
                    _DISCOVERY_SOURCE,
                    context={"key": key},
                )
            result[key] = value
        return result

    try:
        value = json.loads(document, object_pairs_hook=pairs)
    except json.JSONDecodeError as error:
        raise _adapter_argument(
            "plugin manifest is not valid JSON",
            "manifest",
            _DISCOVERY_SOURCE,
            context={"line": error.lineno, "column": error.colno},
        ) from error
    if not isinstance(value, dict):
        raise _adapter_argument(
            "plugin manifest root must be an object",
            "manifest",
            _DISCOVERY_SOURCE,
        )
    return value


def _exact_keys(
    value: Mapping[str, Any], required: frozenset[str], optional: frozenset[str]
) -> None:
    missing = required - value.keys()
    unknown = value.keys() - required - optional
    if missing:
        raise _adapter_argument(
            f"plugin manifest missing keys {sorted(missing)!r}",
            "manifest",
            _DISCOVERY_SOURCE,
            context={"missing": sorted(missing)},
        )
    if unknown:
        raise _adapter_argument(
            f"plugin manifest contains unknown keys {sorted(unknown)!r}",
            "manifest",
            _DISCOVERY_SOURCE,
            context={"unknown": sorted(unknown)},
        )


def _string(value: Mapping[str, Any], key: str) -> str:
    selected = value.get(key)
    if not isinstance(selected, str) or not 0 < len(selected) <= MAX_PLUGIN_TEXT:
        raise _adapter_argument(
            f"plugin manifest {key!r} must be bounded text",
            f"manifest.{key}",
            _DISCOVERY_SOURCE,
            context={"maximum_characters": MAX_PLUGIN_TEXT},
        )
    return selected


def _capabilities(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or len(value) > 64:
        raise _adapter_argument(
            "plugin capabilities must be a bounded array",
            "manifest.capabilities",
            _DISCOVERY_SOURCE,
            context={"maximum_items": 64},
        )
    selected = tuple(value)
    if any(
        not isinstance(item, str) or len(item) > 64 or not _CAPABILITY.fullmatch(item)
        for item in selected
    ):
        raise _adapter_argument(
            "plugin capabilities must contain unique capability IDs",
            "manifest.capabilities",
            _DISCOVERY_SOURCE,
        )
    if len(set(cast(tuple[str, ...], selected))) != len(selected):
        raise _adapter_argument(
            "plugin capabilities must contain unique capability IDs",
            "manifest.capabilities",
            _DISCOVERY_SOURCE,
        )
    return cast(tuple[str, ...], selected)


def _read_manifest(path: Path, root: Path) -> _PluginManifest:
    resolved = path.resolve(strict=True)
    if not _within(resolved, root):
        raise PermissionError("plugin manifest escapes its configured root")
    _require_safe_directory_chain(root, resolved.parent)
    _require_safe_file(resolved)
    payload = resolved.read_bytes()
    if len(payload) > MAX_PLUGIN_MANIFEST_BYTES:
        raise _adapter_argument(
            "plugin manifest exceeds the configured byte bound",
            "manifest",
            _DISCOVERY_SOURCE,
            context={"maximum_bytes": MAX_PLUGIN_MANIFEST_BYTES},
        )
    try:
        document = _strict_json(payload.decode("utf-8"))
    except UnicodeDecodeError as error:
        raise _adapter_argument(
            "plugin manifest is not UTF-8", "manifest", _DISCOVERY_SOURCE
        ) from error
    _exact_keys(
        document,
        frozenset(
            {
                "schema",
                "name",
                "version",
                "publisher",
                "framework",
                "module",
                "adapters",
            }
        ),
        frozenset({"capabilities", "sha256"}),
    )
    if _string(document, "schema") != REPL_ADAPTER_PLUGIN_SCHEMA:
        raise _adapter_argument(
            "plugin manifest schema is unsupported",
            "manifest.schema",
            _DISCOVERY_SOURCE,
        )
    name = _string(document, "name")
    publisher = _string(document, "publisher")
    if not _NAME.fullmatch(name) or not _NAME.fullmatch(publisher):
        parameter = (
            "manifest.name" if not _NAME.fullmatch(name) else "manifest.publisher"
        )
        raise _adapter_argument(
            "plugin name and publisher must be stable names",
            parameter,
            _DISCOVERY_SOURCE,
        )
    version = _string(document, "version")
    _parse_semver(version, source=_DISCOVERY_SOURCE, parameter="manifest.version")
    framework = _string(document, "framework")
    _validate_version_range(
        framework, source=_DISCOVERY_SOURCE, parameter="manifest.framework"
    )
    module_spelling = Path(_string(document, "module"))
    if module_spelling.is_absolute():
        raise _adapter_argument(
            "plugin module path must be relative to its manifest",
            "manifest.module",
            _DISCOVERY_SOURCE,
        )
    module = (resolved.parent / module_spelling).resolve(strict=True)
    if not _within(module, root) or not module.is_file() or module.suffix != ".py":
        raise PermissionError("plugin module must be a Python file inside its root")
    _require_safe_directory_chain(root, module.parent)
    _require_safe_file(module)
    sha256 = document.get("sha256", "")
    if not isinstance(sha256, str) or (sha256 and not _SHA256.fullmatch(sha256)):
        raise _adapter_argument(
            "plugin sha256 must be lowercase hexadecimal",
            "manifest.sha256",
            _DISCOVERY_SOURCE,
        )
    raw_adapters = document.get("adapters")
    if (
        not isinstance(raw_adapters, list)
        or not raw_adapters
        or len(raw_adapters) > MAX_PLUGIN_ADAPTERS
    ):
        raise _adapter_argument(
            "plugin adapters must be a non-empty bounded array",
            "manifest.adapters",
            _DISCOVERY_SOURCE,
            context={"maximum_items": MAX_PLUGIN_ADAPTERS},
        )
    adapters: list[_ManifestAdapter] = []
    names: set[str] = set()
    for index, raw_adapter in enumerate(raw_adapters):
        if not isinstance(raw_adapter, dict):
            raise _adapter_argument(
                f"plugin adapter {index} must be an object",
                "manifest.adapters",
                _DISCOVERY_SOURCE,
                context={"index": index},
            )
        _exact_keys(
            raw_adapter,
            frozenset({"name", "kind", "schema"}),
            frozenset({"capabilities"}),
        )
        adapter_name = _string(raw_adapter, "name")
        if not _NAME.fullmatch(adapter_name) or adapter_name in names:
            raise _adapter_argument(
                f"plugin adapter {index} has an invalid or duplicate name",
                "manifest.adapters.name",
                _DISCOVERY_SOURCE,
                context={"index": index},
            )
        names.add(adapter_name)
        try:
            kind = ReplAdapterKind(_string(raw_adapter, "kind"))
        except ValueError as error:
            raise _adapter_argument(
                f"plugin adapter {index} has an unknown kind",
                "manifest.adapters.kind",
                _DISCOVERY_SOURCE,
                context={"index": index},
            ) from error
        schema = raw_adapter.get("schema")
        if not isinstance(schema, dict):
            raise _adapter_argument(
                f"plugin adapter {index} schema must be an object",
                "manifest.adapters.schema",
                _DISCOVERY_SOURCE,
                context={"index": index},
            )
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as error:
            raise _adapter_argument(
                f"plugin adapter {index} schema is invalid: {error.message}",
                "manifest.adapters.schema",
                _DISCOVERY_SOURCE,
                context={"index": index},
            ) from error
        adapters.append(
            _ManifestAdapter(
                adapter_name,
                kind,
                MappingProxyType(dict(schema)),
                _capabilities(raw_adapter.get("capabilities")),
            )
        )
    return _PluginManifest(
        name,
        version,
        publisher,
        framework,
        module,
        _capabilities(document.get("capabilities")),
        sha256,
        tuple(adapters),
    )


def _authorize_manifest(
    manifest: _PluginManifest, options: ReplAdapterDiscoveryOptions
) -> None:
    identities = {
        manifest.name,
        manifest.publisher,
        f"{manifest.publisher}/{manifest.name}",
    }
    if identities.isdisjoint(options.allowlist):
        raise PermissionError(
            f"plugin {manifest.name!r} is not selected by the discovery allowlist"
        )
    if identities.isdisjoint(options.trusted_plugins):
        raise PermissionError(
            f"plugin {manifest.name!r} is in-process trusted code and lacks an explicit trust decision"
        )
    required = {"plugins.load", *manifest.capabilities}
    for adapter in manifest.adapters:
        required.update(adapter.capabilities)
    missing = sorted(required - options.granted_capabilities)
    if missing:
        raise PermissionError(
            f"plugin {manifest.name!r} lacks granted capabilities {missing!r}"
        )
    selected_versions = dict(options.selected_versions)
    selected_range = selected_versions.get(manifest.name)
    if selected_range is not None and not _version_satisfies(
        manifest.version,
        selected_range,
        source=_DISCOVERY_SOURCE,
        version_parameter="manifest.version",
        range_parameter="options.selected_versions",
    ):
        raise _adapter_argument(
            f"plugin {manifest.name!r} version {manifest.version!r} is outside "
            f"the selected range {selected_range!r}",
            "options.selected_versions",
            _DISCOVERY_SOURCE,
            context={"plugin": manifest.name, "version": manifest.version},
        )
    declared_capabilities = dict(options.declared_capabilities)
    declared = declared_capabilities.get(manifest.name, frozenset())
    adapter_requirements = required - {"plugins.load"}
    undeclared = sorted(adapter_requirements - declared)
    if undeclared:
        raise PermissionError(
            f"plugin {manifest.name!r} has undeclared capabilities {undeclared!r}"
        )
    if not _version_satisfies(
        options.framework_version,
        manifest.framework,
        source=_DISCOVERY_SOURCE,
        version_parameter="options.framework_version",
        range_parameter="manifest.framework",
    ):
        raise _adapter_argument(
            f"plugin {manifest.name!r} framework range {manifest.framework!r} "
            f"excludes running version {options.framework_version!r}",
            "manifest.framework",
            _DISCOVERY_SOURCE,
            context={"plugin": manifest.name},
        )
    if manifest.module.stat().st_size > MAX_PLUGIN_MODULE_BYTES:
        raise _adapter_argument(
            f"plugin {manifest.name!r} module exceeds the byte bound",
            "manifest.module",
            _DISCOVERY_SOURCE,
            context={
                "plugin": manifest.name,
                "maximum_bytes": MAX_PLUGIN_MODULE_BYTES,
            },
        )
    if manifest.sha256:
        digest = hashlib.sha256(manifest.module.read_bytes()).hexdigest()
        if digest != manifest.sha256:
            raise _adapter_argument(
                f"plugin {manifest.name!r} module does not match its declared SHA-256",
                "manifest.sha256",
                _DISCOVERY_SOURCE,
                context={"plugin": manifest.name},
            )


def _load_module(path: Path, package: str) -> ModuleType:
    digest = hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:16]
    name = f"_avui_repl_adapter_{digest}_{package.replace('.', '_')}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError("plugin module has no import loader")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_python_plugin(
    manifest_path: Path,
    manifest: _PluginManifest,
    framework_version: str,
) -> tuple[ReplAdapterRegistration, ...]:
    module = _load_module(manifest.module, manifest.name)
    entrypoint = getattr(module, "avui_repl_adapter_plugin", None)
    if not callable(entrypoint):
        raise _adapter_argument(
            "plugin module does not export avui_repl_adapter_plugin(api)",
            "manifest.module",
            _DISCOVERY_SOURCE,
            context={"plugin": manifest.name},
        )
    expected = {adapter.name: adapter for adapter in manifest.adapters}
    registrar = _PluginRegistrar(expected)
    entrypoint(registrar)
    missing = sorted(expected.keys() - registrar.factories.keys())
    if missing:
        raise _adapter_argument(
            f"plugin omitted declared adapters {missing!r}",
            "manifest.adapters",
            _DISCOVERY_SOURCE,
            context={"plugin": manifest.name, "missing": missing},
        )
    origin = ReplAdapterOrigin(
        manifest.name,
        manifest.publisher,
        str(manifest_path.resolve()),
        manifest.sha256,
    )
    registrations: list[ReplAdapterRegistration] = []
    for adapter in manifest.adapters:
        capabilities = tuple(
            dict.fromkeys((*manifest.capabilities, *adapter.capabilities))
        )
        registrations.append(
            ReplAdapterRegistration(
                ReplAdapterDescriptor(
                    adapter.name,
                    adapter.kind,
                    adapter.schema,
                    manifest.version,
                    capabilities,
                    origin,
                    manifest.framework,
                ),
                registrar.factories[adapter.name],
            )
        )
    if not _version_satisfies(
        framework_version,
        manifest.framework,
        source=_DISCOVERY_SOURCE,
        version_parameter="options.framework_version",
        range_parameter="manifest.framework",
    ):
        raise _adapter_argument(
            "plugin became incompatible during registration",
            "manifest.framework",
            _DISCOVERY_SOURCE,
            context={"plugin": manifest.name},
        )
    return tuple(registrations)


__all__ = [
    "DEFAULT_FRAMEWORK_VERSION",
    "MAX_ADAPTERS",
    "MAX_PLUGIN_ADAPTERS",
    "MAX_PLUGIN_MANIFESTS",
    "MAX_PLUGIN_MANIFEST_BYTES",
    "MAX_PLUGIN_MODULE_BYTES",
    "MAX_PLUGIN_ROOTS",
    "REPL_ADAPTER_PLUGIN_SCHEMA",
    "REPL_ADAPTER_PLUGIN_SUFFIX",
    "ReplAdapterDescriptor",
    "ReplAdapterDiagnostic",
    "ReplAdapterDiscoveryOptions",
    "ReplAdapterDiscoveryReport",
    "ReplAdapterFactory",
    "ReplAdapterKind",
    "ReplAdapterOrigin",
    "ReplAdapterPluginLoader",
    "ReplAdapterRegistration",
    "ReplAdapterRegistrationResult",
    "ReplAdapterRegistry",
]
