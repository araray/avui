"""AVUI boot cinematic — a scheduler-driven system startup, on virtual time.

The animation showpiece of the example gallery: one full-width boot
screen composed from the spinner catalog, determinate ProgressBar gauges,
and a tail-following TextView boot log. Every moving part is driven by the
runtime scheduler over a ``VirtualClock`` — one ``call_every`` boot tick
plus one ``call_at`` late-device event — so the filmstrip below is
byte-identical on every host, never wall-clock, never random:

* the spinner grid cycles all ten builtin catalog entries through
  ``default_spinner_registry`` (``frame_at`` per tick);
* three gauges fill 0→100% in integer steps via ``set_value`` per tick;
* the boot log streams typewriter-style through ``append_bytes`` /
  ``finish_stream`` while ``follow`` keeps the tail pinned;
* the StatusBar carries an animated LOADING field (its own catalog
  spinner, OBS-023) and a virtual-clock phase field.

The printed filmstrip captures four frames — boot t=0, a mid-animation
frame, the settled t=1200 frame, and one final reduced-motion frame: the
scheduler's accessibility preference freezes the catalog to each spinner's
first frame and the already-settled screen stays static (A11Y-006).

Run it:

    PYTHONPATH=python python examples/python/boot_cinematic.py

The headless run is byte-deterministic and its stdout is the golden
fixture ``examples/fixtures/boot-cinematic-frame.txt`` that the C++
twin ``./build/cpp/avui-example-boot-cinematic`` compares itself
against byte-for-byte. Pass ``--live`` to watch the same boot sequence
animate on the real terminal through ``AnsiVtBackend``; both stdin and
stdout must be terminals.
"""

from __future__ import annotations

import argparse
import sys

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Size
from avui.layout import Axis, DockEdge, LayoutEngine, LayoutEngineConfig, Length
from avui.render import FramePipeline
from avui.runtime import Application, VirtualClock
from avui.style import StyleEngine, builtin_theme_names, load_builtin_theme
from avui.widget import Widget, WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import (
    Dock,
    Frame,
    Label,
    LabelAlign,
    ProgressBar,
    SplitPane,
    Stack,
    StatusBar,
    TextView,
    default_spinner_registry,
)

TITLE = "AVUI boot cinematic — one virtual clock, ten spinners, three gauges"
APP_ID = "avui-boot-cinematic"
ADDRESS_PREFIX = "avui://app/avui-boot-cinematic/view/main/widget/"

SCREEN = Size(120, 30)

# One boot tick every 100 ms of virtual time; the sequence settles at
# t=1200 (12 ticks), and the reduced-motion frame is captured at t=1300.
TICK_MS = 100
TOTAL_TICKS = 12
LATE_DEVICE_MS = 1100
REDUCED_MOTION_EXTRA_MS = 100

# The boot log script streams typewriter-style over the first STREAM_TICKS
# ticks; the late udev line is a one-shot call_at event at t=1100.
STREAM_TICKS = 10
BOOT_SCRIPT = "\n".join(
    (
        "[  0.000] avui: kernel handoff accepted",
        "[  0.100] avui: scheduler tick armed (100 ms)",
        "[  0.200] core: layout engine online",
        "[  0.300] core: widget tree mounted",
        "[  0.400] disk: root filesystem checked",
        "[  0.500] disk: 3 volumes replayed",
        "[  0.600] net:   loopback carrier up",
        "[  0.700] net:   link-local addresses set",
        "[  0.800] avui: spinner catalog registered",
        "[  0.900] avui: progress gauges attached",
        "[  1.000] avui: boot log streaming",
    )
)
LATE_DEVICE_LINE = "\n[  1.100] late:  udev replay finished"

GAUGE_LABELS = ("kernel", "services", "login")


class Scene:
    """The composed boot document plus the widget handles the driver animates."""

    def __init__(self) -> None:
        self.root, self.spinner_view, self.bars, self.log_view, self.status = (
            self._compose()
        )

    def _compose(self):
        root = Dock(WidgetConfig("root"))
        title = Label(WidgetConfig("title"))
        title.set_text(TITLE)
        title.set_align(LabelAlign.CENTER)

        # --- spinner grid: every builtin catalog entry, one line each -----
        spinner_view = TextView(WidgetConfig("spinner-view"))
        spinners_frame = _framed(
            "spinners",
            "Spinners — builtin catalog",
            spinner_view,
            "registry frame_at · call_every(100 ms)",
        )

        # --- gauges: three determinate bars filling 0-100 --------------
        gauges = Stack(WidgetConfig("gauges"), Axis.VERTICAL)
        gauges.set_tracks([Length.cells(1)] * len(GAUGE_LABELS))
        bars = []
        for index, name in enumerate(GAUGE_LABELS):
            bar = ProgressBar(WidgetConfig(f"gauge-{name}"))
            bar.set_range(0, 100)
            bar.set_value(0)
            bar.set_label(name)
            gauges.add_child(bar)
            bars.append(bar)
        gauges_frame = _framed(
            "gauges-frame", "Boot progress — gauges 0-100", gauges
        )

        # --- boot log: typewriter stream with a pinned tail -----------
        log_view = TextView(WidgetConfig("boot-log"))
        log_view.set_follow(True)
        log_frame = _framed(
            "log-frame",
            "Boot log — typewriter stream",
            log_view,
            "append_bytes · follow tail",
        )

        right = SplitPane(WidgetConfig("right"), Axis.VERTICAL)
        right.set_weights([1, 2])
        right.add_child(gauges_frame)
        right.add_child(log_frame)

        workspace = SplitPane(WidgetConfig("workspace"), Axis.HORIZONTAL)
        workspace.set_weights([2, 3])
        workspace.set_minima([24, 40])
        workspace.add_child(spinners_frame)
        workspace.add_child(right)

        status = StatusBar(WidgetConfig("status"))
        status.set_fields(
            [
                {"id": "phase", "text": "boot t=0ms", "width": "auto"},
                {
                    "id": "probe",
                    "text": "probing devices",
                    "width": "flex",
                    "state": "loading",
                },
                {
                    "id": "clock",
                    "text": "virtual clock",
                    "width": "auto",
                    "align": "right",
                },
            ]
        )
        status.set_animated_loading(True)
        status.set_spinner("dots")

        root.set_edges([DockEdge.TOP, DockEdge.FILL, DockEdge.BOTTOM])
        root.set_extents([Length.cells(1), Length.fill(), Length.cells(1)])
        root.add_child(title)
        root.add_child(workspace)
        root.add_child(status)
        return root, spinner_view, tuple(bars), log_view, status


def _framed(
    identifier: str,
    frame_title: str,
    child: Widget,
    footer: str = "",
) -> Frame:
    frame = Frame(WidgetConfig(identifier))
    frame.set_title(frame_title)
    if footer:
        frame.set_footer(footer)
    frame.set_padding(1)
    frame.add_child(child)
    return frame


class BootSequence:
    """Scheduler-driven boot animation over the application's virtual clock.

    One ``call_every`` tick advances the gauges, the spinner grid, the
    typewriter log, and the status phase field; one ``call_at`` one-shot
    delivers the late udev line. Under the scheduler's reduced-motion
    preference the catalog freezes to each spinner's first frame and
    nothing else advances.
    """

    def __init__(self, application: Application, scene: Scene) -> None:
        self._application = application
        self._scene = scene
        self._registry = default_spinner_registry()
        self._names = self._registry.names
        self._tick_count = 0
        self._stream_cursor = 0
        self._stream_total = len(BOOT_SCRIPT)
        self._stream_chunk = self._stream_total // STREAM_TICKS
        self._refresh_spinners(0)
        self._tick_timer = application.scheduler.call_every(TICK_MS, self._on_tick)
        self._late_timer = application.scheduler.call_at(
            LATE_DEVICE_MS, self._on_late_device_scan
        )

    @property
    def tick_count(self) -> int:
        return self._tick_count

    def _refresh_spinners(self, phase: int) -> None:
        lines = []
        for name in self._names:
            frame = self._registry.frame_at(name, phase)
            lines.append(f"{name:<20} {frame}")
        self._scene.spinner_view.set_text("\n".join(lines))

    def _on_tick(self) -> None:
        if self._application.scheduler.reduced_motion:
            # Reduced motion (A11Y-006): freeze the catalog at each
            # spinner's first frame; the settled screen stays static.
            self._refresh_spinners(0)
            return
        self._tick_count += 1
        tick = self._tick_count
        for bar in self._scene.bars:
            bar.set_value(tick * 100 // TOTAL_TICKS)
        self._stream_tick(tick)
        self._refresh_spinners(tick)
        self._scene.status.set_field_text("phase", f"boot t={tick * TICK_MS}ms")

    def _stream_tick(self, tick: int) -> None:
        if self._stream_cursor >= self._stream_total:
            return
        finish = tick >= STREAM_TICKS
        end = (
            self._stream_total
            if finish
            else min(
                self._stream_total,
                self._stream_cursor + self._stream_chunk,
            )
        )
        self._scene.log_view.append_bytes(
            BOOT_SCRIPT[self._stream_cursor : end]
        )
        self._stream_cursor = end
        if end >= self._stream_total:
            self._scene.log_view.finish_stream()

    def _on_late_device_scan(self) -> None:
        self._scene.log_view.append_bytes(LATE_DEVICE_LINE)
        self._scene.log_view.finish_stream()


def run_headless() -> None:
    clock = VirtualClock()
    application = Application(APP_ID, clock)
    backend = HeadlessBackend(HeadlessConfig(SCREEN))
    backend.initialize()
    pipeline = FramePipeline(backend, application.clock)
    engine = StyleEngine(
        load_builtin_theme(builtin_theme_names()[0]), backend.capabilities
    )
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            pipeline=pipeline,
            style_engine=engine,
            layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
            scheduler=application.scheduler,
            address_prefix=ADDRESS_PREFIX,
        )
    )
    scene = Scene()
    tree.mount_root(scene.root)
    application.drain(4096)
    BootSequence(application, scene)
    application.drain(4096)

    sections: list[str] = []

    def capture(label: str) -> None:
        frame = pipeline.render_frame()
        if frame is None or not frame.commit_succeeded:
            raise RuntimeError(
                f"boot cinematic frame did not commit at {label}"
            )
        sections.append(f"=== boot {label} ===\n{backend.plain_text()}")

    capture("t=0")
    for step in range(1, TOTAL_TICKS + 1):
        clock.advance(TICK_MS)
        application.drain(4096)
        moment = step * TICK_MS
        if moment in (TICK_MS * TOTAL_TICKS // 2, TICK_MS * TOTAL_TICKS):
            capture(f"t={moment}")

    application.scheduler.set_reduced_motion(True)
    clock.advance(REDUCED_MOTION_EXTRA_MS)
    application.drain(4096)
    capture(f"t={TOTAL_TICKS * TICK_MS + REDUCED_MOTION_EXTRA_MS} reduced-motion")

    backend.shutdown()
    sys.stdout.write(TITLE + "\n\n" + "\n\n".join(sections) + "\n")


def run_live() -> None:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("live=skipped reason=stdin-and-stdout-must-be-terminals")
        return
    from avui.backend import (
        AnsiVtBackend,
        AnsiVtConfig,
        make_posix_terminal_transport,
    )

    application = Application(APP_ID)
    backend = AnsiVtBackend(
        make_posix_terminal_transport(),
        AnsiVtConfig(),
        clock=application.clock,
        seq_source=application.next_sequence,
    )
    backend.initialize()
    pipeline = FramePipeline(backend, application.clock)
    engine = StyleEngine(
        load_builtin_theme(builtin_theme_names()[0]), backend.capabilities
    )
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            pipeline=pipeline,
            style_engine=engine,
            layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
            scheduler=application.scheduler,
            address_prefix=ADDRESS_PREFIX,
        )
    )
    scene = Scene()
    tree.mount_root(scene.root)
    application.drain(4096)
    boot = BootSequence(application, scene)

    for _step in range(TOTAL_TICKS + 1):
        backend.wait_for_event(TICK_MS)
        application.drain(4096)
        moment = boot.tick_count * TICK_MS
        if moment in (0, TICK_MS * TOTAL_TICKS // 2, TICK_MS * TOTAL_TICKS):
            frame = pipeline.render_frame()
            if frame is not None and frame.commit_succeeded:
                print(f"=== boot t={moment} ===")
                print(backend.plain_text())

    application.scheduler.set_reduced_motion(True)
    backend.wait_for_event(TICK_MS)
    application.drain(4096)
    frame = pipeline.render_frame()
    if frame is not None and frame.commit_succeeded:
        print("=== boot t=late reduced-motion ===")
        print(backend.plain_text())
    print("live: booted the cinematic on the real terminal; clean exit")
    backend.shutdown()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Render the deterministic scheduler-driven boot cinematic."
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="animate the boot on the real terminal (needs a TTY)",
    )
    arguments = parser.parse_args()
    if arguments.live:
        run_live()
        return
    run_headless()


if __name__ == "__main__":
    main()
