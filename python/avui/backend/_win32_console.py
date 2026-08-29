"""ctypes realization of the backend-private Windows Console API."""

from __future__ import annotations

from collections.abc import Callable
import ctypes
from ctypes import wintypes
import os
from typing import Any, ClassVar, cast

from ._windows_input import (
    WindowsKey,
    WindowsModifier,
    WindowsMouseButton,
    WindowsMouseEvent,
)
from .windows_terminal import (
    ConsoleFocusRecord,
    ConsoleHandles,
    ConsoleInputRecord,
    ConsoleKeyRecord,
    ConsoleMouseRecord,
    ConsoleResizeRecord,
    ConsoleScreenInfo,
    WindowsApiError,
    WindowsConsoleApi,
)


_STD_INPUT_HANDLE = -10
_STD_OUTPUT_HANDLE = -11
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

_KEY_EVENT = 0x0001
_MOUSE_EVENT = 0x0002
_WINDOW_BUFFER_SIZE_EVENT = 0x0004
_FOCUS_EVENT = 0x0010

_MOUSE_MOVED = 0x0001
_MOUSE_WHEELED = 0x0004
_MOUSE_HWHEELED = 0x0008

_RIGHT_ALT_PRESSED = 0x0001
_LEFT_ALT_PRESSED = 0x0002
_RIGHT_CTRL_PRESSED = 0x0004
_LEFT_CTRL_PRESSED = 0x0008
_SHIFT_PRESSED = 0x0010

_FROM_LEFT_1ST_BUTTON_PRESSED = 0x0001
_RIGHTMOST_BUTTON_PRESSED = 0x0002
_FROM_LEFT_2ND_BUTTON_PRESSED = 0x0004

_WAIT_OBJECT_0 = 0
_WAIT_TIMEOUT = 0x00000102
_RETRYABLE_WRITE_ERRORS = frozenset((8, 14, 170))


def _last_error_code() -> int:
    getter = cast(Callable[[], int], getattr(ctypes, "get_last_error"))
    return int(getter())


class _COORD(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [
        ("X", wintypes.SHORT),
        ("Y", wintypes.SHORT),
    ]


class _SMALL_RECT(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [
        ("Left", wintypes.SHORT),
        ("Top", wintypes.SHORT),
        ("Right", wintypes.SHORT),
        ("Bottom", wintypes.SHORT),
    ]


class _CONSOLE_SCREEN_BUFFER_INFO(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [
        ("dwSize", _COORD),
        ("dwCursorPosition", _COORD),
        ("wAttributes", wintypes.WORD),
        ("srWindow", _SMALL_RECT),
        ("dwMaximumWindowSize", _COORD),
    ]


class _CHAR_UNION(ctypes.Union):
    _fields_: ClassVar[list[tuple[str, Any]]] = [
        ("UnicodeChar", wintypes.WCHAR),
        ("AsciiChar", wintypes.CHAR),
    ]


class _KEY_EVENT_RECORD(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [
        ("bKeyDown", wintypes.BOOL),
        ("wRepeatCount", wintypes.WORD),
        ("wVirtualKeyCode", wintypes.WORD),
        ("wVirtualScanCode", wintypes.WORD),
        ("uChar", _CHAR_UNION),
        ("dwControlKeyState", wintypes.DWORD),
    ]


class _MOUSE_EVENT_RECORD(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [
        ("dwMousePosition", _COORD),
        ("dwButtonState", wintypes.DWORD),
        ("dwControlKeyState", wintypes.DWORD),
        ("dwEventFlags", wintypes.DWORD),
    ]


class _WINDOW_BUFFER_SIZE_RECORD(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [("dwSize", _COORD)]


class _MENU_EVENT_RECORD(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [("dwCommandId", wintypes.UINT)]


class _FOCUS_EVENT_RECORD(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [("bSetFocus", wintypes.BOOL)]


class _INPUT_EVENT_UNION(ctypes.Union):
    _fields_: ClassVar[list[tuple[str, Any]]] = [
        ("KeyEvent", _KEY_EVENT_RECORD),
        ("MouseEvent", _MOUSE_EVENT_RECORD),
        ("WindowBufferSizeEvent", _WINDOW_BUFFER_SIZE_RECORD),
        ("MenuEvent", _MENU_EVENT_RECORD),
        ("FocusEvent", _FOCUS_EVENT_RECORD),
    ]


class _INPUT_RECORD(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [
        ("EventType", wintypes.WORD),
        ("Event", _INPUT_EVENT_UNION),
    ]


_VIRTUAL_KEYS = {
    0x26: WindowsKey.UP,
    0x28: WindowsKey.DOWN,
    0x27: WindowsKey.RIGHT,
    0x25: WindowsKey.LEFT,
    0x24: WindowsKey.HOME,
    0x23: WindowsKey.END,
    0x2D: WindowsKey.INSERT,
    0x2E: WindowsKey.DELETE,
    0x21: WindowsKey.PAGE_UP,
    0x22: WindowsKey.PAGE_DOWN,
    **{0x70 + offset: WindowsKey[f"F{offset + 1}"] for offset in range(24)},
    0x09: WindowsKey.TAB,
    0x0D: WindowsKey.ENTER,
    0x08: WindowsKey.BACKSPACE,
    0x1B: WindowsKey.ESCAPE,
    0x20: WindowsKey.SPACE,
}


def _modifiers(state: int) -> WindowsModifier:
    selected = WindowsModifier.NONE
    if state & _SHIFT_PRESSED:
        selected |= WindowsModifier.SHIFT
    if state & (_LEFT_ALT_PRESSED | _RIGHT_ALT_PRESSED):
        selected |= WindowsModifier.ALT
    if state & (_LEFT_CTRL_PRESSED | _RIGHT_CTRL_PRESSED):
        selected |= WindowsModifier.CONTROL
    if state & _RIGHT_ALT_PRESSED and state & _LEFT_CTRL_PRESSED:
        selected |= WindowsModifier.ALT_GR
    return selected


def _buttons(state: int) -> WindowsMouseButton:
    selected = WindowsMouseButton.NONE
    if state & _FROM_LEFT_1ST_BUTTON_PRESSED:
        selected |= WindowsMouseButton.LEFT
    if state & _FROM_LEFT_2ND_BUTTON_PRESSED:
        selected |= WindowsMouseButton.MIDDLE
    if state & _RIGHTMOST_BUTTON_PRESSED:
        selected |= WindowsMouseButton.RIGHT
    return selected


def _mouse_event(flags: int) -> WindowsMouseEvent:
    if flags & _MOUSE_WHEELED:
        return WindowsMouseEvent.WHEEL_VERTICAL
    if flags & _MOUSE_HWHEELED:
        return WindowsMouseEvent.WHEEL_HORIZONTAL
    if flags & _MOUSE_MOVED:
        return WindowsMouseEvent.MOVE
    return WindowsMouseEvent.BUTTON


def _signed_high_word(value: int) -> int:
    selected = (value >> 16) & 0xFFFF
    return selected - 0x10000 if selected & 0x8000 else selected


class _CtypesWindowsConsoleApi:
    def __init__(self) -> None:
        if os.name != "nt":
            raise RuntimeError("native Windows Console API requires Windows")
        loader = cast(Callable[..., Any], getattr(ctypes, "WinDLL"))
        self._kernel32: Any = loader("kernel32", use_last_error=True)
        self._declare_functions()

    def _declare_functions(self) -> None:
        kernel32 = self._kernel32
        kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
        kernel32.GetStdHandle.restype = wintypes.HANDLE
        kernel32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetConsoleMode.restype = wintypes.BOOL
        kernel32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.SetConsoleMode.restype = wintypes.BOOL
        kernel32.GetConsoleCP.argtypes = []
        kernel32.GetConsoleCP.restype = wintypes.UINT
        kernel32.SetConsoleCP.argtypes = [wintypes.UINT]
        kernel32.SetConsoleCP.restype = wintypes.BOOL
        kernel32.GetConsoleOutputCP.argtypes = []
        kernel32.GetConsoleOutputCP.restype = wintypes.UINT
        kernel32.SetConsoleOutputCP.argtypes = [wintypes.UINT]
        kernel32.SetConsoleOutputCP.restype = wintypes.BOOL
        kernel32.GetConsoleScreenBufferInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_CONSOLE_SCREEN_BUFFER_INFO),
        ]
        kernel32.GetConsoleScreenBufferInfo.restype = wintypes.BOOL
        kernel32.GetNumberOfConsoleInputEvents.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.GetNumberOfConsoleInputEvents.restype = wintypes.BOOL
        kernel32.ReadConsoleInputW.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_INPUT_RECORD),
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.ReadConsoleInputW.restype = wintypes.BOOL
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.WriteFile.argtypes = [
            wintypes.HANDLE,
            wintypes.LPCVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            wintypes.LPVOID,
        ]
        kernel32.WriteFile.restype = wintypes.BOOL

    @staticmethod
    def _last_error(context: str) -> WindowsApiError:
        return WindowsApiError(context, _last_error_code())

    @staticmethod
    def _native_handle(handle: object) -> Any:
        if type(handle) is not int or handle <= 0:
            raise WindowsApiError("Console handle validation", 6)
        return wintypes.HANDLE(handle)

    def standard_handles(self) -> ConsoleHandles:
        selected: list[int] = []
        for identifier in (_STD_INPUT_HANDLE, _STD_OUTPUT_HANDLE):
            raw = self._kernel32.GetStdHandle(wintypes.DWORD(identifier))
            value = ctypes.cast(raw, ctypes.c_void_p).value
            if value is None or value == _INVALID_HANDLE_VALUE:
                raise self._last_error("standard Console handle query")
            selected.append(value)
        return ConsoleHandles(selected[0], selected[1])

    def get_console_mode(self, handle: object) -> int:
        selected = wintypes.DWORD()
        if not self._kernel32.GetConsoleMode(
            self._native_handle(handle),
            ctypes.byref(selected),
        ):
            raise self._last_error("Console mode query")
        return int(selected.value)

    def set_console_mode(self, handle: object, mode: int) -> None:
        if type(mode) is not int or not 0 <= mode <= 0xFFFFFFFF:
            raise ValueError("Console mode must be an unsigned 32-bit integer")
        if not self._kernel32.SetConsoleMode(
            self._native_handle(handle),
            wintypes.DWORD(mode),
        ):
            raise self._last_error("Console mode update")

    def get_input_code_page(self) -> int:
        return int(self._kernel32.GetConsoleCP())

    def set_input_code_page(self, code_page: int) -> None:
        if type(code_page) is not int or not 0 < code_page <= 0xFFFFFFFF:
            raise ValueError("input code page must be a positive integer")
        if not self._kernel32.SetConsoleCP(wintypes.UINT(code_page)):
            raise self._last_error("Console input code-page update")

    def get_output_code_page(self) -> int:
        return int(self._kernel32.GetConsoleOutputCP())

    def set_output_code_page(self, code_page: int) -> None:
        if type(code_page) is not int or not 0 < code_page <= 0xFFFFFFFF:
            raise ValueError("output code page must be a positive integer")
        if not self._kernel32.SetConsoleOutputCP(wintypes.UINT(code_page)):
            raise self._last_error("Console output code-page update")

    def screen_info(self, output: object) -> ConsoleScreenInfo:
        selected = _CONSOLE_SCREEN_BUFFER_INFO()
        if not self._kernel32.GetConsoleScreenBufferInfo(
            self._native_handle(output),
            ctypes.byref(selected),
        ):
            raise self._last_error("Console screen query")
        width = int(selected.srWindow.Right) - int(selected.srWindow.Left) + 1
        height = int(selected.srWindow.Bottom) - int(selected.srWindow.Top) + 1
        try:
            return ConsoleScreenInfo(
                width,
                height,
                int(selected.srWindow.Left),
                int(selected.srWindow.Top),
            )
        except ValueError as error:
            raise WindowsApiError("Console screen query", 87) from error

    def pending_input_count(self, input_handle: object) -> int:
        selected = wintypes.DWORD()
        if not self._kernel32.GetNumberOfConsoleInputEvents(
            self._native_handle(input_handle),
            ctypes.byref(selected),
        ):
            raise self._last_error("Console input count")
        return int(selected.value)

    def _translate_record(self, record: _INPUT_RECORD) -> ConsoleInputRecord | None:
        event_type = int(record.EventType)
        if event_type == _KEY_EVENT:
            selected = record.Event.KeyEvent
            text = selected.uChar.UnicodeChar
            utf16 = ord(text) if text else 0
            return ConsoleKeyRecord(
                bool(selected.bKeyDown),
                int(selected.wRepeatCount),
                _VIRTUAL_KEYS.get(int(selected.wVirtualKeyCode), WindowsKey.OTHER),
                utf16,
                _modifiers(int(selected.dwControlKeyState)),
            )
        if event_type == _MOUSE_EVENT:
            selected = record.Event.MouseEvent
            return ConsoleMouseRecord(
                _mouse_event(int(selected.dwEventFlags)),
                int(selected.dwMousePosition.X),
                int(selected.dwMousePosition.Y),
                _buttons(int(selected.dwButtonState)),
                _signed_high_word(int(selected.dwButtonState)),
                _modifiers(int(selected.dwControlKeyState)),
            )
        if event_type == _WINDOW_BUFFER_SIZE_EVENT:
            return ConsoleResizeRecord()
        if event_type == _FOCUS_EVENT:
            return ConsoleFocusRecord(bool(record.Event.FocusEvent.bSetFocus))
        return None

    def read_input(
        self,
        input_handle: object,
        max_records: int,
    ) -> tuple[ConsoleInputRecord, ...]:
        if type(max_records) is not int or not 0 < max_records <= 64:
            raise ValueError("Console input record bound must be in 1..64")
        records = (_INPUT_RECORD * max_records)()
        received = wintypes.DWORD()
        if not self._kernel32.ReadConsoleInputW(
            self._native_handle(input_handle),
            records,
            wintypes.DWORD(max_records),
            ctypes.byref(received),
        ):
            raise self._last_error("Console input read")
        translated: list[ConsoleInputRecord] = []
        for index in range(int(received.value)):
            selected = self._translate_record(records[index])
            if selected is not None:
                translated.append(selected)
        return tuple(translated)

    def wait_input(self, input_handle: object, timeout_ms: int) -> bool:
        if type(timeout_ms) is not int or not 0 <= timeout_ms <= 0xFFFFFFFE:
            raise ValueError("Console input timeout is out of range")
        selected = int(
            self._kernel32.WaitForSingleObject(
                self._native_handle(input_handle),
                wintypes.DWORD(timeout_ms),
            )
        )
        if selected == _WAIT_OBJECT_0:
            return True
        if selected == _WAIT_TIMEOUT:
            return False
        raise self._last_error("Console input wait")

    def write(self, output: object, data: bytes) -> int | None:
        if not isinstance(data, bytes):
            raise TypeError("Console output must be bytes")
        if not data:
            return 0
        buffer = ctypes.create_string_buffer(data, len(data))
        written = wintypes.DWORD()
        if not self._kernel32.WriteFile(
            self._native_handle(output),
            buffer,
            wintypes.DWORD(len(data)),
            ctypes.byref(written),
            None,
        ):
            code = _last_error_code()
            if code in _RETRYABLE_WRITE_ERRORS:
                return None
            raise WindowsApiError("Console output", code)
        return int(written.value)


def make_native_console_api() -> WindowsConsoleApi:
    return _CtypesWindowsConsoleApi()


__all__ = ["make_native_console_api"]
