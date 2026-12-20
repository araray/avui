"""Unicode 15.1 extended grapheme segmentation (AVUI-TXT-001)."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from ._unicode import scalar_text, ucd


@dataclass(frozen=True, slots=True)
class GraphemeCluster:
    byte_offset: int
    byte_length: int
    codepoint_offset: int
    codepoint_length: int


@dataclass(frozen=True, slots=True)
class _SegChar:
    grapheme_break: str
    indic_break: str
    extended_pictographic: bool


@lru_cache(maxsize=1024)
def _segment_properties(character: str) -> _SegChar:
    # Cache fixed Unicode properties for single scalars, not document strings.
    return _SegChar(
        ucd.grapheme_cluster_break(character),
        ucd.indic_conjunct_break(character),
        ucd.is_extended_pictographic(character),
    )


def _is_break_between(
    previous: _SegChar,
    current: _SegChar,
    ri_odd_before: bool,
    extended_pictographic_zwj: bool,
    indic_linker_seen: bool,
) -> bool:
    first = previous.grapheme_break
    second = current.grapheme_break
    if first == "CR" and second == "LF":  # GB3
        return False
    controls = {"Control", "CR", "LF"}
    if first in controls or second in controls:  # GB4 / GB5
        return True
    if first == "L" and second in {"L", "V", "LV", "LVT"}:  # GB6
        return False
    if first in {"LV", "V"} and second in {"V", "T"}:  # GB7
        return False
    if first in {"LVT", "T"} and second == "T":  # GB8
        return False
    if second in {"Extend", "ZWJ"}:  # GB9
        return False
    if second == "SpacingMark":  # GB9a
        return False
    if first == "Prepend":  # GB9b
        return False
    if indic_linker_seen and current.indic_break == "Consonant":
        return False  # GB9c
    if extended_pictographic_zwj and current.extended_pictographic:
        return False  # GB11
    if first == "Regional_Indicator" and second == "Regional_Indicator":
        return not ri_odd_before  # GB12 / GB13
    return True  # GB999


def _cluster_codepoint_ranges(text: str) -> tuple[tuple[int, int], ...]:
    scalar = scalar_text(text)
    if scalar.isascii() and "\r\n" not in scalar:
        # CRLF is the only multi-code-point grapheme made entirely of ASCII.
        return tuple((index, index + 1) for index in range(len(scalar)))
    characters = tuple(map(_segment_properties, scalar))
    if not characters:
        return ()

    ranges: list[tuple[int, int]] = []
    run_start = 0
    ri_run_odd = False
    extended_pictographic_seen = False
    previous_was_zwj_after_extended = False
    indic_consonant_seen = False
    indic_linker_seen = False

    for index, current in enumerate(characters):
        if index > 0 and _is_break_between(
            characters[index - 1],
            current,
            ri_run_odd,
            previous_was_zwj_after_extended,
            indic_linker_seen,
        ):
            ranges.append((run_start, index))
            run_start = index
            ri_run_odd = False
            indic_consonant_seen = False
            indic_linker_seen = False

        if current.grapheme_break == "Regional_Indicator":
            ri_run_odd = not ri_run_odd
        else:
            ri_run_odd = False

        indic = current.indic_break
        if indic == "Consonant":
            indic_consonant_seen = True
            indic_linker_seen = False
        elif indic == "Linker":
            if indic_consonant_seen:
                indic_linker_seen = True
        elif indic == "Extend":
            pass
        else:
            indic_consonant_seen = False
            indic_linker_seen = False

        if current.grapheme_break == "ZWJ":
            previous_was_zwj_after_extended = extended_pictographic_seen
        else:
            previous_was_zwj_after_extended = False
            if not (current.grapheme_break == "Extend" and extended_pictographic_seen):
                extended_pictographic_seen = current.extended_pictographic

    ranges.append((run_start, len(characters)))
    return tuple(ranges)


def grapheme_clusters(text: str) -> tuple[GraphemeCluster, ...]:
    scalar = scalar_text(text)
    byte_offsets = [0]
    for character in scalar:
        byte_offsets.append(byte_offsets[-1] + len(character.encode("utf-8")))
    return tuple(
        GraphemeCluster(
            byte_offsets[start],
            byte_offsets[end] - byte_offsets[start],
            start,
            end - start,
        )
        for start, end in _cluster_codepoint_ranges(scalar)
    )


def graphemes(text: str) -> tuple[str, ...]:
    scalar = scalar_text(text)
    if scalar.isascii() and "\r\n" not in scalar:
        return tuple(scalar)
    return tuple(scalar[start:end] for start, end in _cluster_codepoint_ranges(scalar))


def grapheme_count(text: str) -> int:
    if type(text) is str and text.isascii():
        return len(text) - text.count("\r\n")
    return len(_cluster_codepoint_ranges(text))
