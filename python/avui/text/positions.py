"""Explicit byte/code-point/grapheme/cell index conversions."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Generic, TypeVar

from ._unicode import scalar_text
from .grapheme import grapheme_clusters
from .width import TextPolicy, grapheme_width


@dataclass(frozen=True, slots=True)
class ByteIndex:
    value: int = 0


@dataclass(frozen=True, slots=True)
class CodePointIndex:
    value: int = 0


@dataclass(frozen=True, slots=True)
class GraphemeIndex:
    value: int = 0


@dataclass(frozen=True, slots=True)
class CellIndex:
    value: int = 0


class PositionError(str, Enum):
    NONE = "none"
    OUT_OF_RANGE = "out-of-range"
    MID_CODE_POINT = "mid-code-point"
    MID_GRAPHEME = "mid-grapheme"


IndexType = TypeVar("IndexType")


@dataclass(frozen=True, slots=True)
class PositionResult(Generic[IndexType]):
    index: IndexType
    error: PositionError = PositionError.NONE

    @property
    def ok(self) -> bool:
        return self.error is PositionError.NONE


def _validate_index(value: int) -> bool:
    return type(value) is int and value >= 0


def _byte_offsets(text: str) -> tuple[int, ...]:
    text = scalar_text(text)
    offsets = [0]
    for character in text:
        offsets.append(offsets[-1] + len(character.encode("utf-8")))
    return tuple(offsets)


def _cluster_map(
    text: str, policy: TextPolicy
) -> tuple[tuple[int, int, int, int], ...]:
    text = scalar_text(text)
    cell = 0
    result: list[tuple[int, int, int, int]] = []
    for cluster in grapheme_clusters(text):
        value = text[
            cluster.codepoint_offset : cluster.codepoint_offset
            + cluster.codepoint_length
        ]
        width = grapheme_width(value, policy)
        result.append((cluster.byte_offset, cluster.codepoint_offset, cell, width))
        cell += width
    return tuple(result)


def _byte_boundary_error(text: str, value: int) -> PositionError | None:
    offsets = _byte_offsets(text)
    if not _validate_index(value) or value > offsets[-1]:
        return PositionError.OUT_OF_RANGE
    if value not in offsets:
        return PositionError.MID_CODE_POINT
    return None


def byte_to_code_point(text: str, index: ByteIndex) -> PositionResult[CodePointIndex]:
    text = scalar_text(text)
    error = _byte_boundary_error(text, index.value)
    if error is not None:
        return PositionResult(CodePointIndex(), error)
    return PositionResult(CodePointIndex(_byte_offsets(text).index(index.value)))


def code_point_to_byte(text: str, index: CodePointIndex) -> PositionResult[ByteIndex]:
    text = scalar_text(text)
    if not _validate_index(index.value) or index.value > len(text):
        return PositionResult(ByteIndex(), PositionError.OUT_OF_RANGE)
    return PositionResult(ByteIndex(_byte_offsets(text)[index.value]))


def byte_to_grapheme(text: str, index: ByteIndex) -> PositionResult[GraphemeIndex]:
    text = scalar_text(text)
    error = _byte_boundary_error(text, index.value)
    if error is not None:
        return PositionResult(GraphemeIndex(), error)
    clusters = grapheme_clusters(text)
    for position, cluster in enumerate(clusters):
        if cluster.byte_offset == index.value:
            return PositionResult(GraphemeIndex(position))
        if cluster.byte_offset > index.value:
            return PositionResult(GraphemeIndex(), PositionError.MID_GRAPHEME)
    if index.value == len(text.encode("utf-8")):
        return PositionResult(GraphemeIndex(len(clusters)))
    return PositionResult(GraphemeIndex(), PositionError.MID_GRAPHEME)


def grapheme_to_byte(text: str, index: GraphemeIndex) -> PositionResult[ByteIndex]:
    text = scalar_text(text)
    clusters = grapheme_clusters(text)
    if not _validate_index(index.value) or index.value > len(clusters):
        return PositionResult(ByteIndex(), PositionError.OUT_OF_RANGE)
    if index.value == len(clusters):
        return PositionResult(ByteIndex(len(text.encode("utf-8"))))
    return PositionResult(ByteIndex(clusters[index.value].byte_offset))


def code_point_to_grapheme(
    text: str, index: CodePointIndex
) -> PositionResult[GraphemeIndex]:
    text = scalar_text(text)
    byte = code_point_to_byte(text, index)
    if not byte.ok:
        return PositionResult(GraphemeIndex(), byte.error)
    return byte_to_grapheme(text, byte.index)


def grapheme_to_code_point(
    text: str, index: GraphemeIndex
) -> PositionResult[CodePointIndex]:
    text = scalar_text(text)
    byte = grapheme_to_byte(text, index)
    if not byte.ok:
        return PositionResult(CodePointIndex(), byte.error)
    return byte_to_code_point(text, byte.index)


def byte_to_cell(
    text: str, index: ByteIndex, policy: TextPolicy | None = None
) -> PositionResult[CellIndex]:
    text = scalar_text(text)
    error = _byte_boundary_error(text, index.value)
    if error is not None:
        return PositionResult(CellIndex(), error)
    mapping = _cluster_map(text, policy or TextPolicy())
    for byte, _codepoint, cell, _width in mapping:
        if byte == index.value:
            return PositionResult(CellIndex(cell))
        if byte > index.value:
            return PositionResult(CellIndex(), PositionError.MID_GRAPHEME)
    if index.value == len(text.encode("utf-8")):
        total = 0 if not mapping else mapping[-1][2] + mapping[-1][3]
        return PositionResult(CellIndex(total))
    return PositionResult(CellIndex(), PositionError.MID_GRAPHEME)


def cell_to_byte(
    text: str, index: CellIndex, policy: TextPolicy | None = None
) -> PositionResult[ByteIndex]:
    text = scalar_text(text)
    if not _validate_index(index.value):
        return PositionResult(ByteIndex(), PositionError.OUT_OF_RANGE)
    mapping = _cluster_map(text, policy or TextPolicy())
    for byte, _codepoint, cell, width in mapping:
        if cell <= index.value < cell + width:
            return PositionResult(ByteIndex(byte))
    total = 0 if not mapping else mapping[-1][2] + mapping[-1][3]
    if index.value == total:
        return PositionResult(ByteIndex(len(text.encode("utf-8"))))
    return PositionResult(ByteIndex(), PositionError.OUT_OF_RANGE)


def grapheme_to_cell(
    text: str, index: GraphemeIndex, policy: TextPolicy | None = None
) -> PositionResult[CellIndex]:
    text = scalar_text(text)
    byte = grapheme_to_byte(text, index)
    if not byte.ok:
        return PositionResult(CellIndex(), byte.error)
    return byte_to_cell(text, byte.index, policy)


def cell_to_grapheme(
    text: str, index: CellIndex, policy: TextPolicy | None = None
) -> PositionResult[GraphemeIndex]:
    text = scalar_text(text)
    byte = cell_to_byte(text, index, policy)
    if not byte.ok:
        return PositionResult(GraphemeIndex(), byte.error)
    return byte_to_grapheme(text, byte.index)
