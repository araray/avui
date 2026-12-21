"""Backend-neutral ten-stage frame pipeline (AVUI-REN-007/008/012)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from avui.core import Point, Rect, Size
from avui.layout.fallback import (
    TOO_SMALL_MESSAGE,
    below_min_size,
    centered_message_rect,
)
from avui.layout.inspect import LayoutRecorder
from avui.layout.node import InvalidationCause, LayoutContext, LayoutNode

from .canvas import Canvas, Painter, PainterMode
from .damage import DamageSet
from .diff import DiffTransaction, apply_transaction, diff_frames
from .display_list import Cursor, DisplayList, display_list_from_canvas
from .style import Attr, Style

if TYPE_CHECKING:
    from avui.backend.base import Backend
    from avui.layout.engine import LayoutEngine
    from avui.runtime.clock import Clock
    from avui.style.engine import StyleEngine


class Paintable(ABC):
    """Minimal deterministic node consumed by the Python frame pipeline."""

    @abstractmethod
    def measure(self, available: Size) -> Size: ...

    @abstractmethod
    def arrange(self, final_rect: Rect) -> None: ...

    @abstractmethod
    def paint(self, painter: Painter) -> None: ...

    def layout_node(self) -> LayoutNode | None:
        """Return this paintable's layout dual, when it owns one."""

        return None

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


def _apply_fallback_geometry(
    node: LayoutNode,
    context: LayoutContext,
    geometry: Mapping[str, Rect],
) -> None:
    frame = geometry.get(node.identifier)
    if frame is not None:
        node.arrange(context, frame)
    for child in node.children:
        _apply_fallback_geometry(child, context, geometry)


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
        self._full_repair_pending = False
        self._last_commit_ms = -1
        self._frames_committed = 0
        self._last_metrics: FrameMetrics | None = None
        self._local_sequence = 0
        self._sequence_source: Callable[[], int] = self._next_local_sequence
        self._frame_observer: Callable[[DisplayList], None] | None = None
        self._style_engine: StyleEngine | None = None
        self._backend_theme_epoch = -1
        self._layout_root: LayoutNode | None = None
        self._layout_engine: LayoutEngine | None = None
        self._layout_recorder = LayoutRecorder()
        self._layout_ran_once = False
        self._reduced_motion = False

    def _next_local_sequence(self) -> int:
        self._local_sequence += 1
        return self._local_sequence

    def set_sequence_source(self, source: Callable[[], int]) -> None:
        if not callable(source):
            raise TypeError("sequence source must be callable")
        self._sequence_source = source

    @property
    def sequence_source(self) -> Callable[[], int]:
        return self._sequence_source

    def replace_sequence_source_if(
        self,
        expected: Callable[[], int],
        replacement: Callable[[], int],
    ) -> bool:
        if not callable(expected):
            raise TypeError("expected sequence source must be callable")
        if not callable(replacement):
            raise TypeError("replacement sequence source must be callable")
        if self._sequence_source is not expected:
            return False
        self.set_sequence_source(replacement)
        return True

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

    @property
    def style_engine(self) -> StyleEngine | None:
        return self._style_engine

    def replace_style_engine_if(
        self,
        expected: StyleEngine | None,
        replacement: StyleEngine | None,
    ) -> bool:
        from avui.style.engine import StyleEngine

        if expected is not None and not isinstance(expected, StyleEngine):
            raise TypeError("expected style engine must be a StyleEngine or None")
        if replacement is not None and not isinstance(replacement, StyleEngine):
            raise TypeError("replacement style engine must be a StyleEngine or None")
        if self._style_engine is not expected:
            return False
        self.set_style_engine(replacement)
        return True

    def set_layout_root(
        self,
        root: LayoutNode | None,
        engine: LayoutEngine | None,
    ) -> None:
        """Attach the one base tree driven by the bounded settle engine."""

        from avui.layout.engine import LayoutEngine

        if (root is None) != (engine is None):
            raise ValueError("layout root and engine must be attached together")
        if root is not None and not isinstance(root, LayoutNode):
            raise TypeError("layout root must be a LayoutNode or None")
        if engine is not None and not isinstance(engine, LayoutEngine):
            raise TypeError("layout engine must be a LayoutEngine or None")
        if root is self._layout_root and engine is self._layout_engine:
            return
        self._layout_root = root
        self._layout_engine = engine
        self._layout_ran_once = False
        self._layout_recorder.clear()
        self._pending_damage.promote_full()

    @property
    def layout_root(self) -> LayoutNode | None:
        return self._layout_root

    @property
    def layout_engine(self) -> LayoutEngine | None:
        return self._layout_engine

    def replace_layout_root_if(
        self,
        expected_root: LayoutNode | None,
        expected_engine: LayoutEngine | None,
        replacement_root: LayoutNode | None,
        replacement_engine: LayoutEngine | None,
    ) -> bool:
        from avui.layout.engine import LayoutEngine

        if (expected_root is None) != (expected_engine is None):
            raise ValueError("expected layout root and engine must be paired")
        if expected_root is not None and not isinstance(expected_root, LayoutNode):
            raise TypeError("expected layout root must be a LayoutNode or None")
        if expected_engine is not None and not isinstance(
            expected_engine,
            LayoutEngine,
        ):
            raise TypeError("expected layout engine must be a LayoutEngine or None")
        if (
            self._layout_root is not expected_root
            or self._layout_engine is not expected_engine
        ):
            return False
        self.set_layout_root(replacement_root, replacement_engine)
        return True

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
            if entry.node.layout_node() is self._layout_root:
                self._layout_root = None
                self._layout_engine = None
                self._layout_ran_once = False
                self._layout_recorder.clear()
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
                if entry.node.layout_node() is self._layout_root:
                    self._layout_root = None
                    self._layout_engine = None
                    self._layout_ran_once = False
                    self._layout_recorder.clear()
                del self._pending_mounts[index]
                return True
        return False

    def invalidate(self, rect: Rect) -> None:
        self._pending_damage.add(rect)

    def invalidate_all(self) -> None:
        self._pending_damage.promote_full()

    @property
    def reduced_motion(self) -> bool:
        return self._reduced_motion

    def set_reduced_motion(self, enabled: bool) -> None:
        if type(enabled) is not bool:
            raise TypeError("reduced-motion flag must be a boolean")
        if enabled == self._reduced_motion:
            return
        self._reduced_motion = enabled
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
            or self._full_repair_pending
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
    def target_fps(self) -> int:
        return self._config.target_fps

    @property
    def overlay_count(self) -> int:
        return sum(entry.overlay for entry in self._nodes)

    @property
    def pending_damage(self) -> DamageSet:
        return self._pending_damage.copy()

    @property
    def viewport(self) -> Size:
        return self._viewport

    @property
    def layout_recorder(self) -> LayoutRecorder:
        """Final settle-pass derivations from the most recent ordinary frame."""

        return self._layout_recorder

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

    def render_frame_now(self) -> FrameMetrics | None:
        """Render pending lifecycle work without applying the FPS gate."""

        return self._run_pipeline() if self.work_pending else None

    def request_full_repair(self) -> None:
        """Forget terminal contents and require a clear-plus-full replay."""

        self._committed = None
        self._pending_damage.promote_full()
        self._full_repair_pending = True
        self._last_commit_ms = -1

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

        too_small = self._config.min_size is not None and below_min_size(
            self._viewport, self._config.min_size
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

        # Stages 3 and 4: one attached layout tree runs through the bounded
        # settle engine. Standalone Paintables retain the legacy full-viewport
        # path, including additional roots mounted alongside the layout tree.
        layout_passes = 0
        layout_oscillated = False
        layout_too_small = False
        measure_started = self._clock.now_ms
        if (
            not too_small
            and self._layout_root is not None
            and self._layout_engine is not None
        ):
            self._layout_recorder.clear()
            cause = (
                InvalidationCause.INITIAL
                if not self._layout_ran_once
                else InvalidationCause.RESIZE
                if size_changed
                else InvalidationCause.MOUNT
                if structural
                else InvalidationCause.CONTENT_CHANGE
            )
            layout_context = LayoutContext(
                epoch=self._epoch,
                cause=cause,
                reduced_motion=self._reduced_motion,
                recorder=self._layout_recorder,
            )
            result = self._layout_engine.run(
                layout_context, self._layout_root, self._viewport
            )
            self._layout_ran_once = True
            layout_passes = result.passes
            layout_oscillated = result.oscillated
            layout_too_small = result.too_small
            if result.oscillated:
                layout_context.recorder = None
                _apply_fallback_geometry(
                    self._layout_root, layout_context, result.geometry
                )
            for entry in self._nodes:
                if entry.node.layout_node() is self._layout_root:
                    continue
                entry.node.measure(self._viewport)
                entry.node.arrange(Rect(Point(), self._viewport))
        else:
            self._layout_recorder.clear()
        if not too_small and self._layout_engine is None:
            for entry in self._nodes:
                entry.node.measure(self._viewport)
        timings.measure_ms = self._clock.now_ms - measure_started

        arrange_started = self._clock.now_ms
        if not too_small and self._layout_engine is None:
            viewport_rect = Rect(Point(), self._viewport)
            for entry in self._nodes:
                entry.node.arrange(viewport_rect)
        timings.arrange_ms = self._clock.now_ms - arrange_started
        if layout_too_small:
            too_small = True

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
            where = centered_message_rect(self._viewport, len(TOO_SMALL_MESSAGE))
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

        # Stage 6: transparent overlay composition and frame identity.
        compose_started = self._clock.now_ms
        for entry, layer in overlays:
            if entry.overlay_options.modal:
                next_canvas.merge_style(entry.overlay_options.dim_style)
            _composite_overlay(next_canvas, layer)
        sequence_source = self._sequence_source
        seq = sequence_source()
        epoch = self._epoch
        timings.compose_ms = self._clock.now_ms - compose_started

        # Stage 7: one effective cursor and title after overlay composition.
        cursor_started = self._clock.now_ms
        cursor = self._resolve_cursor(overlays, too_small)
        title = self._resolve_title(overlays)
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
        repairing = self._full_repair_pending
        committed = self._commit(
            transaction,
            cursor,
            title,
            clear_first=repairing,
        )
        timings.commit_ms = self._clock.now_ms - commit_started

        # Stage 10: metrics and successful-frame publication.
        metrics_started = self._clock.now_ms
        if committed:
            # Other widgets may already paint the new state of a shared
            # model. Only the diff within this frame's damage reached the
            # backend. Keep the rest of the base for later invalidations.
            if frame_damage.full:
                self._committed = next_canvas
            else:
                apply_transaction(base, transaction)
                self._committed = base
            self._full_repair_pending = False
            self._last_commit_ms = self._clock.now_ms
            self._frames_committed += 1
            observer = self._frame_observer
            if observer is not None:
                # The backend consumes the diff directly. Only a successful
                # frame with an observer needs a full display list.
                frame = replace(
                    display_list_from_canvas(self._committed),
                    seq=seq,
                    epoch=epoch,
                    cursor=cursor,
                    title=title,
                )
                observer(frame)
        else:
            if frame_damage.full:
                self._pending_damage.promote_full()
            else:
                for rect in frame_damage.rects:
                    self._pending_damage.add(rect)
        timings.metrics_ms = self._clock.now_ms - metrics_started

        metrics = FrameMetrics(
            seq=seq,
            epoch=epoch,
            stages=timings.freeze(),
            damage_rects=len(frame_damage.rects),
            damaged_area=frame_damage.damaged_area,
            cells_written=sum(len(run.cells) for run in transaction.runs)
            + (self._viewport.width * self._viewport.height if repairing else 0),
            painter_dropped=painter_dropped,
            diff_runs=len(transaction.runs),
            diff_moves=transaction.move_count,
            commit_succeeded=committed,
            too_small=too_small,
            layout_passes=layout_passes,
            layout_oscillated=layout_oscillated,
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
        *,
        clear_first: bool = False,
    ) -> bool:
        self._backend.begin_transaction()
        if clear_first:
            self._backend.clear_region(Rect(Point(), self._viewport), Style())
        for run in transaction.runs:
            self._backend.write_run(run.at, run.style, run.cells)
        if cursor is None:
            self._backend.hide_cursor()
        else:
            self._backend.set_cursor(cursor)
        if title is not None:
            self._backend.set_title(title)
        return self._backend.commit()
