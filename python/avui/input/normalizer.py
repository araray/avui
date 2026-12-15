"""Bounded raw VT input normalization (AVUI-EVT-004/005)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from avui.text import graphemes

from .keys import KeyChord, make_chord

if TYPE_CHECKING:
    from avui.runtime.clock import Clock
    from avui.runtime.event import Event, EventEmitter


PASTE_CAP_BYTES = 1024 * 1024
MAX_SEQUENCE_BYTES = 64
ESC_DELAY_MS = 25
_PASTE_END = b"\x1b[201~"


@dataclass(frozen=True, slots=True)
class NormalizerConfig:
    esc_delay_ms: int = ESC_DELAY_MS
    paste_cap_bytes: int = PASTE_CAP_BYTES
    max_sequence_bytes: int = MAX_SEQUENCE_BYTES
    # CSI u associated-text parameters are decoded only while the kitty
    # flag-16 push is in force (AVUI-BCK-016); when False the text
    # parameter is ignored and the sequence decodes as a key.
    kitty_associated_text: bool = True

    def __post_init__(self) -> None:
        if type(self.esc_delay_ms) is not int or self.esc_delay_ms < 0:
            raise ValueError("esc_delay_ms must be a non-negative integer")
        for name, value in (
            ("paste_cap_bytes", self.paste_cap_bytes),
            ("max_sequence_bytes", self.max_sequence_bytes),
        ):
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if type(self.kitty_associated_text) is not bool:
            raise TypeError("kitty_associated_text must be a boolean")


@dataclass(frozen=True, slots=True)
class NormalizeResult:
    events: tuple[Event, ...] = ()
    shutdown_requested: bool = False


_StepKind = Literal[
    "incomplete",
    "key",
    "text",
    "paste",
    "mouse",
    "drop",
]


@dataclass(frozen=True, slots=True)
class _Step:
    kind: _StepKind = "incomplete"
    consumed: int = 0
    chord: KeyChord | None = None
    text: str = ""
    repeat: bool = False
    button: int = 0
    x: int = 0
    y: int = 0
    pixel_x: int = -1
    pixel_y: int = -1
    mouse_release: bool = False


_TILDE_KEYS = {
    1: "Home",
    2: "Insert",
    3: "Delete",
    4: "End",
    5: "PageUp",
    6: "PageDown",
    7: "Home",
    8: "End",
    11: "F1",
    12: "F2",
    13: "F3",
    14: "F4",
    15: "F5",
    17: "F6",
    18: "F7",
    19: "F8",
    20: "F9",
    21: "F10",
    23: "F11",
    24: "F12",
    25: "F13",
    26: "F14",
    28: "F15",
    29: "F16",
    31: "F17",
    32: "F18",
    33: "F19",
    34: "F20",
    35: "F21",
    36: "F22",
    37: "F23",
    38: "F24",
}

_LETTER_KEYS = {
    ord("A"): "Up",
    ord("B"): "Down",
    ord("C"): "Right",
    ord("D"): "Left",
    ord("H"): "Home",
    ord("F"): "End",
    ord("P"): "F1",
    ord("Q"): "F2",
    ord("R"): "F3",
    ord("S"): "F4",
}

_KITTY_KEYS = {
    57344: "Esc",
    57345: "Enter",
    57346: "Tab",
    57347: "Backspace",
    57348: "Insert",
    57349: "Delete",
    57350: "Left",
    57351: "Right",
    57352: "Up",
    57353: "Down",
    57354: "PageUp",
    57355: "PageDown",
    57356: "Home",
    57357: "End",
}


def _parameter(field: bytes, fallback: int) -> int:
    if not field:
        return fallback
    try:
        return int(field.decode("ascii"))
    except (UnicodeDecodeError, ValueError):
        return fallback


def _code_point(field: bytes) -> int | None:
    value = _parameter(field, -1)
    if value < 0 or value > 0x10FFFF or 0xD800 <= value <= 0xDFFF:
        return None
    return value


def _modifiers(parameter: int) -> tuple[str, ...]:
    bits = parameter - 1 if parameter > 1 else 0
    return tuple(
        name
        for bit, name in ((1, "shift"), (2, "alt"), (4, "ctrl"), (8, "meta"))
        if bits & bit
    )


def _kitty_modifiers(encoded: int) -> tuple[str, ...]:
    bits = encoded - 1 if encoded > 0 else 0
    modifiers = [
        name for bit, name in ((1, "shift"), (2, "alt"), (4, "ctrl")) if bits & bit
    ]
    if bits & (8 | 16 | 32):
        modifiers.append("meta")
    return tuple(modifiers)


def _control_chord(value: int) -> KeyChord:
    if value == 0x09:
        return make_chord("Tab")
    if value in {0x0A, 0x0D}:
        return make_chord("Enter")
    if value in {0x08, 0x7F}:
        return make_chord("Backspace")
    if value == 0:
        return make_chord("Space", ("ctrl",))
    if 1 <= value <= 0x1A:
        return make_chord(chr(ord("A") + value - 1), ("ctrl",))
    return make_chord(
        {0x1C: "\\", 0x1D: "]", 0x1E: "^", 0x1F: "_"}[value],
        ("ctrl",),
    )


def _decode_utf8(data: bytes, offset: int = 0) -> tuple[str, str, int]:
    """Return ``(status, text, consumed)`` for one UTF-8 scalar."""

    first = data[offset]
    if first < 0x80:
        return "ok", chr(first), 1
    if 0xC2 <= first <= 0xDF:
        length = 2
    elif 0xE0 <= first <= 0xEF:
        length = 3
    elif 0xF0 <= first <= 0xF4:
        length = 4
    else:
        return "invalid", "", 1
    if len(data) - offset < length:
        return "truncated", "", 0
    raw = data[offset : offset + length]
    if any(byte & 0xC0 != 0x80 for byte in raw[1:]):
        return "invalid", "", 1
    if (
        (first == 0xE0 and raw[1] < 0xA0)
        or (first == 0xED and raw[1] >= 0xA0)
        or (first == 0xF0 and raw[1] < 0x90)
        or (first == 0xF4 and raw[1] >= 0x90)
    ):
        return "invalid", "", 1
    try:
        return "ok", raw.decode("utf-8"), length
    except UnicodeDecodeError:
        return "invalid", "", 1


class InputNormalizer:
    """Incrementally convert raw terminal bytes to Schema 5.3 events."""

    def __init__(
        self,
        clock: Clock,
        emitter: EventEmitter,
        config: NormalizerConfig | None = None,
    ) -> None:
        self._clock = clock
        self._emitter = emitter
        self._config = config or NormalizerConfig()
        self._pending = b""
        self._pending_since = -1
        self._text = ""
        self._in_paste = False
        self._paste = bytearray()
        self._paste_received = 0
        self._paste_truncated = False
        # BCK-019: pixel decoding returns to cell coordinates across a
        # suspension; the backend re-affirms it on the next negotiation.
        self._pixel_bounds: tuple[int, int, int, int] | None = None

    def configure_pixel_mouse(
        self,
        pixel_width: int,
        pixel_height: int,
        columns: int,
        rows: int,
    ) -> None:
        """Decode SGR mouse coordinates as pixels clamped to the reported size."""

        for name, value in (
            ("pixel_width", pixel_width),
            ("pixel_height", pixel_height),
            ("columns", columns),
            ("rows", rows),
        ):
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        self._pixel_bounds = (pixel_width, pixel_height, columns, rows)

    def clear_pixel_mouse(self) -> None:
        """Return SGR mouse decoding to cell coordinates (BCK-019)."""

        self._pixel_bounds = None

    @property
    def holding(self) -> bool:
        return bool(self._pending)

    @property
    def esc_deadline_ms(self) -> int | None:
        if not self._pending or self._pending_since < 0:
            return None
        return self._pending_since + self._config.esc_delay_ms

    def reset(self) -> None:
        """Discard partial input across a managed terminal suspension."""

        self._pending = b""
        self._pending_since = -1
        self._text = ""
        self._in_paste = False
        self._paste.clear()
        self._paste_received = 0
        self._paste_truncated = False
        self._pixel_bounds = None

    def _decode_mouse_x10(self, data: bytes) -> _Step:
        if len(data) < 6:
            return _Step()
        button = data[3] - 32
        wheel = bool(button & 64)
        return _Step(
            "mouse",
            6,
            button=button,
            x=data[4] - 33,
            y=data[5] - 33,
            mouse_release=not wheel and button & 3 == 3,
        )

    def _decode_mouse_sgr(self, data: bytes) -> _Step:
        final = next(
            (position for position in range(3, len(data)) if data[position] in b"Mm"),
            -1,
        )
        if final < 0:
            return (
                _Step("drop", 1)
                if len(data) >= self._config.max_sequence_bytes
                else _Step()
            )
        fields = data[3:final].split(b";")
        if len(fields) != 3:
            return _Step("drop", final + 1)
        button = _parameter(fields[0], 0)
        mouse_release = data[final] == ord("m")
        if self._pixel_bounds is None:
            return _Step(
                "mouse",
                final + 1,
                button=button,
                x=_parameter(fields[1], 1) - 1,
                y=_parameter(fields[2], 1) - 1,
                mouse_release=mouse_release,
            )
        pixel_width, pixel_height, columns, rows = self._pixel_bounds
        pixel_x = min(max(_parameter(fields[1], 1) - 1, 0), pixel_width - 1)
        pixel_y = min(max(_parameter(fields[2], 1) - 1, 0), pixel_height - 1)
        return _Step(
            "mouse",
            final + 1,
            button=button,
            x=min(pixel_x * columns // pixel_width, columns - 1),
            y=min(pixel_y * rows // pixel_height, rows - 1),
            pixel_x=pixel_x,
            pixel_y=pixel_y,
            mouse_release=mouse_release,
        )

    def _decode_kitty(self, parameters: bytes, consumed: int) -> _Step:
        fields = parameters.split(b";")
        key_fields = fields[0].split(b":")
        key = _code_point(key_fields[0])
        if key is None:
            return _Step("drop", consumed)
        shifted = _code_point(key_fields[1]) if len(key_fields) > 1 else None

        encoded_modifiers = 1
        event_type = 1
        if len(fields) > 1 and fields[1]:
            modifier_fields = fields[1].split(b":", 1)
            encoded_modifiers = _parameter(modifier_fields[0], 1)
            if len(modifier_fields) > 1:
                event_type = _parameter(modifier_fields[1], 1)
        if event_type not in {1, 2}:
            return _Step("drop", consumed)
        modifiers = _kitty_modifiers(encoded_modifiers)

        # Associated text wins when present and the flag-16 push is in force
        # (AVUI-BCK-016); it may contain a complete composed grapheme
        # encoded as colon-separated Unicode scalar values.
        if (
            self._config.kitty_associated_text
            and len(fields) > 2
            and fields[2]
        ):
            associated = ""
            for field in fields[2].split(b":"):
                value = _code_point(field)
                if (
                    value is None
                    or value < 0x20
                    or value == 0x7F
                    or 0x80 <= value <= 0x9F
                ):
                    return _Step("drop", consumed)
                associated += chr(value)
            return _Step("text", consumed, text=associated)

        base = _KITTY_KEYS.get(key)
        if base is None and 57364 <= key < 57388:
            base = f"F{key - 57363}"
        if base is not None:
            return _Step(
                "key",
                consumed,
                chord=make_chord(base, modifiers),
                repeat=event_type == 2,
            )

        printable = shifted if "shift" in modifiers and shifted is not None else key
        modified = any(name in modifiers for name in ("ctrl", "alt", "meta"))
        if (
            not modified
            and printable >= 0x20
            and printable != 0x7F
            and not 0x80 <= printable <= 0x9F
        ):
            return _Step("text", consumed, text=chr(printable))
        if printable == ord(" "):
            return _Step("key", consumed, chord=make_chord("Space", modifiers))
        if 0x21 <= printable <= 0x7E:
            return _Step(
                "key",
                consumed,
                chord=make_chord(chr(printable), modifiers),
                repeat=event_type == 2,
            )
        return _Step("drop", consumed)

    def _decode_csi(self, data: bytes) -> _Step:
        if len(data) < 3:
            return _Step()
        if data[2] == ord("M"):
            return self._decode_mouse_x10(data)
        if data[2] == ord("<"):
            return self._decode_mouse_sgr(data)
        final = -1
        for position, value in enumerate(
            data[2 : self._config.max_sequence_bytes], start=2
        ):
            if 0x40 <= value <= 0x7E:
                final = position
                break
            if value < 0x20 or value > 0x3F:
                return _Step("key", 1, chord=make_chord("Esc"))
        if final < 0:
            return (
                _Step("drop", 1)
                if len(data) >= self._config.max_sequence_bytes
                else _Step()
            )
        final_byte = data[final]
        parameters = data[2:final]
        if final_byte == ord("u"):
            return self._decode_kitty(parameters, final + 1)
        values = [_parameter(field, 0) for field in parameters.split(b";")]
        first = values[0] if values else 0
        if final_byte == ord("~"):
            if first == 200:
                return _Step("paste", final + 1)
            base = _TILDE_KEYS.get(first)
            if base is None:
                return _Step("drop", final + 1)
            modifiers = _modifiers(values[1]) if len(values) > 1 else ()
            return _Step("key", final + 1, chord=make_chord(base, modifiers))
        if final_byte == ord("Z"):
            shifted_modifiers = list(_modifiers(values[1]) if len(values) > 1 else ())
            shifted_modifiers.append("shift")
            return _Step("key", final + 1, chord=make_chord("Tab", shifted_modifiers))
        base = _LETTER_KEYS.get(final_byte)
        if base is not None:
            if len(values) > 1 and first <= 1:
                key_modifiers = _modifiers(values[1])
            elif len(values) > 2:
                key_modifiers = _modifiers(values[2])
            else:
                key_modifiers = ()
            return _Step("key", final + 1, chord=make_chord(base, key_modifiers))
        return _Step("drop", final + 1)

    def _decode_escape(self, data: bytes) -> _Step:
        if len(data) == 1:
            return _Step()
        second = data[1]
        if second == ord("P"):
            expired = self._pending_since >= 0 and (
                self._clock.now_ms - self._pending_since >= self._config.esc_delay_ms
            )
            dcs_prefix = len(data) >= 4 and data[2:4] == b">|"
            if len(data) == 2 or (
                len(data) >= 3 and data[2] == ord(">") and not dcs_prefix
            ):
                return (
                    _Step("key", 2, chord=make_chord("P", ("alt",)))
                    if expired
                    else _Step()
                )
            if dcs_prefix:
                end = data.find(b"\x1b\\", 4)
                if end >= 0:
                    return _Step("drop", end + 2)
                if len(data) >= self._config.max_sequence_bytes:
                    return _Step("drop", self._config.max_sequence_bytes)
                return (
                    _Step("key", 2, chord=make_chord("P", ("alt",)))
                    if expired
                    else _Step()
                )
        if second == ord("["):
            return self._decode_csi(data)
        if second == ord("O"):
            if len(data) < 3:
                return _Step()
            base = _LETTER_KEYS.get(data[2])
            return (
                _Step("key", 3, chord=make_chord(base))
                if base is not None
                else _Step("key", 1, chord=make_chord("Esc"))
            )
        if second == 0x1B:
            return _Step("key", 1, chord=make_chord("Esc"))
        if second < 0x20 or second == 0x7F:
            chord = _control_chord(second)
            return _Step(
                "key",
                2,
                chord=make_chord(chord.base, (*chord.modifiers, "alt")),
            )
        status, text, consumed = _decode_utf8(data, 1)
        if status == "truncated":
            return _Step()
        if status != "ok" or not ("!" <= text <= "~"):
            return _Step("key", 1, chord=make_chord("Esc"))
        modifiers = ["alt"]
        if text.isupper():
            modifiers.append("shift")
        return _Step(
            "key",
            consumed + 1,
            chord=make_chord(text, modifiers),
        )

    def _decode_step(self, data: bytes) -> _Step:
        first = data[0]
        if first == 0x1B:
            return self._decode_escape(data)
        if first < 0x20 or first == 0x7F:
            return _Step("key", 1, chord=_control_chord(first))
        status, text, consumed = _decode_utf8(data)
        if status == "truncated":
            return _Step()
        if status == "invalid":
            return _Step("drop", consumed)
        if 0x80 <= ord(text) <= 0x9F:
            return _Step("drop", consumed)
        return _Step("text", consumed, text=text)

    def _flush_text(self, output: list[Event]) -> None:
        if not self._text:
            return
        output.extend(
            self._emitter.emit("input.text", {"text": cluster})
            for cluster in graphemes(self._text)
        )
        self._text = ""

    def _emit_key(self, output: list[Event], step: _Step) -> None:
        assert step.chord is not None
        self._flush_text(output)
        output.append(
            self._emitter.emit(
                "input.key.pressed",
                {
                    "key": step.chord.canonical,
                    "text": None,
                    "repeat": step.repeat,
                },
                modifiers=step.chord.modifiers,
            )
        )

    def _emit_mouse(self, output: list[Event], step: _Step) -> None:
        self._flush_text(output)
        wheel = bool(step.button & 64)
        motion = bool(step.button & 32)
        code = step.button & 3
        delta_x = 0
        delta_y = 0
        if wheel:
            event_type = "input.mouse.wheel"
            if code == 0:
                delta_y = 1
            elif code == 1:
                delta_y = -1
            elif code == 2:
                delta_x = -1
            else:
                delta_x = 1
        elif motion:
            event_type = "input.mouse.moved"
        elif step.mouse_release:
            event_type = "input.mouse.released"
        else:
            event_type = "input.mouse.pressed"
        button = "none" if wheel else ("left", "middle", "right", "none")[code]
        modifiers = tuple(
            name
            for bit, name in ((4, "shift"), (8, "alt"), (16, "ctrl"))
            if step.button & bit
        )
        payload = {
            "x": step.x,
            "y": step.y,
            "button": button,
            "delta_x": delta_x,
            "delta_y": delta_y,
            "capture": False,
        }
        if step.pixel_x >= 0:
            payload["pixel"] = {"x": step.pixel_x, "y": step.pixel_y}
        event = self._emitter.emit(
            event_type,
            payload,
            modifiers=modifiers,
        )
        if event_type == "input.mouse.moved" and output:
            previous = output[-1]
            if (
                previous.type == event_type
                and previous.modifiers == event.modifiers
                and previous.payload.get("button") == button
            ):
                output[-1] = event
                return
        output.append(event)

    def _consume_paste(self, output: list[Event]) -> bool:
        end = self._pending.find(_PASTE_END)
        if end < 0:
            hold = 0
            for length in range(1, min(len(_PASTE_END), len(self._pending) + 1)):
                if self._pending.endswith(_PASTE_END[:length]):
                    hold = length
            content_length = len(self._pending) - hold
        else:
            content_length = end
        content = self._pending[:content_length]
        room = max(self._config.paste_cap_bytes - len(self._paste), 0)
        self._paste.extend(content[:room])
        self._paste_received += len(content)
        self._paste_truncated |= len(content) > room
        self._pending = self._pending[content_length:]
        if end < 0:
            return False
        self._pending = self._pending[len(_PASTE_END) :]
        text = bytes(self._paste).decode("utf-8", "replace")
        output.append(
            self._emitter.emit(
                "input.paste",
                {
                    "text": text,
                    "size": self._paste_received,
                    "truncated": self._paste_truncated,
                },
            )
        )
        self._in_paste = False
        self._paste.clear()
        self._paste_received = 0
        self._paste_truncated = False
        return True

    def _process(self, output: list[Event], *, resolve_held: bool) -> None:
        while self._pending:
            if self._in_paste:
                if not self._consume_paste(output):
                    break
                continue
            step = self._decode_step(self._pending)
            if step.kind == "incomplete":
                if not resolve_held:
                    break
                if self._pending[0] == 0x1B:
                    self._emit_key(
                        output,
                        _Step("key", 1, chord=make_chord("Esc")),
                    )
                    self._pending = self._pending[1:]
                    continue
                self._pending = b""
                break
            self._pending = self._pending[step.consumed :]
            if step.kind == "key":
                self._emit_key(output, step)
            elif step.kind == "text":
                self._text += step.text
            elif step.kind == "paste":
                self._flush_text(output)
                self._in_paste = True
                self._paste.clear()
                self._paste_received = 0
                self._paste_truncated = False
            elif step.kind == "mouse":
                self._emit_mouse(output, step)
        self._flush_text(output)
        if not self._pending:
            self._pending_since = -1
        elif self._pending_since < 0:
            self._pending_since = self._clock.now_ms

    @staticmethod
    def _bytes(value: bytes | bytearray | memoryview) -> bytes:
        if not isinstance(value, (bytes, bytearray, memoryview)):
            raise TypeError("terminal input must be bytes-like")
        return bytes(value)

    def feed(self, value: bytes | bytearray | memoryview) -> NormalizeResult:
        data = self._bytes(value)
        output: list[Event] = []
        if (
            self._pending
            and self._pending_since >= 0
            and (self._clock.now_ms - self._pending_since >= self._config.esc_delay_ms)
        ):
            self._process(output, resolve_held=True)
        if self._pending_since < 0 and data:
            self._pending_since = self._clock.now_ms
        self._pending += data
        self._process(output, resolve_held=False)
        return NormalizeResult(tuple(output))

    def poll_timeouts(self) -> NormalizeResult:
        output: list[Event] = []
        if (
            self._pending
            and self._pending_since >= 0
            and (self._clock.now_ms - self._pending_since >= self._config.esc_delay_ms)
        ):
            self._process(output, resolve_held=True)
        return NormalizeResult(tuple(output))

    def end_of_input(self) -> NormalizeResult:
        output: list[Event] = []
        if self._pending:
            self._process(output, resolve_held=True)
        self._flush_text(output)
        return NormalizeResult(tuple(output), shutdown_requested=True)
