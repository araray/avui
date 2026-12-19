"""AVUI color roundtrip — the ANSI/VT end-to-end proof pair (Arcade Wing I).

One ``avui.backend.AnsiVtBackend`` over an in-memory
``avui.backend.TerminalTransport`` renders three deterministic scenes — an
SGR color gradient, a hyperlink + cursor-visibility probe, and a
markup-styled text frame — and every byte it emits is projected back to
visible cells by ``avui.testing.VtScreen``.

The proof is a three-way byte identity:

* the raw session bytes (startup, three frame transactions, shutdown)
  equal ``examples/fixtures/color-roundtrip.vt``;
* the printed visible-cell text — the three frame bands, each led by its
  painted scene header, concatenated in frame order — equals
  ``examples/fixtures/color-roundtrip-cells.txt``;
* the C++ twin (``avui-example-color-roundtrip``) loads the same
  ``.vt`` bytes, projects them through ``avui::testing::VtScreen``,
  compares the projection with the same ``.txt`` fixture, and prints it —
  so a bare run of either tool prints identical output.

Because the printed proof must be exactly the projected screen text,
the short per-frame headers are painted into the frames themselves; the
scenes occupy three contiguous 8-row bands of one 80x24 screen, so the
per-band prints concatenate into exactly the full-screen projection the
C++ verifier extracts.

Run it:

    PYTHONPATH=python python examples/python/color_roundtrip.py

On a real terminal, replay the exact fixture bytes with live colors:

    PYTHONPATH=python python examples/python/color_roundtrip.py --live

The default run is headless and deterministic: fixed size, fixed injected
environment, fixed capability profile, synthetic content — identical
bytes on every host, no wall clock, no randomness.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Mapping
from pathlib import Path
import sys

from avui.backend import (
    ActiveProbeResults,
    AnsiVtBackend,
    AnsiVtConfig,
    CapabilityProfile,
    DiscoveryOptions,
    ReadResult,
    ReadStatus,
    TerminalControl,
    TerminalTransport,
    TerminfoHints,
    discover_profile,
)
from avui.core import Point, Size
from avui.render import Attr, Cell, Color, Cursor, CursorShape, Style
from avui.style import TokenTable, parse_markup
from avui.testing import VtScreen

WIDTH = 80
HEIGHT = 24
BAND_ROWS = 8
SCREEN = Size(WIDTH, HEIGHT)
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
VT_FIXTURE = FIXTURES / "color-roundtrip.vt"
CELLS_FIXTURE = FIXTURES / "color-roundtrip-cells.txt"

# A fixed environment (never os.environ) plus fixed terminfo evidence keep
# the capability profile — and therefore every emitted byte — host-
# independent: truecolor, every SGR attribute, cursor shapes, and OSC 8
# hyperlinks are affirmed; synchronized output and in-band resize stay off.
ENVIRONMENT = {"TERM": "xterm-256color", "COLORTERM": "truecolor"}
CAPABILITY_HINTS = TerminfoHints(
    available=True,
    colors=256,
    truecolor=True,
    cursor_control=True,
    cursor_shape=True,
    bold=True,
    dim=True,
    italic=True,
    underline=True,
    reverse=True,
    blink=True,
    strike=True,
    hyperlinks=True,
    synchronized_output=False,
    utf8=True,
    emoji_wide=True,
)

GRADIENT_RUNS = 16
BAR_BLOCK = "█"


class BufferTransport(TerminalTransport):
    """The smallest in-memory transport: capture writes, report a fixed size.

    Every write_all() byte is retained for the fixture; discovery is the
    public layered avui.backend.discover_profile over fixed evidence, so the
    profile is a pure function of the constants above.
    """

    def __init__(self, size: Size) -> None:
        self._size = size
        self._acquired = False
        self._captured = bytearray()

    @property
    def acquired(self) -> bool:
        return self._acquired

    @property
    def backend_name(self) -> str:
        return "avui-example-buffer"

    def acquire(self) -> None:
        self._acquired = True

    def restore_input(self) -> None:
        return None

    def release(self) -> None:
        self._acquired = False

    def query_size(self) -> Size:
        return self._size

    def discover_profile(
        self,
        environment: Mapping[str, str],
        size: Size,
        backend_version: str,
        options: DiscoveryOptions,
    ) -> CapabilityProfile:
        return discover_profile(
            environment=environment,
            terminfo=CAPABILITY_HINTS,
            probes=ActiveProbeResults(),
            size=size,
            backend_name=self.backend_name,
            backend_version=backend_version,
            options=options,
        )

    def read(self, max_bytes: int) -> ReadResult:
        return ReadResult(ReadStatus.END_OF_INPUT)

    def wait_readable(self, timeout_ms: int) -> bool:
        return False

    def wait_for_activity(self, timeout_ms: int) -> bool:
        return False

    async def wait_for_activity_async(self, timeout_ms: int) -> bool:
        return False

    def write_all(self, data: bytes) -> bool:
        self._captured.extend(data)
        return True

    def consume_resize_notification(self) -> bool:
        return False

    def consume_control_notification(self) -> TerminalControl:
        return TerminalControl.NONE

    def input_modes_changed(self, focus_events: bool, mouse: object) -> None:
        return None

    def take(self) -> bytes:
        """Drain and return every byte captured since the last take()."""

        captured = bytes(self._captured)
        self._captured.clear()
        return captured


def cells(text: str, link: str | None = None) -> tuple[Cell, ...]:
    return tuple(Cell(grapheme=character, link=link) for character in text)


def write_line(backend: AnsiVtBackend, row: int, column: int, style: Style, text: str) -> None:
    if column + len(text) > WIDTH:
        raise RuntimeError(f"scene line overflows the {WIDTH}-column screen")
    backend.write_run(Point(column, row), style, cells(text))


def gradient_frame(backend: AnsiVtBackend) -> None:
    """Frame 1 — the SGR color gradient: truecolor, named, and indexed runs."""

    backend.begin_transaction()
    header = Style(fg=Color.rgb(120, 180, 255), attrs=Attr.BOLD)
    write_line(backend, 0, 2, header, "1 · color gradient — truecolor, named, indexed")

    caption = Style(fg=Color.rgb(130, 130, 130), attrs=Attr.DIM)
    ramps = (
        (2, "truecolor ", lambda index: Style(fg=Color.rgb(17 * index, 0, 255 - 17 * index))),
        (4, "named-16  ", lambda index: Style(fg=Color.named(index))),
        (6, "indexed   ", lambda index: Style(fg=Color.indexed(232 + index))),
    )
    for row, label, style_for in ramps:
        write_line(backend, row, 2, caption, label)
        for index in range(GRADIENT_RUNS):
            column = 2 + len(label) + 4 * index
            backend.write_run(
                Point(column, row),
                style_for(index),
                cells(BAR_BLOCK * 4),
            )
    backend.hide_cursor()
    backend.commit()


def hyperlink_frame(backend: AnsiVtBackend) -> None:
    """Frame 2 — OSC 8 hyperlinks plus the cursor-visibility probe."""

    backend.begin_transaction()
    header = Style(fg=Color.rgb(120, 255, 180), attrs=Attr.BOLD)
    write_line(backend, 8, 2, header, "2 · hyperlink + cursor visibility")

    body = Style(fg=Color.rgb(229, 229, 229))
    linked = Style(fg=Color.rgb(120, 200, 255), attrs=Attr.UNDERLINE)
    segments = (
        ("docs ", None, body),
        ("ANSI/VT backend", "https://avui.example/ansi-vt", linked),
        (" · ", None, body),
        ("transport contract", "https://avui.example/transport", linked),
        (" · two OSC 8 spans", None, body),
    )
    column = 2
    for text, url, style in segments:
        write_line(backend, 10, column, style, text)
        column += len(text)

    write_line(
        backend,
        12,
        2,
        body,
        "cursor probe: steady bar at column 45",
    )
    backend.set_cursor(
        Cursor(Point(44, 12), shape=CursorShape.BAR, visible=True, blink=False)
    )
    write_line(
        backend,
        14,
        2,
        body,
        "hide probe: frames 1 and 3 commit cursor-hidden (?25l)",
    )
    backend.commit()


MARKUP_LINES = (
    "[bold]styled runs[/] commit through [underline]one transaction[/] per frame",
    "[status.ok]6 shards ready[/] · [status.error]1 degraded[/] · [dim]1 draining[/]",
    "press [italic]Ctrl-N[/] then [reverse]Ctrl-P[/]; escapes: \\[not-a-tag]",
    "backslash \\\\ and brackets \\[both] render literally",
)


def markup_tokens() -> TokenTable:
    tokens = TokenTable()
    tokens.define("status.ok", Style(fg=Color.rgb(120, 255, 120)))
    tokens.define(
        "status.error", Style(fg=Color.rgb(255, 95, 95), attrs=Attr.BOLD)
    )
    return tokens


def char_starts(text: str) -> list[int]:
    """UTF-8 start byte of every character — markup spans are byte offsets."""

    starts = []
    total = 0
    for index, character in enumerate(text):
        starts.append(total)
        total += len(character.encode("utf-8"))
    return starts


def write_markup_line(
    backend: AnsiVtBackend,
    tokens: TokenTable,
    markup: str,
    row: int,
    base: Style,
) -> None:
    result = parse_markup(markup, tokens)
    if result.diagnostics:
        raise RuntimeError(f"markup diagnostics: {result.diagnostics}")
    starts = char_starts(result.text)
    spans = sorted(result.spans, key=lambda span: span.start)
    column = 2
    position = 0
    for span in spans:
        start = bisect_left(starts, span.start)
        end = bisect_left(starts, span.end)
        if start < position:
            raise RuntimeError("markup spans must not overlap")
        if start > position:
            write_line(
                backend, row, column, base, result.text[position:start]
            )
            column += start - position
        write_line(
            backend, row, column, base.merge(span.style), result.text[start:end]
        )
        column += end - start
        position = end
    if position < len(result.text):
        write_line(backend, row, column, base, result.text[position:])


def markup_frame(backend: AnsiVtBackend, tokens: TokenTable) -> None:
    """Frame 3 — avui.style.parse_markup spans and literal escapes."""

    backend.begin_transaction()
    header = Style(fg=Color.rgb(255, 200, 120), attrs=Attr.BOLD)
    write_line(backend, 16, 2, header, "3 · markup spans — avui.style.parse_markup")

    base = Style(fg=Color.rgb(229, 229, 229))
    for offset, markup in enumerate(MARKUP_LINES):
        write_markup_line(backend, tokens, markup, 18 + offset, base)
    write_line(
        backend,
        23,
        2,
        Style(fg=Color.rgb(130, 130, 130)),
        "80x24 · 3 frames · identical bytes and cells in Python and C++",
    )
    backend.hide_cursor()
    backend.commit()


def band_text(screen: VtScreen, index: int) -> str:
    """Visible cell text of one frame's 8-row band, trailing spaces trimmed."""

    rows = screen.plain_text().split("\n")
    top = index * BAND_ROWS
    return "\n".join(rows[top : top + BAND_ROWS])


def render_session() -> tuple[bytes, list[str]]:
    """Render the three proof frames; return (raw VT bytes, per-band texts)."""

    transport = BufferTransport(SCREEN)
    backend = AnsiVtBackend(
        transport,
        AnsiVtConfig(initial_size=SCREEN, environment=ENVIRONMENT),
    )
    backend.initialize()

    captured = bytearray()

    def drain() -> bytes:
        chunk = transport.take()
        captured.extend(chunk)
        return chunk

    screen = VtScreen(SCREEN)
    screen.feed(drain())  # startup: alternate screen on, canvas reset

    tokens = markup_tokens()
    frames = (gradient_frame, hyperlink_frame)
    bands = []
    for index, frame in enumerate(frames):
        frame(backend)
        screen.feed(drain())
        bands.append(band_text(screen, index))
    markup_frame(backend, tokens)
    screen.feed(drain())
    bands.append(band_text(screen, 2))

    backend.shutdown()
    screen.feed(drain())
    return bytes(captured), bands


def report_mismatch(label: str, produced: bytes, fixture: bytes) -> int:
    limit = min(len(produced), len(fixture))
    offset = next(
        (index for index in range(limit) if produced[index] != fixture[index]),
        limit,
    )
    window = slice(max(0, offset - 8), offset + 8)
    sys.stderr.write(f"color_roundtrip: {label} does not match the fixture\n")
    sys.stderr.write(
        f"  produced {len(produced)} bytes · fixture {len(fixture)} bytes\n"
    )
    sys.stderr.write(f"  first difference at byte {offset}\n")
    sys.stderr.write(f"  produced: {produced[window].hex(' ')}\n")
    sys.stderr.write(f"  fixture:  {fixture[window].hex(' ')}\n")
    return 1


def read_fixture(path: Path, label: str) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError as error:
        sys.stderr.write(f"color_roundtrip: cannot read {label} {path}: {error}\n")
        return None


def main() -> int:
    raw, bands = render_session()
    printed = ("\n".join(bands) + "\n").encode("utf-8")

    vt_fixture = read_fixture(VT_FIXTURE, "VT fixture")
    cells_fixture = read_fixture(CELLS_FIXTURE, "cells fixture")
    if vt_fixture is None or cells_fixture is None:
        return 1
    if raw != vt_fixture:
        report_mismatch("raw VT bytes", raw, vt_fixture)
        return 1
    if printed != cells_fixture:
        report_mismatch("printed cell text", printed, cells_fixture)
        return 1

    for band in bands:
        sys.stdout.write(band)
        sys.stdout.write("\n")
    return 0


def live_replay() -> int:
    """--live: re-emit the fixture bytes to a real terminal, if there is one."""

    if sys.stdin.isatty() and sys.stdout.isatty():
        raw = read_fixture(VT_FIXTURE, "VT fixture")
        if raw is None:
            return 1
        sys.stdout.buffer.write(raw)
        sys.stdout.buffer.flush()
        return 0
    sys.stdout.write(
        '{"tool": "color_roundtrip", "mode": "live", '
        '"emitted": false, "reason": "stdin/stdout not a tty"}\n'
    )
    return 0


if __name__ == "__main__":
    arguments = sys.argv[1:]
    raise SystemExit(live_replay() if "--live" in arguments else main())
