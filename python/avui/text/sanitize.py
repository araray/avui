"""Display-safe untrusted-text sanitization (AVUI-TXT-002/006)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

from ._unicode import scalar_text
from .utf8 import DecodeStatus, REPLACEMENT_CHAR, decode_one
from .width import code_point_width

_ESCAPE = 0x1B
_BELL = 0x07
# LF passes through. All other C0 and C1 controls, DEL, and lone surrogates
# need the sanitizer, including tabs whose expansion depends on the column.
_NEEDS_SANITIZING = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\ud800-\udfff]")


class ControlPolicy(str, Enum):
    REPLACEMENT_CHAR = "replacement-char"
    CARET_NOTATION = "caret-notation"
    DROP = "drop"


@dataclass(frozen=True, slots=True)
class SanitizeOptions:
    control: ControlPolicy = ControlPolicy.REPLACEMENT_CHAR
    tab_width: int = 8
    preserve_tabs: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.control, ControlPolicy):
            raise ValueError("control must be a ControlPolicy")
        if type(self.tab_width) is not int or not 0 <= self.tab_width <= 255:
            raise ValueError("tab_width must be in range 0..255")
        if type(self.preserve_tabs) is not bool:
            raise TypeError("preserve_tabs must be a boolean")


def _source_bytes(value: str | bytes) -> bytes:
    if isinstance(value, bytes):
        return value
    return scalar_text(value).encode("utf-8")


def _is_intermediate(value: int) -> bool:
    return 0x20 <= value <= 0x2F


def _ansi_sequence_length(data: bytes, index: int) -> int:
    if index + 1 >= len(data):
        return 1
    next_byte = data[index + 1]
    if next_byte == ord("["):
        end = index + 2
        while end < len(data) and 0x30 <= data[end] <= 0x3F:
            end += 1
        while end < len(data) and _is_intermediate(data[end]):
            end += 1
        if end < len(data) and 0x40 <= data[end] <= 0x7E:
            return end - index + 1
        return len(data) - index
    if next_byte == ord("]"):
        end = index + 2
        while end < len(data):
            if data[end] == _BELL:
                return end - index + 1
            if (
                data[end] == _ESCAPE
                and end + 1 < len(data)
                and data[end + 1] == ord("\\")
            ):
                return end - index + 2
            end += 1
        return len(data) - index
    if next_byte in map(ord, ("P", "X", "^", "_")):
        end = index + 2
        while end < len(data):
            if (
                data[end] == _ESCAPE
                and end + 1 < len(data)
                and data[end + 1] == ord("\\")
            ):
                return end - index + 2
            end += 1
        return len(data) - index
    if _is_intermediate(next_byte) or 0x30 <= next_byte <= 0x7E:
        end = index + 1
        while end < len(data) and _is_intermediate(data[end]):
            end += 1
        if end < len(data) and 0x30 <= data[end] <= 0x7E:
            return end - index + 1
        return len(data) - index
    return 1


def _control_text(codepoint: int, options: SanitizeOptions) -> tuple[str, int]:
    if options.control is ControlPolicy.DROP:
        return "", 0
    if options.control is ControlPolicy.CARET_NOTATION and codepoint < 0x80:
        suffix = "?" if codepoint == 0x7F else chr(ord("@") + codepoint)
        return "^" + suffix, 2
    return REPLACEMENT_CHAR, 1


def sanitize(value: str | bytes, options: SanitizeOptions | None = None) -> str:
    """Return display-safe text with terminal control sequences removed."""

    if type(value) is str and _NEEDS_SANITIZING.search(value) is None:
        return value

    selected = options or SanitizeOptions()
    tab_width = selected.tab_width or 1
    data = _source_bytes(value)
    if data.isascii():
        text = data.decode("ascii")
        if text.isprintable():
            # Printable ASCII contains neither escapes nor column-dependent controls.
            return text
    output: list[str] = []
    column = 0
    index = 0
    while index < len(data):
        if data[index] == _ESCAPE:
            index += _ansi_sequence_length(data, index)
            continue
        decoded = decode_one(data, index)
        if decoded.status is DecodeStatus.OK:
            codepoint = decoded.code_point
            index += decoded.length
        else:
            codepoint = 0xFFFD
            index += decoded.length if decoded.status is DecodeStatus.INVALID else 1
        if codepoint == ord("\t"):
            if selected.preserve_tabs:
                output.append("\t")
                column += tab_width - (column % tab_width)
                continue
            spaces = tab_width - (column % tab_width)
            output.append(" " * spaces)
            column += spaces
        elif codepoint == ord("\n"):
            output.append("\n")
            column = 0
        elif codepoint == ord("\r") and index < len(data) and data[index] == ord(
            "\n"
        ):
            # CRLF is the RFC 4180 record separator: it passes through as a
            # single newline (the record parsers split on it) instead of
            # being control-rendered, which corrupted CRLF-authored files.
            output.append("\n")
            index += 1
            column = 0
        elif codepoint < 0x20 or codepoint == 0x7F or 0x80 <= codepoint <= 0x9F:
            rendered, width = _control_text(codepoint, selected)
            output.append(rendered)
            column += width
        else:
            output.append(chr(codepoint))
            column += code_point_width(codepoint)
    return "".join(output)


__all__ = ["ControlPolicy", "SanitizeOptions", "sanitize"]
