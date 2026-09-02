"""Cross-object operations catalog conformance tests."""

from __future__ import annotations

import gc
from typing import Any
import weakref

import pytest

from avui.control import (
    ApprovalRegistry,
    ApprovalScope,
    ApprovalVerdict,
    AuditLog,
)
from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandRegistry,
    CommandResult,
    CommandStatus,
    HandlerTier,
)
from avui.data import KeyedListModel, ProviderConfig, ProviderManager, StaticProvider
from avui.runtime import Application, EventEmitter, VirtualClock
from avui.tags import Provenance
from avui.widget import Property, WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import CommandPalette, Label
from avui.widgets.operations_palette import (
    OperationsPaletteBinding,
    OperationsPaletteCatalog,
    OperationsPaletteCommandPolicy,
    OperationsPaletteOptions,
)


def _record(
    records: list[dict[str, Any]], record_id: str
) -> dict[str, Any] | None:
    return next((item for item in records if item["id"] == record_id), None)


def test_shared_query_projects_commands_providers_widgets_and_recent() -> None:
    clock = VirtualClock()
    application = Application("operations", clock)
    commands = CommandRegistry(
        EventEmitter(application.next_sequence, clock, "operations-test")
    )
    assert commands.register_command(
        "app.run",
        "Run task",
        (ArgField("count", ArgKind.INTEGER, required=True),),
    )
    assert commands.register_command("app.blocked", "Deploy safely")
    commands.add_handler(
        "app.run",
        HandlerTier.APPLICATION,
        "",
        None,
        lambda _context: CommandResult.completed(),
    )
    commands.add_handler(
        "app.blocked",
        HandlerTier.APPLICATION,
        "",
        lambda _context: False,
        lambda _context: CommandResult.completed(),
        lambda _context: "missing capability process.execute",
    )
    assert commands.register_alias(
        "run-now",
        "app.run",
        {"count": 2},
        title="Run now",
        description="configured shortcut",
    )

    providers = ProviderManager(application)
    providers.add(StaticProvider(ProviderConfig("metrics"), 42))

    tree = WidgetTree(
        WidgetTreeConfig(application.queue, command_registry=commands)
    )
    target = Label(WidgetConfig("status"))
    target.assign_tag("user:critical", Provenance.CODE)
    tree.mount_root(target)
    application.drain(4096)

    catalog = OperationsPaletteCatalog(
        commands,
        providers,
        tree,
        OperationsPaletteOptions(recent_capacity=2, max_items=128),
    )
    context = CommandContext(target=target, view_id="main", scope_id="main")

    commands_only = catalog.project("operation:command", context)
    assert commands_only.ok
    assert commands_only.command_count == 3
    assert len(commands_only.records) == 3
    blocked = _record(commands_only.records, "command:app.blocked")
    assert blocked is not None
    assert blocked["disabled"] is True
    assert blocked["disabled_reason"] == "missing capability process.execute"
    run = _record(commands_only.records, "command:app.run")
    assert run is not None
    assert run["argument_schema"] == [
        {
            "name": "count",
            "kind": "integer",
            "required": True,
            "sensitive": False,
        }
    ]
    alias = _record(commands_only.records, "command:run-now")
    assert alias is not None
    assert alias["argument_schema"][0]["kind"] == "integer"
    assert alias["command_args"] == {"count": 2}

    provider = catalog.project("#metrics", context)
    assert provider.ok
    assert len(provider.records) == 1
    assert provider.records[0]["kind"] == "provider"
    assert provider.records[0]["label"] == "Provider · metrics [created]"

    by_tag = catalog.project("user:critical", context)
    assert by_tag.ok
    assert len(by_tag.records) == 1
    assert by_tag.records[0]["id"] == "widget:status"
    by_type = catalog.project("type:Label", context)
    assert by_type.ok
    assert len(by_type.records) == 1
    assert by_type.records[0]["kind"] == "widget"

    invalid = catalog.project("(", context)
    assert not invalid.ok
    assert not invalid.records
    assert invalid.diagnostics

    invoked = commands.invoke("app.run", {"count": 1}, context)
    assert invoked.status is CommandStatus.COMPLETED
    recent = catalog.project("", context)
    assert recent.records[0]["id"] == "command:app.run"
    assert recent.records[0]["recent"] is True
    assert catalog.recent_commands == ("app.run",)

    model = KeyedListModel("operations", "id")
    populated = catalog.populate(model, "operation:provider", context)
    assert populated.ok
    assert model.size == 1
    assert model.at(0)["id"] == "provider:metrics"

    palette = CommandPalette(WidgetConfig("operations-palette"))
    binding = OperationsPaletteBinding(catalog, palette, lambda: context)
    palette.set_filter("#metrics")
    assert binding.last_projection.ok
    assert palette.model_pre_filtered
    assert palette.visible_item_count == 1
    assert palette.model.at(0)["id"] == "provider:metrics"
    palette.set_filter("operation:command")
    assert palette.visible_item_count == 3
    palette.set_filter("(")
    assert not binding.last_projection.ok
    assert palette.visible_item_count == 0

    failed_palette = CommandPalette(WidgetConfig("failed-operations-palette"))
    failed_filter_observers = failed_palette.filter_property.observer_count

    def unavailable_context() -> CommandContext:
        raise RuntimeError("context unavailable")

    with pytest.raises(RuntimeError, match="context unavailable"):
        OperationsPaletteBinding(catalog, failed_palette, unavailable_context)
    assert not failed_palette.model_pre_filtered
    assert failed_palette._model_refresh is None
    assert (
        failed_palette.filter_property.observer_count == failed_filter_observers
    )

    bounded = OperationsPaletteCatalog(
        commands,
        providers,
        tree,
        OperationsPaletteOptions(recent_capacity=0, max_items=2),
    )
    limited = bounded.project("", context)
    assert len(limited.records) == 2
    assert limited.truncated

    binding.close()
    bounded.close()
    catalog.close()


def test_capability_search_routes_consent_before_audited_invocation() -> None:
    clock = VirtualClock()
    application = Application("guarded-operations", clock)
    emitter = EventEmitter(
        application.next_sequence, clock, "guarded-operations"
    )
    commands = CommandRegistry(emitter)
    received: list[dict[str, Any]] = []
    assert commands.register_command(
        "deploy.apply",
        "Deploy release",
        (
            ArgField("environment", ArgKind.STRING, required=True),
            ArgField("token", ArgKind.STRING, sensitive=True),
        ),
        capabilities=("process.execute",),
    )
    commands.add_handler(
        "deploy.apply",
        HandlerTier.APPLICATION,
        "",
        None,
        lambda context: (
            received.append(dict(context.args)) or CommandResult.completed()
        ),
    )
    assert commands.register_alias(
        "deploy-production",
        "deploy.apply",
        {"environment": "production"},
        capabilities=("network.http",),
    )
    assert commands.effective_capabilities("deploy-production") == (
        "network.http",
        "process.execute",
    )

    audit = AuditLog()
    approvals = ApprovalRegistry(
        "avui://app/guarded-operations",
        application.scheduler,
        emitter,
        audit=audit,
        trusted=True,
    )
    with pytest.raises(TypeError, match="iterable of strings"):
        OperationsPaletteCommandPolicy(
            commands,
            "avui://app/guarded-operations",
            approvals,
            audit,
            granted_capabilities="process.execute",
        )
    policy = OperationsPaletteCommandPolicy(
        commands,
        "avui://app/guarded-operations",
        approvals,
        audit,
        session_id="session-1",
    )
    catalog = OperationsPaletteCatalog(commands, command_policy=policy)
    projection = catalog.project("capability:process.execute")
    assert [item["id"] for item in projection.records] == [
        "command:deploy.apply",
        "command:deploy-production",
    ]
    direct = _record(projection.records, "command:deploy.apply")
    assert direct is not None
    assert direct["disabled"] is False
    assert direct["capabilities"] == ["process.execute"]
    assert direct["unmet_capabilities"] == ["process.execute"]
    assert direct["capability_warning"] == (
        "approval required: process.execute"
    )

    secret = "must-not-be-retained"
    result = policy.invoke(
        "deploy.apply",
        {"environment": "staging", "token": secret},
        CommandContext(),
    )
    assert result.status is CommandStatus.PENDING
    assert not received
    pending = approvals.pending_identifiers
    assert len(pending) == 1
    approvals.present(pending[0])
    approvals.decide_operator(
        pending[0], ApprovalVerdict.ALLOW, ApprovalScope.SESSION
    )
    assert received == [{"environment": "staging", "token": secret}]
    operation_records = [
        record
        for record in audit.records
        if record.event in {"operation.invoke", "operation.result"}
    ]
    assert [record.event for record in operation_records] == [
        "operation.invoke",
        "operation.result",
    ]
    assert {record.trace_id for record in operation_records} == {
        result.correlation_id
    }
    assert "arguments.token" in operation_records[0].redaction_fields

    again = policy.invoke(
        "deploy.apply",
        {"environment": "staging", "token": secret},
        CommandContext(),
    )
    assert again.status is CommandStatus.COMPLETED
    assert len(received) == 2
    assert approvals.pending_identifiers == ()

    catalog.close()
    policy.close()
    approvals.close()


def test_catalog_close_is_terminal_after_hostile_observer_removal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = VirtualClock()
    commands = CommandRegistry(EventEmitter(lambda: 1, clock, "catalog-close"))
    calls: list[int] = []
    remove_observer = CommandRegistry.remove_observer

    def hostile_remove(
        selected: CommandRegistry, observer_id: int
    ) -> bool:
        calls.append(observer_id)
        remove_observer(selected, observer_id)
        raise RuntimeError("observer removal failed after cleanup")

    monkeypatch.setattr(CommandRegistry, "remove_observer", hostile_remove)
    catalog = OperationsPaletteCatalog(commands)
    observer_id = catalog._observer

    with pytest.raises(RuntimeError, match="after cleanup"):
        catalog.close()

    assert calls == [observer_id]
    assert commands._observers == []
    assert catalog._closed
    assert catalog._observer == 0
    assert catalog._commands is None
    assert catalog._providers is None
    assert catalog._widgets is None
    with pytest.raises(RuntimeError, match="catalog is closed"):
        catalog.project()
    with pytest.raises(RuntimeError, match="catalog is closed"):
        catalog.populate(KeyedListModel("closed-operations", "id"))

    catalog.close()
    assert calls == [observer_id]


def test_catalog_close_releases_owned_runtime_services() -> None:
    clock = VirtualClock()
    application = Application("catalog-retention", clock)
    commands = CommandRegistry(
        EventEmitter(application.next_sequence, clock, "catalog-retention")
    )
    providers = ProviderManager(application)
    tree = WidgetTree(WidgetTreeConfig(application.queue))
    catalog = OperationsPaletteCatalog(commands, providers, tree)
    commands_ref = weakref.ref(commands)
    providers_ref = weakref.ref(providers)
    tree_ref = weakref.ref(tree)

    tree.close()
    del commands, providers, tree
    gc.collect()
    assert commands_ref() is not None
    assert providers_ref() is not None
    assert tree_ref() is not None

    catalog.close()
    gc.collect()
    assert commands_ref() is None
    assert providers_ref() is None
    assert tree_ref() is None


def test_binding_close_attempts_every_detach_and_becomes_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = VirtualClock()
    commands = CommandRegistry(EventEmitter(lambda: 1, clock, "binding-close"))
    catalog = OperationsPaletteCatalog(commands)
    palette = CommandPalette(WidgetConfig("binding-close"))
    filter_observers = palette.filter_property.observer_count
    binding = OperationsPaletteBinding(catalog, palette)
    observer_id = binding._filter_observer
    calls: list[str] = []
    remove_observer = Property.remove_observer
    set_pre_filtered = CommandPalette.set_model_pre_filtered
    set_model_refresh = CommandPalette.set_model_refresh

    def hostile_remove(
        selected: Property[Any], selected_observer_id: int
    ) -> bool:
        calls.append("observer")
        remove_observer(selected, selected_observer_id)
        raise RuntimeError("filter observer removal failed after cleanup")

    def hostile_pre_filtered(
        selected: CommandPalette, value: bool
    ) -> bool:
        calls.append("pre-filtered")
        set_pre_filtered(selected, value)
        raise RuntimeError("pre-filtered reset failed after cleanup")

    def hostile_refresh(
        selected: CommandPalette, refresh: Any
    ) -> None:
        calls.append("refresh")
        set_model_refresh(selected, refresh)
        raise RuntimeError("refresh reset failed after cleanup")

    monkeypatch.setattr(Property, "remove_observer", hostile_remove)
    monkeypatch.setattr(
        CommandPalette, "set_model_pre_filtered", hostile_pre_filtered
    )
    monkeypatch.setattr(CommandPalette, "set_model_refresh", hostile_refresh)

    with pytest.raises(
        BaseExceptionGroup, match="operations palette binding close failed"
    ) as caught:
        binding.close()

    assert [str(error) for error in caught.value.exceptions] == [
        "filter observer removal failed after cleanup",
        "pre-filtered reset failed after cleanup",
        "refresh reset failed after cleanup",
    ]
    assert calls == ["observer", "pre-filtered", "refresh"]
    assert palette.filter_property.observer_count == filter_observers
    assert not palette.model_pre_filtered
    assert palette._model_refresh is None
    assert binding._closed
    assert binding._filter_observer == 0
    assert binding._catalog is None
    assert binding._palette is None
    assert binding._context is None
    with pytest.raises(RuntimeError, match="binding is closed"):
        binding.refresh()

    binding.close()
    assert calls == ["observer", "pre-filtered", "refresh"]
    assert observer_id > 0
    catalog.close()


def test_binding_construction_preserves_original_error_before_cleanup_faults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = VirtualClock()
    commands = CommandRegistry(
        EventEmitter(lambda: 1, clock, "binding-construction")
    )
    catalog = OperationsPaletteCatalog(commands)
    palette = CommandPalette(WidgetConfig("binding-construction"))
    filter_observers = palette.filter_property.observer_count
    remove_observer = Property.remove_observer
    set_pre_filtered = CommandPalette.set_model_pre_filtered
    set_model_refresh = CommandPalette.set_model_refresh

    def unavailable_context() -> CommandContext:
        raise RuntimeError("context construction failed")

    def hostile_remove(
        selected: Property[Any], observer_id: int
    ) -> bool:
        remove_observer(selected, observer_id)
        raise RuntimeError("construction observer cleanup failed")

    def hostile_pre_filtered(
        selected: CommandPalette, value: bool
    ) -> bool:
        changed = set_pre_filtered(selected, value)
        if not value:
            raise RuntimeError("construction pre-filter cleanup failed")
        return changed

    def hostile_refresh(
        selected: CommandPalette, refresh: Any
    ) -> None:
        set_model_refresh(selected, refresh)
        if refresh is None:
            raise RuntimeError("construction refresh cleanup failed")

    monkeypatch.setattr(Property, "remove_observer", hostile_remove)
    monkeypatch.setattr(
        CommandPalette, "set_model_pre_filtered", hostile_pre_filtered
    )
    monkeypatch.setattr(CommandPalette, "set_model_refresh", hostile_refresh)

    with pytest.raises(
        BaseExceptionGroup,
        match="operations palette binding construction failed",
    ) as caught:
        OperationsPaletteBinding(catalog, palette, unavailable_context)

    assert [str(error) for error in caught.value.exceptions] == [
        "context construction failed",
        "construction observer cleanup failed",
        "construction pre-filter cleanup failed",
        "construction refresh cleanup failed",
    ]
    assert palette.filter_property.observer_count == filter_observers
    assert not palette.model_pre_filtered
    assert palette._model_refresh is None
    catalog.close()


def test_binding_construction_rolls_back_real_then_failing_initial_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = VirtualClock()
    commands = CommandRegistry(
        EventEmitter(lambda: 1, clock, "binding-initial-mode")
    )
    catalog = OperationsPaletteCatalog(commands)
    palette = CommandPalette(WidgetConfig("binding-initial-mode"))
    filter_observers = palette.filter_property.observer_count
    set_pre_filtered = CommandPalette.set_model_pre_filtered

    def hostile_initial_mode(
        selected: CommandPalette, value: bool
    ) -> bool:
        changed = set_pre_filtered(selected, value)
        if value:
            raise RuntimeError("initial mode failed after mutation")
        return changed

    monkeypatch.setattr(
        CommandPalette, "set_model_pre_filtered", hostile_initial_mode
    )

    with pytest.raises(RuntimeError, match="initial mode failed after mutation"):
        OperationsPaletteBinding(catalog, palette)

    assert palette.filter_property.observer_count == filter_observers
    assert not palette.model_pre_filtered
    assert palette._model_refresh is None
    catalog.close()


def test_binding_close_releases_catalog_palette_and_context_graph() -> None:
    class ContextProvider:
        def __call__(self) -> CommandContext:
            return CommandContext()

    clock = VirtualClock()
    commands = CommandRegistry(EventEmitter(lambda: 1, clock, "binding-retention"))
    catalog = OperationsPaletteCatalog(commands)
    palette = CommandPalette(WidgetConfig("binding-retention"))
    context = ContextProvider()
    binding = OperationsPaletteBinding(catalog, palette, context)
    catalog_ref = weakref.ref(catalog)
    palette_ref = weakref.ref(palette)
    context_ref = weakref.ref(context)

    del catalog, palette, context
    gc.collect()
    assert catalog_ref() is not None
    assert palette_ref() is not None
    assert context_ref() is not None

    binding.close()
    gc.collect()
    assert catalog_ref() is None
    assert palette_ref() is None
    assert context_ref() is None
    assert commands._observers == []
