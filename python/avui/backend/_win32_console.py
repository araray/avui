"""ctypes realization of the backend-private Windows Console API."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import ctypes
from ctypes import wintypes
import os
from typing import TYPE_CHECKING, Any, ClassVar, cast

from avui.core import Size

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
    WindowsLegacyConsoleApi,
)

if TYPE_CHECKING:
    from avui.render import Cursor

    from .windows_legacy import LegacyConsoleCell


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

_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_CONSOLE_TEXTMODE_BUFFER = 1
_TITLE_BUFFER_CHARACTERS = 32768

_FOREGROUND_BLUE = 0x0001
_FOREGROUND_GREEN = 0x0002
_FOREGROUND_RED = 0x0004
_FOREGROUND_INTENSITY = 0x0008
_BACKGROUND_BLUE = 0x0010
_BACKGROUND_GREEN = 0x0020
_BACKGROUND_RED = 0x0040
_BACKGROUND_INTENSITY = 0x0080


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


class _CONSOLE_CURSOR_INFO(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [
        ("dwSize", wintypes.DWORD),
        ("bVisible", wintypes.BOOL),
    ]


class _CHAR_INFO_CHAR(ctypes.Union):
    _fields_: ClassVar[list[tuple[str, Any]]] = [
        ("UnicodeChar", wintypes.WCHAR),
        ("AsciiChar", wintypes.CHAR),
    ]


class _CHAR_INFO(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [
        ("Char", _CHAR_INFO_CHAR),
        ("Attributes", wintypes.WORD),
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


def _console_color_index(attributes: int, *, background: bool) -> int:
    red = _BACKGROUND_RED if background else _FOREGROUND_RED
    green = _BACKGROUND_GREEN if background else _FOREGROUND_GREEN
    blue = _BACKGROUND_BLUE if background else _FOREGROUND_BLUE
    intensity = _BACKGROUND_INTENSITY if background else _FOREGROUND_INTENSITY
    selected = 0
    if attributes & red:
        selected |= 1
    if attributes & green:
        selected |= 2
    if attributes & blue:
        selected |= 4
    if attributes & intensity:
        selected |= 8
    return selected


def _console_color_bits(index: int, *, background: bool) -> int:
    if type(index) is not int or not 0 <= index <= 15:
        raise ValueError("Console color index must be in range 0..15")
    red = _BACKGROUND_RED if background else _FOREGROUND_RED
    green = _BACKGROUND_GREEN if background else _FOREGROUND_GREEN
    blue = _BACKGROUND_BLUE if background else _FOREGROUND_BLUE
    intensity = _BACKGROUND_INTENSITY if background else _FOREGROUND_INTENSITY
    selected = 0
    if index & 1:
        selected |= red
    if index & 2:
        selected |= green
    if index & 4:
        selected |= blue
    if index & 8:
        selected |= intensity
    return selected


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
        kernel32.GetConsoleMode.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        ]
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
        kernel32.CreateConsoleScreenBuffer.argtypes = [
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.LPVOID,
        ]
        kernel32.CreateConsoleScreenBuffer.restype = wintypes.HANDLE
        kernel32.SetConsoleActiveScreenBuffer.argtypes = [wintypes.HANDLE]
        kernel32.SetConsoleActiveScreenBuffer.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.SetConsoleScreenBufferSize.argtypes = [wintypes.HANDLE, _COORD]
        kernel32.SetConsoleScreenBufferSize.restype = wintypes.BOOL
        kernel32.SetConsoleWindowInfo.argtypes = [
            wintypes.HANDLE,
            wintypes.BOOL,
            ctypes.POINTER(_SMALL_RECT),
        ]
        kernel32.SetConsoleWindowInfo.restype = wintypes.BOOL
        kernel32.SetConsoleTextAttribute.argtypes = [wintypes.HANDLE, wintypes.WORD]
        kernel32.SetConsoleTextAttribute.restype = wintypes.BOOL
        kernel32.GetConsoleCursorInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_CONSOLE_CURSOR_INFO),
        ]
        kernel32.GetConsoleCursorInfo.restype = wintypes.BOOL
        kernel32.SetConsoleCursorInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_CONSOLE_CURSOR_INFO),
        ]
        kernel32.SetConsoleCursorInfo.restype = wintypes.BOOL
        kernel32.SetConsoleCursorPosition.argtypes = [wintypes.HANDLE, _COORD]
        kernel32.SetConsoleCursorPosition.restype = wintypes.BOOL
        kernel32.WriteConsoleOutputW.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_CHAR_INFO),
            _COORD,
            _COORD,
            ctypes.POINTER(_SMALL_RECT),
        ]
        kernel32.WriteConsoleOutputW.restype = wintypes.BOOL
        kernel32.GetConsoleTitleW.argtypes = [wintypes.LPWSTR, wintypes.DWORD]
        kernel32.GetConsoleTitleW.restype = wintypes.DWORD
        kernel32.SetConsoleTitleW.argtypes = [wintypes.LPCWSTR]
        kernel32.SetConsoleTitleW.restype = wintypes.BOOL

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
        selected = self._native_screen_info(output)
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

    def _native_screen_info(self, output: object) -> _CONSOLE_SCREEN_BUFFER_INFO:
        selected = _CONSOLE_SCREEN_BUFFER_INFO()
        if not self._kernel32.GetConsoleScreenBufferInfo(
            self._native_handle(output),
            ctypes.byref(selected),
        ):
            raise self._last_error("Console screen query")
        return selected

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

    def legacy_default_colors(self, output: object) -> tuple[int, int]:
        attributes = int(self._native_screen_info(output).wAttributes)
        return (
            _console_color_index(attributes, background=False),
            _console_color_index(attributes, background=True),
        )

    def get_console_title(self) -> str:
        buffer = ctypes.create_unicode_buffer(_TITLE_BUFFER_CHARACTERS)
        setter = cast(Callable[[int], None], getattr(ctypes, "set_last_error"))
        setter(0)
        length = int(
            self._kernel32.GetConsoleTitleW(
                buffer,
                wintypes.DWORD(_TITLE_BUFFER_CHARACTERS),
            )
        )
        if length == 0 and _last_error_code() != 0:
            raise self._last_error("Console title query")
        return buffer.value[:length]

    def set_console_title(self, title: str) -> None:
        if not isinstance(title, str):
            raise TypeError("Console title must be a string")
        try:
            title.encode("utf-16-le")
        except UnicodeEncodeError as error:
            raise WindowsApiError("Console title conversion", 87) from error
        if not self._kernel32.SetConsoleTitleW(title):
            raise self._last_error("Console title update")

    @staticmethod
    def _short_dimension(value: int, name: str) -> int:
        if type(value) is not int or not 0 < value <= 0x7FFF:
            raise WindowsApiError(f"legacy Console {name}", 87)
        return value

    def create_legacy_screen_buffer(
        self,
        size: Size,
        foreground: int,
        background: int,
    ) -> object:
        if not isinstance(size, Size):
            raise TypeError("legacy Console size must be a Size")
        width = self._short_dimension(size.width, "width")
        height = self._short_dimension(size.height, "height")
        attributes = _console_color_bits(
            foreground,
            background=False,
        ) | _console_color_bits(background, background=True)
        raw = self._kernel32.CreateConsoleScreenBuffer(
            wintypes.DWORD(_GENERIC_READ | _GENERIC_WRITE),
            wintypes.DWORD(_FILE_SHARE_READ | _FILE_SHARE_WRITE),
            None,
            wintypes.DWORD(_CONSOLE_TEXTMODE_BUFFER),
            None,
        )
        value = ctypes.cast(raw, ctypes.c_void_p).value
        if value is None or value == _INVALID_HANDLE_VALUE:
            raise self._last_error("legacy Console buffer create")
        handle = int(value)
        try:
            info = self._native_screen_info(handle)
            grown = _COORD(
                max(int(info.dwSize.X), width),
                max(int(info.dwSize.Y), height),
            )
            if (
                grown.X != info.dwSize.X or grown.Y != info.dwSize.Y
            ) and not self._kernel32.SetConsoleScreenBufferSize(
                self._native_handle(handle),
                grown,
            ):
                raise self._last_error("legacy Console buffer grow")
            window = _SMALL_RECT(0, 0, width - 1, height - 1)
            if not self._kernel32.SetConsoleWindowInfo(
                self._native_handle(handle),
                wintypes.BOOL(True),
                ctypes.byref(window),
            ):
                raise self._last_error("legacy Console window size")
            if not self._kernel32.SetConsoleScreenBufferSize(
                self._native_handle(handle),
                _COORD(width, height),
            ):
                raise self._last_error("legacy Console buffer size")
            if not self._kernel32.SetConsoleTextAttribute(
                self._native_handle(handle),
                wintypes.WORD(attributes),
            ):
                raise self._last_error("legacy Console default color")
            cursor = _CONSOLE_CURSOR_INFO()
            if not self._kernel32.GetConsoleCursorInfo(
                self._native_handle(handle),
                ctypes.byref(cursor),
            ):
                raise self._last_error("legacy Console cursor query")
            cursor.bVisible = wintypes.BOOL(False)
            if not self._kernel32.SetConsoleCursorInfo(
                self._native_handle(handle),
                ctypes.byref(cursor),
            ):
                raise self._last_error("legacy Console cursor hide")
            return handle
        except BaseException:
            self._kernel32.CloseHandle(self._native_handle(handle))
            raise

    def set_active_screen_buffer(self, output: object) -> None:
        if not self._kernel32.SetConsoleActiveScreenBuffer(self._native_handle(output)):
            raise self._last_error("legacy Console buffer activation")

    def close_handle(self, handle: object) -> None:
        if not self._kernel32.CloseHandle(self._native_handle(handle)):
            raise self._last_error("legacy Console buffer close")

    def write_legacy_frame(
        self,
        output: object,
        size: Size,
        cells: Sequence[LegacyConsoleCell],
        cursor: Cursor | None,
        title: str | None,
    ) -> bool:
        if not isinstance(size, Size):
            raise TypeError("legacy Console frame size must be a Size")
        info = self._native_screen_info(output)
        actual_width = int(info.srWindow.Right) - int(info.srWindow.Left) + 1
        actual_height = int(info.srWindow.Bottom) - int(info.srWindow.Top) + 1
        if (actual_width, actual_height) != (size.width, size.height):
            return False
        width = self._short_dimension(size.width, "frame width")
        height = self._short_dimension(size.height, "frame height")
        if len(cells) != width * height:
            raise WindowsApiError("legacy Console frame shape", 87)
        try:
            native = (_CHAR_INFO * len(cells))()
        except MemoryError:
            return False
        for index, cell in enumerate(cells):
            native[index].Char.UnicodeChar = cell.glyph
            native[index].Attributes = wintypes.WORD(
                _console_color_bits(cell.foreground, background=False)
                | _console_color_bits(cell.background, background=True)
            )
        target = _SMALL_RECT(
            info.srWindow.Left,
            info.srWindow.Top,
            info.srWindow.Right,
            info.srWindow.Bottom,
        )
        requested = (target.Left, target.Top, target.Right, target.Bottom)
        if not self._kernel32.WriteConsoleOutputW(
            self._native_handle(output),
            native,
            _COORD(width, height),
            _COORD(0, 0),
            ctypes.byref(target),
        ):
            code = _last_error_code()
            if code in _RETRYABLE_WRITE_ERRORS:
                return False
            raise WindowsApiError("legacy Console frame write", code)
        if (target.Left, target.Top, target.Right, target.Bottom) != requested:
            return False
        cursor_info = _CONSOLE_CURSOR_INFO()
        if not self._kernel32.GetConsoleCursorInfo(
            self._native_handle(output),
            ctypes.byref(cursor_info),
        ):
            raise self._last_error("legacy Console cursor query")
        cursor_info.bVisible = wintypes.BOOL(cursor is not None)
        if cursor is not None:
            position = _COORD(
                int(info.srWindow.Left) + cursor.at.x,
                int(info.srWindow.Top) + cursor.at.y,
            )
            if not self._kernel32.SetConsoleCursorPosition(
                self._native_handle(output),
                position,
            ):
                raise self._last_error("legacy Console cursor position")
        if not self._kernel32.SetConsoleCursorInfo(
            self._native_handle(output),
            ctypes.byref(cursor_info),
        ):
            raise self._last_error("legacy Console cursor visibility")
        if title is not None:
            self.set_console_title(title)
        return True


def make_native_console_api() -> WindowsLegacyConsoleApi:
    return _CtypesWindowsConsoleApi()


__all__ = ["make_native_console_api"]
