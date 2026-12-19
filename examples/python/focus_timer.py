"""AVUI focus timer — a pomodoro queue on the virtual clock.

The scheduler-driven example of the gallery: a work/break queue
(25:00 focus, 5:00 break, twice through) is armed once, and a
one-second ``Scheduler.call_every`` tick derives the whole display
from the clock — the remaining mm:ss countdown, the elapsed
``ProgressBar`` whose ``format_time`` transform prints "elapsed
00:15:00" over the fill, the session caption, and the keyed
``TableModel`` row statuses. Nothing accumulates: every value is a
pure function of ``clock.now_ms``, so the same tick drives the
headless fixture and the live terminal alike.

Three frames tell the story. "running" catches session 1 mid-focus
at 15:00 elapsed of 25:00. The clock then crosses the 25:00
deadline and the tick completes the session for real — the queue row
flips to done, the next row flips to running, a modal ``Dialog``
opens with ``DialogAction`` buttons, and three ``NotificationCenter``
cards stack over it; "completion" captures that overlay pile. The
stats view (registered alongside the timer view in the
``ViewRegistry``, mounted as a second presentation root) is then
activated atomically: the dialog is accepted and the cards
dismissed first, the retained state supplies "sessions completed"
and "focus minutes", and "stats" captures the switched-to view
with its goal ProgressBar.

Run it:

    PYTHONPATH=python python examples/python/focus_timer.py

The headless run is byte-deterministic (VirtualClock, integer-only
display math), and its stdout is the golden fixture
``examples/fixtures/focus-timer-frame.txt`` that the C++ twin
``./build/cpp/avui-example-focus-timer`` compares itself against
byte-for-byte. Pass ``--live`` to run the same story on the real
terminal through ``AnsiVtBackend``; the queue is compressed 100x
(about fifteen seconds of wall time) and both stdin and stdout must
be terminals.
"""

from __future__ import annotations

import argparse
import sys

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.commands import CommandRegistry
from avui.core import Size
from avui.data import ColumnMeta, MergePolicy, TableModel, TransformRegistry
from avui.events import EventRouter
from avui.focus import FocusManager
from avui.layout import Axis, DockEdge, LayoutEngine, LayoutEngineConfig, Length
from avui.render import Attr, FramePipeline, Style
from avui.runtime import Application, EventEmitter, VirtualClock
from avui.style import StyleEngine, load_builtin_theme
from avui.widget import WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import (
    Dialog,
    Dock,
    Frame,
    Label,
    LabelAlign,
    NotificationCenter,
    NotificationRequest,
    NotificationSeverity,
    ProgressBar,
    SplitPane,
    Stack,
    StatusBar,
    Table,
)

APP_ID = "avui-focus-timer"
HEADER = "AVUI focus timer — a pomodoro queue on the virtual clock"
TITLE_TEXT = "AVUI focus timer — pomodoro queue"
QUEUE = (("work", 1500), ("break", 300), ("work", 1500), ("break", 300))
RUNNING_AT_MS = 15 * 60 * 1000
COMPLETION_AT_MS = 25 * 60 * 1000 + 1000
GOAL_FOCUS_MINUTES = 100
LIVE_SCALE = 100
KEYS_HINT = "Space pause · Ctrl-N next · S stats · Ctrl-X quit"


def _mmss(seconds: int) -> str:
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


class FocusTimer:
    """Queue state plus the two-view scene; one tick derives all display."""

    def __init__(
        self,
        application: Application,
        backend,
        pipeline: FramePipeline,
        *,
        live_scale: int = 1,
    ) -> None:
        self.application = application
        self.clock = application.clock
        self.scale = live_scale

        emitter = EventEmitter(application.next_sequence, application.clock, APP_ID)
        commands = CommandRegistry(emitter)
        focus = FocusManager(emitter)
        router = EventRouter(emitter, commands)
        router.set_focus_manager(focus)

        self.tree = WidgetTree(
            WidgetTreeConfig(
                application.queue,
                pipeline=pipeline,
                layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
                style_engine=StyleEngine(
                    load_builtin_theme("avui-default"), backend.capabilities
                ),
                transform_registry=TransformRegistry.with_builtins(),
                scheduler=application.scheduler,
                command_registry=commands,
                focus_manager=focus,
                router=router,
            )
        )

        self._build_timer_view()
        self._build_stats_view()

        views = application.views
        views.add("timer", {"session": 1, "phase": "work"})
        views.add(
            "stats",
            {"sessions_completed": 0, "focus_minutes": 0, "break_minutes": 0},
        )
        views.activate("timer", "app start")
        self.tree.mount_view_root(
            self.timer_root,
            views.lifecycle_scope("timer"),
            f"avui://app/{APP_ID}/view/timer/widget/",
            active=True,
        )
        self.tree.mount_view_root(
            self.stats_root,
            views.lifecycle_scope("stats"),
            f"avui://app/{APP_ID}/view/stats/widget/",
            active=False,
        )

        # Queue state: armed once from the clock, then only re-armed inside
        # _complete. The tick never accumulates; it derives from now.
        self.index = 0
        self.completed = 0
        self.focus_seconds = 0
        self.break_seconds = 0
        now_ms = self.clock.now_ms
        self.started_ms = now_ms
        self.deadline_ms = now_ms + self._scaled_span_ms(QUEUE[0][1])

        application.scheduler.call_every(1000, self._tick)
        self.refresh(now_ms)
        application.drain(4096)

    def _scaled_span_ms(self, total_seconds: int) -> int:
        span_ms = total_seconds * 1000
        if self.scale > 1:
            span_ms //= self.scale
        return span_ms

    def _queue_rows(self, active_index: int) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = []
        for position, (kind, total_seconds) in enumerate(QUEUE):
            if position < active_index:
                status = "done"
            elif position == active_index:
                status = "running"
            else:
                status = "pending"
            rows.append(
                {
                    "session": position + 1,
                    "kind": kind,
                    "length": _mmss(total_seconds),
                    "status": status,
                }
            )
        return rows

    def _build_timer_view(self) -> None:
        self.countdown = Label(WidgetConfig("countdown"))
        self.countdown.set_align(LabelAlign.CENTER)
        self.countdown.set_instance_style(Style(attrs=Attr.BOLD))

        self.progress = ProgressBar(WidgetConfig("progress"))
        self.progress.set_label("elapsed")
        self.progress.set_formatter("format_time")

        self.caption = Label(WidgetConfig("caption"))
        self.caption.set_align(LabelAlign.CENTER)

        block = Stack(WidgetConfig("countdown-block"), Axis.VERTICAL)
        block.set_tracks([Length.cells(1)] * 3)
        block.add_child(self.countdown)
        block.add_child(self.progress)
        block.add_child(self.caption)

        body = Stack(WidgetConfig("timer-body"), Axis.VERTICAL)
        body.set_tracks([Length.fill(), Length.cells(3), Length.fill()])
        body.add_child(Label(WidgetConfig("timer-headspace")))
        body.add_child(block)
        body.add_child(Label(WidgetConfig("timer-tailspace")))

        timer_frame = Frame(WidgetConfig("timer-frame"))
        timer_frame.set_title("Focus — pomodoro countdown")
        timer_frame.set_padding(1)
        timer_frame.add_child(body)

        self.sessions = TableModel(
            "sessions",
            "session",
            (
                ColumnMeta("session", "int", "fixed(8)"),
                ColumnMeta("kind", "string", "fixed(6)"),
                ColumnMeta("length", "string", "fixed(7)"),
                ColumnMeta("status", "string", "fixed(9)"),
            ),
        )
        self.sessions.apply_merge(self._queue_rows(0), MergePolicy.REPLACE)
        sessions_table = Table(WidgetConfig("sessions-table"), self.sessions)
        sessions_body = Stack(WidgetConfig("sessions-body"), Axis.VERTICAL)
        sessions_body.set_tracks(
            [Length.fill(), Length.cells(5), Length.fill()]
        )
        sessions_body.add_child(Label(WidgetConfig("sessions-headspace")))
        sessions_body.add_child(sessions_table)
        sessions_body.add_child(Label(WidgetConfig("sessions-tailspace")))
        sessions_frame = Frame(WidgetConfig("sessions-frame"))
        sessions_frame.set_title("Sessions — keyed queue")
        sessions_frame.set_padding(1)
        sessions_frame.add_child(sessions_body)

        workspace = SplitPane(WidgetConfig("workspace"), Axis.HORIZONTAL)
        workspace.set_weights([3, 2])
        workspace.set_minima([66, 44])
        workspace.add_child(timer_frame)
        workspace.add_child(sessions_frame)

        self.status = StatusBar(WidgetConfig("status"))
        self.status.set_fields(
            [
                {"id": "view", "text": "timer", "width": "auto"},
                {"id": "session", "text": "", "width": "flex"},
                {
                    "id": "keys",
                    "text": KEYS_HINT,
                    "width": "auto",
                    "align": "right",
                },
            ]
        )

        title = Label(WidgetConfig("title"))
        title.set_text(TITLE_TEXT)
        title.set_align(LabelAlign.CENTER)

        root = Dock(WidgetConfig("timer-root"))
        root.set_edges([DockEdge.TOP, DockEdge.FILL, DockEdge.BOTTOM])
        root.set_extents([Length.cells(1), Length.fill(), Length.cells(1)])
        root.add_child(title)
        root.add_child(workspace)
        root.add_child(self.status)

        # Both surfaces measure 0x0 while idle and own their overlay roots,
        # so parking them here keeps the overlays inside the timer view.
        self.dialog = Dialog(WidgetConfig("completion-dialog"))
        self.dialog.set_title("Focus session complete")
        self.dialog.set_body(
            "Session 1 logged 25:00 of focus.\nStart the 5:00 break now?"
        )
        self.dialog.set_modal(True)
        self.dialog.set_actions(
            [
                {
                    "label": "Stop",
                    "command": "",
                    "role": "cancel",
                    "variant": "danger",
                },
                {
                    "label": "Skip",
                    "command": "",
                    "role": "ordinary",
                    "variant": "default",
                },
                {
                    "label": "Start",
                    "command": "",
                    "role": "default",
                    "variant": "primary",
                },
            ]
        )
        self.dialog.set_auto_open(False)
        root.add_child(self.dialog)

        self.center = NotificationCenter(WidgetConfig("notifications"))
        root.add_child(self.center)

        self.timer_root = root

    def _build_stats_view(self) -> None:
        self.stats_labels: dict[str, Label] = {}
        block = Stack(WidgetConfig("stats-block"), Axis.VERTICAL)
        block.set_tracks([Length.cells(1)] * 5)
        for key, text in (
            ("completed", "sessions completed: 0"),
            ("focus", "focus minutes: 0"),
            ("break", "break minutes: 0"),
            ("next", "next up: break 05:00"),
        ):
            label = Label(WidgetConfig(f"stats-{key}"))
            label.set_text(text)
            label.set_align(LabelAlign.CENTER)
            self.stats_labels[key] = label
            block.add_child(label)

        self.goal = ProgressBar(WidgetConfig("goal"))
        self.goal.set_label("focus today")
        self.goal.set_formatter("format_time")
        block.add_child(self.goal)

        body = Stack(WidgetConfig("stats-body"), Axis.VERTICAL)
        body.set_tracks([Length.fill(), Length.cells(5), Length.fill()])
        body.add_child(Label(WidgetConfig("stats-headspace")))
        body.add_child(block)
        body.add_child(Label(WidgetConfig("stats-tailspace")))

        frame = Frame(WidgetConfig("stats-frame"))
        frame.set_title("Stats — focus today")
        frame.set_padding(1)
        frame.add_child(body)

        self.stats_status = StatusBar(WidgetConfig("stats-status"))
        self.stats_status.set_fields(
            [
                {"id": "view", "text": "stats", "width": "auto"},
                {"id": "session", "text": "", "width": "flex"},
                {
                    "id": "keys",
                    "text": KEYS_HINT,
                    "width": "auto",
                    "align": "right",
                },
            ]
        )

        title = Label(WidgetConfig("stats-title"))
        title.set_text(TITLE_TEXT)
        title.set_align(LabelAlign.CENTER)

        root = Dock(WidgetConfig("stats-root"))
        root.set_edges([DockEdge.TOP, DockEdge.FILL, DockEdge.BOTTOM])
        root.set_extents([Length.cells(1), Length.fill(), Length.cells(1)])
        root.add_child(title)
        root.add_child(frame)
        root.add_child(self.stats_status)

        self.stats_root = root

    def refresh(self, now_ms: int) -> None:
        """Repaint every timer-view readout from the clock alone."""
        kind, total_seconds = QUEUE[self.index]
        span_ms = self.deadline_ms - self.started_ms
        remaining_ms = max(0, self.deadline_ms - now_ms)
        remaining_display = (
            total_seconds * remaining_ms * 2 + span_ms
        ) // (span_ms * 2)
        elapsed_display = total_seconds - remaining_display
        self.countdown.set_text(_mmss(remaining_display))
        self.progress.set_range(0, total_seconds * 1000)
        self.progress.set_value(elapsed_display * 1000)
        self.caption.set_text(
            f"{kind} · session {self.index + 1} of {len(QUEUE)}"
        )
        self.status.set_field_text(
            "session",
            f"session {self.index + 1}/{len(QUEUE)} · {kind}",
        )

    def refresh_stats(self) -> None:
        """Read the stats view's retained state back onto its widgets."""
        state = self.application.views.retained_state("stats")
        self.stats_labels["completed"].set_text(
            f"sessions completed: {state['sessions_completed']}"
        )
        self.stats_labels["focus"].set_text(
            f"focus minutes: {state['focus_minutes']}"
        )
        self.stats_labels["break"].set_text(
            f"break minutes: {state['break_minutes']}"
        )
        kind, total_seconds = QUEUE[self.index]
        self.stats_labels["next"].set_text(f"next up: {kind} {_mmss(total_seconds)}")
        self.goal.set_range(0, GOAL_FOCUS_MINUTES * 60 * 1000)
        self.goal.set_value(int(state["focus_minutes"]) * 60 * 1000)
        self.stats_status.set_field_text(
            "session",
            f"session {self.index + 1}/{len(QUEUE)} · {kind}",
        )

    def _tick(self) -> None:
        now_ms = self.clock.now_ms
        if now_ms >= self.deadline_ms:
            self._complete(now_ms)
        else:
            self.refresh(now_ms)

    def _complete(self, now_ms: int) -> None:
        kind, total_seconds = QUEUE[self.index]
        self.completed += 1
        if kind == "work":
            self.focus_seconds += total_seconds
        else:
            self.break_seconds += total_seconds
        self.index += 1
        next_kind, next_total = QUEUE[self.index]
        self.started_ms = now_ms
        self.deadline_ms = now_ms + self._scaled_span_ms(next_total)

        self.sessions.apply_merge(self._queue_rows(self.index), MergePolicy.REPLACE)

        views = self.application.views
        views.set_retained_state(
            "timer", {"session": self.index + 1, "phase": next_kind}
        )
        views.set_retained_state(
            "stats",
            {
                "sessions_completed": self.completed,
                "focus_minutes": self.focus_seconds // 60,
                "break_minutes": self.break_seconds // 60,
            },
        )

        self.dialog.open("")
        self.center.post(
            NotificationRequest(
                f"{_mmss(total_seconds)} of focus logged",
                severity=NotificationSeverity.SUCCESS,
                title=f"Session {self.completed} complete",
                duration_ms=0,
            )
        )
        self.center.post(
            NotificationRequest(
                f"Session {self.index + 1} armed: "
                f"{next_kind} {_mmss(next_total)}",
                severity=NotificationSeverity.INFO,
                title="Queue advanced",
                duration_ms=0,
            )
        )
        self.center.post(
            NotificationRequest(
                "Stretch before the break",
                severity=NotificationSeverity.WARNING,
                title="Posture check",
                duration_ms=0,
            )
        )
        self.refresh(now_ms)

    def switch_to_stats(self, reason: str) -> None:
        """Retire the overlays, then activate the stats presentation root."""
        self.dialog.accept("")
        self.center.dismiss_all("view switch")
        self.refresh_stats()
        views = self.application.views
        views.activate("stats", reason)
        self.tree.activate_view_root(
            "stats-root",
            views.lifecycle_scope("stats"),
            f"avui://app/{APP_ID}/view/stats/widget/",
        )


def _capture(pipeline: FramePipeline, backend, label: str) -> str:
    frame = pipeline.render_frame()
    if frame is None or not frame.commit_succeeded:
        raise RuntimeError(f"focus timer frame did not commit: {label}")
    return f"=== timer: {label} ===\n{backend.plain_text()}"


def run_headless() -> None:
    clock = VirtualClock()
    application = Application(APP_ID, clock)
    backend = HeadlessBackend(HeadlessConfig(Size(120, 30)))
    backend.initialize()
    pipeline = FramePipeline(backend, application.clock)
    timer = FocusTimer(application, backend, pipeline)

    blocks: list[str] = []

    clock.advance(RUNNING_AT_MS)
    application.drain(4096)
    blocks.append(_capture(pipeline, backend, "running"))

    clock.advance(COMPLETION_AT_MS - RUNNING_AT_MS)
    application.drain(4096)
    blocks.append(_capture(pipeline, backend, "completion"))

    timer.switch_to_stats("focus complete")
    clock.advance(1000)
    application.drain(4096)
    blocks.append(_capture(pipeline, backend, "stats"))

    backend.shutdown()
    sys.stdout.write(HEADER + "\n\n" + "\n\n".join(blocks) + "\n")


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
    timer = FocusTimer(application, backend, pipeline, live_scale=LIVE_SCALE)

    def wait_out(milliseconds: int) -> None:
        remaining = milliseconds
        while remaining > 0:
            chunk = min(200, remaining)
            backend.wait_for_event(chunk)
            application.drain(4096)
            pipeline.render_frame()
            remaining -= chunk

    # Same story, compressed 100x: about nine seconds to the mid-focus
    # frame, then across the completion boundary, then the view switch.
    wait_out(RUNNING_AT_MS // LIVE_SCALE)
    wait_out((COMPLETION_AT_MS - RUNNING_AT_MS) // LIVE_SCALE + 500)
    wait_out(1500)
    timer.switch_to_stats("focus complete")
    wait_out(1500)
    backend.shutdown()
    print("live: walked the pomodoro story on the real terminal; clean exit")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Render a pomodoro focus timer queue on the virtual clock."
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="run the same story on the real terminal (needs a TTY)",
    )
    arguments = parser.parse_args()
    if arguments.live:
        run_live()
        return
    run_headless()


if __name__ == "__main__":
    main()
