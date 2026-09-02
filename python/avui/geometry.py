"""Leaf display-cell geometry values with half-open rectangles.

This module deliberately has no dependency on another :mod:`avui` module.
That makes geometry safe to use at every package boundary and enforces the
architecture promised by AVUI-PY-002.
"""

from __future__ import annotations

from dataclasses import dataclass

_INT32_MIN = -(2**31)
_INT32_MAX = 2**31 - 1


def _require_int32(value: int, name: str) -> None:
    if type(value) is not int or not _INT32_MIN <= value <= _INT32_MAX:
        raise ValueError(f"{name} must be a signed 32-bit integer")


@dataclass(frozen=True, slots=True)
class Point:
    """A display-cell point; x grows rightward and y grows downward."""

    x: int = 0
    y: int = 0

    def __post_init__(self) -> None:
        _require_int32(self.x, "point.x")
        _require_int32(self.y, "point.y")


@dataclass(frozen=True, slots=True)
class Size:
    """A non-negative display-cell extent."""

    width: int = 0
    height: int = 0

    def __post_init__(self) -> None:
        _require_int32(self.width, "size.width")
        _require_int32(self.height, "size.height")
        if self.width < 0 or self.height < 0:
            raise ValueError("AVUI Size dimensions must be non-negative")


@dataclass(frozen=True, slots=True)
class Rect:
    """A half-open rectangle: [x, right) by [y, bottom)."""

    origin: Point = Point()
    size: Size = Size()

    def __post_init__(self) -> None:
        if not isinstance(self.origin, Point) or not isinstance(self.size, Size):
            raise TypeError("Rect requires Point origin and Size extent")

    @classmethod
    def from_xywh(cls, x: int, y: int, width: int, height: int) -> Rect:
        return cls(Point(x, y), Size(width, height))

    @property
    def left(self) -> int:
        return self.origin.x

    @property
    def top(self) -> int:
        return self.origin.y

    @property
    def right(self) -> int:
        return self.origin.x + self.size.width

    @property
    def bottom(self) -> int:
        return self.origin.y + self.size.height

    @property
    def empty(self) -> bool:
        return self.size.width == 0 or self.size.height == 0

    @property
    def area(self) -> int:
        return self.size.width * self.size.height

    def contains_point(self, point: Point) -> bool:
        return (
            not self.empty
            and self.left <= point.x < self.right
            and self.top <= point.y < self.bottom
        )

    def contains_rect(self, rect: Rect) -> bool:
        if rect.empty:
            return self.contains_point(rect.origin)
        return (
            not self.empty
            and rect.left >= self.left
            and rect.right <= self.right
            and rect.top >= self.top
            and rect.bottom <= self.bottom
        )

    def intersects(self, rect: Rect) -> bool:
        return (
            not self.empty
            and not rect.empty
            and self.left < rect.right
            and rect.left < self.right
            and self.top < rect.bottom
            and rect.top < self.bottom
        )

    def intersection(self, rect: Rect) -> Rect:
        left = max(self.left, rect.left)
        top = max(self.top, rect.top)
        right = min(self.right, rect.right)
        bottom = min(self.bottom, rect.bottom)
        if right <= left or bottom <= top:
            return Rect.from_xywh(left, top, 0, 0)
        return Rect.from_xywh(left, top, right - left, bottom - top)

    def bounding_union(self, rect: Rect) -> Rect:
        left = min(self.left, rect.left)
        top = min(self.top, rect.top)
        right = max(self.right, rect.right)
        bottom = max(self.bottom, rect.bottom)
        return Rect.from_xywh(left, top, right - left, bottom - top)


def viewport_rect(size: Size) -> Rect:
    return Rect(Point(), size)
