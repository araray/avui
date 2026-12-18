"""Live-region widget contract (AVUI-OBS-029, AVUI-OBS-030).

Codifies the shipped pattern (progress_bar.py:485-548 and its Label marquee
twin) as the reference shape every time-varying widget implements: a scoped
scheduler.call_every timer holding its owner by weakref, armed only while
mounted/unsuspended/scheduler-present/not-reduced, idempotent
swap-to-None cancellation, the six re-arm hooks, tick bodies touching only
bounded phase state plus one content-paint invalidation, dispose-time
cancellation inside the error-collecting protocol — and never a thread,
never a wall-clock read, with off-writer refresh routed through the
bounded runtime queue and post_to_ui.
"""

from __future__ import annotations

import asyncio
import gc
from pathlib import Path
from threading import Thread, get_ident
from typing import Any
import weakref

import pytest

from avui import Application
from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Point, Rect, Size
from avui.layout import LayoutEngine, LayoutEngineConfig
from avui.render import Canvas, FramePipeline, Painter
from avui.runtime import (
    AppState,
    Lane,
    RuntimeQueue,
    Scheduler,
    VirtualClock,
    WriterContextError,
)
from avui.widget import (
    PresentationState,
    Widget,
    WidgetConfig,
    WidgetTree,
    WidgetTreeConfig,
)
from avui.widgets import Label, ProgressBar, Stack

_REPO_ROOT = Path(__file__).resolve().parents[2]
_PYTHON_ANIMATED_SOURCES = (
    _REPO_ROOT / "python" / "avui" / "widgets" / "progress_bar.py",
    _REPO_ROOT / "python" / "avui" / "widgets" / "label.py",
)
_CPP_ANIMATED_SOURCES = (
    _REPO_ROOT / "cpp" / "src" / "widgets" / "progress_bar.cpp",
    _REPO_ROOT / "cpp" / "src" / "widgets" / "label.cpp",
    _REPO_ROOT / "cpp" / "include" / "avui" / "widgets" / "progress_bar.hpp",
    _REPO_ROOT / "cpp" / "include" / "avui" / "widgets" / "label.hpp",
)

_FORBIDDEN_PYTHON_TOKENS = (
    "threading",
    "Thread(",
    "ThreadExecutor",
    "ThreadPool",
    "run_in_executor",
    "to_thread",
    "time.time",
    "time.monotonic",
    "perf_counter",
    "datetime",
    "date.today",
    "time.sleep",
    "time.gmtime",
    ".start(",
)
_FORBIDDEN_CPP_TOKENS = (
    "std::thread",
    "pthread",
    "std::chrono",
    "system_clock",
    "steady_clock",
    "clock_gettime",
    "gettimeofday",
)


def paint_row(widget: Widget, width: int) -> str:
    widget.measure(Size(width, 1))
    widget.arrange(Rect.from_xywh(0, 0, width, 1))
    canvas = Canvas(Size(width, 1))
    widget.paint(Painter(canvas, canvas.bounds))
    return "".join(canvas.cell(Point(x, 0)).grapheme for x in range(width))


def mounted_progress(
    *,
    reduced_motion: bool = False,
) -> tuple[ProgressBar, WidgetTree, RuntimeQueue, VirtualClock, Scheduler]:
    bar = ProgressBar(WidgetConfig("live-contract"))
    bar.set_indeterminate(True)
    queue = RuntimeQueue()
    clock = VirtualClock()
    scheduler = Scheduler(clock, queue)
    scheduler.set_reduced_motion(reduced_motion)
    tree = WidgetTree(WidgetTreeConfig(queue, scheduler=scheduler))
    tree.mount_root(bar)
    queue.drain()
    return bar, tree, queue, clock, scheduler


def mounted_label(
    *,
    reduced_motion: bool = False,
) -> tuple[Label, WidgetTree, RuntimeQueue, VirtualClock, Scheduler]:
    label = Label("marquee-contract-scrolling-text", id="live-contract")
    label.set_marquee(True)
    label.set_marquee_speed(10.0)
    queue = RuntimeQueue()
    clock = VirtualClock()
    scheduler = Scheduler(clock, queue)
    scheduler.set_reduced_motion(reduced_motion)
    tree = WidgetTree(WidgetTreeConfig(queue, scheduler=scheduler))
    tree.mount_root(label)
    queue.drain()
    return label, tree, queue, clock, scheduler


def _armed(widget: Widget) -> bool:
    return (
        widget.animation_armed
        if isinstance(widget, ProgressBar)
        else widget.marquee_armed
    )


def _phase(widget: Widget) -> int:
    return (
        widget.animation_phase
        if isinstance(widget, ProgressBar)
        else widget.marquee_offset
    )


def _leaves(group: BaseExceptionGroup) -> list[BaseException]:
    out: list[BaseException] = []
    for error in group.exceptions:
        if isinstance(error, BaseExceptionGroup):
            out.extend(_leaves(error))
        else:
            out.append(error)
    return out


# --- OBS-029: the six re-arm hooks and the arming gates ---


@pytest.mark.parametrize("factory", [mounted_progress, mounted_label])
def test_animation_arms_only_through_the_contract_gates(factory: Any) -> None:
    widget, tree, queue, _clock, scheduler = factory()
    assert _armed(widget)

    if isinstance(widget, ProgressBar):
        # Activity gate: a LOADING-presented bar never arms.
        widget.set_presentation_state(PresentationState.LOADING)
        assert not _armed(widget)
        widget.set_presentation_state(PresentationState.NORMAL)
        assert _armed(widget)
    else:
        # Activity gate: switching the marquee off disarms the label.
        widget.set_marquee(False)
        assert not _armed(widget)
        widget.set_marquee(True)
        assert _armed(widget)

    # on_suspend / on_resume re-arm (OBS-029 hooks 2/3).
    tree.suspend_all()
    queue.drain()
    assert not _armed(widget)
    tree.resume_all()
    queue.drain()
    assert _armed(widget)

    # on_reduced_motion_changed re-arms (OBS-029 hook 4).
    scheduler.set_reduced_motion(True)
    assert not _armed(widget) and scheduler.pending_count == 0
    scheduler.set_reduced_motion(False)
    assert _armed(widget)

    # on_unmount cancels (OBS-029 hook 5); on_mount re-arms (hook 1).
    assert tree.unmount(widget.identifier) is widget
    queue.drain()
    assert scheduler.pending_count == 0
    # Unmount begins disposal (lifecycle DISPOSING): one widget instance can
    # never be re-mounted, so the re-arm half of the hook pair is proven on
    # a fresh second widget mounted into the same tree.
    if isinstance(widget, ProgressBar):
        second: Widget = ProgressBar(WidgetConfig("live-contract-2"))
        assert isinstance(second, ProgressBar)
        second.set_indeterminate(True)
    else:
        second = Label("marquee-contract-2", id="live-contract-2")
        assert isinstance(second, Label)
        second.set_marquee(True)
        second.set_marquee_speed(10.0)
    tree.mount_root(second)
    queue.drain()
    assert _armed(second)
    assert not _armed(widget)


def test_unmounted_widget_never_arms_a_timer() -> None:
    bar = ProgressBar(WidgetConfig("never-mounted"))
    bar.set_indeterminate(True)
    label = Label("unmounted scrolling text", id="never-mounted")
    label.set_marquee(True)
    queue = RuntimeQueue()
    clock = VirtualClock()
    scheduler = Scheduler(clock, queue)
    assert scheduler.pending_count == 0
    # Arming requests before a tree mount find no scheduler: no timer.
    bar._update_animation_timer()
    label._update_marquee_timer()
    assert not bar.animation_armed and not label.marquee_armed


@pytest.mark.parametrize("factory", [mounted_progress, mounted_label])
def test_cancellation_is_idempotent_swap_to_none_and_rearmable(
    factory: Any,
) -> None:
    widget, tree, queue, _clock, scheduler = factory()
    cancel = (
        widget._cancel_animation_timer
        if isinstance(widget, ProgressBar)
        else widget._cancel_marquee_timer
    )
    cancel()
    cancel()  # idempotent: the second call sees the swapped-out zero handle.
    assert scheduler.pending_count == 0
    assert scheduler.cancel(0) is False  # unknown/zero ids stay no-ops.

    # Re-arm after cancellation goes through the same hook wiring.
    if isinstance(widget, ProgressBar):
        widget.set_indeterminate(False)
        widget.set_indeterminate(True)
        assert widget.animation_armed
    else:
        widget.set_marquee(False)
        widget.set_marquee(True)
        assert widget.marquee_armed
    assert tree.unmount(widget.identifier) is widget
    queue.drain()
    assert scheduler.pending_count == 0


@pytest.mark.parametrize("factory", [mounted_progress, mounted_label])
def test_tick_touches_only_bounded_phase_and_one_invalidation(
    factory: Any,
) -> None:
    widget, tree, queue, clock, scheduler = factory()
    widget.measure(Size(8, 1))
    widget.arrange(Rect.from_xywh(0, 0, 8, 1))
    interval = (
        100 if isinstance(widget, ProgressBar) else widget.marquee_interval_ms
    )
    assert _phase(widget) == 0

    invalidations: list[int] = []
    original = widget.mark_content_paint_invalidated

    def counting() -> None:
        invalidations.append(0)
        original()

    widget.mark_content_paint_invalidated = counting  # type: ignore[method-assign]
    clock.advance(interval)
    assert scheduler.run_due() == 1
    queue.drain()
    # The tick body touched exactly one bounded integer (phase += 1) and
    # fired exactly one content-paint invalidation.
    assert _phase(widget) == 1
    assert len(invalidations) == 1

    # A five-tick batch coalesces into one drained tick: each round posts a
    # timer message while the previous one is still pending, so the queue
    # merges them by coalesce key and the drain runs the tick body once.
    for _ in range(5):
        clock.advance(interval)
        assert scheduler.run_due() == 1
    assert queue.counters(Lane.TIMER).coalesced == 4
    queue.drain()
    assert _phase(widget) == 2
    assert len(invalidations) == 2  # the batch added exactly one more


@pytest.mark.parametrize("factory", [mounted_progress, mounted_label])
def test_destroyed_owner_tick_is_a_weakref_noop(factory: Any) -> None:
    widget, tree, queue, _clock, scheduler = factory()
    timer_handle = (
        widget._animation_timer
        if isinstance(widget, ProgressBar)
        else widget._marquee_timer
    )
    assert timer_handle != 0
    # The tick closure the scheduler holds references the owner weakly.
    tick = scheduler._timers[timer_handle].callback
    reference = weakref.ref(widget)
    assert tree.unmount(widget.identifier) is widget
    queue.drain()
    del widget
    gc.collect()
    assert reference() is None
    tick()  # a destroyed owner's tick is a no-op, never a resurrection.
    assert reference() is None
    assert scheduler.pending_count == 0


def test_progress_bar_dispose_collects_cancellation_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bar, tree, queue, _clock, _scheduler = mounted_progress()
    assert tree.unmount(bar.identifier) is bar
    queue.drain()

    boom = RuntimeError("cancel path failed")

    def failing_cancel() -> None:
        raise boom

    monkeypatch.setattr(bar, "_cancel_animation_timer", failing_cancel)
    # A single failing cancel path is re-raised bare by the widget's own
    # error-collecting on_dispose and wrapped once by tree.dispose.
    with pytest.raises(BaseExceptionGroup) as single:
        tree.dispose(bar)
    assert len(single.value.exceptions) == 1
    assert single.value.exceptions[0] is boom

    other, tree, queue, _clock, _scheduler = mounted_progress()
    assert tree.unmount(other.identifier) is other
    queue.drain()

    def also_failing_dispose(_widget: object) -> None:
        raise RuntimeError("base disposal failed")

    monkeypatch.setattr(other, "_cancel_animation_timer", failing_cancel)
    monkeypatch.setattr(Widget, "on_dispose", also_failing_dispose)
    # Two failures inside one on_dispose are collected into the widget's own
    # group, which tree.dispose then wraps: every failure survives as a leaf.
    with pytest.raises(BaseExceptionGroup) as collected:
        tree.dispose(other)
    leaves = _leaves(collected.value)
    assert {str(error) for error in leaves} == {
        "cancel path failed",
        "base disposal failed",
    }


def test_label_dispose_collects_cancellation_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    label, tree, queue, _clock, _scheduler = mounted_label()
    assert tree.unmount(label.identifier) is label
    queue.drain()

    boom = RuntimeError("marquee cancel failed")

    def failing_cancel() -> None:
        raise boom

    monkeypatch.setattr(label, "_cancel_marquee_timer", failing_cancel)
    with pytest.raises(BaseExceptionGroup) as single:
        tree.dispose(label)
    assert len(single.value.exceptions) == 1
    assert single.value.exceptions[0] is boom

    other, tree, queue, _clock, _scheduler = mounted_label()
    assert tree.unmount(other.identifier) is other
    queue.drain()

    def also_failing_dispose(_widget: object) -> None:
        raise RuntimeError("base disposal failed")

    monkeypatch.setattr(other, "_cancel_marquee_timer", failing_cancel)
    monkeypatch.setattr(Widget, "on_dispose", also_failing_dispose)
    with pytest.raises(BaseExceptionGroup) as collected:
        tree.dispose(other)
    leaves = _leaves(collected.value)
    assert {str(error) for error in leaves} == {
        "marquee cancel failed",
        "base disposal failed",
    }


def _run_contract_scenario() -> dict[str, object]:
    bar, tree, queue, clock, scheduler = mounted_progress()
    bar.measure(Size(8, 1))
    bar.arrange(Rect.from_xywh(0, 0, 8, 1))
    snapshot: dict[str, object] = {"frames": [], "phases": []}
    for _ in range(4):
        clock.advance(100)
        scheduler.run_due()
        queue.drain()
        snapshot["phases"].append(bar.animation_phase)
        snapshot["frames"].append(paint_row(bar, 8))
    tree.suspend_all()
    queue.drain()
    clock.advance(300)
    scheduler.run_due()
    queue.drain()
    snapshot["phases"].append(bar.animation_phase)
    snapshot["frames"].append(paint_row(bar, 8))
    tree.resume_all()
    queue.drain()
    clock.advance(100)
    scheduler.run_due()
    queue.drain()
    snapshot["phases"].append(bar.animation_phase)
    snapshot["frames"].append(paint_row(bar, 8))
    assert tree.unmount(bar.identifier) is bar
    queue.drain()
    snapshot["pending"] = scheduler.pending_count
    return snapshot


def test_contract_scenario_is_virtual_clock_deterministic() -> None:
    # Double-run identity (OBS-029/invariant 6): two fresh runs of the
    # same scenario under the injected clock produce identical output.
    assert _run_contract_scenario() == _run_contract_scenario()


def _mounted_in_pipeline(
    widget: Widget,
    queue: RuntimeQueue,
    scheduler: Scheduler,
    clock: VirtualClock,
) -> tuple[WidgetTree, FramePipeline]:
    backend = HeadlessBackend(HeadlessConfig(Size(24, 4)))
    backend.initialize()
    pipeline = FramePipeline(backend, clock)
    engine = LayoutEngine(LayoutEngineConfig(min_size=None))
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            pipeline=pipeline,
            layout_engine=engine,
        )
    )
    tree.mount_root(widget)
    queue.drain()
    return tree, pipeline


@pytest.mark.parametrize("kind", ["progress", "label"])
def test_tick_batch_renders_one_damaged_frame(kind: str) -> None:
    queue = RuntimeQueue()
    clock = VirtualClock()
    scheduler = Scheduler(clock, queue)
    if kind == "progress":
        widget: Widget = ProgressBar(WidgetConfig("frame-stats"))
        assert isinstance(widget, ProgressBar)
        widget.set_indeterminate(True)
        interval = 100
    else:
        widget = Label("frame-stats-scrolling-marquee-text", id="frame-stats")
        assert isinstance(widget, Label)
        widget.set_marquee(True)
        widget.set_marquee_speed(10.0)
        interval = widget.marquee_interval_ms
    tree, pipeline = _mounted_in_pipeline(widget, queue, scheduler, clock)
    first = pipeline.render_frame()
    assert first is not None and first.commit_succeeded

    for _ in range(5):
        clock.advance(interval)
        assert scheduler.run_due() == 1
    assert queue.counters(Lane.TIMER).coalesced == 4
    queue.drain()
    batch = pipeline.render_frame()
    assert batch is not None
    # One damaged frame per tick batch: five timer firings coalesced into
    # one drained tick, so the committed frame carries exactly one damage
    # rectangle — the animated row — regardless of the batch size.
    assert batch.damage_rects == 1
    assert batch.damaged_area >= 24

    for _ in range(3):
        clock.advance(interval)
        assert scheduler.run_due() == 1
    queue.drain()
    again = pipeline.render_frame()
    assert again is not None and again.damage_rects == 1


# --- OBS-030: no threads, no wall clocks, queue-driven off-writer refresh ---


def test_animated_widget_sources_never_reference_threads_or_wall_clocks() -> None:
    for path in _PYTHON_ANIMATED_SOURCES:
        source = path.read_text(encoding="utf-8")
        for token in _FORBIDDEN_PYTHON_TOKENS:
            assert token not in source, f"{path.name} mentions {token!r}"
    for path in _CPP_ANIMATED_SOURCES:
        source = path.read_text(encoding="utf-8")
        for token in _FORBIDDEN_CPP_TOKENS:
            assert token not in source, f"{path.name} mentions {token!r}"


@pytest.mark.parametrize("factory", [mounted_progress, mounted_label])
def test_getters_and_paint_never_read_a_clock_or_schedule(factory: Any) -> None:
    widget, _tree, _queue, clock, scheduler = factory()
    widget.measure(Size(8, 1))
    widget.arrange(Rect.from_xywh(0, 0, 8, 1))
    pending_before = scheduler.pending_count
    if isinstance(widget, ProgressBar):
        first = (
            widget.animation_phase,
            widget.animation_armed,
            widget.formatted_value(),
            widget.accessible_value_text(),
            paint_row(widget, 8),
        )
        second = (
            widget.animation_phase,
            widget.animation_armed,
            widget.formatted_value(),
            widget.accessible_value_text(),
            paint_row(widget, 8),
        )
    else:
        first = (
            widget.marquee_offset,
            widget.marquee_armed,
            widget.display_text(),
            widget.text,
            paint_row(widget, 8),
        )
        second = (
            widget.marquee_offset,
            widget.marquee_armed,
            widget.display_text(),
            widget.text,
            paint_row(widget, 8),
        )
    assert first == second  # pure getters and paint: identical re-reads
    assert clock.now_ms == 0  # the injected clock was never consumed
    assert scheduler.pending_count == pending_before  # no new timers armed


@pytest.mark.asyncio
async def test_off_writer_refresh_routes_through_post_to_ui_only() -> None:
    app = Application(id="live-contract-bridge", backend=HeadlessBackend())
    bar = ProgressBar(WidgetConfig("bridged-bar"))
    bar.set_indeterminate(True)
    app.set_root(Stack(bar, id="bridge-root"))
    running = asyncio.create_task(app.run_until_stopped())
    while app.state is AppState.CREATED:
        await asyncio.sleep(0)
    assert app.state is AppState.RUNNING
    runtime = app._runtime
    queue = runtime.queue
    scheduler = runtime.scheduler
    assert bar.animation_armed
    pending_before = scheduler.pending_count
    accepted_before = queue.counters(Lane.INTERNAL).accepted
    writer_thread = get_ident()
    seen_writer_threads: list[int] = []

    def refresh_on_writer() -> None:
        seen_writer_threads.append(get_ident())
        bar.set_value(40.0)
        bar.mark_content_paint_invalidated()

    direct_errors: list[BaseException] = []

    def work_off_writer() -> None:
        try:
            bar.set_value(40.0)  # direct off-writer mutation is rejected
        except BaseException as error:
            direct_errors.append(error)
        runtime.foreign_threads.post_to_ui(refresh_on_writer)

    worker = Thread(target=work_off_writer)
    worker.start()
    worker.join()
    assert len(direct_errors) == 1
    assert isinstance(direct_errors[0], WriterContextError)
    assert direct_errors[0].code == "runtime.writer_context_violation"
    # The off-writer refresh never touched the animation timer.
    assert bar.animation_armed and scheduler.pending_count == pending_before

    # The posted refresh lands only on the writer, via the bounded queue.
    for _ in range(8):
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    assert queue.counters(Lane.INTERNAL).accepted > accepted_before
    assert bar.value == 40.0
    assert seen_writer_threads and all(
        thread == writer_thread for thread in seen_writer_threads
    )
    app.stop(reason="live region contract complete")
    assert await asyncio.wait_for(running, timeout=2) == 0
