"""Unified plugin registries, controlled discovery, and trust admission.

The Python realization of spec file 13 section 14.3 (AVUI-PLG-001…010,
012…015, 024…026; CFG-021 package-name alignment): one Table 14.9 entry core
projected into nine typed views, bounded atomic registration with explicit
diagnosed overrides, controlled exact-distribution/module discovery, and
front-loaded admission. Nothing here imports plugin modules or executes
factories on import; loading happens only through an application-scoped
:class:`PluginManager` bootstrap from configured roots.
"""

from __future__ import annotations

from .admission import RegistryAdmissionOptions, admit
from .discovery import (
    DiscoveredPlugin,
    DiscoveryReport,
    ManifestEntrySpec,
    PluginDiagnostic,
    PluginDiscoveryOptions,
    discover,
)
from .entries import (
    EMPTY_SCHEMA_ID,
    ENTRY_SCHEMA,
    KINDS,
    KIND_NAME_PREFIX,
    ApiStability,
    DeprecationRecord,
    EntryOrigin,
    EntryStatus,
    FactoryStatus,
    RegistryEntry,
    TrustIsolation,
    canonical_document_bytes,
    canonical_entry_bytes,
    entry_to_document,
    origin_inspection,
    validate_entry_document,
)
from .manager import (
    BootstrapReport,
    CatalogEntry,
    CatalogSnapshot,
    PluginLoadRecord,
    PluginManager,
    load_plugin_module,
)
from .registry import (
    OverrideDiagnostic,
    PluginStatus,
    RegistrationAuditRecord,
    RegistrationOutcome,
    RegistrationResult,
    RegistryView,
    ReplacedEntryRecord,
    UnifiedPluginRegistry,
)
from .repl_bridge import ReplAdapterBridge

__all__ = [
    "ApiStability",
    "BootstrapReport",
    "CatalogEntry",
    "CatalogSnapshot",
    "DeprecationRecord",
    "EMPTY_SCHEMA_ID",
    "ENTRY_SCHEMA",
    "EntryOrigin",
    "EntryStatus",
    "FactoryStatus",
    "KINDS",
    "KIND_NAME_PREFIX",
    "ManifestEntrySpec",
    "OverrideDiagnostic",
    "PluginDiagnostic",
    "PluginDiscoveryOptions",
    "PluginLoadRecord",
    "PluginManager",
    "PluginStatus",
    "ReplAdapterBridge",
    "RegistrationAuditRecord",
    "RegistrationOutcome",
    "RegistrationResult",
    "RegistryAdmissionOptions",
    "RegistryEntry",
    "RegistryView",
    "ReplacedEntryRecord",
    "TrustIsolation",
    "UnifiedPluginRegistry",
    "admit",
    "canonical_document_bytes",
    "canonical_entry_bytes",
    "discover",
    "DiscoveredPlugin",
    "DiscoveryReport",
    "entry_to_document",
    "load_plugin_module",
    "origin_inspection",
    "validate_entry_document",
]
