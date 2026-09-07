"""Application-scoped plugin manager: load, admit, register, close.

The manager composes controlled discovery, trust/capability admission, the
unified registry, and bounded lifecycle operations. Bootstrap is atomic per
plugin (a failed plugin leaves no partial contribution) and, when a plugin is
declared required, atomic for the whole batch. Plugin import failures are
contained as bounded diagnostics, and a required-plugin failure is wrapped —
never replaced — with plugin origin provenance (AVUI-PLG-024). Loading never
happens during validation, safe mode, or inert catalog snapshots: those paths
use :meth:`PluginManager.catalog` / :meth:`PluginManager.snapshot`, which
never import a module and never execute a factory.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import hashlib
import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any

from avui.errors import ArgumentError, PluginError

from .admission import RegistryAdmissionOptions, admit
from .discovery import (
    PLUGIN_ENTRYPOINT,
    DiscoveredPlugin,
    PluginDiscoveryOptions,
    discover,
)
from .entries import RegistryEntry, validate_entry_document
from .registry import (
    PluginStatus,
    RegistrationAuditRecord,
    RegistrationResult,
    UnifiedPluginRegistry,
)

MAX_LOAD_TEXT = 256

_SOURCE = "avui.plugins.manager"


class _PluginRegistrationApi:
    """The registration surface handed to a plugin entrypoint.

    Only manifest-declared entries may be registered, only once, and only
    with a callable factory; anything else is a structured registration
    error naming the plugin origin (no undeclared code can enter).
    """

    def __init__(self, plugin: DiscoveredPlugin) -> None:
        self._plugin = plugin
        self._declared = {spec.name for spec in plugin.entries}
        self._factories: dict[str, Callable[..., object]] = {}

    def register(self, name: str, factory: Callable[..., object]) -> None:
        origin = {
            "package": self._plugin.name,
            "publisher": self._plugin.publisher,
            "path": self._plugin.manifest_path,
        }
        if not isinstance(name, str) or name not in self._declared:
            raise PluginError(
                f"plugin {self._plugin.name!r} attempted undeclared entry "
                f"registration {name!r}",
                code="capability.plugin_registration_failed",
                context={"plugin": self._plugin.name, "name": name, "origin": origin},
                remediation="Declare every registered entry in the plugin manifest.",
            )
        if name in self._factories:
            raise PluginError(
                f"plugin {self._plugin.name!r} registered entry {name!r} twice",
                code="capability.plugin_registration_failed",
                context={"plugin": self._plugin.name, "name": name, "origin": origin},
                remediation="Register each manifest entry exactly once.",
            )
        if not callable(factory):
            raise PluginError(
                f"plugin {self._plugin.name!r} factory for {name!r} is not callable",
                code="capability.plugin_registration_failed",
                context={"plugin": self._plugin.name, "name": name, "origin": origin},
                remediation="Register a callable factory for the entry.",
            )
        self._factories[name] = factory

    @property
    def factories(self) -> Mapping[str, Callable[..., object]]:
        return dict(self._factories)


@dataclass(frozen=True, slots=True)
class PluginLoadRecord:
    """One successfully loaded and registered plugin."""

    plugin: DiscoveredPlugin
    registered: tuple[str, ...]

    def inspection(self) -> dict[str, Any]:
        return self.plugin.inspection()


@dataclass(frozen=True, slots=True)
class BootstrapDiagnostic:
    """Bounded, user-safe bootstrap diagnostic with structured context."""

    code: str
    message: str
    path: str
    context: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class BootstrapReport:
    """Outcome of one bootstrap; diagnostics are bounded and user-safe."""

    loaded: tuple[PluginLoadRecord, ...]
    registered_entries: tuple[str, ...]
    diagnostics: tuple[BootstrapDiagnostic, ...]
    rolled_back_plugins: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    """Inert catalog listing of one manifest-declared entry (no import)."""

    plugin_name: str
    entry_name: str
    kind: str
    version: str
    origin: Mapping[str, Any]
    loadable: bool
    reason: str

    def to_document(self) -> dict[str, Any]:
        return {
            "plugin": self.plugin_name,
            "name": self.entry_name,
            "kind": self.kind,
            "version": self.version,
            "origin": dict(self.origin),
            "loadable": self.loadable,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class CatalogSnapshot:
    """Deterministic inert catalog over discovery metadata."""

    entries: tuple[CatalogEntry, ...]
    diagnostics: tuple[BootstrapDiagnostic, ...]

    def to_document(self) -> list[dict[str, Any]]:
        return [entry.to_document() for entry in self.entries]


def _diagnostic(code: str, error: object, path: str) -> BootstrapDiagnostic:
    message = " ".join(str(error).split()) or type(error).__name__
    context = getattr(error, "context", None)
    return BootstrapDiagnostic(
        code,
        message[:MAX_LOAD_TEXT],
        path[:1024],
        dict(context) if isinstance(context, Mapping) else None,
    )


class PluginManager:
    """Owns plugin loading for one application; close releases all owners."""

    def __init__(
        self,
        registry: UnifiedPluginRegistry | None = None,
        *,
        admission: RegistryAdmissionOptions | None = None,
        audit_intent_sink: Callable[[RegistrationAuditRecord], None] | None = None,
    ) -> None:
        if registry is not None and not isinstance(registry, UnifiedPluginRegistry):
            raise ArgumentError(
                "plugin manager registry must be a UnifiedPluginRegistry",
                parameter="registry",
                source=_SOURCE,
            )
        if admission is not None and not isinstance(
            admission, RegistryAdmissionOptions
        ):
            raise ArgumentError(
                "plugin manager admission must be RegistryAdmissionOptions",
                parameter="admission",
                source=_SOURCE,
            )
        if audit_intent_sink is not None and not callable(audit_intent_sink):
            raise ArgumentError(
                "audit intent sink must be callable or None",
                parameter="audit_intent_sink",
                source=_SOURCE,
            )
        if registry is not None and audit_intent_sink is not None:
            raise ArgumentError(
                "audit intent sink belongs on the injected registry's own "
                "audit_sink; do not pass both",
                parameter="audit_intent_sink",
                source=_SOURCE,
            )
        self._registry = registry or UnifiedPluginRegistry(audit_sink=audit_intent_sink)
        self._admission = admission or RegistryAdmissionOptions()
        self._modules: dict[str, ModuleType] = {}
        self._loaded: dict[str, PluginLoadRecord] = {}
        self._closed = False

    @property
    def registry(self) -> UnifiedPluginRegistry:
        return self._registry

    # -- programmatic registration ---------------------------------------

    def register_entry(
        self,
        entry: RegistryEntry | Mapping[str, Any],
        factory: Callable[..., object] | None = None,
        *,
        context: str = "",
    ) -> RegistrationResult:
        """Admit and register one entry programmatically (host authority)."""

        self._require_open()
        selected = self._coerce_entry(entry, context)
        if factory is not None and not callable(factory):
            raise ArgumentError(
                "entry factory must be callable or None",
                parameter="factory",
                source=_SOURCE,
            )
        if factory is not None:
            selected = _with_factory(selected, factory)
        admitted = admit(selected, self._admission)
        return self._registry.register(admitted, context=context)

    def _coerce_entry(
        self, entry: RegistryEntry | Mapping[str, Any], context: str
    ) -> RegistryEntry:
        if isinstance(entry, RegistryEntry):
            return entry
        if isinstance(entry, Mapping):
            return validate_entry_document(entry, source=context)
        raise ArgumentError(
            "entry must be a RegistryEntry or a registry-entry document mapping",
            parameter="entry",
            source=_SOURCE,
        )

    # -- bootstrap ---------------------------------------------------------

    def bootstrap(self, options: PluginDiscoveryOptions) -> BootstrapReport:
        """Discover, load, admit, and register plugins as one bounded batch."""

        self._require_open()
        report = discover(options)
        diagnostics: list[BootstrapDiagnostic] = [
            BootstrapDiagnostic(item.code, item.message, item.path)
            for item in report.diagnostics
        ]
        loaded: list[PluginLoadRecord] = []
        registered: list[str] = []
        rolled_back: list[str] = []
        for plugin in report.discovered:
            try:
                record = self._load_and_register(plugin)
                loaded.append(record)
                registered.extend(record.registered)
            except Exception as error:
                diagnostics.append(
                    _diagnostic("bootstrap.plugin", error, plugin.manifest_path)
                )
                rolled_back.append(plugin.name)
                if plugin.name in options.required_plugins:
                    for record in loaded:
                        self._loaded.pop(record.plugin.name, None)
                    self._modules.clear()
                    raise PluginError(
                        f"required plugin {plugin.name!r} failed to load; the "
                        "bootstrap batch was rolled back completely",
                        code="capability.plugin_registration_failed",
                        context={
                            "plugin": plugin.name,
                            "origin": {
                                "package": plugin.name,
                                "publisher": plugin.publisher,
                                "path": plugin.manifest_path,
                            },
                        },
                        retry_safe=True,
                        remediation=(
                            "Correct the required plugin and rerun bootstrap; "
                            "no entries from this batch remain registered."
                        ),
                    ) from error
        return BootstrapReport(
            tuple(loaded),
            tuple(registered),
            tuple(diagnostics),
            tuple(rolled_back),
        )

    def _load_and_register(self, plugin: DiscoveredPlugin) -> PluginLoadRecord:
        factories = self._invoke_entrypoint(plugin)
        entries = plugin.build_entries()
        try:
            with self._registry.batch():
                registered: list[str] = []
                for entry in entries:
                    if entry.factory_status.value == "in-process":
                        factory = factories.get(entry.name)
                        if factory is None:
                            raise PluginError(
                                f"plugin {plugin.name!r} omitted the factory for "
                                f"declared entry {entry.name!r}",
                                code="capability.plugin_registration_failed",
                                context={
                                    "plugin": plugin.name,
                                    "name": entry.name,
                                    "origin": {
                                        "package": plugin.name,
                                        "publisher": plugin.publisher,
                                        "path": plugin.manifest_path,
                                    },
                                },
                                remediation=(
                                    "Register every declared in-process entry "
                                    "from the plugin entrypoint."
                                ),
                            )
                        entry = _with_factory(entry, factory)
                    admitted = admit(entry, self._admission)
                    self._registry.register(admitted, context=plugin.manifest_path)
                    registered.append(entry.name)
        except BaseException:
            self._modules.pop(_module_key(plugin), None)
            raise
        record = PluginLoadRecord(plugin, tuple(registered))
        self._loaded[plugin.name] = record
        return record

    def _invoke_entrypoint(
        self, plugin: DiscoveredPlugin
    ) -> Mapping[str, Callable[..., object]]:
        module = load_plugin_module(plugin)
        self._modules[_module_key(plugin)] = module
        try:
            entrypoint = getattr(module, PLUGIN_ENTRYPOINT, None)
            if entrypoint is None or not callable(entrypoint):
                raise PluginError(
                    f"plugin {plugin.name!r} module does not export "
                    f"{PLUGIN_ENTRYPOINT}(api)",
                    code="capability.plugin_registration_failed",
                    context={
                        "plugin": plugin.name,
                        "origin": {
                            "package": plugin.name,
                            "publisher": plugin.publisher,
                            "path": plugin.manifest_path,
                        },
                    },
                    remediation=(
                        f"Export {PLUGIN_ENTRYPOINT}(api) and register the "
                        "declared entries."
                    ),
                )
            api = _PluginRegistrationApi(plugin)
            entrypoint(api)
            missing = sorted(
                {
                    spec.name
                    for spec in plugin.entries
                    if spec.factory_status == "in-process"
                }
                - set(api.factories)
            )
            if missing:
                raise PluginError(
                    f"plugin {plugin.name!r} omitted declared factories {missing!r}",
                    code="capability.plugin_registration_failed",
                    context={"plugin": plugin.name, "missing": missing},
                    remediation="Register every declared in-process entry.",
                )
            return api.factories
        except BaseException:
            self._modules.pop(_module_key(plugin), None)
            raise

    # -- inert snapshots ---------------------------------------------------

    def catalog(self, options: PluginDiscoveryOptions) -> CatalogSnapshot:
        """Deterministic inert catalog: discovery metadata, zero execution."""

        report = discover(options)
        entries: list[CatalogEntry] = []
        for plugin in report.discovered:
            for spec in plugin.entries:
                loadable = spec.trust_isolation != "out-of-process-isolated"
                entries.append(
                    CatalogEntry(
                        plugin.name,
                        spec.name,
                        spec.kind,
                        plugin.version,
                        {
                            "package": plugin.name,
                            "publisher": plugin.publisher,
                            "path": plugin.manifest_path,
                        },
                        loadable,
                        ""
                        if loadable
                        else (
                            "out-of-process isolation is an unimplemented optional "
                            "absence (ADR-0006 D1); loading is refused"
                        ),
                    )
                )
        return CatalogSnapshot(
            tuple(entries),
            tuple(
                BootstrapDiagnostic(item.code, item.message, item.path)
                for item in report.diagnostics
            ),
        )

    def snapshot(self) -> dict[str, Any]:
        """Inert snapshot of registered documents, statuses, and load state."""

        return {
            "documents": {
                kind: dict(entries)
                for kind, entries in self._registry.documents().items()
            },
            "statuses": dict(self._registry.statuses()),
            "loaded_plugins": tuple(sorted(self._loaded)),
        }

    # -- status and teardown ----------------------------------------------

    def set_status(self, name: str, status: PluginStatus) -> None:
        """Enable, disable, or quarantine one entry (AVUI-PLG-009/013)."""

        self._require_open()
        self._registry.set_status(name, status)

    def status(self, name: str) -> PluginStatus:
        return self._registry.status(name)

    def inspection(self) -> tuple[dict[str, Any], ...]:
        """Deterministic origin inspection across loaded plugins."""

        return tuple(
            record.inspection() for _, record in sorted(self._loaded.items())
        )

    def module_owner(self, plugin_name: str) -> ModuleType | None:
        """Return the retained module owner reference, or None after close."""

        plugin = self._loaded.get(plugin_name)
        if plugin is None:
            return None
        return self._modules.get(_module_key(plugin.plugin))

    def close(self) -> None:
        """Release module and factory owners; idempotent; bounded teardown."""

        if self._closed:
            return
        self._closed = True
        self._modules.clear()
        self._loaded.clear()
        self._registry.close()

    def _require_open(self) -> None:
        if self._closed:
            raise PluginError(
                "plugin manager is closed",
                code="capability.plugin_state",
                remediation="Construct a new application-scoped plugin manager.",
            )


def _module_key(plugin: DiscoveredPlugin) -> str:
    digest = hashlib.sha256(plugin.module_path.encode("utf-8")).hexdigest()[:16]
    return f"_avui_plugin_{digest}_{plugin.name.replace('.', '_')}"


def load_plugin_module(plugin: DiscoveredPlugin) -> ModuleType:
    """Load exactly the declared module file; never via ambient import paths.

    The module object is created from the manifest-declared file through
    ``importlib.util.spec_from_file_location`` and is never registered in
    ``sys.modules``, so deleting the manifest cannot create an ambient
    re-import path and the manager retains the only owner reference.
    """

    path = Path(plugin.module_path)
    spec = importlib.util.spec_from_file_location(_module_key(plugin), path)
    if spec is None or spec.loader is None:
        raise PluginError(
            "plugin module has no import loader",
            code="capability.plugin_registration_failed",
            context={"plugin": plugin.name},
        )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _with_factory(
    entry: RegistryEntry, factory: Callable[..., object]
) -> RegistryEntry:
    return RegistryEntry(
        kind=entry.kind,
        name=entry.name,
        version=entry.version,
        framework=entry.framework,
        capabilities=entry.capabilities,
        origin=entry.origin,
        config_schema=entry.config_schema,
        factory_status=entry.factory_status,
        api_stability=entry.api_stability,
        trust_isolation=entry.trust_isolation,
        priority=entry.priority,
        summary=entry.summary,
        status=entry.status,
        override_acknowledged=entry.override_acknowledged,
        deprecation=entry.deprecation,
        factory=factory,
        source=entry.source,
    )


__all__ = [
    "BootstrapDiagnostic",
    "BootstrapReport",
    "CatalogEntry",
    "CatalogSnapshot",
    "PluginLoadRecord",
    "PluginManager",
    "load_plugin_module",
]
