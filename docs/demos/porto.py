"""Porto Alegre demo. The numbers are a fixture, not live observations.

Run with --live on a POSIX truecolor terminal at least 108 columns by 32 rows.
Without a terminal the same Paintable commits one frame and prints its text.
"""

import argparse
import math
import sys
from functools import lru_cache

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Point, Rect, Size
from avui.render import Attr, Color, FramePipeline, Paintable, Painter, Style
from avui.runtime import Application, VirtualClock

SIZE = Size(108, 32)
INK, PANEL, LINE = "101529", "192340", "354A71"
WOOL, SUN, SCARF, SKY, MINT = "FFE4B3", "FFAF27", "FF6744", "82BFFF", "55DEBC"
CLOUD, MUTED = "FFF6E7", "9AACCF"


@lru_cache(maxsize=128)
def rgb(code: str) -> Color:
    return Color.rgb(*bytes.fromhex(code))


def scenery(x: int, y: int, phase: float) -> str:
    """Sample a 64 by 24 landscape. Two vertical samples fit one cell."""
    sky = ("262354", "493079", "853A79", "C8476A", "E64A43", "FD7137", "FF9950")
    sea = ("164784", "194074", "153663", "182C55")
    if y < 15:
        if (6 <= x < 9 and y >= 6) or (5 <= x < 10 and y == 5):
            return INK
        if 2 <= x < 25 and y >= 12 - (x // 6) % 2:
            return SUN if y == 13 and x % 4 == 1 else INK
        if y > 12 + math.sin(x / 4) + math.cos(x / 7):
            return "211E43"
        if (x - 43) ** 2 + (y - 12) ** 2 <= 94:
            return SUN if y in (9, 12) else "FFE085"
        if y < 6 and (17 * x + 29 * y) % 61 == 0:
            return WOOL
        return sky[min(y // 2, 6)]
    wave = math.sin(phase + x / 3 + y * 7) + math.cos(phase * 2 - x / 5 + y)
    if abs(x - 43 + wave * 3) < 9 - (y - 15) / 2:
        return (SUN, SCARF, "F69249")[y % 3] if wave > -0.8 else "AF3861"
    return sea[min(3, (y - 15) // 3)] if wave < 1 else "396BB0"


class Orla(Paintable):
    tick = 0

    def measure(self, available: Size) -> Size:
        return SIZE

    def arrange(self, final_rect: Rect) -> None:
        self.area = final_rect

    def paint(self, painter: Painter) -> None:
        def text(x, y, value, fg=WOOL, bg=INK, bold=False):
            style = Style(rgb(fg), rgb(bg), Attr.BOLD if bold else Attr.NONE)
            painter.write_text(Point(x, y), value, style)

        painter.clear(Style(bg=rgb(INK)))
        if self.area.size.width < SIZE.width or self.area.size.height < SIZE.height:
            text(0, 0, "Resize to 108 x 32", SUN)
            return
        phase = math.tau * self.tick / 24
        text(2, 1, " AVUI ", INK, SUN, True)
        text(10, 1, "ORLA  /  PORTO ALEGRE", CLOUD, bold=True)
        text(55, 1, "01  GUAÍBA", SUN)
        text(70, 1, "02  PAMPA     03  SERRA", MUTED)
        text(97, 1, "● DEMO", MINT)
        text(2, 2, "─" * 104, LINE)
        for y in range(12):
            for x in range(64):
                text(2 + x, 4 + y, "▀", scenery(x, y * 2, phase), scenery(x, y * 2 + 1, phase))
        painter.fill(Rect.from_xywh(68, 4, 38, 12), Style(bg=rgb(PANEL)))
        text(71, 5, "ESTAÇÃO  /  CAIS", SKY, PANEL, True)
        text(71, 7, "18:42   ·   Pôr do sol", CLOUD, PANEL, True)
        for j, (name, value, color) in enumerate(
            [("Vento", "SE  14 km/h", MINT), ("Temperatura", "24 °C", SUN),
             ("Umidade", "72 %", SKY), ("Visibilidade", "18 km", WOOL)]
        ):
            text(71, 9 + j, name, MUTED, PANEL)
            text(90, 9 + j, value.rjust(13), color, PANEL)
        text(71, 14, "AMOSTRA  30° S   51° O", WOOL, PANEL)
        text(2, 17, "TRAVESSIAS", SUN, bold=True)
        text(20, 17, "ÚLTIMAS 24 H", MUTED)
        text(68, 17, "MOVIMENTO", SKY, bold=True)
        text(2, 18, "─" * 64, LINE)
        text(68, 18, "─" * 38, LINE)
        for x in range(32):
            height = round(3.8 + 2 * math.sin(x / 3 + phase) + math.cos(x / 1.7 - phase))
            for y in range(height):
                text(2 + x * 2, 26 - y, "█", (SKY, MINT, SUN, SCARF)[min(3, y // 2)])
        for i, (place, state, tone) in enumerate(
            [("Gasômetro", "NO CAIS", SKY), ("Centro", "EM ROTA", MINT),
             ("Ipanema", "EM ROTA", MINT), ("Cristal", "AGUARDE", SUN)]
        ):
            text(68, 20 + i * 2, f"0{i+1}   {place}", CLOUD)
            text(94, 20 + i * 2, "● " + state, tone)
        text(2, 28, "00h           06h             12h             18h          24h", MUTED)
        text(2, 29, "─" * 104, LINE)
        text(2, 30, "◆  TRAMA", SCARF, bold=True)
        text(14, 30, "Dados simulados   /   Edição do entardecer", WOOL)
        text(89, 30, f"QUADRO   {self.tick + 1:02d}/24", SUN)


def run(live: bool, tick: int) -> None:
    if live:
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise SystemExit("--live requires a terminal")
        from avui.backend import AnsiVtBackend, AnsiVtConfig, make_posix_terminal_transport

        app = Application("orla")
        backend = AnsiVtBackend(make_posix_terminal_transport(), AnsiVtConfig(),
                                clock=app.clock, seq_source=app.next_sequence)
    else:
        app = Application("orla", VirtualClock())
        backend = HeadlessBackend(HeadlessConfig(SIZE))
    backend.initialize()
    try:
        pipeline = FramePipeline(backend, app.clock)
        scene = Orla()
        scene.tick = tick
        pipeline.mount("orla", scene)
        retries = 0
        while True:
            pipeline.invalidate_all()
            result = pipeline.render_frame_now()
            if result is None:
                raise RuntimeError("Orla has no pending frame")
            if not result.commit_succeeded:
                retries += 1
                if not live or retries > 2:
                    raise RuntimeError("Orla frame failed to commit")
                # Retain the same tick until the repair reaches the screen.
                backend.wait_for_event(40)
                continue
            retries = 0
            if not live:
                print(backend.plain_text())
                break
            if backend.take_shutdown_request():
                break
            if backend.wait_for_event(120):
                event = backend.poll_event()
                if event is not None and event.type in ("input.key.pressed", "input.text"):
                    break
            scene.tick = (scene.tick + 1) % 24
    finally:
        backend.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="animate until a key is pressed")
    parser.add_argument("--tick", type=int, choices=range(24), default=0)
    options = parser.parse_args()
    run(options.live, options.tick)
