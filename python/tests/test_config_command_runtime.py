"""Declarative command alias and keymap runtime construction."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest

from avui.commands import (
    CommandContext,
    CommandRegistry,
    CommandResult,
    HandlerTier,
    KeyContext,
    Keymap,
)
from avui.config import (
    CommandConstructionError,
    ConstructionPlan,
    RuntimeCommandServices,
    instantiate_command_graph,
    instantiate_model_graph,
    instantiate_widget_forest,
    load_fully_validated_app,
)
from avui.input import parse_key_chord
from avui.runtime import Application, EventEmitter, VirtualClock


EXAMPLES = Path(__file__).parents[2] / "examples"


def plan_at(path: Path) -> ConstructionPlan:
    result = load_fully_validated_app(path)
    assert result.ok and result.plan is not None
    return result.plan


def command_services(
    application: Application, plan: ConstructionPlan
) -> tuple[CommandRegistry, Keymap, RuntimeCommandServices]:
    commands = CommandRegistry(
        EventEmitter(application.next_sequence, application.clock, "config:commands")
    )
    assert commands.register_command("app.quit", "Quit")
    keymap = Keymap()
    models = instantiate_model_graph(plan, application)
    forest = instantiate_widget_forest(plan, models=models.registry)
    return commands, keymap, RuntimeCommandServices(commands, keymap, forest)


def test_constructs_aliases_and_keymaps_for_every_example() -> None:
    for path in sorted(EXAMPLES.glob("**/*.yaml")):
        plan = plan_at(path)
        application = Application(plan.value["application"]["id"], VirtualClock())
        commands, keymap, services = command_services(application, plan)
        graph = instantiate_command_graph(plan, services)

        assert graph.command_order == tuple(plan.value["command_order"])
        assert commands.is_alias("quit")
        selected = keymap.effective(parse_key_chord("Ctrl+X"), KeyContext())
        assert selected is not None and selected.command == "quit"

        graph.close()
        assert not commands.is_alias("quit")
        selected = keymap.effective(parse_key_chord("Ctrl+X"), KeyContext())
        assert selected is None


def test_widget_target_alias_resolves_the_live_widget() -> None:
    plan = plan_at(EXAMPLES / "hello.yaml")
    plan.value["declarations"]["commands"]["quit"] = {
        "command": "command:app.quit",
        "args": {"widget": "widget:quit"},
    }
    application = Application("com.example.commands", VirtualClock())
    commands, _keymap, services = command_services(application, plan)
    graph = instantiate_command_graph(plan, services)

    observed: list[object] = []
    commands.add_handler(
        "app.quit",
        HandlerTier.APPLICATION,
        "",
        None,
        lambda context: (
            observed.append(context.target) or CommandResult.completed()
        ),
    )
    commands.invoke("quit", None, CommandContext())
    assert observed == [services.widgets.find("quit")]
    graph.close()


def test_rejects_missing_alias_order_and_reserved_emergency_key() -> None:
    source = plan_at(EXAMPLES / "hello.yaml")
    incomplete = ConstructionPlan(deepcopy(source.value))
    incomplete.value["command_order"] = []
    application = Application("com.example.invalid", VirtualClock())
    _commands, _keymap, services = command_services(application, incomplete)
    with pytest.raises(CommandConstructionError, match="absent from command_order"):
        instantiate_command_graph(incomplete, services)

    reserved = ConstructionPlan(deepcopy(source.value))
    reserved.value["declarations"]["keymaps"][0]["key"] = "F10"
    _commands, _keymap, services = command_services(application, reserved)
    with pytest.raises(CommandConstructionError, match="emergency"):
        instantiate_command_graph(reserved, services)
