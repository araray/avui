"""Python ten-stage frame-pipeline parity with the C++ core."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from avui.backend import (
    CapabilityProfile,
    HeadlessBackend,
    HeadlessConfig,
    OutputCapabilities,
)
from avui.core import Point, Rect, Size
from avui.render import (
    Attr,
    Canvas,
    Cell,
    Color,
    Cursor,
    CursorShape,
    FramePipeline,
    OverlayOptions,
    PaintError,
    Paintable,
    Painter,
    PipelineConfig,
    Style,
)
from avui.runtime import VirtualClock


class TextNode(Paintable):
    def __init__(
        self,
        text: str,
        at: Point = Point(),
        style: Style = Style(),
    ) -> None:
        self.text = text
        self.at = at
        self.style = style
        self.arranged = Rect()
        self.cursor: Cursor | None = None
        self.title: str | None = None
        self.log: list[str] = []

    def measure(self, available: Size) -> Size:
        self.log.append("measure")
        return Size(min(len(self.text), available.width), min(1, available.height))

    def arrange(self, final_rect: Rect) -> None:
        self.log.append("arrange")
        self.arranged = final_rect

    def paint(self, painter: Painter) -> None:
        self.log.append("paint")
        painter.write_text(self.at, self.text, self.style)

    def cursor_request(self) -> Cursor | None:
        return self.cursor

    def title_request(self) -> str | None:
        return self.title


class OutOfBoundsNode(Paintable):
    def measure(self, available: Size) -> Size:
        return available

    def arrange(self, final_rect: Rect) -> None:
        del final_rect

    def paint(self, painter: Painter) -> None:
        painter.put(Point(-1, 0), "x", 1)


def fixture(
    size: Size = Size(20, 5),
    config: PipelineConfig | None = None,
) -> tuple[VirtualClock, HeadlessBackend, FramePipeline]:
    clock = VirtualClock()
    backend = HeadlessBackend(HeadlessConfig(size=size))
    backend.initialize()
    return clock, backend, FramePipeline(backend, clock, config)


def test_idle_pipeline_touches_no_backend() -> None:
    clock, backend, pipeline = fixture()
    assert pipeline.render_frame() is None
    clock.advance(1000)
    assert pipeline.render_frame() is None
    assert backend.commits_attempted == 0
    assert pipeline.next_frame_deadline_ms == -1


def test_config_validation_and_strict_paint_fault() -> None:
    with pytest.raises(ValueError):
        PipelineConfig(target_fps=0)
    with pytest.raises(ValueError):
        PipelineConfig(target_fps=121)
    PipelineConfig(target_fps=120)

    _clock, backend, pipeline = fixture(config=PipelineConfig(strict_paint=True))
    pipeline.mount("bad", OutOfBoundsNode())
    with pytest.raises(PaintError):
        pipeline.render_frame()
    assert backend.commits_attempted == 0


def test_invalidation_runs_measure_arrange_paint_and_one_commit() -> None:
    _clock, backend, pipeline = fixture()
    node = TextNode("hello")
    pipeline.mount("main/label", node)
    metrics = pipeline.render_frame()
    assert metrics is not None and metrics.commit_succeeded
    assert node.log == ["measure", "arrange", "paint"]
    assert node.arranged == Rect.from_xywh(0, 0, 20, 5)
    assert backend.committed_canvas.cell(Point()).grapheme == "h"
    assert backend.commits_attempted == backend.commits_succeeded == 1
    assert pipeline.frames_committed == 1
    assert pipeline.render_frame() is None


def test_damage_accumulates_and_fps_deadline_is_exact() -> None:
    clock, backend, pipeline = fixture()
    node = TextNode("f0")
    pipeline.mount("node", node)
    assert pipeline.render_frame() is not None

    node.text = "f1"
    pipeline.invalidate(Rect.from_xywh(2, 1, 10, 1))
    pipeline.invalidate(Rect.from_xywh(2, 3, 10, 1))
    assert len(pipeline.pending_damage.rects) == 2
    snapshot = pipeline.pending_damage
    snapshot.promote_full()
    assert not pipeline.pending_damage.full
    pipeline.invalidate(Rect.from_xywh(2, 2, 10, 1))
    assert pipeline.pending_damage.rects == (Rect.from_xywh(2, 1, 10, 3),)
    assert pipeline.next_frame_deadline_ms == 33
    clock.advance(10)
    assert pipeline.render_frame() is None
    clock.advance(23)
    assert pipeline.render_frame() is not None
    assert backend.commits_succeeded == 2


def test_recoverable_commit_retries_against_last_successful_frame() -> None:
    clock, backend, pipeline = fixture()
    node = TextNode("one")
    pipeline.mount("node", node)
    assert pipeline.render_frame() is not None

    clock.advance(50)
    backend.fail_next_commits(1)
    node.text = "tw"
    pipeline.invalidate(Rect.from_xywh(0, 0, 3, 1))
    failed = pipeline.render_frame()
    assert failed is not None and not failed.commit_succeeded
    assert backend.committed_canvas.cell(Point()).grapheme == "o"
    assert pipeline.frames_committed == 1
    assert pipeline.damage_pending

    retried = pipeline.render_frame()
    assert retried is not None and retried.commit_succeeded
    assert backend.committed_canvas.cell(Point()).grapheme == "t"
    assert backend.committed_canvas.cell(Point(1, 0)).grapheme == "w"
    assert backend.committed_canvas.cell(Point(2, 0)) == Cell.blank()
    assert pipeline.frames_committed == 2


def test_metrics_sequence_observer_and_diff_equivalence() -> None:
    _clock, backend, pipeline = fixture()
    sequence = iter((101, 109))
    observed = []
    pipeline.set_sequence_source(lambda: next(sequence))
    pipeline.set_frame_observer(observed.append)
    pipeline.mount("node", TextNode("metrics", Point(3, 2)))

    metrics = pipeline.render_frame()
    assert metrics is not None
    assert metrics.seq == 101
    assert metrics.epoch == 0
    assert metrics.damage_rects == 1
    assert metrics.damaged_area == 100
    assert metrics.cells_written > 0
    assert metrics.diff_runs == metrics.diff_moves == 1
    assert metrics.stages.paint_ms == 0
    assert pipeline.last_metrics == metrics
    assert len(observed) == 1 and observed[0].seq == 101

    direct = Canvas(Size(20, 5))
    Painter(direct, direct.bounds).write_text(Point(3, 2), "metrics")
    assert backend.committed_canvas == direct


def test_basic_pipeline_stream_is_byte_identical_to_cpp_golden() -> None:
    clock, _backend, pipeline = fixture()
    frames: list[str] = []
    pipeline.set_frame_observer(lambda frame: frames.append(frame.serialize()))
    label = TextNode("hello", style=Style(fg=Color.named(2)))
    label.cursor = Cursor(Point(5, 0), CursorShape.BLOCK)
    label.title = "golden-demo"
    pipeline.mount("main/label", label)
    assert pipeline.render_frame() is not None

    clock.advance(50)
    label.text = "world"
    pipeline.invalidate(Rect.from_xywh(0, 0, 5, 1))
    assert pipeline.render_frame() is not None

    repository = Path(__file__).resolve().parents[2]
    golden = repository / "cpp/tests/golden/data/basic_mount_and_edit.jsonl"
    assert "\n".join(frames) + "\n" == golden.read_text(encoding="utf-8")


def test_resize_bumps_epoch_and_resets_diff_base() -> None:
    clock, backend, pipeline = fixture()
    pipeline.mount("node", TextNode("resize"))
    assert pipeline.render_frame() is not None
    clock.advance(50)
    backend.resize(Size(8, 2))
    assert pipeline.work_pending
    metrics = pipeline.render_frame()
    assert metrics is not None and metrics.commit_succeeded
    assert metrics.epoch == pipeline.epoch == 1
    assert metrics.damaged_area == 16
    assert pipeline.viewport == Size(8, 2)
    assert backend.committed_canvas.cell(Point(5, 0)).grapheme == "e"


def test_structural_changes_apply_only_at_frame_boundary() -> None:
    clock, backend, pipeline = fixture()
    old = TextNode("old")
    pipeline.mount_ref("same", old)
    assert pipeline.overlay_count == 0
    assert pipeline.render_frame() is not None

    clock.advance(50)
    assert pipeline.unmount("same")
    pipeline.mount_ref("same", TextNode("new"))
    assert backend.committed_canvas.cell(Point()).grapheme == "o"
    assert pipeline.render_frame() is not None
    assert backend.committed_canvas.cell(Point()).grapheme == "n"
    assert not pipeline.unmount("missing")

    cancelled = TextNode("never")
    pipeline.mount("cancelled", cancelled)
    assert pipeline.unmount("cancelled")
    assert not pipeline.work_pending


def test_overlay_stack_transparency_modal_dimming_and_wide_integrity() -> None:
    _clock, backend, pipeline = fixture()
    pipeline.mount("base", TextNode("abcdef"))
    pipeline.mount_overlay(
        "low",
        TextNode("12", Point(1, 0), Style(attrs=Attr.UNDERLINE)),
    )
    pipeline.mount_overlay(
        "modal",
        TextNode("M ", Point(2, 0)),
        OverlayOptions(modal=True),
    )
    assert pipeline.render_frame() is not None
    canvas = backend.committed_canvas
    assert pipeline.overlay_count == 2
    assert canvas.cell(Point()).style.attrs & Attr.DIM
    assert canvas.cell(Point(1, 0)).style.attrs == Attr.UNDERLINE | Attr.DIM
    assert canvas.cell(Point(2, 0)).grapheme == "M"
    assert not canvas.cell(Point(2, 0)).style.attrs & Attr.DIM
    assert canvas.cell(Point(3, 0)).grapheme == " "
    assert not canvas.cell(Point(3, 0)).style.attrs & Attr.DIM
    assert canvas.cell(Point(4, 0)).grapheme == "e"
    assert canvas.cell(Point(4, 0)).style.attrs & Attr.DIM

    clock, backend, pipeline = fixture()
    pipeline.mount("base", TextNode("abcd"))
    pipeline.mount_overlay("wide", TextNode("你", Point(1, 0)))
    assert pipeline.render_frame() is not None
    assert backend.committed_canvas.cell(Point(1, 0)).width == 2
    clock.advance(50)
    pipeline.mount_overlay("narrow", TextNode("X", Point(2, 0)))
    assert pipeline.render_frame() is not None
    assert backend.committed_canvas.cell(Point(1, 0)) == Cell.blank()
    assert backend.committed_canvas.cell(Point(2, 0)).grapheme == "X"


def test_overlay_close_damages_only_last_painted_footprint() -> None:
    clock, backend, pipeline = fixture()
    pipeline.mount("base", TextNode("under", Point(5, 2)))
    pipeline.mount_overlay("tip", TextNode("tip", Point(5, 2)))
    assert pipeline.render_frame() is not None
    clock.advance(50)
    assert pipeline.unmount("tip")
    closed = pipeline.render_frame()
    assert closed is not None
    assert closed.damage_rects == 1 and closed.damaged_area == 3
    assert backend.committed_canvas.cell(Point(5, 2)).grapheme == "u"

    clock.advance(50)
    pipeline.mount_overlay("empty", TextNode(""))
    assert pipeline.render_frame() is not None
    clock.advance(50)
    assert pipeline.unmount("empty")
    empty = pipeline.render_frame()
    assert empty is not None
    assert empty.damage_rects == empty.damaged_area == 0


def test_cursor_and_title_respect_capabilities_and_higher_overlays() -> None:
    clock, backend, pipeline = fixture()
    base = TextNode("base")
    base.cursor = Cursor(Point(1, 0), CursorShape.BAR)
    base.title = "base-title"
    pipeline.mount("base", base)
    pipeline.mount_overlay("blocker", TextNode("XX", Point(1, 0)))
    assert pipeline.render_frame() is not None
    assert backend.recorded_frames[-1].cursor is None

    clock.advance(50)
    assert pipeline.unmount("blocker")
    assert pipeline.render_frame() is not None
    assert backend.recorded_frames[-1].cursor == base.cursor
    assert backend.current_title == "base-title"

    clock.advance(50)
    top = TextNode("top", Point(6, 1))
    top.cursor = Cursor(Point(7, 1), CursorShape.UNDERLINE)
    top.title = "overlay-title"
    pipeline.mount_overlay("top", top)
    assert pipeline.render_frame() is not None
    assert backend.recorded_frames[-1].cursor == top.cursor
    assert backend.current_title == "overlay-title"

    no_cursor_profile = replace(
        CapabilityProfile(),
        output=OutputCapabilities(cursor_control=False),
    )
    no_cursor_backend = HeadlessBackend(profile=no_cursor_profile)
    no_cursor_backend.initialize()
    no_cursor_pipeline = FramePipeline(no_cursor_backend, VirtualClock())
    node = TextNode("x")
    node.cursor = Cursor(Point())
    no_cursor_pipeline.mount("node", node)
    assert no_cursor_pipeline.render_frame() is not None
    assert no_cursor_backend.recorded_frames[-1].cursor is None


def test_too_small_fallback_suspends_normal_paint_and_recovers() -> None:
    clock, backend, pipeline = fixture(config=PipelineConfig(min_size=Size(20, 5)))
    node = TextNode("hello")
    pipeline.mount("node", node)
    first = pipeline.render_frame()
    assert first is not None and not first.too_small
    assert node.log.count("paint") == 1

    clock.advance(100)
    backend.resize(Size(19, 4))
    small = pipeline.render_frame()
    assert small is not None and small.too_small and small.commit_succeeded
    assert node.log.count("paint") == 1
    assert "terminal too small" in backend.plain_text()

    clock.advance(100)
    backend.resize(Size(20, 5))
    recovered = pipeline.render_frame()
    assert recovered is not None and not recovered.too_small
    assert node.log.count("paint") == 2
    assert "hello" in backend.plain_text()
    assert "terminal too small" not in backend.plain_text()


def test_clip_and_count_surfaces_painter_drops_in_metrics() -> None:
    _clock, _backend, pipeline = fixture()
    pipeline.mount("bad", OutOfBoundsNode())
    metrics = pipeline.render_frame()
    assert metrics is not None and metrics.commit_succeeded
    assert metrics.painter_dropped == 1
