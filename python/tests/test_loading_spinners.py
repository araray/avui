"""Spinner-backed LOADING surfaces (AVUI-OBS-022/023/024, AVUI-WID-056).

Coverage for the registered spinner catalog, the animated LOADING
placeholder, the StatusBar busy field, and the container `loading`
overlay: registry bounds and duplicate/capacity rejection, static default
byte-parity, scheduler-tick-driven advance, reduced-motion static frames,
monochrome distinguishability, the a11y announced key, overflow
invariance against a non-animated twin, input non-interference, no new
spinner widget family, and the shared cross-runtime golden
tests/golden/display-lists/r5_loading_spinners.jsonl (AVUI-TEST-035
parity with cpp/tests/golden/test_golden_r5_loading.cpp).
"""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from avui.backend import (
    CapabilityProfile,
    ColorLevel,
    HeadlessBackend,
    HeadlessConfig,
)
from avui.commands import CommandRegistry
from avui.core import Point, Rect, Size
from avui.data import TransformRegistry
from avui.events import EventRouter, hit_test
from avui.focus import FocusManager
from avui.layout import Axis, LayoutEngine, LayoutEngineConfig, Length
from avui.render import Canvas, Color, FramePipeline, Painter
from avui.runtime import (
    Application,
    EventEmitter,
    RuntimeQueue,
    Scheduler,
    VirtualClock,
)
from avui.style import ColorRef, StyleEngine, StylePatch, Theme, compile_theme
from avui.tags import TagIndex
from avui.widget import (
    LOADING_PLACEHOLDER,
    SPINNER_TICK_MS,
    PresentationState,
    PropertyError,
    WidgetConfig,
    WidgetRegistry,
    WidgetTree,
    WidgetTreeConfig,
)
from avui.widgets import (
    DEFAULT_SPINNER_NAME,
    MAX_SPINNER_NAMES,
    Button,
    Label,
    Stack,
    StatusBar,
    TextView,
    default_spinner_registry,
    register_baseline_widgets,
    register_status_surface_widgets,
)
from avui.widgets.builtins import (
    register_agent_profile_widgets,
    register_canvas_widgets,
    register_choice_surface_widgets,
    register_dialog_widgets,
    register_flex_grid_widgets,
    register_form_control_widgets,
    register_frame_widgets,
    register_markdown_widgets,
    register_split_widgets,
    register_tabs_widgets,
    register_tree_widgets,
)
from avui.widgets.spinner_catalog import (
    MAX_SPINNER_FRAMES,
    MAX_SPINNER_FRAME_BYTES,
    SpinnerRegistry,
    SpinnerSpec,
)

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = ROOT / "tests/golden/display-lists/r5_loading_spinners.jsonl"

_DOTS = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
_BUILT_IN_COUNT = 10


def _caps() -> CapabilityProfile:
    profile = CapabilityProfile()
    return replace(
        profile,
        color=replace(profile.color, level=ColorLevel.TRUECOLOR),
        unicode=replace(profile.unicode, utf8=True),
    )


def _mounted(
    widget, *, reduced_motion: bool = False
) -> tuple[WidgetTree, RuntimeQueue, VirtualClock, Scheduler]:
    queue = RuntimeQueue()
    clock = VirtualClock()
    scheduler = Scheduler(clock, queue)
    scheduler.set_reduced_motion(reduced_motion)
    tree = WidgetTree(WidgetTreeConfig(queue, scheduler=scheduler))
    tree.mount_root(widget)
    queue.drain()
    return tree, queue, clock, scheduler


def _paint_row(widget, width: int, height: int = 1, row: int = 0) -> str:
    widget.measure(Size(width, height))
    widget.arrange(Rect.from_xywh(0, 0, width, height))
    canvas = Canvas(Size(width, height))
    widget.paint(Painter(canvas, canvas.bounds))
    return "".join(
        canvas.cell(Point(x, row)).grapheme for x in range(width)
    )


def _register_everything(registry: WidgetRegistry) -> None:
    for group in (
        register_baseline_widgets,
        register_form_control_widgets,
        register_tree_widgets,
        register_markdown_widgets,
        register_choice_surface_widgets,
        register_dialog_widgets,
        register_status_surface_widgets,
        register_canvas_widgets,
        register_flex_grid_widgets,
        register_frame_widgets,
        register_tabs_widgets,
        register_split_widgets,
        register_agent_profile_widgets,
    ):
        result = group(registry)
        assert result.ok, result.diagnostic


# -- OBS-022/WID-056: the catalog ------------------------------------------


def test_spinner_catalog_is_bounded_closed_and_monochrome_distinguishable() -> None:
    registry = default_spinner_registry()
    names = registry.names
    assert len(names) == _BUILT_IN_COUNT
    assert names[0] == DEFAULT_SPINNER_NAME == "dots"
    assert "bouncingBar" in names and "toggle" in names

    for name in names:
        spec = registry.lookup(name)
        assert spec is not None
        assert 1 <= len(spec.frames) <= MAX_SPINNER_FRAMES
        # Monochrome distinguishability: every mood cycles at least two
        # distinct non-empty glyphs, so advance is visible without color.
        assert len(set(spec.frames)) >= 2
        for frame in spec.frames:
            assert frame
            assert len(frame.encode("utf-8")) <= MAX_SPINNER_FRAME_BYTES
        assert 1 <= spec.interval_frames <= 16
        cycle = len(spec.frames) * spec.interval_frames
        seen = {registry.frame_at(name, phase) for phase in range(cycle)}
        assert seen == set(spec.frames)

    # Stride: `line` holds each glyph for two ticks.
    assert registry.frame_at("line", 0) == "|"
    assert registry.frame_at("line", 1) == "|"
    assert registry.frame_at("line", 2) == "/"
    assert registry.frame_at("line", 4) == "-"
    assert registry.frame_at("line", 6) == "\\"
    assert registry.frame_at("line", 7) == "\\"
    assert registry.frame_at("line", 8) == "|"
    # Dots advance every tick and wrap at the cycle bound.
    dots_cycle = [registry.frame_at("dots", phase) for phase in range(12)]
    assert dots_cycle[:10] == list(_DOTS)
    assert dots_cycle[10] == _DOTS[0]
    assert dots_cycle[11] == _DOTS[1]

    # Unknown names degrade (no raise, no hang): render-time lookups
    # return None so callers fall back to the static placeholder.
    assert registry.lookup("nope") is None
    assert registry.frame_at("nope", 3) is None
    with pytest.raises(Exception, match="string"):
        registry.lookup(41)  # type: ignore[arg-type]


def test_spinner_registry_rejects_out_of_bounds_and_duplicates() -> None:
    registry = default_spinner_registry()

    fresh = SpinnerSpec("fresh", ("a", "b"), 1)
    assert registry.register(fresh).ok
    # An identical re-registration is idempotent; a conflicting spec with
    # a taken name is refused with a diagnostic, never a raise.
    assert registry.register(fresh).ok
    conflict = SpinnerSpec("fresh", ("z",), 1)
    refused = registry.register(conflict)
    assert not refused.ok and "duplicate" in refused.diagnostic

    for bad, fragment in (
        (SpinnerSpec("gap", (), 1), "1 to"),
        (SpinnerSpec("gap", tuple("x" * 17), 1), "1 to"),
        (SpinnerSpec("gap", ("",), 1), "non-empty"),
        (SpinnerSpec("gap", ("x" * 257,), 1), "exceed"),
        (SpinnerSpec("g" * 65, ("x",), 1), "exceed"),
        (SpinnerSpec("gap", ("x",), 0), "integer in"),
        (SpinnerSpec("gap", ("x",), 17), "integer in"),
    ):
        result = registry.register(bad)
        assert not result.ok, bad.name
        assert fragment in result.diagnostic, (bad, result.diagnostic)

    # Capacity: a fresh registry accepts exactly MAX_SPINNER_NAMES and
    # refuses the 65th.
    bounded = SpinnerRegistry()
    for index in range(MAX_SPINNER_NAMES):
        ok = bounded.register(SpinnerSpec(f"s{index}", ("x", "y"), 1))
        assert ok.ok, index
    extra = bounded.register(SpinnerSpec("s65", ("x", "y"), 1))
    assert not extra.ok and str(MAX_SPINNER_NAMES) in extra.diagnostic


# -- OBS-022: the animated LOADING placeholder --------------------------------


def test_default_loading_placeholder_is_static_and_byte_identical() -> None:
    view = TextView(WidgetConfig("notes"))
    assert view.animated_loading is False
    assert view.spinner == DEFAULT_SPINNER_NAME
    assert view.set_presentation_state(PresentationState.LOADING)
    assert view._loading_frame() is None

    # The default configuration renders the shipped static placeholder
    # byte-for-byte: no frame prefix, no tick, no timer.
    row = _paint_row(view, 16)
    assert row == LOADING_PLACEHOLDER + " " * (
        16 - len(LOADING_PLACEHOLDER)
    )
    assert view.presentation.placeholder_text() == LOADING_PLACEHOLDER
    canvas = Canvas(Size(16, 1))
    view.paint(Painter(canvas, canvas.bounds))
    second = Canvas(Size(16, 1))
    view.paint(Painter(second, second.bounds))
    assert canvas == second

    view.set_animated_loading(True)
    assert view._loading_frame() == _DOTS[0]
    row = _paint_row(view, 16)
    assert row.startswith(_DOTS[0]) and LOADING_PLACEHOLDER not in row


def test_animated_loading_advances_only_on_scoped_scheduler_ticks() -> None:
    view = TextView(WidgetConfig("notes"))
    view.set_animated_loading(True)
    view.set_presentation_state(PresentationState.LOADING)
    tree, queue, clock, scheduler = _mounted(view)

    assert view.loading_armed and view.loading_phase == 0
    assert _paint_row(view, 16).startswith(_DOTS[0])

    # Rendering again without a tick changes nothing.
    assert _paint_row(view, 16) == _paint_row(view, 16)

    for expected in _DOTS[1:]:
        clock.advance(SPINNER_TICK_MS)
        assert scheduler.run_due() == 1
        queue.drain()
        assert view.loading_phase == _DOTS.index(expected)
        assert _paint_row(view, 16).startswith(expected)

    clock.advance(SPINNER_TICK_MS)
    assert scheduler.run_due() == 1
    queue.drain()
    assert view.loading_phase == 0  # wrapped at 10 frames x 1 interval
    assert _paint_row(view, 16).startswith(_DOTS[0])

    # Opting out cancels the timer and resets the phase.
    assert view.set_animated_loading(False)
    assert not view.loading_armed
    assert view.loading_phase == 0
    assert _paint_row(view, 16).startswith(LOADING_PLACEHOLDER)

    # Suspending stops the ticks; resuming re-arms them.
    assert view.set_animated_loading(True)
    queue.drain()
    assert view.loading_armed
    tree.suspend_all()
    queue.drain()
    assert not view.loading_armed
    tree.resume_all()
    queue.drain()
    assert view.loading_armed


def test_reduced_motion_renders_frame_zero_statically_all_sites() -> None:
    # Site 1: the DataWidget placeholder slot.
    view = TextView(WidgetConfig("notes"))
    view.set_animated_loading(True)
    view.set_presentation_state(PresentationState.LOADING)
    tree, queue, clock, scheduler = _mounted(view, reduced_motion=True)
    assert not view.loading_armed
    for _ in range(3):
        clock.advance(SPINNER_TICK_MS)
        scheduler.run_due()
        queue.drain()
    assert view.loading_phase == 0
    assert view._loading_frame() == _DOTS[0]
    assert _paint_row(view, 16).startswith(_DOTS[0])

    # A mid-animation edge self-heals: the timer cancels and frame 0
    # renders statically again.
    scheduler.set_reduced_motion(False)
    queue.drain()
    assert view.loading_armed
    clock.advance(SPINNER_TICK_MS)
    scheduler.run_due()
    queue.drain()
    clock.advance(SPINNER_TICK_MS)
    scheduler.run_due()
    queue.drain()
    assert view.loading_phase == 2
    scheduler.set_reduced_motion(True)
    queue.drain()
    assert not view.loading_armed
    assert view._loading_frame() == _DOTS[0]

    # Site 2: the StatusBar busy field.
    status = StatusBar(WidgetConfig("status"))
    status.set_fields([{"id": "busy", "text": "Sync", "state": "loading"}])
    status.set_animated_loading(True)
    _mounted(status, reduced_motion=True)
    assert _paint_row(status, 24).startswith(f"{_DOTS[0]} Sync")

    # Site 3: the container overlay.
    box = Stack(WidgetConfig("busy-box"))
    box.set_loading(True)
    content = Label(WidgetConfig("content"))
    content.set_text("Ready")
    box.add_child(content)
    _mounted(box, reduced_motion=True)
    box.measure(Size(24, 3))
    box.arrange(Rect.from_xywh(0, 0, 24, 3))
    canvas = Canvas(Size(24, 3))
    box.paint(Painter(canvas, canvas.bounds))
    painted = "".join(
        canvas.cell(Point(x, 0)).grapheme for x in range(24)
    )
    assert painted.startswith(f"{_DOTS[0]} {LOADING_PLACEHOLDER}")
    assert content.text == "Ready"


def test_unknown_spinner_degrades_to_the_static_placeholder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    view = TextView(WidgetConfig("notes"))
    assert view.set_spinner("bouncingBar")
    view.set_animated_loading(True)
    view.set_presentation_state(PresentationState.LOADING)
    tree, queue, _clock, _scheduler = _mounted(view)
    assert view.loading_armed

    import avui.widget.presentation as presentation

    monkeypatch.setattr(
        presentation, "_spinner_registry", lambda: SpinnerRegistry()
    )
    # The registry lookup now fails: the tick self-heals the timer shut
    # and the render degrades to the static placeholder, never a raise.
    view._loading_tick()
    queue.drain()
    assert not view.loading_armed
    assert view._loading_frame() is None
    assert _paint_row(view, 16).startswith(LOADING_PLACEHOLDER)


def test_unregistered_spinner_name_is_rejected_at_config_time() -> None:
    view = TextView(WidgetConfig("notes"))
    with pytest.raises(PropertyError, match="no registered spinner named"):
        view.set_spinner("never-registered")
    assert view.spinner == DEFAULT_SPINNER_NAME

    status = StatusBar(WidgetConfig("status"))
    with pytest.raises(PropertyError, match="status-bar.spinner"):
        status.set_spinner("never-registered")

    box = Stack(WidgetConfig("box"))
    with pytest.raises(PropertyError, match="container.spinner"):
        box.set_spinner("never-registered")


# -- AVUI-OBS-023: the StatusBar busy field --------------------------------------


def test_status_bar_busy_field_composes_frame_and_announces_loading() -> None:
    status = StatusBar(WidgetConfig("status"))
    assert status.set_fields(
        [
            {"id": "busy", "text": "Sync", "state": "loading"},
            {"id": "mode", "text": "ready"},
        ]
    )
    status.set_animated_loading(True)
    tree, queue, clock, scheduler = _mounted(status)

    # Field 0 is AUTO width (the static "loading…" measures 8 cells), the
    # separator follows the slot and field 1 ("ready") starts after it.
    widths = status.resolved_widths(24)
    assert widths[0] == 8
    row = _paint_row(status, 24)
    assert row[:8].startswith(f"{_DOTS[0]} Sync")
    assert row[9:14] == "ready"

    clock.advance(SPINNER_TICK_MS)
    scheduler.run_due()
    queue.drain()
    advanced = _paint_row(status, 24)
    assert advanced[:8].startswith(f"{_DOTS[1]} Sync")
    assert advanced[9:14] == "ready"

    inspected = status.inspect()
    fields = inspected["status_bar"]["fields"]
    # The display text stays the static placeholder — never the glyph.
    assert fields[0]["display"] == LOADING_PLACEHOLDER
    assert fields[0]["presentation_state"] == "loading"
    assert fields[1]["display"] == "ready"
    accessibility = inspected["accessibility"]
    assert accessibility["role"] == "status"
    announced = accessibility["fields"][0]["announced"]
    # The announcement is "loading" plus the field text — the frame
    # glyph never reaches the a11y tree.
    assert announced == "loading Sync"
    assert "announced" not in accessibility["fields"][1]

    # Default (non-animated) render keeps the shipped static text.
    plain = StatusBar(WidgetConfig("plain"))
    plain.set_fields([{"id": "busy", "text": "Sync", "state": "loading"}])
    assert _paint_row(plain, 24).startswith(LOADING_PLACEHOLDER)


def test_status_bar_widths_and_overflow_are_invariant_to_animation() -> None:
    fields = [
        {"id": "busy", "text": "Sync", "state": "loading", "width": 10},
        {
            "id": "tail",
            "text": "a very long trailing status message",
            "width": "flex",
        },
    ]
    twins: list[StatusBar] = []
    for animated in (False, True):
        status = StatusBar(WidgetConfig(f"status-{animated}"))
        status.set_fields(fields)
        if animated:
            status.set_animated_loading(True)
        _mounted(status)
        twins.append(status)

    static_bar, animated_bar = twins
    # Width resolution is computed from the static field text, so the two
    # bars allocate identical slots and measure identically.
    assert static_bar.resolved_widths(40) == animated_bar.resolved_widths(40)
    assert static_bar.measure(Size(40, 2)) == animated_bar.measure(Size(40, 2))

    static_row = _paint_row(static_bar, 40)
    animated_row = _paint_row(animated_bar, 40)
    # The separator and the non-LOADING field render byte-identically in
    # both twins… (slot 0-9 busy, separator at 10, tail from 11)
    assert static_row[10:] == animated_row[10:]
    # …while the busy slot alone carries the frame.
    assert static_row[:10].startswith(LOADING_PLACEHOLDER)
    assert animated_row[:10].startswith(_DOTS[0])


# -- WID-056: the container overlay -----------------------------------------


def test_container_overlay_covers_children_without_input_interference() -> None:
    queue = RuntimeQueue()
    clock = VirtualClock()
    scheduler = Scheduler(clock, queue)
    router_roots: list[Any] = []
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            router_roots_sink=lambda roots: router_roots.append(tuple(roots)),
        )
    )
    box = Stack(WidgetConfig("busy-box"))
    box.set_loading(True)
    action = Button(WidgetConfig("action"))
    action.set_text("Run")
    box.add_child(action)
    tree.mount_root(box)
    queue.drain()
    box.measure(Size(40, 3))
    box.arrange(Rect.from_xywh(0, 0, 40, 3))

    canvas = Canvas(Size(40, 3))
    box.paint(Painter(canvas, canvas.bounds))
    overlaid = "".join(
        canvas.cell(Point(x, 0)).grapheme for x in range(40)
    )
    # The overlay marker covers the live child row…
    assert overlaid.startswith(f"{_DOTS[0]} {LOADING_PLACEHOLDER}")

    # …but the children stay mounted and unmutated, and input at the
    # covered cell still reaches the child (the overlay is paint-only).
    assert len(box.children) == 1
    assert action.mounted and action.text == "Run"
    assert hit_test(router_roots[-1], Point(0, 0)).target is action

    # Default off: byte-identical to the pre-overlay render.
    assert box.set_loading(False)
    plain = Canvas(Size(40, 3))
    box.paint(Painter(plain, plain.bounds))
    restored = "".join(
        plain.cell(Point(x, 0)).grapheme for x in range(40)
    )
    assert "loading" not in restored
    assert restored.startswith("[Run]")


# -- AVUI-OBS-024: composition, no new family -------------------------------------


def test_busy_displays_compose_without_a_new_spinner_family() -> None:
    registry = WidgetRegistry()
    _register_everything(registry)
    names = registry.names
    # The three OBS-024 compositions are existing registered surfaces…
    assert "status-bar" in names
    assert "progress-bar" in names
    assert "stack" in names
    # …and no spinner widget family was minted for them.
    assert names
    assert not [name for name in names if "spinner" in name.lower()]


# -- shared cross-runtime golden (AVUI-TEST-035) -----------------------------


def _golden_stream() -> list[str]:
    """The five-frame busy-display scenario, rebuilt from scratch per call.

    Frames 1-4: the dots spinner at phases 0-3 across all three
    composition sites (StatusBar busy field, container overlay over a
    live child, DataWidget LOADING placeholder) at fixed virtual-clock
    ticks. Frame 5: the reduced-motion preference pins frame 0
    statically.
    """

    clock = VirtualClock()
    backend = HeadlessBackend(HeadlessConfig(size=Size(48, 8)))
    backend.initialize()
    application = Application("golden", clock)
    pipeline = FramePipeline(backend, clock)
    frames: list[str] = []
    pipeline.set_sequence_source(application.next_sequence)
    pipeline.set_frame_observer(
        lambda frame: frames.append(frame.serialize())
    )
    emitter = EventEmitter(application.next_sequence, clock, "backend:headless")

    theme = Theme(
        name="r5-loading-golden",
        version="1.0.0",
        defaults=StylePatch(fg=ColorRef(color=Color.rgb(210, 220, 230))),
    )
    compiled = compile_theme(theme)
    assert compiled.ok and compiled.theme is not None
    styles = StyleEngine(compiled.theme, _caps())
    layout_engine = LayoutEngine(LayoutEngineConfig(min_size=None))
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)

    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            scheduler=application.scheduler,
            tag_index=TagIndex(),
            style_engine=styles,
            pipeline=pipeline,
            layout_engine=layout_engine,
            address_prefix="avui://app/golden/view/main/widget/",
            command_registry=commands,
            focus_manager=focus,
            router=router,
            transform_registry=TransformRegistry.with_builtins(),
        )
    )

    panel = Stack(WidgetConfig("panel"))
    panel.set_axis(Axis.VERTICAL)
    panel.set_track(0, Length.cells(1))
    panel.set_track(1, Length.cells(3))
    panel.set_track(2, Length.cells(1))

    status = StatusBar(WidgetConfig("status"))
    assert status.set_fields(
        [{"id": "busy", "text": "Sync", "state": "loading", "width": 16}]
    )
    assert status.set_animated_loading(True)
    panel.add_child(status)

    box = Stack(WidgetConfig("busy-box"))
    assert box.set_loading(True)
    content = Label(WidgetConfig("content"))
    content.set_text("Ready")
    box.add_child(content)
    panel.add_child(box)

    notes = TextView(WidgetConfig("notes"))
    assert notes.set_animated_loading(True)
    assert notes.set_presentation_state(PresentationState.LOADING)
    panel.add_child(notes)

    tree.mount_root(panel)
    pipeline.set_style_engine(styles)
    pipeline.set_layout_root(panel.layout_node(), layout_engine)
    application.drain(128)

    # Frame 1: the initial commit at phase 0.
    metrics = pipeline.render_frame()
    assert metrics is not None and metrics.commit_succeeded
    tree.note_frame_committed()
    application.drain(128)

    # Frames 2-4: one spinner tick each; frame 5: reduced-motion static.
    steps = ((100, False), (100, False), (100, False), (34, True))
    for advance, reduce in steps:
        if reduce:
            application.scheduler.set_reduced_motion(True)
        clock.advance(advance)
        application.drain(128)
        metrics = pipeline.render_frame()
        assert metrics is not None and metrics.commit_succeeded
        tree.note_frame_committed()
        application.drain(128)
    return frames


def test_busy_display_golden_stream_is_stable() -> None:
    stream = "\n".join(_golden_stream()) + "\n"

    # The golden scenario uses `dots`, so each tick advances visibly.
    lines = stream.splitlines()
    assert len(lines) == 5
    for earlier, later in ((0, 1), (1, 2), (2, 3)):
        assert lines[earlier] != lines[later]
    # The reduced-motion frame pins the static frame-0 glyph.
    for glyph in _DOTS[1:4]:
        assert f'"g":"{glyph}"' not in lines[4]
    assert '"g":"⠋"' in lines[4]

    if os.environ.get("AVUI_UPDATE_GOLDEN") == "1":
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(stream, encoding="utf-8")
        return
    assert GOLDEN.exists(), (
        f"missing golden file {GOLDEN} (regenerate with AVUI_UPDATE_GOLDEN=1)"
    )
    assert GOLDEN.read_text(encoding="utf-8") == stream, (
        f"busy-display stream diverged from {GOLDEN} "
        f"(regenerate with AVUI_UPDATE_GOLDEN=1)"
    )


def test_busy_display_golden_scenario_is_restart_stable() -> None:
    # A from-scratch rebuild reproduces the stream byte-for-byte:
    # the spinner phase is per-widget state, never process-global.
    first = _golden_stream()
    second = _golden_stream()
    assert first == second
    assert len(first) == 5
