"""Bounded absolute-position frame diffing (AVUI-REN-011/012)."""

from __future__ import annotations

from dataclasses import dataclass

from avui.core import Point, Rect

from .canvas import Canvas
from .cell import Cell
from .damage import DamageSet
from .style import Style

DIFF_GAP_TOLERANCE = 4


@dataclass(frozen=True, slots=True)
class DiffRun:
    at: Point
    style: Style
    cells: tuple[Cell, ...]


@dataclass(frozen=True, slots=True)
class DiffTransaction:
    runs: tuple[DiffRun, ...] = ()

    @property
    def empty(self) -> bool:
        return not self.runs

    @property
    def move_count(self) -> int:
        return len(self.runs)


def _extend_wide_footprints(
    changed: list[bool], old: Canvas, new: Canvas, y: int
) -> None:
    again = True
    while again:
        again = False
        for x, differs in enumerate(changed):
            if not differs:
                continue
            old_cell = old.cell(Point(x, y))
            new_cell = new.cell(Point(x, y))
            if x > 0 and (old_cell.continuation or new_cell.continuation):
                if not changed[x - 1]:
                    changed[x - 1] = True
                    again = True
            if x + 1 < len(changed) and (old_cell.width == 2 or new_cell.width == 2):
                if not changed[x + 1]:
                    changed[x + 1] = True
                    again = True


def _emit_runs(new: Canvas, y: int, begin: int, end: int) -> list[DiffRun]:
    runs: list[DiffRun] = []
    run_begin = begin
    for x in range(begin + 1, end + 1):
        split = x == end or (
            not new.cell(Point(x, y)).continuation
            and new.cell(Point(x, y)).style
            != new.cell(Point(run_begin, y)).style
        )
        if not split:
            continue
        runs.append(
            DiffRun(
                Point(run_begin, y),
                new.cell(Point(run_begin, y)).style,
                tuple(
                    new.cell(Point(index, y))
                    for index in range(run_begin, x)
                ),
            )
        )
        run_begin = x
    return runs


def _diff_row(
    old: Canvas, new: Canvas, y: int, x_begin: int, x_end: int
) -> list[DiffRun]:
    width = old.size.width
    previous = old._row_slice(y, x_begin, x_end)
    current = new._row_slice(y, x_begin, x_end)
    if previous == current:
        return []
    changed = [False] * width
    for index, cell in enumerate(current):
        changed[x_begin + index] = previous[index] != cell
    _extend_wide_footprints(changed, old, new, y)

    runs: list[DiffRun] = []
    x = 0
    while x < width:
        if not changed[x]:
            x += 1
            continue
        end = x
        for next_x in range(x + 1, width):
            if changed[next_x]:
                end = next_x
            elif next_x - end > DIFF_GAP_TOLERANCE:
                break
        runs.extend(_emit_runs(new, y, x, end + 1))
        x = end + 1
    return runs


def diff_frames(
    old: Canvas, new: Canvas, damage: DamageSet | None = None
) -> DiffTransaction:
    if old.size != new.size:
        raise ValueError("frame sizes must match; resize requires full damage")
    rects = (
        damage.rects
        if damage is not None
        else (Rect.from_xywh(0, 0, old.size.width, old.size.height),)
    )
    runs: list[DiffRun] = []
    for rect in rects:
        for y in range(rect.top, rect.bottom):
            runs.extend(_diff_row(old, new, y, rect.left, rect.right))
    return DiffTransaction(tuple(runs))


def apply_transaction(base: Canvas, transaction: DiffTransaction) -> None:
    for run in transaction.runs:
        for offset, cell in enumerate(run.cells):
            if cell.continuation:
                continue
            base.set_cell(Point(run.at.x + offset, run.at.y), cell)
