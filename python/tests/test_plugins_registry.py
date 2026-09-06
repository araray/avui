"""Unified registry behavior: nine views, bounds, override, status, close."""

from __future__ import annotations

from typing import Any

import pytest

from avui.errors import ArgumentError, PluginError
from avui.plugins import (
    KINDS,
    ApiStability,
    EntryOrigin,
    EntryStatus,
    FactoryStatus,
    PluginStatus,
    RegistrationOutcome,
    RegistryEntry,
    TrustIsolation,
    UnifiedPluginRegistry,
)


def _entry(
    kind: str = "widgets",
    name: str = "widget:sparkline",
    *,
    version: str = "1.0.0",
    package: str = "avui-core",
    path: str = "/usr/lib/avui/plugins",
    summary: str = "Sparkline widget.",
    factory: Any = None,
    factory_status: str = "in-process",
    trust_isolation: str = "in-process-trusted",
    priority: int = 0,
) -> RegistryEntry:
    return RegistryEntry(
        kind=kind,
        name=name,
        version=version,
        framework=">=0.0.0",
        capabilities=(),
        origin=EntryOrigin(package, "AVUI core team", path=path),
        config_schema="avui:empty",
        factory_status=FactoryStatus(factory_status),
        api_stability=ApiStability.STABLE,
        trust_isolation=TrustIsolation(trust_isolation),
        priority=priority,
        summary=summary,
        status=EntryStatus.ACTIVE,
        factory=factory if factory_status == "in-process" else None,
    )


def test_all_nine_kinds_share_one_core_through_typed_views() -> None:
    registry = UnifiedPluginRegistry()
    names = {
        "widgets": "widget:sparkline",
        "providers": "provider:http-json",
        "commands": "command:app.quit",
        "transforms": "transform:clamp",
        "themes": "theme:solarized-dark",
        "backends": "backend:sixel",
        "serializers": "serializer:csv-table",
        "config-extensions": "config-extension:acme.annotations",
        "dev-tools": "devtool:latency-pane",
    }
    for kind, name in names.items():
        result = registry.register(_entry(kind, name))
        assert result.outcome is RegistrationOutcome.REGISTERED
    assert len(registry) == 9
    assert set(KINDS) == set(names)
    for kind, name in names.items():
        view = registry.view(kind)
        assert len(view) == 1
        assert view.names() == (name,)
        assert name in view
        assert view.get(name).kind == kind
    # Deterministic listing: priority then name.
    listing = [entry.name for entry in registry.listing()]
    assert listing == sorted(names.values())
    # Deterministic canonical projection over the whole catalog.
    text = registry.canonical_bytes()
    assert "widget:sparkline" in text and text.count("\n") == 9


def test_duplicate_fails_naming_both_origins_and_mutates_nothing() -> None:
    registry = UnifiedPluginRegistry()
    first = _entry(package="avui-core", path="/usr/lib/avui/plugins")
    second = _entry(
        version="1.0.1", package="com.acme.sparkline", path="/opt/acme/plugins"
    )
    assert registry.register(first).outcome is RegistrationOutcome.REGISTERED
    with pytest.raises(PluginError) as error:
        registry.register(second)
    assert error.value.code == "capability.plugin_registration_failed"
    context = error.value.context
    assert context["existing_origin"]["path"] == "/usr/lib/avui/plugins"
    assert context["incoming_origin"]["path"] == "/opt/acme/plugins"
    # Atomic: the failure left the original registration untouched.
    assert registry.entry("widget:sparkline").version == "1.0.0"
    assert len(registry) == 1


def test_explicit_override_is_diagnosed_retained_and_audited() -> None:
    audit: list[Any] = []
    registry = UnifiedPluginRegistry(audit_sink=audit.append)
    replaced = _entry(package="avui-core", path="/usr/lib/avui/plugins")
    assert registry.register(replaced).outcome is RegistrationOutcome.REGISTERED
    override = _entry(
        version="1.1.0",
        package="com.acme.sparkline",
        path="/opt/acme/plugins",
    )
    assert override.override_acknowledged is False
    override = RegistryEntry(
        kind=override.kind,
        name=override.name,
        version=override.version,
        framework=override.framework,
        capabilities=override.capabilities,
        origin=override.origin,
        config_schema=override.config_schema,
        factory_status=override.factory_status,
        api_stability=override.api_stability,
        trust_isolation=override.trust_isolation,
        priority=override.priority,
        summary=override.summary,
        status=override.status,
        override_acknowledged=True,
    )
    result = registry.register(override)
    assert result.outcome is RegistrationOutcome.OVERRIDDEN
    diagnostic = result.override
    assert diagnostic is not None
    assert diagnostic.replaced_version == "1.0.0"
    assert diagnostic.replacing_version == "1.1.0"
    assert diagnostic.replaced_origin["path"] == "/usr/lib/avui/plugins"
    assert diagnostic.replacing_origin["path"] == "/opt/acme/plugins"
    text = diagnostic.describe()
    assert "1.0.0" in text and "1.1.0" in text
    assert registry.entry("widget:sparkline").version == "1.1.0"
    # Retained self-replacement history, visible and bounded.
    history = registry.override_history("widget:sparkline")
    assert len(history) == 1 and history[0].entry.version == "1.0.0"
    assert len(audit) == 1
    assert audit[0].event == "registry.override"
    assert audit[0].to_document()["replacing"]["path"] == "/opt/acme/plugins"


def test_override_history_eviction_is_visible_and_bounded() -> None:
    registry = UnifiedPluginRegistry(max_override_history=2)
    assert registry.register(_entry()).outcome is RegistrationOutcome.REGISTERED

    def override_version(version: str) -> RegistryEntry:
        return RegistryEntry(
            kind="widgets",
            name="widget:sparkline",
            version=version,
            framework=">=0.0.0",
            capabilities=(),
            origin=EntryOrigin("com.acme.sparkline", "ACME Corp", path="/opt"),
            config_schema="avui:empty",
            factory_status=FactoryStatus.INERT,
            api_stability=ApiStability.STABLE,
            trust_isolation=TrustIsolation.IN_PROCESS_TRUSTED,
            priority=0,
            summary="Sparkline widget.",
            status=EntryStatus.ACTIVE,
            override_acknowledged=True,
        )

    for version in ("1.0.1", "1.0.2", "1.0.3"):
        result = registry.register(override_version(version))
        assert result.outcome is RegistrationOutcome.OVERRIDDEN
    assert registry.entry("widget:sparkline").version == "1.0.3"
    history = registry.override_history("widget:sparkline")
    assert [record.entry.version for record in history] == ["1.0.1", "1.0.2"]
    assert registry.override_history_dropped == 1


def test_bounds_are_explicit_and_overflow_is_structured() -> None:
    registry = UnifiedPluginRegistry(max_entries_per_kind=1)
    assert registry.register(_entry()).outcome is RegistrationOutcome.REGISTERED
    with pytest.raises(PluginError) as error:
        registry.register(_entry(name="widget:other"))
    assert error.value.context["rule"] == "bounds"
    total = UnifiedPluginRegistry(max_total_entries=1)
    assert total.register(_entry()).outcome is RegistrationOutcome.REGISTERED
    with pytest.raises(PluginError) as error:
        total.register(_entry(kind="providers", name="provider:http-json"))
    assert error.value.context["rule"] == "bounds"
    with pytest.raises(ArgumentError):
        UnifiedPluginRegistry(max_entries_per_kind=0)


def test_status_transitions_enable_disable_quarantine_and_audit() -> None:
    audit: list[Any] = []
    registry = UnifiedPluginRegistry(audit_sink=audit.append)
    registry.register(_entry())
    assert registry.status("widget:sparkline") is PluginStatus.ENABLED
    registry.set_status("widget:sparkline", PluginStatus.QUARANTINED)
    assert registry.status("widget:sparkline") is PluginStatus.QUARANTINED
    registry.set_status("widget:sparkline", PluginStatus.DISABLED)
    assert registry.status("widget:sparkline") is PluginStatus.DISABLED
    assert [record.event for record in audit] == [
        "registry.status",
        "registry.status",
    ]
    with pytest.raises(PluginError):
        registry.set_status("widget:missing", PluginStatus.DISABLED)
    # Quarantined entries stay listed truthfully.
    assert len(registry.listing()) == 1


def test_batch_rolls_back_partial_bootstrap_registration() -> None:
    registry = UnifiedPluginRegistry()
    original = _entry()
    assert registry.register(original).outcome is RegistrationOutcome.REGISTERED
    with pytest.raises(RuntimeError):
        with registry.batch():
            override = RegistryEntry(
                kind="widgets",
                name="widget:sparkline",
                version="2.0.0",
                framework=">=0.0.0",
                capabilities=(),
                origin=EntryOrigin("com.other", "Other", path="/other"),
                config_schema="avui:empty",
                factory_status=FactoryStatus.INERT,
                api_stability=ApiStability.STABLE,
                trust_isolation=TrustIsolation.IN_PROCESS_TRUSTED,
                priority=0,
                summary="Sparkline widget.",
                status=EntryStatus.ACTIVE,
                override_acknowledged=True,
            )
            registry.register(override)
            registry.register(_entry(name="widget:second"))
            raise RuntimeError("simulated mid-batch failure")
    assert registry.entry("widget:sparkline").version == "1.0.0"
    assert "widget:second" not in registry
    assert registry.override_history("widget:sparkline") == ()


def test_close_is_idempotent_and_releases_factories() -> None:
    registry = UnifiedPluginRegistry()
    calls: list[str] = []

    def factory(config: Any = None) -> object:
        calls.append("made")
        return object()

    registry.register(_entry(factory=factory))
    registry.close()
    registry.close()
    assert registry.entry("widget:sparkline").factory is None
    with pytest.raises(PluginError):
        registry.register(_entry(name="widget:second"))
    with pytest.raises(PluginError):
        registry.set_status("widget:sparkline", PluginStatus.DISABLED)
