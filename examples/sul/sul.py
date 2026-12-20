"""Three interactive cell-art scenes. Run sul.py pampa --live on POSIX."""

import argparse
import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Point, Size
from avui.render import Cell, Color, Style
from avui.runtime import Application

BOOK = json.loads(Path(__file__).with_name("art.json").read_text(encoding="utf8"))
PALETTE = {k: Color.rgb(*bytes.fromhex(v)) for k, v in BOOK["palette"].items()}
NAMES = [scene["name"] for scene in BOOK["scenes"]]
SIZE = Size(108, 36)


@dataclass
class Player:
    scene: int
    choice: int = 0
    tick: int = 0
    paused: bool = False

    def handle(self, key: str) -> bool:
        if key in ("q", "Escape", "Ctrl+C"):
            return False
        if key in ("1", "2", "3"):
            self.scene = int(key) - 1
            self.choice = self.tick = 0
        elif key in ("a", "d", "Left", "Right"):
            self.choice = (self.choice + (1 if key in ("d", "Right") else -1)) % 3
            self.tick = 0
        elif key in (" ", "Space"):
            self.paused = not self.paused
        return True

    def compose(self):
        """Colors are indices in the book. Every caption here is one cell per letter."""
        page = BOOK["scenes"][self.scene]
        art = [list(line) for line in page["art"]]
        t = self.tick
        selected = self.choice
        # Animate half-cells before converting pairs into terminal graphemes.
        if self.scene == 0:
            for i, x in enumerate((40, 48, 91)):
                y = 28 + (t + i * 4) % 8
                x += t % 4
                art[y][x] = "n"
                for dx in (-1, 1):
                    art[y - (t % 2)][x + dx] = "phw"[i]
        elif self.scene == 1:
            for i in range(23):
                height = (i * i + t * (i % 3 + 1) + selected * 4) % 9
                for h in range(height + 1):
                    art[59 - h][57 + i * 2] = "mmmttyepp"[h]
        else:
            for x, y in ((42, 14), (93, 4), (53, 46), (100, 48)):
                for d in range(-(t % 4), t % 4 + 1):
                    art[y][x + d] = art[y + d][x] = "wyet"[t % 4]
        rows = [
            [("▀", a, b) for a, b in zip(top, bottom)]
            for top, bottom in zip(art[::2], art[1::2])
        ]

        def label(x, y, text, fg, bg):
            rows[y][x : x + len(text)] = [(ch, fg, bg) for ch in text]

        x, y = ((4, 16), (57, 15), (4, 16))[self.scene]
        accent = "ymt"[self.scene]
        heading = (
            "CAMPO  /  O QUE VAMOS FAZER?",
            "FITA 01  /  LADO A",
            "DESTINO  /  GATO EM ÓRBITA",
        )[self.scene]
        label(x, y - 2, f"  {heading:<32}", accent, "n")
        for i, name in enumerate(page["options"]):
            hit = i == selected
            label(
                x,
                y + i * 2,
                f"  {'▶' if hit else ' '}  0{i + 1}   {name:<24}",
                "n" if hit else "w",
                accent if hit else "n",
            )
        label(x, y + 6, f"  {page['labels'][selected]:<32}", "w", "b")
        if self.scene == 0:
            label(4, 2, " AVUI  /  UM DIA NO ", "w", "k")
        elif self.scene == 1:
            label(57, 2, " AVUI  /  RÁDIO SUL ", "n", "p")
            label(3, 29, " 33 RPM ", "n", "y")
        else:
            label(4, 2, " AVUI  /  EXPEDIÇÃO 08 ", "n", "m")
        bg = "kbn"[self.scene]
        label(3, 33, " 1 PAMPA   2 BAILE   3 COSMOS ", "n", accent)
        label(37, 33, "A/D  escolher     ESPAÇO  pausa     Q  sair", "w", bg)
        label(91, 33, "PAUSA" if self.paused else "ATIVO", accent, bg)
        label(3, 35, "━" * (6 + t * 6), accent, bg)
        return rows

    def draw(self, backend, previous=None, live=False):
        if backend.size.width < SIZE.width or backend.size.height < SIZE.height:
            rows = [[(s, "w", "n") for s in "108 x 36"[: backend.size.width]]]
        else:
            rows = self.compose()
        # Large truecolor scenes can fill a nonblocking PTY in one write.
        # Commit changed scanlines separately on the terminal, atomically in tests.
        if not live:
            backend.begin_transaction()
            backend.hide_cursor()
        for y, row in enumerate(rows):
            if previous and y < len(previous) and previous[y] == row:
                continue
            for attempt in range(3):
                if live:
                    backend.begin_transaction()
                    backend.hide_cursor()
                self.write_row(backend, y, row)
                if not live or backend.commit():
                    break
                time.sleep(0.008)
            else:
                raise RuntimeError("Terminal did not drain")
        if not live and not backend.commit():
            raise RuntimeError("Frame commit failed")
        return rows

    @staticmethod
    def write_row(backend, y, row):
        x = 0
        while x < len(row):
            _, fg, bg = row[x]
            end = x + 1
            while end < len(row) and row[end][1:] == (fg, bg):
                end += 1
            style = Style(PALETTE[fg], PALETTE[bg])
            backend.write_run(Point(x, y), style, [Cell(ch) for ch, _, _ in row[x:end]])
            x = end


def play(player, live):
    if live:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise SystemExit("--live needs a terminal")
        from avui.backend import (
            AnsiVtBackend,
            AnsiVtConfig,
            make_posix_terminal_transport,
        )

        app = Application("sul")
        screen = AnsiVtBackend(
            make_posix_terminal_transport(),
            AnsiVtConfig(),
            clock=app.clock,
            seq_source=app.next_sequence,
        )
    else:
        screen = HeadlessBackend(HeadlessConfig(SIZE))
    screen.initialize()
    try:
        previous = None
        while True:
            previous = player.draw(screen, previous, live)
            if not live:
                print(screen.plain_text())
                return
            if screen.take_shutdown_request():
                return
            if screen.wait_for_event(150):
                event = screen.poll_event()
                if event and event.type == "terminal.resize":
                    previous = None
                if event and event.type in ("input.text", "input.key.pressed"):
                    if not player.handle(
                        event.payload.get("key") or event.payload["text"]
                    ):
                        return
            elif not player.paused:
                player.tick = (player.tick + 1) % 16
    finally:
        screen.shutdown()


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("scene", choices=NAMES)
    cli.add_argument("--live", action="store_true")
    cli.add_argument("--tick", type=int, choices=range(16), default=0)
    cli.add_argument("--choice", type=int, choices=range(3), default=0)
    args = cli.parse_args()
    play(Player(NAMES.index(args.scene), args.choice, args.tick), args.live)
