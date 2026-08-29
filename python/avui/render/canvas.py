"""Backend-neutral cell Canvas with atomic wide-cell writes."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace

from avui.core import Point, Rect, Size
from avui.core.geometry import viewport_rect

from .cell import Cell
from .style import Style


class Canvas:
    """A two-dimensional frame buffer (AVUI-REN-002/003)."""

    __slots__ = ("_cells", "_size", "_touched")

    def __init__(self, size: Size) -> None:
        if not isinstance(size, Size):
            raise TypeError("Canvas size must be a Size")
        self._size = size
        cell_count = size.width * size.height
        self._cells = [Cell.blank() for _ in range(cell_count)]
        self._touched = [False] * cell_count

    @property
    def size(self) -> Size:
        return self._size

    def in_bounds(self, point: Point) -> bool:
        return (
            0 <= point.x < self._size.width and 0 <= point.y < self._size.height
        )

    def _index(self, point: Point) -> int:
        if not self.in_bounds(point):
            raise IndexError("point outside AVUI Canvas")
        return point.y * self._size.width + point.x

    def cell(self, point: Point) -> Cell:
        return self._cells[self._index(point)]

    def touched(self, point: Point) -> bool:
        return self._touched[self._index(point)]

    @property
    def touched_bounds(self) -> Rect | None:
        points = [
            Point(index % self._size.width, index // self._size.width)
            for index, touched in enumerate(self._touched)
            if touched
        ]
        if not points:
            return None
        left = min(point.x for point in points)
        top = min(point.y for point in points)
        right = max(point.x for point in points) + 1
        bottom = max(point.y for point in points) + 1
        return Rect.from_xywh(left, top, right - left, bottom - top)

    def _blank_at(self, index: int) -> None:
        self._cells[index] = Cell.blank()
        self._touched[index] = True

    def set_cell(self, point: Point, cell: Cell) -> None:
        """Write one cell while preserving complete wide-cell footprints."""

        index = self._index(point)

        if self._cells[index].continuation and point.x > 0:
            self._blank_at(index - 1)
        if self._cells[index].width == 2 and point.x + 1 < self._size.width:
            self._blank_at(index + 1)

        if cell.width == 2:
            if point.x + 1 >= self._size.width:
                return
            if self._cells[index + 1].width == 2 and point.x + 2 < self._size.width:
                self._blank_at(index + 2)
            lead = replace(cell, continuation=False)
            self._cells[index] = lead
            self._cells[index + 1] = Cell.wide_continuation(lead.style)
            self._touched[index] = True
            self._touched[index + 1] = True
            return

        normalized = replace(
            cell,
            grapheme=cell.grapheme or " ",
            width=1,
            continuation=False,
        )
        self._cells[index] = normalized
        self._touched[index] = True

    def clear(self, style: Style | None = None) -> None:
        blank = Cell.blank(style)
        self._cells = [blank for _ in self._cells]
        self._touched = [True] * len(self._touched)

    def merge_style(self, style: Style) -> None:
        self._cells = [replace(cell, style=cell.style.merge(style)) for cell in self._cells]

    def copy(self) -> Canvas:
        copied = Canvas(self._size)
        copied._cells = deepcopy(self._cells)
        copied._touched = self._touched.copy()
        return copied

    def rows(self) -> tuple[tuple[Cell, ...], ...]:
        width = self._size.width
        if width == 0:
            return tuple(() for _ in range(self._size.height))
        return tuple(
            tuple(self._cells[offset : offset + width])
            for offset in range(0, len(self._cells), width)
        )

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, Canvas)
            and self._size == other._size
            and self._cells == other._cells
        )

    def __repr__(self) -> str:
        return f"Canvas(size={self._size!r})"

    @property
    def bounds(self) -> Rect:
        return viewport_rect(self._size)
