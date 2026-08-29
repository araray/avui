"""Platform-neutral Windows Console input translation (AVUI-BCK-014).

The native Win32 adapter turns ``INPUT_RECORD`` values into the typed facts in
this module.  The translator then emits the bounded VT byte stream already
consumed by :class:`avui.input.InputNormalizer`.  Keeping this layer free of
``ctypes`` and native constants makes the preferred VT and legacy Console
tiers share exactly one input-normalization path.
"""

from __future__ import annotations

from enum import Enum, IntFlag, auto

from .base import BackendError, BackendErrorKind
from .capabilities import MouseMode


MAX_BUFFERED_BYTES = 64 * 1024
_MAX_U64 = 2**64 - 1
_REPLACEMENT = "\N{REPLACEMENT CHARACTER}".encode()


class WindowsKey(Enum):
    OTHER = auto()
    UP = auto()
    DOWN = auto()
    RIGHT = auto()
    LEFT = auto()
    HOME = auto()
    END = auto()
    INSERT = auto()
    DELETE = auto()
    PAGE_UP = auto()
    PAGE_DOWN = auto()
    F1 = auto()
    F2 = auto()
    F3 = auto()
    F4 = auto()
    F5 = auto()
    F6 = auto()
    F7 = auto()
    F8 = auto()
    F9 = auto()
    F10 = auto()
    F11 = auto()
    F12 = auto()
    F13 = auto()
    F14 = auto()
    F15 = auto()
    F16 = auto()
    F17 = auto()
    F18 = auto()
    F19 = auto()
    F20 = auto()
    F21 = auto()
    F22 = auto()
    F23 = auto()
    F24 = auto()
    TAB = auto()
    ENTER = auto()
    BACKSPACE = auto()
    ESCAPE = auto()
    SPACE = auto()


class WindowsModifier(IntFlag):
    NONE = 0
    SHIFT = 1 << 0
    ALT = 1 << 1
    CONTROL = 1 << 2
    ALT_GR = 1 << 3


class WindowsMouseButton(IntFlag):
    NONE = 0
    LEFT = 1 << 0
    MIDDLE = 1 << 1
    RIGHT = 1 << 2


class WindowsMouseEvent(Enum):
    BUTTON = auto()
    MOVE = auto()
    WHEEL_VERTICAL = auto()
    WHEEL_HORIZONTAL = auto()


_FUNCTION_TILDE_CODES = {
    WindowsKey.F5: 15,
    WindowsKey.F6: 17,
    WindowsKey.F7: 18,
    WindowsKey.F8: 19,
    WindowsKey.F9: 20,
    WindowsKey.F10: 21,
    WindowsKey.F11: 23,
    WindowsKey.F12: 24,
    WindowsKey.F13: 25,
    WindowsKey.F14: 26,
    WindowsKey.F15: 28,
    WindowsKey.F16: 29,
    WindowsKey.F17: 31,
    WindowsKey.F18: 32,
    WindowsKey.F19: 33,
    WindowsKey.F20: 34,
    WindowsKey.F21: 35,
    WindowsKey.F22: 36,
    WindowsKey.F23: 37,
    WindowsKey.F24: 38,
}


def _modifier_parameter(modifiers: WindowsModifier) -> int:
    encoded = 1
    if modifiers & WindowsModifier.SHIFT:
        encoded += 1
    if modifiers & WindowsModifier.ALT:
        encoded += 2
    if modifiers & WindowsModifier.CONTROL:
        encoded += 4
    return encoded


def _mouse_modifier_bits(modifiers: WindowsModifier) -> int:
    encoded = 0
    if modifiers & WindowsModifier.SHIFT:
        encoded |= 4
    if modifiers & WindowsModifier.ALT:
        encoded |= 8
    if modifiers & WindowsModifier.CONTROL:
        encoded |= 16
    return encoded


def _mouse_button_code(buttons: WindowsMouseButton) -> int:
    if buttons & WindowsMouseButton.LEFT:
        return 0
    if buttons & WindowsMouseButton.MIDDLE:
        return 1
    if buttons & WindowsMouseButton.RIGHT:
        return 2
    return 3


def _changed_button(changed: WindowsMouseButton) -> WindowsMouseButton:
    for candidate in (
        WindowsMouseButton.LEFT,
        WindowsMouseButton.MIDDLE,
        WindowsMouseButton.RIGHT,
    ):
        if changed & candidate:
            return candidate
    return WindowsMouseButton.NONE


class WindowsInputTranslator:
    """Translate typed Console events into a bounded VT input stream."""

    MAX_BUFFERED_BYTES = MAX_BUFFERED_BYTES

    def __init__(self) -> None:
        self._focus_events = False
        self._mouse_mode = MouseMode.NONE
        self._previous_mouse_buttons = WindowsMouseButton.NONE
        self._pending_high_surrogate: int | None = None
        self._resize_pending = False
        self._pending = bytearray()
        self._dropped_bytes = 0

    @property
    def has_bytes(self) -> bool:
        return bool(self._pending)

    @property
    def has_resize(self) -> bool:
        return self._resize_pending

    @property
    def dropped_bytes(self) -> int:
        return self._dropped_bytes

    def set_modes(self, focus_events: bool, mouse: MouseMode) -> None:
        if type(focus_events) is not bool:
            raise TypeError("focus-events mode must be a boolean")
        if not isinstance(mouse, MouseMode):
            raise TypeError("mouse mode must be a MouseMode")
        self._focus_events = focus_events
        if mouse is not self._mouse_mode:
            self._previous_mouse_buttons = WindowsMouseButton.NONE
        self._mouse_mode = mouse

    def push_key(
        self,
        down: bool,
        repeat: int,
        key: WindowsKey,
        utf16: int,
        modifiers: WindowsModifier,
    ) -> None:
        if type(down) is not bool:
            raise TypeError("key direction must be a boolean")
        if type(repeat) is not int or not 0 <= repeat <= 0xFFFF:
            raise ValueError("key repeat must be an unsigned 16-bit integer")
        if not isinstance(key, WindowsKey):
            raise TypeError("key must be a WindowsKey")
        if type(utf16) is not int or not 0 <= utf16 <= 0xFFFF:
            raise ValueError("key text must be one UTF-16 code unit")
        self._validate_modifiers(modifiers)
        if not down or repeat == 0:
            return

        if self._pending_high_surrogate is not None and not self._is_low(utf16):
            self._flush_unpaired_surrogate()
        if self._append_named_key(key, repeat, modifiers):
            return

        alt = bool(modifiers & WindowsModifier.ALT) and not bool(
            modifiers & WindowsModifier.ALT_GR
        )
        if utf16 == 0:
            if key is WindowsKey.SPACE and modifiers & WindowsModifier.CONTROL:
                self._append_code_point(0, repeat, alt)
            return
        if self._is_high(utf16):
            self._pending_high_surrogate = utf16
            return
        if self._is_low(utf16):
            if self._pending_high_surrogate is None:
                self._append_code_point(0xFFFD, repeat, alt)
            else:
                code_point = 0x10000 + (
                    (self._pending_high_surrogate - 0xD800) << 10
                ) + (utf16 - 0xDC00)
                self._pending_high_surrogate = None
                self._append_code_point(code_point, repeat, alt)
            return
        self._append_code_point(utf16, repeat, alt)

    def push_mouse(
        self,
        event: WindowsMouseEvent,
        x: int,
        y: int,
        buttons: WindowsMouseButton,
        wheel_delta: int,
        modifiers: WindowsModifier,
    ) -> None:
        if not isinstance(event, WindowsMouseEvent):
            raise TypeError("mouse event must be a WindowsMouseEvent")
        for name, value in (("x", x), ("y", y), ("wheel delta", wheel_delta)):
            if type(value) is not int or not -(2**31) <= value < 2**31:
                raise ValueError(f"mouse {name} must be a signed 32-bit integer")
        self._validate_buttons(buttons)
        self._validate_modifiers(modifiers)

        previous = self._previous_mouse_buttons
        self._previous_mouse_buttons = buttons
        if self._mouse_mode is MouseMode.NONE:
            return

        release = False
        if event is WindowsMouseEvent.WHEEL_VERTICAL:
            button = 64 if wheel_delta >= 0 else 65
        elif event is WindowsMouseEvent.WHEEL_HORIZONTAL:
            button = 67 if wheel_delta >= 0 else 66
        elif event is WindowsMouseEvent.MOVE:
            button = 32 + _mouse_button_code(buttons)
        else:
            changed = _changed_button(previous ^ buttons)
            if changed == WindowsMouseButton.NONE:
                return
            button = _mouse_button_code(changed)
            release = not bool(buttons & changed)

        button += _mouse_modifier_bits(modifiers)
        sequence = (
            f"\x1b[<{button};{max(x, 0) + 1};{max(y, 0) + 1}"
            f"{'m' if release else 'M'}"
        ).encode("ascii")
        self._append(sequence)

    def push_focus(self, focused: bool) -> None:
        if type(focused) is not bool:
            raise TypeError("focus state must be a boolean")
        if self._focus_events:
            self._append(b"\x1b[I" if focused else b"\x1b[O")

    def push_resize(self) -> None:
        self._resize_pending = True

    def take(self, max_bytes: int) -> bytes:
        if type(max_bytes) is not int or max_bytes <= 0:
            raise BackendError(
                BackendErrorKind.FATAL,
                "read",
                "input chunk bound must be positive",
            )
        count = min(max_bytes, len(self._pending))
        result = bytes(self._pending[:count])
        del self._pending[:count]
        return result

    def take_resize(self) -> bool:
        pending = self._resize_pending
        self._resize_pending = False
        return pending

    @staticmethod
    def _is_high(value: int) -> bool:
        return 0xD800 <= value <= 0xDBFF

    @staticmethod
    def _is_low(value: int) -> bool:
        return 0xDC00 <= value <= 0xDFFF

    @staticmethod
    def _validate_modifiers(modifiers: WindowsModifier) -> None:
        if not isinstance(modifiers, WindowsModifier):
            raise TypeError("modifiers must be WindowsModifier flags")
        if int(modifiers) & ~int(
            WindowsModifier.SHIFT
            | WindowsModifier.ALT
            | WindowsModifier.CONTROL
            | WindowsModifier.ALT_GR
        ):
            raise ValueError("modifiers contain unknown flags")

    @staticmethod
    def _validate_buttons(buttons: WindowsMouseButton) -> None:
        if not isinstance(buttons, WindowsMouseButton):
            raise TypeError("buttons must be WindowsMouseButton flags")
        if int(buttons) & ~int(
            WindowsMouseButton.LEFT
            | WindowsMouseButton.MIDDLE
            | WindowsMouseButton.RIGHT
        ):
            raise ValueError("buttons contain unknown flags")

    def _append(self, data: bytes, repetitions: int = 1) -> None:
        for repetition in range(repetitions):
            if len(data) > self.MAX_BUFFERED_BYTES - len(self._pending):
                dropped = len(data) * (repetitions - repetition)
                self._dropped_bytes = min(
                    _MAX_U64,
                    self._dropped_bytes + dropped,
                )
                return
            self._pending.extend(data)

    def _append_code_point(self, code_point: int, repetitions: int, alt: bool) -> None:
        data = chr(code_point).encode("utf-8")
        if alt:
            data = b"\x1b" + data
        self._append(data, repetitions)

    def _flush_unpaired_surrogate(self) -> None:
        if self._pending_high_surrogate is not None:
            self._append(_REPLACEMENT)
            self._pending_high_surrogate = None

    def _append_named_key(
        self,
        key: WindowsKey,
        repeat: int,
        modifiers: WindowsModifier,
    ) -> bool:
        encoded = _modifier_parameter(modifiers)

        def csi_letter(final: str) -> None:
            sequence = (
                f"\x1b[{final}" if encoded == 1 else f"\x1b[1;{encoded}{final}"
            )
            self._append(sequence.encode("ascii"), repeat)

        def csi_tilde(code: int) -> None:
            modifier = "" if encoded == 1 else f";{encoded}"
            self._append(f"\x1b[{code}{modifier}~".encode("ascii"), repeat)

        def kitty_functional(code: int) -> None:
            self._append(f"\x1b[{code};{encoded}u".encode("ascii"), repeat)

        csi_letters = {
            WindowsKey.UP: "A",
            WindowsKey.DOWN: "B",
            WindowsKey.RIGHT: "C",
            WindowsKey.LEFT: "D",
            WindowsKey.HOME: "H",
            WindowsKey.END: "F",
        }
        if key in csi_letters:
            csi_letter(csi_letters[key])
            return True
        csi_tildes = {
            WindowsKey.INSERT: 2,
            WindowsKey.DELETE: 3,
            WindowsKey.PAGE_UP: 5,
            WindowsKey.PAGE_DOWN: 6,
        }
        if key in csi_tildes:
            csi_tilde(csi_tildes[key])
            return True
        if WindowsKey.F1.value <= key.value <= WindowsKey.F4.value:
            final = chr(ord("P") + key.value - WindowsKey.F1.value)
            sequence = (
                f"\x1bO{final}" if encoded == 1 else f"\x1b[1;{encoded}{final}"
            )
            self._append(sequence.encode("ascii"), repeat)
            return True
        if key in _FUNCTION_TILDE_CODES:
            csi_tilde(_FUNCTION_TILDE_CODES[key])
            return True
        if key is WindowsKey.TAB:
            if encoded == 1:
                self._append(b"\t", repeat)
            elif modifiers == WindowsModifier.SHIFT:
                self._append(b"\x1b[Z", repeat)
            else:
                kitty_functional(57346)
            return True
        if key is WindowsKey.ENTER:
            if encoded == 1:
                self._append(b"\r", repeat)
            else:
                kitty_functional(57345)
            return True
        if key is WindowsKey.BACKSPACE:
            if encoded == 1:
                self._append(b"\x7f", repeat)
            else:
                kitty_functional(57347)
            return True
        if key is WindowsKey.ESCAPE:
            if encoded == 1:
                self._append(b"\x1b", repeat)
            else:
                kitty_functional(57344)
            return True
        return False
