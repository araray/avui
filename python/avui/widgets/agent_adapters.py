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

from avui.errors import PluginError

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
                raise ValueError(f"adapter origin {name} must be bounded text")
        if self.content_hash and not _SHA256.fullmatch(self.content_hash):
            raise ValueError("adapter origin hash must be lowercase SHA-256")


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
            raise ValueError("adapter descriptor requires a stable name")
        if not isinstance(self.kind, ReplAdapterKind):
            raise TypeError("adapter descriptor requires a typed kind")
        if not isinstance(self.schema, Mapping):
            raise TypeError("adapter descriptor schema must be a mapping")
        try:
            Draft202012Validator.check_schema(dict(self.schema))
        except SchemaError as error:
            raise ValueError(f"adapter descriptor schema is invalid: {error.message}") from error
        _parse_semver(self.version)
        if not isinstance(self.capabilities, tuple):
            raise TypeError("adapter capabilities must be a tuple")
        if len(self.capabilities) > 64 or len(set(self.capabilities)) != len(
            self.capabilities
        ):
            raise ValueError("adapter capabilities must be bounded and unique")
        if any(
            not isinstance(value, str)
            or len(value) > 64
            or not _CAPABILITY.fullmatch(value)
            for value in self.capabilities
        ):
            raise ValueError("adapter capability ID is invalid")
        if not isinstance(self.origin, ReplAdapterOrigin):
            raise TypeError("adapter descriptor requires typed origin metadata")
        if not isinstance(self.framework, str) or not 0 < len(self.framework) <= 128:
            raise ValueError("adapter framework range must be bounded text")
        _validate_version_range(self.framework)


ReplAdapterFactory = Callable[[Mapping[str, Any]], object]


@dataclass(frozen=True, slots=True)
class ReplAdapterRegistration:
    descriptor: ReplAdapterDescriptor
    factory: ReplAdapterFactory

    def __post_init__(self) -> None:
        if not isinstance(self.descriptor, ReplAdapterDescriptor):
            raise TypeError("adapter registration requires a descriptor")
        if not callable(self.factory):
            raise TypeError("adapter registration requires a factory")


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
            raise TypeError("adapter registry requires a typed registration")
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
            raise TypeError("adapter registry name must be text")
        return self._entries.pop(name, None) is not None

    def lookup(self, name: str) -> ReplAdapterRegistration | None:
        if not isinstance(name, str):
            raise TypeError("adapter registry name must be text")
        return self._entries.get(name)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._entries))

    def create(self, name: str, config: Mapping[str, Any]) -> object:
        registration = self.lookup(name)
        if registration is None:
            raise LookupError(f"agent-adapter.unknown: {name!r}")
        if not isinstance(config, Mapping):
            raise TypeError("adapter configuration must be a mapping")
        selected = dict(config)
        try:
            Draft202012Validator(dict(registration.descriptor.schema)).validate(
                selected
            )
        except ValidationError as error:
            path = "/".join(str(value) for value in error.absolute_path)
            suffix = f" at {path}" if path else ""
            raise ValueError(
                f"agent-adapter.config: {name!r}{suffix}: {error.message}"
            ) from error
        adapter = registration.factory(MappingProxyType(selected))
        if not callable(adapter):
            raise TypeError(
                f"agent-adapter.factory: {name!r} returned a non-callable adapter"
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
            raise LookupError(f"agent-adapter.unknown: {name!r}")
        if registration.descriptor.kind is not ReplAdapterKind.COMPLETION:
            raise ValueError(f"agent-adapter.kind: {name!r} is not completion")
        if not isinstance(completions, AgentCompletionRegistry):
            raise TypeError("completion installation requires a completion registry")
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
            raise TypeError("history import requires an AgentComposer")
        if not callable(diagnose):
            raise TypeError("history import requires a diagnostic sink")
        try:
            registration = self.lookup(name)
            if registration is None:
                raise LookupError(f"unknown registered adapter {name!r}")
            if registration.descriptor.kind is not ReplAdapterKind.HISTORY_IMPORT:
                raise ValueError(f"adapter {name!r} is not a history import")
            source = cast(Callable[[], object], self.create(name, config))
            entries = source()
            if isinstance(entries, (str, bytes)) or not isinstance(entries, Sequence):
                raise TypeError("history adapter must return a sequence of strings")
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
                registration for registration in registrations if registration.descriptor.name == conflict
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
            raise TypeError("adapter discovery roots must be a tuple of paths")
        if len(self.roots) > MAX_PLUGIN_ROOTS:
            raise ValueError(f"adapter discovery permits at most {MAX_PLUGIN_ROOTS} roots")
        if not all(
            isinstance(values, frozenset)
            and all(isinstance(value, str) for value in values)
            for values in (
                self.allowlist,
                self.trusted_plugins,
                self.granted_capabilities,
            )
        ):
            raise TypeError("adapter discovery allowlists and grants must be frozensets")
        if not isinstance(self.hardened, bool):
            raise TypeError("adapter hardened mode must be boolean")
        if not isinstance(self.explicit_manifests, tuple) or any(
            not isinstance(path, Path) for path in self.explicit_manifests
        ):
            raise TypeError("explicit adapter manifests must be a tuple of paths")
        _parse_semver(self.framework_version)
        if not 1 <= self.max_manifests <= MAX_PLUGIN_MANIFESTS:
            raise ValueError(
                f"adapter manifest limit must be within 1..{MAX_PLUGIN_MANIFESTS}"
            )
        selected_names: set[str] = set()
        for name, selected_range in self.selected_versions:
            if not isinstance(name, str) or not _NAME.fullmatch(name):
                raise ValueError("selected adapter package name is invalid")
            if name in selected_names:
                raise ValueError("selected adapter package version is duplicated")
            selected_names.add(name)
            _validate_version_range(selected_range)
        capability_names: set[str] = set()
        for name, capabilities in self.declared_capabilities:
            if not isinstance(name, str) or not _NAME.fullmatch(name):
                raise ValueError("declared adapter package name is invalid")
            if name in capability_names or not isinstance(capabilities, frozenset):
                raise ValueError("declared adapter package capabilities are malformed")
            capability_names.add(name)
            if any(
                not isinstance(value, str)
                or len(value) > 64
                or not _CAPABILITY.fullmatch(value)
                for value in capabilities
            ):
                raise ValueError("declared adapter package capability is invalid")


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
            raise ValueError(f"plugin attempted undeclared adapter registration {name!r}")
        if not callable(factory):
            raise TypeError(f"plugin adapter factory for {name!r} is not callable")
        if name in self._factories:
            raise ValueError(f"plugin registered adapter {name!r} twice")
        self._factories[name] = factory

    @property
    def factories(self) -> Mapping[str, ReplAdapterFactory]:
        return MappingProxyType(self._factories)


class ReplAdapterPluginLoader:
    """Discover and load trusted Python adapter packages from explicit roots."""

    def __init__(self, registry: ReplAdapterRegistry) -> None:
        if not isinstance(registry, ReplAdapterRegistry):
            raise TypeError("adapter plugin loader requires a registry")
        self._registry = registry

    def discover(
        self, options: ReplAdapterDiscoveryOptions
    ) -> ReplAdapterDiscoveryReport:
        if not isinstance(options, ReplAdapterDiscoveryOptions):
            raise TypeError("adapter discovery requires typed options")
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
                    raise ValueError(conflict)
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
                    raise ValueError("configured plugin root is not a directory")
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


def _parse_semver(value: str) -> tuple[int, int, int, tuple[str, ...]]:
    if not isinstance(value, str):
        raise TypeError("semantic version must be text")
    match = _SEMVER.fullmatch(value)
    if match is None:
        raise ValueError(f"invalid semantic version {value!r}")
    prerelease = tuple(match.group(4).split(".")) if match.group(4) else ()
    for identifier in prerelease:
        if identifier.isdigit() and len(identifier) > 1 and identifier.startswith("0"):
            raise ValueError(f"invalid semantic version {value!r}")
    return int(match.group(1)), int(match.group(2)), int(match.group(3)), prerelease


def _compare_semver(left: str, right: str) -> int:
    lhs = _parse_semver(left)
    rhs = _parse_semver(right)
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


def _range_parts(value: str) -> tuple[tuple[str, str], ...]:
    selected = value.strip()
    if not selected:
        raise ValueError("semantic version range must not be empty")
    if selected in {"*", "x", "X"}:
        return ()
    if selected.startswith("^") or selected.startswith("~"):
        operator = selected[0]
        version = selected[1:]
        major, minor, patch, _ = _parse_semver(version)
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
        wildcard = re.fullmatch(
            r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(x|X|\*)", token
        )
        if wildcard is not None:
            major, minor = int(wildcard.group(1)), int(wildcard.group(2))
            values.extend(
                ((">=", f"{major}.{minor}.0"), ("<", f"{major}.{minor + 1}.0"))
            )
            continue
        match = _COMPARATOR.fullmatch(token)
        if match is None:
            raise ValueError(f"invalid semantic version range {value!r}")
        version = match.group(2)
        _parse_semver(version)
        values.append((match.group(1) or "=", version))
    return tuple(values)


def _validate_version_range(value: str) -> None:
    alternatives = value.split("||")
    if any(not alternative.strip() for alternative in alternatives):
        raise ValueError(f"invalid semantic version range {value!r}")
    for alternative in alternatives:
        _range_parts(alternative)


def _version_satisfies(version: str, selected_range: str) -> bool:
    _parse_semver(version)
    _validate_version_range(selected_range)
    for alternative in selected_range.split("||"):
        accepted = True
        for operator, target in _range_parts(alternative):
            compared = _compare_semver(version, target)
            accepted = accepted and {
                "=": compared == 0,
                "==": compared == 0,
                ">": compared > 0,
                ">=": compared >= 0,
                "<": compared < 0,
                "<=": compared <= 0,
            }[operator]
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
        raise ValueError("plugin path is not a directory")
    if os.name != "nt":
        if status.st_uid != os.geteuid():
            raise PermissionError("plugin directory is not owned by the invoking user")
        if status.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise PermissionError("plugin directory is group- or world-writable")


def _require_safe_file(path: Path) -> None:
    status = path.stat()
    if not stat.S_ISREG(status.st_mode):
        raise ValueError("plugin artifact is not a regular file")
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
                raise ValueError(f"duplicate manifest key {key!r}")
            result[key] = value
        return result

    value = json.loads(document, object_pairs_hook=pairs)
    if not isinstance(value, dict):
        raise ValueError("plugin manifest root must be an object")
    return value


def _exact_keys(
    value: Mapping[str, Any], required: frozenset[str], optional: frozenset[str]
) -> None:
    missing = required - value.keys()
    unknown = value.keys() - required - optional
    if missing:
        raise ValueError(f"plugin manifest missing keys {sorted(missing)!r}")
    if unknown:
        raise ValueError(f"plugin manifest contains unknown keys {sorted(unknown)!r}")


def _string(value: Mapping[str, Any], key: str) -> str:
    selected = value.get(key)
    if not isinstance(selected, str) or not 0 < len(selected) <= MAX_PLUGIN_TEXT:
        raise ValueError(f"plugin manifest {key!r} must be bounded text")
    return selected


def _capabilities(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or len(value) > 64:
        raise ValueError("plugin capabilities must be a bounded array")
    selected = tuple(value)
    if len(set(cast(tuple[object, ...], selected))) != len(selected) or any(
        not isinstance(item, str)
        or len(item) > 64
        or not _CAPABILITY.fullmatch(item)
        for item in selected
    ):
        raise ValueError("plugin capabilities must contain unique capability IDs")
    return cast(tuple[str, ...], selected)


def _read_manifest(path: Path, root: Path) -> _PluginManifest:
    resolved = path.resolve(strict=True)
    if not _within(resolved, root):
        raise PermissionError("plugin manifest escapes its configured root")
    _require_safe_directory_chain(root, resolved.parent)
    _require_safe_file(resolved)
    payload = resolved.read_bytes()
    if len(payload) > MAX_PLUGIN_MANIFEST_BYTES:
        raise ValueError("plugin manifest exceeds the configured byte bound")
    try:
        document = _strict_json(payload.decode("utf-8"))
    except UnicodeDecodeError as error:
        raise ValueError("plugin manifest is not UTF-8") from error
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
        raise ValueError("plugin manifest schema is unsupported")
    name = _string(document, "name")
    publisher = _string(document, "publisher")
    if not _NAME.fullmatch(name) or not _NAME.fullmatch(publisher):
        raise ValueError("plugin name and publisher must be stable names")
    version = _string(document, "version")
    _parse_semver(version)
    framework = _string(document, "framework")
    _validate_version_range(framework)
    module_spelling = Path(_string(document, "module"))
    if module_spelling.is_absolute():
        raise ValueError("plugin module path must be relative to its manifest")
    module = (resolved.parent / module_spelling).resolve(strict=True)
    if not _within(module, root) or not module.is_file() or module.suffix != ".py":
        raise PermissionError("plugin module must be a Python file inside its root")
    _require_safe_directory_chain(root, module.parent)
    _require_safe_file(module)
    sha256 = document.get("sha256", "")
    if not isinstance(sha256, str) or (sha256 and not _SHA256.fullmatch(sha256)):
        raise ValueError("plugin sha256 must be lowercase hexadecimal")
    raw_adapters = document.get("adapters")
    if (
        not isinstance(raw_adapters, list)
        or not raw_adapters
        or len(raw_adapters) > MAX_PLUGIN_ADAPTERS
    ):
        raise ValueError("plugin adapters must be a non-empty bounded array")
    adapters: list[_ManifestAdapter] = []
    names: set[str] = set()
    for index, raw_adapter in enumerate(raw_adapters):
        if not isinstance(raw_adapter, dict):
            raise ValueError(f"plugin adapter {index} must be an object")
        _exact_keys(
            raw_adapter,
            frozenset({"name", "kind", "schema"}),
            frozenset({"capabilities"}),
        )
        adapter_name = _string(raw_adapter, "name")
        if not _NAME.fullmatch(adapter_name) or adapter_name in names:
            raise ValueError(f"plugin adapter {index} has an invalid or duplicate name")
        names.add(adapter_name)
        try:
            kind = ReplAdapterKind(_string(raw_adapter, "kind"))
        except ValueError as error:
            raise ValueError(f"plugin adapter {index} has an unknown kind") from error
        schema = raw_adapter.get("schema")
        if not isinstance(schema, dict):
            raise ValueError(f"plugin adapter {index} schema must be an object")
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as error:
            raise ValueError(
                f"plugin adapter {index} schema is invalid: {error.message}"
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
    identities = {manifest.name, manifest.publisher, f"{manifest.publisher}/{manifest.name}"}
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
        manifest.version, selected_range
    ):
        raise ValueError(
            f"plugin {manifest.name!r} version {manifest.version!r} is outside "
            f"the selected range {selected_range!r}"
        )
    declared_capabilities = dict(options.declared_capabilities)
    declared = declared_capabilities.get(manifest.name, frozenset())
    adapter_requirements = required - {"plugins.load"}
    undeclared = sorted(adapter_requirements - declared)
    if undeclared:
        raise PermissionError(
            f"plugin {manifest.name!r} has undeclared capabilities {undeclared!r}"
        )
    if not _version_satisfies(options.framework_version, manifest.framework):
        raise ValueError(
            f"plugin {manifest.name!r} framework range {manifest.framework!r} "
            f"excludes running version {options.framework_version!r}"
        )
    if manifest.module.stat().st_size > MAX_PLUGIN_MODULE_BYTES:
        raise ValueError(f"plugin {manifest.name!r} module exceeds the byte bound")
    if manifest.sha256:
        digest = hashlib.sha256(manifest.module.read_bytes()).hexdigest()
        if digest != manifest.sha256:
            raise ValueError(
                f"plugin {manifest.name!r} module does not match its declared SHA-256"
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
        raise ValueError("plugin module does not export avui_repl_adapter_plugin(api)")
    expected = {adapter.name: adapter for adapter in manifest.adapters}
    registrar = _PluginRegistrar(expected)
    entrypoint(registrar)
    missing = sorted(expected.keys() - registrar.factories.keys())
    if missing:
        raise ValueError(f"plugin omitted declared adapters {missing!r}")
    origin = ReplAdapterOrigin(
        manifest.name,
        manifest.publisher,
        str(manifest_path.resolve()),
        manifest.sha256,
    )
    registrations: list[ReplAdapterRegistration] = []
    for adapter in manifest.adapters:
        capabilities = tuple(dict.fromkeys((*manifest.capabilities, *adapter.capabilities)))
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
    if not _version_satisfies(framework_version, manifest.framework):
        raise ValueError("plugin became incompatible during registration")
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
