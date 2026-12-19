"""AVUI million rows — a one-million-row virtualized table.

The laziness showpiece of the example gallery: a custom ``Widget`` grid
backed by a *virtual* model of 1,000,000 logical rows. The model stores
nothing — row content and stable keys are pure functions of the row
index — so no million widgets and no million Python objects are ever
created. Each frame the widget asks the public virtualization
primitives (``compute_visible_range`` + ``visible_rows`` from
``avui.widgets``) for the bounded render window (viewport plus a
two-row overscan), realizes only those rows, and paints only the
viewport; the scroll anchor is a ``KeyedScrollAnchor``, so the
position is keyed identity rather than an offset.

A three-beat scroll script plays through one ``call_every`` ticker on
the ``VirtualClock`` scheduler — crawl, jump to row 999,981, settle —
one beat per virtual tick. The run prints the top frame, the end-region
frame, a stable-identity proof line (the first visible row's key before
and after the jump, both derived from the row index, with the anchor
re-resolving the post-jump key back to its row), and a timing line
reporting how many rows the busiest single frame materialized out of the
million and how many virtual ticks the session lasted.

Run it:

    PYTHONPATH=python python examples/python/million_rows.py

The headless run is byte-deterministic (VirtualClock, index-derived
content), and its stdout is the golden fixture
``examples/fixtures/million-rows-frame.txt`` that the C++ twin
``./build/cpp/avui-example-million-rows`` compares itself against
byte-for-byte. Pass ``--live`` to play the same scroll script on the
real terminal through ``AnsiVtBackend``; both stdin and stdout must
be terminals.
"""

from __future__ import annotations

import argparse
import sys

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Point, Size
from avui.layout import DockEdge, LayoutEngine, LayoutEngineConfig, Length
from avui.render import Attr, FramePipeline, Style
from avui.runtime import Application, VirtualClock
from avui.widget import InvalidationClass, Widget, WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import (
    Dock,
    Frame,
    KeyedScrollAnchor,
    Label,
    LabelAlign,
    StatusBar,
    compute_visible_range,
    visible_rows,
)

HEADER = "AVUI million rows — one million logical rows, one materialized window"

APP_ID = "avui-million-rows"
ADDRESS_PREFIX = "avui://app/avui-million-rows/view/main/widget/"

ROW_COUNT = 1_000_000
JUMP_ROW = 999_981
CRAWL_ROWS = 3
OVERSCAN = 2

STATES: tuple[str, ...] = (
    "ready",
    "syncing",
    "compact",
    "repair",
    "idle",
    "drain",
    "audit",
)

SCRIPT: tuple[str, ...] = ("crawl", "jump", "settle")

TOP_LABEL = "=== rows: top ==="
JUMP_LABEL = f"=== rows: jump to {JUMP_ROW} ==="

HEADER_LINE = "      ROW KEY          WGT STATE"


class LazyLedger:
    """The virtual model: 1,000,000 rows computed by index, never stored.

    ``row_line`` realizes one row on demand and accounts it against the
    current frame, so the demo can prove how few rows any frame touched.
    """

    def __init__(self, row_count: int) -> None:
        self.row_count = row_count
        self._frame_rows: frozenset[int] | set[int] = set()

    def begin_frame(self) -> None:
        """Open one frame's materialization accounting window."""

        self._frame_rows = set()

    @property
    def frame_materialized(self) -> int:
        """Distinct rows realized since the last ``begin_frame``."""

        return len(self._frame_rows)

    def key_at(self, row: int) -> str:
        """Stable row identity, derived from the row index."""

        return f"row-{row:07d}"

    def row_line(self, row: int) -> str:
        """Realize one row's display line on demand (the lazy seam)."""

        self._frame_rows.add(row)
        weight = (row * 37) % 997
        return f"{row:9d} {self.key_at(row)} {weight:3d} {STATES[row % 7]}"

    def find_key(self, key: object) -> int | None:
        """Resolve a stable key back to its row (identity → position)."""

        if not isinstance(key, str) or not key.startswith("row-"):
            return None
        digits = key[4:]
        if not digits.isdigit() or len(digits) != 7:
            return None
        row = int(digits)
        return row if 0 <= row < self.row_count else None


class VirtualizedTable(Widget):
    """A grid that realizes only the visible window plus its overscan."""

    def __init__(
        self,
        config: WidgetConfig,
        model: LazyLedger,
        anchor: KeyedScrollAnchor,
    ) -> None:
        super().__init__(config)
        self._model = model
        self._anchor = anchor

    def on_paint(self, painter) -> None:
        content = self.content_rect
        if content.empty:
            return
        painter.fill(content, self.resolved_style())
        viewport = max(0, content.size.height - 2)

        painter.write_text(content.origin, HEADER_LINE, Style(attrs=Attr.BOLD))

        # The render window: viewport plus overscan, clamped to the model.
        # Only these rows are ever realized — one million rows never are.
        visible = compute_visible_range(
            self._model.row_count, self._anchor.row, viewport, OVERSCAN
        )
        for row in visible_rows(visible, self._model.row_count):
            self._model.row_line(row)

        for row in range(visible.first, visible.end):
            y = content.origin.y + 1 + row - visible.first
            painter.write_text(
                Point(content.origin.x, y),
                self._model.row_line(row),
                Style(),
            )

        counts = f"{visible.count}/{self._model.row_count} rows"
        painter.write_text(
            Point(content.origin.x, content.bottom - 1),
            counts,
            Style(attrs=Attr.DIM),
        )

    def note_scroll_moved(self) -> None:
        """Flag the grid for repaint after a scripted scroll move."""

        self.mark_invalidated(InvalidationClass.PAINT)


class ScrollProgram:
    """The three-beat scripted scroll, one beat per scheduler tick."""

    def __init__(
        self,
        model: LazyLedger,
        table: VirtualizedTable,
        anchor: KeyedScrollAnchor,
    ) -> None:
        self.model = model
        self.table = table
        self.anchor = anchor
        self.beats = 0
        self.peak = 0

    def beat(self) -> None:
        """One ``call_every`` tick: play the next scripted move."""

        if self.beats >= len(SCRIPT):
            return
        step = SCRIPT[self.beats]
        self.beats += 1
        before = self.anchor.row
        if step == "crawl":
            self.anchor.scroll_by(CRAWL_ROWS, self.model.row_count, self.model.key_at)
        elif step == "jump":
            self.anchor.scroll_to(JUMP_ROW, self.model.row_count, self.model.key_at)
        else:
            self.anchor.reanchor(
                self.model.row_count, self.model.key_at, self.model.find_key
            )
        if self.anchor.row != before:
            self.table.note_scroll_moved()


def compose_scene(table: VirtualizedTable) -> Dock:
    """Build the shared document: title, framed grid, status bar."""

    root = Dock(WidgetConfig("root"))
    title = Label(WidgetConfig("title"))
    title.set_text("AVUI million rows — virtualized ledger")
    title.set_align(LabelAlign.CENTER)

    frame = Frame(WidgetConfig("ledger-frame"))
    frame.set_title("Ledger — 1000000 logical rows")
    frame.set_padding(1)
    frame.add_child(table)

    status = StatusBar(WidgetConfig("status"))
    status.set_fields(
        [
            {"id": "view", "text": "million rows", "width": "auto"},
            {
                "id": "rows",
                "text": "1000000 logical rows · only the window painted",
                "width": "flex",
            },
            {
                "id": "engine",
                "text": "headless transaction",
                "width": "auto",
                "align": "right",
            },
        ]
    )

    root.set_edges([DockEdge.TOP, DockEdge.FILL, DockEdge.BOTTOM])
    root.set_extents([Length.cells(1), Length.fill(), Length.cells(1)])
    root.add_child(title)
    root.add_child(frame)
    root.add_child(status)
    return root


def render_once(pipeline: FramePipeline, model: LazyLedger, *, expect_commit: bool) -> int:
    """Render one frame; return how many distinct rows it materialized."""

    model.begin_frame()
    frame = pipeline.render_frame()
    if frame is None:
        if expect_commit:
            raise RuntimeError("million rows frame did not commit")
        return 0
    if not frame.commit_succeeded:
        raise RuntimeError("million rows frame did not commit")
    return model.frame_materialized


def run_headless() -> None:
    clock = VirtualClock()
    application = Application(APP_ID, clock)
    backend = HeadlessBackend(HeadlessConfig(Size(120, 30)))
    backend.initialize()
    pipeline = FramePipeline(backend, application.clock)

    model = LazyLedger(ROW_COUNT)
    anchor = KeyedScrollAnchor()
    table = VirtualizedTable(WidgetConfig("ledger-table"), model, anchor)
    root = compose_scene(table)
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            pipeline=pipeline,
            layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
            address_prefix=ADDRESS_PREFIX,
        )
    )
    tree.mount_root(root)
    application.drain(4096)

    program = ScrollProgram(model, table, anchor)
    application.scheduler.call_every(1000, program.beat)

    sections: list[str] = []
    materialized = render_once(pipeline, model, expect_commit=True)
    program.peak = max(program.peak, materialized)
    top_key = model.key_at(0)
    sections.append(TOP_LABEL + "\n" + backend.plain_text())

    jump_text = ""
    for step in SCRIPT:
        clock.advance(1000)
        application.drain(4096)
        materialized = render_once(
            pipeline, model, expect_commit=step != "settle"
        )
        program.peak = max(program.peak, materialized)
        if step == "jump":
            jump_text = backend.plain_text()
    sections.append(JUMP_LABEL + "\n" + jump_text)

    # The settle beat re-resolved the anchor key; it must land back on the
    # jump row — stable keyed identity, not a positional reset.
    if program.beats != len(SCRIPT) or anchor.row != JUMP_ROW:
        raise RuntimeError("million rows scroll script did not play in order")
    if anchor.key != model.key_at(JUMP_ROW):
        raise RuntimeError("million rows anchor lost its stable key")

    key_line = f"key stable row=0 key={top_key} -> row={anchor.row} key={anchor.key}"
    timing_line = (
        f"materialized {program.peak} of {ROW_COUNT} rows"
        f" in {program.beats} ticks"
    )
    sys.stdout.write(
        HEADER
        + "\n\n"
        + "\n\n".join(sections)
        + "\n\n"
        + key_line
        + "\n"
        + timing_line
        + "\n"
    )
    backend.shutdown()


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

    model = LazyLedger(ROW_COUNT)
    anchor = KeyedScrollAnchor()
    table = VirtualizedTable(WidgetConfig("ledger-table"), model, anchor)
    root = compose_scene(table)
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            pipeline=pipeline,
            layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
            address_prefix=ADDRESS_PREFIX,
        )
    )
    tree.mount_root(root)
    application.drain(4096)

    program = ScrollProgram(model, table, anchor)
    application.scheduler.call_every(1000, program.beat)
    application.drain(4096)
    render_once(pipeline, model, expect_commit=True)

    # The ticker now fires on the real clock: pump short waits until each
    # scripted beat lands, then render it.
    for _step in SCRIPT:
        target = program.beats + 1
        waited = 0
        while program.beats < target and waited < 240:
            backend.wait_for_event(50)
            application.drain(4096)
            waited += 1
        render_once(pipeline, model, expect_commit=False)

    print("live: played the million-row scroll script on the real terminal; clean exit")
    backend.shutdown()


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Render a one-million-row virtualized table headlessly"
            " (or --live on a real terminal)."
        )
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="play the scroll script on the real terminal (needs a TTY)",
    )
    arguments = parser.parse_args()
    if arguments.live:
        run_live()
        return
    run_headless()


if __name__ == "__main__":
    main()
