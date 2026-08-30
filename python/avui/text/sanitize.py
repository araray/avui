"""Display-safe untrusted-text sanitization (AVUI-TXT-002/006)."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum

from avui.render.style import Attr, Color, Style

from ._unicode import scalar_text
from .utf8 import DecodeStatus, REPLACEMENT_CHAR, decode_one
from .width import code_point_width

_ESCAPE = 0x1B
_BELL = 0x07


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
    selected = options or SanitizeOptions()
    tab_width = selected.tab_width or 1
    data = _source_bytes(value)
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
        elif codepoint < 0x20 or codepoint == 0x7F or 0x80 <= codepoint <= 0x9F:
            rendered, width = _control_text(codepoint, selected)
            output.append(rendered)
            column += width
        else:
            output.append(chr(codepoint))
            column += code_point_width(codepoint)
    return "".join(output)


@dataclass(frozen=True, slots=True)
class StyledTextSpan:
    byte_offset: int
    byte_length: int
    style: Style


@dataclass(frozen=True, slots=True)
class StyledText:
    text: str
    spans: tuple[StyledTextSpan, ...]


def _set_attr(style: Style, base: Style, attr: Attr, enabled: bool) -> Style:
    attrs = style.attrs | attr if enabled or base.attrs & attr else style.attrs & ~attr
    return replace(style, attrs=attrs)


def _parameters(value: bytes) -> list[int] | None:
    if not value:
        return [0]
    parameters: list[int] = []
    for field in value.split(b";"):
        if not field:
            parameters.append(0)
            continue
        if not field.isdigit():
            return None
        parsed = int(field)
        if parsed > 2**31 - 1:
            return None
        parameters.append(parsed)
    return parameters


def _extended_color(values: list[int], index: int) -> tuple[Color | None, int, bool]:
    if index + 1 >= len(values):
        return None, index, False
    mode = values[index + 1]
    index += 1
    if mode == 5 and index + 1 < len(values):
        color = values[index + 1]
        return (
            (Color.indexed(color), index + 1, True)
            if 0 <= color <= 255
            else (None, index + 1, False)
        )
    if mode == 2 and index + 3 < len(values):
        channels = values[index + 1 : index + 4]
        if all(0 <= channel <= 255 for channel in channels):
            return Color.rgb(*channels), index + 3, True
        return None, index + 3, False
    return None, index, False


def _apply_sgr(parameters: bytes, base: Style, style: Style) -> Style:
    values = _parameters(parameters)
    if values is None:
        return style
    index = 0
    while index < len(values):
        value = values[index]
        if value == 0:
            style = base
        elif value == 1:
            style = replace(style, attrs=style.attrs | Attr.BOLD)
        elif value == 2:
            style = replace(style, attrs=style.attrs | Attr.DIM)
        elif value == 3:
            style = replace(style, attrs=style.attrs | Attr.ITALIC)
        elif value == 4:
            style = replace(style, attrs=style.attrs | Attr.UNDERLINE)
        elif value == 5:
            style = replace(style, attrs=style.attrs | Attr.BLINK)
        elif value == 7:
            style = replace(style, attrs=style.attrs | Attr.REVERSE)
        elif value == 9:
            style = replace(style, attrs=style.attrs | Attr.STRIKE)
        elif value == 22:
            style = _set_attr(
                _set_attr(style, base, Attr.BOLD, False), base, Attr.DIM, False
            )
        elif value == 23:
            style = _set_attr(style, base, Attr.ITALIC, False)
        elif value == 24:
            style = _set_attr(style, base, Attr.UNDERLINE, False)
        elif value == 25:
            style = _set_attr(style, base, Attr.BLINK, False)
        elif value == 27:
            style = _set_attr(style, base, Attr.REVERSE, False)
        elif value == 29:
            style = _set_attr(style, base, Attr.STRIKE, False)
        elif 30 <= value <= 37:
            style = replace(style, fg=Color.named(value - 30))
        elif 90 <= value <= 97:
            style = replace(style, fg=Color.named(value - 90 + 8))
        elif value == 38:
            color, index, valid = _extended_color(values, index)
            if valid:
                style = replace(style, fg=color)
        elif value == 39:
            style = replace(style, fg=base.fg)
        elif 40 <= value <= 47:
            style = replace(style, bg=Color.named(value - 40))
        elif 100 <= value <= 107:
            style = replace(style, bg=Color.named(value - 100 + 8))
        elif value == 48:
            color, index, valid = _extended_color(values, index)
            if valid:
                style = replace(style, bg=color)
        elif value == 49:
            style = replace(style, bg=base.bg)
        index += 1
    return style


def _consume_string(data: bytes, begin: int) -> int:
    index = begin
    while index < len(data):
        if data[index] == _BELL:
            return index + 1
        if (
            data[index] == _ESCAPE
            and index + 1 < len(data)
            and data[index + 1] == ord("\\")
        ):
            return index + 2
        index += 1
    return len(data)


def sanitize_sgr(
    value: str | bytes,
    base: Style | None = None,
    options: SanitizeOptions | None = None,
) -> StyledText:
    base_style = base or Style()
    selected = options or SanitizeOptions()
    tab_width = selected.tab_width or 1
    data = _source_bytes(value)
    style = base_style
    text_parts: list[str] = []
    spans: list[StyledTextSpan] = []
    byte_length = 0
    column = 0

    def append_styled(fragment: str) -> None:
        nonlocal byte_length
        if not fragment:
            return
        fragment_length = len(fragment.encode("utf-8"))
        text_parts.append(fragment)
        if (
            spans
            and spans[-1].style == style
            and spans[-1].byte_offset + spans[-1].byte_length == byte_length
        ):
            spans[-1] = replace(
                spans[-1], byte_length=spans[-1].byte_length + fragment_length
            )
        else:
            spans.append(StyledTextSpan(byte_length, fragment_length, style))
        byte_length += fragment_length

    index = 0
    while index < len(data):
        if data[index] == _ESCAPE:
            if index + 1 >= len(data):
                break
            next_byte = data[index + 1]
            if next_byte == ord("["):
                end = index + 2
                while end < len(data) and 0x30 <= data[end] <= 0x3F:
                    end += 1
                while end < len(data) and _is_intermediate(data[end]):
                    end += 1
                if end >= len(data) or not 0x40 <= data[end] <= 0x7E:
                    break
                if data[end] == ord("m"):
                    style = _apply_sgr(data[index + 2 : end], base_style, style)
                index = end + 1
                continue
            if next_byte in map(ord, ("]", "P", "X", "^", "_")):
                index = _consume_string(data, index + 2)
                continue
            end = index + 1
            while end < len(data) and _is_intermediate(data[end]):
                end += 1
            index = end + 1 if end < len(data) else len(data)
            continue

        decoded = decode_one(data, index)
        if decoded.status is DecodeStatus.OK:
            codepoint = decoded.code_point
            fragment = data[index : index + decoded.length].decode("utf-8")
            index += decoded.length
        else:
            codepoint = 0xFFFD
            fragment = REPLACEMENT_CHAR
            index += decoded.length if decoded.status is DecodeStatus.INVALID else 1
        if codepoint == ord("\t"):
            spaces = tab_width - (column % tab_width)
            append_styled(" " * spaces)
            column += spaces
        elif codepoint == ord("\n"):
            append_styled("\n")
            column = 0
        elif codepoint < 0x20 or codepoint == 0x7F or 0x80 <= codepoint <= 0x9F:
            rendered, width = _control_text(codepoint, selected)
            append_styled(rendered)
            column += width
        else:
            append_styled(fragment)
            column += code_point_width(codepoint)
    return StyledText("".join(text_parts), tuple(spans))
