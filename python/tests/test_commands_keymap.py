from __future__ import annotations

from dataclasses import dataclass, fields

from avui.commands import (
    KeyBinding,
    KeyContext,
    Keymap,
    KeymapLayer,
)
from avui.input import parse_key_chord


@dataclass
class Node:
    identifier: str
    parent: Node | None = None


def binding(
    layer: KeymapLayer,
    chord: str,
    scope: str,
    command: str,
    provenance: str,
) -> KeyBinding:
    return KeyBinding(
        layer,
        parse_key_chord(chord),
        scope=scope,
        command=command,
        provenance=provenance,
    )


def context() -> KeyContext:
    root = Node("root")
    panel = Node("panel", root)
    return KeyContext("main", "main", Node("editor", panel))


def test_keymap_layer_scope_and_predicate_resolution() -> None:
    keymap = Keymap()
    assert keymap.add_binding(
        binding(KeymapLayer.FRAMEWORK, "Ctrl+S", "", "file.save", "framework")
    )
    assert keymap.add_binding(
        binding(KeymapLayer.APPLICATION, "Ctrl+S", "", "app.save", "app")
    )
    assert keymap.add_binding(
        binding(KeymapLayer.VIEW, "Ctrl+S", "main", "view.save", "view")
    )
    assert keymap.add_binding(
        binding(KeymapLayer.WIDGET, "Ctrl+S", "panel", "panel.save", "code")
    )
    selected = keymap.effective(parse_key_chord("Ctrl+S"), context())
    assert selected is not None and selected.command == "panel.save"

    override = binding(KeymapLayer.USER_OVERRIDE, "Ctrl+S", "", "user.save", "user")
    override = KeyBinding(
        override.layer,
        override.chord,
        command=override.command,
        provenance=override.provenance,
        when=lambda current: current.view_id == "other",
    )
    assert keymap.add_binding(override)
    selected = keymap.effective(parse_key_chord("Ctrl+S"), context())
    assert selected is not None and selected.command == "panel.save"
    selected = keymap.effective(
        parse_key_chord("Ctrl+S"), KeyContext("other", "other", context().focused)
    )
    assert selected is not None and selected.command == "user.save"


def test_control_z_defaults_to_managed_application_suspension() -> None:
    selected = Keymap().effective(parse_key_chord("Ctrl+Z"), context())
    assert selected is not None
    assert selected.layer is KeymapLayer.FRAMEWORK
    assert selected.command == "app.suspend"
    assert selected.provenance == "avui:default"


def test_control_tab_defaults_to_semantic_view_switching() -> None:
    keymap = Keymap()
    for chord, command in (
        ("Ctrl+Tab", "view.next"),
        ("Ctrl+Shift+Tab", "view.previous"),
    ):
        selected = keymap.effective(parse_key_chord(chord), context())
        assert selected is not None
        assert selected.layer is KeymapLayer.FRAMEWORK
        assert selected.command == command
        assert selected.provenance == "avui:default"


def test_interrupt_quit_and_diagnostics_defaults_are_rebindable() -> None:
    keymap = Keymap()
    for chord, command in (
        ("Ctrl+C", "app.interrupt"),
        ("Ctrl+Q", "app.quit"),
        ("Ctrl+\\", "app.diagnostics_dump"),
        ("Ctrl+Z", "app.suspend"),
    ):
        selected = keymap.effective(parse_key_chord(chord), context())
        assert selected is not None
        assert selected.command == command
        assert selected.provenance == "avui:default"

    assert keymap.add_binding(
        binding(KeymapLayer.USER_OVERRIDE, "Ctrl+Q", "", "user.quit", "user")
    )
    assert keymap.add_binding(
        binding(
            KeymapLayer.USER_OVERRIDE,
            "Ctrl+\\",
            "",
            "user.force",
            "user",
        )
    )
    selected = keymap.effective(parse_key_chord("Ctrl+Q"), context())
    assert selected is not None and selected.command == "user.quit"
    selected = keymap.effective(parse_key_chord("Ctrl+\\"), context())
    assert selected is not None and selected.command == "user.force"


# Covers AVUI-AGT-017: chords rebind through the keymap layers with
# conflict diagnostics, and the F10/F12 fallbacks stay reserved.
def test_keymap_conflicts_exclusive_rows_tracking_and_emergencies() -> None:
    keymap = Keymap()
    first = binding(
        KeymapLayer.APPLICATION, "Ctrl+E", "", "app.enabled", "enabled.yaml"
    )
    first = KeyBinding(
        first.layer,
        first.chord,
        command=first.command,
        provenance=first.provenance,
        exclusive_dimension="enablement",
        exclusive_value="enabled",
    )
    first_id = keymap.add_binding_tracked(first)
    assert first_id is not None
    second = KeyBinding(
        first.layer,
        first.chord,
        command="app.disabled",
        provenance="disabled.yaml",
        exclusive_dimension="enablement",
        exclusive_value="disabled",
        when=lambda _context: False,
    )
    second_id = keymap.add_binding_tracked(second)
    assert second_id is not None and not keymap.conflicts

    conflict = binding(KeymapLayer.APPLICATION, "Ctrl+E", "", "app.other", "other.yaml")
    assert not keymap.add_binding(conflict)
    assert len(keymap.conflicts) == 1
    assert "AVUI-CMD-004" in keymap.conflicts[0].message
    assert keymap.remove_binding(first_id)
    assert keymap.remove_binding(second_id)
    assert not keymap.remove_binding(second_id)

    for chord, command in (
        ("F10", "app.quit"),
        ("F12", "app.diagnostics_dump"),
    ):
        parsed = parse_key_chord(chord)
        assert Keymap.is_emergency(parsed)
        assert not keymap.add_binding(
            binding(KeymapLayer.USER_OVERRIDE, chord, "", "user.remap", "user")
        )
        selected = keymap.effective(parsed, context())
        assert selected is not None and selected.command == command

    assert not Keymap.is_emergency(parse_key_chord("Ctrl+Q"))
    assert not Keymap.is_emergency(parse_key_chord("Ctrl+\\"))


def test_widget_layer_first_scope_match_wins_within_layer() -> None:
    keymap = Keymap()
    assert keymap.add_binding(
        binding(KeymapLayer.WIDGET, "Ctrl+B", "panel", "panel.toggle_bold", "code")
    )
    # Both scopes sit on the focused editor's ancestor chain; the first
    # registered scope match inside the layer wins (AVUI-CMD-011).
    assert keymap.add_binding(
        binding(KeymapLayer.WIDGET, "Ctrl+B", "editor", "editor.bold", "code")
    )
    selected = keymap.effective(parse_key_chord("Ctrl+B"), context())
    assert selected is not None and selected.command == "panel.toggle_bold"

    # A scope outside the focused chain never matches.
    assert keymap.add_binding(
        binding(KeymapLayer.WIDGET, "Ctrl+B", "statusbar", "status.toggle", "code")
    )
    selected = keymap.effective(parse_key_chord("Ctrl+B"), context())
    assert selected is not None and selected.command == "panel.toggle_bold"


def test_bindings_carry_no_priority_or_bypass_lane() -> None:
    field_names = {item.name for item in fields(KeyBinding)}
    assert "priority" not in field_names
    assert "bypass" not in field_names
    assert not [
        name for name in dir(Keymap) if "priority" in name or "bypass" in name
    ]
