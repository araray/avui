"""Exporter/sink extension seam through the unified registry (AVUI-OBS-018).

The only extension path for audit exporters and observability sinks is the
unified plugin registry (P2/P3's nine-kind entry core): a sink extension is
a registered entry of the ``serializers`` kind — the kind that owns
serialization/export formats after the wave-0 reconciliation of Table 14.9
— whose factory produces a bounded record sink callable.

There is no implicit network export: a sink only receives records when the
host explicitly resolves it through this seam and attaches it to an
``AuditLog``/producer chain, and the registry keeps the trust/origin/
status metadata of every sink visible to ``doctor`` and the inspector.
Disabled or quarantined sink entries are refused; a closed registry
refuses attachment.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from avui.control.audit import AuditRecord
from avui.errors import PluginError
from avui.plugins.registry import PluginStatus, UnifiedPluginRegistry

AuditRecordSink = Callable[[tuple[AuditRecord, ...]], None]

SINK_KIND: str = "serializers"


def register_audit_sink(
    registry: UnifiedPluginRegistry,
    *,
    name: str,
    factory: Callable[[], AuditRecordSink],
    origin_package: str,
    origin_path: str,
    version: str = "0.0.0",
    summary: str = "",
) -> None:
    """Register one audit sink extension through the unified registry.

    The factory receives the (bounded) registration ``config`` mapping and
    must return a callable accepting a tuple of ``AuditRecord`` values.
    Registration is explicit and audited by the registry's own duplicate/
    override rules; the factory is not invoked here.
    """

    from avui.plugins import (
        ApiStability,
        EntryOrigin,
        EntryStatus,
        FactoryStatus,
        RegistryEntry,
        TrustIsolation,
    )

    if not callable(factory):
        raise PluginError(
            "audit sink factory must be callable",
            code="capability.audit_sink_invalid",
            context={"sink": name},
        )
    entry = RegistryEntry(
        kind=SINK_KIND,
        name=name,
        version=version,
        framework=">=0.0.0",
        capabilities=(),
        origin=EntryOrigin(
            package=origin_package, publisher=origin_package, path=origin_path
        ),
        config_schema="avui:empty",
        factory_status=FactoryStatus.IN_PROCESS,
        api_stability=ApiStability.STABLE,
        trust_isolation=TrustIsolation.IN_PROCESS_TRUSTED,
        priority=0,
        summary=summary or f"audit sink {name}",
        status=EntryStatus.ACTIVE,
        factory=factory,
    )
    registry.register(
        dataclasses.replace(entry, override_acknowledged=True)
    )


def attach_audit_sink(
    registry: UnifiedPluginRegistry, name: str
) -> AuditRecordSink:
    """Resolve a registered sink entry into an attached record sink.

    Refuses entries that are not ``serializers``-kind sinks, that are
    disabled or quarantined, or whose factory does not produce a callable —
    the registry is the single extension seam and its lifecycle states are
    honored at the action point.
    """

    entry = registry.view(SINK_KIND).get(name)
    if entry is None:
        raise PluginError(
            "audit sink is not registered under the serializers kind",
            code="capability.audit_sink_missing",
            context={"sink": name, "kind": SINK_KIND},
            remediation="Register the sink through register_audit_sink.",
        )
    if registry.status(name) is not PluginStatus.ENABLED:
        raise PluginError(
            "audit sink is disabled or quarantined",
            code="capability.audit_sink_state",
            context={"sink": name, "status": registry.status(name).value},
        )
    factory = entry.factory
    if not callable(factory):
        raise PluginError(
            "audit sink entry has no invocable factory",
            code="capability.audit_sink_invalid",
            context={"sink": name},
        )
    sink = factory()
    if not callable(sink):
        raise PluginError(
            "audit sink factory did not produce a callable sink",
            code="capability.audit_sink_invalid",
            context={"sink": name},
        )
    return sink


__all__ = [
    "SINK_KIND",
    "attach_audit_sink",
    "register_audit_sink",
]
