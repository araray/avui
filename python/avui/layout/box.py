"""AVUI margin/border/padding/content box model (AVUI-LAY-006)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from avui.core import Point, Rect, Size
from avui.errors import ArgumentError


def _edge(value: int, name: str) -> None:
    if type(value) is not int or not 0 <= value <= 2**31 - 1:
        raise ArgumentError(
            f"{name} must be a non-negative signed 32-bit integer",
            parameter=name,
            source="avui.layout.EdgeSizes",
            context={"minimum": 0, "maximum": 2**31 - 1},
        )


@dataclass(frozen=True, slots=True)
class EdgeSizes:
    top: int = 0
    right: int = 0
    bottom: int = 0
    left: int = 0

    def __post_init__(self) -> None:
        for name in ("top", "right", "bottom", "left"):
            _edge(getattr(self, name), f"edge.{name}")

    @classmethod
    def uniform(cls, value: int) -> EdgeSizes:
        return cls(value, value, value, value)

    @classmethod
    def symmetric(cls, vertical: int, horizontal: int) -> EdgeSizes:
        return cls(vertical, horizontal, vertical, horizontal)

    @property
    def horizontal(self) -> int:
        return self.left + self.right

    @property
    def vertical(self) -> int:
        return self.top + self.bottom


@dataclass(frozen=True, slots=True)
class BoxModel:
    margin: EdgeSizes = EdgeSizes()
    border: EdgeSizes = EdgeSizes()
    padding: EdgeSizes = EdgeSizes()

    def __post_init__(self) -> None:
        if any(
            not isinstance(value, EdgeSizes)
            for value in (self.margin, self.border, self.padding)
        ):
            raise ArgumentError(
                "box model layers must be EdgeSizes",
                parameter="margin/border/padding",
                source="avui.layout.BoxModel",
            )


class CollapsePresentation(str, Enum):
    NONE = "none"
    BORDER_ONLY = "border-only"
    DOT = "dot"


@dataclass(frozen=True, slots=True)
class BoxRects:
    frame: Rect
    bordered: Rect
    padded: Rect
    content: Rect
    collapsed: bool = False
    presentation: CollapsePresentation = CollapsePresentation.NONE


def inset(rect: Rect, edges: EdgeSizes) -> Rect:
    if not isinstance(rect, Rect) or not isinstance(edges, EdgeSizes):
        raise ArgumentError(
            "inset requires Rect and EdgeSizes values",
            parameter="rect/edges",
            source="avui.layout.inset",
        )
    return Rect(
        Point(rect.origin.x + edges.left, rect.origin.y + edges.top),
        Size(
            max(rect.size.width - edges.horizontal, 0),
            max(rect.size.height - edges.vertical, 0),
        ),
    )


def resolve_box(frame: Rect, box: BoxModel) -> BoxRects:
    if not isinstance(frame, Rect) or not isinstance(box, BoxModel):
        raise ArgumentError(
            "resolve_box requires Rect and BoxModel values",
            parameter="frame/box",
            source="avui.layout.resolve_box",
        )
    bordered = inset(frame, box.margin)
    padded = inset(bordered, box.border)
    content = inset(padded, box.padding)
    collapsed = content.size.width < 1 or content.size.height < 1
    presentation = CollapsePresentation.NONE
    if collapsed:
        presentation = (
            CollapsePresentation.DOT
            if bordered.size == Size(1, 1)
            else CollapsePresentation.BORDER_ONLY
        )
    return BoxRects(frame, bordered, padded, content, collapsed, presentation)


class CollapseTracker:
    def __init__(self) -> None:
        self._reported: dict[str, int] = {}

    def note(self, node_id: str, epoch: int, collapsed: bool) -> bool:
        if not isinstance(node_id, str) or not node_id:
            raise ArgumentError(
                "collapsed node identifier must be non-empty",
                parameter="node_id",
                source="avui.layout.CollapseTracker.note",
            )
        if type(epoch) is not int or epoch < 0:
            raise ArgumentError(
                "geometry epoch must be non-negative",
                parameter="epoch",
                source="avui.layout.CollapseTracker.note",
                context={"minimum": 0},
            )
        if type(collapsed) is not bool:
            raise ArgumentError(
                "collapsed projection must be a boolean",
                parameter="collapsed",
                source="avui.layout.CollapseTracker.note",
            )
        if not collapsed or self._reported.get(node_id) == epoch:
            return False
        self._reported[node_id] = epoch
        return True

    def reset(self) -> None:
        self._reported.clear()
