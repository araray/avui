"""Declarative command alias and keymap runtime construction."""

from __future__ import annotations

from copy import deepcopy
import gc
from pathlib import Path
import weakref

import pytest

from avui.commands import (
    CommandContext,
    CommandExposureKind,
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
from avui.tags import TypeRegistry


EXAMPLES = Path(__file__).parents[2] / "examples"

# Plugin-backed documents register their provider/widget types through a
# plugin (loaded by their own app tests with the plugin path); they are
# not standalone-validatable and are skipped here by name.
PLUGIN_BACKED = {"reference/hybrid_application/shell.yaml"}
FIXTURE_DOCS = {"trust-command.yaml"}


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
        relative = path.relative_to(EXAMPLES).as_posix()  # skip sets are posix-spelled
        if relative in PLUGIN_BACKED or path.name in FIXTURE_DOCS:
            continue
        plan = plan_at(path)
        application = Application(plan.value["application"]["id"], VirtualClock())
        commands, keymap, services = command_services(application, plan)
        # This test constructs alias graphs without mounting the views. Supply
        # the two targets normally registered by the host and BooleanControl.
        assert commands.register_command("view.next", "Activate next View")
        assert commands.register_command("form.toggle", "Toggle form value")
        graph = instantiate_command_graph(plan, services)

        assert graph.command_order == tuple(plan.value["command_order"])
        assert commands.is_alias("quit")
        selected = keymap.effective(parse_key_chord("Ctrl+X"), KeyContext())
        assert selected is not None and selected.command == "quit"

        graph.close()
        assert not commands.is_alias("quit")
        selected = keymap.effective(parse_key_chord("Ctrl+X"), KeyContext())
        assert selected is None


@pytest.mark.parametrize("expression", ["ticket,gate", ".ticket.gate", "#embarcar"])
def test_focused_gate_is_inactive_on_the_bike(expression: str) -> None:
    plan = plan_at(EXAMPLES / "declarative/studio/travessia.yaml")
    plan.value["declarations"]["keymaps"][2]["when"] = expression
    application = Application(plan.value["application"]["id"], VirtualClock())
    commands, keymap, services = command_services(application, plan)
    assert commands.register_command("view.next", "Activate next View")
    assert commands.register_command("form.toggle", "Toggle form value")
    graph = instantiate_command_graph(plan, services)
    try:
        assert services.widgets is not None
        for widget_id in ("embarcar", "bike"):
            widget = services.widgets.find(widget_id)
            assert widget is not None
            binding = keymap.effective(parse_key_chord("Ctrl+G"), KeyContext(focused=widget))
            if widget_id == "embarcar":
                assert binding is not None and binding.command == "cross"
            else:
                assert binding is None
    finally:
        graph.close()


def test_widget_target_alias_resolves_the_live_widget() -> None:
    plan = plan_at(EXAMPLES / "hello.yaml")
    plan.value["declarations"]["commands"]["quit"] = {
        "command": "command:app.quit",
        "args": {"widget": "widget:quit"},
        "agent": {"exposure": "provider", "provider": "provider:jobs"},
        "capabilities": ["process.execute"],
    }
    application = Application("com.example.commands", VirtualClock())
    commands, _keymap, services = command_services(application, plan)
    graph = instantiate_command_graph(plan, services)
    metadata = commands.alias_metadata("quit")
    assert metadata is not None
    assert metadata.exposure.kind is CommandExposureKind.PROVIDER
    assert metadata.exposure.provider_id == "jobs"
    assert metadata.capabilities == ("process.execute",)

    observed: list[object] = []
    commands.add_handler(
        "app.quit",
        HandlerTier.APPLICATION,
        "",
        None,
        lambda context: observed.append(context.target) or CommandResult.completed(),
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


def test_close_removes_every_keymap_and_alias_after_hostile_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = ConstructionPlan(deepcopy(plan_at(EXAMPLES / "hello.yaml").value))
    plan.value["declarations"]["commands"]["inspect"] = {"command": "command:app.quit"}
    plan.value["command_order"].append("inspect")
    plan.value["declarations"]["keymaps"].append(
        {"key": "Ctrl+Y", "command": "command:inspect"}
    )
    application = Application("com.example.hostile-command-close", VirtualClock())
    commands, keymap, services = command_services(application, plan)
    graph = instantiate_command_graph(plan, services)
    binding_ids = graph.keymap_bindings
    remove_binding = keymap.remove_binding
    remove_alias = commands.remove_alias
    calls: list[str] = []

    def hostile_binding(identifier: int) -> bool:
        calls.append(f"binding:{identifier}")
        removed = remove_binding(identifier)
        if identifier == binding_ids[-1]:
            raise RuntimeError("keymap cleanup failed")
        return removed

    def hostile_alias(identifier: str) -> bool:
        calls.append(f"alias:{identifier}")
        removed = remove_alias(identifier)
        if identifier == "inspect":
            raise ValueError("alias cleanup failed")
        return removed

    monkeypatch.setattr(keymap, "remove_binding", hostile_binding)
    monkeypatch.setattr(commands, "remove_alias", hostile_alias)

    with pytest.raises(BaseExceptionGroup) as caught:
        graph.close()

    assert [str(error) for error in caught.value.exceptions] == [
        "keymap cleanup failed",
        "alias cleanup failed",
    ]
    assert calls == [
        f"binding:{binding_ids[-1]}",
        f"binding:{binding_ids[0]}",
        "alias:inspect",
        "alias:quit",
    ]
    assert graph.closed
    assert graph._services is None
    assert not commands.is_alias("quit")
    assert not commands.is_alias("inspect")
    assert keymap.effective(parse_key_chord("Ctrl+X"), KeyContext()) is None
    assert keymap.effective(parse_key_chord("Ctrl+Y"), KeyContext()) is None
    graph.close()


def test_closed_command_graph_releases_its_complete_service_bundle() -> None:
    class DiagnosticOwner:
        def diagnose(self, _message: str) -> None:
            return None

    plan = plan_at(EXAMPLES / "hello.yaml")
    application = Application("released-command-graph", VirtualClock())
    commands, keymap, created_services = command_services(application, plan)
    forest = created_services.widgets
    assert forest is not None
    tag_types = TypeRegistry()
    owner = DiagnosticOwner()
    services = RuntimeCommandServices(
        commands,
        keymap,
        forest,
        tag_types,
        owner.diagnose,
    )
    del created_services
    graph = instantiate_command_graph(plan, services)

    application_ref = weakref.ref(application)
    commands_ref = weakref.ref(commands)
    keymap_ref = weakref.ref(keymap)
    forest_ref = weakref.ref(forest)
    tag_types_ref = weakref.ref(tag_types)
    owner_ref = weakref.ref(owner)
    graph.close()

    assert graph.closed
    assert graph._services is None
    assert graph.keymap_bindings == ()
    with pytest.raises(CommandConstructionError, match="services after graph close"):
        _ = graph.services
    graph.close()
    forest.close()

    del application
    del commands
    del keymap
    del forest
    del tag_types
    del owner
    del services
    gc.collect()
    assert application_ref() is None
    assert commands_ref() is None
    assert keymap_ref() is None
    assert forest_ref() is None
    assert tag_types_ref() is None
    assert owner_ref() is None


def test_construction_preserves_keymap_and_cleanup_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = ConstructionPlan(deepcopy(plan_at(EXAMPLES / "hello.yaml").value))
    plan.value["declarations"]["keymaps"].append(
        {"key": "F10", "command": "command:quit"}
    )
    application = Application("com.example.command-unwind", VirtualClock())
    commands, keymap, services = command_services(application, plan)
    remove_binding = keymap.remove_binding

    def hostile_binding(identifier: int) -> bool:
        remove_binding(identifier)
        raise RuntimeError("construction keymap cleanup failed")

    monkeypatch.setattr(keymap, "remove_binding", hostile_binding)

    with pytest.raises(BaseExceptionGroup) as caught:
        instantiate_command_graph(plan, services)

    assert isinstance(caught.value.exceptions[0], CommandConstructionError)
    assert "emergency" in str(caught.value.exceptions[0])
    assert isinstance(caught.value.exceptions[1], RuntimeError)
    assert "construction keymap cleanup failed" in str(caught.value.exceptions[1])
    assert not commands.is_alias("quit")
    assert keymap.effective(parse_key_chord("Ctrl+X"), KeyContext()) is None
