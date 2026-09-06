"""REPL adapter registration front on the unified plugin lifecycle services.

The agent/REPL adapter registrations (AVUI-AGT-022) are a typed registration
family, not a Table 14.9 kind: the normative nine-kind set of file 13
section 14.3.1 has no "adapters" kind, so the adapters keep their own typed
registry while the migration moves their *registration lifecycle* onto the
unified plugin services — explicit trust/allowlist discovery, operator
enable/disable/quarantine status, audit intent on overrides, bounded
teardown, and owner release on close. Exact-module loading behavior is
preserved by construction: loading is delegated to the existing
``ReplAdapterPluginLoader``, which loads exactly the manifest-declared module
file and never goes through ambient import paths.
"""

from __future__ import annotations

from collections.abc import Callable

from avui.errors import ArgumentError, PluginError
from avui.widgets.agent_adapters import (
    ReplAdapterDiscoveryOptions,
    ReplAdapterDiscoveryReport,
    ReplAdapterPluginLoader,
    ReplAdapterRegistration,
    ReplAdapterRegistry,
    ReplAdapterRegistrationResult,
)

from .registry import PluginStatus, RegistrationAuditRecord

_SOURCE = "avui.plugins.repl_bridge"


class ReplAdapterBridge:
    """Unified lifecycle services over one REPL adapter registry."""

    def __init__(
        self,
        adapters: ReplAdapterRegistry,
        *,
        audit_intent_sink: Callable[[RegistrationAuditRecord], None] | None = None,
    ) -> None:
        if not isinstance(adapters, ReplAdapterRegistry):
            raise ArgumentError(
                "bridge requires a ReplAdapterRegistry",
                parameter="adapters",
                source=_SOURCE,
            )
        if audit_intent_sink is not None and not callable(audit_intent_sink):
            raise ArgumentError(
                "audit intent sink must be callable or None",
                parameter="audit_intent_sink",
                source=_SOURCE,
            )
        self._adapters = adapters
        self._audit_sink = audit_intent_sink
        self._status: dict[str, PluginStatus] = {}
        self._owned: tuple[str, ...] = ()
        self._closed = False

    @property
    def adapters(self) -> ReplAdapterRegistry:
        return self._adapters

    def load(self, options: ReplAdapterDiscoveryOptions) -> ReplAdapterDiscoveryReport:
        """Discover and load adapter plugins through the exact-module loader."""

        if not isinstance(options, ReplAdapterDiscoveryOptions):
            raise ArgumentError(
                "bridge load requires ReplAdapterDiscoveryOptions",
                parameter="options",
                source=_SOURCE,
            )
        self._require_open()
        report = ReplAdapterPluginLoader(self._adapters).discover(options)
        owned = set(self._owned)
        owned.update(report.loaded_adapters)
        self._owned = tuple(sorted(owned))
        for name in report.loaded_adapters:
            self._status.setdefault(name, PluginStatus.ENABLED)
        return report

    def register(
        self, registration: ReplAdapterRegistration, *, override: bool = False
    ) -> ReplAdapterRegistrationResult:
        """Register one adapter programmatically with audited override."""

        if not isinstance(registration, ReplAdapterRegistration):
            raise ArgumentError(
                "bridge register requires a ReplAdapterRegistration",
                parameter="registration",
                source=_SOURCE,
            )
        self._require_open()
        name = registration.descriptor.name
        replaced = self._adapters.lookup(name)
        result = self._adapters.add(registration, override=override)
        if result.ok:
            owned = set(self._owned)
            owned.add(name)
            self._owned = tuple(sorted(owned))
            self._status[name] = PluginStatus.ENABLED
            if self._audit_sink is not None and override and replaced is not None:
                try:
                    self._audit_sink(
                        RegistrationAuditRecord(
                            "repl-adapter.override",
                            "repl-adapters",
                            name,
                            replaced={
                                "package": replaced.descriptor.origin.package,
                                "path_or_uri": replaced.descriptor.origin.path_or_uri,
                                "version": replaced.descriptor.version,
                            },
                            replacing={
                                "package": registration.descriptor.origin.package,
                                "path_or_uri": (
                                    registration.descriptor.origin.path_or_uri
                                ),
                                "version": registration.descriptor.version,
                            },
                        )
                    )
                except Exception as error:
                    # Fail closed: an unaudited override is rolled back.
                    self._adapters.remove(name)
                    if replaced is not None:
                        self._adapters.add(replaced)
                    raise PluginError(
                        f"override audit intent for {name!r} could not be "
                        "recorded; registration rolled back",
                        code="capability.plugin_registration_failed",
                        context={"name": name},
                        remediation="Correct the injected audit sink and retry.",
                    ) from error
        return result

    def set_status(self, name: str, status: PluginStatus) -> None:
        """Enable, disable, or quarantine one registered adapter."""

        if not isinstance(status, PluginStatus):
            raise ArgumentError(
                "adapter status must be a PluginStatus",
                parameter="status",
                source=_SOURCE,
            )
        self._require_open()
        if self._adapters.lookup(name) is None:
            raise PluginError(
                f"unknown registered adapter {name!r}",
                code="capability.plugin_state",
                context={"name": name},
                remediation="List the adapter registry names and retry.",
            )
        self._status[name] = status

    def status(self, name: str) -> PluginStatus:
        if self._adapters.lookup(name) is None:
            raise PluginError(
                f"unknown registered adapter {name!r}",
                code="capability.plugin_state",
                context={"name": name},
                remediation="List the adapter registry names and retry.",
            )
        return self._status.get(name, PluginStatus.ENABLED)

    def close(self) -> None:
        """Release the adapters this bridge registered; idempotent teardown."""

        if self._closed:
            return
        self._closed = True
        for name in self._owned:
            self._adapters.remove(name)
        self._owned = ()
        self._status.clear()

    def _require_open(self) -> None:
        if self._closed:
            raise PluginError(
                "REPL adapter bridge is closed",
                code="capability.plugin_state",
                remediation="Construct a new application-scoped bridge.",
            )


__all__ = ["ReplAdapterBridge"]
