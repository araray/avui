"""Native widget wrappers around the core container layout policies."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4
import weakref

from avui.commands import (
    CommandContext,
    CommandRegistry,
    CommandResult,
    HandlerTier,
)
from avui.core import Point, Rect, Size, Visibility
from avui.dom.container import Container
from avui.events import EventContext, EventRouter
from avui.errors import ArgumentError
from avui.layout import (
    Axis,
    BoxModel,
    CollapsePresentation,
    DockEdge,
    DockLayout,
    EdgeSizes,
    EllipsisPlacement,
    FlexAlign,
    FlexItem,
    FlexJustify,
    FlexLayout,
    FrameLayout,
    GridLayout,
    GridPlacement,
    LayoutContext,
    Length,
    MAX_FR_WEIGHT,
    MAX_GRID_TRACKS,
    MAX_SPLIT_MINIMUM,
    MAX_SPLIT_WEIGHT,
    OverlayLayout,
    OverlayPlacement,
    ScrollLayout,
    StackLayout,
    SplitPaneLayout,
    UnitError,
    ViewStackLayout,
    length_from_json,
    length_to_json,
    resolve_box,
)
from avui.render import Painter, Style
from avui.style import GlyphSet
from avui.widget import (
    InvalidationClass,
    LOADING_PLACEHOLDER,
    Property,
    PropertyDeclaration,
    PropertyError,
    PersistenceField,
    SPINNER_TICK_MS,
    Widget,
    WidgetConfig,
    WidgetError,
)

from .spinner_catalog import DEFAULT_SPINNER_NAME, default_spinner_registry
from .text import display_width, ellipsize, first_line

if TYPE_CHECKING:
    from avui.runtime import Scheduler


MAX_CONTAINER_ITEMS = 4096
MAX_FRAME_DECORATION_BYTES = 4096
MAX_FRAME_PADDING = 4096
MAX_TAB_CHILDREN = 4096
MAX_SPLIT_CHILDREN = 4096
_MAX_INT32 = 2**31 - 1


def _container_argument(
    message: str,
    parameter: str,
    source: str,
    *,
    address: str | None = None,
    context: Mapping[str, object] | None = None,
) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
        address=address,
        context=context,
    )


def _container_config(
    config: WidgetConfig, type_name: str, source: str | None = None
) -> WidgetConfig:
    if not isinstance(config, WidgetConfig):
        raise _container_argument(
            f"{type_name} requires a WidgetConfig",
            "config",
            source or "avui.widgets.containers._container_config",
        )
    if config.type_name == "Widget":
        return replace(config, type_name=type_name)
    return config


def _widget_preorder(root: Widget) -> tuple[Widget, ...]:
    output: list[Widget] = []
    pending = [root]
    while pending:
        current = pending.pop()
        output.append(current)
        pending.extend(reversed(current.children))
    return tuple(output)


def _widget_within_subtree(node: Widget, root: Widget) -> bool:
    current: Widget | None = node
    while current is not None:
        if current is root:
            return True
        current = current.parent
    return False


def _child_index(
    value: int,
    *,
    source: str = "avui.widgets.containers._child_index",
    parameter: str = "child_index",
    address: str | None = None,
) -> int:
    if type(value) is not int or value < 0:
        raise _container_argument(
            "container child index must be a non-negative integer",
            parameter,
            source,
            address=address,
            context={"minimum": 0},
        )
    return value


def _bounded_child_index(
    value: int,
    kind: str,
    *,
    source: str = "avui.widgets.containers._bounded_child_index",
    parameter: str = "child_index",
    address: str | None = None,
) -> int:
    index = _child_index(value, source=source, parameter=parameter, address=address)
    if index >= MAX_CONTAINER_ITEMS:
        raise _container_argument(
            f"{kind} child index must be below 4096",
            parameter,
            source,
            address=address,
            context={"maximum_exclusive": MAX_CONTAINER_ITEMS},
        )
    return index


def _nonnegative_int32(value: int, path: str) -> int:
    if type(value) is not int or not 0 <= value <= _MAX_INT32:
        raise PropertyError(f"{path}: expected a non-negative signed 32-bit integer")
    return value


def _normalize_split_vector(value: list[Any], path: str, maximum: int) -> list[Any]:
    if len(value) > MAX_SPLIT_CHILDREN:
        raise PropertyError(f"{path}: at most 4096 values are allowed")
    output: list[Any] = []
    for index, item in enumerate(value):
        if type(item) is not int or not 1 <= item <= maximum:
            raise PropertyError(
                f"{path}/{index}: expected an integer in [1, {maximum}]"
            )
        output.append(item)
    return output


def _split_vector_json(
    values: Sequence[int],
    path: str,
    maximum: int,
    *,
    source: str = "avui.widgets.containers._split_vector_json",
    parameter: str = "values",
    address: str | None = None,
) -> list[Any]:
    if isinstance(values, (str, bytes)):
        raise _container_argument(
            f"{path} must contain integer values", parameter, source, address=address
        )
    try:
        selected = list(values)
    except TypeError as error:
        raise _container_argument(
            f"{path} must contain integer values", parameter, source, address=address
        ) from error
    if len(selected) > MAX_SPLIT_CHILDREN:
        raise _container_argument(
            f"{path} allows at most 4096 values",
            parameter,
            source,
            address=address,
            context={"maximum_items": MAX_SPLIT_CHILDREN},
        )
    for item in selected:
        if type(item) is not int:
            raise _container_argument(
                f"{path} must contain integer values",
                parameter,
                source,
                address=address,
            )
        if not 1 <= item <= maximum:
            raise _container_argument(
                f"{path} values must be in [1, {maximum}]",
                parameter,
                source,
                address=address,
                context={"minimum": 1, "maximum": maximum},
            )
    return selected


def _event_int(context: EventContext, name: str, default: int = 0) -> int:
    payload = context.event.payload
    if not isinstance(payload, Mapping):
        return default
    value = payload.get(name, default)
    return value if type(value) is int else default


def _frame_decoration(value: str, path: str) -> str:
    if len(value.encode("utf-8")) > MAX_FRAME_DECORATION_BYTES:
        raise PropertyError(
            f"{path}: exceeds the {MAX_FRAME_DECORATION_BYTES}-byte bound"
        )
    return value


def _enum_value(value: str, allowed: frozenset[str], path: str) -> str:
    if value not in allowed:
        choices = ", ".join(sorted(allowed))
        raise PropertyError(f"{path}: expected one of {choices}")
    return value


_AXES = frozenset(axis.value for axis in Axis)
_FLEX_JUSTIFY = frozenset(value.value for value in FlexJustify)
_FLEX_ALIGN = frozenset(value.value for value in FlexAlign)
_FLEX_ITEM_MEMBERS = frozenset({"grow", "shrink", "align_self"})
_GRID_PLACEMENT_MEMBERS = frozenset({"row", "column", "row_span", "column_span"})


def _flex_item_json(
    item: FlexItem,
    path: str,
    *,
    source: str = "avui.widgets.containers._flex_item_json",
    parameter: str = "items",
    address: str | None = None,
) -> dict[str, Any]:
    if not isinstance(item, FlexItem):
        raise _container_argument(
            "flex items must contain FlexItem values",
            parameter,
            source,
            address=address,
        )
    if not 0 <= item.grow <= MAX_FR_WEIGHT:
        raise _container_argument(
            f"{path}.grow must be in [0, {MAX_FR_WEIGHT}]",
            parameter,
            source,
            address=address,
            context={"field": "grow", "minimum": 0, "maximum": MAX_FR_WEIGHT},
        )
    if not 0 <= item.shrink <= MAX_FR_WEIGHT:
        raise _container_argument(
            f"{path}.shrink must be in [0, {MAX_FR_WEIGHT}]",
            parameter,
            source,
            address=address,
            context={"field": "shrink", "minimum": 0, "maximum": MAX_FR_WEIGHT},
        )
    return {
        "grow": item.grow,
        "shrink": item.shrink,
        "align_self": item.align_self.value,
    }


def _normalize_flex_items(value: list[Any]) -> list[Any]:
    if len(value) > MAX_CONTAINER_ITEMS:
        raise PropertyError("flex.items: at most 4096 items are allowed")
    output: list[Any] = []
    for index, raw in enumerate(value):
        path = f"flex.items/{index}"
        if not isinstance(raw, Mapping):
            raise PropertyError(f"{path}: expected an object")
        unknown = sorted(
            str(member) for member in raw if member not in _FLEX_ITEM_MEMBERS
        )
        if unknown:
            raise PropertyError(f"{path}: unknown member {unknown[0]!r}")
        grow = raw.get("grow", 0)
        shrink = raw.get("shrink", 1)
        align = raw.get("align_self", FlexAlign.AUTO.value)
        if type(grow) is not int or not 0 <= grow <= MAX_FR_WEIGHT:
            raise PropertyError(
                f"{path}.grow: expected an integer in [0, {MAX_FR_WEIGHT}]"
            )
        if type(shrink) is not int or not 0 <= shrink <= MAX_FR_WEIGHT:
            raise PropertyError(
                f"{path}.shrink: expected an integer in [0, {MAX_FR_WEIGHT}]"
            )
        if not isinstance(align, str):
            raise PropertyError(f"{path}.align_self: expected a string")
        align = _enum_value(align, _FLEX_ALIGN, f"{path}.align_self")
        output.append({"grow": grow, "shrink": shrink, "align_self": align})
    return output


def _flex_items_from_json(value: Sequence[Mapping[str, Any]]) -> list[FlexItem]:
    return [
        FlexItem(
            grow=int(item["grow"]),
            shrink=int(item["shrink"]),
            align_self=FlexAlign(str(item["align_self"])),
        )
        for item in value
    ]


def _lengths_json(
    values: Sequence[Length],
    path: str,
    *,
    source: str = "avui.widgets.containers._lengths_json",
    parameter: str = "values",
    address: str | None = None,
) -> list[Any]:
    if isinstance(values, (str, bytes)):
        raise _container_argument(
            f"{path} must contain Length values", parameter, source, address=address
        )
    try:
        selected = list(values)
    except TypeError as error:
        raise _container_argument(
            f"{path} must contain Length values", parameter, source, address=address
        ) from error
    if len(selected) > MAX_GRID_TRACKS:
        raise _container_argument(
            f"{path} allows at most 4096 tracks",
            parameter,
            source,
            address=address,
            context={"maximum_items": MAX_GRID_TRACKS},
        )
    if any(not isinstance(item, Length) for item in selected):
        raise _container_argument(
            f"{path} must contain Length values", parameter, source, address=address
        )
    return [length_to_json(item) for item in selected]


def _normalize_tracks(value: list[Any], path: str) -> list[Any]:
    if len(value) > MAX_GRID_TRACKS:
        raise PropertyError(f"{path}: at most 4096 tracks are allowed")
    output: list[Any] = []
    for index, raw in enumerate(value):
        item_path = f"{path}/{index}"
        try:
            if type(raw) is int:
                track = Length.cells(raw)
            else:
                track = length_from_json(raw)
        except (TypeError, ValueError, UnitError) as error:
            raise PropertyError(f"{item_path}: {error}") from error
        output.append(length_to_json(track))
    return output


def _grid_placement_json(
    placement: GridPlacement,
    path: str,
    *,
    source: str = "avui.widgets.containers._grid_placement_json",
    parameter: str = "placements",
    address: str | None = None,
) -> dict[str, Any]:
    if not isinstance(placement, GridPlacement):
        raise _container_argument(
            "grid placements must contain GridPlacement values",
            parameter,
            source,
            address=address,
        )
    try:
        _validate_grid_bounds(
            placement.row,
            placement.column,
            placement.row_span,
            placement.column_span,
            path,
            ValueError,
        )
    except ValueError as error:
        raise _container_argument(
            str(error), parameter, source, address=address
        ) from error
    return {
        "row": placement.row,
        "column": placement.column,
        "row_span": placement.row_span,
        "column_span": placement.column_span,
    }


def _validate_grid_bounds(
    row: object,
    column: object,
    row_span: object,
    column_span: object,
    path: str,
    error_type: type[ValueError],
) -> None:
    values = (row, column, row_span, column_span)
    if any(type(value) is not int for value in values):
        raise error_type(f"{path}: placement fields must be integers")
    assert isinstance(row, int)
    assert isinstance(column, int)
    assert isinstance(row_span, int)
    assert isinstance(column_span, int)
    if row < 0 or column < 0 or row_span <= 0 or column_span <= 0:
        raise error_type(
            f"{path}: row/column must be non-negative and spans must be positive"
        )
    if (
        row >= MAX_GRID_TRACKS
        or column >= MAX_GRID_TRACKS
        or row_span > MAX_GRID_TRACKS - row
        or column_span > MAX_GRID_TRACKS - column
    ):
        raise error_type(f"{path}: placement exceeds the 4096-track bound")


def _normalize_grid_placements(value: list[Any]) -> list[Any]:
    if len(value) > MAX_CONTAINER_ITEMS:
        raise PropertyError("grid.placements: at most 4096 placements are allowed")
    output: list[Any] = []
    for index, raw in enumerate(value):
        path = f"grid.placements/{index}"
        if not isinstance(raw, Mapping):
            raise PropertyError(f"{path}: expected an object")
        unknown = sorted(
            str(member) for member in raw if member not in _GRID_PLACEMENT_MEMBERS
        )
        if unknown:
            raise PropertyError(f"{path}: unknown member {unknown[0]!r}")
        if "row" not in raw or "column" not in raw:
            raise PropertyError(f"{path}: row and column are required")
        row = raw["row"]
        column = raw["column"]
        row_span = raw.get("row_span", 1)
        column_span = raw.get("column_span", 1)
        _validate_grid_bounds(
            row,
            column,
            row_span,
            column_span,
            path,
            PropertyError,
        )
        output.append(
            {
                "row": row,
                "column": column,
                "row_span": row_span,
                "column_span": column_span,
            }
        )
    return output


def _grid_placements_from_json(
    value: Sequence[Mapping[str, Any]],
) -> list[GridPlacement]:
    return [
        GridPlacement(
            row=int(item["row"]),
            column=int(item["column"]),
            row_span=int(item["row_span"]),
            column_span=int(item["column_span"]),
        )
        for item in value
    ]


class _ClippedContainer(Container):
    """Shared base of every container: child clipping plus the declarative
    `loading` overlay (AVUI-WID-056).

    The overlay is paint-only: children stay mounted, arranged, and live —
    it neither unmounts nor mutates them, so input routing is untouched
    by construction. Frames advance only through scoped scheduler ticks
    and render statically (frame 0) under the reduced-motion
    preference; `loading` off (the default) renders byte-identically
    to the pre-overlay container.
    """

    def __init__(self, config: WidgetConfig, *children: Widget) -> None:
        super().__init__(*children, _config=config)
        self._loading = Property(
            self.properties,
            "loading",
            PropertyDeclaration(
                bool,
                False,
                invalidation=InvalidationClass.PAINT,
                config_eligible=True,
            ),
        )
        self._spinner = Property(
            self.properties,
            "spinner",
            PropertyDeclaration(
                str,
                DEFAULT_SPINNER_NAME,
                normalize=self._normalize_spinner,
                invalidation=InvalidationClass.PAINT,
                config_eligible=True,
            ),
        )
        self._suspended = False
        self._loading_phase = 0
        self._loading_scheduler: Scheduler | None = None
        self._loading_timer = 0
        self._loading.add_observer(self._sync_loading_timer)

    @property
    def loading(self) -> bool:
        return self._loading.get()

    def set_loading(self, value: bool) -> bool:
        return self._loading.set(value)

    @property
    def spinner(self) -> str:
        return self._spinner.get()

    def set_spinner(self, value: str) -> bool:
        return self._spinner.set(value)

    @property
    def loading_phase(self) -> int:
        return self._loading_phase

    @property
    def loading_armed(self) -> bool:
        return self._loading_timer != 0

    def _normalize_spinner(self, value: str) -> str:
        if not isinstance(value, str) or not value:
            raise PropertyError("container.spinner: expected a spinner name")
        if default_spinner_registry().lookup(value) is None:
            raise PropertyError(
                f"container.spinner: no registered spinner named {value!r}"
            )
        return value

    def _overlay_frame(self) -> str | None:
        """The overlay frame; None when the overlay is off (WID-056)."""
        if not self._loading.get():
            return None
        registry = default_spinner_registry()
        spec = registry.lookup(self._spinner.get())
        if spec is None:
            return None
        scheduler = self.tree.scheduler if self.tree is not None else None
        if scheduler is not None and scheduler.reduced_motion:
            return spec.frames[0]
        return registry.frame_at(self._spinner.get(), self._loading_phase)

    def _sync_loading_timer(self, _old: bool, _new: bool) -> None:
        self._loading_phase = 0
        self._update_loading_timer()

    def _update_loading_timer(self) -> None:
        scheduler = self.tree.scheduler if self.tree is not None else None
        wanted = (
            self.mounted
            and not self._suspended
            and self._loading.get()
            and scheduler is not None
            and not scheduler.reduced_motion
            and default_spinner_registry().lookup(self._spinner.get())
            is not None
        )
        if wanted and self._loading_timer == 0:
            assert scheduler is not None
            reference = weakref.ref(self)

            def tick() -> None:
                owner = reference()
                if owner is not None:
                    owner._loading_tick()

            self._loading_scheduler = scheduler
            self._loading_timer = scheduler.call_every(
                SPINNER_TICK_MS, tick, self.widget_scope
            )
        elif not wanted:
            self._cancel_loading_timer()

    def _cancel_loading_timer(self) -> None:
        scheduler, self._loading_scheduler = self._loading_scheduler, None
        timer, self._loading_timer = self._loading_timer, 0
        if timer and scheduler is not None:
            scheduler.cancel(timer)

    def _loading_tick(self) -> None:
        scheduler = self.tree.scheduler if self.tree is not None else None
        if not self.mounted or scheduler is None:
            return
        registry = default_spinner_registry()
        spec = registry.lookup(self._spinner.get())
        if scheduler.reduced_motion or spec is None:
            # Self-heal: stop ticking and repaint the static marker.
            self._update_loading_timer()
            self.mark_content_paint_invalidated()
            return
        cycle = len(spec.frames) * spec.interval_frames
        self._loading_phase = (self._loading_phase + 1) % cycle
        self.mark_content_paint_invalidated()

    def _paint_loading_overlay(self, painter: Painter) -> None:
        frame = self._overlay_frame()
        if frame is None:
            return
        marker = f"{frame} {LOADING_PLACEHOLDER}"
        painter.write_text(self.content_rect.origin, marker, self.resolved_style())

    def paint_children(self, painter: Painter) -> None:
        if not self.clips_children:
            for child in self.children:
                child.paint(painter)
            self._paint_loading_overlay(painter)
            return
        clipped = painter.sub_painter(self.content_rect)
        for child in self.children:
            child.paint(clipped)
        painter.absorb_dropped(clipped.dropped_writes)
        self._paint_loading_overlay(painter)

    def _run_hook(self, kind: str) -> None:
        # Container subclasses override the lifecycle hooks without always
        # chaining, so the overlay timer re-arms from the shared
        # dispatch point (file 16 §16.3 six re-arm hooks).
        super()._run_hook(kind)
        if kind in ("mount", "resume"):
            self._suspended = False
            self._update_loading_timer()
        elif kind == "suspend":
            self._suspended = True
            self._update_loading_timer()
        elif kind == "unmount":
            self._cancel_loading_timer()

    def on_reduced_motion_changed(self, enabled: bool) -> None:
        del enabled
        self._update_loading_timer()

    def on_dispose(self) -> None:
        errors: list[BaseException] = []
        try:
            self._cancel_loading_timer()
        except BaseException as error:
            errors.append(error)
        try:
            super().on_dispose()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("container disposal failed", errors)


class Stack(_ClippedContainer):
    def __init__(
        self,
        *children: Widget | WidgetConfig | Axis,
        id: str | None = None,
        axis: Axis = Axis.VERTICAL,
    ) -> None:
        selected_children: tuple[Widget, ...]
        generated = False
        if children and isinstance(children[0], WidgetConfig):
            if id is not None:
                raise WidgetError(
                    "stack.construction: config cannot be combined with id"
                )
            config = children[0]
            legacy_tail = children[1:]
            if legacy_tail:
                if len(legacy_tail) != 1 or not isinstance(legacy_tail[0], Axis):
                    raise _container_argument(
                        "legacy Stack construction accepts only config and axis",
                        "children",
                        "avui.widgets.Stack",
                    )
                if axis is not Axis.VERTICAL:
                    raise _container_argument(
                        "stack axis was specified more than once",
                        "axis",
                        "avui.widgets.Stack",
                    )
                axis = legacy_tail[0]
            selected_children = ()
        else:
            if any(not isinstance(child, Widget) for child in children):
                raise _container_argument(
                    "Stack positional children must be Widget instances",
                    "children",
                    "avui.widgets.Stack",
                )
            generated = id is None
            config = WidgetConfig(
                id if id is not None else f"stack-{uuid4().hex}",
                type_name="Stack",
            )
            selected_children = cast(tuple[Widget, ...], children)
        if not isinstance(axis, Axis):
            raise _container_argument(
                "stack axis must be an Axis", "axis", "avui.widgets.Stack"
            )
        super().__init__(
            _container_config(config, "Stack", "avui.widgets.Stack"),
            *selected_children,
        )
        self._id_generated = generated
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
            raise self._public_argument_failure(
                "set_axis", "axis", "stack axis must be an Axis"
            )
        if axis is self._policy.axis:
            return False
        self._policy.axis = axis
        self.mark_invalidated(InvalidationClass.MEASURE)
        return True

    def set_gap(self, gap: int) -> bool:
        if type(gap) is not int or gap < 0:
            raise self._public_argument_failure(
                "set_gap", "gap", "stack gap must be a non-negative integer"
            )
        if gap == self._policy.gap:
            return False
        self._policy.gap = gap
        self.mark_invalidated(InvalidationClass.MEASURE)
        return True

    def set_cross_fill(self, fill: bool) -> bool:
        if type(fill) is not bool:
            raise self._public_argument_failure(
                "set_cross_fill", "fill", "stack cross-fill flag must be a boolean"
            )
        if fill == self._policy.cross_fill:
            return False
        self._policy.cross_fill = fill
        self.mark_invalidated(InvalidationClass.MEASURE)
        return True

    def set_tracks(self, tracks: Sequence[Length]) -> bool:
        if isinstance(tracks, (str, bytes)):
            raise self._public_argument_failure(
                "set_tracks", "tracks", "stack tracks must contain Length values"
            )
        try:
            selected = list(tracks)
        except TypeError as error:
            raise self._public_argument_failure(
                "set_tracks", "tracks", "stack tracks must contain Length values"
            ) from error
        if any(not isinstance(track, Length) for track in selected):
            raise self._public_argument_failure(
                "set_tracks", "tracks", "stack tracks must contain Length values"
            )
        if selected == self._policy.tracks:
            return False
        self._policy.tracks = selected
        self.mark_invalidated(InvalidationClass.MEASURE)
        return True

    def set_track(self, child_index: int, track: Length) -> bool:
        index = _child_index(
            child_index,
            source="avui.widgets.containers.Stack.set_track",
            address=self.address,
        )
        if not isinstance(track, Length):
            raise self._public_argument_failure(
                "set_track", "track", "stack track must be a Length"
            )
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
        super().__init__(_container_config(config, "Dock", "avui.widgets.Dock"))
        self._policy = DockLayout()

    @property
    def edges(self) -> tuple[DockEdge, ...]:
        return tuple(self._policy.edges)

    @property
    def extents(self) -> tuple[Length, ...]:
        return tuple(self._policy.extents)

    def set_edges(self, edges: Sequence[DockEdge]) -> bool:
        if isinstance(edges, (str, bytes)):
            raise self._public_argument_failure(
                "set_edges", "edges", "dock edges must contain DockEdge values"
            )
        try:
            selected = list(edges)
        except TypeError as error:
            raise self._public_argument_failure(
                "set_edges", "edges", "dock edges must contain DockEdge values"
            ) from error
        if any(not isinstance(edge, DockEdge) for edge in selected):
            raise self._public_argument_failure(
                "set_edges", "edges", "dock edges must contain DockEdge values"
            )
        if selected == self._policy.edges:
            return False
        self._policy.edges = selected
        self.mark_invalidated(InvalidationClass.MEASURE)
        return True

    def set_extents(self, extents: Sequence[Length]) -> bool:
        if isinstance(extents, (str, bytes)):
            raise self._public_argument_failure(
                "set_extents", "extents", "dock extents must contain Length values"
            )
        try:
            selected = list(extents)
        except TypeError as error:
            raise self._public_argument_failure(
                "set_extents", "extents", "dock extents must contain Length values"
            ) from error
        if any(not isinstance(extent, Length) for extent in selected):
            raise self._public_argument_failure(
                "set_extents", "extents", "dock extents must contain Length values"
            )
        if selected == self._policy.extents:
            return False
        self._policy.extents = selected
        self.mark_invalidated(InvalidationClass.MEASURE)
        return True

    def set_edge(self, child_index: int, edge: DockEdge) -> bool:
        index = _child_index(
            child_index,
            source="avui.widgets.containers.Dock.set_edge",
            address=self.address,
        )
        if not isinstance(edge, DockEdge):
            raise self._public_argument_failure(
                "set_edge", "edge", "dock edge must be a DockEdge"
            )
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
        index = _child_index(
            child_index,
            source="avui.widgets.containers.Dock.set_extent",
            address=self.address,
        )
        if not isinstance(extent, Length):
            raise self._public_argument_failure(
                "set_extent", "extent", "dock extent must be a Length"
            )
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
        super().__init__(_container_config(config, "Overlay", "avui.widgets.Overlay"))
        self._policy = OverlayLayout()

    @property
    def placements(self) -> tuple[OverlayPlacement, ...]:
        return tuple(self._policy.placements)

    def set_placements(self, placements: Sequence[OverlayPlacement]) -> bool:
        if isinstance(placements, (str, bytes)):
            raise self._public_argument_failure(
                "set_placements",
                "placements",
                "overlay placements must contain OverlayPlacement values",
            )
        try:
            selected = list(placements)
        except TypeError as error:
            raise self._public_argument_failure(
                "set_placements",
                "placements",
                "overlay placements must contain OverlayPlacement values",
            ) from error
        if any(not isinstance(placement, OverlayPlacement) for placement in selected):
            raise self._public_argument_failure(
                "set_placements",
                "placements",
                "overlay placements must contain OverlayPlacement values",
            )
        if selected == self._policy.placements:
            return False
        self._policy.placements = selected
        self.mark_invalidated(InvalidationClass.ARRANGE)
        return True

    def set_placement(self, child_index: int, origin: Point, size: Size) -> bool:
        index = _child_index(
            child_index,
            source="avui.widgets.containers.Overlay.set_placement",
            address=self.address,
        )
        if not isinstance(origin, Point) or not isinstance(size, Size):
            parameter = "origin" if not isinstance(origin, Point) else "size"
            raise self._public_argument_failure(
                "set_placement",
                parameter,
                "overlay placement requires Point and Size values",
            )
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
        super().__init__(
            _container_config(config, "Scroll-view", "avui.widgets.ScrollView")
        )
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
            parameter = "x" if type(x) is not bool else "y"
            raise self._public_argument_failure(
                "set_scroll_axes", parameter, "scroll axis flags must be booleans"
            )
        if x == self._policy.scroll_x and y == self._policy.scroll_y:
            return False
        self._policy.scroll_x = x
        self._policy.scroll_y = y
        self.mark_invalidated(InvalidationClass.MEASURE)
        return True

    def scroll_to(self, x: int, y: int) -> None:
        if type(x) is not int or type(y) is not int:
            parameter = "x" if type(x) is not int else "y"
            raise self._public_argument_failure(
                "scroll_to", parameter, "scroll offsets must be integers"
            )
        self._requested_offset = Point(x, y)
        self._policy.set_offsets(x, y)
        self.mark_invalidated(InvalidationClass.PAINT)

    def scroll_by(self, dx: int, dy: int) -> None:
        if type(dx) is not int or type(dy) is not int:
            parameter = "dx" if type(dx) is not int else "dy"
            raise self._public_argument_failure(
                "scroll_by", parameter, "scroll deltas must be integers"
            )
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


class Flex(_ClippedContainer):
    """Intrinsic one-axis container with bounded grow/shrink alignment."""

    def __init__(self, config: WidgetConfig, axis: Axis = Axis.HORIZONTAL) -> None:
        if not isinstance(axis, Axis):
            raise _container_argument(
                "flex axis must be an Axis", "axis", "avui.widgets.Flex"
            )
        super().__init__(_container_config(config, "Flex", "avui.widgets.Flex"))
        self._policy = FlexLayout(axis=axis)
        host = self.properties
        self._axis = Property(
            host,
            "axis",
            PropertyDeclaration(
                str,
                axis.value,
                normalize=lambda value: _enum_value(value, _AXES, "flex.axis"),
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._gap = Property(
            host,
            "gap",
            PropertyDeclaration(
                int,
                0,
                normalize=lambda value: _nonnegative_int32(value, "flex.gap"),
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._justify = Property(
            host,
            "justify",
            PropertyDeclaration(
                str,
                FlexJustify.START.value,
                normalize=lambda value: _enum_value(
                    value, _FLEX_JUSTIFY, "flex.justify"
                ),
                invalidation=InvalidationClass.ARRANGE,
                config_eligible=True,
            ),
        )
        self._align_items = Property(
            host,
            "align_items",
            PropertyDeclaration(
                str,
                FlexAlign.STRETCH.value,
                normalize=lambda value: _enum_value(
                    value,
                    _FLEX_ALIGN - {FlexAlign.AUTO.value},
                    "flex.align_items",
                ),
                invalidation=InvalidationClass.ARRANGE,
                config_eligible=True,
            ),
        )
        self._items: Property[list[Any]] = Property(
            host,
            "items",
            PropertyDeclaration(
                list,
                [],
                normalize=_normalize_flex_items,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._axis.add_observer(
            lambda _old, value: setattr(self._policy, "axis", Axis(value))
        )
        self._gap.add_observer(lambda _old, value: setattr(self._policy, "gap", value))
        self._justify.add_observer(
            lambda _old, value: setattr(self._policy, "justify", FlexJustify(value))
        )
        self._align_items.add_observer(
            lambda _old, value: setattr(self._policy, "align_items", FlexAlign(value))
        )
        self._items.add_observer(
            lambda _old, value: setattr(
                self._policy, "items", _flex_items_from_json(value)
            )
        )

    @property
    def axis_property(self) -> Property[str]:
        return self._axis

    @property
    def gap_property(self) -> Property[int]:
        return self._gap

    @property
    def justify_property(self) -> Property[str]:
        return self._justify

    @property
    def align_items_property(self) -> Property[str]:
        return self._align_items

    @property
    def items_property(self) -> Property[list[Any]]:
        return self._items

    @property
    def axis(self) -> Axis:
        return self._policy.axis

    @property
    def gap(self) -> int:
        return self._policy.gap

    @property
    def justify(self) -> FlexJustify:
        return self._policy.justify

    @property
    def align_items(self) -> FlexAlign:
        return self._policy.align_items

    @property
    def items(self) -> tuple[FlexItem, ...]:
        return tuple(self._policy.items)

    def set_axis(self, axis: Axis) -> bool:
        if not isinstance(axis, Axis):
            raise self._public_argument_failure(
                "set_axis", "axis", "flex axis must be an Axis"
            )
        return self._axis.set(axis.value)

    def set_gap(self, gap: int) -> bool:
        return self._gap.set(gap)

    def set_justify(self, justify: FlexJustify) -> bool:
        if not isinstance(justify, FlexJustify):
            raise self._public_argument_failure(
                "set_justify", "justify", "flex justify must be a FlexJustify"
            )
        return self._justify.set(justify.value)

    def set_align_items(self, align: FlexAlign) -> bool:
        if not isinstance(align, FlexAlign):
            raise self._public_argument_failure(
                "set_align_items", "align", "flex align_items must be a FlexAlign"
            )
        if align is FlexAlign.AUTO:
            raise self._public_argument_failure(
                "set_align_items", "align", "flex align_items cannot be auto"
            )
        return self._align_items.set(align.value)

    def set_items(self, items: Sequence[FlexItem]) -> bool:
        if isinstance(items, (str, bytes)):
            raise self._public_argument_failure(
                "set_items", "items", "flex items must contain FlexItem values"
            )
        try:
            selected = list(items)
        except TypeError as error:
            raise self._public_argument_failure(
                "set_items", "items", "flex items must contain FlexItem values"
            ) from error
        if len(selected) > MAX_CONTAINER_ITEMS:
            raise self._public_argument_failure(
                "set_items", "items", "flex allows at most 4096 item declarations"
            )
        encoded = [
            _flex_item_json(
                item,
                f"flex.items/{index}",
                source="avui.widgets.containers.Flex.set_items",
                address=self.address,
            )
            for index, item in enumerate(selected)
        ]
        return self._items.set(encoded)

    def set_item(self, child_index: int, item: FlexItem) -> bool:
        source = "avui.widgets.containers.Flex.set_item"
        index = _bounded_child_index(
            child_index, "flex", source=source, address=self.address
        )
        _flex_item_json(
            item,
            f"flex.items/{index}",
            source=source,
            parameter="item",
            address=self.address,
        )
        selected = list(self._policy.items)
        if index >= len(selected):
            selected.extend(FlexItem() for _ in range(index + 1 - len(selected)))
        selected[index] = item
        return self.set_items(selected)

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        return self._policy.measure(context, self.layout_node(), available)

    def on_arrange(self, context: LayoutContext, content: Rect) -> None:
        del content
        self._policy.arrange(context, self.layout_node(), self.arranged_rect)


class Grid(_ClippedContainer):
    """Bounded two-axis track container with explicit child placement."""

    def __init__(self, config: WidgetConfig) -> None:
        super().__init__(_container_config(config, "Grid", "avui.widgets.Grid"))
        self._policy = GridLayout()
        host = self.properties
        self._rows: Property[list[Any]] = Property(
            host,
            "rows",
            PropertyDeclaration(
                list,
                [],
                normalize=lambda value: _normalize_tracks(value, "grid.rows"),
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._columns: Property[list[Any]] = Property(
            host,
            "columns",
            PropertyDeclaration(
                list,
                [],
                normalize=lambda value: _normalize_tracks(value, "grid.columns"),
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._row_gap = Property(
            host,
            "row_gap",
            PropertyDeclaration(
                int,
                0,
                normalize=lambda value: _nonnegative_int32(value, "grid.row_gap"),
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._column_gap = Property(
            host,
            "column_gap",
            PropertyDeclaration(
                int,
                0,
                normalize=lambda value: _nonnegative_int32(value, "grid.column_gap"),
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._placements: Property[list[Any]] = Property(
            host,
            "placements",
            PropertyDeclaration(
                list,
                [],
                normalize=_normalize_grid_placements,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._rows.add_observer(
            lambda _old, value: setattr(
                self._policy,
                "rows",
                [length_from_json(item) for item in value],
            )
        )
        self._columns.add_observer(
            lambda _old, value: setattr(
                self._policy,
                "columns",
                [length_from_json(item) for item in value],
            )
        )
        self._row_gap.add_observer(
            lambda _old, value: setattr(self._policy, "row_gap", value)
        )
        self._column_gap.add_observer(
            lambda _old, value: setattr(self._policy, "column_gap", value)
        )
        self._placements.add_observer(
            lambda _old, value: setattr(
                self._policy,
                "placements",
                _grid_placements_from_json(value),
            )
        )

    @property
    def rows_property(self) -> Property[list[Any]]:
        return self._rows

    @property
    def columns_property(self) -> Property[list[Any]]:
        return self._columns

    @property
    def row_gap_property(self) -> Property[int]:
        return self._row_gap

    @property
    def column_gap_property(self) -> Property[int]:
        return self._column_gap

    @property
    def placements_property(self) -> Property[list[Any]]:
        return self._placements

    @property
    def rows(self) -> tuple[Length, ...]:
        return tuple(self._policy.rows)

    @property
    def columns(self) -> tuple[Length, ...]:
        return tuple(self._policy.columns)

    @property
    def row_gap(self) -> int:
        return self._policy.row_gap

    @property
    def column_gap(self) -> int:
        return self._policy.column_gap

    @property
    def placements(self) -> tuple[GridPlacement, ...]:
        return tuple(self._policy.placements)

    def set_rows(self, rows: Sequence[Length]) -> bool:
        return self._rows.set(
            _lengths_json(
                rows,
                "grid rows",
                source="avui.widgets.containers.Grid.set_rows",
                parameter="rows",
                address=self.address,
            )
        )

    def set_columns(self, columns: Sequence[Length]) -> bool:
        return self._columns.set(
            _lengths_json(
                columns,
                "grid columns",
                source="avui.widgets.containers.Grid.set_columns",
                parameter="columns",
                address=self.address,
            )
        )

    def set_row_gap(self, gap: int) -> bool:
        return self._row_gap.set(gap)

    def set_column_gap(self, gap: int) -> bool:
        return self._column_gap.set(gap)

    def set_gaps(self, row_gap: int, column_gap: int) -> bool:
        _nonnegative_int32(row_gap, "grid.row_gap")
        _nonnegative_int32(column_gap, "grid.column_gap")
        row_changed = self._row_gap.set(row_gap)
        column_changed = self._column_gap.set(column_gap)
        return row_changed or column_changed

    def set_placements(self, placements: Sequence[GridPlacement]) -> bool:
        if isinstance(placements, (str, bytes)):
            raise self._public_argument_failure(
                "set_placements",
                "placements",
                "grid placements must contain GridPlacement values",
            )
        try:
            selected = list(placements)
        except TypeError as error:
            raise self._public_argument_failure(
                "set_placements",
                "placements",
                "grid placements must contain GridPlacement values",
            ) from error
        if len(selected) > MAX_CONTAINER_ITEMS:
            raise self._public_argument_failure(
                "set_placements",
                "placements",
                "grid allows at most 4096 placement declarations",
            )
        encoded = [
            _grid_placement_json(
                placement,
                f"grid.placements/{index}",
                source="avui.widgets.containers.Grid.set_placements",
                address=self.address,
            )
            for index, placement in enumerate(selected)
        ]
        return self._placements.set(encoded)

    def set_placement(self, child_index: int, placement: GridPlacement) -> bool:
        source = "avui.widgets.containers.Grid.set_placement"
        index = _bounded_child_index(
            child_index, "grid", source=source, address=self.address
        )
        _grid_placement_json(
            placement,
            f"grid.placements/{index}",
            source=source,
            parameter="placement",
            address=self.address,
        )
        selected = list(self._policy.placements)
        if index >= len(selected):
            selected.extend(GridPlacement() for _ in range(index + 1 - len(selected)))
        selected[index] = placement
        return self.set_placements(selected)

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        return self._policy.measure(context, self.layout_node(), available)

    def on_arrange(self, context: LayoutContext, content: Rect) -> None:
        del content
        self._policy.arrange(context, self.layout_node(), self.arranged_rect)


class Frame(_ClippedContainer):
    """Themed border/panel container around exactly one content child."""

    def __init__(self, config: WidgetConfig) -> None:
        super().__init__(_container_config(config, "Frame", "avui.widgets.Frame"))
        self._policy = FrameLayout()
        host = self.properties
        self._title = Property(
            host,
            "title",
            PropertyDeclaration(
                str,
                "",
                normalize=lambda value: _frame_decoration(value, "frame.title"),
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._footer = Property(
            host,
            "footer",
            PropertyDeclaration(
                str,
                "",
                normalize=lambda value: _frame_decoration(value, "frame.footer"),
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._padding = Property(
            host,
            "padding",
            PropertyDeclaration(
                int,
                0,
                normalize=self._normalize_padding,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self.set_box_model(BoxModel(border=EdgeSizes.uniform(1)))
        self._padding.add_observer(self._padding_changed)

    @staticmethod
    def _normalize_padding(value: int) -> int:
        if not 0 <= value <= MAX_FRAME_PADDING:
            raise PropertyError(
                f"frame.padding: expected an integer in [0, {MAX_FRAME_PADDING}]"
            )
        return value

    def _padding_changed(self, _old: int, value: int) -> None:
        self.set_box_model(replace(self.box_model, padding=EdgeSizes.uniform(value)))

    @property
    def title_property(self) -> Property[str]:
        return self._title

    @property
    def footer_property(self) -> Property[str]:
        return self._footer

    @property
    def padding_property(self) -> Property[int]:
        return self._padding

    @property
    def title(self) -> str:
        return self._title.get()

    @property
    def footer(self) -> str:
        return self._footer.get()

    @property
    def padding(self) -> int:
        return self._padding.get()

    def set_title(self, value: str) -> bool:
        return self._title.set(value)

    def set_footer(self, value: str) -> bool:
        return self._footer.set(value)

    def set_padding(self, value: int) -> bool:
        return self._padding.set(value)

    def inspect(self) -> dict[str, Any]:
        output = super().inspect()
        output["frame"] = {
            "title": self.title,
            "footer": self.footer,
            "padding": self.padding,
        }
        output["accessibility"] = {"name": self.title}
        return output

    @property
    def style_parts(self) -> tuple[str, ...]:
        return ("border", "title", "footer")

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        measured = self._policy.measure(context, self.layout_node(), available)
        decoration_width = 0
        for value in (self.title, self.footer):
            if value:
                decoration_width = max(
                    decoration_width,
                    display_width(first_line(value)[0]) + 4,
                )
        requested = decoration_width + self.box_model.margin.horizontal
        return Size(
            max(measured.width, min(requested, available.width)),
            measured.height,
        )

    def on_arrange(self, context: LayoutContext, content: Rect) -> None:
        del content
        self._policy.arrange(context, self.layout_node(), self.arranged_rect)

    def paint(self, painter: Painter) -> None:
        if not isinstance(painter, Painter):
            raise self._public_argument_failure(
                "paint", "painter", "widget paint requires a Painter"
            )
        if self.visibility is not Visibility.VISIBLE:
            return
        box = resolve_box(self.arranged_rect, self.box_model)
        bounded = painter.sub_painter(box.bordered)
        if box.collapsed:
            if box.presentation is CollapsePresentation.DOT:
                bounded.write_text(box.bordered.origin, "·", Style())
            else:
                self._paint_decoration(bounded)
            painter.absorb_dropped(bounded.dropped_writes)
            return
        self.on_paint(bounded)
        if self.clips_children:
            children = bounded.sub_painter(self.content_rect)
            self.paint_children(children)
            bounded.absorb_dropped(children.dropped_writes)
        else:
            self.paint_children(bounded)
        painter.absorb_dropped(bounded.dropped_writes)

    def on_paint(self, painter: Painter) -> None:
        self._paint_decoration(painter)

    def _paint_decoration(self, painter: Painter) -> None:
        border = resolve_box(self.arranged_rect, self.box_model).bordered
        if border.empty:
            return
        glyphs = GlyphSet.ascii()
        if self.tree is not None and self.tree.style_engine is not None:
            glyphs = self.tree.style_engine.glyphs()
        border_style = self.resolved_part_style("border")
        left = border.left
        right = border.right - 1
        top = border.top
        bottom = border.bottom - 1

        for x in range(left, right + 1):
            top_glyph = (
                glyphs.top_left
                if x == left
                else glyphs.top_right
                if x == right
                else glyphs.horizontal
            )
            painter.write_text(Point(x, top), top_glyph, border_style)
            if bottom != top:
                bottom_glyph = (
                    glyphs.bottom_left
                    if x == left
                    else glyphs.bottom_right
                    if x == right
                    else glyphs.horizontal
                )
                painter.write_text(Point(x, bottom), bottom_glyph, border_style)
        for y in range(top + 1, bottom):
            painter.write_text(Point(left, y), glyphs.vertical, border_style)
            if right != left:
                painter.write_text(Point(right, y), glyphs.vertical, border_style)

        self._paint_caption(painter, self.title, left, top, border.size.width, "title")
        if bottom != top:
            self._paint_caption(
                painter,
                self.footer,
                left,
                bottom,
                border.size.width,
                "footer",
            )

    def _paint_caption(
        self,
        painter: Painter,
        value: str,
        left: int,
        y: int,
        border_width: int,
        part: str,
    ) -> None:
        if not value or border_width < 4:
            return
        rendered = ellipsize(
            first_line(value)[0],
            border_width - 4,
            EllipsisPlacement.END,
        )
        painter.write_text(
            Point(left + 1, y),
            f" {rendered} ",
            self.resolved_part_style(part),
        )


class Tabs(_ClippedContainer):
    """Mounted-state-preserving view stack with per-page focus history."""

    def __init__(self, config: WidgetConfig) -> None:
        super().__init__(_container_config(config, "Tabs", "avui.widgets.Tabs"))
        self._policy = ViewStackLayout()
        self._focus_history: dict[str, str] = {}
        self._commands: CommandRegistry | None = None
        self._command_handlers: list[int] = []
        self._active_index = Property(
            self.properties,
            "active_index",
            PropertyDeclaration(
                int,
                0,
                normalize=self._normalize_active_index,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._active_index.add_observer(self._switch_active)

    def _normalize_active_index(self, value: int) -> int:
        if not 0 <= value < MAX_TAB_CHILDREN:
            raise PropertyError("tabs.active_index: expected an integer in [0, 4095]")
        if self.children and value >= len(self.children):
            raise PropertyError("tabs.active_index: exceeds the current child count")
        return value

    def _effective_active_index(self, requested: int) -> int:
        if not self.children:
            return 0
        return min(max(requested, 0), len(self.children) - 1)

    def _synchronize_children(self) -> None:
        if not self.children:
            self._focus_history.clear()
            self._policy.active_index = 0
            return
        self._policy.active_index = self._effective_active_index(
            self._active_index.get()
        )
        for index, child in enumerate(self.children):
            child.set_visibility(
                Visibility.VISIBLE
                if index == self._policy.active_index
                else Visibility.HIDDEN
            )

    def _switch_active(self, previous: int, next_value: int) -> None:
        if not self.children:
            self._policy.active_index = 0
            return
        old_index = self._effective_active_index(previous)
        new_index = self._effective_active_index(next_value)
        self._policy.active_index = new_index
        old_child = self.children[old_index]
        new_child = self.children[new_index]

        manager = None if self.tree is None else self.tree.focus_manager
        focused = None if self.tree is None else self.tree.focused_widget
        moving_focus = focused is not None and _widget_within_subtree(
            focused, old_child
        )
        if moving_focus and focused is not None:
            self._focus_history[old_child.identifier] = focused.identifier

        # The target must be effectively visible before a focus request can
        # pass eligibility. The outgoing page remains visible until focus has
        # moved, so the transition never exposes an invalid focus owner.
        new_child.set_visibility(Visibility.VISIBLE)
        if moving_focus and manager is not None:
            desired = None
            remembered_id = self._focus_history.get(new_child.identifier)
            if remembered_id is not None and self.tree is not None:
                remembered = self.tree.find(remembered_id)
                if (
                    remembered is not None
                    and _widget_within_subtree(remembered, new_child)
                    and manager.eligible_in(remembered, new_child)
                ):
                    desired = remembered
            if desired is None:
                desired = next(
                    (
                        candidate
                        for candidate in _widget_preorder(new_child)
                        if manager.eligible_in(candidate, new_child)
                    ),
                    None,
                )
            if desired is not None:
                manager.request_focus(desired, "tabs-switch")

        for index, child in enumerate(self.children):
            if index != new_index:
                child.set_visibility(Visibility.HIDDEN)

    @property
    def active_index_property(self) -> Property[int]:
        return self._active_index

    @property
    def active_index(self) -> int:
        return self._effective_active_index(self._active_index.get())

    def set_active_index(self, value: int) -> bool:
        return self._active_index.set(value)

    def activate_next(self) -> bool:
        if len(self.children) < 2:
            return False
        self.set_active_index((self.active_index + 1) % len(self.children))
        return True

    def activate_previous(self) -> bool:
        if len(self.children) < 2:
            return False
        self.set_active_index(
            (self.active_index + len(self.children) - 1) % len(self.children)
        )
        return True

    def _owns_presentation_target(self, target: object) -> bool:
        if target is None and self.tree is not None:
            target = self.tree.focused_widget
        current = target
        while isinstance(current, Widget):
            if isinstance(current, Tabs):
                return current is self
            current = current.parent
        return False

    def _register_commands(self) -> None:
        if self._commands is None:
            return
        for command_id, title in (
            ("view.next", "Activate next view"),
            ("view.previous", "Activate previous view"),
        ):
            if not self._commands.is_registered(command_id):
                self._commands.register_command(command_id, title)
        owner = weakref.ref(self)

        def enabled(context: CommandContext) -> bool:
            tabs = owner()
            return (
                tabs is not None
                and len(tabs.children) > 1
                and tabs._owns_presentation_target(context.target)
            )

        def handler(
            previous: bool,
        ) -> Callable[[CommandContext], CommandResult]:
            def invoke(_context: CommandContext) -> CommandResult:
                tabs = owner()
                if tabs is None:
                    return CommandResult.failed("view stack was destroyed")
                activated = (
                    tabs.activate_previous() if previous else tabs.activate_next()
                )
                return (
                    CommandResult.completed({"active_index": tabs.active_index})
                    if activated
                    else CommandResult.failed("view stack has fewer than two views")
                )

            return invoke

        def disabled(_context: CommandContext) -> str:
            return "active presentation scope does not contain multiple views"

        self._command_handlers.extend(
            (
                self._commands.add_handler(
                    "view.next",
                    HandlerTier.APPLICATION,
                    "",
                    enabled,
                    handler(False),
                    disabled,
                ),
                self._commands.add_handler(
                    "view.previous",
                    HandlerTier.APPLICATION,
                    "",
                    enabled,
                    handler(True),
                    disabled,
                ),
            )
        )

    def on_mount(self) -> None:
        self._commands = None if self.tree is None else self.tree.command_registry
        self._register_commands()

    def _detach_runtime_services(self) -> None:
        commands, self._commands = self._commands, None
        handlers = tuple(self._command_handlers)
        self._command_handlers.clear()
        errors: list[BaseException] = []
        if commands is not None:
            for command_handler in handlers:
                try:
                    commands.remove_handler(command_handler)
                except BaseException as error:
                    errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("tabs runtime detach failed", errors)

    def on_unmount(self) -> None:
        self._detach_runtime_services()

    def on_dispose(self) -> None:
        errors: list[BaseException] = []
        try:
            self._detach_runtime_services()
        except BaseException as error:
            errors.append(error)
        try:
            super().on_dispose()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("tabs disposal failed", errors)

    def on_create(self) -> None:
        self._synchronize_children()

    def on_children_changed(self) -> None:
        self._synchronize_children()

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        self._synchronize_children()
        return self._policy.measure(context, self.layout_node(), available)

    def on_arrange(self, context: LayoutContext, content: Rect) -> None:
        del content
        self._policy.arrange(context, self.layout_node(), self.arranged_rect)


class SplitPane(_ClippedContainer):
    """Weighted adjacent regions with persistent pointer-resizable dividers."""

    def __init__(
        self,
        config: WidgetConfig,
        axis: Axis = Axis.HORIZONTAL,
    ) -> None:
        if not isinstance(axis, Axis):
            raise _container_argument(
                "split axis must be an Axis", "axis", "avui.widgets.SplitPane"
            )
        super().__init__(
            _container_config(config, "SplitPane", "avui.widgets.SplitPane")
        )
        self._policy = SplitPaneLayout(axis=axis)
        self._router: EventRouter | None = None
        self._router_handlers: list[int] = []
        self._dragging_divider: int | None = None
        self._drag_start_coordinate = 0
        host = self.properties
        self._axis = Property(
            host,
            "axis",
            PropertyDeclaration(
                str,
                axis.value,
                normalize=lambda value: _enum_value(value, _AXES, "split.axis"),
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._weights: Property[list[Any]] = Property(
            host,
            "weights",
            PropertyDeclaration(
                list,
                [],
                normalize=lambda value: _normalize_split_vector(
                    value, "split.weights", MAX_SPLIT_WEIGHT
                ),
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._minima: Property[list[Any]] = Property(
            host,
            "minima",
            PropertyDeclaration(
                list,
                [],
                normalize=lambda value: _normalize_split_vector(
                    value, "split.minima", MAX_SPLIT_MINIMUM
                ),
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._axis.add_observer(self._axis_changed)
        self._weights.add_observer(
            lambda _old, value: setattr(
                self._policy, "weights", [int(item) for item in value]
            )
        )
        self._minima.add_observer(
            lambda _old, value: setattr(
                self._policy, "minima", [int(item) for item in value]
            )
        )
        self.declare_persistence_field(PersistenceField("weights", "array", []))

    def _axis_changed(self, _old: str, value: str) -> None:
        self._policy.axis = Axis(value)
        self._dragging_divider = None

    @property
    def axis_property(self) -> Property[str]:
        return self._axis

    @property
    def weights_property(self) -> Property[list[Any]]:
        return self._weights

    @property
    def minima_property(self) -> Property[list[Any]]:
        return self._minima

    @property
    def axis(self) -> Axis:
        return self._policy.axis

    @property
    def weights(self) -> tuple[int, ...]:
        return tuple(self._policy.weights)

    @property
    def minima(self) -> tuple[int, ...]:
        return tuple(self._policy.minima)

    @property
    def arranged_extents(self) -> tuple[int, ...]:
        return self._policy.arranged_extents

    @property
    def divider_rects(self) -> tuple[Rect, ...]:
        return self._policy.divider_rects

    def set_axis(self, axis: Axis) -> bool:
        if not isinstance(axis, Axis):
            raise self._public_argument_failure(
                "set_axis", "axis", "split axis must be an Axis"
            )
        return self._axis.set(axis.value)

    def set_weights(self, weights: Sequence[int]) -> bool:
        return self._weights.set(
            _split_vector_json(
                weights,
                "split weights",
                MAX_SPLIT_WEIGHT,
                source="avui.widgets.containers.SplitPane.set_weights",
                parameter="weights",
                address=self.address,
            )
        )

    def set_minima(self, minima: Sequence[int]) -> bool:
        return self._minima.set(
            _split_vector_json(
                minima,
                "split minima",
                MAX_SPLIT_MINIMUM,
                source="avui.widgets.containers.SplitPane.set_minima",
                parameter="minima",
                address=self.address,
            )
        )

    def resize_divider(self, divider_index: int, delta: int) -> bool:
        if not self._policy.resize_divider(divider_index, delta):
            return False
        return self._weights.set(list(self._policy.weights))

    @property
    def style_parts(self) -> tuple[str, ...]:
        return ("divider",)

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        return self._policy.measure(context, self.layout_node(), available)

    def on_arrange(self, context: LayoutContext, content: Rect) -> None:
        del content
        self._policy.arrange(context, self.layout_node(), self.arranged_rect)

    def on_paint(self, painter: Painter) -> None:
        glyphs = GlyphSet.ascii()
        if self.tree is not None and self.tree.style_engine is not None:
            glyphs = self.tree.style_engine.glyphs()
        style = self.resolved_part_style("divider")
        for divider in self._policy.divider_rects:
            if self.axis is Axis.HORIZONTAL:
                for y in range(divider.top, divider.bottom):
                    painter.write_text(Point(divider.left, y), glyphs.vertical, style)
            else:
                for x in range(divider.left, divider.right):
                    painter.write_text(Point(x, divider.top), glyphs.horizontal, style)

    def _register_input_handlers(self) -> None:
        if self._router is None:
            return
        router = self._router
        owner = weakref.ref(self)

        def pointer_pressed(context: EventContext) -> None:
            selected = owner()
            if selected is None:
                return
            point = Point(_event_int(context, "x"), _event_int(context, "y"))
            for index, divider in enumerate(selected._policy.divider_rects):
                if not divider.contains_point(point):
                    continue
                selected._dragging_divider = index
                selected._drag_start_coordinate = (
                    point.x if selected.axis is Axis.HORIZONTAL else point.y
                )
                context.mark_handled()
                return

        def pointer_moved(context: EventContext) -> None:
            selected = owner()
            if selected is None or selected._dragging_divider is None:
                return
            coordinate = _event_int(
                context,
                "x" if selected.axis is Axis.HORIZONTAL else "y",
                selected._drag_start_coordinate,
            )
            selected.resize_divider(
                selected._dragging_divider,
                coordinate - selected._drag_start_coordinate,
            )
            context.mark_handled()

        def pointer_released(context: EventContext) -> None:
            selected = owner()
            if selected is None or selected._dragging_divider is None:
                return
            selected._dragging_divider = None
            context.mark_handled()

        for event_type, handler in (
            ("input.mouse.pressed", pointer_pressed),
            ("input.mouse.moved", pointer_moved),
            ("input.mouse.released", pointer_released),
        ):
            self._router_handlers.append(router.add_handler(self, event_type, handler))

    def on_mount(self) -> None:
        owner = self.tree
        if owner is None:
            return
        self._router = owner.router
        self._register_input_handlers()

    def _detach_runtime_services(self) -> None:
        router, self._router = self._router, None
        handlers = tuple(self._router_handlers)
        self._router_handlers.clear()
        captured = router is not None and router.pointer_capture is self
        self._dragging_divider = None
        self._drag_start_coordinate = 0
        errors: list[BaseException] = []
        if router is not None and captured:
            try:
                router.release_pointer_capture()
            except BaseException as error:
                errors.append(error)
        if router is not None:
            for handler in handlers:
                try:
                    router.remove_handler(handler)
                except BaseException as error:
                    errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("split pane runtime detach failed", errors)

    def on_unmount(self) -> None:
        self._detach_runtime_services()

    def on_dispose(self) -> None:
        errors: list[BaseException] = []
        try:
            self._detach_runtime_services()
        except BaseException as error:
            errors.append(error)
        try:
            super().on_dispose()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("split pane disposal failed", errors)

    def inspect(self) -> dict[str, Any]:
        output = super().inspect()
        output["split"] = {
            "axis": self.axis.value,
            "weights": list(self.weights),
            "minima": list(self.minima),
            "extents": list(self.arranged_extents),
            "dividers": [
                {
                    "x": divider.origin.x,
                    "y": divider.origin.y,
                    "width": divider.size.width,
                    "height": divider.size.height,
                }
                for divider in self.divider_rects
            ],
        }
        return output


__all__ = [
    "MAX_CONTAINER_ITEMS",
    "MAX_FRAME_DECORATION_BYTES",
    "MAX_FRAME_PADDING",
    "MAX_SPLIT_CHILDREN",
    "MAX_TAB_CHILDREN",
    "Dock",
    "Flex",
    "Frame",
    "Grid",
    "Overlay",
    "ScrollView",
    "Stack",
    "SplitPane",
    "Tabs",
]
