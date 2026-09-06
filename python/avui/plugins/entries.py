"""The Table 14.9 registry-entry core shared by all nine typed views.

One frozen entry contract (``avui.registry-entry/v1``; spec file 13,
section 14.3.1, Table 14.9; AVUI-PLG-001) is realized once here and projected
into the nine typed views of the unified registry. Factory references are
in-code callables carried on :class:`RegistryEntry` and are never serialized
(AVUI-PLG-003): the canonical document projection has no factory member and
the closed member set rejects any attempt to add one.

Validation implements the corpus rule classes of the shared wave-0 contract
(``tests/plugins/``): closed members, bounds, name grammar and kind
correspondence, closed kind/status/trust enums, SemVer and framework-range
grammar, capability grammar, config-schema ID grammar, origin supply-chain
shape, safe diagnostics text, deprecation records, and the
no-factory-serialization rule.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
import json
import re
from types import MappingProxyType
from typing import Any

from avui.errors import ArgumentError, PluginError

from .semver import SEMVER_PATTERN, validate_framework_range

ENTRY_SCHEMA = "avui.registry-entry/v1"
EMPTY_SCHEMA_ID = "avui:empty"

MAX_NAME_CHARACTERS = 512
MAX_FRAMEWORK_CHARACTERS = 256
MAX_CAPABILITY_ITEMS = 32
MAX_CAPABILITY_CHARACTERS = 128
MAX_SCHEMA_ID_CHARACTERS = 256
MAX_SUMMARY_CHARACTERS = 256
MAX_VERSION_CHARACTERS = 64
MAX_PRIORITY = 65535
MAX_PACKAGE_CHARACTERS = 256
MAX_PUBLISHER_CHARACTERS = 256
MAX_PATH_CHARACTERS = 1024
MAX_URI_CHARACTERS = 2048
MAX_DEPRECATION_CODE_CHARACTERS = 64
MAX_MIGRATION_NOTE_CHARACTERS = 256

KIND_NAME_PREFIX: Mapping[str, str] = MappingProxyType(
    {
        "widgets": "widget",
        "providers": "provider",
        "commands": "command",
        "transforms": "transform",
        "themes": "theme",
        "backends": "backend",
        "serializers": "serializer",
        "config-extensions": "config-extension",
        "dev-tools": "devtool",
    }
)
KINDS: tuple[str, ...] = tuple(KIND_NAME_PREFIX)

CAPABILITY_PATTERN = r"^[a-z][a-z0-9-]*(?:\.[a-z][a-z0-9-]*){0,7}$"
SCHEMA_ID_PATTERN = r"^avui(?:\.[a-z0-9-]+)+/v[1-9][0-9]*$"
SHA256_PATTERN = r"^sha256:[0-9a-f]{64}$"
PACKAGE_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,255}$"
SAFE_TEXT_PATTERN = r"^[^\u0000-\u001f\u007f]+$"
URI_PATTERN = r"^[a-z][a-z0-9+.-]*://[^\u0000-\u001f\u007f]+$"
DEPRECATION_CODE_PATTERN = r"^AVL-[A-Z0-9-]+$"

_NAME_SEGMENT = (
    r"(?:[a-z][a-z0-9]*(?:-[a-z0-9]+)*"
    r"|[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+)"
)
NAME_PATTERN = (
    "^(?:" + "|".join(sorted(set(KIND_NAME_PREFIX.values()))) + "):" + _NAME_SEGMENT + "$"
)
_NAME = re.compile(NAME_PATTERN)
_CAPABILITY = re.compile(CAPABILITY_PATTERN)
_SCHEMA_ID = re.compile(SCHEMA_ID_PATTERN)
_SHA256 = re.compile(SHA256_PATTERN)
_PACKAGE = re.compile(PACKAGE_PATTERN)
_SAFE_TEXT = re.compile(SAFE_TEXT_PATTERN)
_URI = re.compile(URI_PATTERN)
_DEPRECATION_CODE = re.compile(DEPRECATION_CODE_PATTERN)
_SEMVER = re.compile(SEMVER_PATTERN)

REQUIRED_MEMBERS: frozenset[str] = frozenset(
    {
        "schema",
        "kind",
        "name",
        "version",
        "framework",
        "capabilities",
        "origin",
        "configSchema",
        "factoryStatus",
        "apiStability",
        "trustIsolation",
        "priority",
        "summary",
        "status",
    }
)
OPTIONAL_MEMBERS: frozenset[str] = frozenset({"overrideAcknowledged", "deprecation"})
FORBIDDEN_FACTORY_MEMBERS: frozenset[str] = frozenset(
    {"factory", "factoryRef", "factoryModule", "factoryFunction"}
)

_SOURCE = "avui.plugins.entries"


class FactoryStatus(str, Enum):
    """Whether an entry carries a callable factory or is inert metadata."""

    IN_PROCESS = "in-process"
    INERT = "inert"


class ApiStability(str, Enum):
    """Public API classification per Table 14.17 (AVUI-PLG-022)."""

    STABLE = "stable"
    PROVISIONAL = "provisional"
    INTERNAL = "internal"


class TrustIsolation(str, Enum):
    """Execution-posture classification (AVUI-PLG-013/014, ADR-0006)."""

    IN_PROCESS_TRUSTED = "in-process-trusted"
    OUT_OF_PROCESS_ISOLATED = "out-of-process-isolated"


class EntryStatus(str, Enum):
    """Entry lifecycle status (AVUI-MAINT-002)."""

    ACTIVE = "active"
    DEPRECATED = "deprecated"
    WITHDRAWN = "withdrawn"


@dataclass(frozen=True, slots=True)
class EntryOrigin:
    """Supply-chain origin metadata (Table 14.9; AVUI-PLG-015)."""

    package: str
    publisher: str
    path: str | None = None
    uri: str | None = None
    hash: str = ""

    def to_document(self) -> dict[str, Any]:
        document: dict[str, Any] = {
            "package": self.package,
            "publisher": self.publisher,
        }
        if self.path is not None:
            document["path"] = self.path
        if self.uri is not None:
            document["uri"] = self.uri
        if self.hash:
            document["hash"] = self.hash
        return document


@dataclass(frozen=True, slots=True)
class DeprecationRecord:
    """Machine-readable targeted deprecation record (AVUI-MAINT-002)."""

    code: str
    migration_note: str
    removal_version: str

    def to_document(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "migrationNote": self.migration_note,
            "removalVersion": self.removal_version,
        }


@dataclass(frozen=True, slots=True)
class RegistryEntry:
    """One typed-registry entry; the generic core of all nine views."""

    kind: str
    name: str
    version: str
    framework: str
    capabilities: tuple[str, ...]
    origin: EntryOrigin
    config_schema: str
    factory_status: FactoryStatus
    api_stability: ApiStability
    trust_isolation: TrustIsolation
    priority: int
    summary: str
    status: EntryStatus
    override_acknowledged: bool = False
    deprecation: DeprecationRecord | None = None
    factory: Callable[..., object] | None = None
    source: str = ""

    @property
    def kind_prefix(self) -> str:
        return KIND_NAME_PREFIX[self.kind]


def _invalid(rule: str, message: str, context: Mapping[str, Any]) -> PluginError:
    return PluginError(
        message,
        code="capability.plugin_entry_invalid",
        context={"rule": rule, **dict(context)},
        remediation=(
            "Correct the registry entry so it conforms to the frozen "
            "avui.registry-entry/v1 contract (Table 14.9)."
        ),
    )


def _bounded_text(
    value: object,
    member: str,
    rule: str,
    maximum: int,
    *,
    compiled: re.Pattern[str] | None = None,
) -> str:
    if not isinstance(value, str) or not value:
        raise _invalid(rule, f"entry {member} must be non-empty text", {"member": member})
    if len(value) > maximum:
        raise _invalid(
            "bounds",
            f"entry {member} exceeds {maximum} characters",
            {"member": member, "maximum_characters": maximum},
        )
    if compiled is not None and compiled.fullmatch(value) is None:
        raise _invalid(
            rule, f"entry {member} violates the frozen grammar", {"member": member}
        )
    return value


def _validate_origin_document(document: Mapping[str, Any]) -> EntryOrigin:
    if not isinstance(document, Mapping):
        raise _invalid("origin-supply-chain", "entry origin must be an object", {})
    unknown = set(document) - {"package", "publisher", "path", "uri", "hash"}
    if unknown:
        raise _invalid(
            "closed-members",
            "entry origin contains unknown members",
            {"unknown": sorted(unknown)},
        )
    package = _bounded_text(
        document.get("package"),
        "origin.package",
        "origin-supply-chain",
        MAX_PACKAGE_CHARACTERS,
        compiled=_PACKAGE,
    )
    publisher = _bounded_text(
        document.get("publisher"),
        "origin.publisher",
        "origin-supply-chain",
        MAX_PUBLISHER_CHARACTERS,
        compiled=_SAFE_TEXT,
    )
    path = document.get("path")
    uri = document.get("uri")
    if path is not None:
        _bounded_text(
            path, "origin.path", "origin-supply-chain", MAX_PATH_CHARACTERS
        )
    if uri is not None:
        _bounded_text(
            uri, "origin.uri", "origin-supply-chain", MAX_URI_CHARACTERS, compiled=_URI
        )
    if (path is None) == (uri is None):
        raise _invalid(
            "origin-supply-chain",
            "entry origin must carry exactly one of path or uri",
            {},
        )
    hash_value = document.get("hash", "")
    if hash_value:
        _bounded_text(
            hash_value, "origin.hash", "origin-supply-chain", 71, compiled=_SHA256
        )
    return EntryOrigin(
        package,
        publisher,
        path=path if isinstance(path, str) else None,
        uri=uri if isinstance(uri, str) else None,
        hash=hash_value if isinstance(hash_value, str) else "",
    )


def _validate_deprecation_document(document: Mapping[str, Any]) -> DeprecationRecord:
    if not isinstance(document, Mapping):
        raise _invalid(
            "deprecation-record", "entry deprecation record must be an object", {}
        )
    unknown = set(document) - {"code", "migrationNote", "removalVersion"}
    if unknown:
        raise _invalid(
            "closed-members",
            "entry deprecation record contains unknown members",
            {"unknown": sorted(unknown)},
        )
    return DeprecationRecord(
        _bounded_text(
            document.get("code"),
            "deprecation.code",
            "deprecation-record",
            MAX_DEPRECATION_CODE_CHARACTERS,
            compiled=_DEPRECATION_CODE,
        ),
        _bounded_text(
            document.get("migrationNote"),
            "deprecation.migrationNote",
            "deprecation-record",
            MAX_MIGRATION_NOTE_CHARACTERS,
            compiled=_SAFE_TEXT,
        ),
        _bounded_text(
            document.get("removalVersion"),
            "deprecation.removalVersion",
            "deprecation-record",
            MAX_VERSION_CHARACTERS,
            compiled=_SEMVER,
        ),
    )


def _closed_enum(value: object, enum_type: type[Enum], member: str, rule: str) -> Any:
    try:
        return enum_type(value)
    except ValueError:
        raise _invalid(
            rule,
            f"entry {member} is outside the closed enumeration",
            {"member": member, "allowed": sorted(item.value for item in enum_type)},
        ) from None


def validate_entry_document(
    document: Mapping[str, Any], *, source: str = ""
) -> RegistryEntry:
    """Validate a serialized registry entry against the frozen contract.

    The factory is never serialized: a document carrying a factory-reference
    member is rejected (AVUI-PLG-003). The returned entry carries no factory;
    ``factory_status`` records only whether code declares one.
    """

    if not isinstance(document, Mapping):
        raise _invalid("closed-members", "registry entry must be an object", {})
    unknown = set(document) - REQUIRED_MEMBERS - OPTIONAL_MEMBERS
    if unknown:
        forbidden = sorted(unknown & FORBIDDEN_FACTORY_MEMBERS)
        if forbidden:
            raise _invalid(
                "no-factory-serialization",
                "registry entries never serialize factory references",
                {"members": forbidden},
            )
        raise _invalid(
            "closed-members",
            "registry entry contains unknown members",
            {"unknown": sorted(unknown)},
        )
    missing = sorted(REQUIRED_MEMBERS - set(document))
    if missing:
        raise _invalid(
            "closed-members",
            "registry entry is missing required members",
            {"missing": missing},
        )
    if document.get("schema") != ENTRY_SCHEMA:
        raise _invalid(
            "closed-members",
            f"registry entry schema discriminator must be {ENTRY_SCHEMA!r}",
            {"member": "schema"},
        )
    status = _closed_enum(document.get("status"), EntryStatus, "status", "status-closed")
    if status is not EntryStatus.ACTIVE and "deprecation" not in document:
        raise _invalid(
            "deprecation-record",
            "a deprecated or withdrawn entry must carry a deprecation record",
            {"member": "deprecation"},
        )
    if status is EntryStatus.ACTIVE and "deprecation" in document:
        raise _invalid(
            "deprecation-record",
            "an active entry must not carry a deprecation record",
            {"member": "deprecation"},
        )
    kind_value = document.get("kind")
    if not isinstance(kind_value, str) or kind_value not in KIND_NAME_PREFIX:
        raise _invalid(
            "kind-closed",
            "registry entry kind is outside the nine-kind set",
            {"member": "kind", "allowed": list(KINDS)},
        )
    kind = str(kind_value)
    name = _bounded_text(document.get("name"), "name", "name-grammar", MAX_NAME_CHARACTERS)
    if _NAME.fullmatch(name) is None:
        raise _invalid(
            "name-grammar",
            "entry name violates the frozen name grammar",
            {"member": "name"},
        )
    prefix = KIND_NAME_PREFIX[kind]
    if not name.startswith(f"{prefix}:"):
        raise _invalid(
            "name-kind-correspondence",
            f"entry name prefix must be {prefix!r} for kind {kind!r}",
            {"member": "name", "kind": kind},
        )
    version = _bounded_text(
        document.get("version"), "version", "semver", MAX_VERSION_CHARACTERS,
        compiled=_SEMVER,
    )
    framework = _bounded_text(
        document.get("framework"),
        "framework",
        "framework-range",
        MAX_FRAMEWORK_CHARACTERS,
    )
    try:
        validate_framework_range(framework, parameter="framework")
    except ArgumentError as error:
        raise _invalid(
            "framework-range",
            str(error),
            {"member": "framework"},
        ) from None
    raw_capabilities = document.get("capabilities")
    if not isinstance(raw_capabilities, Sequence) or isinstance(raw_capabilities, str):
        raise _invalid("capability-grammar", "entry capabilities must be an array", {})
    if len(raw_capabilities) > MAX_CAPABILITY_ITEMS:
        raise _invalid(
            "bounds",
            f"entry capabilities exceed {MAX_CAPABILITY_ITEMS} items",
            {"maximum_items": MAX_CAPABILITY_ITEMS},
        )
    capabilities: list[str] = []
    for capability in raw_capabilities:
        selected = _bounded_text(
            capability,
            "capabilities[]",
            "capability-grammar",
            MAX_CAPABILITY_CHARACTERS,
            compiled=_CAPABILITY,
        )
        if selected in capabilities:
            raise _invalid(
                "capability-grammar", "entry capabilities must be unique", {}
            )
        capabilities.append(selected)
    config_schema = _bounded_text(
        document.get("configSchema"),
        "configSchema",
        "config-schema-id",
        MAX_SCHEMA_ID_CHARACTERS,
    )
    if config_schema != EMPTY_SCHEMA_ID and _SCHEMA_ID.fullmatch(config_schema) is None:
        raise _invalid(
            "config-schema-id",
            "entry configSchema must be a versioned schema ID or 'avui:empty'",
            {"member": "configSchema"},
        )
    factory_status = _closed_enum(
        document.get("factoryStatus"), FactoryStatus, "factoryStatus", "closed-members"
    )
    api_stability = _closed_enum(
        document.get("apiStability"), ApiStability, "apiStability", "closed-members"
    )
    trust_isolation = _closed_enum(
        document.get("trustIsolation"),
        TrustIsolation,
        "trustIsolation",
        "trust-isolation",
    )
    priority = document.get("priority")
    if type(priority) is not int or not 0 <= priority <= MAX_PRIORITY:
        raise _invalid(
            "bounds",
            f"entry priority must be an integer 0..{MAX_PRIORITY}",
            {"member": "priority"},
        )
    summary = _bounded_text(
        document.get("summary"),
        "summary",
        "safe-diagnostics",
        MAX_SUMMARY_CHARACTERS,
        compiled=_SAFE_TEXT,
    )
    override_acknowledged = document.get("overrideAcknowledged", False)
    if type(override_acknowledged) is not bool:
        raise _invalid(
            "closed-members",
            "entry overrideAcknowledged must be a boolean",
            {"member": "overrideAcknowledged"},
        )
    deprecation: DeprecationRecord | None = None
    if "deprecation" in document:
        raw_deprecation = document["deprecation"]
        if not isinstance(raw_deprecation, Mapping):
            raise _invalid(
                "deprecation-record", "entry deprecation record must be an object", {}
            )
        deprecation = _validate_deprecation_document(raw_deprecation)
    raw_origin = document.get("origin")
    if not isinstance(raw_origin, Mapping):
        raise _invalid("origin-supply-chain", "entry origin must be an object", {})
    return RegistryEntry(
        kind=kind,
        name=name,
        version=version,
        framework=framework,
        capabilities=tuple(capabilities),
        origin=_validate_origin_document(raw_origin),
        config_schema=config_schema,
        factory_status=factory_status,
        api_stability=api_stability,
        trust_isolation=trust_isolation,
        priority=priority,
        summary=summary,
        status=status,
        override_acknowledged=override_acknowledged,
        deprecation=deprecation,
        source=source,
    )


def entry_to_document(entry: RegistryEntry) -> dict[str, Any]:
    """Project an entry to its canonical serialized document.

    Factory references never appear here (AVUI-PLG-003); the projection is the
    canonical byte-parity form of the shared corpus (sorted keys, compact
    separators, trailing newline).
    """

    document: dict[str, Any] = {
        "schema": ENTRY_SCHEMA,
        "kind": entry.kind,
        "name": entry.name,
        "version": entry.version,
        "framework": entry.framework,
        "capabilities": list(entry.capabilities),
        "origin": entry.origin.to_document(),
        "configSchema": entry.config_schema,
        "factoryStatus": entry.factory_status.value,
        "apiStability": entry.api_stability.value,
        "trustIsolation": entry.trust_isolation.value,
        "priority": entry.priority,
        "summary": entry.summary,
        "status": entry.status.value,
    }
    if entry.override_acknowledged:
        document["overrideAcknowledged"] = True
    if entry.deprecation is not None:
        document["deprecation"] = entry.deprecation.to_document()
    return document


def canonical_document_bytes(document: Mapping[str, Any]) -> str:
    """Return the canonical corpus byte form of one document."""

    return (
        json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        + "\n"
    )


def canonical_entry_bytes(entry: RegistryEntry) -> str:
    """Return the canonical corpus byte form of one entry's document."""

    return canonical_document_bytes(entry_to_document(entry))


def origin_inspection(entry: RegistryEntry) -> dict[str, Any]:
    """Deterministic, bounded origin projection for doctor/inspection output."""

    return {
        "kind": entry.kind,
        "name": entry.name,
        "version": entry.version,
        "origin": entry.origin.to_document(),
        "trustIsolation": entry.trust_isolation.value,
        "factoryStatus": entry.factory_status.value,
        "apiStability": entry.api_stability.value,
        "status": entry.status.value,
    }


__all__ = [
    "ApiStability",
    "CAPABILITY_PATTERN",
    "DEPRECATION_CODE_PATTERN",
    "EMPTY_SCHEMA_ID",
    "ENTRY_SCHEMA",
    "EntryOrigin",
    "EntryStatus",
    "FactoryStatus",
    "FORBIDDEN_FACTORY_MEMBERS",
    "KINDS",
    "KIND_NAME_PREFIX",
    "NAME_PATTERN",
    "DeprecationRecord",
    "RegistryEntry",
    "SCHEMA_ID_PATTERN",
    "TrustIsolation",
    "canonical_document_bytes",
    "canonical_entry_bytes",
    "entry_to_document",
    "origin_inspection",
    "validate_entry_document",
]
