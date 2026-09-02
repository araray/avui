"""Stable backend-neutral key naming (AVUI-EVT-004/005)."""

from __future__ import annotations

from dataclasses import dataclass
import string
from collections.abc import Iterable

from avui.errors import ValidationError

MODIFIER_ORDER = ("ctrl", "alt", "shift", "meta")
_NAMED_KEYS = (
    "Space",
    "Tab",
    "Enter",
    "Esc",
    "Backspace",
    "Delete",
    "Insert",
    "Home",
    "End",
    "PageUp",
    "PageDown",
    "Up",
    "Down",
    "Left",
    "Right",
    "Spacebar",
)


class KeyError(ValidationError):
    """Malformed, unknown, or unsupported key/chord spelling."""


def is_known_key_base(base: str) -> bool:
    if not isinstance(base, str) or not base:
        return False
    if len(base) == 1:
        return base in string.printable and "!" <= base <= "~"
    folded = base.lower()
    if folded.startswith("f") and folded[1:].isdigit():
        return 1 <= int(folded[1:]) <= 24
    return any(folded == name.lower() for name in _NAMED_KEYS)


def normalize_key_base(base: str) -> str:
    if not isinstance(base, str) or not is_known_key_base(base):
        raise KeyError(f"avui.input key: unknown key name {base!r}")
    if len(base) == 1:
        return base.upper() if "a" <= base <= "z" else base
    folded = base.lower()
    if folded.startswith("f") and folded[1:].isdigit():
        return "F" + folded[1:]
    for name in _NAMED_KEYS:
        if folded == name.lower():
            return "Space" if name == "Spacebar" else name
    raise KeyError(f"avui.input key: unknown key name {base!r}")


@dataclass(frozen=True, slots=True)
class KeyChord:
    base: str
    modifiers: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        canonical = normalize_key_base(self.base)
        normalized = tuple(sorted(set(self.modifiers)))
        if any(modifier not in MODIFIER_ORDER for modifier in normalized):
            raise KeyError(
                "avui.input key: modifier must be in {shift, ctrl, alt, meta}"
            )
        object.__setattr__(self, "base", canonical)
        object.__setattr__(self, "modifiers", normalized)

    @property
    def canonical(self) -> str:
        ordered = [
            modifier.title()
            for modifier in MODIFIER_ORDER
            if modifier in self.modifiers
        ]
        ordered.append(self.base)
        return "+".join(ordered)

    def __str__(self) -> str:
        return self.canonical


def make_chord(base: str, modifiers: Iterable[str] = ()) -> KeyChord:
    if isinstance(modifiers, str):
        raise TypeError("key modifiers must be an iterable of modifier names")
    normalized: list[str] = []
    for modifier in modifiers:
        if not isinstance(modifier, str):
            raise TypeError("key modifier names must be strings")
        folded = modifier.lower()
        if folded not in MODIFIER_ORDER:
            raise KeyError(
                f"avui.input key: modifier {folded!r} is not in "
                "{shift, ctrl, alt, meta}"
            )
        normalized.append(folded)
    return KeyChord(normalize_key_base(base), tuple(normalized))


def parse_key_chord(text: str) -> KeyChord:
    if not isinstance(text, str):
        raise TypeError("key chord spelling must be a string")
    if not text:
        raise KeyError("avui.input key: empty chord")
    modifiers: list[str] = []
    position = 0
    while True:
        plus = text.find("+", position)
        if plus < 0:
            base = text[position:]
            break
        if plus == len(text) - 1:
            if plus > position:
                modifiers.append(text[position:plus])
            base = "+"
            break
        modifiers.append(text[position:plus])
        position = plus + 1
    return make_chord(base, modifiers)
