"""Backend-neutral cell Canvas with atomic wide-cell writes."""

from __future__ import annotations

from dataclasses import replace
from enum import Enum
from typing import TYPE_CHECKING

from avui.core import Point, Rect, Size
from avui.core.geometry import viewport_rect
from avui.errors import RenderError

from .cell import Cell
from .style import Style

if TYPE_CHECKING:
    from avui.text.width import TextPolicy


class Canvas:
    """A two-dimensional frame buffer (AVUI-REN-002/003)."""

    __slots__ = ("_cells", "_size", "_touched")

    def __init__(self, size: Size) -> None:
        if not isinstance(size, Size):
            raise TypeError("Canvas size must be a Size")
        self._size = size
        cell_count = size.width * size.height
        # A blank is immutable and has no metadata. Writes replace slots,
        # so an empty viewport needs only one cell and one style.
        self._cells = [Cell.blank()] * cell_count
        self._touched = [False] * cell_count

    @property
    def size(self) -> Size:
        return self._size

    def in_bounds(self, point: Point) -> bool:
        return 0 <= point.x < self._size.width and 0 <= point.y < self._size.height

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
        self._cells = [blank] * len(self._cells)
        self._touched = [True] * len(self._touched)

    def merge_style(self, style: Style) -> None:
        self._cells = [
            replace(cell, style=cell.style.merge(style)) for cell in self._cells
        ]

    def copy(self) -> Canvas:
        # Copy both storage lists directly. Constructing a fresh viewport
        # here would immediately discard its cells and touch map.
        copied = Canvas.__new__(Canvas)
        copied._size = self._size
        copied._cells = self._cells.copy()
        copied._touched = self._touched.copy()
        return copied

    def _row_slice(self, y: int, begin: int, end: int) -> list[Cell]:
        """Read a checked horizontal span without building a Point per cell."""
        width = self._size.width
        if not (0 <= y < self._size.height and 0 <= begin <= end <= width):
            raise IndexError("span outside AVUI Canvas")
        offset = y * width
        return self._cells[offset + begin : offset + end]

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


class PaintError(RenderError):
    pass


class PainterMode(str, Enum):
    CLIP_AND_COUNT = "clip-and-count"
    STRICT = "strict"


class Painter:
    """A clipped, audited Canvas view (AVUI-REN-004)."""

    __slots__ = ("_canvas", "_clip", "_dropped", "_mode", "_origin")

    def __init__(
        self,
        canvas: Canvas,
        clip: Rect,
        mode: PainterMode = PainterMode.CLIP_AND_COUNT,
        *,
        _origin: Point | None = None,
    ) -> None:
        if not isinstance(canvas, Canvas):
            raise TypeError("Painter canvas must be a Canvas")
        if not isinstance(clip, Rect):
            raise TypeError("Painter clip must be a Rect")
        if not isinstance(mode, PainterMode):
            raise TypeError("Painter mode must be a PainterMode")
        self._canvas = canvas
        self._origin = clip.origin if _origin is None else _origin
        self._clip = clip.intersection(canvas.bounds)
        self._mode = mode
        self._dropped = 0

    @property
    def origin(self) -> Point:
        return self._origin

    @property
    def clip(self) -> Rect:
        return self._clip

    @property
    def mode(self) -> PainterMode:
        return self._mode

    @property
    def dropped_writes(self) -> int:
        return self._dropped

    def absorb_dropped(self, count: int) -> None:
        if type(count) is not int or count < 0:
            raise ValueError("dropped write count must be non-negative")
        self._dropped = min(2**64 - 1, self._dropped + count)

    def _violation(self, count: int, operation: str) -> None:
        if self._mode is PainterMode.STRICT:
            raise PaintError(f"Painter.{operation}: paint outside bounded clip")
        self.absorb_dropped(count)

    def put(
        self,
        relative: Point,
        grapheme: str,
        width: int,
        style: Style | None = None,
    ) -> None:
        if type(width) is not int or width not in {1, 2} or not grapheme:
            self._violation(1, "put")
            return
        x = self._origin.x + relative.x
        y = self._origin.y + relative.y
        if (
            x < self._clip.left
            or y < self._clip.top
            or x + width > self._clip.right
            or y + 1 > self._clip.bottom
        ):
            self._violation(1, "put")
            return
        selected = style or Style()
        self._canvas.set_cell(
            Point(x, y),
            Cell(
                grapheme=grapheme,
                width=width,
                style=selected,
                link=selected.link.uri if selected.link is not None else None,
            ),
        )

    def write_text(
        self,
        relative: Point,
        text: str,
        style: Style | None = None,
        policy: TextPolicy | None = None,
    ) -> None:
        # Local imports avoid a render<->text package initialization cycle.
        from avui.text.grapheme import graphemes
        from avui.text.width import TextPolicy, grapheme_width

        selected = policy or TextPolicy()
        x = relative.x
        for cluster in graphemes(text):
            width = grapheme_width(cluster, selected) or 1
            self.put(Point(x, relative.y), cluster, width, style)
            x += width

    def fill(self, relative: Rect, style: Style | None = None) -> None:
        requested = relative.area
        if requested == 0:
            return
        left = self._origin.x + relative.left
        top = self._origin.y + relative.top
        right = left + relative.size.width
        bottom = top + relative.size.height
        clipped_left = max(left, self._clip.left)
        clipped_top = max(top, self._clip.top)
        clipped_right = min(right, self._clip.right)
        clipped_bottom = min(bottom, self._clip.bottom)
        painted = (
            (clipped_right - clipped_left) * (clipped_bottom - clipped_top)
            if clipped_right > clipped_left and clipped_bottom > clipped_top
            else 0
        )
        if painted != requested:
            self._violation(requested - painted, "fill")
        selected = style or Style()
        for y in range(clipped_top, clipped_bottom):
            for x in range(clipped_left, clipped_right):
                self._canvas.set_cell(Point(x, y), Cell.blank(selected))

    def clear(self, style: Style | None = None) -> None:
        selected = style or Style()
        for y in range(self._clip.top, self._clip.bottom):
            for x in range(self._clip.left, self._clip.right):
                self._canvas.set_cell(Point(x, y), Cell.blank(selected))

    def sub_painter(self, clip: Rect) -> Painter:
        return Painter(
            self._canvas,
            clip.intersection(self._clip),
            self._mode,
            _origin=self._origin,
        )

    def local_painter(self, clip: Rect) -> Painter:
        narrowed = clip.intersection(self._clip)
        return Painter(
            self._canvas,
            narrowed,
            self._mode,
            _origin=narrowed.origin,
        )
