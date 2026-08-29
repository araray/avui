"""Backend-neutral ten-stage frame pipeline (AVUI-REN-007/008/012)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from avui.core import Point, Rect, Size

from .canvas import Canvas, Painter, PainterMode
from .damage import DamageSet
from .diff import DiffTransaction, diff_frames
from .display_list import Cursor, DisplayList, display_list_from_canvas
from .style import Attr, Style

if TYPE_CHECKING:
    from avui.backend.base import Backend
    from avui.runtime.clock import Clock
    from avui.style.engine import StyleEngine

TOO_SMALL_MESSAGE = "terminal too small"


class Paintable(ABC):
    """Minimal deterministic node consumed by the Python frame pipeline."""

    @abstractmethod
    def measure(self, available: Size) -> Size: ...

    @abstractmethod
    def arrange(self, final_rect: Rect) -> None: ...

    @abstractmethod
    def paint(self, painter: Painter) -> None: ...

    def cursor_request(self) -> Cursor | None:
        return None

    def title_request(self) -> str | None:
        return None


@dataclass(frozen=True, slots=True)
class PipelineConfig:
    MIN_TARGET_FPS = 1
    MAX_TARGET_FPS = 120

    target_fps: int = 30
    min_size: Size | None = None
    strict_paint: bool = False

    def __post_init__(self) -> None:
        if (
            type(self.target_fps) is not int
            or not self.MIN_TARGET_FPS <= self.target_fps <= self.MAX_TARGET_FPS
        ):
            raise ValueError("target_fps must be in range 1..120")
        if self.min_size is not None and not isinstance(self.min_size, Size):
            raise TypeError("min_size must be a Size or None")
        if type(self.strict_paint) is not bool:
            raise TypeError("strict_paint must be a boolean")


@dataclass(frozen=True, slots=True)
class OverlayOptions:
    modal: bool = False
    dim_style: Style = Style(attrs=Attr.DIM)

    def __post_init__(self) -> None:
        if type(self.modal) is not bool:
            raise TypeError("overlay modal flag must be a boolean")
        if not isinstance(self.dim_style, Style):
            raise TypeError("overlay dim_style must be a Style")


@dataclass(frozen=True, slots=True)
class StageTimings:
    invalidation_ms: int = 0
    style_ms: int = 0
    measure_ms: int = 0
    arrange_ms: int = 0
    paint_ms: int = 0
    compose_ms: int = 0
    cursor_ms: int = 0
    diff_ms: int = 0
    commit_ms: int = 0
    metrics_ms: int = 0


@dataclass(frozen=True, slots=True)
class FrameMetrics:
    seq: int = 0
    epoch: int = 0
    stages: StageTimings = StageTimings()
    damage_rects: int = 0
    damaged_area: int = 0
    cells_written: int = 0
    painter_dropped: int = 0
    diff_runs: int = 0
    diff_moves: int = 0
    commit_succeeded: bool = False
    too_small: bool = False
    layout_passes: int = 0
    layout_oscillated: bool = False


@dataclass(slots=True)
class _NodeEntry:
    identifier: str
    node: Paintable
    overlay: bool = False
    overlay_options: OverlayOptions = OverlayOptions()
    last_overlay_damage: Rect | None = None


@dataclass(frozen=True, slots=True)
class _PendingUnmount:
    identifier: str
    node: Paintable
    overlay: bool
    damage: Rect | None


@dataclass(slots=True)
class _MutableTimings:
    invalidation_ms: int = 0
    style_ms: int = 0
    measure_ms: int = 0
    arrange_ms: int = 0
    paint_ms: int = 0
    compose_ms: int = 0
    cursor_ms: int = 0
    diff_ms: int = 0
    commit_ms: int = 0
    metrics_ms: int = 0

    def freeze(self) -> StageTimings:
        return StageTimings(
            self.invalidation_ms,
            self.style_ms,
            self.measure_ms,
            self.arrange_ms,
            self.paint_ms,
            self.compose_ms,
            self.cursor_ms,
            self.diff_ms,
            self.commit_ms,
            self.metrics_ms,
        )


def _composite_overlay(destination: Canvas, overlay: Canvas) -> None:
    for y in range(destination.size.height):
        for x in range(destination.size.width):
            point = Point(x, y)
            if not overlay.touched(point):
                continue
            cell = overlay.cell(point)
            if not cell.continuation:
                destination.set_cell(point, cell)


def _centered_message_rect(viewport: Size, message_width: int) -> Rect:
    if viewport.width < 1 or viewport.height < 1 or message_width < 1:
        return Rect()
    width = min(message_width, viewport.width)
    return Rect.from_xywh(
        (viewport.width - width) // 2,
        (viewport.height - 1) // 2,
        width,
        1,
    )


class FramePipeline:
    """Own one deterministic frame transaction at a time."""

    def __init__(
        self,
        backend: Backend,
        clock: Clock,
        config: PipelineConfig | None = None,
    ) -> None:
        self._backend = backend
        self._clock = clock
        self._config = config or PipelineConfig()
        self._viewport = backend.size
        self._epoch = 0
        self._pending_damage = DamageSet(self._viewport)
        self._nodes: list[_NodeEntry] = []
        self._pending_mounts: list[_NodeEntry] = []
        self._pending_unmounts: list[_PendingUnmount] = []
        self._committed: Canvas | None = None
        self._last_commit_ms = -1
        self._frames_committed = 0
        self._last_metrics: FrameMetrics | None = None
        self._local_sequence = 0
        self._sequence_source: Callable[[], int] = self._next_local_sequence
        self._frame_observer: Callable[[DisplayList], None] | None = None
        self._style_engine: StyleEngine | None = None
        self._backend_theme_epoch = -1

    def _next_local_sequence(self) -> int:
        self._local_sequence += 1
        return self._local_sequence

    def set_sequence_source(self, source: Callable[[], int]) -> None:
        if not callable(source):
            raise TypeError("sequence source must be callable")
        self._sequence_source = source

    def set_frame_observer(
        self, observer: Callable[[DisplayList], None] | None
    ) -> None:
        if observer is not None and not callable(observer):
            raise TypeError("frame observer must be callable or None")
        self._frame_observer = observer

    def set_style_engine(self, engine: StyleEngine | None) -> None:
        if engine is not None:
            from avui.style.engine import StyleEngine

            if not isinstance(engine, StyleEngine):
                raise TypeError("style engine must be a StyleEngine or None")
        if engine is self._style_engine:
            return
        self._style_engine = engine
        self._backend_theme_epoch = -1
        if engine is not None:
            engine.invalidate_tree()
        self._pending_damage.promote_full()

    def mount(self, identifier: str, node: Paintable) -> None:
        self._mount(identifier, node, False, OverlayOptions())

    def mount_ref(self, identifier: str, node: Paintable) -> None:
        self.mount(identifier, node)

    def mount_overlay(
        self,
        identifier: str,
        node: Paintable,
        options: OverlayOptions | None = None,
    ) -> None:
        self._mount(identifier, node, True, options or OverlayOptions())

    def mount_overlay_ref(
        self,
        identifier: str,
        node: Paintable,
        options: OverlayOptions | None = None,
    ) -> None:
        self.mount_overlay(identifier, node, options)

    def _mount(
        self,
        identifier: str,
        node: Paintable,
        overlay: bool,
        options: OverlayOptions,
    ) -> None:
        if not isinstance(identifier, str):
            raise TypeError("mount identifier must be a string")
        if node is None:
            raise ValueError("mounted node must not be None")
        self._pending_mounts.append(_NodeEntry(identifier, node, overlay, options))

    def unmount(self, identifier: str) -> bool:
        for entry in self._nodes:
            if entry.identifier != identifier:
                continue
            self._pending_unmounts.append(
                _PendingUnmount(
                    identifier,
                    entry.node,
                    entry.overlay,
                    entry.last_overlay_damage,
                )
            )
            return True
        for index, entry in enumerate(self._pending_mounts):
            if entry.identifier == identifier:
                del self._pending_mounts[index]
                return True
        return False

    def invalidate(self, rect: Rect) -> None:
        self._pending_damage.add(rect)

    def invalidate_all(self) -> None:
        self._pending_damage.promote_full()

    @property
    def damage_pending(self) -> bool:
        return not self._pending_damage.empty

    @property
    def work_pending(self) -> bool:
        return (
            not self._pending_damage.empty
            or bool(self._pending_mounts)
            or bool(self._pending_unmounts)
            or self._backend.size != self._viewport
            or self._backend.full_damage_requested
            or (
                self._style_engine is not None
                and self._style_engine.full_damage_requested
            )
        )

    @property
    def next_frame_deadline_ms(self) -> int:
        if not self.work_pending:
            return -1
        if self._last_commit_ms < 0:
            return self._clock.now_ms
        return self._last_commit_ms + 1000 // self._config.target_fps

    @property
    def last_metrics(self) -> FrameMetrics | None:
        return self._last_metrics

    @property
    def epoch(self) -> int:
        return self._epoch

    @property
    def frames_committed(self) -> int:
        return self._frames_committed

    @property
    def overlay_count(self) -> int:
        return sum(entry.overlay for entry in self._nodes)

    @property
    def pending_damage(self) -> DamageSet:
        return self._pending_damage.copy()

    @property
    def viewport(self) -> Size:
        return self._viewport

    def render_frame(self) -> FrameMetrics | None:
        structural = bool(self._pending_mounts or self._pending_unmounts)
        if (
            self._pending_damage.empty
            and not structural
            and self._backend.size == self._viewport
            and not self._backend.full_damage_requested
            and (
                self._style_engine is None
                or not self._style_engine.full_damage_requested
            )
        ):
            return None
        if self._last_commit_ms >= 0:
            interval = 1000 // self._config.target_fps
            if self._clock.now_ms - self._last_commit_ms < interval:
                return None
        return self._run_pipeline()

    def _take_damage(self) -> DamageSet:
        damage = self._pending_damage.copy()
        self._pending_damage.reset()
        return damage

    def _apply_structural_changes(self) -> None:
        full_damage = bool(self._pending_mounts)
        self._nodes.extend(self._pending_mounts)
        self._pending_mounts.clear()
        for pending in self._pending_unmounts:
            if pending.overlay:
                if pending.damage is not None:
                    self._pending_damage.add(pending.damage)
            else:
                full_damage = True
            for index, entry in enumerate(self._nodes):
                if (
                    entry.identifier == pending.identifier
                    and entry.node is pending.node
                ):
                    del self._nodes[index]
                    break
        self._pending_unmounts.clear()
        if full_damage:
            self._pending_damage.promote_full()

    def _run_pipeline(self) -> FrameMetrics:
        started = self._clock.now_ms
        timings = _MutableTimings()
        structural = bool(self._pending_mounts or self._pending_unmounts)

        # Stage 1: invalidation collection and structural frame boundary.
        if (
            self._style_engine is not None
            and self._style_engine.theme_epoch != self._backend_theme_epoch
        ):
            theme_epoch = self._style_engine.theme_epoch
            self._backend.set_theme_epoch(theme_epoch)
            self._backend_theme_epoch = theme_epoch
        if self._backend.take_full_damage_request():
            self._pending_damage.promote_full()
        if (
            self._style_engine is not None
            and self._style_engine.take_full_damage_request()
        ):
            self._pending_damage.promote_full()
        self._apply_structural_changes()
        size_changed = self._backend.size != self._viewport
        if size_changed:
            self._viewport = self._backend.size
            self._epoch += 1
            self._pending_damage = DamageSet(self._viewport)
            self._pending_damage.promote_full()
            self._committed = None
        frame_damage = self._take_damage()
        timings.invalidation_ms = self._clock.now_ms - started

        too_small = self._config.min_size is not None and (
            self._viewport.width < self._config.min_size.width
            or self._viewport.height < self._config.min_size.height
        )

        # Stage 2: resolve taggable nodes through the optional style engine.
        style_started = self._clock.now_ms
        if self._style_engine is not None:
            from avui.tags import TaggableNode

            if structural:
                self._style_engine.invalidate_tree()
            for entry in self._nodes:
                if isinstance(entry.node, TaggableNode):
                    self._style_engine.resolve(entry.node)
        timings.style_ms = self._clock.now_ms - style_started

        # Stages 3 and 4: standalone Paintables use the C++ legacy full-
        # viewport measure/arrange path.
        measure_started = self._clock.now_ms
        if not too_small:
            for entry in self._nodes:
                entry.node.measure(self._viewport)
        timings.measure_ms = self._clock.now_ms - measure_started

        arrange_started = self._clock.now_ms
        if not too_small:
            viewport_rect = Rect(Point(), self._viewport)
            for entry in self._nodes:
                entry.node.arrange(viewport_rect)
        timings.arrange_ms = self._clock.now_ms - arrange_started

        # Stage 5: bounded painting into base and private overlay canvases.
        paint_started = self._clock.now_ms
        next_canvas = Canvas(self._viewport)
        overlays: list[tuple[_NodeEntry, Canvas]] = []
        painter_dropped = 0
        mode = (
            PainterMode.STRICT
            if self._config.strict_paint
            else PainterMode.CLIP_AND_COUNT
        )
        if too_small:
            painter = Painter(next_canvas, next_canvas.bounds, mode)
            where = _centered_message_rect(self._viewport, len(TOO_SMALL_MESSAGE))
            if not where.empty:
                painter.write_text(where.origin, TOO_SMALL_MESSAGE[: where.size.width])
        else:
            for entry in self._nodes:
                if entry.overlay:
                    continue
                painter = Painter(next_canvas, next_canvas.bounds, mode)
                entry.node.paint(painter)
                painter_dropped += painter.dropped_writes
            for entry in self._nodes:
                if not entry.overlay:
                    continue
                layer = Canvas(self._viewport)
                painter = Painter(layer, layer.bounds, mode)
                entry.node.paint(painter)
                painter_dropped += painter.dropped_writes
                entry.last_overlay_damage = (
                    Rect(Point(), self._viewport)
                    if entry.overlay_options.modal
                    else layer.touched_bounds
                )
                overlays.append((entry, layer))
        timings.paint_ms = self._clock.now_ms - paint_started

        # Stage 6: transparent overlay composition and display artifact.
        compose_started = self._clock.now_ms
        for entry, layer in overlays:
            if entry.overlay_options.modal:
                next_canvas.merge_style(entry.overlay_options.dim_style)
            _composite_overlay(next_canvas, layer)
        frame = replace(
            display_list_from_canvas(next_canvas),
            seq=self._sequence_source(),
            epoch=self._epoch,
        )
        timings.compose_ms = self._clock.now_ms - compose_started

        # Stage 7: one effective cursor and title after overlay composition.
        cursor_started = self._clock.now_ms
        cursor = self._resolve_cursor(overlays, too_small)
        title = self._resolve_title(overlays)
        frame = replace(frame, cursor=cursor, title=title)
        timings.cursor_ms = self._clock.now_ms - cursor_started

        # Stage 8: bounded diff against only the last successful frame.
        diff_started = self._clock.now_ms
        base = self._committed or Canvas(self._viewport)
        transaction = (
            diff_frames(base, next_canvas)
            if frame_damage.full
            else diff_frames(base, next_canvas, frame_damage)
        )
        timings.diff_ms = self._clock.now_ms - diff_started

        # Stage 9: exactly one backend output transaction.
        commit_started = self._clock.now_ms
        committed = self._commit(transaction, cursor, title)
        timings.commit_ms = self._clock.now_ms - commit_started

        # Stage 10: metrics and successful-frame publication.
        metrics_started = self._clock.now_ms
        if committed:
            self._committed = next_canvas
            self._last_commit_ms = self._clock.now_ms
            self._frames_committed += 1
            if self._frame_observer is not None:
                self._frame_observer(frame)
        else:
            if frame_damage.full:
                self._pending_damage.promote_full()
            else:
                for rect in frame_damage.rects:
                    self._pending_damage.add(rect)
        timings.metrics_ms = self._clock.now_ms - metrics_started

        metrics = FrameMetrics(
            seq=frame.seq,
            epoch=self._epoch,
            stages=timings.freeze(),
            damage_rects=len(frame_damage.rects),
            damaged_area=frame_damage.damaged_area,
            cells_written=sum(len(run.cells) for run in transaction.runs),
            painter_dropped=painter_dropped,
            diff_runs=len(transaction.runs),
            diff_moves=transaction.move_count,
            commit_succeeded=committed,
            too_small=too_small,
        )
        self._last_metrics = metrics
        return metrics

    def _resolve_cursor(
        self,
        overlays: list[tuple[_NodeEntry, Canvas]],
        too_small: bool,
    ) -> Cursor | None:
        if too_small or not self._backend.capabilities.output.cursor_control:
            return None

        def visible(request: Cursor) -> bool:
            return Rect(Point(), self._viewport).contains_point(request.at)

        def obscured(point: Point, first: int) -> bool:
            return any(
                entry.overlay_options.modal or layer.touched(point)
                for entry, layer in overlays[first:]
            )

        for index in range(len(overlays) - 1, -1, -1):
            request = overlays[index][0].node.cursor_request()
            if (
                request is not None
                and visible(request)
                and not obscured(request.at, index + 1)
            ):
                return request
        for entry in self._nodes:
            if entry.overlay:
                continue
            request = entry.node.cursor_request()
            if request is not None and visible(request) and not obscured(request.at, 0):
                return request
        return None

    def _resolve_title(self, overlays: list[tuple[_NodeEntry, Canvas]]) -> str | None:
        for entry, _layer in reversed(overlays):
            title = entry.node.title_request()
            if title is not None:
                return title
        for entry in self._nodes:
            if entry.overlay:
                continue
            title = entry.node.title_request()
            if title is not None:
                return title
        return None

    def _commit(
        self,
        transaction: DiffTransaction,
        cursor: Cursor | None,
        title: str | None,
    ) -> bool:
        self._backend.begin_transaction()
        for run in transaction.runs:
            self._backend.write_run(run.at, run.style, run.cells)
        if cursor is None:
            self._backend.hide_cursor()
        else:
            self._backend.set_cursor(cursor)
        if title is not None:
            self._backend.set_title(title)
        return self._backend.commit()
