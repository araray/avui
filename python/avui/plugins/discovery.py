"""Controlled plugin discovery: configured roots, allowlists, exact modules.

Discovery is controlled, never ambient (AVUI-PLG-008): manifests load only
from configured roots filtered by an allowlist, ambient search paths are never
scanned, and world-writable plugin directories are rejected with a diagnostic.
Hardened mode (AVUI-PLG-009) disables root scanning entirely, leaving only
explicitly enumerated manifests. This module is deliberately metadata-only:
it never imports a plugin module and never executes a factory, so catalog
snapshots over discovery output are inert (no hidden ambient execution).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from typing import Any

from avui.errors import ArgumentError, PluginError

from .entries import RegistryEntry, validate_entry_document
from .semver import framework_version_satisfies

PLUGIN_MANIFEST_SCHEMA = "avui.plugin-manifest/v1"
PLUGIN_MANIFEST_SUFFIX = ".avui-plugin.json"
PLUGIN_ENTRYPOINT = "avui_plugin"
PLUGIN_LOAD_CAPABILITY = "plugins.load"
DEFAULT_FRAMEWORK_VERSION = "0.0.0"

MAX_DISCOVERY_ROOTS = 32
MAX_MANIFESTS = 128
MAX_MANIFEST_BYTES = 256 * 1024
MAX_MODULE_BYTES = 64 * 1024 * 1024
MAX_PLUGIN_ENTRIES = 64
MAX_DIAGNOSTICS = 256
MAX_TEXT = 512

_CAPABILITY = re.compile(r"^[a-z][a-z0-9-]*(?:\.[a-z][a-z0-9-]*){0,7}$")
_SEMVER = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)
_SHA256 = re.compile(r"^[0-9a-f]{64}$")

_SOURCE = "avui.plugins.discovery"


@dataclass(frozen=True, slots=True)
class PluginDiagnostic:
    """Bounded, user-safe discovery diagnostic (no raw exception text)."""

    code: str
    message: str
    path: str


def _bounded_message(error: object) -> str:
    text = " ".join(str(error).split()) or type(error).__name__
    return text[:MAX_TEXT]


def _diagnostic(
    code: str, message: str, path: str, diagnostics: list[PluginDiagnostic]
) -> None:
    if len(diagnostics) < MAX_DIAGNOSTICS:
        diagnostics.append(
            PluginDiagnostic(code, _bounded_message(message) or code, path[:1024])
        )


def _windows_everyone_writable(path: Path) -> bool:
    """True when the directory DACL grants Everyone write (the Windows
    form of the POSIX world-writable bit)."""
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    equal_sid = ctypes.WINFUNCTYPE(
        wintypes.BOOL, ctypes.c_void_p, ctypes.c_void_p
    )(("EqualSid", advapi32))
    everyone = ctypes.c_void_p()
    if not advapi32.ConvertStringSidToSidW("S-1-1-0", ctypes.byref(everyone)):
        return False
    try:
        dacl = ctypes.c_void_p()
        descriptor = ctypes.c_void_p()
        result = advapi32.GetNamedSecurityInfoW(
            ctypes.c_wchar_p(str(path)),
            1,  # SE_FILE_OBJECT
            4,  # DACL_SECURITY_INFORMATION
            None,
            None,
            ctypes.byref(dacl),
            None,
            ctypes.byref(descriptor),
        )
        if result != 0 or not dacl.value:
            return False

        class _AceHeader(ctypes.Structure):
            _fields_ = [
                ("AceType", wintypes.BYTE),
                ("AceFlags", wintypes.BYTE),
                ("AceSize", wintypes.WORD),
            ]

        class _AllowedAce(ctypes.Structure):
            _fields_ = [
                ("header", _AceHeader),
                ("Mask", wintypes.DWORD),
                ("SidStart", wintypes.DWORD),
            ]

        class _AclSize(ctypes.Structure):
            _fields_ = [
                ("AceCount", wintypes.DWORD),
                ("AclBytesInUse", wintypes.DWORD),
                ("AclBytesFree", wintypes.DWORD),
            ]

        size = _AclSize()
        if not advapi32.GetAclInformation(
            ctypes.c_void_p(dacl.value),
            ctypes.byref(size),
            ctypes.sizeof(_AclSize),
            2,  # AclSizeInformation
        ):
            return False
        write_mask = 0x40000000 | 0x10000000 | 0x2 | 0x4 | 0x20 | 0x40
        write_mask |= 0x40000 | 0x80000  # WRITE_DAC | WRITE_OWNER
        for index in range(size.AceCount):
            ace = ctypes.c_void_p()
            if not advapi32.GetAce(
                ctypes.c_void_p(dacl.value), index, ctypes.byref(ace)
            ):
                continue
            allowed = ctypes.cast(ace, ctypes.POINTER(_AllowedAce)).contents
            if allowed.header.AceFlags & 0x8:  # INHERIT_ONLY_ACE
                continue
            grantee = ctypes.addressof(allowed) + _AllowedAce.SidStart.offset
            if equal_sid(
                ctypes.c_void_p(grantee), ctypes.c_void_p(everyone.value)
            ) and (allowed.Mask & write_mask):
                return True
        return False
    finally:
        if everyone.value:
            kernel32.LocalFree(ctypes.c_void_p(everyone.value))


def _require_safe_directory(path: Path) -> None:
    status = path.stat()
    if not stat.S_ISDIR(status.st_mode):
        raise PluginError(
            "configured plugin root is not a directory",
            code="capability.plugin_discovery_failed",
            context={"path": str(path)},
        )
    if os.name != "nt":
        if status.st_uid != os.geteuid():
            raise PermissionError(
                "plugin directory is not owned by the invoking user"
            )
        if status.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise PermissionError("plugin directory is group- or world-writable")
    elif _windows_everyone_writable(path):
        raise PermissionError("plugin directory is group- or world-writable")


def _require_safe_file(path: Path) -> None:
    status = path.stat()
    if not stat.S_ISREG(status.st_mode):
        raise PluginError(
            "plugin artifact is not a regular file",
            code="capability.plugin_discovery_failed",
            context={"path": str(path)},
        )
    if os.name != "nt":
        if status.st_uid != os.geteuid():
            raise PermissionError(
                "plugin artifact is not owned by the invoking user"
            )
        if status.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise PermissionError("plugin artifact is group- or world-writable")
    elif _windows_everyone_writable(path):
        raise PermissionError("plugin artifact is group- or world-writable")


def _require_safe_directory_chain(root: Path, directory: Path) -> None:
    current = root
    _require_safe_directory(current)
    for component in directory.relative_to(root).parts:
        current /= component
        _require_safe_directory(current)


def _within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


@dataclass(frozen=True, slots=True)
class PluginDiscoveryOptions:
    """Frozen discovery policy; there is no ambient-scan option by design."""

    roots: tuple[Path, ...]
    allowlist: frozenset[str]
    trusted_plugins: frozenset[str]
    granted_capabilities: frozenset[str] = frozenset({PLUGIN_LOAD_CAPABILITY})
    hardened: bool = False
    explicit_manifests: tuple[Path, ...] = ()
    framework_version: str = DEFAULT_FRAMEWORK_VERSION
    max_manifests: int = MAX_MANIFESTS
    required_plugins: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if not isinstance(self.roots, tuple) or any(
            not isinstance(path, Path) for path in self.roots
        ):
            raise ArgumentError(
                "discovery roots must be a tuple of paths",
                parameter="roots",
                source=_SOURCE,
            )
        if len(self.roots) > MAX_DISCOVERY_ROOTS:
            raise ArgumentError(
                f"discovery permits at most {MAX_DISCOVERY_ROOTS} roots",
                parameter="roots",
                source=_SOURCE,
                context={"maximum_items": MAX_DISCOVERY_ROOTS},
            )
        for name in ("allowlist", "trusted_plugins", "granted_capabilities"):
            value = getattr(self, name)
            if not isinstance(value, frozenset) or any(
                not isinstance(item, str) for item in value
            ):
                raise ArgumentError(
                    f"discovery {name} must be a frozenset of strings",
                    parameter=name,
                    source=_SOURCE,
                )
        if type(self.hardened) is not bool:
            raise ArgumentError(
                "discovery hardened mode must be boolean",
                parameter="hardened",
                source=_SOURCE,
            )
        if not isinstance(self.explicit_manifests, tuple) or any(
            not isinstance(path, Path) for path in self.explicit_manifests
        ):
            raise ArgumentError(
                "explicit manifests must be a tuple of paths",
                parameter="explicit_manifests",
                source=_SOURCE,
            )
        if (
            not isinstance(self.framework_version, str)
            or _SEMVER.fullmatch(self.framework_version) is None
        ):
            raise ArgumentError(
                "discovery framework version must be a semantic version",
                parameter="framework_version",
                source=_SOURCE,
            )
        if type(self.max_manifests) is not int or not 1 <= self.max_manifests <= MAX_MANIFESTS:
            raise ArgumentError(
                f"discovery manifest limit must be within 1..{MAX_MANIFESTS}",
                parameter="max_manifests",
                source=_SOURCE,
            )
        if not isinstance(self.required_plugins, frozenset) or any(
            not isinstance(item, str) for item in self.required_plugins
        ):
            raise ArgumentError(
                "discovery required plugins must be a frozenset of strings",
                parameter="required_plugins",
                source=_SOURCE,
            )


@dataclass(frozen=True, slots=True)
class ManifestEntrySpec:
    """One manifest-declared registry entry (metadata only; no factory)."""

    name: str
    kind: str
    config_schema: str
    summary: str
    factory_status: str
    api_stability: str
    trust_isolation: str
    capabilities: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DiscoveredPlugin:
    """One authorized plugin manifest; loading it remains an explicit step."""

    name: str
    version: str
    publisher: str
    framework: str
    manifest_path: str
    module_path: str
    sha256: str
    capabilities: tuple[str, ...]
    entries: tuple[ManifestEntrySpec, ...]

    def build_entries(self) -> tuple[RegistryEntry, ...]:
        """Project the declared entries to validated Table 14.9 entries.

        The projection goes through the one frozen entry validator, so a
        manifest cannot express an entry the corpus contract would reject.
        """

        projected: list[RegistryEntry] = []
        manifest_path = self.manifest_path
        for spec in self.entries:
            document: dict[str, Any] = {
                "schema": "avui.registry-entry/v1",
                "kind": spec.kind,
                "name": spec.name,
                "version": self.version,
                "framework": self.framework,
                "capabilities": list(spec.capabilities),
                "origin": {
                    "package": self.name,
                    "publisher": self.publisher,
                    "path": manifest_path,
                },
                "configSchema": spec.config_schema,
                "factoryStatus": spec.factory_status,
                "apiStability": spec.api_stability,
                "trustIsolation": spec.trust_isolation,
                "priority": 0,
                "summary": spec.summary,
                "status": "active",
            }
            projected.append(
                validate_entry_document(document, source=manifest_path)
            )
        return tuple(projected)

    def inspection(self) -> dict[str, Any]:
        """Deterministic origin inspection projection for this manifest."""

        return {
            "name": self.name,
            "version": self.version,
            "publisher": self.publisher,
            "framework": self.framework,
            "manifest": self.manifest_path,
            "module": self.module_path,
            "capabilities": list(self.capabilities),
            "entries": [spec.name for spec in self.entries],
        }


@dataclass(frozen=True, slots=True)
class DiscoveryReport:
    """Metadata-only discovery outcome; nothing was imported or executed."""

    discovered: tuple[DiscoveredPlugin, ...]
    diagnostics: tuple[PluginDiagnostic, ...]
    scanned_manifests: int

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(plugin.name for plugin in self.discovered)


def _strict_json(document: str) -> Mapping[str, Any]:
    def pairs(values: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in values:
            if key in result:
                raise PluginError(
                    f"duplicate manifest key {key!r}",
                    code="capability.plugin_discovery_failed",
                    context={"key": key},
                )
            result[key] = value
        return result

    try:
        value = json.loads(document, object_pairs_hook=pairs)
    except json.JSONDecodeError as error:
        raise PluginError(
            "plugin manifest is not valid JSON",
            code="capability.plugin_discovery_failed",
            context={"line": error.lineno, "column": error.colno},
        ) from error
    if not isinstance(value, dict):
        raise PluginError(
            "plugin manifest root must be an object",
            code="capability.plugin_discovery_failed",
        )
    return value


def _text(document: Mapping[str, Any], key: str) -> str:
    value = document.get(key)
    if not isinstance(value, str) or not 0 < len(value) <= MAX_TEXT:
        raise PluginError(
            f"plugin manifest {key!r} must be bounded text",
            code="capability.plugin_discovery_failed",
            context={"member": key, "maximum_characters": MAX_TEXT},
        )
    return value


def _capabilities(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or len(value) > MAX_PLUGIN_ENTRIES:
        raise PluginError(
            "plugin capabilities must be a bounded array",
            code="capability.plugin_discovery_failed",
        )
    selected: list[str] = []
    for item in value:
        if not isinstance(item, str) or _CAPABILITY.fullmatch(item) is None:
            raise PluginError(
                "plugin capabilities must be lowercase dotted identifiers",
                code="capability.plugin_discovery_failed",
            )
        if item in selected:
            raise PluginError(
                "plugin capabilities must be unique",
                code="capability.plugin_discovery_failed",
            )
        selected.append(item)
    return tuple(selected)


def read_manifest(path: Path, root: Path) -> DiscoveredPlugin:
    """Read and structurally validate one plugin manifest (no import)."""

    resolved = path.resolve(strict=True)
    if not _within(resolved, root):
        raise PermissionError("plugin manifest escapes its configured root")
    _require_safe_directory_chain(root, resolved.parent)
    _require_safe_file(resolved)
    payload = resolved.read_bytes()
    if len(payload) > MAX_MANIFEST_BYTES:
        raise PluginError(
            "plugin manifest exceeds the byte bound",
            code="capability.plugin_discovery_failed",
            context={"maximum_bytes": MAX_MANIFEST_BYTES},
        )
    try:
        document = _strict_json(payload.decode("utf-8"))
    except UnicodeDecodeError as error:
        raise PluginError(
            "plugin manifest is not UTF-8",
            code="capability.plugin_discovery_failed",
        ) from error
    required = {"schema", "name", "version", "publisher", "framework", "module", "entries"}
    unknown = set(document) - required - {"capabilities", "sha256"}
    if unknown:
        raise PluginError(
            "plugin manifest contains unknown members",
            code="capability.plugin_discovery_failed",
            context={"unknown": sorted(unknown)},
        )
    missing = sorted(required - set(document))
    if missing:
        raise PluginError(
            "plugin manifest is missing required members",
            code="capability.plugin_discovery_failed",
            context={"missing": missing},
        )
    if _text(document, "schema") != PLUGIN_MANIFEST_SCHEMA:
        raise PluginError(
            "plugin manifest schema is unsupported",
            code="capability.plugin_discovery_failed",
            context={"expected": PLUGIN_MANIFEST_SCHEMA},
        )
    name = _text(document, "name")
    publisher = _text(document, "publisher")
    if not name or not publisher or len(name) > 256 or len(publisher) > 256:
        raise PluginError(
            "plugin name and publisher must be bounded stable names",
            code="capability.plugin_discovery_failed",
        )
    version = _text(document, "version")
    if _SEMVER.fullmatch(version) is None:
        raise PluginError(
            "plugin version must be a semantic version",
            code="capability.plugin_discovery_failed",
        )
    framework = _text(document, "framework")
    from .semver import validate_framework_range

    validate_framework_range(framework, parameter="manifest.framework")
    module_spelling = Path(_text(document, "module"))
    if module_spelling.is_absolute():
        raise PluginError(
            "plugin module path must be relative to its manifest",
            code="capability.plugin_discovery_failed",
        )
    module = (resolved.parent / module_spelling).resolve(strict=True)
    if not _within(module, root) or not module.is_file() or module.suffix != ".py":
        raise PermissionError("plugin module must be a Python file inside its root")
    _require_safe_directory_chain(root, module.parent)
    _require_safe_file(module)
    if module.stat().st_size > MAX_MODULE_BYTES:
        raise PluginError(
            "plugin module exceeds the byte bound",
            code="capability.plugin_discovery_failed",
            context={"maximum_bytes": MAX_MODULE_BYTES},
        )
    sha256 = document.get("sha256", "")
    if not isinstance(sha256, str) or (sha256 and _SHA256.fullmatch(sha256) is None):
        raise PluginError(
            "plugin sha256 must be lowercase hexadecimal",
            code="capability.plugin_discovery_failed",
        )
    raw_entries = document.get("entries")
    if not isinstance(raw_entries, list) or not raw_entries:
        raise PluginError(
            "plugin entries must be a non-empty bounded array",
            code="capability.plugin_discovery_failed",
            context={"maximum_items": MAX_PLUGIN_ENTRIES},
        )
    if len(raw_entries) > MAX_PLUGIN_ENTRIES:
        raise PluginError(
            "plugin entries exceed the bounded maximum",
            code="capability.plugin_discovery_failed",
            context={"maximum_items": MAX_PLUGIN_ENTRIES},
        )
    specs: list[ManifestEntrySpec] = []
    names: set[str] = set()
    manifest_capabilities = _capabilities(document.get("capabilities"))
    for index, raw_entry in enumerate(raw_entries):
        if not isinstance(raw_entry, dict):
            raise PluginError(
                f"plugin entry {index} must be an object",
                code="capability.plugin_discovery_failed",
                context={"index": index},
            )
        unknown_entry = set(raw_entry) - {
            "name",
            "kind",
            "configSchema",
            "summary",
            "factoryStatus",
            "apiStability",
            "trustIsolation",
            "capabilities",
        }
        if unknown_entry:
            raise PluginError(
                "plugin entry contains unknown members",
                code="capability.plugin_discovery_failed",
                context={"unknown": sorted(unknown_entry)},
            )
        entry_name = _text(raw_entry, "name")
        entry_kind = _text(raw_entry, "kind")
        if entry_name in names:
            raise PluginError(
                "plugin entries must declare unique names",
                code="capability.plugin_discovery_failed",
                context={"name": entry_name},
            )
        names.add(entry_name)
        entry_capabilities = (
            _capabilities(raw_entry.get("capabilities")) or manifest_capabilities
        )
        specs.append(
            ManifestEntrySpec(
                name=entry_name,
                kind=entry_kind,
                config_schema=_text(raw_entry, "configSchema")
                if "configSchema" in raw_entry
                else "avui:empty",
                summary=_text(raw_entry, "summary"),
                factory_status=_text(raw_entry, "factoryStatus")
                if "factoryStatus" in raw_entry
                else "in-process",
                api_stability=_text(raw_entry, "apiStability")
                if "apiStability" in raw_entry
                else "provisional",
                trust_isolation=_text(raw_entry, "trustIsolation")
                if "trustIsolation" in raw_entry
                else "in-process-trusted",
                capabilities=entry_capabilities,
            )
        )
    return DiscoveredPlugin(
        name=name,
        version=version,
        publisher=publisher,
        framework=framework,
        manifest_path=str(resolved),
        module_path=str(module),
        sha256=sha256,
        capabilities=manifest_capabilities,
        entries=tuple(specs),
    )


def authorize_manifest(
    plugin: DiscoveredPlugin, options: PluginDiscoveryOptions
) -> None:
    """Apply allowlist, trust, capability, and compatibility gates."""

    identities = {
        plugin.name,
        plugin.publisher,
        f"{plugin.publisher}/{plugin.name}",
    }
    if identities.isdisjoint(options.allowlist):
        raise PermissionError(
            f"plugin {plugin.name!r} is not selected by the discovery allowlist"
        )
    if identities.isdisjoint(options.trusted_plugins):
        raise PermissionError(
            f"plugin {plugin.name!r} is in-process trusted code and lacks an "
            "explicit trust decision"
        )
    required = {PLUGIN_LOAD_CAPABILITY, *plugin.capabilities}
    for spec in plugin.entries:
        required.update(spec.capabilities)
    missing = sorted(required - options.granted_capabilities)
    if missing:
        raise PermissionError(
            f"plugin {plugin.name!r} lacks granted capabilities {missing!r}"
        )
    if not framework_version_satisfies(options.framework_version, plugin.framework):
        raise PluginError(
            f"plugin {plugin.name!r} framework range {plugin.framework!r} "
            f"excludes running version {options.framework_version!r}",
            code="capability.plugin_discovery_failed",
            context={"framework_range": plugin.framework},
        )
    if plugin.sha256:
        digest = hashlib.sha256(Path(plugin.module_path).read_bytes()).hexdigest()
        if digest != plugin.sha256:
            raise PluginError(
                f"plugin {plugin.name!r} module does not match its declared "
                "SHA-256",
                code="capability.plugin_discovery_failed",
                context={"plugin": plugin.name},
            )


def discover(options: PluginDiscoveryOptions) -> DiscoveryReport:
    """Scan configured roots for authorized plugin manifests (metadata only)."""

    if not isinstance(options, PluginDiscoveryOptions):
        raise ArgumentError(
            "discovery requires PluginDiscoveryOptions",
            parameter="options",
            source=_SOURCE,
        )
    diagnostics: list[PluginDiagnostic] = []
    roots: list[Path] = []
    for spelling in options.roots:
        try:
            root = spelling.resolve(strict=True)
            if not root.is_dir():
                raise PluginError(
                    "configured plugin root is not a directory",
                    code="capability.plugin_discovery_failed",
                    context={"path": str(spelling)},
                )
            _require_safe_directory(root)
            if root not in roots:
                roots.append(root)
        except Exception as error:
            _diagnostic(
                "discovery.root", _bounded_message(error), str(spelling), diagnostics
            )
    candidates: dict[Path, Path] = {}
    if not options.hardened:
        for root in roots:
            try:
                for path in sorted(root.rglob(f"*{PLUGIN_MANIFEST_SUFFIX}")):
                    resolved = path.resolve(strict=False)
                    if _within(resolved, root):
                        candidates[resolved] = root
                    if len(candidates) >= options.max_manifests:
                        break
            except OSError as error:
                _diagnostic(
                    "discovery.scan", _bounded_message(error), str(root), diagnostics
                )
            if len(candidates) >= options.max_manifests:
                break
    for explicit in sorted(options.explicit_manifests):
        selected_root = next(
            (root for root in roots if _within(explicit.resolve(strict=False), root)),
            None,
        )
        if selected_root is None:
            _diagnostic(
                "discovery.root",
                "explicit manifest is outside every configured plugin root",
                str(explicit),
                diagnostics,
            )
            continue
        resolved = explicit.resolve(strict=False)
        if resolved not in candidates and len(candidates) >= options.max_manifests:
            _diagnostic(
                "discovery.limit",
                f"manifest count exceeds {options.max_manifests}",
                str(explicit),
                diagnostics,
            )
            continue
        candidates[resolved] = selected_root
    discovered: list[DiscoveredPlugin] = []
    for manifest_path, root in sorted(candidates.items(), key=lambda item: str(item[0])):
        try:
            plugin = read_manifest(manifest_path, root)
            authorize_manifest(plugin, options)
            discovered.append(plugin)
        except Exception as error:
            _diagnostic(
                "discovery.manifest",
                _bounded_message(error),
                str(manifest_path),
                diagnostics,
            )
    return DiscoveryReport(
        tuple(discovered),
        tuple(diagnostics),
        len(candidates),
    )


__all__ = [
    "DEFAULT_FRAMEWORK_VERSION",
    "MAX_MANIFESTS",
    "PLUGIN_ENTRYPOINT",
    "PLUGIN_LOAD_CAPABILITY",
    "PLUGIN_MANIFEST_SCHEMA",
    "PLUGIN_MANIFEST_SUFFIX",
    "DiscoveredPlugin",
    "DiscoveryReport",
    "ManifestEntrySpec",
    "PluginDiagnostic",
    "PluginDiscoveryOptions",
    "authorize_manifest",
    "discover",
    "read_manifest",
]
