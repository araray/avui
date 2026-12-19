"""AVUI kanban deck — a three-lane board driven by semantic commands.

The workflow showpiece of the example gallery: a static three-lane board
(todo / doing / done) where every lane is a titled ``Frame`` whose card
slots are bordered mini-panels, and every card carries markup-colored
tags — ``parse_markup`` against the active theme's token table
(AVUI-STY-012), projected to TextView line decorations exactly like
``theme_parade``'s swatch panel. Card moves never touch the widget
tree directly: a registered ``board.move_card`` command (typed argument
schema, application-tier handler, AVUI-CMD-001) mutates the lane
state and re-projects the board, so the committed frame after each move
shows the card in its new lane with the lane footers and the StatusBar
totals updated. The headless run prints the before frame, one
confirmation line per move, and the two after frames; that stdout is the
golden fixture ``examples/fixtures/kanban-deck-frame.txt`` the C++
twin ``./build/cpp/avui-example-kanban-deck`` compares itself against
byte-for-byte.

Run it:

    PYTHONPATH=python python examples/python/kanban_deck.py

The headless run is byte-deterministic (VirtualClock, static card
data). Pass ``--live`` to watch the same two moves paint on the real
terminal through ``AnsiVtBackend`` with discovered ANSI color; both
stdin and stdout must be terminals.
"""

from __future__ import annotations

import argparse
import sys
from bisect import bisect_left
from dataclasses import dataclass

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandRegistry,
    CommandResult,
    CommandStatus,
    HandlerTier,
)
from avui.core import Size, Visibility
from avui.layout import Axis, DockEdge, LayoutEngine, LayoutEngineConfig, Length
from avui.render import Attr, FramePipeline, Style
from avui.runtime import Application, EventEmitter, VirtualClock
from avui.style import StyleEngine, load_builtin_theme, parse_markup
from avui.text import grapheme_clusters
from avui.widget import WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import (
    Dock,
    Frame,
    Label,
    LabelAlign,
    SplitPane,
    Stack,
    StatusBar,
    TextDecorationSpan,
    TextLineDecoration,
    TextView,
)

HEADER = "AVUI kanban deck — three lanes, two command-driven card moves"
THEME_NAME = "nord"
LANES: tuple[str, ...] = ("todo", "doing", "done")
SLOTS_PER_LANE = 4

# Card titles use the bold attribute word; tags use theme token words, so the
# active theme colors them through the parsed spans.
@dataclass(frozen=True)
class Card:
    card_id: str
    title_markup: str
    tag_markup: str


CARDS: tuple[Card, ...] = (
    Card(
        "fix-login",
        "[bold]Fix login redirect loop[/]",
        "[accent]bug[/] [error]p1[/] [text]auth[/]",
    ),
    Card(
        "add-tags",
        "[bold]Add tag filters to board[/]",
        "[text]feature[/] [warning]p2[/]",
    ),
    Card(
        "polish-help",
        "[bold]Polish help panel copy[/]",
        "[text-muted]docs[/] [info]p3[/]",
    ),
    Card(
        "ship-cli",
        "[bold]Ship 1.4 CLI notes[/]",
        "[success]release[/] [warning]p2[/]",
    ),
    Card(
        "migrate-db",
        "[bold]Migrate shard DB[/]",
        "[error]p1[/] [text]infra[/]",
    ),
    Card(
        "seed-fixture",
        "[bold]Freeze golden fixture[/]",
        "[success]test[/] [info]parity[/]",
    ),
)

CARD_BY_ID: dict[str, Card] = {card.card_id: card for card in CARDS}

INITIAL_LANES: tuple[tuple[str, ...], ...] = (
    ("fix-login", "add-tags", "polish-help", "ship-cli"),
    ("migrate-db",),
    ("seed-fixture",),
)

MOVES: tuple[tuple[str, str], ...] = (
    ("fix-login", "doing"),
    ("migrate-db", "done"),
)


def _span_part(style: Style) -> str | None:
    """Map one parsed markup span to a TextView style part."""
    if style.attrs & Attr.BOLD:
        return "card-title"
    if style.fg is not None:
        return "card-tag"
    return None


def _project_card(view: TextView, card: Card, tokens) -> None:
    """Render one card into its slot view with markup-colored tag spans."""
    markup_lines = (card.title_markup, card.tag_markup)
    line_classes = ("card-title-line", "card-tags-line")
    texts: list[str] = []
    span_sets: list[list[TextDecorationSpan]] = []
    for markup in markup_lines:
        result = parse_markup(markup, tokens)
        offsets = tuple(
            cluster.byte_offset for cluster in grapheme_clusters(result.text)
        )
        spans: list[TextDecorationSpan] = []
        for span in result.spans:
            part = _span_part(span.style)
            if part is None:
                continue
            begin = bisect_left(offsets, span.start)
            end = bisect_left(offsets, span.end)
            if begin >= end:
                continue
            spans.append(TextDecorationSpan(begin, end, part))
        texts.append(result.text)
        span_sets.append(spans)

    view.set_text("\n".join(texts))
    applied: list[TextLineDecoration] = []
    for index, spans in enumerate(span_sets):
        if not spans:
            continue
        applied.append(
            TextLineDecoration(
                view.buffer.line(index).id, line_classes[index], tuple(spans)
            )
        )
    view.set_line_decorations(applied)


def _count_footer(count: int) -> str:
    return f"{count} card" if count == 1 else f"{count} cards"


class Lane:
    """One titled lane frame and its fixed pool of card slot views."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.frame = Frame(WidgetConfig(f"lane-{name}"))
        self.frame.set_title(name)
        self.frame.set_padding(1)
        self.cards = Stack(WidgetConfig(f"lane-{name}-cards"), Axis.VERTICAL)
        self.cards.set_gap(1)
        self.cards.set_tracks([Length.cells(4)] * SLOTS_PER_LANE)
        self.slot_frames: list[Frame] = []
        self.slots: list[TextView] = []
        for index in range(SLOTS_PER_LANE):
            slot = Frame(WidgetConfig(f"lane-{name}-card-{index}"))
            slot.set_padding(0)
            view = TextView(WidgetConfig(f"lane-{name}-card-{index}-view"))
            slot.add_child(view)
            self.cards.add_child(slot)
            self.slot_frames.append(slot)
            self.slots.append(view)
        self.frame.add_child(self.cards)


class Board:
    """Lane state plus its widget projection, moved only through commands."""

    def __init__(self, tokens, lanes: dict[str, Lane], status: StatusBar) -> None:
        self.tokens = tokens
        self.lanes = lanes
        self.status = status
        self.cards: dict[str, list[str]] = {
            name: list(ids) for name, ids in zip(LANES, INITIAL_LANES)
        }
        self.moves = 0

    def project(self) -> None:
        """Push the lane state into the card slots, footers, and totals."""
        for name in LANES:
            lane = self.lanes[name]
            ids = self.cards[name]
            for index in range(SLOTS_PER_LANE):
                slot = lane.slot_frames[index]
                if index < len(ids):
                    _project_card(lane.slots[index], CARD_BY_ID[ids[index]], self.tokens)
                    slot.set_visibility(Visibility.VISIBLE)
                else:
                    slot.set_visibility(Visibility.COLLAPSED)
            lane.frame.set_footer(_count_footer(len(ids)))
        totals = " ".join(f"{name}={len(self.cards[name])}" for name in LANES)
        self.status.set_fields(
            [
                {"id": "board", "text": "kanban deck", "width": "auto"},
                {"id": "totals", "text": totals, "width": "flex"},
                {
                    "id": "moves",
                    "text": f"moves={self.moves}",
                    "width": "auto",
                    "align": "right",
                },
            ]
        )

    def move(self, card_id: str, to_lane: str) -> str:
        """Move one card to a lane; return the lane it moved from."""
        if card_id not in CARD_BY_ID:
            raise ValueError(f"unknown card {card_id!r}")
        if to_lane not in self.lanes:
            raise ValueError(f"unknown lane {to_lane!r}")
        source = next(
            (name for name in LANES if card_id in self.cards[name]), None
        )
        if source is None:
            raise ValueError(f"card {card_id!r} is not on the board")
        if source == to_lane:
            raise ValueError(f"card {card_id!r} is already in {to_lane}")
        self.cards[source].remove(card_id)
        self.cards[to_lane].append(card_id)
        self.moves += 1
        self.project()
        return source


def compose_scene() -> tuple[Dock, dict[str, Lane], StatusBar]:
    """Build the board document; return root, lanes, and status bar."""
    root = Dock(WidgetConfig("root"))
    title = Label(WidgetConfig("title"))
    title.set_text("AVUI kanban deck — three lanes, two command moves")
    title.set_align(LabelAlign.CENTER)

    workspace = SplitPane(WidgetConfig("lanes"), Axis.HORIZONTAL)
    workspace.set_weights([1, 1, 1])
    lanes: dict[str, Lane] = {}
    for name in LANES:
        lane = Lane(name)
        lanes[name] = lane
        workspace.add_child(lane.frame)

    status = StatusBar(WidgetConfig("status"))

    root.set_edges([DockEdge.TOP, DockEdge.FILL, DockEdge.BOTTOM])
    root.set_extents([Length.cells(1), Length.fill(), Length.cells(1)])
    root.add_child(title)
    root.add_child(workspace)
    root.add_child(status)
    return root, lanes, status


def _register_move_command(
    commands: CommandRegistry, board: Board
) -> None:
    commands.register_command(
        "board.move_card",
        "Move a card between lanes",
        (
            ArgField("card", ArgKind.STRING, required=True),
            ArgField("to_lane", ArgKind.STRING, required=True),
        ),
    )

    def move_card(context: CommandContext) -> CommandResult:
        try:
            source = board.move(context.args["card"], context.args["to_lane"])
        except ValueError as error:
            return CommandResult.failed(str(error))
        return CommandResult.completed(
            {
                "card": context.args["card"],
                "from": source,
                "to": context.args["to_lane"],
            }
        )

    commands.add_handler(
        "board.move_card",
        HandlerTier.APPLICATION,
        "",
        None,
        move_card,
    )


def _confirmation(result: CommandResult) -> str:
    value = result.value
    return (
        f"move ok card={value['card']} lane={value['from']}->{value['to']}"
    )


def _deck(
    application: Application,
    backend,
    pipeline: FramePipeline,
    engine: StyleEngine,
    *,
    strict: bool,
) -> list[str]:
    """Project, move, and render the board; return the printed blocks."""
    emitter = EventEmitter(
        application.next_sequence, application.clock, "avui-kanban-deck"
    )
    commands = CommandRegistry(emitter)
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            style_engine=engine,
            command_registry=commands,
            pipeline=pipeline,
            layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
            address_prefix="avui://app/avui-kanban-deck/view/main/widget/",
        )
    )
    root, lanes, status = compose_scene()
    board = Board(engine.tokens, lanes, status)
    _register_move_command(commands, board)
    tree.mount_root(root)
    board.project()
    application.drain(4096)

    blocks: list[str] = []
    capture = isinstance(backend, HeadlessBackend)
    virtual = isinstance(application.clock, VirtualClock)

    def commit(label: str) -> None:
        frame = pipeline.render_frame()
        if frame is None or not frame.commit_succeeded:
            if strict:
                raise RuntimeError(
                    f"kanban deck frame did not commit ({label})"
                )
        elif capture:
            blocks.append(f"=== board: {label} ===\n" + backend.plain_text())

    commit("before")
    for index, (card_id, to_lane) in enumerate(MOVES, start=1):
        result = commands.invoke(
            "board.move_card",
            {"card": card_id, "to_lane": to_lane},
            CommandContext(view_id="main", scope_id="board"),
        )
        if result.status is not CommandStatus.COMPLETED:
            raise RuntimeError(f"move command failed: {result.error}")
        line = _confirmation(result)
        if capture:
            blocks.append(line)
        else:
            print(line)
        application.drain(4096)
        if virtual:
            application.clock.advance(1000)
        else:
            backend.wait_for_event(60)
        commit(f"after move #{index}")

    backend.shutdown()
    return blocks


def run_headless() -> None:
    clock = VirtualClock()
    application = Application("avui-kanban-deck", clock)
    backend = HeadlessBackend(HeadlessConfig(Size(120, 30)))
    backend.initialize()
    pipeline = FramePipeline(backend, application.clock)
    engine = StyleEngine(load_builtin_theme(THEME_NAME), backend.capabilities)
    blocks = _deck(application, backend, pipeline, engine, strict=True)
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

    application = Application("avui-kanban-deck")
    backend = AnsiVtBackend(
        make_posix_terminal_transport(),
        AnsiVtConfig(),
        clock=application.clock,
        seq_source=application.next_sequence,
    )
    backend.initialize()
    pipeline = FramePipeline(backend, application.clock)
    engine = StyleEngine(load_builtin_theme(THEME_NAME), backend.capabilities)
    _deck(application, backend, pipeline, engine, strict=False)
    print("live: two command-driven moves painted with terminal color; clean exit")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Render a three-lane kanban board and drive two card "
        "moves through the command system."
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="paint the moves on the real terminal (needs a TTY)",
    )
    arguments = parser.parse_args()
    if arguments.live:
        run_live()
        return
    run_headless()


if __name__ == "__main__":
    main()
