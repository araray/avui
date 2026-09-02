"""Hosted-child Windows ConPTY sessions (AVUI-BCK-009/014).

This boundary transports a child's raw UTF-8 VT stream.  It deliberately is
not AVUI's own terminal Backend and does not include a terminal emulator.
Native handles and process-startup structures remain behind an injected API.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
import os
import threading
import time
from types import MappingProxyType
from typing import Protocol
import weakref

from avui.core import Size
from avui.errors import BackendError as StructuredBackendError


DEFAULT_MAX_PENDING_INPUT_BYTES = 1 << 20
DEFAULT_MAX_PENDING_OUTPUT_BYTES = 8 << 20
MAX_CONSOLE_COORDINATE = 32767
MAX_HOSTED_TERMINAL_BYTES = 2**63 - 1
MAX_HOSTED_TERMINAL_WAIT_MS = 2**63 - 1
_MAX_COMMAND_LINE_UNITS = 32766
_MAX_PIPE_CHUNK = 64 * 1024
_MAX_ERROR_BYTES = 1024
_MAX_U64 = 2**64 - 1


class HostedTerminalErrorKind(str, Enum):
    INVALID_ARGUMENT = "invalid-argument"
    UNAVAILABLE = "unavailable"
    SPAWN_FAILED = "spawn-failed"
    IO_FAILED = "io-failed"
    INVALID_STATE = "invalid-state"


class HostedTerminalError(StructuredBackendError):
    """Typed hosted-terminal failure with a safe operation context."""

    def __init__(
        self,
        kind: HostedTerminalErrorKind,
        operation: str,
        detail: str,
    ) -> None:
        if not isinstance(kind, HostedTerminalErrorKind):
            raise TypeError("hosted terminal error kind must be typed")
        if not isinstance(operation, str) or not operation:
            raise ValueError("hosted terminal error operation must be non-empty")
        if not isinstance(detail, str) or not detail:
            raise ValueError("hosted terminal error detail must be non-empty")
        super().__init__(
            f"{operation}: {detail}",
            code="io.hosted_terminal_error",
            retry_safe=kind is HostedTerminalErrorKind.IO_FAILED,
            context={"kind": kind.value, "operation": operation},
        )
        self.kind = kind
        self.operation = operation


class HostedTerminalReadStatus(str, Enum):
    DATA = "data"
    WOULD_BLOCK = "would-block"
    END_OF_STREAM = "end-of-stream"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class HostedTerminalRead:
    status: HostedTerminalReadStatus = HostedTerminalReadStatus.WOULD_BLOCK
    data: bytes = b""
    error: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.status, HostedTerminalReadStatus):
            raise TypeError("hosted terminal read status must be typed")
        if not isinstance(self.data, bytes):
            raise TypeError("hosted terminal read data must be bytes")
        if not isinstance(self.error, str):
            raise TypeError("hosted terminal read error must be a string")
        if self.status is HostedTerminalReadStatus.DATA:
            if not self.data or self.error:
                raise ValueError("data reads require bytes and forbid an error")
        elif self.status is HostedTerminalReadStatus.FAILED:
            if self.data or not self.error:
                raise ValueError("failed reads require an error and forbid data")
        elif self.data or self.error:
            raise ValueError("empty hosted terminal reads carry no payload")


def _utf8_text(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise HostedTerminalError(
            HostedTerminalErrorKind.INVALID_ARGUMENT,
            "configure",
            f"{field_name} must be a string",
        )
    if "\x00" in value:
        raise HostedTerminalError(
            HostedTerminalErrorKind.INVALID_ARGUMENT,
            "configure",
            f"{field_name} contains NUL",
        )
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise HostedTerminalError(
            HostedTerminalErrorKind.INVALID_ARGUMENT,
            "configure",
            f"{field_name} is not valid UTF-8 text",
        ) from error
    return value


def _utf16_units(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def _quote_windows_argument(argument: str) -> str:
    """Quote one argument using the CommandLineToArgvW/CRT inverse rules."""

    if argument and not any(character in ' \t\n\v"' for character in argument):
        return argument
    quoted = ['"']
    backslashes = 0
    for character in argument:
        if character == "\\":
            backslashes += 1
            continue
        if character == '"':
            quoted.append("\\" * (backslashes * 2 + 1))
            quoted.append('"')
        else:
            quoted.append("\\" * backslashes)
            quoted.append(character)
        backslashes = 0
    quoted.append("\\" * (backslashes * 2))
    quoted.append('"')
    return "".join(quoted)


def _windows_command_line(argv: Sequence[str]) -> str:
    selected = " ".join(_quote_windows_argument(argument) for argument in argv)
    if _utf16_units(selected) > _MAX_COMMAND_LINE_UNITS:
        raise HostedTerminalError(
            HostedTerminalErrorKind.INVALID_ARGUMENT,
            "configure",
            "hosted terminal command line exceeds 32766 UTF-16 code units",
        )
    return selected


def _windows_environment_block(
    spec: HostedTerminalSpec,
    inherited: Mapping[str, str],
) -> str:
    """Build the sorted double-NUL Unicode block required by CreateProcessW."""

    selected: dict[str, tuple[str, str]] = {}
    if not spec.env_clear:
        for key, value in inherited.items():
            selected[key.casefold()] = (key, value)
    for key, value in spec.env.items():
        selected[key.casefold()] = (key, value)
    entries = sorted(selected.values(), key=lambda item: item[0].casefold())
    if not entries:
        return "\x00\x00"
    return "".join(f"{key}={value}\x00" for key, value in entries) + "\x00"


@dataclass(frozen=True, slots=True)
class HostedTerminalSpec:
    """Closed, bounded direct-process declaration for one hosted terminal."""

    argv: tuple[str, ...]
    cwd: str = ""
    env: Mapping[str, str] = field(default_factory=dict)
    env_clear: bool = False
    initial_size: Size = Size(80, 24)
    max_pending_input_bytes: int = DEFAULT_MAX_PENDING_INPUT_BYTES
    max_pending_output_bytes: int = DEFAULT_MAX_PENDING_OUTPUT_BYTES

    def __post_init__(self) -> None:
        if isinstance(self.argv, (str, bytes)) or not isinstance(self.argv, Sequence):
            raise HostedTerminalError(
                HostedTerminalErrorKind.INVALID_ARGUMENT,
                "configure",
                "hosted terminal argv must be a sequence of strings",
            )
        argv = tuple(
            _utf8_text(value, f"argv[{index}]") for index, value in enumerate(self.argv)
        )
        if not argv or not argv[0]:
            raise HostedTerminalError(
                HostedTerminalErrorKind.INVALID_ARGUMENT,
                "configure",
                "hosted terminal argv must not be empty",
            )
        _windows_command_line(argv)
        cwd = _utf8_text(self.cwd, "working directory")
        if not isinstance(self.env, Mapping):
            raise HostedTerminalError(
                HostedTerminalErrorKind.INVALID_ARGUMENT,
                "configure",
                "hosted terminal environment must be a string mapping",
            )
        environment: dict[str, str] = {}
        for key, value in self.env.items():
            selected_key = _utf8_text(key, "environment name")
            if not selected_key or "=" in selected_key:
                raise HostedTerminalError(
                    HostedTerminalErrorKind.INVALID_ARGUMENT,
                    "configure",
                    "environment names must be non-empty and contain no '='",
                )
            environment[selected_key] = _utf8_text(value, "environment value")
        if type(self.env_clear) is not bool:
            raise HostedTerminalError(
                HostedTerminalErrorKind.INVALID_ARGUMENT,
                "configure",
                "hosted terminal env_clear must be a boolean",
            )
        if not isinstance(self.initial_size, Size) or not (
            0 < self.initial_size.width <= MAX_CONSOLE_COORDINATE
            and 0 < self.initial_size.height <= MAX_CONSOLE_COORDINATE
        ):
            raise HostedTerminalError(
                HostedTerminalErrorKind.INVALID_ARGUMENT,
                "configure",
                "hosted terminal size must fit positive Console coordinates",
            )
        for name, byte_bound in (
            ("max_pending_input_bytes", self.max_pending_input_bytes),
            ("max_pending_output_bytes", self.max_pending_output_bytes),
        ):
            if (
                type(byte_bound) is not int
                or not 0 < byte_bound <= MAX_HOSTED_TERMINAL_BYTES
            ):
                raise HostedTerminalError(
                    HostedTerminalErrorKind.INVALID_ARGUMENT,
                    "configure",
                    f"{name} must be in range 1..{MAX_HOSTED_TERMINAL_BYTES}",
                )
        object.__setattr__(self, "argv", argv)
        object.__setattr__(self, "cwd", cwd)
        object.__setattr__(self, "env", MappingProxyType(environment))


class _ConptyApiError(RuntimeError):
    """Backend-private native failure containing no child output."""

    def __init__(
        self,
        context: str,
        code: int,
        *,
        hresult: bool = False,
        unavailable: bool = False,
    ) -> None:
        if not isinstance(context, str) or not context:
            raise ValueError("ConPTY API error context must be non-empty")
        if type(code) is not int or not 0 <= code <= 0xFFFFFFFF:
            raise ValueError("ConPTY API error code must be unsigned 32-bit")
        label = "HRESULT" if hresult else "Win32 error"
        super().__init__(f"{context} failed ({label} {code})")
        self.context = context
        self.code = code
        self.hresult = hresult
        self.unavailable = unavailable


class _ConptyNativeProcess(Protocol):
    def write_input(self, data: bytes) -> int: ...

    def close_input(self) -> None: ...

    def read_output(self, max_bytes: int) -> bytes: ...

    def close_output(self) -> None: ...

    def wait_process(self) -> int: ...

    def resize(self, size: Size) -> None: ...

    def terminate_tree(self) -> None: ...

    def close_pseudo_console(self) -> None: ...

    def close(self) -> None: ...


class _ConptyNativeApi(Protocol):
    def start(self, spec: HostedTerminalSpec) -> _ConptyNativeProcess: ...


def _saturating_add(left: int, right: int) -> int:
    return min(_MAX_U64, left + right)


def _truncate_error(value: str) -> str:
    encoded = value.encode("utf-8", "replace")
    if len(encoded) > _MAX_ERROR_BYTES:
        encoded = encoded[:_MAX_ERROR_BYTES]
    return encoded.decode("utf-8", "ignore") or "hosted terminal I/O failed"


def _safe_native_error(context: str, error: BaseException) -> str:
    if isinstance(error, _ConptyApiError):
        return _truncate_error(str(error))
    return f"{context}: {type(error).__name__}"


class _OutputFailure(str, Enum):
    OVERFLOW = "overflow"
    ALLOCATION = "allocation"
    IO = "io"


class _HostedTerminalBuffers:
    """Thread-safe bounded queues shared by session worker threads."""

    def __init__(self, max_input_bytes: int, max_output_bytes: int) -> None:
        if (
            type(max_input_bytes) is not int
            or type(max_output_bytes) is not int
            or max_input_bytes <= 0
            or max_output_bytes <= 0
        ):
            raise HostedTerminalError(
                HostedTerminalErrorKind.INVALID_ARGUMENT,
                "configure",
                "hosted terminal buffer bounds must be positive",
            )
        self._max_input_bytes = max_input_bytes
        self._max_output_bytes = max_output_bytes
        self._lock = threading.Lock()
        self._input_ready = threading.Condition(self._lock)
        self._output_ready = threading.Condition(self._lock)
        self._input: deque[bytes] = deque()
        self._input_bytes = 0
        self._input_closed = False
        self._input_rejected = 0
        self._output = bytearray()
        self._output_offset = 0
        self._output_eof = False
        self._output_failure: _OutputFailure | None = None
        self._output_failure_detail = ""

    def enqueue_input(self, data: bytes) -> bool:
        if not data:
            return True
        with self._input_ready:
            if self._input_closed:
                raise HostedTerminalError(
                    HostedTerminalErrorKind.INVALID_STATE,
                    "write_input",
                    "hosted terminal input is closed",
                )
            if len(data) > self._max_input_bytes - min(
                self._input_bytes,
                self._max_input_bytes,
            ):
                self._input_rejected = _saturating_add(
                    self._input_rejected,
                    len(data),
                )
                return False
            try:
                self._input.append(data)
            except MemoryError:
                self._input_rejected = _saturating_add(
                    self._input_rejected,
                    len(data),
                )
                return False
            self._input_bytes += len(data)
            self._input_ready.notify()
            return True

    def wait_take_input(self) -> bytes | None:
        with self._input_ready:
            self._input_ready.wait_for(lambda: self._input_closed or bool(self._input))
            if not self._input:
                return None
            selected = self._input.popleft()
            self._input_bytes -= len(selected)
            return selected

    def close_input(self, *, discard_pending: bool) -> None:
        with self._input_ready:
            self._input_closed = True
            if discard_pending:
                self._input.clear()
                self._input_bytes = 0
            self._input_ready.notify_all()

    def _buffered_output_unlocked(self) -> int:
        return len(self._output) - self._output_offset

    def append_output(self, data: bytes) -> bool:
        if not data:
            return True
        with self._output_ready:
            if self._output_failure is not None or self._output_eof:
                return False
            buffered = self._buffered_output_unlocked()
            if len(data) > self._max_output_bytes - min(
                buffered,
                self._max_output_bytes,
            ):
                self._output_failure = _OutputFailure.OVERFLOW
                self._output_ready.notify_all()
                return False
            try:
                if self._output_offset:
                    del self._output[: self._output_offset]
                    self._output_offset = 0
                self._output.extend(data)
            except MemoryError:
                self._output_failure = _OutputFailure.ALLOCATION
                self._output_ready.notify_all()
                return False
            self._output_ready.notify_all()
            return True

    def mark_output_eof(self) -> None:
        with self._output_ready:
            self._output_eof = True
            self._output_ready.notify_all()

    def mark_output_failure(self, detail: str) -> None:
        with self._output_ready:
            if self._output_failure is None:
                self._output_failure = _OutputFailure.IO
                self._output_failure_detail = _truncate_error(detail)
            self._output_ready.notify_all()

    def read_output(self, max_bytes: int) -> HostedTerminalRead:
        if type(max_bytes) is not int or not 0 < max_bytes <= MAX_HOSTED_TERMINAL_BYTES:
            raise HostedTerminalError(
                HostedTerminalErrorKind.INVALID_ARGUMENT,
                "read_output",
                f"read bound must be in range 1..{MAX_HOSTED_TERMINAL_BYTES}",
            )
        with self._output_ready:
            if self._output_failure is not None:
                if self._output_failure is _OutputFailure.OVERFLOW:
                    detail = (
                        "hosted terminal output exceeded its bounded pending "
                        f"buffer ({self._max_output_bytes} bytes)"
                    )
                elif self._output_failure is _OutputFailure.ALLOCATION:
                    detail = "hosted terminal output buffer allocation failed"
                else:
                    detail = self._output_failure_detail or "hosted terminal I/O failed"
                return HostedTerminalRead(
                    HostedTerminalReadStatus.FAILED,
                    error=detail,
                )
            available = self._buffered_output_unlocked()
            if available:
                count = min(available, max_bytes)
                try:
                    selected = bytes(
                        self._output[self._output_offset : self._output_offset + count]
                    )
                except MemoryError:
                    self._output_failure = _OutputFailure.ALLOCATION
                    self._output_ready.notify_all()
                    return HostedTerminalRead(
                        HostedTerminalReadStatus.FAILED,
                        error="hosted terminal output buffer allocation failed",
                    )
                self._output_offset += count
                if self._output_offset == len(self._output):
                    self._output.clear()
                    self._output_offset = 0
                return HostedTerminalRead(
                    HostedTerminalReadStatus.DATA,
                    data=selected,
                )
            if self._output_eof:
                return HostedTerminalRead(HostedTerminalReadStatus.END_OF_STREAM)
            return HostedTerminalRead()

    def wait_for_activity(self, timeout_ms: int) -> bool:
        if (
            type(timeout_ms) is not int
            or not 0 <= timeout_ms <= MAX_HOSTED_TERMINAL_WAIT_MS
        ):
            raise HostedTerminalError(
                HostedTerminalErrorKind.INVALID_ARGUMENT,
                "wait_for_activity",
                f"timeout must be in range 0..{MAX_HOSTED_TERMINAL_WAIT_MS}",
            )
        with self._output_ready:

            def ready() -> bool:
                return (
                    self._buffered_output_unlocked() != 0
                    or self._output_eof
                    or self._output_failure is not None
                )

            if ready():
                return True
            timeout_seconds = min(
                timeout_ms / 1000.0,
                threading.TIMEOUT_MAX,
            )
            deadline = time.monotonic() + timeout_seconds
            while not ready():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._output_ready.wait(min(remaining, threading.TIMEOUT_MAX))
            return True

    @property
    def input_bytes_rejected(self) -> int:
        with self._lock:
            return self._input_rejected

    @property
    def pending_input_bytes(self) -> int:
        with self._lock:
            return self._input_bytes

    @property
    def pending_output_bytes(self) -> int:
        with self._lock:
            return self._buffered_output_unlocked()


def _require_native_process(value: object) -> _ConptyNativeProcess:
    required = (
        "write_input",
        "close_input",
        "read_output",
        "close_output",
        "wait_process",
        "resize",
        "terminate_tree",
        "close_pseudo_console",
        "close",
    )
    if any(not callable(getattr(value, name, None)) for name in required):
        raise HostedTerminalError(
            HostedTerminalErrorKind.SPAWN_FAILED,
            "initialize",
            "native ConPTY factory returned an invalid process",
        )
    return value  # type: ignore[return-value]


class _HostedTerminalController:
    def __init__(self, spec: HostedTerminalSpec, api: _ConptyNativeApi) -> None:
        self._spec = spec
        self._api = api
        self._buffers = _HostedTerminalBuffers(
            spec.max_pending_input_bytes,
            spec.max_pending_output_bytes,
        )
        self._lock = threading.Lock()
        self._closed_ready = threading.Condition(self._lock)
        self._native: _ConptyNativeProcess | None = None
        self._input_thread: threading.Thread | None = None
        self._output_thread: threading.Thread | None = None
        self._monitor_thread: threading.Thread | None = None
        self._running = False
        self._closing = False
        self._closed = False
        self._exit_code: int | None = None
        self._cleanup_errors = 0

    def start(self) -> None:
        try:
            native = _require_native_process(self._api.start(self._spec))
        except HostedTerminalError:
            raise
        except _ConptyApiError as error:
            raise HostedTerminalError(
                (
                    HostedTerminalErrorKind.UNAVAILABLE
                    if error.unavailable
                    else HostedTerminalErrorKind.SPAWN_FAILED
                ),
                "initialize",
                str(error),
            ) from error
        except BaseException as error:
            raise HostedTerminalError(
                HostedTerminalErrorKind.SPAWN_FAILED,
                "initialize",
                f"native ConPTY startup failed: {type(error).__name__}",
            ) from error
        self._native = native
        with self._lock:
            self._running = True
        self._output_thread = threading.Thread(
            target=self._output_loop,
            name="avui-conpty-output",
        )
        self._input_thread = threading.Thread(
            target=self._input_loop,
            name="avui-conpty-input",
        )
        self._monitor_thread = threading.Thread(
            target=self._monitor_loop,
            name="avui-conpty-monitor",
        )
        try:
            self._output_thread.start()
            self._input_thread.start()
            self._monitor_thread.start()
        except BaseException as error:
            self._buffers.mark_output_failure(
                f"ConPTY worker creation failed: {type(error).__name__}"
            )
            self.close()
            raise HostedTerminalError(
                HostedTerminalErrorKind.SPAWN_FAILED,
                "initialize",
                "ConPTY worker creation failed",
            ) from error

    def _is_running(self) -> bool:
        with self._lock:
            return self._running and not self._closed

    def write_input(self, data: bytes) -> bool:
        if not isinstance(data, bytes):
            raise TypeError("hosted terminal input must be bytes")
        with self._lock:
            if self._closed or not self._running:
                raise HostedTerminalError(
                    HostedTerminalErrorKind.INVALID_STATE,
                    "write_input",
                    "hosted terminal process is not running",
                )
        return self._buffers.enqueue_input(data)

    def close_input(self) -> None:
        self._buffers.close_input(discard_pending=False)

    def read_output(self, max_bytes: int) -> HostedTerminalRead:
        return self._buffers.read_output(max_bytes)

    def wait_for_activity(self, timeout_ms: int) -> bool:
        return self._buffers.wait_for_activity(timeout_ms)

    async def wait_for_activity_async(self, timeout_ms: int) -> bool:
        return await asyncio.to_thread(self.wait_for_activity, timeout_ms)

    def resize(self, size: Size) -> None:
        if not isinstance(size, Size) or not (
            0 < size.width <= MAX_CONSOLE_COORDINATE
            and 0 < size.height <= MAX_CONSOLE_COORDINATE
        ):
            raise HostedTerminalError(
                HostedTerminalErrorKind.INVALID_ARGUMENT,
                "resize",
                "hosted terminal size must fit positive Console coordinates",
            )
        with self._lock:
            if self._closed or not self._running or self._native is None:
                raise HostedTerminalError(
                    HostedTerminalErrorKind.INVALID_STATE,
                    "resize",
                    "hosted terminal process is not running",
                )
            native = self._native
        try:
            native.resize(size)
        except _ConptyApiError as error:
            raise HostedTerminalError(
                HostedTerminalErrorKind.IO_FAILED,
                "resize",
                str(error),
            ) from error
        except BaseException as error:
            raise HostedTerminalError(
                HostedTerminalErrorKind.IO_FAILED,
                "resize",
                f"native ConPTY resize failed: {type(error).__name__}",
            ) from error

    @property
    def running(self) -> bool:
        return self._is_running()

    @property
    def exit_code(self) -> int | None:
        with self._lock:
            return self._exit_code

    @property
    def input_bytes_rejected(self) -> int:
        return self._buffers.input_bytes_rejected

    @property
    def cleanup_errors(self) -> int:
        with self._lock:
            return self._cleanup_errors

    def _cleanup(self, action: Callable[[], object]) -> None:
        try:
            action()
        except BaseException:
            with self._lock:
                self._cleanup_errors = _saturating_add(self._cleanup_errors, 1)

    def terminate(self) -> None:
        self._buffers.close_input(discard_pending=True)
        with self._lock:
            native = self._native
            should_terminate = self._running and native is not None
        if should_terminate and native is not None:
            self._cleanup(native.terminate_tree)

    def close(self) -> None:
        with self._closed_ready:
            if self._closed:
                return
            if self._closing:
                self._closed_ready.wait_for(lambda: self._closed)
                return
            self._closing = True

        self.terminate()
        monitor = self._monitor_thread
        if monitor is not None and monitor.ident is not None:
            monitor.join()
        else:
            native = self._native
            if native is not None:
                try:
                    code = native.wait_process()
                except BaseException as error:
                    self._buffers.mark_output_failure(
                        _safe_native_error("ConPTY process wait", error)
                    )
                else:
                    with self._lock:
                        self._exit_code = code
                        self._running = False
                output = self._output_thread
                if output is None or output.ident is None:
                    self._cleanup(native.close_output)
                    self._cleanup(native.close_input)
                self._cleanup(native.close_pseudo_console)

        self._buffers.close_input(discard_pending=True)
        input_worker = self._input_thread
        if input_worker is not None and input_worker.ident is not None:
            input_worker.join()
        output_worker = self._output_thread
        if output_worker is not None and output_worker.ident is not None:
            output_worker.join()
        native = self._native
        if native is not None:
            self._cleanup(native.close_pseudo_console)
            self._cleanup(native.close)

        with self._closed_ready:
            self._running = False
            self._closed = True
            self._closing = False
            self._closed_ready.notify_all()

    def _input_loop(self) -> None:
        native = self._native
        assert native is not None
        try:
            while (selected := self._buffers.wait_take_input()) is not None:
                offset = 0
                while offset < len(selected):
                    chunk = selected[offset : offset + _MAX_PIPE_CHUNK]
                    written = native.write_input(chunk)
                    if type(written) is not int or not 0 < written <= len(chunk):
                        raise _ConptyApiError("ConPTY input write", 29)
                    offset += written
        except BaseException as error:
            if self._is_running():
                self._buffers.mark_output_failure(
                    _safe_native_error("ConPTY input worker failed", error)
                )
                self.terminate()
        finally:
            self._cleanup(native.close_input)

    def _output_loop(self) -> None:
        native = self._native
        assert native is not None
        try:
            while True:
                selected = native.read_output(_MAX_PIPE_CHUNK)
                if not isinstance(selected, bytes):
                    raise _ConptyApiError("ConPTY output read", 13)
                if not selected:
                    break
                if not self._buffers.append_output(selected):
                    self.terminate()
                    break
        except BaseException as error:
            if self._is_running():
                self._buffers.mark_output_failure(
                    _safe_native_error("ConPTY output worker failed", error)
                )
                self.terminate()
        finally:
            self._cleanup(native.close_output)
            self._buffers.mark_output_eof()

    def _monitor_loop(self) -> None:
        native = self._native
        assert native is not None
        try:
            code = native.wait_process()
            if type(code) is not int or not 0 <= code <= 0xFFFFFFFF:
                raise _ConptyApiError("ConPTY process exit code", 13)
            with self._lock:
                self._exit_code = code
                self._running = False
        except BaseException as error:
            self._buffers.mark_output_failure(
                _safe_native_error("ConPTY process wait", error)
            )
            self.terminate()
            with self._lock:
                self._running = False
        finally:
            self._buffers.close_input(discard_pending=True)
            self._cleanup(native.close_pseudo_console)


class HostedTerminalSession(Protocol):
    """Handle-free public contract for a live hosted-child terminal."""

    def write_input(self, data: bytes) -> bool: ...

    def close_input(self) -> None: ...

    def read_output(self, max_bytes: int) -> HostedTerminalRead: ...

    def wait_for_activity(self, timeout_ms: int) -> bool: ...

    async def wait_for_activity_async(self, timeout_ms: int) -> bool: ...

    def resize(self, size: Size) -> None: ...

    @property
    def running(self) -> bool: ...

    @property
    def exit_code(self) -> int | None: ...

    @property
    def input_bytes_rejected(self) -> int: ...

    @property
    def cleanup_errors(self) -> int: ...

    def terminate(self) -> None: ...

    def close(self) -> None: ...

    def __enter__(self) -> HostedTerminalSession: ...

    def __exit__(self, *ignored: object) -> None: ...


class _HostedTerminalSession:
    """Concrete finalizer-owning session returned only by the factory."""

    def __init__(self, controller: _HostedTerminalController) -> None:
        self._controller = controller
        self._finalizer = weakref.finalize(self, controller.close)

    def write_input(self, data: bytes) -> bool:
        return self._controller.write_input(data)

    def close_input(self) -> None:
        self._controller.close_input()

    def read_output(self, max_bytes: int) -> HostedTerminalRead:
        return self._controller.read_output(max_bytes)

    def wait_for_activity(self, timeout_ms: int) -> bool:
        return self._controller.wait_for_activity(timeout_ms)

    async def wait_for_activity_async(self, timeout_ms: int) -> bool:
        return await self._controller.wait_for_activity_async(timeout_ms)

    def resize(self, size: Size) -> None:
        self._controller.resize(size)

    @property
    def running(self) -> bool:
        return self._controller.running

    @property
    def exit_code(self) -> int | None:
        return self._controller.exit_code

    @property
    def input_bytes_rejected(self) -> int:
        return self._controller.input_bytes_rejected

    @property
    def cleanup_errors(self) -> int:
        return self._controller.cleanup_errors

    def terminate(self) -> None:
        self._controller.terminate()

    def close(self) -> None:
        self._finalizer()

    def __enter__(self) -> _HostedTerminalSession:
        return self

    def __exit__(self, *ignored: object) -> None:
        self.close()


def _make_conpty_hosted_terminal(
    spec: HostedTerminalSpec,
    api: _ConptyNativeApi,
) -> HostedTerminalSession:
    if not isinstance(spec, HostedTerminalSpec):
        raise TypeError("hosted terminal spec must be a HostedTerminalSpec")
    if api is None:
        raise TypeError("native ConPTY API must not be None")
    controller = _HostedTerminalController(spec, api)
    controller.start()
    return _HostedTerminalSession(controller)


def make_conpty_hosted_terminal(
    spec: HostedTerminalSpec,
) -> HostedTerminalSession:
    """Start one native ConPTY-hosted child session on Windows."""

    if os.name != "nt":
        raise HostedTerminalError(
            HostedTerminalErrorKind.UNAVAILABLE,
            "initialize",
            "ConPTY hosted terminals are available only on Windows",
        )
    from ._win32_conpty import make_native_conpty_api

    return _make_conpty_hosted_terminal(spec, make_native_conpty_api())


__all__ = [
    "DEFAULT_MAX_PENDING_INPUT_BYTES",
    "DEFAULT_MAX_PENDING_OUTPUT_BYTES",
    "HostedTerminalError",
    "HostedTerminalErrorKind",
    "HostedTerminalRead",
    "HostedTerminalReadStatus",
    "HostedTerminalSession",
    "HostedTerminalSpec",
    "MAX_CONSOLE_COORDINATE",
    "MAX_HOSTED_TERMINAL_BYTES",
    "MAX_HOSTED_TERMINAL_WAIT_MS",
    "make_conpty_hosted_terminal",
]
