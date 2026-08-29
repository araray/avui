"""Native widget wrappers around the core container layout policies."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from avui.core import Point, Rect, Size
from avui.layout import (
    Axis,
    DockEdge,
    DockLayout,
    LayoutContext,
    Length,
    OverlayLayout,
    OverlayPlacement,
    ScrollLayout,
    StackLayout,
)
from avui.render import Painter
from avui.widget import InvalidationClass, Widget, WidgetConfig


def _container_config(config: WidgetConfig, type_name: str) -> WidgetConfig:
    if not isinstance(config, WidgetConfig):
        raise TypeError(f"{type_name} requires a WidgetConfig")
    if config.type_name == "Widget":
        return replace(config, type_name=type_name)
    return config


def _child_index(value: int) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("container child index must be a non-negative integer")
    return value


class _ClippedContainer(Widget):
    def paint_children(self, painter: Painter) -> None:
        clipped = painter.sub_painter(self.content_rect)
        for child in self.children:
            child.paint(clipped)
        painter.absorb_dropped(clipped.dropped_writes)


class Stack(_ClippedContainer):
    def __init__(
        self, config: WidgetConfig, axis: Axis = Axis.VERTICAL
    ) -> None:
        super().__init__(_container_config(config, "Stack"))
        self._policy = StackLayout(axis=axis)

    @property
    def axis(self) -> Axis:
        return self._policy.axis

    @property
    def gap(self) -> int:
        return self._policy.gap

    @property
    def cross_fill(self) -> bool:
        return self._policy.cross_fill

    @property
    def tracks(self) -> tuple[Length, ...]:
        return tuple(self._policy.tracks)

    def set_axis(self, axis: Axis) -> bool:
        if not isinstance(axis, Axis):
            raise TypeError("stack axis must be an Axis")
        if axis is self._policy.axis:
            return False
        self._policy.axis = axis
        self.mark_invalidated(InvalidationClass.MEASURE)
        return True

    def set_gap(self, gap: int) -> bool:
        if type(gap) is not int or gap < 0:
            raise ValueError("stack gap must be a non-negative integer")
        if gap == self._policy.gap:
            return False
        self._policy.gap = gap
        self.mark_invalidated(InvalidationClass.MEASURE)
        return True

    def set_cross_fill(self, fill: bool) -> bool:
        if type(fill) is not bool:
            raise TypeError("stack cross-fill flag must be a boolean")
        if fill == self._policy.cross_fill:
            return False
        self._policy.cross_fill = fill
        self.mark_invalidated(InvalidationClass.MEASURE)
        return True

    def set_tracks(self, tracks: Sequence[Length]) -> bool:
        if isinstance(tracks, (str, bytes)):
            raise TypeError("stack tracks must contain Length values")
        try:
            selected = list(tracks)
        except TypeError as error:
            raise TypeError("stack tracks must contain Length values") from error
        if any(not isinstance(track, Length) for track in selected):
            raise TypeError("stack tracks must contain Length values")
        if selected == self._policy.tracks:
            return False
        self._policy.tracks = selected
        self.mark_invalidated(InvalidationClass.MEASURE)
        return True

    def set_track(self, child_index: int, track: Length) -> bool:
        index = _child_index(child_index)
        if not isinstance(track, Length):
            raise TypeError("stack track must be a Length")
        if index >= len(self._policy.tracks):
            self._policy.tracks.extend(
                Length.auto() for _ in range(index + 1 - len(self._policy.tracks))
            )
        if self._policy.tracks[index] == track:
            return False
        self._policy.tracks[index] = track
        self.mark_invalidated(InvalidationClass.MEASURE)
        return True

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        return self._policy.measure(context, self.layout_node(), available)

    def on_arrange(self, context: LayoutContext, content: Rect) -> None:
        del content
        self._policy.arrange(context, self.layout_node(), self.arranged_rect)


class Dock(_ClippedContainer):
    def __init__(self, config: WidgetConfig) -> None:
        super().__init__(_container_config(config, "Dock"))
        self._policy = DockLayout()

    @property
    def edges(self) -> tuple[DockEdge, ...]:
        return tuple(self._policy.edges)

    @property
    def extents(self) -> tuple[Length, ...]:
        return tuple(self._policy.extents)

    def set_edges(self, edges: Sequence[DockEdge]) -> bool:
        if isinstance(edges, (str, bytes)):
            raise TypeError("dock edges must contain DockEdge values")
        try:
            selected = list(edges)
        except TypeError as error:
            raise TypeError("dock edges must contain DockEdge values") from error
        if any(not isinstance(edge, DockEdge) for edge in selected):
            raise TypeError("dock edges must contain DockEdge values")
        if selected == self._policy.edges:
            return False
        self._policy.edges = selected
        self.mark_invalidated(InvalidationClass.MEASURE)
        return True

    def set_extents(self, extents: Sequence[Length]) -> bool:
        if isinstance(extents, (str, bytes)):
            raise TypeError("dock extents must contain Length values")
        try:
            selected = list(extents)
        except TypeError as error:
            raise TypeError("dock extents must contain Length values") from error
        if any(not isinstance(extent, Length) for extent in selected):
            raise TypeError("dock extents must contain Length values")
        if selected == self._policy.extents:
            return False
        self._policy.extents = selected
        self.mark_invalidated(InvalidationClass.MEASURE)
        return True

    def set_edge(self, child_index: int, edge: DockEdge) -> bool:
        index = _child_index(child_index)
        if not isinstance(edge, DockEdge):
            raise TypeError("dock edge must be a DockEdge")
        if index >= len(self._policy.edges):
            self._policy.edges.extend(
                DockEdge.TOP for _ in range(index + 1 - len(self._policy.edges))
            )
        if self._policy.edges[index] is edge:
            return False
        self._policy.edges[index] = edge
        self.mark_invalidated(InvalidationClass.MEASURE)
        return True

    def set_extent(self, child_index: int, extent: Length) -> bool:
        index = _child_index(child_index)
        if not isinstance(extent, Length):
            raise TypeError("dock extent must be a Length")
        if index >= len(self._policy.extents):
            self._policy.extents.extend(
                Length.auto() for _ in range(index + 1 - len(self._policy.extents))
            )
        if self._policy.extents[index] == extent:
            return False
        self._policy.extents[index] = extent
        self.mark_invalidated(InvalidationClass.MEASURE)
        return True

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        return self._policy.measure(context, self.layout_node(), available)

    def on_arrange(self, context: LayoutContext, content: Rect) -> None:
        del content
        self._policy.arrange(context, self.layout_node(), self.arranged_rect)


class Overlay(_ClippedContainer):
    def __init__(self, config: WidgetConfig) -> None:
        super().__init__(_container_config(config, "Overlay"))
        self._policy = OverlayLayout()

    @property
    def placements(self) -> tuple[OverlayPlacement, ...]:
        return tuple(self._policy.placements)

    def set_placements(self, placements: Sequence[OverlayPlacement]) -> bool:
        if isinstance(placements, (str, bytes)):
            raise TypeError(
                "overlay placements must contain OverlayPlacement values"
            )
        try:
            selected = list(placements)
        except TypeError as error:
            raise TypeError(
                "overlay placements must contain OverlayPlacement values"
            ) from error
        if any(
            not isinstance(placement, OverlayPlacement) for placement in selected
        ):
            raise TypeError(
                "overlay placements must contain OverlayPlacement values"
            )
        if selected == self._policy.placements:
            return False
        self._policy.placements = selected
        self.mark_invalidated(InvalidationClass.ARRANGE)
        return True

    def set_placement(self, child_index: int, origin: Point, size: Size) -> bool:
        index = _child_index(child_index)
        if not isinstance(origin, Point) or not isinstance(size, Size):
            raise TypeError("overlay placement requires Point and Size values")
        if index >= len(self._policy.placements):
            self._policy.placements.extend(
                OverlayPlacement()
                for _ in range(index + 1 - len(self._policy.placements))
            )
        selected = OverlayPlacement(origin, size)
        if self._policy.placements[index] == selected:
            return False
        self._policy.placements[index] = selected
        self.mark_invalidated(InvalidationClass.ARRANGE)
        return True

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        return self._policy.measure(context, self.layout_node(), available)

    def on_arrange(self, context: LayoutContext, content: Rect) -> None:
        del content
        self._policy.arrange(context, self.layout_node(), self.arranged_rect)


class ScrollView(_ClippedContainer):
    def __init__(self, config: WidgetConfig) -> None:
        super().__init__(_container_config(config, "Scroll-view"))
        self._policy = ScrollLayout()
        self._requested_offset = Point()

    @property
    def scroll_x(self) -> bool:
        return self._policy.scroll_x

    @property
    def scroll_y(self) -> bool:
        return self._policy.scroll_y

    @property
    def offset_x(self) -> int:
        return self._policy.offset_x

    @property
    def offset_y(self) -> int:
        return self._policy.offset_y

    @property
    def requested_offset_x(self) -> int:
        return self._requested_offset.x

    @property
    def requested_offset_y(self) -> int:
        return self._requested_offset.y

    @property
    def viewport(self) -> Size:
        return self._policy.viewport

    @property
    def content_extent(self) -> Size:
        return self._policy.content_extent

    def set_scroll_axes(self, x: bool, y: bool) -> bool:
        if type(x) is not bool or type(y) is not bool:
            raise TypeError("scroll axis flags must be booleans")
        if x == self._policy.scroll_x and y == self._policy.scroll_y:
            return False
        self._policy.scroll_x = x
        self._policy.scroll_y = y
        self.mark_invalidated(InvalidationClass.MEASURE)
        return True

    def scroll_to(self, x: int, y: int) -> None:
        if type(x) is not int or type(y) is not int:
            raise TypeError("scroll offsets must be integers")
        self._requested_offset = Point(x, y)
        self._policy.set_offsets(x, y)
        self.mark_invalidated(InvalidationClass.PAINT)

    def scroll_by(self, dx: int, dy: int) -> None:
        if type(dx) is not int or type(dy) is not int:
            raise TypeError("scroll deltas must be integers")
        self.scroll_to(self._policy.offset_x + dx, self._policy.offset_y + dy)

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        return self._policy.measure(context, self.layout_node(), available)

    def on_arrange(self, context: LayoutContext, content: Rect) -> None:
        del content
        self._policy.offset_x = self._requested_offset.x
        self._policy.offset_y = self._requested_offset.y
        self._policy.arrange(context, self.layout_node(), self.arranged_rect)

    def inspect(self) -> dict[str, object]:
        output = super().inspect()
        output["scroll"] = {
            "offset_x": self.offset_x,
            "offset_y": self.offset_y,
            "viewport": {
                "width": self.viewport.width,
                "height": self.viewport.height,
            },
            "content_extent": {
                "width": self.content_extent.width,
                "height": self.content_extent.height,
            },
        }
        return output


__all__ = ["Dock", "Overlay", "ScrollView", "Stack"]
