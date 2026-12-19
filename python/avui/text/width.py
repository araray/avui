"""Pinned Unicode 15.1 display widths (AVUI-TXT-001/003)."""

from __future__ import annotations

from dataclasses import dataclass, replace

from ._unicode import scalar_text, ucd
from .grapheme import _cluster_codepoint_ranges, graphemes
from .utf8 import REPLACEMENT_CHAR, DecodeStatus, decode_one

_VS15 = "\ufe0e"
_VS16 = "\ufe0f"


@dataclass(frozen=True, slots=True)
class TextPolicy:
    utf8: bool = True
    emoji_wide: bool = True
    ambiguous_wide: bool = False
    ascii_only: bool = False


@dataclass(frozen=True, slots=True)
class GraphemeSpan:
    """One grapheme cluster: byte range into the source plus display width."""

    byte_offset: int
    byte_length: int
    width: int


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


def grapheme_spans(
    value: str | bytes, policy: TextPolicy | None = None
) -> tuple[GraphemeSpan, ...]:
    """Grapheme clusters of raw UTF-8 bytes with byte spans and widths.

    One :class:`GraphemeSpan` per extended grapheme cluster, carrying the
    cluster's byte range into the source and its display width — the single
    record callers need to validate display width (sum the widths, compare
    :func:`text_width`) and fold at cluster boundaries (cut at a span
    edge). ``str`` input is UTF-8 encoded first (lone surrogates become
    U+FFFD, matching :func:`grapheme_clusters`); ill-formed byte
    sequences become one U+FFFD cluster per maximal subpart, spanning the
    subpart's bytes and measuring one cell.
    """

    selected = policy or TextPolicy()
    data = value if isinstance(value, bytes) else scalar_text(value).encode("utf-8")
    characters: list[str] = []
    byte_lengths: list[int] = []
    position = 0
    while position < len(data):
        result = decode_one(data, position)
        if result.status is DecodeStatus.OK:
            characters.append(chr(result.code_point))
            byte_lengths.append(result.length)
            position += result.length
        else:
            consumed = result.length if result.status is DecodeStatus.INVALID else 1
            characters.append(REPLACEMENT_CHAR)
            byte_lengths.append(consumed)
            position += consumed
    scalar = "".join(characters)
    starts = [0]
    for length in byte_lengths:
        starts.append(starts[-1] + length)
    return tuple(
        GraphemeSpan(
            starts[start],
            starts[end] - starts[start],
            grapheme_width(scalar[start:end], selected),
        )
        for start, end in _cluster_codepoint_ranges(scalar)
    )
