"""Deterministic rendering primitives for AVUI/Python."""

from avui.layout.fallback import TOO_SMALL_MESSAGE

from .canvas import Canvas, PaintError, Painter, PainterMode
from .cell import Cell, JsonScalar, JsonValue
from .damage import DamageSet
from .diff import (
    DIFF_GAP_TOLERANCE,
    DiffRun,
    DiffTransaction,
    apply_transaction,
    diff_frames,
)
from .display_list import (
    ClearOp,
    Cursor,
    CursorShape,
    DisplayList,
    DisplayListError,
    RunOp,
    cell_to_json,
    color_from_json,
    color_to_json,
    display_list_from_canvas,
    style_from_json,
    style_to_json,
)
from .pipeline import (
    FrameMetrics,
    FramePipeline,
    OverlayOptions,
    Paintable,
    PipelineConfig,
    StageTimings,
)
from .sgr import StyledText, StyledTextSpan, sanitize_sgr
from .style import (
    Attr,
    Color,
    ColorKind,
    Hyperlink,
    Style,
    degrade_attrs,
    degrade_color,
    degrade_style,
    nearest_system_16,
    nearest_xterm_256,
    xterm_256_rgb,
)

__all__ = [
    "DIFF_GAP_TOLERANCE",
    "Attr",
    "Canvas",
    "Cell",
    "ClearOp",
    "Color",
    "ColorKind",
    "Cursor",
    "CursorShape",
    "DamageSet",
    "DiffRun",
    "DiffTransaction",
    "DisplayList",
    "DisplayListError",
    "Hyperlink",
    "JsonScalar",
    "JsonValue",
    "PaintError",
    "Painter",
    "PainterMode",
    "RunOp",
    "Style",
    "StyledText",
    "StyledTextSpan",
    "TOO_SMALL_MESSAGE",
    "FrameMetrics",
    "FramePipeline",
    "OverlayOptions",
    "Paintable",
    "PipelineConfig",
    "StageTimings",
    "apply_transaction",
    "cell_to_json",
    "color_from_json",
    "color_to_json",
    "diff_frames",
    "degrade_attrs",
    "degrade_color",
    "degrade_style",
    "display_list_from_canvas",
    "style_from_json",
    "style_to_json",
    "sanitize_sgr",
    "nearest_system_16",
    "nearest_xterm_256",
    "xterm_256_rgb",
]
