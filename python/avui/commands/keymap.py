"""Layered two-phase keymap resolution (AVUI-CMD-003/004, AVUI-FOC-009)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from enum import IntEnum
from typing import Protocol

from avui.input import KeyChord, make_chord


class KeyNode(Protocol):
    @property
    def identifier(self) -> str: ...

    @property
    def parent(self) -> KeyNode | None: ...


@dataclass(frozen=True, slots=True)
class KeyContext:
    view_id: str = ""
    scope_id: str = ""
    focused: KeyNode | None = None
    # AVUI-FOC-009: true while a modal scope is topmost (TRAPPED); layers
    # below MODAL_SCOPE then never contribute — the trap consumes instead.
    trapped: bool = False


ContextPredicate = Callable[[KeyContext], bool]
KeyAction = Callable[[KeyContext], bool]


class KeymapLayer(IntEnum):
    FRAMEWORK = 0
    APPLICATION = 1
    VIEW = 2
    MODAL_SCOPE = 3
    WIDGET = 4
    USER_OVERRIDE = 5

    @property
    def label(self) -> str:
        return {
            KeymapLayer.FRAMEWORK: "framework",
            KeymapLayer.APPLICATION: "application",
            KeymapLayer.VIEW: "view",
            KeymapLayer.MODAL_SCOPE: "modal/scope",
            KeymapLayer.WIDGET: "widget",
            KeymapLayer.USER_OVERRIDE: "user",
        }[self]


@dataclass(frozen=True, slots=True)
class KeyBinding:
    layer: KeymapLayer
    chord: KeyChord
    scope: str = ""
    command: str = ""
    action: KeyAction | None = None
    when: ContextPredicate | None = None
    provenance: str = ""
    exclusive_dimension: str = ""
    exclusive_value: str = ""
    registration_id: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.layer, KeymapLayer):
            raise TypeError("key binding layer must be a KeymapLayer")
        if not isinstance(self.chord, KeyChord):
            raise TypeError("key binding chord must be a KeyChord")
        for name in (
            "scope",
            "command",
            "provenance",
            "exclusive_dimension",
            "exclusive_value",
        ):
            if not isinstance(getattr(self, name), str):
                raise TypeError(f"key binding {name} must be a string")
        if self.action is not None and not callable(self.action):
            raise TypeError("key binding action must be callable or None")
        if self.when is not None and not callable(self.when):
            raise TypeError("key binding predicate must be callable or None")


@dataclass(frozen=True, slots=True)
class KeymapConflict:
    chord: str
    layer: KeymapLayer
    scope: str
    first_provenance: str
    second_provenance: str

    @property
    def message(self) -> str:
        return (
            f"keymap conflict (AVUI-CMD-004): chord {self.chord!r} bound "
            f"twice in layer {self.layer.label!r} scope {self.scope!r} "
            f"(first: {self.first_provenance}, second: "
            f"{self.second_provenance})"
        )


_EMERGENCY_BINDINGS = (
    KeyBinding(
        KeymapLayer.FRAMEWORK,
        make_chord("F10"),
        command="app.quit",
        provenance="avui:emergency",
    ),
    KeyBinding(
        KeymapLayer.FRAMEWORK,
        make_chord("F12"),
        command="app.diagnostics_dump",
        provenance="avui:emergency",
    ),
)


class Keymap:
    def __init__(self) -> None:
        self._bindings: list[KeyBinding] = []
        self._conflicts: list[KeymapConflict] = []
        self._next_registration_id = 1
        for chord, command in (
            (make_chord("C", ("ctrl",)), "app.interrupt"),
            (make_chord("Q", ("ctrl",)), "app.quit"),
            (make_chord("\\", ("ctrl",)), "app.diagnostics_dump"),
            (make_chord("Z", ("ctrl",)), "app.suspend"),
            (make_chord("Tab", ("ctrl",)), "view.next"),
            (make_chord("Tab", ("ctrl", "shift")), "view.previous"),
            # Framework-wide focus traversal (AVUI-FOC-003; ADR owner
            # decision 2026-09-28 "implement"): plain Tab/Shift+Tab move
            # focus in traversal order as a shadowable framework default.
            (make_chord("Tab"), "focus.next"),
            (make_chord("Tab", ("shift",)), "focus.previous"),
        ):
            self.add_binding(
                KeyBinding(
                    KeymapLayer.FRAMEWORK,
                    chord,
                    command=command,
                    provenance="avui:default",
                )
            )

    @staticmethod
    def emergency_bindings() -> tuple[KeyBinding, ...]:
        return _EMERGENCY_BINDINGS

    @staticmethod
    def is_emergency(chord: KeyChord) -> bool:
        if not isinstance(chord, KeyChord):
            raise TypeError("emergency lookup requires a KeyChord")
        return any(binding.chord == chord for binding in _EMERGENCY_BINDINGS)

    @property
    def bindings(self) -> Sequence[KeyBinding]:
        return tuple(self._bindings)

    @property
    def conflicts(self) -> Sequence[KeymapConflict]:
        return tuple(self._conflicts)

    def add_binding_tracked(self, binding: KeyBinding) -> int | None:
        if not isinstance(binding, KeyBinding):
            raise TypeError("keymap requires a KeyBinding")
        if self.is_emergency(binding.chord):
            return None
        for existing in self._bindings:
            if (
                existing.chord == binding.chord
                and existing.layer is binding.layer
                and existing.scope == binding.scope
            ):
                mutually_exclusive = (
                    bool(existing.exclusive_dimension)
                    and existing.exclusive_dimension == binding.exclusive_dimension
                    and existing.exclusive_value != binding.exclusive_value
                )
                if mutually_exclusive:
                    continue
                self._conflicts.append(
                    KeymapConflict(
                        binding.chord.canonical,
                        binding.layer,
                        binding.scope,
                        existing.provenance,
                        binding.provenance,
                    )
                )
                return None
        registration_id = self._next_registration_id
        self._next_registration_id += 1
        self._bindings.append(replace(binding, registration_id=registration_id))
        return registration_id

    def add_binding(self, binding: KeyBinding) -> bool:
        return self.add_binding_tracked(binding) is not None

    def remove_binding(self, registration_id: int) -> bool:
        if type(registration_id) is not int:
            raise TypeError("key binding registration ID must be an int")
        for index, binding in enumerate(self._bindings):
            if binding.registration_id == registration_id:
                del self._bindings[index]
                return True
        return False

    @staticmethod
    def _widget_chain_matches(scope: str, focused: KeyNode | None) -> bool:
        current = focused
        while current is not None:
            if current.identifier == scope:
                return True
            current = current.parent
        return False

    def _scope_matches(self, binding: KeyBinding, context: KeyContext) -> bool:
        if (
            binding.layer
            in {
                KeymapLayer.FRAMEWORK,
                KeymapLayer.APPLICATION,
                KeymapLayer.USER_OVERRIDE,
            }
            and not binding.scope
        ):
            return True
        if binding.layer is KeymapLayer.VIEW:
            return binding.scope == context.view_id
        if binding.layer is KeymapLayer.MODAL_SCOPE:
            return binding.scope == context.scope_id
        if binding.layer is KeymapLayer.WIDGET:
            return self._widget_chain_matches(binding.scope, context.focused)
        if binding.layer is KeymapLayer.USER_OVERRIDE:
            return binding.scope in {
                context.view_id,
                context.scope_id,
            } or self._widget_chain_matches(binding.scope, context.focused)
        return not binding.scope

    def effective(self, chord: KeyChord, context: KeyContext) -> KeyBinding | None:
        if not isinstance(chord, KeyChord):
            raise TypeError("keymap lookup requires a KeyChord")
        if not isinstance(context, KeyContext):
            raise TypeError("keymap lookup requires a KeyContext")
        for binding in _EMERGENCY_BINDINGS:
            if binding.chord == chord:
                return binding
        for layer in reversed(tuple(KeymapLayer)):
            # AVUI-FOC-009: while a modal trap is engaged, no binding
            # below MODAL_SCOPE may contribute — the trap consumes the key
            # instead. The layers are walked most-specific first, so the
            # remaining order is entirely below the trap boundary.
            if context.trapped and layer < KeymapLayer.MODAL_SCOPE:
                break
            for binding in self._bindings:
                if binding.layer is not layer or binding.chord != chord:
                    continue
                if not self._scope_matches(binding, context):
                    continue
                if binding.when is not None and not binding.when(context):
                    continue
                return binding
        return None
