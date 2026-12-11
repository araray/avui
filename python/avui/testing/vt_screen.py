"""Project AVUI's ANSI/VT output to visible text for terminal tests."""

from __future__ import annotations

import re

from avui.core import Point, Size
from avui.render import Canvas, Cell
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


class VtScreen:
    """Visible cells from AVUI's VT frames, including incremental updates."""

    def __init__(self, size: Size, *, text_policy: TextPolicy | None = None) -> None:
        self._canvas = Canvas(size)
        self._text_policy = text_policy
        self._pending = b""
        self.alternate = False
        self.cursor_visible = True
        self.cursor = Point()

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

    def _write(self, data: bytes) -> None:
        position = self.cursor
        for cluster in graphemes(data.decode("utf-8", errors="replace")):
            width = grapheme_width(cluster, self._text_policy)
            if not width:
                continue
            if self._canvas.in_bounds(position):
                self._canvas.set_cell(position, Cell(cluster, width=width))
            position = Point(position.x + width, position.y)
        self.cursor = position

    def _control_sequence(self, parameters: bytes, command: bytes) -> None:
        if command in (b"h", b"l") and parameters in (b"?1049", b"?25"):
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
