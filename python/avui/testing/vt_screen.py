"""Project AVUI's ANSI/VT output to visible text for terminal tests.

The screen also tracks the live SGR style state — updated by every
complete SGR token, persisting across clear and alternate-screen
transitions like a real terminal — and stamps it onto every cell text
runs paint. Region band extraction (AVUI-TEST-041) projects one
rectangle per style channel: text, foreground codes, background codes, and
attribute codes.
"""

from __future__ import annotations

import re

from avui.core import Point, Rect, Size
from avui.render import Attr, Canvas, Cell, Color, ColorKind, Style
from avui.render.sgr import _apply_sgr
from avui.text import TextPolicy, grapheme_width, graphemes


# AVUI terminates text runs with cursor, style, hyperlink or frame commands.
# Retaining the last run keeps both UTF-8 and grapheme boundaries intact.
_TOKEN = re.compile(
    rb"\x1b\[([0-?]*[ -/]*)([@-~])"
    rb"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    rb"|\x1b[^\[\]]"
    rb"|([\x00-\x1a\x1c-\x1f\x7f])"
    rb"|([^\x00-\x1f\x7f]+)(?=[\x00-\x1f\x7f])"
)


def _color_token(color: Color | None) -> str:
    """One lead cell's color band token (AVUI-TEST-041)."""
    if color is None or color.kind is ColorKind.DEFAULT:
        return "."
    if color.kind is ColorKind.NAMED:
        return f"{color.index:x}"
    if color.kind is ColorKind.INDEXED:
        return f"i{color.index:02x}"
    return f"r{color.red:02x}{color.green:02x}{color.blue:02x}"


def _attr_token(attrs: Attr) -> str:
    """One lead cell's attribute token: three hex digits of the bit set."""
    return f"{int(attrs):03x}"


class VtScreen:
    """Visible cells from AVUI's VT frames, including incremental updates."""

    def __init__(self, size: Size, *, text_policy: TextPolicy | None = None) -> None:
        self._canvas = Canvas(size)
        self._text_policy = text_policy
        self._pending = b""
        self.alternate = False
        self.cursor_visible = True
        self.cursor = Point()
        self._style = Style()

    def feed(self, data: bytes) -> None:
        """Apply complete output tokens and retain an incomplete final token."""
        pending = self._pending + data
        offset = 0
        while token := _TOKEN.match(pending, offset):
            parameters, command, control, text = token.groups()
            if command:
                self._control_sequence(parameters, command)
            elif self.alternate:
                if control == b"\r":
                    self.cursor = Point(0, self.cursor.y)
                elif control == b"\n":
                    self.cursor = Point(self.cursor.x, self.cursor.y + 1)
                elif text:
                    self._write(text)
            offset = token.end()
        self._pending = pending[offset:]

    def plain_text(self) -> str:
        """Return currently displayed rows without trailing spaces."""
        return "\n".join(
            "".join(cell.grapheme for cell in row if not cell.continuation).rstrip(" ")
            for row in self._canvas.rows()
        )

    @property
    def style(self) -> Style:
        """The live SGR style state, stamped onto every cell text runs paint."""
        return self._style

    def region_text(self, rect: Rect) -> str:
        """Visible cell text of one clipped rectangle, trailing spaces trimmed.

        Continuation cells are skipped, so a wide grapheme contributes its
        glyph once for its two-column footprint. Rows are '\\n'-joined; an
        empty clipped region yields "".
        """
        clip = self._clip_to_screen(rect)
        grid = self._canvas.rows()
        rows = []
        for y in range(clip.top, clip.bottom):
            row = "".join(
                cell.grapheme
                for cell in grid[y][clip.left : clip.right]
                if not cell.continuation
            )
            rows.append(row.rstrip(" "))
        return "\n".join(rows)

    def region_foreground_codes(self, rect: Rect) -> str:
        """Per-lead-cell foreground tokens of one clipped rectangle.

        "." default, one hex digit for the 16 named colors, "i" + two hex
        digits for the 256-palette, "r" + six hex digits (rrggbb) for
        truecolor. Tokens are space-separated within a row; trailing default
        tokens are trimmed like the text band's trailing spaces.
        """
        return self._region_color_codes(rect, foreground=True)

    def region_background_codes(self, rect: Rect) -> str:
        """Per-lead-cell background tokens of one clipped rectangle."""
        return self._region_color_codes(rect, foreground=False)

    def region_attribute_codes(self, rect: Rect) -> str:
        """Per-lead-cell attribute tokens of one clipped rectangle.

        Three lowercase hex digits of the AVUI attribute bit set
        ("000".."1ff"); trailing "000" tokens are trimmed.
        """
        clip = self._clip_to_screen(rect)
        grid = self._canvas.rows()
        rows = []
        for y in range(clip.top, clip.bottom):
            tokens = [
                _attr_token(cell.style.attrs)
                for cell in grid[y][clip.left : clip.right]
                if not cell.continuation
            ]
            while tokens and tokens[-1] == "000":
                tokens.pop()
            rows.append(" ".join(tokens))
        return "\n".join(rows)

    def _write(self, data: bytes) -> None:
        position = self.cursor
        for cluster in graphemes(data.decode("utf-8", errors="replace")):
            width = grapheme_width(cluster, self._text_policy)
            if not width:
                continue
            if self._canvas.in_bounds(position):
                self._canvas.set_cell(
                    position, Cell(cluster, width=width, style=self._style)
                )
            position = Point(position.x + width, position.y)
        self.cursor = position

    def _control_sequence(self, parameters: bytes, command: bytes) -> None:
        if command == b"m":
            # SGR updates the live style state unconditionally: a terminal's
            # style persists across clear and alternate-screen transitions.
            self._style = _apply_sgr(parameters, Style(), self._style)
        elif command in (b"h", b"l") and parameters in (b"?1049", b"?25"):
            enabled = command == b"h"
            if parameters == b"?25":
                self.cursor_visible = enabled
            else:
                self.alternate = enabled
                if enabled:
                    self._canvas.clear()
                    self.cursor = Point()
        elif self.alternate and command == b"H":
            row, separator, column = parameters.partition(b";")
            if (not row or row.isdigit()) and (not column or (separator and column.isdigit())):
                self.cursor = Point(max(0, int(column or b"1") - 1), max(0, int(row or b"1") - 1))
        elif self.alternate and command == b"J" and parameters in (b"2", b"3"):
            self._canvas.clear()

    def _clip_to_screen(self, rect: Rect) -> Rect:
        """Clip a rect to the canvas, mirroring Canvas.set_cell bounds."""
        size = self._canvas.size
        left = max(rect.left, 0)
        top = max(rect.top, 0)
        right = min(rect.left + rect.size.width, size.width)
        bottom = min(rect.top + rect.size.height, size.height)
        if right <= left or bottom <= top:
            return Rect.from_xywh(left, top, 0, 0)
        return Rect.from_xywh(left, top, right - left, bottom - top)

    def _region_color_codes(self, rect: Rect, *, foreground: bool) -> str:
        clip = self._clip_to_screen(rect)
        grid = self._canvas.rows()
        rows = []
        for y in range(clip.top, clip.bottom):
            tokens = [
                _color_token(cell.style.fg if foreground else cell.style.bg)
                for cell in grid[y][clip.left : clip.right]
                if not cell.continuation
            ]
            while tokens and tokens[-1] == ".":
                tokens.pop()
            rows.append(" ".join(tokens))
        return "\n".join(rows)
