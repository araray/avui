"""Debug-overlay render decorator (AVUI-OBS-005).

Projects a frame-local :class:`~avui.observability.overlay.OverlayFrame`
onto a committed :class:`~avui.render.canvas.Canvas` as ordinary styled
cells. The decorator is a pure post-composition function: it reads the
composed frame, writes overlay cells, and returns the count of overlay
cells written. It never mutates layout or hit testing.

Closed presentation modes:

* ``color`` — overlay semantics carried by background color plus glyph,
  degraded per the capability profile's color level (AVUI-STY-004);
* ``mono`` — colors dropped; every overlay kind keeps its attribute set
  and glyph so state stays distinguishable (AVUI-STY-005, AVUI-A11Y-007);
* ``ascii`` — glyphs degrade to the ASCII set (AVUI-STY-006,
  AVUI-I18N-004).

Disabled overlays write nothing: zero ordinary-output change while the
feature is off is a precondition, so :func:`apply_overlays` is only
invoked by the caller when overlays are explicitly enabled.

Parity contract with
``cpp/include/avui/observability/overlay_render.hpp``: identical glyph
tables, attribute assignments, degradation ladder, and composition
discipline; goldens are shared through the headless corpus.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from avui.backend.capabilities import CapabilityProfile, ColorLevel
from avui.core import Point
from avui.errors import ArgumentError
from avui.render import Cell
from avui.render.canvas import Canvas
from avui.render.style import Attr, Color, Style

from .overlay import (
    HEAT_LEVEL_MAX,
    OverlayFrame,
    OverlayKind,
)

__all__ = [
    "OverlayConfig",
    "OverlayPresentation",
    "apply_overlays",
    "overlay_presentation_for",
]


class OverlayPresentation(str, Enum):
    """Closed presentation modes (color, monochrome, ASCII)."""

    COLOR = "color"
    MONO = "mono"
    ASCII = "ascii"


def overlay_presentation_for(
    profile: CapabilityProfile, requested: OverlayPresentation
) -> OverlayPresentation:
    """Select the presentation for a capability profile (deterministic)."""

    if not isinstance(profile, CapabilityProfile):
        raise ArgumentError(
            "overlay presentation requires a CapabilityProfile",
            parameter="profile",
            source="avui.observability.overlay_render",
        )
    if not isinstance(requested, OverlayPresentation):
        raise ArgumentError(
            "overlay presentation must be an OverlayPresentation",
            parameter="requested",
            source="avui.observability.overlay_render",
        )
    if not profile.unicode.utf8:
        return OverlayPresentation.ASCII
    if profile.color.level is ColorLevel.MONO and requested is (
        OverlayPresentation.COLOR
    ):
        return OverlayPresentation.MONO
    return requested


@dataclass(slots=True)
class OverlayConfig:
    """Which overlay kinds are drawn, and how (explicit enablement)."""

    layout_boxes: bool = False
    clip_rectangles: bool = False
    focusability: bool = False
    damaged_regions: bool = False
    repaint_heatmap: bool = False
    cell_width_anomalies: bool = False
    z_order: bool = False
    hit_test_targets: bool = False
    presentation: OverlayPresentation = OverlayPresentation.COLOR
    reduced_motion: bool = False

    def __post_init__(self) -> None:
        for flag in (
            "layout_boxes",
            "clip_rectangles",
            "focusability",
            "damaged_regions",
            "repaint_heatmap",
            "cell_width_anomalies",
            "z_order",
            "hit_test_targets",
            "reduced_motion",
        ):
            if type(getattr(self, flag)) is not bool:
                raise ArgumentError(
                    "overlay configuration flags must be booleans",
                    parameter=flag,
                    source="avui.observability.overlay_render",
                )
        if not isinstance(self.presentation, OverlayPresentation):
            raise ArgumentError(
                "overlay presentation must be typed",
                parameter="presentation",
                source="avui.observability.overlay_render",
            )

    def any_enabled(self) -> bool:
        """True when at least one overlay kind is enabled."""

        return any(
            (
                self.layout_boxes,
                self.clip_rectangles,
                self.focusability,
                self.damaged_regions,
                self.repaint_heatmap,
                self.cell_width_anomalies,
                self.z_order,
                self.hit_test_targets,
            )
        )


def _kind_style(
    kind: OverlayKind,
    heat_level: int,
    presentation: OverlayPresentation,
) -> Style:
    """Style for one overlay kind under the closed presentation mode."""

    if presentation is OverlayPresentation.COLOR:
        # Closed color assignments; degrade_color walks the ladder for
        # 16/8/mono profiles (AVUI-STY-004).
        palette = {
            OverlayKind.LAYOUT_BOXES: 4,  # blue
            OverlayKind.CLIP_RECTANGLES: 6,  # cyan
            OverlayKind.FOCUSABILITY: 3,  # yellow
            OverlayKind.DAMAGED_REGIONS: 1,  # red
            OverlayKind.CELL_WIDTH_ANOMALIES: 5,  # magenta
            OverlayKind.Z_ORDER: 2,  # green
            OverlayKind.HIT_TEST_TARGETS: 7,  # white
        }
        if kind is OverlayKind.REPAINT_HEATMAP:
            # Closed 3-level ladder: blue < magenta < red.
            index = 4 if heat_level <= 1 else 5 if heat_level == 2 else 1
        else:
            index = palette[kind]
        return Style(bg=Color.named(index))

    # Mono/ASCII: attributes only (AVUI-STY-005 non-color rule).
    attrs: dict[OverlayKind, Attr] = {
        OverlayKind.LAYOUT_BOXES: Attr.UNDERLINE,
        OverlayKind.CLIP_RECTANGLES: Attr.DIM,
        OverlayKind.FOCUSABILITY: Attr.BOLD,
        OverlayKind.DAMAGED_REGIONS: Attr.REVERSE,
        OverlayKind.CELL_WIDTH_ANOMALIES: Attr.UNDERLINE | Attr.BOLD,
        OverlayKind.Z_ORDER: Attr.ITALIC,
        OverlayKind.HIT_TEST_TARGETS: Attr.BOLD | Attr.REVERSE,
    }
    if kind is OverlayKind.REPAINT_HEATMAP:
        if heat_level == 1:
            return Style(attrs=Attr.DIM)
        if heat_level >= HEAT_LEVEL_MAX:
            return Style(attrs=Attr.BOLD)
        return Style()
    return Style(attrs=attrs[kind])


def _presentation_glyphs(presentation: OverlayPresentation) -> dict[str, str]:
    """The glyph tables: unicode set first, ASCII fallback per STY-006."""

    if presentation is OverlayPresentation.ASCII:
        return {
            "layout_corner": "+",
            "clip_marker": "#",
            "focus_marker": ">",
            "damage_marker": "~",
            "heat_1": ".",
            "heat_2": "o",
            "heat_3": "#",
            "hit_marker": "@",
        }
    return {
        "layout_corner": "┌",
        "clip_marker": "▒",
        "focus_marker": "»",
        "damage_marker": "▨",
        "heat_1": "▁",
        "heat_2": "▄",
        "heat_3": "█",
        "hit_marker": "◎",
    }


def _put_marker(
    canvas: Canvas, at: Point, grapheme: str, style: Style
) -> bool:
    """Write one width-1 marker; overlay cells never split a wide grapheme."""

    if not canvas.in_bounds(at):
        return False
    canvas.set_cell(at, Cell(grapheme=grapheme, width=1, style=style))
    return True


def _draw_layout_boxes(
    canvas: Canvas, frame: OverlayFrame, base: Style, glyphs: dict[str, str]
) -> int:
    written = 0
    for region in frame.layout_boxes:
        rect = region.rect
        if (
            rect.empty
            or not canvas.in_bounds(rect.origin)
            or rect.right > canvas.size.width
            or rect.bottom > canvas.size.height
        ):
            continue
        for corner in (
            rect.origin,
            Point(rect.right - 1, rect.top),
            Point(rect.left, rect.bottom - 1),
            Point(rect.right - 1, rect.bottom - 1),
        ):
            if _put_marker(canvas, corner, glyphs["layout_corner"], base):
                written += 1
    return written


def _draw_clips(
    canvas: Canvas, frame: OverlayFrame, base: Style, glyphs: dict[str, str]
) -> int:
    written = 0
    for region in frame.clip_rectangles:
        rect = region.rect
        if rect.empty:
            continue
        right = min(rect.right, canvas.size.width)
        bottom = min(rect.bottom, canvas.size.height)
        for x in range(max(0, rect.left), right):
            for y in (rect.top, bottom - 1):
                if _put_marker(
                    canvas, Point(x, y), glyphs["clip_marker"], base
                ):
                    written += 1
        for y in range(max(0, rect.top), bottom):
            for x in (rect.left, right - 1):
                if _put_marker(
                    canvas, Point(x, y), glyphs["clip_marker"], base
                ):
                    written += 1
    return written


def _draw_focus(
    canvas: Canvas, frame: OverlayFrame, base: Style, glyphs: dict[str, str]
) -> int:
    written = 0
    for entry in frame.focus_entries:
        if not canvas.in_bounds(entry.rect.origin):
            continue
        digit = chr(ord("0") + entry.traversal_position % 10)
        marker = glyphs["focus_marker"] if entry.focused else digit
        if _put_marker(canvas, entry.rect.origin, marker, base):
            written += 1
    return written


def _draw_damage(
    canvas: Canvas, frame: OverlayFrame, base: Style, glyphs: dict[str, str]
) -> int:
    written = 0
    for rect in frame.damaged_regions:
        if rect.empty:
            continue
        corners = [rect.origin]
        if rect.size.width > 1:
            corners.append(Point(rect.right - 1, rect.top))
        if rect.size.height > 1:
            corners.append(Point(rect.left, rect.bottom - 1))
        if rect.size.width > 1 and rect.size.height > 1:
            corners.append(Point(rect.right - 1, rect.bottom - 1))
        for corner in corners:
            if _put_marker(canvas, corner, glyphs["damage_marker"], base):
                written += 1
    return written


def _draw_heat(
    canvas: Canvas,
    frame: OverlayFrame,
    heat: object,
    color_presentation: bool,
    glyphs: dict[str, str],
) -> int:
    from .overlay import OverlayRepaintWindow

    if heat is None:
        # Frame-local fallback: every repainted cell this frame gets level 1.
        written = 0
        base = _kind_style(
            OverlayKind.REPAINT_HEATMAP, 1,
            OverlayPresentation.COLOR
            if color_presentation
            else OverlayPresentation.MONO,
        )
        for point, count in sorted(
            frame.repaint_counts.items(),
            key=lambda item: (item[0].y, item[0].x),
        ):
            if count > 0 and _put_marker(canvas, point, glyphs["heat_1"], base):
                written += 1
        return written

    if not isinstance(heat, OverlayRepaintWindow):
        raise ArgumentError(
            "overlay heatmap requires an OverlayRepaintWindow or None",
            parameter="heat",
            source="avui.observability.overlay_render",
        )
    written = 0
    points: set[tuple[int, int]] = set()
    for index in range(len(heat)):
        for point in heat.frame_counts(index):
            points.add((point.x, point.y))
    for x, y in sorted(points):
        level = heat.level(Point(x, y))
        if level == 0:
            continue
        marker = glyphs["heat_1"] if level == 1 else (
            glyphs["heat_2"] if level == 2 else glyphs["heat_3"]
        )
        style = _kind_style(
            OverlayKind.REPAINT_HEATMAP,
            level,
            OverlayPresentation.COLOR
            if color_presentation
            else OverlayPresentation.MONO,
        )
        if _put_marker(canvas, Point(x, y), marker, style):
            written += 1
    return written


def _draw_width_anomalies(canvas: Canvas, frame: OverlayFrame, base: Style) -> int:
    # Width anomalies are marked style-only: replacing a wide lead's glyph
    # would destroy the grapheme being flagged, so the marker merges into
    # the cell style instead. Orphan continuations cannot survive Canvas
    # invariants; they are reported in the model but skipped here.
    written = 0
    for anomaly in frame.width_anomalies:
        if anomaly.orphan_continuation or not canvas.in_bounds(anomaly.at):
            continue
        cell = canvas.cell(anomaly.at)
        if cell.width != 2 or cell.continuation:
            continue
        canvas.set_cell(
            anomaly.at,
            Cell(
                grapheme=cell.grapheme,
                width=2,
                style=cell.style.merge(base),
            ),
        )
        written += 1
    return written


def _draw_z_order(canvas: Canvas, frame: OverlayFrame, base: Style) -> int:
    written = 0
    for region in frame.z_order_regions:
        if not canvas.in_bounds(region.rect.origin):
            continue
        digit = chr(ord("0") + region.depth % 10)
        if _put_marker(canvas, region.rect.origin, digit, base):
            written += 1
    return written


def _draw_hits(
    canvas: Canvas, frame: OverlayFrame, base: Style, glyphs: dict[str, str]
) -> int:
    written = 0
    for target in frame.hit_targets:
        if not canvas.in_bounds(target.rect.origin):
            continue
        digit = chr(ord("0") + target.z_rank % 10)
        if _put_marker(canvas, target.rect.origin, digit, base):
            written += 1
        if (
            target.rect.size.width > 1
            and target.rect.right - 1 < canvas.size.width
            and _put_marker(
                canvas,
                Point(target.rect.right - 1, target.rect.top),
                glyphs["hit_marker"],
                base,
            )
        ):
            written += 1
    return written


def apply_overlays(
    canvas: Canvas,
    frame: OverlayFrame,
    config: OverlayConfig,
    profile: CapabilityProfile,
    heat: object | None = None,
) -> int:
    """Project ``frame`` onto ``canvas``; return the cells actually written."""

    if not isinstance(canvas, Canvas):
        raise ArgumentError(
            "overlay decoration requires a Canvas",
            parameter="canvas",
            source="avui.observability.overlay_render",
        )
    if not isinstance(frame, OverlayFrame):
        raise ArgumentError(
            "overlay decoration requires an OverlayFrame",
            parameter="frame",
            source="avui.observability.overlay_render",
        )
    if not isinstance(config, OverlayConfig):
        raise ArgumentError(
            "overlay decoration requires an OverlayConfig",
            parameter="config",
            source="avui.observability.overlay_render",
        )
    if not config.any_enabled():
        return 0  # explicit-disabled gate: zero ordinary-output change

    presentation = overlay_presentation_for(profile, config.presentation)
    glyphs = _presentation_glyphs(presentation)
    written = 0

    if config.layout_boxes:
        written += _draw_layout_boxes(
            canvas,
            frame,
            _kind_style(OverlayKind.LAYOUT_BOXES, 0, presentation),
            glyphs,
        )
    if config.clip_rectangles:
        written += _draw_clips(
            canvas,
            frame,
            _kind_style(OverlayKind.CLIP_RECTANGLES, 0, presentation),
            glyphs,
        )
    if config.focusability:
        written += _draw_focus(
            canvas,
            frame,
            _kind_style(OverlayKind.FOCUSABILITY, 0, presentation),
            glyphs,
        )
    if config.damaged_regions:
        written += _draw_damage(
            canvas,
            frame,
            _kind_style(OverlayKind.DAMAGED_REGIONS, 0, presentation),
            glyphs,
        )
    if config.repaint_heatmap:
        written += _draw_heat(
            canvas,
            frame,
            heat,
            presentation is OverlayPresentation.COLOR,
            glyphs,
        )
    if config.cell_width_anomalies:
        written += _draw_width_anomalies(
            canvas,
            frame,
            _kind_style(OverlayKind.CELL_WIDTH_ANOMALIES, 0, presentation),
        )
    if config.z_order:
        written += _draw_z_order(
            canvas,
            frame,
            _kind_style(OverlayKind.Z_ORDER, 0, presentation),
        )
    if config.hit_test_targets:
        written += _draw_hits(
            canvas,
            frame,
            _kind_style(OverlayKind.HIT_TEST_TARGETS, 0, presentation),
            glyphs,
        )
    return written
