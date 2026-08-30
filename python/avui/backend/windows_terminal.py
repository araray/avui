"""Native Windows Console transport for the preferred VT tier.

The transport owns policy and restoration.  A tiny injected API owns native
handles, constants, and ``INPUT_RECORD`` structure access so the behavior is
fully testable without importing a Windows DLL on other platforms.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import os
import signal
import threading
from typing import TYPE_CHECKING, Protocol, TypeAlias

from avui.core import Size
from avui.runtime.clock import Clock

from ._probe import (
    default_probe_cache_path,
    load_probe_cache,
    run_active_probes,
    store_probe_cache,
)
from ._windows_input import (
    WindowsInputTranslator,
    WindowsKey,
    WindowsModifier,
    WindowsMouseButton,
    WindowsMouseEvent,
)
from .ansi_vt import (
    AnsiVtBackend,
    AnsiVtConfig,
    ReadResult,
    ReadStatus,
    TerminalControl,
    TerminalTransport,
)
from .base import Backend, BackendError, BackendErrorKind
from .capabilities import CapabilityProfile, KeyboardProtocol, MouseMode
from .discovery import DiscoveryOptions, TerminfoHints, discover_profile
from .windows_tiered import TieredWindowsBackend, WindowsVtUnavailableError

if TYPE_CHECKING:
    from avui.render import Cursor

    from .windows_legacy import LegacyConsoleCell


_ENABLE_PROCESSED_INPUT = 0x0001
_ENABLE_LINE_INPUT = 0x0002
_ENABLE_ECHO_INPUT = 0x0004
_ENABLE_WINDOW_INPUT = 0x0008
_ENABLE_MOUSE_INPUT = 0x0010
_ENABLE_INSERT_MODE = 0x0020
_ENABLE_QUICK_EDIT_MODE = 0x0040
_ENABLE_EXTENDED_FLAGS = 0x0080
_ENABLE_VIRTUAL_TERMINAL_INPUT = 0x0200

_ENABLE_PROCESSED_OUTPUT = 0x0001
_ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
_DISABLE_NEWLINE_AUTO_RETURN = 0x0008

_UTF8_CODE_PAGE = 65001
_MAX_INPUT_RECORDS = 64
_MAX_WRITE_CHUNK = 64 * 1024
_MAX_WAIT_MS = 0xFFFFFFFE
_MAX_U64 = 2**64 - 1


class WindowsApiError(RuntimeError):
    """Safe internal native-API failure carrying only context and error code."""

    def __init__(self, context: str, code: int) -> None:
        if not isinstance(context, str) or not context:
            raise ValueError("Windows API error context must be non-empty")
        if type(code) is not int or code < 0:
            raise ValueError("Windows API error code must be non-negative")
        super().__init__(f"{context} failed (Win32 error {code})")
        self.context = context
        self.code = code


@dataclass(frozen=True, slots=True)
class ConsoleHandles:
    input: object
    output: object

    def __post_init__(self) -> None:
        if self.input is None or self.output is None:
            raise ValueError("Console handles must not be None")


@dataclass(frozen=True, slots=True)
class ConsoleScreenInfo:
    width: int
    height: int
    window_left: int = 0
    window_top: int = 0

    def __post_init__(self) -> None:
        for name, value in (
            ("width", self.width),
            ("height", self.height),
            ("window_left", self.window_left),
            ("window_top", self.window_top),
        ):
            if type(value) is not int or not -(2**31) <= value < 2**31:
                raise ValueError(f"Console screen {name} must be signed 32-bit")
        if self.width <= 0 or self.height <= 0:
            raise ValueError("Console screen dimensions must be positive")


@dataclass(frozen=True, slots=True)
class ConsoleKeyRecord:
    down: bool
    repeat: int
    key: WindowsKey
    utf16: int
    modifiers: WindowsModifier

    def __post_init__(self) -> None:
        if type(self.down) is not bool:
            raise TypeError("Console key direction must be a boolean")
        if type(self.repeat) is not int or not 0 <= self.repeat <= 0xFFFF:
            raise ValueError("Console key repeat must be unsigned 16-bit")
        if not isinstance(self.key, WindowsKey):
            raise TypeError("Console key must be a WindowsKey")
        if type(self.utf16) is not int or not 0 <= self.utf16 <= 0xFFFF:
            raise ValueError("Console key text must be one UTF-16 code unit")
        if not isinstance(self.modifiers, WindowsModifier):
            raise TypeError("Console key modifiers must be typed flags")


@dataclass(frozen=True, slots=True)
class ConsoleMouseRecord:
    event: WindowsMouseEvent
    x: int
    y: int
    buttons: WindowsMouseButton
    wheel_delta: int
    modifiers: WindowsModifier

    def __post_init__(self) -> None:
        if not isinstance(self.event, WindowsMouseEvent):
            raise TypeError("Console mouse event must be typed")
        for name, value in (
            ("x", self.x),
            ("y", self.y),
            ("wheel_delta", self.wheel_delta),
        ):
            if type(value) is not int or not -(2**31) <= value < 2**31:
                raise ValueError(f"Console mouse {name} must be signed 32-bit")
        if not isinstance(self.buttons, WindowsMouseButton):
            raise TypeError("Console mouse buttons must be typed flags")
        if not isinstance(self.modifiers, WindowsModifier):
            raise TypeError("Console mouse modifiers must be typed flags")


@dataclass(frozen=True, slots=True)
class ConsoleFocusRecord:
    focused: bool

    def __post_init__(self) -> None:
        if type(self.focused) is not bool:
            raise TypeError("Console focus state must be a boolean")


@dataclass(frozen=True, slots=True)
class ConsoleResizeRecord:
    """Sticky Console window-buffer resize notification."""


ConsoleInputRecord: TypeAlias = (
    ConsoleKeyRecord | ConsoleMouseRecord | ConsoleFocusRecord | ConsoleResizeRecord
)


class WindowsConsoleApi(Protocol):
    """Backend-internal API; native handle values never cross AVUI's Backend."""

    def standard_handles(self) -> ConsoleHandles: ...

    def get_console_mode(self, handle: object) -> int: ...

    def set_console_mode(self, handle: object, mode: int) -> None: ...

    def get_input_code_page(self) -> int: ...

    def set_input_code_page(self, code_page: int) -> None: ...

    def get_output_code_page(self) -> int: ...

    def set_output_code_page(self, code_page: int) -> None: ...

    def screen_info(self, output: object) -> ConsoleScreenInfo: ...

    def pending_input_count(self, input_handle: object) -> int: ...

    def read_input(
        self,
        input_handle: object,
        max_records: int,
    ) -> tuple[ConsoleInputRecord, ...]: ...

    def wait_input(self, input_handle: object, timeout_ms: int) -> bool: ...

    def write(self, output: object, data: bytes) -> int | None: ...


class WindowsLegacyConsoleApi(WindowsConsoleApi, Protocol):
    """Native operations used only by the semantic legacy Console tier."""

    def legacy_default_colors(self, output: object) -> tuple[int, int]: ...

    def get_console_title(self) -> str: ...

    def set_console_title(self, title: str) -> None: ...

    def create_legacy_screen_buffer(
        self,
        size: Size,
        foreground: int,
        background: int,
    ) -> object: ...

    def set_active_screen_buffer(self, output: object) -> None: ...

    def close_handle(self, handle: object) -> None: ...

    def write_legacy_frame(
        self,
        output: object,
        size: Size,
        cells: Sequence[LegacyConsoleCell],
        cursor: Cursor | None,
        title: str | None,
    ) -> bool: ...


_reservation_lock = threading.Lock()
_console_reserved = False


def _reserve_console() -> None:
    global _console_reserved
    with _reservation_lock:
        if _console_reserved:
            raise BackendError(
                BackendErrorKind.FATAL,
                "initialize",
                "Windows Console is already acquired",
            )
        _console_reserved = True


def _release_console() -> None:
    global _console_reserved
    with _reservation_lock:
        _console_reserved = False


def _saturating_add(left: int, right: int) -> int:
    return min(_MAX_U64, left + right)


def _backend_error(operation: str, error: WindowsApiError) -> BackendError:
    return BackendError(BackendErrorKind.FATAL, operation, str(error))


class _WindowsConsoleInput:
    def __init__(self, api: WindowsConsoleApi) -> None:
        self._api = api
        self._input: object | None = None
        self._output: object | None = None
        self._saved_mode = 0
        self._saved_code_page = 0
        self._mode_changed = False
        self._code_page_changed = False
        self._acquired = False
        self._retained_dropped = 0
        self._translator = WindowsInputTranslator()
        self._cleanup_errors = 0
        self._control_events: deque[TerminalControl] = deque(maxlen=64)
        self._previous_sigint: object | None = None
        self._previous_sigbreak: object | None = None
        self._signals_installed = False

    @property
    def cleanup_errors(self) -> int:
        return self._cleanup_errors

    @property
    def input_bytes_dropped(self) -> int:
        return _saturating_add(
            self._retained_dropped,
            self._translator.dropped_bytes,
        )

    def acquire(
        self,
        input_handle: object,
        output_handle: object,
        *,
        virtual_terminal: bool,
    ) -> None:
        if self._acquired:
            return
        self._input = input_handle
        self._output = output_handle
        try:
            self._saved_mode = self._api.get_console_mode(input_handle)
        except WindowsApiError as error:
            self._clear_handles()
            raise BackendError(
                BackendErrorKind.FATAL,
                "initialize",
                "standard input must be a Windows Console handle",
            ) from error

        try:
            if virtual_terminal:
                self._saved_code_page = self._api.get_input_code_page()
                if self._saved_code_page == 0:
                    raise WindowsVtUnavailableError(
                        "console input code-page query failed"
                    )
                try:
                    self._api.set_input_code_page(_UTF8_CODE_PAGE)
                except WindowsApiError as error:
                    raise WindowsVtUnavailableError(str(error)) from error
                self._code_page_changed = True

            mode = (
                self._saved_mode
                | _ENABLE_EXTENDED_FLAGS
                | _ENABLE_WINDOW_INPUT
                | _ENABLE_MOUSE_INPUT
            )
            if virtual_terminal:
                mode |= _ENABLE_VIRTUAL_TERMINAL_INPUT
            else:
                mode &= ~_ENABLE_VIRTUAL_TERMINAL_INPUT
            mode &= ~(
                _ENABLE_ECHO_INPUT
                | _ENABLE_LINE_INPUT
                | _ENABLE_PROCESSED_INPUT
                | _ENABLE_QUICK_EDIT_MODE
                | _ENABLE_INSERT_MODE
            )
            try:
                self._api.set_console_mode(input_handle, mode)
            except WindowsApiError as error:
                if virtual_terminal:
                    raise WindowsVtUnavailableError(
                        "Windows Console virtual-terminal input is unavailable"
                    ) from error
                raise _backend_error("initialize", error) from error
            self._mode_changed = True
            self._install_control_signals()
            self._acquired = True
        except BaseException:
            self.restore()
            self._clear_handles()
            raise

    def _clear_handles(self) -> None:
        self._input = None
        self._output = None

    def _install_control_signals(self) -> None:
        if os.name != "nt" or self._signals_installed:
            return
        if threading.current_thread() is not threading.main_thread():
            raise BackendError(
                BackendErrorKind.FATAL,
                "initialize",
                "Windows Console control handling must be installed on the main thread",
            )

        def control(signum: int, _frame: object) -> None:
            sigbreak = getattr(signal, "SIGBREAK", None)
            self._control_events.append(
                TerminalControl.QUIT
                if sigbreak is not None and signum == sigbreak
                else TerminalControl.INTERRUPT
            )

        try:
            self._previous_sigint = signal.getsignal(signal.SIGINT)
            signal.signal(signal.SIGINT, control)
            sigbreak = getattr(signal, "SIGBREAK", None)
            if sigbreak is not None:
                self._previous_sigbreak = signal.getsignal(sigbreak)
                signal.signal(sigbreak, control)
        except (OSError, ValueError) as error:
            if self._previous_sigint is not None:
                try:
                    signal.signal(signal.SIGINT, self._previous_sigint)  # type: ignore[arg-type]
                except (OSError, ValueError):
                    pass
            self._previous_sigint = None
            self._previous_sigbreak = None
            raise BackendError(
                BackendErrorKind.FATAL,
                "initialize",
                "Windows Console control-handler installation failed",
            ) from error
        self._signals_installed = True

    def _restore_control_signals(self) -> None:
        if not self._signals_installed:
            return
        restored = True
        try:
            assert self._previous_sigint is not None
            signal.signal(signal.SIGINT, self._previous_sigint)  # type: ignore[arg-type]
            sigbreak = getattr(signal, "SIGBREAK", None)
            if sigbreak is not None and self._previous_sigbreak is not None:
                signal.signal(sigbreak, self._previous_sigbreak)  # type: ignore[arg-type]
        except (OSError, ValueError):
            restored = False
            self._cleanup_errors += 1
        if restored:
            self._signals_installed = False
            self._previous_sigint = None
            self._previous_sigbreak = None

    def restore(self) -> None:
        self._restore_control_signals()
        if self._mode_changed and self._input is not None:
            try:
                self._api.set_console_mode(self._input, self._saved_mode)
            except WindowsApiError:
                self._cleanup_errors += 1
            else:
                self._mode_changed = False
        if self._code_page_changed:
            try:
                self._api.set_input_code_page(self._saved_code_page)
            except WindowsApiError:
                self._cleanup_errors += 1
            else:
                self._code_page_changed = False

    def release(self) -> None:
        self.restore()
        self._retained_dropped = _saturating_add(
            self._retained_dropped,
            self._translator.dropped_bytes,
        )
        self._translator = WindowsInputTranslator()
        self._control_events.clear()
        self._acquired = False
        self._clear_handles()

    def _require(self, operation: str) -> tuple[object, object]:
        if not self._acquired or self._input is None or self._output is None:
            raise BackendError(
                BackendErrorKind.FATAL,
                operation,
                "Windows Console input is not acquired",
            )
        return self._input, self._output

    def _consume(self, record: ConsoleInputRecord, output: object) -> None:
        if isinstance(record, ConsoleKeyRecord):
            self._translator.push_key(
                record.down,
                record.repeat,
                record.key,
                record.utf16,
                record.modifiers,
            )
        elif isinstance(record, ConsoleMouseRecord):
            try:
                info = self._api.screen_info(output)
            except WindowsApiError as error:
                raise _backend_error("read", error) from error
            self._translator.push_mouse(
                record.event,
                record.x - info.window_left,
                record.y - info.window_top,
                record.buttons,
                record.wheel_delta,
                record.modifiers,
            )
        elif isinstance(record, ConsoleFocusRecord):
            self._translator.push_focus(record.focused)
        elif isinstance(record, ConsoleResizeRecord):
            self._translator.push_resize()
        else:
            raise BackendError(
                BackendErrorKind.FATAL,
                "read",
                "native Console adapter returned an invalid input record",
            )

    def read(self, max_bytes: int) -> ReadResult:
        input_handle, output = self._require("read")
        if type(max_bytes) is not int or max_bytes <= 0:
            raise BackendError(
                BackendErrorKind.FATAL,
                "read",
                "input chunk bound must be positive",
            )
        if self._translator.has_bytes:
            return ReadResult(ReadStatus.DATA, self._translator.take(max_bytes))
        try:
            available = self._api.pending_input_count(input_handle)
        except WindowsApiError as error:
            raise _backend_error("read", error) from error
        if available <= 0:
            return ReadResult()
        try:
            records = self._api.read_input(
                input_handle,
                min(available, _MAX_INPUT_RECORDS),
            )
        except WindowsApiError as error:
            raise _backend_error("read", error) from error
        for record in records:
            self._consume(record, output)
        if not self._translator.has_bytes:
            return ReadResult()
        return ReadResult(ReadStatus.DATA, self._translator.take(max_bytes))

    def wait(self, timeout_ms: int, *, include_resize: bool) -> bool:
        input_handle, _output = self._require("wait_for_event")
        if type(timeout_ms) is not int or timeout_ms < 0:
            raise BackendError(
                BackendErrorKind.FATAL,
                "wait_for_event",
                "input wait timeout must not be negative",
            )
        if self._translator.has_bytes or (
            include_resize and self._translator.has_resize
        ) or (include_resize and self._control_events):
            return True
        try:
            return self._api.wait_input(input_handle, min(timeout_ms, _MAX_WAIT_MS))
        except WindowsApiError as error:
            raise _backend_error("wait_for_event", error) from error

    def consume_resize_notification(self) -> bool:
        self._require("resize")
        return self._translator.take_resize()

    def consume_control_notification(self) -> TerminalControl:
        self._require("control signal")
        return (
            self._control_events.popleft()
            if self._control_events
            else TerminalControl.NONE
        )

    def input_modes_changed(self, focus_events: bool, mouse: MouseMode) -> None:
        self._translator.set_modes(focus_events, mouse)


class _WindowsVtTerminalTransport:
    def __init__(self, api: WindowsConsoleApi) -> None:
        self._api = api
        self._input = _WindowsConsoleInput(api)
        self._handles: ConsoleHandles | None = None
        self._saved_output_mode = 0
        self._saved_output_code_page = 0
        self._output_mode_changed = False
        self._output_code_page_changed = False
        self._reserved = False
        self._acquired = False
        self._staged_input = bytearray()
        self._cleanup_errors = 0

    @property
    def acquired(self) -> bool:
        return self._acquired

    @property
    def backend_name(self) -> str:
        return "windows-console"

    @property
    def cleanup_errors(self) -> int:
        return self._cleanup_errors + self._input.cleanup_errors

    @property
    def input_bytes_dropped(self) -> int:
        return self._input.input_bytes_dropped

    def _require(self, operation: str) -> ConsoleHandles:
        if not self._acquired or self._handles is None:
            raise BackendError(
                BackendErrorKind.FATAL,
                operation,
                "Windows Console VT transport is not acquired",
            )
        return self._handles

    def acquire(self) -> None:
        if self._acquired:
            return
        try:
            handles = self._api.standard_handles()
            self._saved_output_mode = self._api.get_console_mode(handles.output)
        except WindowsApiError as error:
            raise BackendError(
                BackendErrorKind.FATAL,
                "initialize",
                "standard input and output must be Windows Console handles",
            ) from error
        self._handles = handles
        try:
            self._saved_output_code_page = self._api.get_output_code_page()
        except WindowsApiError as error:
            self._handles = None
            raise WindowsVtUnavailableError(str(error)) from error
        if self._saved_output_code_page == 0:
            self._handles = None
            raise WindowsVtUnavailableError("console output code-page query failed")

        _reserve_console()
        self._reserved = True
        try:
            output_base = (
                self._saved_output_mode
                | _ENABLE_PROCESSED_OUTPUT
                | _ENABLE_VIRTUAL_TERMINAL_PROCESSING
            )
            try:
                self._api.set_console_mode(
                    handles.output,
                    output_base | _DISABLE_NEWLINE_AUTO_RETURN,
                )
            except WindowsApiError:
                try:
                    self._api.set_console_mode(handles.output, output_base)
                except WindowsApiError as error:
                    raise WindowsVtUnavailableError(
                        "Windows Console virtual-terminal output is unavailable"
                    ) from error
            self._output_mode_changed = True

            try:
                self._api.set_output_code_page(_UTF8_CODE_PAGE)
            except WindowsApiError as error:
                raise WindowsVtUnavailableError(str(error)) from error
            self._output_code_page_changed = True
            self._input.acquire(
                handles.input,
                handles.output,
                virtual_terminal=True,
            )
            self._acquired = True
        except BaseException:
            self._rollback_all()
            raise

    def restore_input(self) -> None:
        self._input.restore()

    def _restore_output(self) -> None:
        if self._handles is not None and self._output_code_page_changed:
            try:
                self._api.set_output_code_page(self._saved_output_code_page)
            except WindowsApiError:
                self._cleanup_errors += 1
            else:
                self._output_code_page_changed = False
        if self._handles is not None and self._output_mode_changed:
            try:
                self._api.set_console_mode(
                    self._handles.output,
                    self._saved_output_mode,
                )
            except WindowsApiError:
                self._cleanup_errors += 1
            else:
                self._output_mode_changed = False

    def _rollback_all(self) -> None:
        self._input.release()
        self._restore_output()
        self._staged_input.clear()
        self._acquired = False
        self._handles = None
        if self._reserved:
            _release_console()
            self._reserved = False

    def release(self) -> None:
        self._rollback_all()

    def query_size(self) -> Size:
        handles = self._require("size")
        try:
            info = self._api.screen_info(handles.output)
        except WindowsApiError as error:
            raise _backend_error("size", error) from error
        return Size(info.width, info.height)

    @staticmethod
    def _platform_hints() -> TerminfoHints:
        return TerminfoHints(
            available=True,
            colors=1 << 24,
            truecolor=True,
            cursor_control=True,
            cursor_shape=True,
            bold=True,
            dim=True,
            italic=False,
            underline=True,
            reverse=True,
            blink=False,
            strike=False,
            title=True,
            mouse=True,
            mouse_mode=MouseMode.SGR_1006,
            focus_events=True,
            bracketed_paste=False,
            keyboard_protocol=KeyboardProtocol.LEGACY,
            hyperlinks=False,
            synchronized_output=False,
            utf8=True,
            emoji_wide=False,
        )

    def discover_profile(
        self,
        environment: Mapping[str, str],
        size: Size,
        backend_version: str,
        options: DiscoveryOptions,
    ) -> CapabilityProfile:
        self._require("capability discovery")
        probes = options.probe_results
        passive = discover_profile(
            environment=environment,
            terminfo=self._platform_hints(),
            probes=probes,
            size=size,
            backend_name=self.backend_name,
            backend_version=backend_version,
            platform_source="windows-console",
            terminal_cache_key="windows-console-vt",
            options=options,
        )
        injected = probes.enabled or probes.cached or bool(probes.completed)
        live_results = False
        cache_path = options.probe_cache_path or default_probe_cache_path()
        if (
            options.enable_active_probes
            and environment.get("TERM") != "dumb"
            and not injected
        ):
            if (
                options.enable_probe_cache
                and cache_path is not None
                and passive.terminal.cache_key
            ):
                cached = load_probe_cache(cache_path, passive.terminal.cache_key)
                if cached is not None:
                    probes = cached
            if not probes.cached:
                run = run_active_probes(
                    self,
                    timeout_ms=options.probe_timeout_ms,
                    probe_width=passive.unicode.utf8,
                )
                if run.end_of_input:
                    raise BackendError(
                        BackendErrorKind.FATAL,
                        "initialize",
                        "terminal input disconnected during active probe",
                    )
                probes = run.results
                self._staged_input.extend(run.preserved_input)
                live_results = bool(probes.completed)
        selected = discover_profile(
            environment=environment,
            terminfo=self._platform_hints(),
            probes=probes,
            size=size,
            backend_name=self.backend_name,
            backend_version=backend_version,
            platform_source="windows-console",
            terminal_cache_key="windows-console-vt",
            options=options,
        )
        if (
            live_results
            and options.enable_probe_cache
            and cache_path is not None
            and selected.terminal.cache_key
        ):
            store_probe_cache(cache_path, selected.terminal.cache_key, probes)
        return selected

    def read(self, max_bytes: int) -> ReadResult:
        self._require("read")
        if type(max_bytes) is not int or max_bytes <= 0:
            raise BackendError(
                BackendErrorKind.FATAL,
                "read",
                "input chunk bound must be positive",
            )
        if self._staged_input:
            selected = bytes(self._staged_input[:max_bytes])
            del self._staged_input[:max_bytes]
            return ReadResult(ReadStatus.DATA, selected)
        return self._input.read(max_bytes)

    def wait_readable(self, timeout_ms: int) -> bool:
        self._require("wait_for_event")
        if self._staged_input:
            return True
        return self._input.wait(timeout_ms, include_resize=False)

    def wait_for_activity(self, timeout_ms: int) -> bool:
        self._require("wait_for_event")
        if self._staged_input:
            return True
        return self._input.wait(timeout_ms, include_resize=True)

    async def wait_for_activity_async(self, timeout_ms: int) -> bool:
        self._require("wait_for_event_async")
        if type(timeout_ms) is not int or timeout_ms < 0:
            raise BackendError(
                BackendErrorKind.FATAL,
                "wait_for_event_async",
                "input wait timeout must not be negative",
            )
        if self._staged_input:
            return True
        return await asyncio.to_thread(
            self._input.wait,
            timeout_ms,
            include_resize=True,
        )

    def write_all(self, data: bytes) -> bool:
        handles = self._require("commit")
        if not isinstance(data, bytes):
            raise TypeError("terminal output must be bytes")
        offset = 0
        while offset < len(data):
            chunk = data[offset : offset + _MAX_WRITE_CHUNK]
            try:
                written = self._api.write(handles.output, chunk)
            except WindowsApiError as error:
                raise _backend_error("commit", error) from error
            if written is None:
                return False
            if type(written) is not int or not 0 <= written <= len(chunk):
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "commit",
                    "Windows Console returned an impossible write count",
                )
            if written == 0:
                raise BackendError(
                    BackendErrorKind.FATAL,
                    "commit",
                    "Windows Console output closed during flush",
                )
            offset += written
        return True

    def consume_resize_notification(self) -> bool:
        self._require("resize")
        return self._input.consume_resize_notification()

    def consume_control_notification(self) -> TerminalControl:
        self._require("control signal")
        return self._input.consume_control_notification()

    def input_modes_changed(self, focus_events: bool, mouse: MouseMode) -> None:
        self._input.input_modes_changed(focus_events, mouse)


def _make_windows_vt_transport(api: WindowsConsoleApi) -> _WindowsVtTerminalTransport:
    return _WindowsVtTerminalTransport(api)


def make_windows_vt_transport() -> TerminalTransport:
    """Create the inert production transport for standard Console handles."""

    if os.name != "nt":
        raise BackendError(
            BackendErrorKind.FATAL,
            "initialize",
            "Windows Console transport is available only on Windows",
        )
    from ._win32_console import make_native_console_api

    return _WindowsVtTerminalTransport(make_native_console_api())


def make_windows_vt_backend(
    config: AnsiVtConfig | None = None,
    *,
    clock: Clock | None = None,
    seq_source: Callable[[], int] | None = None,
) -> AnsiVtBackend:
    """Create an inert preferred-tier direct VT Backend for Windows."""

    return AnsiVtBackend(
        make_windows_vt_transport(),
        config,
        clock=clock,
        seq_source=seq_source,
    )


def make_windows_terminal_backend(
    config: AnsiVtConfig | None = None,
    *,
    clock: Clock | None = None,
    seq_source: Callable[[], int] | None = None,
) -> TieredWindowsBackend:
    """Create the production VT-preferred, legacy-fallback Windows Backend."""

    selected = config or AnsiVtConfig()

    def preferred() -> AnsiVtBackend:
        return make_windows_vt_backend(
            selected,
            clock=clock,
            seq_source=seq_source,
        )

    def fallback() -> Backend:
        from .windows_legacy import (
            LegacyWindowsConsoleConfig,
            make_windows_legacy_backend,
        )

        legacy = LegacyWindowsConsoleConfig(
            backend_version=selected.backend_version,
            initial_size=selected.initial_size,
            environment=selected.environment,
            color_level_override=selected.discovery.color_level_override,
            normalizer=selected.normalizer,
            input_chunk_bytes=selected.input_chunk_bytes,
            max_pending_events=selected.max_pending_events,
            max_transaction_bytes=selected.max_transaction_bytes,
            max_title_bytes=selected.max_title_bytes,
            max_recoverable_commits=selected.max_recoverable_commits,
            resize_settle_ms=selected.resize_settle_ms,
        )
        return make_windows_legacy_backend(
            legacy,
            clock=clock,
            seq_source=seq_source,
        )

    return TieredWindowsBackend(preferred, fallback)


__all__ = [
    "make_windows_terminal_backend",
    "make_windows_vt_backend",
    "make_windows_vt_transport",
]
