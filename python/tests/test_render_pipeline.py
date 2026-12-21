"""Python ten-stage frame-pipeline parity with the C++ core.

Cause-typed invalidation and bounded epoch-stamped layout passes
(AVUI-LAY-018); bounded per-stage duration metrics (AVUI-PERF-005)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from avui.backend import (
    CapabilityProfile,
    HeadlessBackend,
    HeadlessConfig,
    OutputCapabilities,
)
from avui.core import Point, Rect, Size, Visibility
from avui.layout import (
    Axis,
    LayoutContext,
    LayoutEngine,
    LayoutEngineConfig,
    LayoutNode,
    Length,
    OverflowPolicy,
    StackLayout,
)
from avui.render import (
    Attr,
    Canvas,
    Cell,
    Color,
    Cursor,
    CursorShape,
    DisplayList,
    DisplayListError,
    FramePipeline,
    Hyperlink,
    OverlayOptions,
    PaintError,
    Paintable,
    Painter,
    PipelineConfig,
    RunOp,
    Style,
    display_list_from_canvas,
    style_from_json,
    style_to_json,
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


class LayoutText(LayoutNode):
    def __init__(self, identifier: str, text: str) -> None:
        self._identifier = identifier
        self.text = text
        self._measured = Size()
        self._arranged = Rect()

    @property
    def identifier(self) -> str:
        return self._identifier

    @property
    def visibility(self) -> Visibility:
        return Visibility.VISIBLE

    def measure(self, context: LayoutContext, available: Size) -> Size:
        del context
        self._measured = Size(
            min(len(self.text), available.width), min(1, available.height)
        )
        return self._measured

    def arrange(self, context: LayoutContext, frame: Rect) -> None:
        del context
        self._arranged = frame

    @property
    def measured_size(self) -> Size:
        return self._measured

    @property
    def arranged_rect(self) -> Rect:
        return self._arranged

    @property
    def children(self) -> Sequence[LayoutNode]:
        return ()


class LayoutStackNode(LayoutNode):
    def __init__(
        self,
        identifier: str,
        children: Sequence[LayoutText],
        policy: StackLayout | None = None,
    ) -> None:
        self._identifier = identifier
        self._children = tuple(children)
        self._policy = policy or StackLayout()
        self._measured = Size()
        self._arranged = Rect()

    @property
    def identifier(self) -> str:
        return self._identifier

    @property
    def visibility(self) -> Visibility:
        return Visibility.VISIBLE

    def measure(self, context: LayoutContext, available: Size) -> Size:
        self._measured = self._policy.measure(context, self, available)
        return self._measured

    def arrange(self, context: LayoutContext, frame: Rect) -> None:
        self._arranged = frame
        self._policy.arrange(context, self, frame)

    @property
    def measured_size(self) -> Size:
        return self._measured

    @property
    def arranged_rect(self) -> Rect:
        return self._arranged

    @property
    def children(self) -> Sequence[LayoutNode]:
        return self._children


class LayoutTreePaintable(Paintable):
    def __init__(self, root: LayoutStackNode, leaves: Sequence[LayoutText]) -> None:
        self.root = root
        self.leaves = tuple(leaves)
        self.legacy_measure_calls = 0
        self.legacy_arrange_calls = 0

    def measure(self, available: Size) -> Size:
        self.legacy_measure_calls += 1
        return available

    def arrange(self, final_rect: Rect) -> None:
        del final_rect
        self.legacy_arrange_calls += 1

    def paint(self, painter: Painter) -> None:
        for leaf in self.leaves:
            painter.write_text(leaf.arranged_rect.origin, leaf.text)

    def layout_node(self) -> LayoutNode:
        return self.root


class FeedbackLayoutText(LayoutText):
    def __init__(self) -> None:
        super().__init__("feedback", "x")
        self.oscillate = False

    def measure(self, context: LayoutContext, available: Size) -> Size:
        if not self.oscillate:
            self._measured = Size(7, 1)
        else:
            width = self.arranged_rect.size.width
            self._measured = Size(
                available.width - 1 if width == available.width else available.width,
                1,
            )
        return self._measured


class MarqueeLayoutText(LayoutText):
    def measure(self, context: LayoutContext, available: Size) -> Size:
        del context
        self._measured = Size(available.width + 5, 1)
        return self._measured

    def overflow_policy(self, axis: Axis) -> OverflowPolicy:
        return (
            OverflowPolicy.MARQUEE
            if axis is Axis.HORIZONTAL
            else OverflowPolicy.CLIP
        )


def fixture(
    size: Size = Size(20, 5),
    config: PipelineConfig | None = None,
) -> tuple[VirtualClock, HeadlessBackend, FramePipeline]:
    clock = VirtualClock()
    backend = HeadlessBackend(HeadlessConfig(size=size))
    backend.initialize()
    return clock, backend, FramePipeline(backend, clock, config)


# Covers AVUI-RUN-013: the frame pipeline is the only call path that
# reaches backend output — an idle frame and a strict paint fault both
# leave commits_attempted at zero, so painting cannot touch the backend
# outside the bounded paint phase.
def test_idle_pipeline_touches_no_backend() -> None:
    clock, backend, pipeline = fixture()
    assert pipeline.render_frame() is None
    clock.advance(1000)
    assert pipeline.render_frame() is None
    assert backend.commits_attempted == 0
    assert pipeline.next_frame_deadline_ms == -1


# Covers AVUI-STA-005: strict paint faults are diagnosed, zero commits.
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


def test_layout_engine_wiring_replaces_legacy_root_path() -> None:
    _clock, backend, pipeline = fixture(size=Size(20, 6))
    top = LayoutText("top", "hello")
    bottom = LayoutText("bottom", "world")
    root = LayoutStackNode("root", (top, bottom))
    paintable = LayoutTreePaintable(root, (top, bottom))
    engine = LayoutEngine(LayoutEngineConfig(min_size=None))

    with pytest.raises(ValueError):
        pipeline.set_layout_root(root, None)
    pipeline.set_layout_root(root, engine)
    pipeline.mount("root", paintable)
    extra = TextNode("extra", Point(10, 0))
    pipeline.mount("extra", extra)

    metrics = pipeline.render_frame()
    assert metrics is not None and metrics.commit_succeeded
    assert metrics.layout_passes == 2
    assert not metrics.layout_oscillated
    assert paintable.legacy_measure_calls == paintable.legacy_arrange_calls == 0
    assert extra.log == ["measure", "arrange", "paint"]
    assert top.arranged_rect == Rect.from_xywh(0, 0, 20, 1)
    assert bottom.arranged_rect == Rect.from_xywh(0, 1, 20, 1)
    assert [record.node_id for record in pipeline.layout_recorder.records] == [
        "root",
        "top",
        "bottom",
    ]
    assert backend.committed_canvas.cell(Point(0, 0)).grapheme == "h"
    assert backend.committed_canvas.cell(Point(0, 1)).grapheme == "w"

    assert pipeline.unmount("root")
    assert pipeline.layout_recorder.records == ()


def test_reduced_motion_flows_into_pipeline_layout_context() -> None:
    clock, _backend, pipeline = fixture(size=Size(20, 5))
    marquee = MarqueeLayoutText("marquee", "moving")
    root = LayoutStackNode("root", (marquee,))
    pipeline.set_layout_root(root, LayoutEngine(LayoutEngineConfig(min_size=None)))
    pipeline.mount("root", LayoutTreePaintable(root, (marquee,)))

    assert pipeline.render_frame() is not None
    moving = next(
        record
        for record in pipeline.layout_recorder.records
        if record.node_id == "marquee"
    )
    assert not moving.overflow.marquee_static

    pipeline.set_reduced_motion(True)
    assert pipeline.reduced_motion and pipeline.damage_pending
    clock.advance(34)
    assert pipeline.render_frame() is not None
    reduced = next(
        record
        for record in pipeline.layout_recorder.records
        if record.node_id == "marquee"
    )
    assert reduced.overflow.marquee_static and reduced.overflow.ellipsis


def test_layout_oscillation_presents_last_stable_geometry() -> None:
    clock, _backend, pipeline = fixture(size=Size(20, 5))
    feedback = FeedbackLayoutText()
    root = LayoutStackNode(
        "root",
        (feedback,),
        StackLayout(axis=Axis.HORIZONTAL, tracks=[Length.auto()]),
    )
    paintable = LayoutTreePaintable(root, (feedback,))
    engine = LayoutEngine(LayoutEngineConfig(min_size=None))
    pipeline.set_layout_root(root, engine)
    pipeline.mount("root", paintable)

    stable = pipeline.render_frame()
    assert stable is not None and not stable.layout_oscillated
    assert feedback.arranged_rect == Rect.from_xywh(0, 0, 7, 5)

    feedback.oscillate = True
    clock.advance(34)
    pipeline.invalidate_all()
    fallback = pipeline.render_frame()
    assert fallback is not None and fallback.layout_oscillated
    assert fallback.layout_passes == 4
    assert feedback.arranged_rect == Rect.from_xywh(0, 0, 7, 5)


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


def test_split_damage_publishes_only_cells_sent_to_the_backend() -> None:
    _, backend, pipeline = fixture()
    node = TextNode("aa")
    pipeline.mount("node", node)
    assert pipeline.render_frame_now() is not None
    frames: list[DisplayList] = []
    pipeline.set_frame_observer(frames.append)

    # A second widget can observe the same state before it gets invalidated.
    node.text = "bb"
    pipeline.invalidate(Rect.from_xywh(0, 0, 1, 1))
    frame = pipeline.render_frame_now()
    assert frame is not None
    assert backend.plain_text().startswith("ba")
    expected = display_list_from_canvas(backend.committed_canvas)
    assert frames == [replace(expected, seq=frame.seq, epoch=frame.epoch)]

    pipeline.invalidate(Rect.from_xywh(1, 0, 1, 1))
    assert pipeline.render_frame_now() is not None
    assert backend.plain_text().startswith("bb")


def test_recoverable_commit_retries_against_last_successful_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock, backend, pipeline = fixture()
    snapshots: list[Canvas] = []

    def capture(canvas: Canvas) -> DisplayList:
        snapshots.append(canvas)
        return display_list_from_canvas(canvas)

    monkeypatch.setattr("avui.render.pipeline.display_list_from_canvas", capture)
    node = TextNode("one")
    pipeline.mount("node", node)
    assert pipeline.render_frame() is not None
    assert not snapshots

    published: list[DisplayList] = []
    pipeline.set_frame_observer(published.append)
    node.title = "retry"

    clock.advance(50)
    backend.fail_next_commits(1)
    node.text = "tw"
    pipeline.invalidate(Rect.from_xywh(0, 0, 3, 1))
    failed = pipeline.render_frame()
    assert failed is not None and not failed.commit_succeeded
    assert not snapshots and not published
    assert backend.committed_canvas.cell(Point()).grapheme == "o"
    assert pipeline.frames_committed == 1
    assert pipeline.damage_pending

    retried = pipeline.render_frame()
    assert retried is not None and retried.commit_succeeded
    assert backend.committed_canvas.cell(Point()).grapheme == "t"
    assert backend.committed_canvas.cell(Point(1, 0)).grapheme == "w"
    assert backend.committed_canvas.cell(Point(2, 0)) == Cell.blank()
    assert pipeline.frames_committed == 2
    assert len(snapshots) == 1
    assert published == [
        replace(
            display_list_from_canvas(backend.committed_canvas),
            seq=retried.seq,
            epoch=retried.epoch,
            title="retry",
        )
    ]


def test_forced_repair_clears_replays_and_retries_without_new_damage() -> None:
    _clock, backend, pipeline = fixture()
    pipeline.mount("node", TextNode("repair"))
    assert pipeline.render_frame() is not None

    pipeline.request_full_repair()
    backend.fail_next_commits(1)
    failed = pipeline.render_frame_now()
    assert failed is not None and not failed.commit_succeeded
    assert failed.cells_written >= 20 * 5
    assert pipeline.work_pending

    retried = pipeline.render_frame()
    assert retried is not None and retried.commit_succeeded
    assert retried.cells_written >= 20 * 5
    assert backend.plain_text().startswith("repair")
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


def test_frame_observer_can_detach_itself_safely() -> None:
    clock, _backend, pipeline = fixture()
    calls = 0

    def observer(_frame: object) -> None:
        nonlocal calls
        pipeline.set_frame_observer(None)
        calls += 1

    pipeline.set_frame_observer(observer)
    node = TextNode("first")
    pipeline.mount("node", node)
    assert pipeline.render_frame() is not None

    node.text = "second"
    pipeline.invalidate(Rect.from_xywh(0, 0, 6, 1))
    clock.advance(100)
    assert pipeline.render_frame() is not None
    assert calls == 1


def test_sequence_source_can_replace_itself_safely() -> None:
    clock, _backend, pipeline = fixture()
    with pytest.raises(TypeError, match="sequence source must be callable"):
        pipeline.set_sequence_source(None)  # type: ignore[arg-type]

    def first_sequence() -> int:
        pipeline.set_sequence_source(lambda: 22)
        return 11

    pipeline.set_sequence_source(first_sequence)
    node = TextNode("first")
    pipeline.mount("node", node)
    first = pipeline.render_frame()
    assert first is not None and first.seq == 11

    node.text = "second"
    pipeline.invalidate(Rect.from_xywh(0, 0, 6, 1))
    clock.advance(100)
    second = pipeline.render_frame()
    assert second is not None and second.seq == 22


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
    golden = repository / "tests/golden/display-lists/basic_mount_and_edit.jsonl"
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


# Covers AVUI-REN-009: structural mutations queue and apply only
# at the frame boundary, never between layout and commit.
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


# Covers AVUI-REN-014: the single effective cursor resolves from
# the focused widget, respects caps and higher overlays, and is
# recorded with the title; unfocused/obscured are ignored.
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


# Covers AVUI-REN-002: painter.put bridges Style.link into per-cell URIs
# with zero widget changes, runs split at the link boundary the style
# equality creates, and the link round-trips display-list JSON.
def test_style_link_flows_to_cells_runs_and_display_json() -> None:
    _clock, backend, pipeline = fixture()
    uri = "https://example/pipeline"
    linked_style = Style(link=Hyperlink(uri, "run-1"))
    pipeline.mount("linked", TextNode("ab", style=linked_style))
    pipeline.mount("plain", TextNode("cd", Point(2, 0)))
    metrics = pipeline.render_frame()
    assert metrics is not None and metrics.commit_succeeded

    canvas = backend.committed_canvas
    assert canvas.cell(Point(0, 0)).link == uri
    assert canvas.cell(Point(1, 0)).link == uri
    assert canvas.cell(Point(2, 0)).link is None
    assert canvas.cell(Point(0, 0)).style.link == Hyperlink(uri, "run-1")

    runs = [
        op for op in display_list_from_canvas(canvas).ops if isinstance(op, RunOp)
    ]
    assert [(run.at, run.style.link) for run in runs] == [
        (Point(0, 0), Hyperlink(uri, "run-1")),
        (Point(2, 0), None),
    ]
    assert "".join(cell.grapheme for run in runs for cell in run.cells) == "abcd"

    encoded = style_to_json(linked_style)
    assert encoded["link"] == {"uri": uri, "id": "run-1"}
    assert style_from_json(encoded) == linked_style
    uri_only = style_to_json(Style(link=Hyperlink(uri)))
    assert uri_only["link"] == {"uri": uri, "id": None}
    assert style_from_json(uri_only) == Style(link=Hyperlink(uri))

    plain_encoded = style_to_json(Style())
    assert "link" not in plain_encoded
    assert style_from_json(plain_encoded) == Style()

    with pytest.raises(DisplayListError):
        style_from_json({**plain_encoded, "link": {"uri": ""}})
    with pytest.raises(DisplayListError):
        style_from_json({**plain_encoded, "link": {"uri": uri}})


# Covers AVUI-REN-016: painter clip/drop counts surface as
# bounded per-frame metrics records.
def test_clip_and_count_surfaces_painter_drops_in_metrics() -> None:
    _clock, _backend, pipeline = fixture()
    pipeline.mount("bad", OutOfBoundsNode())
    metrics = pipeline.render_frame()
    assert metrics is not None and metrics.commit_succeeded
    assert metrics.painter_dropped == 1
