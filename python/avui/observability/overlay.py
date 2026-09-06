"""The debug-overlay signal of Table 14.20 (AVUI-OBS-005).

The bounded, frame-local model behind the visual debug overlays: one
:class:`OverlayFrame` carries the frame-local geometry of the eight required
overlay sets — layout boxes, clip rectangles, focusability/tab order,
dirty/damaged regions, repaint-frequency heatmap, cell-width anomalies,
z-order, and hit-test targets — in cell space.

Retention is bounded and frame-local: a frame model retains only geometry
and bounded sanitized labels (never application payload text), and the whole
record lives for exactly one frame. Overflow is visible: anomaly reports and
node collections are truncated with counted totals, and the repaint
window's heat levels saturate instead of growing.

Parity contract with ``cpp/include/avui/observability/overlay.hpp``:
identical overlay kinds and closed constants, identical per-cell model
semantics, and identical canonical JSON projection of the shared overlay
corpus at ``tests/observability/avui_debug_overlay_v1.json``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from avui.core import Point, Rect, Size
from avui.errors import ArgumentError
from avui.render.canvas import Canvas

HEAT_LEVEL_MAX = 3
MAX_ANOMALY_REPORTS_PER_FRAME = 1024
MAX_OVERLAY_LABEL_BYTES = 64
MAX_NODES_PER_FRAME = 4096
DEFAULT_REPAINT_WINDOW_CAPACITY = 8
MAX_REPAINT_WINDOW_CAPACITY = 240


class OverlayKind(str, Enum):
    """The closed eight-kind overlay set (Table 14.20)."""

    LAYOUT_BOXES = "layout-boxes"
    CLIP_RECTANGLES = "clip-rectangles"
    FOCUSABILITY = "focusability"
    DAMAGED_REGIONS = "damaged-regions"
    REPAINT_HEATMAP = "repaint-heatmap"
    CELL_WIDTH_ANOMALIES = "cell-width-anomalies"
    Z_ORDER = "z-order"
    HIT_TEST_TARGETS = "hit-test-targets"


def _require_size(value: object, parameter: str) -> Size:
    if not isinstance(value, Size):
        raise ArgumentError(
            "overlay frame geometry requires a Size",
            parameter=parameter,
            source="avui.observability.overlay",
        )
    return value


def _bounded_label(value: str) -> str:
    encoded = value.encode("utf-8")
    if len(encoded) <= MAX_OVERLAY_LABEL_BYTES:
        return value
    clipped = encoded[:MAX_OVERLAY_LABEL_BYTES].decode("utf-8", errors="ignore")
    return clipped


def _clamp_rect(rect: Rect, frame: Size) -> Rect:
    if rect.empty:
        return rect
    left = max(0, rect.left)
    top = max(0, rect.top)
    right = min(frame.width, rect.right)
    bottom = min(frame.height, rect.bottom)
    if right <= left or bottom <= top:
        return Rect.from_xywh(left, top, 0, 0)
    return Rect.from_xywh(left, top, right - left, bottom - top)


@dataclass(frozen=True, slots=True)
class OverlayRegion:
    """One labeled rectangle in overlay coordinates."""

    rect: Rect
    label: str = ""
    depth: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.rect, Rect):
            raise ArgumentError(
                "overlay region requires a Rect",
                parameter="rect",
                source="avui.observability.overlay",
            )
        if not isinstance(self.label, str):
            raise ArgumentError(
                "overlay region label must be text",
                parameter="label",
                source="avui.observability.overlay",
            )
        if type(self.depth) is not int or self.depth < 0:
            raise ArgumentError(
                "overlay region depth must be a non-negative integer",
                parameter="depth",
                source="avui.observability.overlay",
            )


@dataclass(frozen=True, slots=True)
class OverlayFocusEntry:
    """One focusability entry with its traversal position."""

    rect: Rect
    node_id: str = ""
    tab_index: int = 0
    traversal_position: int = 0
    focused: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.rect, Rect):
            raise ArgumentError(
                "overlay focus entry requires a Rect",
                parameter="rect",
                source="avui.observability.overlay",
            )
        if not isinstance(self.node_id, str):
            raise ArgumentError(
                "overlay focus entry node id must be text",
                parameter="node_id",
                source="avui.observability.overlay",
            )
        if type(self.tab_index) is not int or not -(
            2**31
        ) <= self.tab_index < 2**31:
            raise ArgumentError(
                "overlay focus entry tab index is outside the closed domain",
                parameter="tab_index",
                source="avui.observability.overlay",
            )
        if type(self.traversal_position) is not int or (
            self.traversal_position < 0
        ):
            raise ArgumentError(
                "overlay traversal position must be non-negative",
                parameter="traversal_position",
                source="avui.observability.overlay",
            )
        if type(self.focused) is not bool:
            raise ArgumentError(
                "overlay focus flag must be a boolean",
                parameter="focused",
                source="avui.observability.overlay",
            )


@dataclass(frozen=True, slots=True)
class OverlayWidthAnomaly:
    """One cell-width anomaly (a wide lead, or a defensive orphan)."""

    at: Point
    width: int = 0
    orphan_continuation: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.at, Point):
            raise ArgumentError(
                "overlay width anomaly requires a Point",
                parameter="at",
                source="avui.observability.overlay",
            )
        if type(self.width) is not int or not 0 <= self.width <= 2:
            raise ArgumentError(
                "overlay width anomaly width must be 0, 1, or 2",
                parameter="width",
                source="avui.observability.overlay",
            )
        if type(self.orphan_continuation) is not bool:
            raise ArgumentError(
                "overlay orphan flag must be a boolean",
                parameter="orphan_continuation",
                source="avui.observability.overlay",
            )


@dataclass(frozen=True, slots=True)
class OverlayHitTarget:
    """One hit-test target with its composed-frame front-to-back rank."""

    rect: Rect
    node_id: str = ""
    address: str = ""
    z_rank: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.rect, Rect):
            raise ArgumentError(
                "overlay hit target requires a Rect",
                parameter="rect",
                source="avui.observability.overlay",
            )
        if not isinstance(self.node_id, str) or not isinstance(
            self.address, str
        ):
            raise ArgumentError(
                "overlay hit target identity must be text",
                parameter="node_id/address",
                source="avui.observability.overlay",
            )
        if type(self.z_rank) is not int or self.z_rank < 0:
            raise ArgumentError(
                "overlay hit target rank must be non-negative",
                parameter="z_rank",
                source="avui.observability.overlay",
            )


@dataclass(frozen=True, slots=True)
class OverlayNodeIdentity:
    """One node identity supplied to the collectors."""

    id: str
    frame: Rect
    depth: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.id, str):
            raise ArgumentError(
                "overlay node identity must be text",
                parameter="id",
                source="avui.observability.overlay",
            )
        if not isinstance(self.frame, Rect):
            raise ArgumentError(
                "overlay node identity requires a Rect",
                parameter="frame",
                source="avui.observability.overlay",
            )
        if type(self.depth) is not int or self.depth < 0:
            raise ArgumentError(
                "overlay node depth must be non-negative",
                parameter="depth",
                source="avui.observability.overlay",
            )


@dataclass
class OverlayFrame:
    """The frame-local overlay model; consumed and dropped per frame."""

    size: Size = field(default_factory=Size)
    seq: int = 0
    layout_boxes: list[OverlayRegion] = field(default_factory=list)
    clip_rectangles: list[OverlayRegion] = field(default_factory=list)
    focus_entries: list[OverlayFocusEntry] = field(default_factory=list)
    damaged_regions: list[Rect] = field(default_factory=list)
    repaint_counts: dict[Point, int] = field(default_factory=dict)
    width_anomalies: list[OverlayWidthAnomaly] = field(default_factory=list)
    width_anomalies_truncated: int = 0
    z_order_regions: list[OverlayRegion] = field(default_factory=list)
    hit_targets: list[OverlayHitTarget] = field(default_factory=list)

    @property
    def retained_count(self) -> int:
        """Total retained regions/entries across the closed collections."""

        return (
            len(self.layout_boxes)
            + len(self.clip_rectangles)
            + len(self.focus_entries)
            + len(self.damaged_regions)
            + len(self.width_anomalies)
            + len(self.z_order_regions)
            + len(self.hit_targets)
            + len(self.repaint_counts)
        )

    def clamp_and_bound(self, frame_size: Size) -> None:
        """Clamp geometry to the frame and enforce the closed bounds."""

        _require_size(frame_size, "frame_size")
        self.size = frame_size

        def bound_regions(regions: list[OverlayRegion]) -> None:
            del regions[MAX_NODES_PER_FRAME :]
            for index, region in enumerate(regions):
                regions[index] = OverlayRegion(
                    rect=_clamp_rect(region.rect, frame_size),
                    label=_bounded_label(region.label),
                    depth=region.depth,
                )

        bound_regions(self.layout_boxes)
        bound_regions(self.clip_rectangles)
        bound_regions(self.z_order_regions)

        del self.focus_entries[MAX_NODES_PER_FRAME :]
        self.focus_entries = [
            OverlayFocusEntry(
                rect=_clamp_rect(entry.rect, frame_size),
                node_id=_bounded_label(entry.node_id),
                tab_index=entry.tab_index,
                traversal_position=entry.traversal_position,
                focused=entry.focused,
            )
            for entry in self.focus_entries
        ]

        del self.damaged_regions[MAX_NODES_PER_FRAME :]
        self.damaged_regions = [
            _clamp_rect(rect, frame_size) for rect in self.damaged_regions
        ]

        del self.hit_targets[MAX_NODES_PER_FRAME :]
        self.hit_targets = [
            OverlayHitTarget(
                rect=_clamp_rect(target.rect, frame_size),
                node_id=_bounded_label(target.node_id),
                address=_bounded_label(target.address),
                z_rank=target.z_rank,
            )
            for target in self.hit_targets
        ]

        if len(self.width_anomalies) > MAX_ANOMALY_REPORTS_PER_FRAME:
            self.width_anomalies_truncated += (
                len(self.width_anomalies) - MAX_ANOMALY_REPORTS_PER_FRAME
            )
            del self.width_anomalies[MAX_ANOMALY_REPORTS_PER_FRAME :]
        self.width_anomalies = [
            anomaly
            for anomaly in self.width_anomalies
            if 0 <= anomaly.at.x < frame_size.width
            and 0 <= anomaly.at.y < frame_size.height
        ]

        self.repaint_counts = {
            point: count
            for point, count in self.repaint_counts.items()
            if 0 <= point.x < frame_size.width and 0 <= point.y < frame_size.height
        }


class OverlayRepaintWindow:
    """Per-cell heatmap over a bounded sliding window of frames."""

    __slots__ = ("_capacity", "_frames", "_evicted")

    def __init__(self, capacity: int = DEFAULT_REPAINT_WINDOW_CAPACITY) -> None:
        if type(capacity) is not int or capacity < 1:
            raise ArgumentError(
                "overlay repaint window capacity must be a positive integer",
                parameter="capacity",
                source="avui.observability.overlay",
            )
        if capacity > MAX_REPAINT_WINDOW_CAPACITY:
            raise ArgumentError(
                "overlay repaint window capacity exceeds the closed maximum",
                parameter="capacity",
                source="avui.observability.overlay",
                context={"maximum": MAX_REPAINT_WINDOW_CAPACITY},
            )
        self._capacity = capacity
        self._frames: list[dict[Point, int]] = []
        self._evicted = 0

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def evicted(self) -> int:
        return self._evicted

    def __len__(self) -> int:
        return len(self._frames)

    def record(self, counts: dict[Point, int] | None) -> int:
        """Fold one frame's per-cell counts; return the eviction total."""

        if counts is None:
            counts = {}
        if not isinstance(counts, dict):
            raise ArgumentError(
                "overlay repaint counts must be a mapping",
                parameter="counts",
                source="avui.observability.overlay",
            )
        prepared: dict[Point, int] = {}
        for point, count in counts.items():
            if not isinstance(point, Point):
                raise ArgumentError(
                    "overlay repaint count keys must be Points",
                    parameter="counts",
                    source="avui.observability.overlay",
                )
            if type(count) is not int or count < 0:
                raise ArgumentError(
                    "overlay repaint counts must be non-negative integers",
                    parameter="counts",
                    source="avui.observability.overlay",
                )
            prepared[point] = count
        self._frames.append(prepared)
        if len(self._frames) > self._capacity:
            del self._frames[0]
            self._evicted += 1
        return self._evicted

    def frame_counts(self, index: int) -> dict[Point, int]:
        """The per-cell counts of one retained frame (bounds-checked)."""

        if type(index) is not int or not 0 <= index < len(self._frames):
            raise ArgumentError(
                "overlay repaint frame index is outside the window",
                parameter="index",
                source="avui.observability.overlay",
            )
        return dict(self._frames[index])

    def level(self, point: Point) -> int:
        """Bounded 0..HEAT_LEVEL_MAX level at ``point`` over the window."""

        if not isinstance(point, Point):
            raise ArgumentError(
                "overlay heat level requires a Point",
                parameter="point",
                source="avui.observability.overlay",
            )
        frames_with_repaint = sum(
            1
            for frame in self._frames
            if frame.get(point, 0) > 0
        )
        if frames_with_repaint == 0:
            return 0
        return min(frames_with_repaint, HEAT_LEVEL_MAX)

    def clear(self) -> None:
        self._frames.clear()
        self._evicted = 0


# --- collectors (frame-local, deterministic, side-effect-free) ---


def collect_layout_boxes(
    nodes: list[OverlayNodeIdentity], frame: OverlayFrame
) -> None:
    """One region per arranged node, labeled with its stable ID."""

    for node in nodes:
        if node.frame.empty:
            continue
        frame.layout_boxes.append(
            OverlayRegion(rect=node.frame, label=node.id, depth=node.depth)
        )
        if len(frame.layout_boxes) >= MAX_NODES_PER_FRAME:
            break


def collect_clip_rectangles(
    clips: list[tuple[OverlayNodeIdentity, Rect]], frame: OverlayFrame
) -> None:
    """The applied content clips of the arranged nodes."""

    for identity, clip in clips:
        if clip.empty:
            continue
        frame.clip_rectangles.append(
            OverlayRegion(rect=clip, label=identity.id, depth=identity.depth)
        )
        if len(frame.clip_rectangles) >= MAX_NODES_PER_FRAME:
            break


def collect_focusability(
    entries: list[OverlayFocusEntry], frame: OverlayFrame
) -> None:
    """Traversal order arrives precomputed from the FocusManager."""

    for entry in entries:
        frame.focus_entries.append(entry)
        if len(frame.focus_entries) >= MAX_NODES_PER_FRAME:
            break


def collect_damaged_regions(
    damage: list[Rect], frame_size: Size, frame: OverlayFrame
) -> None:
    """The frame's damage rectangles, clamped at publication."""

    _require_size(frame_size, "frame_size")
    for rect in damage:
        if rect.empty:
            continue
        frame.damaged_regions.append(rect)
        if len(frame.damaged_regions) >= MAX_NODES_PER_FRAME:
            break


def collect_width_anomalies(canvas: Canvas, frame: OverlayFrame) -> None:
    """The wide-grapheme leads of the committed canvas.

    Healthy wide pairs mark their lead cell; a continuation without a
    width-2 lead to its left is reported as a defensive orphan (the Canvas
    invariants make orphans unreachable through the public API).
    """

    if not isinstance(canvas, Canvas):
        raise ArgumentError(
            "width anomaly collection requires a Canvas",
            parameter="canvas",
            source="avui.observability.overlay",
        )
    for y in range(canvas.size.height):
        for x in range(canvas.size.width):
            cell = canvas.cell(Point(x, y))
            if cell.width == 1 and not cell.continuation:
                continue
            orphan = False
            if cell.continuation:
                orphan = x == 0 or not (
                    canvas.cell(Point(x - 1, y)).width == 2
                    and not canvas.cell(Point(x - 1, y)).continuation
                )
                if not orphan:
                    continue
            frame.width_anomalies.append(
                OverlayWidthAnomaly(
                    at=Point(x, y),
                    width=cell.width,
                    orphan_continuation=orphan,
                )
            )


def collect_z_order(
    stacked: list[OverlayRegion], frame: OverlayFrame
) -> None:
    """Regions in composed painting order; rank = list position."""

    for region in stacked:
        frame.z_order_regions.append(
            OverlayRegion(
                rect=region.rect, label=region.label, depth=len(frame.z_order_regions)
            )
        )
        if len(frame.z_order_regions) >= MAX_NODES_PER_FRAME:
            break


def collect_hit_targets(
    targets: list[tuple[OverlayNodeIdentity, int]], frame: OverlayFrame
) -> None:
    """Deduplicated per node, keeping the first (highest) z-rank."""

    seen: set[str] = set()
    for identity, z_rank in targets:
        if identity.frame.empty or identity.id in seen:
            continue
        seen.add(identity.id)
        frame.hit_targets.append(
            OverlayHitTarget(
                rect=identity.frame,
                node_id=identity.id,
                address=identity.id,
                z_rank=z_rank,
            )
        )
        if len(frame.hit_targets) >= MAX_NODES_PER_FRAME:
            break


# --- canonical projection ---


def _point_to_json(point: Point) -> dict[str, int]:
    return {"x": point.x, "y": point.y}


def _rect_to_json(rect: Rect) -> dict[str, object]:
    return {
        "origin": _point_to_json(rect.origin),
        "size": {"width": rect.size.width, "height": rect.size.height},
    }


def overlay_frame_to_json(frame: OverlayFrame) -> dict[str, object]:
    """Deterministic JSON projection (closed members, sorted by the encoder)."""

    document: dict[str, object] = {
        "seq": frame.seq,
        "size": {"width": frame.size.width, "height": frame.size.height},
        "layoutBoxes": [
            {
                "rect": _rect_to_json(region.rect),
                "label": region.label,
                "depth": region.depth,
            }
            for region in frame.layout_boxes
        ],
        "clipRectangles": [
            {
                "rect": _rect_to_json(region.rect),
                "label": region.label,
                "depth": region.depth,
            }
            for region in frame.clip_rectangles
        ],
        "focusEntries": [
            {
                "rect": _rect_to_json(entry.rect),
                "nodeId": entry.node_id,
                "tabIndex": entry.tab_index,
                "traversalPosition": entry.traversal_position,
                "focused": entry.focused,
            }
            for entry in frame.focus_entries
        ],
        "damagedRegions": [_rect_to_json(rect) for rect in frame.damaged_regions],
        "repaintCounts": [
            {"at": _point_to_json(point), "count": count}
            for point, count in sorted(
                frame.repaint_counts.items(),
                key=lambda item: (item[0].y, item[0].x),
            )
        ],
        "widthAnomalies": [
            {
                "at": _point_to_json(anomaly.at),
                "width": anomaly.width,
                "orphanContinuation": anomaly.orphan_continuation,
            }
            for anomaly in frame.width_anomalies
        ],
        "widthAnomaliesTruncated": frame.width_anomalies_truncated,
        "zOrder": [
            {
                "rect": _rect_to_json(region.rect),
                "label": region.label,
                "rank": region.depth,
            }
            for region in frame.z_order_regions
        ],
        "hitTargets": [
            {
                "rect": _rect_to_json(target.rect),
                "nodeId": target.node_id,
                "address": target.address,
                "zRank": target.z_rank,
            }
            for target in frame.hit_targets
        ],
    }
    return document


def overlay_frame_serialize(frame: OverlayFrame) -> str:
    """Canonical JSON bytes of :func:`overlay_frame_to_json`."""

    import json

    return json.dumps(
        overlay_frame_to_json(frame),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )


def overlay_repaint_window_to_json(
    window: OverlayRepaintWindow,
) -> dict[str, object]:
    """Deterministic JSON of a heat window snapshot."""

    points: set[tuple[int, int]] = set()
    for index in range(len(window)):
        for point in window.frame_counts(index):
            points.add((point.x, point.y))

    bounds: dict[str, int] | None = None
    cells: list[dict[str, int]] = []
    for x, y in sorted(points):
        level = window.level(Point(x, y))
        if level == 0:
            continue
        if bounds is None:
            bounds = {"minX": x, "minY": y, "maxX": x, "maxY": y}
        else:
            bounds["minX"] = min(bounds["minX"], x)
            bounds["minY"] = min(bounds["minY"], y)
            bounds["maxX"] = max(bounds["maxX"], x)
            bounds["maxY"] = max(bounds["maxY"], y)
        cells.append({"x": x, "y": y, "level": level})

    document: dict[str, object] = {
        "capacity": window.capacity,
        "evicted": window.evicted,
        "size": len(window),
        "bounds": bounds,
        "cells": cells,
    }
    return document


__all__ = [
    "DEFAULT_REPAINT_WINDOW_CAPACITY",
    "HEAT_LEVEL_MAX",
    "MAX_ANOMALY_REPORTS_PER_FRAME",
    "MAX_NODES_PER_FRAME",
    "MAX_OVERLAY_LABEL_BYTES",
    "MAX_REPAINT_WINDOW_CAPACITY",
    "OverlayFocusEntry",
    "OverlayFrame",
    "OverlayHitTarget",
    "OverlayKind",
    "OverlayNodeIdentity",
    "OverlayRegion",
    "OverlayRepaintWindow",
    "OverlayWidthAnomaly",
    "collect_clip_rectangles",
    "collect_damaged_regions",
    "collect_focusability",
    "collect_hit_targets",
    "collect_layout_boxes",
    "collect_width_anomalies",
    "collect_z_order",
    "overlay_frame_serialize",
    "overlay_frame_to_json",
    "overlay_repaint_window_to_json",
]
