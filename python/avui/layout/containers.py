"""Complete Table 5.6 container layout policies (AVUI-LAY-002/011)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import TypeVar, cast

from avui.core import Point, Rect, Size, Visibility
from avui.errors import ArgumentError

from .box import BoxModel, resolve_box
from .distribute import Track, distribute
from .inspect import LayoutRecord
from .node import Axis, LayoutContext, LayoutNode, cross_axis, extent_on
from .overflow import resolve_overflow
from .units import (
    MAX_CELLS_VALUE,
    MAX_FR_WEIGHT,
    Length,
    LengthKind,
    resolve_absolute,
    resolve_bound,
)

_INT32_MAX = 2**31 - 1
_INT32_MIN = -(2**31)
MAX_GRID_TRACKS = 4096
_MAX_LAYOUT_ITEMS = MAX_GRID_TRACKS

_T = TypeVar("_T")


def _container_argument(
    message: str,
    parameter: str,
    source: str,
    *,
    context: Mapping[str, object] | None = None,
) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
        context=context,
    )


def _bounded_integer(
    value: object,
    parameter: str,
    source: str,
    minimum: int,
    maximum: int,
    description: str,
) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise _container_argument(
            f"{description} must be an integer in [{minimum}, {maximum}]",
            parameter,
            source,
            context={"minimum": minimum, "maximum": maximum},
        )
    return value


def _layout_index(value: object, parameter: str, source: str) -> int:
    return _bounded_integer(
        value,
        parameter,
        source,
        0,
        _MAX_LAYOUT_ITEMS - 1,
        "layout child index",
    )


def _typed_layout_list(
    value: object,
    expected: type[_T],
    parameter: str,
    source: str,
    description: str,
) -> list[_T]:
    if not isinstance(value, list):
        raise _container_argument(
            f"{description} must be a list",
            parameter,
            source,
        )
    if len(value) > _MAX_LAYOUT_ITEMS:
        raise _container_argument(
            f"{description} exceeds the {_MAX_LAYOUT_ITEMS}-item bound",
            parameter,
            source,
            context={"maximum_items": _MAX_LAYOUT_ITEMS},
        )
    for index, item in enumerate(value):
        if not isinstance(item, expected):
            raise _container_argument(
                f"{description} must contain {expected.__name__} values",
                f"{parameter}[{index}]",
                source,
            )
    return cast(list[_T], value)


def _integer_layout_list(
    value: object,
    parameter: str,
    source: str,
    minimum: int,
    maximum: int,
    description: str,
) -> list[int]:
    if not isinstance(value, list):
        raise _container_argument(
            f"{description} must be a list",
            parameter,
            source,
        )
    if len(value) > _MAX_LAYOUT_ITEMS:
        raise _container_argument(
            f"{description} exceeds the {_MAX_LAYOUT_ITEMS}-item bound",
            parameter,
            source,
            context={"maximum_items": _MAX_LAYOUT_ITEMS},
        )
    for index, item in enumerate(value):
        _bounded_integer(
            item,
            f"{parameter}[{index}]",
            source,
            minimum,
            maximum,
            description,
        )
    return cast(list[int], value)


def _measure_arguments(
    context: object,
    node: object,
    available: object,
    source: str,
) -> tuple[LayoutContext, LayoutNode, Size]:
    if not isinstance(context, LayoutContext):
        raise _container_argument(
            "layout measure context must be a LayoutContext",
            "context",
            source,
        )
    if not isinstance(node, LayoutNode):
        raise _container_argument(
            "layout measure node must be a LayoutNode",
            "node",
            source,
        )
    if not isinstance(available, Size):
        raise _container_argument(
            "layout measure available must be a Size",
            "available",
            source,
        )
    return context, node, available


def _arrange_arguments(
    context: object,
    node: object,
    frame: object,
    source: str,
) -> tuple[LayoutContext, LayoutNode, Rect]:
    if not isinstance(context, LayoutContext):
        raise _container_argument(
            "layout arrange context must be a LayoutContext",
            "context",
            source,
        )
    if not isinstance(node, LayoutNode):
        raise _container_argument(
            "layout arrange node must be a LayoutNode",
            "node",
            source,
        )
    if not isinstance(frame, Rect):
        raise _container_argument(
            "layout arrange frame must be a Rect",
            "frame",
            source,
        )
    return context, node, frame


def _layout_children(node: LayoutNode) -> list[int]:
    return [
        index
        for index, child in enumerate(node.children)
        if child.visibility is not Visibility.COLLAPSED
    ]


def _zero_arrange_collapsed(context: LayoutContext, node: LayoutNode) -> None:
    for child in node.children:
        if child.visibility is Visibility.COLLAPSED:
            child.arrange(context, Rect())


def _record_child(
    context: LayoutContext,
    child: LayoutNode,
    arranged_by: str,
    requested: Length | None,
    constraint: Size,
    frame: Rect,
) -> None:
    if context.recorder is None:
        return
    box = resolve_box(frame, child.box_model)
    overflow = resolve_overflow(
        child.overflow_policy(Axis.HORIZONTAL),
        child.overflow_policy(Axis.VERTICAL),
        child.measured_size,
        box.content.size,
        child.ellipsis_placement,
        context.reduced_motion,
    )
    context.recorder.record(
        LayoutRecord(
            child.identifier,
            arranged_by,
            str(requested) if requested is not None else None,
            constraint,
            child.measured_size,
            frame,
            box.content,
            child.box_model,
            box.collapsed,
            overflow.clipped_x or overflow.clipped_y,
            overflow,
            context.cause,
            child.source_location,
            context.epoch,
            context.pass_number,
        )
    )


def _clamp_size(value: Size, maximum: Size) -> Size:
    return Size(min(value.width, maximum.width), min(value.height, maximum.height))


def _content_available(available: Size, box: BoxModel) -> Size:
    return resolve_box(Rect(Point(), available), box).content.size


def _add_box(content: Size, box: BoxModel, available: Size) -> Size:
    return _clamp_size(
        Size(
            min(
                content.width
                + box.margin.horizontal
                + box.border.horizontal
                + box.padding.horizontal,
                _INT32_MAX,
            ),
            min(
                content.height
                + box.margin.vertical
                + box.border.vertical
                + box.padding.vertical,
                _INT32_MAX,
            ),
        ),
        available,
    )


def _clamped_desired(length: Length, desired: int, available: int) -> int:
    if length.kind is not LengthKind.MINMAX:
        return desired
    minimum = resolve_bound(length.minimum, available)
    maximum = resolve_bound(length.maximum, available)
    return min(max(desired, minimum), maximum)


def _saturating_int32(value: int) -> int:
    return min(max(value, 0), _INT32_MAX)


def _saturating_coordinate(value: int) -> int:
    return min(max(value, _INT32_MIN), _INT32_MAX)


@dataclass(slots=True)
class StackLayout:
    axis: Axis = Axis.VERTICAL
    tracks: list[Length] = field(default_factory=list)
    gap: int = 0
    cross_fill: bool = True
    _last_constraints: list[Size] = field(default_factory=list, init=False)

    def __post_init__(self) -> None:
        self.tracks = list(self._validate("avui.layout.StackLayout"))

    def _validate(self, source: str) -> list[Length]:
        if not isinstance(self.axis, Axis):
            raise _container_argument(
                "stack axis must be an Axis",
                "axis",
                source,
            )
        tracks = _typed_layout_list(
            self.tracks,
            Length,
            "tracks",
            source,
            "stack tracks",
        )
        _bounded_integer(
            self.gap,
            "gap",
            source,
            0,
            _INT32_MAX,
            "stack gap",
        )
        if type(self.cross_fill) is not bool:
            raise _container_argument(
                "stack cross_fill must be a boolean",
                "cross_fill",
                source,
            )
        return tracks

    @property
    def name(self) -> str:
        self._validate("avui.layout.StackLayout.name")
        return self._name()

    def _name(self) -> str:
        return f"stack:{self.axis.value}"

    def track_for(self, child_index: int) -> Length:
        source = "avui.layout.StackLayout.track_for"
        index = _layout_index(child_index, "child_index", source)
        self._validate(source)
        return self._track_at(index)

    def _track_at(self, child_index: int) -> Length:
        return (
            self.tracks[child_index]
            if child_index < len(self.tracks)
            else Length.auto()
        )

    def measure(
        self, context: LayoutContext, node: LayoutNode, available: Size
    ) -> Size:
        source = "avui.layout.StackLayout.measure"
        context, node, available = _measure_arguments(context, node, available, source)
        self._validate(source)
        constraints: list[Size] = []
        content_available = _content_available(available, node.box_model)
        visible = _layout_children(node)
        main_available = extent_on(content_available, self.axis)
        cross = cross_axis(self.axis)
        cross_available = extent_on(content_available, cross)
        main_sum = self.gap * max(len(visible) - 1, 0)
        cross_max = 0
        for index in visible:
            child = node.children[index]
            length = self._track_at(index)
            constraint_main = main_available
            if length.effective_kind in {LengthKind.CELLS, LengthKind.PERCENT}:
                desired_main = _clamped_desired(
                    length,
                    resolve_absolute(length, main_available),
                    main_available,
                )
                constraint_main = desired_main
            else:
                desired_main = -1
            constraint = (
                Size(cross_available, min(constraint_main, content_available.height))
                if self.axis is Axis.VERTICAL
                else Size(
                    min(constraint_main, content_available.width), cross_available
                )
            )
            constraints.append(constraint)
            measured = child.measure(context, constraint)
            if desired_main < 0:
                desired_main = _clamped_desired(
                    length, extent_on(measured, self.axis), main_available
                )
            main_sum += max(desired_main, 0)
            cross_max = max(cross_max, extent_on(measured, cross))
        main = min(main_sum, main_available)
        cross_extent = (
            cross_available if self.cross_fill else min(cross_max, cross_available)
        )
        content_measured = (
            Size(cross_extent, main)
            if self.axis is Axis.VERTICAL
            else Size(main, cross_extent)
        )
        self._last_constraints = constraints
        return _add_box(content_measured, node.box_model, available)

    def arrange(self, context: LayoutContext, node: LayoutNode, frame: Rect) -> None:
        source = "avui.layout.StackLayout.arrange"
        context, node, frame = _arrange_arguments(context, node, frame, source)
        self._validate(source)
        box = resolve_box(frame, node.box_model)
        _zero_arrange_collapsed(context, node)
        visible = _layout_children(node)
        if box.collapsed or not visible:
            for index in visible:
                child = node.children[index]
                _record_child(
                    context,
                    child,
                    self._name(),
                    self._track_at(index),
                    Size(),
                    box.content,
                )
                child.arrange(context, box.content)
            return
        cross = cross_axis(self.axis)
        main_extent = extent_on(box.content.size, self.axis)
        cross_extent = extent_on(box.content.size, cross)
        tracks = [
            Track(
                self._track_at(index),
                (
                    extent_on(node.children[index].measured_size, self.axis)
                    if self._track_at(index).effective_kind is LengthKind.AUTO
                    else 0
                ),
            )
            for index in visible
        ]
        distribution = distribute(tracks, main_extent, self.gap)
        cursor = (
            box.content.origin.x
            if self.axis is Axis.HORIZONTAL
            else box.content.origin.y
        )
        for ordinal, index in enumerate(visible):
            child = node.children[index]
            extent = distribution.extents[ordinal]
            cross_size = (
                cross_extent
                if self.cross_fill
                else min(extent_on(child.measured_size, cross), cross_extent)
            )
            child_frame = (
                Rect.from_xywh(box.content.origin.x, cursor, cross_size, extent)
                if self.axis is Axis.VERTICAL
                else Rect.from_xywh(cursor, box.content.origin.y, extent, cross_size)
            )
            constraint = (
                self._last_constraints[ordinal]
                if ordinal < len(self._last_constraints)
                else Size()
            )
            _record_child(
                context,
                child,
                self._name(),
                self._track_at(index),
                constraint,
                child_frame,
            )
            child.arrange(context, child_frame)
            cursor += extent + self.gap


class DockEdge(str, Enum):
    TOP = "top"
    BOTTOM = "bottom"
    LEFT = "left"
    RIGHT = "right"
    FILL = "fill"


@dataclass(slots=True)
class DockLayout:
    edges: list[DockEdge] = field(default_factory=list)
    extents: list[Length] = field(default_factory=list)
    _last_constraints: list[Size] = field(default_factory=list, init=False)

    def __post_init__(self) -> None:
        edges, extents = self._validate("avui.layout.DockLayout")
        self.edges = list(edges)
        self.extents = list(extents)

    def _validate(self, source: str) -> tuple[list[DockEdge], list[Length]]:
        edges = _typed_layout_list(
            self.edges,
            DockEdge,
            "edges",
            source,
            "dock edges",
        )
        extents = _typed_layout_list(
            self.extents,
            Length,
            "extents",
            source,
            "dock extents",
        )
        return edges, extents

    def edge_for(self, child_index: int) -> DockEdge:
        source = "avui.layout.DockLayout.edge_for"
        index = _layout_index(child_index, "child_index", source)
        self._validate(source)
        return self._edge_at(index)

    def _edge_at(self, child_index: int) -> DockEdge:
        return (
            self.edges[child_index] if child_index < len(self.edges) else DockEdge.TOP
        )

    def extent_for(self, child_index: int) -> Length | None:
        source = "avui.layout.DockLayout.extent_for"
        index = _layout_index(child_index, "child_index", source)
        self._validate(source)
        return self._extent_at(index)

    def _extent_at(self, child_index: int) -> Length | None:
        return self.extents[child_index] if child_index < len(self.extents) else None

    def _fill_ordinal(self, visible: Sequence[int]) -> int:
        for ordinal, index in enumerate(visible):
            if self._edge_at(index) is DockEdge.FILL:
                return ordinal
        return len(visible) - 1

    def measure(
        self, context: LayoutContext, node: LayoutNode, available: Size
    ) -> Size:
        source = "avui.layout.DockLayout.measure"
        context, node, available = _measure_arguments(context, node, available, source)
        self._validate(source)
        constraints: list[Size] = []
        content_available = _content_available(available, node.box_model)
        visible = _layout_children(node)
        if not visible:
            self._last_constraints = constraints
            return _add_box(Size(), node.box_model, available)
        fill = self._fill_ordinal(visible)
        top_height = bottom_height = left_width = right_width = 0
        side_height = across_width = fill_width = fill_height = 0
        for ordinal, index in enumerate(visible):
            child = node.children[index]
            constraints.append(content_available)
            measured = child.measure(context, content_available)
            if ordinal == fill:
                fill_width, fill_height = measured.width, measured.height
                continue
            edge = self._edge_at(index)
            if edge is DockEdge.TOP:
                top_height += measured.height
                across_width = max(across_width, measured.width)
            elif edge is DockEdge.BOTTOM:
                bottom_height += measured.height
                across_width = max(across_width, measured.width)
            elif edge is DockEdge.LEFT:
                left_width += measured.width
                side_height = max(side_height, measured.height)
            elif edge is DockEdge.RIGHT:
                right_width += measured.width
                side_height = max(side_height, measured.height)
        measured = Size(
            min(max(across_width, left_width + fill_width + right_width), _INT32_MAX),
            min(top_height + bottom_height + max(fill_height, side_height), _INT32_MAX),
        )
        self._last_constraints = constraints
        return _add_box(measured, node.box_model, available)

    def arrange(self, context: LayoutContext, node: LayoutNode, frame: Rect) -> None:
        source = "avui.layout.DockLayout.arrange"
        context, node, frame = _arrange_arguments(context, node, frame, source)
        self._validate(source)
        box = resolve_box(frame, node.box_model)
        _zero_arrange_collapsed(context, node)
        visible = _layout_children(node)
        if not visible:
            return
        fill_ordinal = self._fill_ordinal(visible)
        remaining = box.content
        for ordinal, index in enumerate(visible):
            child = node.children[index]
            if ordinal == fill_ordinal:
                continue
            edge = self._edge_at(index)
            configured = self._extent_at(index)
            if edge is DockEdge.FILL:
                zero = Rect(remaining.origin, Size())
                _record_child(context, child, "dock", configured, remaining.size, zero)
                child.arrange(context, zero)
                continue
            axis = (
                Axis.VERTICAL
                if edge in {DockEdge.TOP, DockEdge.BOTTOM}
                else Axis.HORIZONTAL
            )
            remaining_extent = extent_on(remaining.size, axis)
            claim = extent_on(child.measured_size, axis)
            if (
                configured is not None
                and configured.effective_kind is not LengthKind.AUTO
            ):
                if configured.effective_kind in {LengthKind.FR, LengthKind.FILL}:
                    claim = remaining_extent
                else:
                    claim = resolve_absolute(configured, remaining_extent)
            claim = min(max(claim, 0), remaining_extent)
            if edge is DockEdge.TOP:
                strip = Rect.from_xywh(
                    remaining.origin.x,
                    remaining.origin.y,
                    remaining.size.width,
                    claim,
                )
                remaining = Rect.from_xywh(
                    remaining.origin.x,
                    remaining.origin.y + claim,
                    remaining.size.width,
                    remaining.size.height - claim,
                )
            elif edge is DockEdge.BOTTOM:
                strip = Rect.from_xywh(
                    remaining.origin.x,
                    remaining.bottom - claim,
                    remaining.size.width,
                    claim,
                )
                remaining = Rect.from_xywh(
                    remaining.origin.x,
                    remaining.origin.y,
                    remaining.size.width,
                    remaining.size.height - claim,
                )
            elif edge is DockEdge.LEFT:
                strip = Rect.from_xywh(
                    remaining.origin.x,
                    remaining.origin.y,
                    claim,
                    remaining.size.height,
                )
                remaining = Rect.from_xywh(
                    remaining.origin.x + claim,
                    remaining.origin.y,
                    remaining.size.width - claim,
                    remaining.size.height,
                )
            else:
                strip = Rect.from_xywh(
                    remaining.right - claim,
                    remaining.origin.y,
                    claim,
                    remaining.size.height,
                )
                remaining = Rect.from_xywh(
                    remaining.origin.x,
                    remaining.origin.y,
                    remaining.size.width - claim,
                    remaining.size.height,
                )
            constraint = (
                self._last_constraints[ordinal]
                if ordinal < len(self._last_constraints)
                else Size()
            )
            _record_child(context, child, "dock", configured, constraint, strip)
            child.arrange(context, strip)
        fill_index = visible[fill_ordinal]
        fill_child = node.children[fill_index]
        _record_child(
            context,
            fill_child,
            "dock",
            self._extent_at(fill_index),
            remaining.size,
            remaining,
        )
        fill_child.arrange(context, remaining)


@dataclass(frozen=True, slots=True)
class OverlayPlacement:
    origin: Point = Point()
    size: Size = Size()

    def __post_init__(self) -> None:
        source = "avui.layout.OverlayPlacement"
        if not isinstance(self.origin, Point):
            raise _container_argument(
                "overlay placement origin must be a Point",
                "origin",
                source,
            )
        if not isinstance(self.size, Size):
            raise _container_argument(
                "overlay placement size must be a Size",
                "size",
                source,
            )


@dataclass(slots=True)
class OverlayLayout:
    placements: list[OverlayPlacement] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.placements = list(self._validate("avui.layout.OverlayLayout"))

    def _validate(self, source: str) -> list[OverlayPlacement]:
        return _typed_layout_list(
            self.placements,
            OverlayPlacement,
            "placements",
            source,
            "overlay placements",
        )

    def measure(
        self, context: LayoutContext, node: LayoutNode, available: Size
    ) -> Size:
        source = "avui.layout.OverlayLayout.measure"
        context, node, available = _measure_arguments(context, node, available, source)
        self._validate(source)
        content_available = _content_available(available, node.box_model)
        width = height = 0
        for index in _layout_children(node):
            child = node.children[index]
            measured = child.measure(context, content_available)
            placement = (
                self.placements[index]
                if index < len(self.placements)
                else OverlayPlacement(size=content_available)
            )
            width = max(
                width, placement.origin.x + min(placement.size.width, measured.width)
            )
            height = max(
                height,
                placement.origin.y + min(placement.size.height, measured.height),
            )
        content_measured = Size(
            min(max(width, 0), content_available.width),
            min(max(height, 0), content_available.height),
        )
        return _add_box(content_measured, node.box_model, available)

    def arrange(self, context: LayoutContext, node: LayoutNode, frame: Rect) -> None:
        source = "avui.layout.OverlayLayout.arrange"
        context, node, frame = _arrange_arguments(context, node, frame, source)
        self._validate(source)
        box = resolve_box(frame, node.box_model)
        _zero_arrange_collapsed(context, node)
        for index in _layout_children(node):
            child = node.children[index]
            placement = (
                self.placements[index]
                if index < len(self.placements)
                else OverlayPlacement(size=box.content.size)
            )
            declared = Rect(
                Point(
                    box.content.origin.x + placement.origin.x,
                    box.content.origin.y + placement.origin.y,
                ),
                placement.size,
            )
            clipped = declared.intersection(box.content)
            _record_child(context, child, "overlay", None, box.content.size, clipped)
            child.arrange(context, clipped)


@dataclass(slots=True)
class ScrollLayout:
    scroll_x: bool = False
    scroll_y: bool = True
    offset_x: int = 0
    offset_y: int = 0
    _last_viewport: Size = field(default=Size(), init=False)
    _last_extent: Size = field(default=Size(), init=False)
    _last_constraint: Size = field(default=Size(), init=False)

    SCROLLED_AXIS_EXTENT = MAX_CELLS_VALUE

    def __post_init__(self) -> None:
        self._validate("avui.layout.ScrollLayout")

    def _validate(self, source: str) -> None:
        for name in ("scroll_x", "scroll_y"):
            if type(getattr(self, name)) is not bool:
                raise _container_argument(
                    f"scroll {name} must be a boolean",
                    name,
                    source,
                )
        for name in ("offset_x", "offset_y"):
            _bounded_integer(
                getattr(self, name),
                name,
                source,
                _INT32_MIN,
                _INT32_MAX,
                f"scroll {name}",
            )

    @property
    def viewport(self) -> Size:
        return self._last_viewport

    @property
    def content_extent(self) -> Size:
        return self._last_extent

    def _clamp_offsets(self) -> None:
        self.offset_x = max(
            0,
            min(
                self.offset_x,
                max(0, self._last_extent.width - self._last_viewport.width),
            ),
        )
        self.offset_y = max(
            0,
            min(
                self.offset_y,
                max(0, self._last_extent.height - self._last_viewport.height),
            ),
        )

    def set_offsets(self, x: int, y: int) -> None:
        source = "avui.layout.ScrollLayout.set_offsets"
        selected_x = _bounded_integer(
            x,
            "x",
            source,
            _INT32_MIN,
            _INT32_MAX,
            "scroll x offset",
        )
        selected_y = _bounded_integer(
            y,
            "y",
            source,
            _INT32_MIN,
            _INT32_MAX,
            "scroll y offset",
        )
        self.offset_x, self.offset_y = selected_x, selected_y
        self._clamp_offsets()

    def measure(
        self, context: LayoutContext, node: LayoutNode, available: Size
    ) -> Size:
        source = "avui.layout.ScrollLayout.measure"
        context, node, available = _measure_arguments(context, node, available, source)
        self._validate(source)
        content_available = _content_available(available, node.box_model)
        visible = _layout_children(node)
        if not visible:
            self._last_constraint = Size()
            return _add_box(Size(), node.box_model, available)
        constraint = Size(
            self.SCROLLED_AXIS_EXTENT if self.scroll_x else content_available.width,
            self.SCROLLED_AXIS_EXTENT if self.scroll_y else content_available.height,
        )
        measured = node.children[visible[0]].measure(context, constraint)
        self._last_constraint = constraint
        return _add_box(
            Size(
                min(measured.width, content_available.width),
                min(measured.height, content_available.height),
            ),
            node.box_model,
            available,
        )

    def arrange(self, context: LayoutContext, node: LayoutNode, frame: Rect) -> None:
        source = "avui.layout.ScrollLayout.arrange"
        context, node, frame = _arrange_arguments(context, node, frame, source)
        self._validate(source)
        box = resolve_box(frame, node.box_model)
        _zero_arrange_collapsed(context, node)
        visible = _layout_children(node)
        if not visible:
            self._last_viewport = box.content.size
            self._last_extent = Size()
            self._clamp_offsets()
            return
        child = node.children[visible[0]]
        measured = child.measured_size
        self._last_viewport = box.content.size
        self._last_extent = Size(
            max(measured.width, box.content.size.width)
            if self.scroll_x
            else box.content.size.width,
            max(measured.height, box.content.size.height)
            if self.scroll_y
            else box.content.size.height,
        )
        self._clamp_offsets()
        child_frame = Rect(
            Point(
                box.content.origin.x - self.offset_x,
                box.content.origin.y - self.offset_y,
            ),
            self._last_extent,
        )
        _record_child(
            context, child, "scroll", None, self._last_constraint, child_frame
        )
        child.arrange(context, child_frame)
        for index in visible[1:]:
            extra = node.children[index]
            empty = Rect(box.content.origin, Size())
            _record_child(context, extra, "scroll", None, Size(), empty)
            extra.arrange(context, empty)


class FlexJustify(str, Enum):
    START = "start"
    CENTER = "center"
    END = "end"
    SPACE_BETWEEN = "space-between"


class FlexAlign(str, Enum):
    AUTO = "auto"
    STRETCH = "stretch"
    START = "start"
    CENTER = "center"
    END = "end"


@dataclass(frozen=True, slots=True)
class FlexItem:
    grow: int = 0
    shrink: int = 1
    align_self: FlexAlign = FlexAlign.AUTO

    def __post_init__(self) -> None:
        source = "avui.layout.FlexItem"
        _bounded_integer(
            self.grow,
            "grow",
            source,
            0,
            MAX_FR_WEIGHT,
            "flex grow",
        )
        _bounded_integer(
            self.shrink,
            "shrink",
            source,
            0,
            MAX_FR_WEIGHT,
            "flex shrink",
        )
        if not isinstance(self.align_self, FlexAlign):
            raise _container_argument(
                "flex align_self must be a FlexAlign",
                "align_self",
                source,
            )


@dataclass(frozen=True, slots=True)
class _FlexAllocation:
    extents: tuple[int, ...]
    gaps: tuple[int, ...]
    leading: int = 0


def _add_weighted(extents: list[int], weights: Sequence[int], cells: int) -> None:
    counters = [0] * len(weights)
    total = sum(max(weight, 0) for weight in weights)
    while cells > 0 and total > 0:
        pick = -1
        for index, weight in enumerate(weights):
            if weight <= 0:
                continue
            counters[index] += weight
            if pick < 0 or counters[index] > counters[pick]:
                pick = index
        if pick < 0:
            break
        counters[pick] -= total
        extents[pick] += 1
        cells -= 1


def _remove_weighted(extents: list[int], weights: Sequence[int], cells: int) -> None:
    def remove(pass_weights: Sequence[int]) -> None:
        nonlocal cells
        counters = [0] * len(pass_weights)
        active = [
            pass_weights[index] > 0 and extents[index] > 0
            for index in range(len(pass_weights))
        ]
        total = sum(
            pass_weights[index] for index in range(len(pass_weights)) if active[index]
        )
        while cells > 0 and total > 0:
            requested = cells
            round_total = total
            removed = 0
            for index, weight in enumerate(pass_weights):
                if not active[index]:
                    continue
                share = requested * weight // round_total
                take = min(share, extents[index])
                extents[index] -= take
                removed += take
                if extents[index] == 0:
                    active[index] = False
            cells -= removed
            total = sum(
                pass_weights[index]
                for index in range(len(pass_weights))
                if active[index]
            )
            if cells == 0 or total == 0:
                continue
            pick = -1
            for index, weight in enumerate(pass_weights):
                if not active[index]:
                    continue
                counters[index] += weight
                if pick < 0 or counters[index] > counters[pick]:
                    pick = index
            if pick < 0:
                break
            counters[pick] -= total
            extents[pick] -= 1
            cells -= 1
            if extents[pick] == 0:
                active[pick] = False

    remove(weights)
    if cells > 0:
        remove([1 if extent > 0 else 0 for extent in extents])


def _allocate_flex(
    bases: Sequence[int],
    items: Sequence[FlexItem],
    available: int,
    gap: int,
    justify: FlexJustify,
) -> _FlexAllocation:
    extents = [max(value, 0) for value in bases]
    gaps = [max(gap, 0)] * max(len(bases) - 1, 0)
    gap_total = max(gap, 0) * max(len(bases) - 1, 0)
    track_space = max(available - gap_total, 0)
    base_total = sum(extents)
    if base_total > track_space:
        _remove_weighted(
            extents, [max(item.shrink, 0) for item in items], base_total - track_space
        )
        return _FlexAllocation(tuple(extents), tuple(gaps))
    slack = track_space - base_total
    grow = [max(item.grow, 0) for item in items]
    if any(grow):
        _add_weighted(extents, grow, slack)
        return _FlexAllocation(tuple(extents), tuple(gaps))
    leading = 0
    if justify is FlexJustify.CENTER:
        leading = slack // 2
    elif justify is FlexJustify.END:
        leading = slack
    elif justify is FlexJustify.SPACE_BETWEEN and gaps:
        each, remainder = divmod(slack, len(gaps))
        gaps = [
            value + each + (1 if index < remainder else 0)
            for index, value in enumerate(gaps)
        ]
    return _FlexAllocation(tuple(extents), tuple(gaps), leading)


@dataclass(slots=True)
class FlexLayout:
    axis: Axis = Axis.HORIZONTAL
    gap: int = 0
    justify: FlexJustify = FlexJustify.START
    align_items: FlexAlign = FlexAlign.STRETCH
    items: list[FlexItem] = field(default_factory=list)
    _last_constraints: list[Size] = field(default_factory=list, init=False)
    _last_bases: list[int] = field(default_factory=list, init=False)

    def __post_init__(self) -> None:
        self.items = list(self._validate("avui.layout.FlexLayout"))

    def _validate(self, source: str) -> list[FlexItem]:
        if not isinstance(self.axis, Axis):
            raise _container_argument(
                "flex axis must be an Axis",
                "axis",
                source,
            )
        _bounded_integer(
            self.gap,
            "gap",
            source,
            0,
            _INT32_MAX,
            "flex gap",
        )
        if not isinstance(self.justify, FlexJustify):
            raise _container_argument(
                "flex justify must be a FlexJustify",
                "justify",
                source,
            )
        if not isinstance(self.align_items, FlexAlign):
            raise _container_argument(
                "flex align_items must be a FlexAlign",
                "align_items",
                source,
            )
        return _typed_layout_list(
            self.items,
            FlexItem,
            "items",
            source,
            "flex items",
        )

    def item_for(self, child_index: int) -> FlexItem:
        source = "avui.layout.FlexLayout.item_for"
        index = _layout_index(child_index, "child_index", source)
        self._validate(source)
        return self._item_at(index)

    def _item_at(self, child_index: int) -> FlexItem:
        return self.items[child_index] if child_index < len(self.items) else FlexItem()

    def measure(
        self, context: LayoutContext, node: LayoutNode, available: Size
    ) -> Size:
        source = "avui.layout.FlexLayout.measure"
        context, node, available = _measure_arguments(context, node, available, source)
        self._validate(source)
        constraints: list[Size] = []
        bases: list[int] = []
        content_available = _content_available(available, node.box_model)
        visible = _layout_children(node)
        cross = cross_axis(self.axis)
        intrinsic_main = self.gap * max(len(visible) - 1, 0)
        intrinsic_cross = 0
        visible_items: list[FlexItem] = []
        for index in visible:
            measured = node.children[index].measure(context, content_available)
            basis = extent_on(measured, self.axis)
            bases.append(basis)
            visible_items.append(self._item_at(index))
            intrinsic_main += basis
            intrinsic_cross = max(intrinsic_cross, extent_on(measured, cross))
        allocation = _allocate_flex(
            bases,
            visible_items,
            extent_on(content_available, self.axis),
            self.gap,
            self.justify,
        )
        for ordinal, index in enumerate(visible):
            extent = allocation.extents[ordinal]
            constraint = (
                Size(extent, content_available.height)
                if self.axis is Axis.HORIZONTAL
                else Size(content_available.width, extent)
            )
            constraints.append(constraint)
            node.children[index].measure(context, constraint)
        measured_main = min(intrinsic_main, extent_on(content_available, self.axis))
        measured_cross = min(intrinsic_cross, extent_on(content_available, cross))
        measured = (
            Size(measured_main, measured_cross)
            if self.axis is Axis.HORIZONTAL
            else Size(measured_cross, measured_main)
        )
        self._last_bases = bases
        self._last_constraints = constraints
        return _add_box(measured, node.box_model, available)

    def arrange(self, context: LayoutContext, node: LayoutNode, frame: Rect) -> None:
        source = "avui.layout.FlexLayout.arrange"
        context, node, frame = _arrange_arguments(context, node, frame, source)
        self._validate(source)
        box = resolve_box(frame, node.box_model)
        _zero_arrange_collapsed(context, node)
        visible = _layout_children(node)
        if not visible:
            return
        if box.collapsed:
            for index in visible:
                child = node.children[index]
                _record_child(context, child, "flex", None, Size(), box.content)
                child.arrange(context, box.content)
            return
        bases = [
            self._last_bases[ordinal]
            if ordinal < len(self._last_bases)
            else extent_on(node.children[index].measured_size, self.axis)
            for ordinal, index in enumerate(visible)
        ]
        visible_items = [self._item_at(index) for index in visible]
        allocation = _allocate_flex(
            bases,
            visible_items,
            extent_on(box.content.size, self.axis),
            self.gap,
            self.justify,
        )
        cross = cross_axis(self.axis)
        cross_extent = extent_on(box.content.size, cross)
        cursor = (
            box.content.origin.x
            if self.axis is Axis.HORIZONTAL
            else box.content.origin.y
        ) + allocation.leading
        for ordinal, index in enumerate(visible):
            child = node.children[index]
            align = visible_items[ordinal].align_self
            if align is FlexAlign.AUTO:
                align = (
                    FlexAlign.STRETCH
                    if self.align_items is FlexAlign.AUTO
                    else self.align_items
                )
            cross_size = cross_extent
            cross_offset = 0
            if align is not FlexAlign.STRETCH:
                cross_size = min(extent_on(child.measured_size, cross), cross_extent)
                if align is FlexAlign.CENTER:
                    cross_offset = (cross_extent - cross_size) // 2
                elif align is FlexAlign.END:
                    cross_offset = cross_extent - cross_size
            extent = allocation.extents[ordinal]
            child_frame = (
                Rect.from_xywh(
                    cursor,
                    box.content.origin.y + cross_offset,
                    extent,
                    cross_size,
                )
                if self.axis is Axis.HORIZONTAL
                else Rect.from_xywh(
                    box.content.origin.x + cross_offset,
                    cursor,
                    cross_size,
                    extent,
                )
            )
            constraint = (
                self._last_constraints[ordinal]
                if ordinal < len(self._last_constraints)
                else Size()
            )
            _record_child(context, child, "flex", None, constraint, child_frame)
            child.arrange(context, child_frame)
            cursor += extent
            if ordinal < len(allocation.gaps):
                cursor += allocation.gaps[ordinal]


@dataclass(frozen=True, slots=True)
class GridPlacement:
    row: int = 0
    column: int = 0
    row_span: int = 1
    column_span: int = 1

    def __post_init__(self) -> None:
        source = "avui.layout.GridPlacement"
        row = _bounded_integer(
            self.row,
            "row",
            source,
            0,
            MAX_GRID_TRACKS - 1,
            "grid row",
        )
        column = _bounded_integer(
            self.column,
            "column",
            source,
            0,
            MAX_GRID_TRACKS - 1,
            "grid column",
        )
        row_span = _bounded_integer(
            self.row_span,
            "row_span",
            source,
            1,
            MAX_GRID_TRACKS,
            "grid row span",
        )
        column_span = _bounded_integer(
            self.column_span,
            "column_span",
            source,
            1,
            MAX_GRID_TRACKS,
            "grid column span",
        )
        _checked_grid_end(row, row_span, "row_span", source)
        _checked_grid_end(column, column_span, "column_span", source)


@dataclass(slots=True)
class _GridSolution:
    placements: list[GridPlacement] = field(default_factory=list)
    row_extents: tuple[int, ...] = ()
    column_extents: tuple[int, ...] = ()
    used_width: int = 0
    used_height: int = 0


def _grid_track(declared: Sequence[Length], index: int) -> Length:
    return declared[index] if index < len(declared) else Length.auto()


def _checked_grid_end(
    start: int,
    span: int,
    parameter: str,
    source: str,
) -> int:
    if span <= 0 or start >= MAX_GRID_TRACKS or span > MAX_GRID_TRACKS - start:
        raise _container_argument(
            "grid placement exceeds the 4096-track bound",
            parameter,
            source,
            context={"maximum_tracks": MAX_GRID_TRACKS, "start": start},
        )
    return start + span


def _grid_track_seed(length: Length, intrinsic: int, available: int) -> int:
    if length.effective_kind in {LengthKind.CELLS, LengthKind.PERCENT}:
        return resolve_absolute(length, available)
    if length.effective_kind is LengthKind.AUTO:
        return _clamped_desired(length, intrinsic, available)
    if length.effective_kind in {LengthKind.FR, LengthKind.FILL}:
        return (
            resolve_bound(length.minimum, available)
            if length.kind is LengthKind.MINMAX
            else 0
        )
    raise AssertionError("minmax must be unwrapped")


def _span_extent(extents: Sequence[int], start: int, span: int, gap: int) -> int:
    return _saturating_int32(
        sum(extents[start : start + span]) + max(gap, 0) * (span - 1)
    )


def _grid_intrinsics(
    node: LayoutNode,
    visible: Sequence[int],
    placements: Sequence[GridPlacement],
    declared: Sequence[Length],
    count: int,
    axis: Axis,
    available: int,
    gap: int,
) -> list[int]:
    intrinsic = [0] * count
    for ordinal, child_index in enumerate(visible):
        placement = placements[ordinal]
        start = placement.column if axis is Axis.HORIZONTAL else placement.row
        span = placement.column_span if axis is Axis.HORIZONTAL else placement.row_span
        if span == 1 and _grid_track(declared, start).effective_kind is LengthKind.AUTO:
            intrinsic[start] = max(
                intrinsic[start],
                extent_on(node.children[child_index].measured_size, axis),
            )
    for ordinal, child_index in enumerate(visible):
        placement = placements[ordinal]
        start = placement.column if axis is Axis.HORIZONTAL else placement.row
        span = placement.column_span if axis is Axis.HORIZONTAL else placement.row_span
        if span <= 1:
            continue
        eligible: list[int] = []
        seeded = max(gap, 0) * (span - 1)
        for index in range(start, start + span):
            length = _grid_track(declared, index)
            seeded += _grid_track_seed(length, intrinsic[index], available)
            if length.effective_kind is LengthKind.AUTO:
                eligible.append(index)
        requested = extent_on(node.children[child_index].measured_size, axis)
        residue = _saturating_int32(requested - seeded)
        if residue == 0 or not eligible:
            continue
        each, remainder = divmod(residue, len(eligible))
        for ordinal_index, index in enumerate(eligible):
            intrinsic[index] = _saturating_int32(
                intrinsic[index] + each + (1 if ordinal_index < remainder else 0)
            )
    return intrinsic


def _resolve_grid_axis(
    declared: Sequence[Length],
    intrinsic: Sequence[int],
    available: int,
    gap: int,
) -> tuple[tuple[int, ...], int]:
    tracks = [
        Track(_grid_track(declared, index), value)
        for index, value in enumerate(intrinsic)
    ]
    distribution = distribute(tracks, available, gap)
    if distribution.over_constrained:
        total = max(gap, 0) * max(len(intrinsic) - 1, 0) + sum(distribution.extents)
        used = min(max(available, 0), _saturating_int32(total))
    else:
        used = max(available, 0) - distribution.trailing_slack
    return distribution.extents, used


@dataclass(slots=True)
class GridLayout:
    rows: list[Length] = field(default_factory=list)
    columns: list[Length] = field(default_factory=list)
    placements: list[GridPlacement] = field(default_factory=list)
    row_gap: int = 0
    column_gap: int = 0
    _last_constraints: list[Size] = field(default_factory=list, init=False)

    def __post_init__(self) -> None:
        rows, columns, placements = self._validate("avui.layout.GridLayout")
        self.rows = list(rows)
        self.columns = list(columns)
        self.placements = list(placements)

    def _validate(
        self, source: str
    ) -> tuple[list[Length], list[Length], list[GridPlacement]]:
        rows = _typed_layout_list(
            self.rows,
            Length,
            "rows",
            source,
            "grid rows",
        )
        columns = _typed_layout_list(
            self.columns,
            Length,
            "columns",
            source,
            "grid columns",
        )
        placements = _typed_layout_list(
            self.placements,
            GridPlacement,
            "placements",
            source,
            "grid placements",
        )
        _bounded_integer(
            self.row_gap,
            "row_gap",
            source,
            0,
            _INT32_MAX,
            "grid row gap",
        )
        _bounded_integer(
            self.column_gap,
            "column_gap",
            source,
            0,
            _INT32_MAX,
            "grid column gap",
        )
        return rows, columns, placements

    def placement_for(self, child_index: int, visible_ordinal: int) -> GridPlacement:
        source = "avui.layout.GridLayout.placement_for"
        index = _layout_index(child_index, "child_index", source)
        ordinal = _layout_index(visible_ordinal, "visible_ordinal", source)
        self._validate(source)
        return self._placement_at(index, ordinal)

    def _placement_at(self, child_index: int, visible_ordinal: int) -> GridPlacement:
        if child_index < len(self.placements):
            return self.placements[child_index]
        column_count = max(len(self.columns), 1)
        return GridPlacement(
            visible_ordinal // column_count, visible_ordinal % column_count
        )

    def _solve(
        self, node: LayoutNode, visible: Sequence[int], available: Size
    ) -> _GridSolution:
        row_count = len(self.rows)
        column_count = len(self.columns)
        if row_count > MAX_GRID_TRACKS or column_count > MAX_GRID_TRACKS:
            parameter = "rows" if row_count > MAX_GRID_TRACKS else "columns"
            raise _container_argument(
                "grid declares more than 4096 tracks on an axis",
                parameter,
                "avui.layout.GridLayout._solve",
                context={"maximum_items": MAX_GRID_TRACKS},
            )
        placements: list[GridPlacement] = []
        for ordinal, child_index in enumerate(visible):
            placement = self._placement_at(child_index, ordinal)
            row_count = max(
                row_count,
                _checked_grid_end(
                    placement.row,
                    placement.row_span,
                    f"placements[{child_index}].row_span",
                    "avui.layout.GridLayout._solve",
                ),
            )
            column_count = max(
                column_count,
                _checked_grid_end(
                    placement.column,
                    placement.column_span,
                    f"placements[{child_index}].column_span",
                    "avui.layout.GridLayout._solve",
                ),
            )
            placements.append(placement)
        if not visible and row_count == 0 and column_count == 0:
            return _GridSolution()
        row_count = max(row_count, 1)
        column_count = max(column_count, 1)
        row_intrinsic = _grid_intrinsics(
            node,
            visible,
            placements,
            self.rows,
            row_count,
            Axis.VERTICAL,
            available.height,
            self.row_gap,
        )
        column_intrinsic = _grid_intrinsics(
            node,
            visible,
            placements,
            self.columns,
            column_count,
            Axis.HORIZONTAL,
            available.width,
            self.column_gap,
        )
        row_extents, used_height = _resolve_grid_axis(
            self.rows, row_intrinsic, available.height, self.row_gap
        )
        column_extents, used_width = _resolve_grid_axis(
            self.columns, column_intrinsic, available.width, self.column_gap
        )
        return _GridSolution(
            placements,
            row_extents,
            column_extents,
            used_width,
            used_height,
        )

    def measure(
        self, context: LayoutContext, node: LayoutNode, available: Size
    ) -> Size:
        source = "avui.layout.GridLayout.measure"
        context, node, available = _measure_arguments(context, node, available, source)
        self._validate(source)
        constraints: list[Size] = []
        content_available = _content_available(available, node.box_model)
        visible = _layout_children(node)
        for index in visible:
            node.children[index].measure(context, content_available)
        solution = self._solve(node, visible, content_available)
        for ordinal, index in enumerate(visible):
            placement = solution.placements[ordinal]
            constraint = Size(
                _span_extent(
                    solution.column_extents,
                    placement.column,
                    placement.column_span,
                    self.column_gap,
                ),
                _span_extent(
                    solution.row_extents,
                    placement.row,
                    placement.row_span,
                    self.row_gap,
                ),
            )
            constraints.append(constraint)
            node.children[index].measure(context, constraint)
        solution = self._solve(node, visible, content_available)
        self._last_constraints = constraints
        return _add_box(
            Size(solution.used_width, solution.used_height),
            node.box_model,
            available,
        )

    def arrange(self, context: LayoutContext, node: LayoutNode, frame: Rect) -> None:
        source = "avui.layout.GridLayout.arrange"
        context, node, frame = _arrange_arguments(context, node, frame, source)
        self._validate(source)
        box = resolve_box(frame, node.box_model)
        _zero_arrange_collapsed(context, node)
        visible = _layout_children(node)
        if not visible:
            return
        if box.collapsed:
            for index in visible:
                child = node.children[index]
                _record_child(context, child, "grid", None, Size(), box.content)
                child.arrange(context, box.content)
            return
        solution = self._solve(node, visible, box.content.size)
        row_positions = [box.content.origin.y] * len(solution.row_extents)
        column_positions = [box.content.origin.x] * len(solution.column_extents)
        for index in range(1, len(row_positions)):
            row_positions[index] = _saturating_coordinate(
                row_positions[index - 1]
                + solution.row_extents[index - 1]
                + self.row_gap
            )
        for index in range(1, len(column_positions)):
            column_positions[index] = _saturating_coordinate(
                column_positions[index - 1]
                + solution.column_extents[index - 1]
                + self.column_gap
            )
        for ordinal, index in enumerate(visible):
            child = node.children[index]
            placement = solution.placements[ordinal]
            child_frame = Rect.from_xywh(
                column_positions[placement.column],
                row_positions[placement.row],
                _span_extent(
                    solution.column_extents,
                    placement.column,
                    placement.column_span,
                    self.column_gap,
                ),
                _span_extent(
                    solution.row_extents,
                    placement.row,
                    placement.row_span,
                    self.row_gap,
                ),
            )
            constraint = (
                self._last_constraints[ordinal]
                if ordinal < len(self._last_constraints)
                else Size()
            )
            _record_child(context, child, "grid", None, constraint, child_frame)
            child.arrange(context, child_frame)


@dataclass(slots=True)
class FrameLayout:
    _last_constraint: Size = field(default=Size(), init=False)

    @staticmethod
    def _validate(node: LayoutNode, source: str) -> None:
        if len(node.children) > 1:
            raise _container_argument(
                "frame accepts at most one content child",
                "node.children",
                source,
                context={"maximum_items": 1, "actual_items": len(node.children)},
            )

    def measure(
        self, context: LayoutContext, node: LayoutNode, available: Size
    ) -> Size:
        source = "avui.layout.FrameLayout.measure"
        context, node, available = _measure_arguments(context, node, available, source)
        self._validate(node, source)
        constraint = _content_available(available, node.box_model)
        measured = Size()
        if node.children and node.children[0].visibility is not Visibility.COLLAPSED:
            measured = node.children[0].measure(context, constraint)
        self._last_constraint = constraint
        return _add_box(measured, node.box_model, available)

    def arrange(self, context: LayoutContext, node: LayoutNode, frame: Rect) -> None:
        source = "avui.layout.FrameLayout.arrange"
        context, node, frame = _arrange_arguments(context, node, frame, source)
        self._validate(node, source)
        _zero_arrange_collapsed(context, node)
        if not node.children or node.children[0].visibility is Visibility.COLLAPSED:
            return
        child = node.children[0]
        content = resolve_box(frame, node.box_model).content
        _record_child(context, child, "frame", None, self._last_constraint, content)
        child.arrange(context, content)


@dataclass(slots=True)
class ViewStackLayout:
    active_index: int = 0
    _last_constraint: Size = field(default=Size(), init=False)

    def __post_init__(self) -> None:
        self._validate("avui.layout.ViewStackLayout")

    def _validate(self, source: str) -> None:
        _layout_index(self.active_index, "active_index", source)

    def _active(self, node: LayoutNode, source: str) -> LayoutNode | None:
        if not node.children:
            return None
        if self.active_index >= len(node.children):
            raise _container_argument(
                "view-stack active_index exceeds its child count",
                "active_index",
                source,
                context={"maximum": len(node.children) - 1},
            )
        return node.children[self.active_index]

    def measure(
        self, context: LayoutContext, node: LayoutNode, available: Size
    ) -> Size:
        source = "avui.layout.ViewStackLayout.measure"
        context, node, available = _measure_arguments(context, node, available, source)
        self._validate(source)
        constraint = _content_available(available, node.box_model)
        active = self._active(node, source)
        measured = (
            Size()
            if active is None or active.visibility is Visibility.COLLAPSED
            else active.measure(context, constraint)
        )
        self._last_constraint = constraint
        return _add_box(measured, node.box_model, available)

    def arrange(self, context: LayoutContext, node: LayoutNode, frame: Rect) -> None:
        source = "avui.layout.ViewStackLayout.arrange"
        context, node, frame = _arrange_arguments(context, node, frame, source)
        self._validate(source)
        active = self._active(node, source)
        if active is None:
            return
        content = resolve_box(frame, node.box_model).content
        inactive = Rect(content.origin, Size())
        for index, child in enumerate(node.children):
            selected = (
                index == self.active_index
                and child.visibility is not Visibility.COLLAPSED
            )
            arranged = content if selected else inactive
            _record_child(
                context,
                child,
                "view-stack" if selected else "view-stack-inactive",
                None,
                self._last_constraint if selected else Size(),
                arranged,
            )
            child.arrange(context, arranged)


MAX_SPLIT_WEIGHT = MAX_CELLS_VALUE
MAX_SPLIT_MINIMUM = MAX_CELLS_VALUE
SPLIT_DIVIDER_EXTENT = 1


def _allocate_split(
    weights: Sequence[int], minima: Sequence[int], available: int
) -> list[int]:
    extents = [0] * len(weights)
    if not weights:
        return extents
    available = max(available, 0)
    if sum(minima) > available:
        return list(minima)
    active = list(range(len(weights)))
    remaining = available
    while active:
        active_weights = [weights[index] for index in active]
        candidate = [0] * len(active)
        _add_weighted(candidate, active_weights, remaining)
        next_active: list[int] = []
        fixed_any = False
        for ordinal, index in enumerate(active):
            if candidate[ordinal] < minima[index]:
                extents[index] = minima[index]
                remaining -= minima[index]
                fixed_any = True
            else:
                next_active.append(index)
        if not fixed_any:
            for ordinal, index in enumerate(active):
                extents[index] = candidate[ordinal]
            break
        active = next_active
    return extents


@dataclass(slots=True)
class SplitPaneLayout:
    axis: Axis = Axis.HORIZONTAL
    weights: list[int] = field(default_factory=list)
    minima: list[int] = field(default_factory=list)
    _last_constraints: list[Size] = field(default_factory=list, init=False)
    _arranged_children: list[int] = field(default_factory=list, init=False)
    _arranged_extents: list[int] = field(default_factory=list, init=False)
    _divider_rects: list[Rect] = field(default_factory=list, init=False)

    def __post_init__(self) -> None:
        weights, minima = self._validate("avui.layout.SplitPaneLayout")
        self.weights = list(weights)
        self.minima = list(minima)

    def _validate(self, source: str) -> tuple[list[int], list[int]]:
        if not isinstance(self.axis, Axis):
            raise _container_argument(
                "split axis must be an Axis",
                "axis",
                source,
            )
        weights = _integer_layout_list(
            self.weights,
            "weights",
            source,
            1,
            MAX_SPLIT_WEIGHT,
            "split weights",
        )
        minima = _integer_layout_list(
            self.minima,
            "minima",
            source,
            1,
            MAX_SPLIT_MINIMUM,
            "split minima",
        )
        return weights, minima

    @staticmethod
    def _validate_child_count(node: LayoutNode, source: str) -> None:
        count = len(node.children)
        if not 2 <= count <= _MAX_LAYOUT_ITEMS:
            raise _container_argument(
                "split requires at least two and at most 4096 region children",
                "node.children",
                source,
                context={
                    "minimum_items": 2,
                    "maximum_items": _MAX_LAYOUT_ITEMS,
                    "actual_items": count,
                },
            )

    def weight_for(self, child_index: int) -> int:
        source = "avui.layout.SplitPaneLayout.weight_for"
        index = _layout_index(child_index, "child_index", source)
        self._validate(source)
        return self._weight_at(index)

    def _weight_at(self, child_index: int) -> int:
        return self.weights[child_index] if child_index < len(self.weights) else 1

    def minimum_for(self, child_index: int) -> int:
        source = "avui.layout.SplitPaneLayout.minimum_for"
        index = _layout_index(child_index, "child_index", source)
        self._validate(source)
        return self._minimum_at(index)

    def _minimum_at(self, child_index: int) -> int:
        return self.minima[child_index] if child_index < len(self.minima) else 1

    @property
    def arranged_children(self) -> tuple[int, ...]:
        return tuple(self._arranged_children)

    @property
    def arranged_extents(self) -> tuple[int, ...]:
        return tuple(self._arranged_extents)

    @property
    def divider_rects(self) -> tuple[Rect, ...]:
        return tuple(self._divider_rects)

    def measure(
        self, context: LayoutContext, node: LayoutNode, available: Size
    ) -> Size:
        source = "avui.layout.SplitPaneLayout.measure"
        context, node, available = _measure_arguments(context, node, available, source)
        self._validate(source)
        self._validate_child_count(node, source)
        constraints: list[Size] = []
        content_available = _content_available(available, node.box_model)
        visible = _layout_children(node)
        cross = cross_axis(self.axis)
        intrinsic_main = SPLIT_DIVIDER_EXTENT * max(len(visible) - 1, 0)
        intrinsic_cross = 0
        visible_weights: list[int] = []
        visible_minima: list[int] = []
        for index in visible:
            measured = node.children[index].measure(context, content_available)
            intrinsic_main += extent_on(measured, self.axis)
            intrinsic_cross = max(intrinsic_cross, extent_on(measured, cross))
            visible_weights.append(self._weight_at(index))
            visible_minima.append(self._minimum_at(index))
        divider_total = SPLIT_DIVIDER_EXTENT * max(len(visible) - 1, 0)
        track_space = _saturating_int32(
            extent_on(content_available, self.axis) - divider_total
        )
        allocation = _allocate_split(visible_weights, visible_minima, track_space)
        for ordinal, index in enumerate(visible):
            extent = allocation[ordinal]
            constraint = (
                Size(extent, content_available.height)
                if self.axis is Axis.HORIZONTAL
                else Size(content_available.width, extent)
            )
            constraints.append(constraint)
            node.children[index].measure(context, constraint)
        measured_main = min(intrinsic_main, extent_on(content_available, self.axis))
        measured_cross = min(intrinsic_cross, extent_on(content_available, cross))
        measured = (
            Size(measured_main, measured_cross)
            if self.axis is Axis.HORIZONTAL
            else Size(measured_cross, measured_main)
        )
        self._last_constraints = constraints
        return _add_box(measured, node.box_model, available)

    def arrange(self, context: LayoutContext, node: LayoutNode, frame: Rect) -> None:
        source = "avui.layout.SplitPaneLayout.arrange"
        context, node, frame = _arrange_arguments(context, node, frame, source)
        self._validate(source)
        self._validate_child_count(node, source)
        box = resolve_box(frame, node.box_model)
        _zero_arrange_collapsed(context, node)
        self._arranged_children = _layout_children(node)
        self._arranged_extents.clear()
        self._divider_rects.clear()
        if not self._arranged_children:
            return
        visible_weights = [self._weight_at(index) for index in self._arranged_children]
        visible_minima = [self._minimum_at(index) for index in self._arranged_children]
        divider_total = SPLIT_DIVIDER_EXTENT * (len(self._arranged_children) - 1)
        track_space = _saturating_int32(
            extent_on(box.content.size, self.axis) - divider_total
        )
        self._arranged_extents = _allocate_split(
            visible_weights, visible_minima, track_space
        )
        cursor = (
            box.content.origin.x
            if self.axis is Axis.HORIZONTAL
            else box.content.origin.y
        )
        for ordinal, index in enumerate(self._arranged_children):
            child = node.children[index]
            extent = self._arranged_extents[ordinal]
            child_frame = (
                Rect.from_xywh(
                    cursor,
                    box.content.origin.y,
                    extent,
                    box.content.size.height,
                )
                if self.axis is Axis.HORIZONTAL
                else Rect.from_xywh(
                    box.content.origin.x,
                    cursor,
                    box.content.size.width,
                    extent,
                )
            )
            constraint = (
                self._last_constraints[ordinal]
                if ordinal < len(self._last_constraints)
                else child_frame.size
            )
            _record_child(context, child, "split", None, constraint, child_frame)
            child.arrange(context, child_frame)
            cursor += extent
            if ordinal + 1 < len(self._arranged_children):
                divider = (
                    Rect.from_xywh(
                        cursor,
                        box.content.origin.y,
                        SPLIT_DIVIDER_EXTENT,
                        box.content.size.height,
                    )
                    if self.axis is Axis.HORIZONTAL
                    else Rect.from_xywh(
                        box.content.origin.x,
                        cursor,
                        box.content.size.width,
                        SPLIT_DIVIDER_EXTENT,
                    )
                )
                self._divider_rects.append(divider)
                cursor += SPLIT_DIVIDER_EXTENT

    def resize_divider(self, divider_index: int, delta: int) -> bool:
        source = "avui.layout.SplitPaneLayout.resize_divider"
        index = _layout_index(divider_index, "divider_index", source)
        selected_delta = _bounded_integer(
            delta,
            "delta",
            source,
            _INT32_MIN,
            _INT32_MAX,
            "split divider delta",
        )
        self._validate(source)
        if index >= len(self._divider_rects) or index + 1 >= len(
            self._arranged_extents
        ):
            return False
        first = index
        second = index + 1
        combined = self._arranged_extents[first] + self._arranged_extents[second]
        first_minimum = self._minimum_at(self._arranged_children[first])
        second_minimum = self._minimum_at(self._arranged_children[second])
        if combined < first_minimum + second_minimum:
            return False
        next_first = min(
            max(self._arranged_extents[first] + selected_delta, first_minimum),
            combined - second_minimum,
        )
        next_second = combined - next_first
        if (
            next_first == self._arranged_extents[first]
            and next_second == self._arranged_extents[second]
        ):
            return False
        required = max(self._arranged_children) + 1
        if len(self.weights) < required:
            self.weights.extend([1] * (required - len(self.weights)))
        for ordinal, child_index in enumerate(self._arranged_children):
            self.weights[child_index] = max(self._arranged_extents[ordinal], 1)
        self.weights[self._arranged_children[first]] = max(next_first, 1)
        self.weights[self._arranged_children[second]] = max(next_second, 1)
        return True
