"""Bounded deterministic damage coalescing (AVUI-REN-010)."""

from __future__ import annotations

from avui.core import Rect, Size
from avui.core.geometry import viewport_rect


class DamageSet:
    MAX_RECTS = 16

    __slots__ = ("_full", "_rects", "_viewport")

    def __init__(self, viewport: Size) -> None:
        self._viewport = viewport
        self._rects: list[Rect] = []
        self._full = False

    @property
    def viewport(self) -> Size:
        return self._viewport

    @property
    def full(self) -> bool:
        return self._full

    @property
    def empty(self) -> bool:
        return not self._full and not self._rects

    @staticmethod
    def _mergeable(first: Rect, second: Rect) -> bool:
        union = first.bounding_union(second)
        return 4 * union.area <= 5 * (first.area + second.area)

    def add(self, rect: Rect) -> None:
        if self._full:
            return
        rect = rect.intersection(viewport_rect(self._viewport))
        if rect.empty:
            return

        merged = False
        for index in range(len(self._rects)):
            if not self._mergeable(self._rects[index], rect):
                continue
            self._rects[index] = self._rects[index].bounding_union(rect)
            scan = 0
            while scan < len(self._rects):
                if scan != index and self._mergeable(
                    self._rects[index], self._rects[scan]
                ):
                    self._rects[index] = self._rects[index].bounding_union(
                        self._rects[scan]
                    )
                    del self._rects[scan]
                    if scan < index:
                        index -= 1
                else:
                    scan += 1
            merged = True
            break

        if not merged:
            if len(self._rects) >= self.MAX_RECTS:
                self.promote_full()
                return
            self._rects.append(rect)

        viewport_area = self._viewport.width * self._viewport.height
        if viewport_area > 0 and 100 * self.damaged_area > 60 * viewport_area:
            self.promote_full()

    def promote_full(self) -> None:
        self._full = True
        self._rects.clear()

    @property
    def rects(self) -> tuple[Rect, ...]:
        if self._full:
            return (viewport_rect(self._viewport),)
        return tuple(self._rects)

    @property
    def damaged_area(self) -> int:
        if self._full:
            return self._viewport.width * self._viewport.height
        return sum(rect.area for rect in self._rects)

    def reset(self) -> None:
        self._rects.clear()
        self._full = False

    def copy(self) -> DamageSet:
        copied = DamageSet(self._viewport)
        copied._rects = self._rects.copy()
        copied._full = self._full
        return copied
