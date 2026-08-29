"""Pinned Unicode 15.1 display widths (AVUI-TXT-001/003)."""

from __future__ import annotations

from dataclasses import dataclass, replace

from ._unicode import ucd
from .grapheme import graphemes

_VS15 = "\ufe0e"
_VS16 = "\ufe0f"


@dataclass(frozen=True, slots=True)
class TextPolicy:
    utf8: bool = True
    emoji_wide: bool = True
    ambiguous_wide: bool = False
    ascii_only: bool = False


def code_point_width(character: str | int, policy: TextPolicy | None = None) -> int:
    selected = policy or TextPolicy()
    codepoint = character if isinstance(character, int) else ord(character)
    if not 0 <= codepoint <= 0x10FFFF or 0xD800 <= codepoint <= 0xDFFF:
        codepoint = 0xFFFD
    scalar = chr(codepoint)
    if codepoint < 0x80:
        return 0 if ucd.category(scalar) == "Cc" else 1
    if not selected.utf8 or selected.ascii_only:
        return 1
    category = ucd.category(scalar)
    if category in {"Mn", "Me", "Cf", "Cc"}:
        return 0
    if ucd.is_extended_pictographic(scalar) or ucd.is_emoji_presentation(scalar):
        if selected.emoji_wide:
            return 2
        return (
            2 if selected.ambiguous_wide and ucd.east_asian_width(scalar) == "A" else 1
        )
    east_asian_width = ucd.east_asian_width(scalar)
    if east_asian_width in {"W", "F"}:
        return 2
    if east_asian_width == "A":
        return 2 if selected.ambiguous_wide else 1
    return 1


def grapheme_width(cluster: str, policy: TextPolicy | None = None) -> int:
    selected = policy or TextPolicy()
    has_vs15 = _VS15 in cluster
    has_vs16 = _VS16 in cluster
    effective = replace(selected, emoji_wide=False) if has_vs15 else selected
    width = max(
        (code_point_width(character, effective) for character in cluster), default=0
    )
    if (
        has_vs16
        and not has_vs15
        and selected.emoji_wide
        and selected.utf8
        and not selected.ascii_only
        and width > 0
    ):
        return 2
    return width


def text_width(text: str, policy: TextPolicy | None = None) -> int:
    selected = policy or TextPolicy()
    return sum(grapheme_width(cluster, selected) for cluster in graphemes(text))
