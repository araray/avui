"""Cross-object operations catalog conformance tests."""

from __future__ import annotations

from typing import Any

import pytest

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
from avui.widget import WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import CommandPalette, Label
from avui.widgets.operations_palette import (
    OperationsPaletteBinding,
    OperationsPaletteCatalog,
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

    def unavailable_context() -> CommandContext:
        raise RuntimeError("context unavailable")

    with pytest.raises(RuntimeError, match="context unavailable"):
        OperationsPaletteBinding(catalog, failed_palette, unavailable_context)
    assert not failed_palette.model_pre_filtered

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
