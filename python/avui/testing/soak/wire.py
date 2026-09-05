"""Firehose wire format shared by the generator, config, and harness.

Record ``i`` is ``{"i":"<10-digit index>","pad":"<97 derived chars>"}`` plus a
newline, so every line is exactly :data:`LINE_WIDTH` bytes, byte volumes are
exact, and every line parses under the strict JSONL parser. The encoding is
pure and deterministic; it retains nothing.
"""

from __future__ import annotations

from avui.errors import ArgumentError

LINE_WIDTH = 125
_INDEX_DIGITS = 10
_PAD_WIDTH = 97


def pad_field(index: int) -> str:
    """Return the deterministic 97-character padding for one record."""

    return (f"{index:0{_INDEX_DIGITS}d}" * 10)[:_PAD_WIDTH]


def line_bytes(index: int) -> bytes:
    """Return the exact fixed-width JSONL encoding of record ``index``."""

    if type(index) is not int or index < 0:
        raise ArgumentError(
            "firehose line index must be a non-negative integer",
            parameter="index",
            source="avui.testing.soak.wire.line_bytes",
            context={"actual_type": type(index).__name__},
        )
    index_text = f"{index:0{_INDEX_DIGITS}d}"
    return f'{{"i":"{index_text}","pad":"{pad_field(index)}"}}\n'.encode("ascii")


__all__ = ["LINE_WIDTH", "line_bytes", "pad_field"]
