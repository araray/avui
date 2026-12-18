"""Visual debug overlays (AVUI-OBS-005; Table 14.20 debug-overlay row).

Unit tests for the frame-local overlay signal model and the capability-aware
render decorator, plus the headless golden corpus shared byte-for-byte with
cpp/tests/observability/test_overlay.cpp: combined and individual overlays,
narrow/zero geometry, modal roots, wide graphemes, and the mono/ASCII
capability profiles (cross-runtime parity per AVUI-TEST-035).
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from avui.backend import (
    CapabilityProfile,
    ColorLevel,
    HeadlessBackend,
    HeadlessConfig,
)
from avui.core import Point, Rect, Size
from avui.observability.overlay import (
    DEFAULT_REPAINT_WINDOW_CAPACITY,
    HEAT_LEVEL_MAX,
    MAX_NODES_PER_FRAME,
    MAX_OVERLAY_LABEL_BYTES,
    MAX_REPAINT_WINDOW_CAPACITY,
    OverlayFocusEntry,
    OverlayFrame,
    OverlayKind,
    OverlayNodeIdentity,
    OverlayRegion,
    OverlayRepaintWindow,
    collect_clip_rectangles,
    collect_damaged_regions,
    collect_focusability,
    collect_hit_targets,
    collect_layout_boxes,
    collect_width_anomalies,
    collect_z_order,
    overlay_frame_serialize,
    overlay_frame_to_json,
)
from avui.observability.overlay_render import (
    OverlayConfig,
    OverlayPresentation,
    apply_overlays,
    overlay_presentation_for,
)
from avui.render import (
    Canvas,
    Cell,
    DisplayList,
    FramePipeline,
    OverlayOptions,
    Paintable,
    Painter,
    display_list_from_canvas,
)
from avui.runtime import VirtualClock

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = ROOT / "tests/golden/display-lists/debug_overlays.jsonl"


def _color_caps() -> CapabilityProfile:
    profile = CapabilityProfile()
    return replace(
        profile,
        color=replace(profile.color, level=ColorLevel.TRUECOLOR),
        unicode=replace(profile.unicode, utf8=True),
    )


def _mono_caps() -> CapabilityProfile:
    profile = CapabilityProfile()
    return replace(
        profile,
        color=replace(profile.color, level=ColorLevel.MONO),
        unicode=replace(profile.unicode, utf8=True),
    )


def _ascii_caps() -> CapabilityProfile:
    return replace(CapabilityProfile(), unicode=replace(
        CapabilityProfile().unicode, utf8=False))


def _all_kinds() -> OverlayConfig:
    return OverlayConfig(
        layout_boxes=True,
        clip_rectangles=True,
        focusability=True,
        damaged_regions=True,
        repaint_heatmap=True,
        cell_width_anomalies=True,
        z_order=True,
        hit_test_targets=True,
    )


class ContentNode(Paintable):
    """Fixed-string paintable: the ordinary content the overlays decorate."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.arranged = Rect()

    def measure(self, available: Size) -> Size:
        return Size(min(len(self.text), available.width), 1)

    def arrange(self, final_rect: Rect) -> None:
        self.arranged = final_rect

    def paint(self, painter: Painter) -> None:
        painter.write_text(
            Point(self.arranged.origin.x, self.arranged.origin.y), self.text
        )


def _copy_canvas(canvas: Canvas) -> Canvas:
    copied = Canvas(canvas.size)
    for y in range(canvas.size.height):
        for x in range(canvas.size.width):
            point = Point(x, y)
            copied.set_cell(point, canvas.cell(point))
    return copied


def _decorated(
    backend: HeadlessBackend,
    pipeline: FramePipeline,
    frame: OverlayFrame,
    config: OverlayConfig,
    profile: CapabilityProfile,
    heat: OverlayRepaintWindow | None = None,
) -> DisplayList:
    """Commit the ordinary frame, decorate it, and return the artifact."""

    metrics = pipeline.render_frame()
    assert metrics is not None and metrics.commit_succeeded
    decorated = _copy_canvas(backend.committed_canvas)
    apply_overlays(decorated, frame, config, profile, heat)
    return replace(
        display_list_from_canvas(decorated), seq=metrics.seq, epoch=metrics.epoch
    )


def test_overlay_kind_closed_spelling_round_trip() -> None:
    spellings = (
        "layout-boxes",
        "clip-rectangles",
        "focusability",
        "damaged-regions",
        "repaint-heatmap",
        "cell-width-anomalies",
        "z-order",
        "hit-test-targets",
    )
    for spelling in spellings:
        assert OverlayKind(spelling).value == spelling
    assert len(OverlayKind) == 8


def test_disabled_config_writes_zero_cells() -> None:
    canvas = Canvas(Size(10, 3))
    frame = OverlayFrame()
    frame.clamp_and_bound(Size(10, 3))
    disabled = OverlayConfig()
    assert not disabled.any_enabled()
    assert apply_overlays(canvas, frame, disabled, _color_caps()) == 0
    assert canvas == Canvas(Size(10, 3))


def test_clamped_to_frame_and_bounded() -> None:
    frame = OverlayFrame()
    collect_layout_boxes(
        [OverlayNodeIdentity("panel", Rect.from_xywh(-2, -1, 20, 10), 0)],
        frame,
    )
    frame.clamp_and_bound(Size(8, 4))
    assert len(frame.layout_boxes) == 1
    assert frame.layout_boxes[0].rect == Rect.from_xywh(0, 0, 8, 4)

    long_named = [OverlayNodeIdentity("x" * 200, Rect.from_xywh(0, 0, 2, 1), 0)]
    bounded = OverlayFrame()
    collect_layout_boxes(long_named, bounded)
    bounded.clamp_and_bound(Size(8, 4))
    assert len(bounded.layout_boxes[0].label.encode("utf-8")) <= (
        MAX_OVERLAY_LABEL_BYTES
    )


# Covers AVUI-REN-016: width anomalies are collected as bounded
# per-frame records that mark leads, not continuation pairs.
def test_width_anomaly_detection_marks_leads_not_pairs() -> None:
    canvas = Canvas(Size(6, 1))
    canvas.set_cell(Point(0, 0), Cell.wide_lead("世"))
    canvas.set_cell(Point(4, 0), Cell.blank())
    frame = OverlayFrame()
    collect_width_anomalies(canvas, frame)
    frame.clamp_and_bound(Size(6, 1))
    assert len(frame.width_anomalies) == 1
    assert frame.width_anomalies[0].at == Point(0, 0)
    assert frame.width_anomalies[0].width == 2
    assert not frame.width_anomalies[0].orphan_continuation

    ascii_only = Canvas(Size(4, 1))
    ascii_only.set_cell(Point(0, 0), Cell.blank())
    clean = OverlayFrame()
    collect_width_anomalies(ascii_only, clean)
    assert clean.width_anomalies == []


def test_repaint_window_levels_saturate_and_evict() -> None:
    window = OverlayRepaintWindow(3)
    cell = Point(2, 1)
    window.record({cell: 1})
    window.record({cell: 1})
    assert window.level(cell) == 2
    window.record({cell: 1})
    assert window.level(cell) == HEAT_LEVEL_MAX
    window.record({cell: 1})
    assert window.level(cell) == HEAT_LEVEL_MAX
    assert window.evicted == 1
    assert len(window) == 3
    assert window.level(Point(0, 0)) == 0


def test_repaint_window_rejects_out_of_domain_capacity() -> None:
    for bad_capacity in (0, -1, MAX_REPAINT_WINDOW_CAPACITY + 1):
        try:
            OverlayRepaintWindow(bad_capacity)
        except Exception as error:  # noqa: BLE001 - structured boundary
            assert type(error).__name__ == "ArgumentError"
        else:  # pragma: no cover - failure path
            raise AssertionError(f"capacity {bad_capacity} accepted")


def test_hit_targets_keep_highest_rank_per_node() -> None:
    targets = [
        (
            OverlayNodeIdentity("base", Rect.from_xywh(0, 0, 4, 2), 0),
            0,
        ),
        (
            OverlayNodeIdentity("panel", Rect.from_xywh(1, 1, 2, 1), 1),
            1,
        ),
        (
            OverlayNodeIdentity("base", Rect.from_xywh(0, 0, 4, 2), 0),
            2,
        ),
    ]
    frame = OverlayFrame()
    collect_hit_targets(targets, frame)
    assert len(frame.hit_targets) == 2
    assert frame.hit_targets[0].node_id == "base"
    assert frame.hit_targets[0].z_rank == 0
    assert frame.hit_targets[1].node_id == "panel"


def test_json_projection_is_closed_and_deterministic() -> None:
    frame = OverlayFrame()
    frame.seq = 7
    collect_layout_boxes(
        [OverlayNodeIdentity("panel", Rect.from_xywh(1, 1, 3, 2), 0)], frame
    )
    frame.clamp_and_bound(Size(10, 5))
    document = overlay_frame_to_json(frame)
    assert set(document) == {
        "seq",
        "size",
        "layoutBoxes",
        "clipRectangles",
        "focusEntries",
        "damagedRegions",
        "repaintCounts",
        "widthAnomalies",
        "widthAnomaliesTruncated",
        "zOrder",
        "hitTargets",
    }
    assert overlay_frame_serialize(frame) == overlay_frame_serialize(frame)


def test_node_collections_are_bounded() -> None:
    frame = OverlayFrame()
    collect_layout_boxes(
        [
            OverlayNodeIdentity(f"n{index}", Rect.from_xywh(0, 0, 1, 1), 0)
            for index in range(MAX_NODES_PER_FRAME + 10)
        ],
        frame,
    )
    assert len(frame.layout_boxes) == MAX_NODES_PER_FRAME


def test_zero_geometry_and_out_of_frame_regions_are_safe() -> None:
    canvas = Canvas(Size(4, 2))
    frame = OverlayFrame()
    collect_layout_boxes(
        [OverlayNodeIdentity("zero", Rect.from_xywh(1, 1, 0, 0), 0)], frame
    )
    collect_damaged_regions(
        [Rect.from_xywh(9, 9, 4, 4)], Size(4, 2), frame
    )
    frame.clamp_and_bound(Size(4, 2))
    assert apply_overlays(canvas, frame, _all_kinds(), _mono_caps()) >= 0


def test_presentation_follows_capability_profile() -> None:
    assert (
        overlay_presentation_for(_color_caps(), OverlayPresentation.COLOR)
        is OverlayPresentation.COLOR
    )
    assert (
        overlay_presentation_for(_mono_caps(), OverlayPresentation.COLOR)
        is OverlayPresentation.MONO
    )
    assert (
        overlay_presentation_for(_ascii_caps(), OverlayPresentation.COLOR)
        is OverlayPresentation.ASCII
    )
    assert (
        overlay_presentation_for(_color_caps(), OverlayPresentation.MONO)
        is OverlayPresentation.MONO
    )


def test_reduced_motion_steady_rendering() -> None:
    with_motion = Canvas(Size(6, 2))
    reduced = Canvas(Size(6, 2))
    frame = OverlayFrame()
    collect_focusability(
        [
            OverlayFocusEntry(
                rect=Rect.from_xywh(1, 0, 2, 1),
                node_id="btn",
                focused=True,
            )
        ],
        frame,
    )
    frame.clamp_and_bound(Size(6, 2))

    config = _all_kinds()
    config.reduced_motion = False
    base_written = apply_overlays(with_motion, frame, config, _color_caps())
    config.reduced_motion = True
    reduced_written = apply_overlays(reduced, frame, config, _color_caps())
    assert base_written == reduced_written
    assert with_motion.cell(Point(1, 0)).grapheme == reduced.cell(
        Point(1, 0)
    ).grapheme
    assert with_motion.cell(Point(1, 0)).style == reduced.cell(
        Point(1, 0)
    ).style


def test_default_repaint_window_capacity_matches_cpp() -> None:
    assert DEFAULT_REPAINT_WINDOW_CAPACITY == 8


def test_headless_golden_corpus_matches_cpp_byte_for_byte() -> None:
    stream: list[str] = []

    # 1. Combined overlays over a simple content frame.
    clock_pipeline: list[tuple[HeadlessBackend, FramePipeline]] = []
    backend = HeadlessBackend(
        HeadlessConfig(size=Size(12, 4)), profile=_color_caps()
    )
    backend.initialize()
    pipeline = FramePipeline(backend, VirtualClock())
    pipeline.mount("main", ContentNode("hello"))
    pipeline.invalidate_all()
    clock_pipeline.append((backend, pipeline))

    frame = OverlayFrame()
    collect_layout_boxes(
        [
            OverlayNodeIdentity("main", Rect.from_xywh(0, 0, 5, 1), 0),
            OverlayNodeIdentity("panel", Rect.from_xywh(2, 2, 6, 2), 1),
        ],
        frame,
    )
    collect_clip_rectangles(
        [
            (
                OverlayNodeIdentity("panel", Rect.from_xywh(2, 2, 6, 2), 1),
                Rect.from_xywh(2, 2, 5, 2),
            )
        ],
        frame,
    )
    collect_focusability(
        [
            OverlayFocusEntry(
                rect=Rect.from_xywh(0, 0, 5, 1), node_id="main"
            ),
            OverlayFocusEntry(
                rect=Rect.from_xywh(2, 2, 6, 2),
                node_id="panel",
                traversal_position=1,
                focused=True,
            ),
        ],
        frame,
    )
    collect_damaged_regions(
        [Rect.from_xywh(0, 0, 12, 4)], Size(12, 4), frame
    )
    collect_z_order(
        [
            OverlayRegion(rect=Rect.from_xywh(0, 0, 12, 4), label="base"),
            OverlayRegion(rect=Rect.from_xywh(2, 2, 6, 2), label="panel"),
        ],
        frame,
    )
    collect_hit_targets(
        [
            (
                OverlayNodeIdentity("panel", Rect.from_xywh(2, 2, 6, 2), 1),
                1,
            )
        ],
        frame,
    )
    frame.clamp_and_bound(Size(12, 4))
    stream.append(
        _decorated(
            backend, pipeline, frame, _all_kinds(), _color_caps()
        ).serialize()
    )

    # 2. Heatmap levels through a bounded window.
    backend = HeadlessBackend(
        HeadlessConfig(size=Size(10, 3)), profile=_color_caps()
    )
    backend.initialize()
    pipeline = FramePipeline(backend, VirtualClock())
    pipeline.mount("main", ContentNode("hot"))
    pipeline.invalidate_all()
    window = OverlayRepaintWindow(3)
    window.record({Point(1, 0): 1})
    window.record({Point(1, 0): 1, Point(4, 1): 1})
    frame = OverlayFrame()
    collect_damaged_regions(
        [Rect.from_xywh(0, 0, 10, 3)], Size(10, 3), frame
    )
    frame.clamp_and_bound(Size(10, 3))
    config = OverlayConfig(repaint_heatmap=True)
    stream.append(
        _decorated(
            backend, pipeline, frame, config, _color_caps(), heat=window
        ).serialize()
    )

    # 3. Wide graphemes + cell-width anomalies (mono profile).
    backend = HeadlessBackend(
        HeadlessConfig(size=Size(8, 2)), profile=_mono_caps()
    )
    backend.initialize()
    pipeline = FramePipeline(backend, VirtualClock())
    pipeline.mount("main", ContentNode("world"))
    pipeline.invalidate_all()
    assert pipeline.render_frame() is not None
    decorated = _copy_canvas(backend.committed_canvas)
    decorated.set_cell(Point(4, 1), Cell.wide_lead("世"))
    frame = OverlayFrame()
    collect_width_anomalies(decorated, frame)
    frame.clamp_and_bound(Size(8, 2))
    config = OverlayConfig(
        cell_width_anomalies=True, presentation=OverlayPresentation.MONO
    )
    apply_overlays(decorated, frame, config, _mono_caps())
    metrics = pipeline.last_metrics
    assert metrics is not None
    stream.append(
        replace(display_list_from_canvas(decorated), seq=metrics.seq).serialize()
    )

    # 4. ASCII degradation (non-UTF-8 profile).
    backend = HeadlessBackend(
        HeadlessConfig(size=Size(10, 3)), profile=_ascii_caps()
    )
    backend.initialize()
    pipeline = FramePipeline(backend, VirtualClock())
    pipeline.mount("main", ContentNode("ascii"))
    pipeline.invalidate_all()
    frame = OverlayFrame()
    collect_layout_boxes(
        [OverlayNodeIdentity("main", Rect.from_xywh(0, 0, 5, 1), 0)], frame
    )
    frame.clamp_and_bound(Size(10, 3))
    config = OverlayConfig(
        layout_boxes=True, cell_width_anomalies=True
    )
    stream.append(
        _decorated(backend, pipeline, frame, config, _ascii_caps()).serialize()
    )

    # 5. Narrow (1x1) and out-of-frame geometry.
    backend = HeadlessBackend(
        HeadlessConfig(size=Size(1, 1)), profile=_color_caps()
    )
    backend.initialize()
    pipeline = FramePipeline(backend, VirtualClock())
    pipeline.mount("main", ContentNode("x"))
    pipeline.invalidate_all()
    frame = OverlayFrame()
    collect_layout_boxes(
        [
            OverlayNodeIdentity("main", Rect.from_xywh(0, 0, 1, 1), 0),
            OverlayNodeIdentity("out", Rect.from_xywh(3, 3, 2, 2), 1),
        ],
        frame,
    )
    frame.clamp_and_bound(Size(1, 1))
    stream.append(
        _decorated(
            backend, pipeline, frame, _all_kinds(), _color_caps()
        ).serialize()
    )

    # 6. Modal root: dimmed compose with z-order decoration.
    backend = HeadlessBackend(
        HeadlessConfig(size=Size(10, 3)), profile=_color_caps()
    )
    backend.initialize()
    pipeline = FramePipeline(backend, VirtualClock())
    pipeline.mount("base", ContentNode("under"))
    pipeline.mount_overlay(
        "dialog", ContentNode("MODAL"), OverlayOptions(modal=True)
    )
    pipeline.invalidate_all()
    frame = OverlayFrame()
    collect_z_order(
        [
            OverlayRegion(rect=Rect.from_xywh(0, 0, 10, 3), label="base"),
            OverlayRegion(rect=Rect.from_xywh(4, 1, 5, 1), label="dialog"),
        ],
        frame,
    )
    collect_hit_targets(
        [
            (
                OverlayNodeIdentity("dialog", Rect.from_xywh(4, 1, 5, 1), 1),
                1,
            )
        ],
        frame,
    )
    frame.clamp_and_bound(Size(10, 3))
    config = OverlayConfig(z_order=True, hit_test_targets=True)
    stream.append(
        _decorated(
            backend, pipeline, frame, config, _color_caps()
        ).serialize()
    )

    expected = GOLDEN.read_text(encoding="utf-8")
    assert "\n".join(stream) + "\n" == expected
