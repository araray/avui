"""Strict and incremental UTF-8 decoding with maximal-subpart replacement."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

REPLACEMENT_CHAR = "\ufffd"


class DecodeStatus(str, Enum):
    OK = "ok"
    INVALID = "invalid"
    TRUNCATED = "truncated"


@dataclass(frozen=True, slots=True)
class DecodeResult:
    code_point: int = 0
    length: int = 0
    status: DecodeStatus = DecodeStatus.INVALID


def decode_one(data: bytes, position: int = 0) -> DecodeResult:
    if position < 0:
        raise ValueError("UTF-8 position must be non-negative")
    if position >= len(data):
        return DecodeResult(status=DecodeStatus.TRUNCATED)
    lead = data[position]
    if lead < 0x80:
        return DecodeResult(lead, 1, DecodeStatus.OK)

    if 0xC2 <= lead <= 0xDF:
        length, low, high, codepoint = 2, 0x80, 0xBF, lead & 0x1F
    elif lead == 0xE0:
        length, low, high, codepoint = 3, 0xA0, 0xBF, lead & 0x0F
    elif 0xE1 <= lead <= 0xEC:
        length, low, high, codepoint = 3, 0x80, 0xBF, lead & 0x0F
    elif lead == 0xED:
        length, low, high, codepoint = 3, 0x80, 0x9F, lead & 0x0F
    elif 0xEE <= lead <= 0xEF:
        length, low, high, codepoint = 3, 0x80, 0xBF, lead & 0x0F
    elif lead == 0xF0:
        length, low, high, codepoint = 4, 0x90, 0xBF, lead & 0x07
    elif 0xF1 <= lead <= 0xF3:
        length, low, high, codepoint = 4, 0x80, 0xBF, lead & 0x07
    elif lead == 0xF4:
        length, low, high, codepoint = 4, 0x80, 0x8F, lead & 0x07
    else:
        return DecodeResult(length=1, status=DecodeStatus.INVALID)

    available = len(data) - position - 1
    check = min(available, length - 1)
    continuations = 0
    for offset in range(check):
        value = data[position + 1 + offset]
        minimum = low if offset == 0 else 0x80
        maximum = high if offset == 0 else 0xBF
        if not minimum <= value <= maximum:
            break
        codepoint = (codepoint << 6) | (value & 0x3F)
        continuations += 1
    if continuations < check:
        return DecodeResult(length=1 + continuations, status=DecodeStatus.INVALID)
    if available < length - 1:
        return DecodeResult(status=DecodeStatus.TRUNCATED)
    return DecodeResult(codepoint, length, DecodeStatus.OK)


def is_valid_utf8(data: bytes) -> bool:
    position = 0
    while position < len(data):
        result = decode_one(data, position)
        if result.status is not DecodeStatus.OK:
            return False
        position += result.length
    return True


def decode_utf8(data: bytes) -> str:
    output: list[str] = []
    position = 0
    while position < len(data):
        result = decode_one(data, position)
        if result.status is DecodeStatus.OK:
            output.append(chr(result.code_point))
            position += result.length
        else:
            output.append(REPLACEMENT_CHAR)
            position += result.length if result.status is DecodeStatus.INVALID else 1
    return "".join(output)


class Utf8Decoder:
    """Incremental decoder with at most three pending bytes."""

    __slots__ = ("_pending",)

    def __init__(self) -> None:
        self._pending = b""

    @property
    def has_pending(self) -> bool:
        return bool(self._pending)

    def feed(self, data: bytes) -> str:
        source = self._pending + data
        self._pending = b""
        output: list[str] = []
        position = 0
        while position < len(source):
            result = decode_one(source, position)
            if result.status is DecodeStatus.OK:
                output.append(chr(result.code_point))
                position += result.length
            elif result.status is DecodeStatus.INVALID:
                output.append(REPLACEMENT_CHAR)
                position += result.length
            else:
                self._pending = source[position:]
                break
        return "".join(output)

    def finish(self) -> str:
        if not self._pending:
            return ""
        self._pending = b""
        return REPLACEMENT_CHAR
