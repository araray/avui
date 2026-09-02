"""Complete integer-only AVUI layout engine and container policies."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from avui.widget.widget import Widget

from .box import (
    BoxModel,
    BoxRects,
    CollapsePresentation,
    CollapseTracker,
    EdgeSizes,
    inset,
    resolve_box,
)
from .containers import (
    MAX_GRID_TRACKS,
    MAX_SPLIT_MINIMUM,
    MAX_SPLIT_WEIGHT,
    SPLIT_DIVIDER_EXTENT,
    DockEdge,
    DockLayout,
    FlexAlign,
    FlexItem,
    FlexJustify,
    FlexLayout,
    FrameLayout,
    GridLayout,
    GridPlacement,
    OverlayLayout,
    OverlayPlacement,
    ScrollLayout,
    SplitPaneLayout,
    StackLayout,
    ViewStackLayout,
)
from .distribute import FILL_WEIGHT, Distribution, Track, distribute
from .engine import (
    LayoutEngine,
    LayoutEngineConfig,
    LayoutResult,
    OscillationDiagnostic,
    OscillationParticipant,
    PassSample,
)
from .fallback import (
    DEFAULT_MIN_SIZE,
    TOO_SMALL_MESSAGE,
    below_min_size,
    centered_message_rect,
)
from .inspect import LayoutRecord, LayoutRecorder
from .node import (
    Axis,
    InvalidationCause,
    LayoutContext,
    LayoutNode,
    cross_axis,
    extent_on,
)
from .overflow import (
    EllipsisPlacement,
    OverflowDecision,
    OverflowPolicy,
    resolve_overflow,
)
from .units import (
    MAX_CELLS_VALUE,
    MAX_FR_WEIGHT,
    MAX_PERCENT_VALUE,
    Bound,
    BoundUnit,
    Length,
    LengthKind,
    UnitError,
    length_from_json,
    length_to_json,
    parse_length,
    resolve_absolute,
    resolve_bound,
)


def Vertical(*children: Widget, id: str | None = None) -> Widget:
    """Construct a vertical Stack without importing widgets at module load."""

    from avui.widgets.containers import Stack

    return Stack(*children, id=id, axis=Axis.VERTICAL)


def Horizontal(*children: Widget, id: str | None = None) -> Widget:
    """Construct a horizontal Stack without importing widgets at module load."""

    from avui.widgets.containers import Stack

    return Stack(*children, id=id, axis=Axis.HORIZONTAL)

__all__ = [
    "DEFAULT_MIN_SIZE",
    "FILL_WEIGHT",
    "MAX_CELLS_VALUE",
    "MAX_FR_WEIGHT",
    "MAX_GRID_TRACKS",
    "MAX_PERCENT_VALUE",
    "MAX_SPLIT_MINIMUM",
    "MAX_SPLIT_WEIGHT",
    "SPLIT_DIVIDER_EXTENT",
    "TOO_SMALL_MESSAGE",
    "Axis",
    "Bound",
    "BoundUnit",
    "BoxModel",
    "BoxRects",
    "CollapsePresentation",
    "CollapseTracker",
    "Distribution",
    "DockEdge",
    "DockLayout",
    "EdgeSizes",
    "EllipsisPlacement",
    "FlexAlign",
    "FlexItem",
    "FlexJustify",
    "FlexLayout",
    "FrameLayout",
    "GridLayout",
    "GridPlacement",
    "Horizontal",
    "InvalidationCause",
    "LayoutContext",
    "LayoutEngine",
    "LayoutEngineConfig",
    "LayoutNode",
    "LayoutRecord",
    "LayoutRecorder",
    "LayoutResult",
    "Length",
    "LengthKind",
    "OscillationDiagnostic",
    "OscillationParticipant",
    "OverflowDecision",
    "OverflowPolicy",
    "OverlayLayout",
    "OverlayPlacement",
    "PassSample",
    "ScrollLayout",
    "SplitPaneLayout",
    "StackLayout",
    "Track",
    "UnitError",
    "Vertical",
    "ViewStackLayout",
    "below_min_size",
    "centered_message_rect",
    "cross_axis",
    "distribute",
    "extent_on",
    "inset",
    "length_from_json",
    "length_to_json",
    "parse_length",
    "resolve_absolute",
    "resolve_bound",
    "resolve_box",
    "resolve_overflow",
]
