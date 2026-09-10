"""Native Windows Job Object execution for :mod:`avui.data.execution`.

The public process API stays platform-neutral.  This module owns every Win32
handle and startup structure needed to create a child suspended, restrict its
inherited handles, attach its complete process tree to a kill-on-close Job
Object, and only then allow it to run (AVUI-DAT-012/014).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import ctypes
from dataclasses import dataclass
from enum import Enum
import os
import threading
import time
from typing import Any, ClassVar, Protocol, cast

from avui.i18n import Argument

from .execution import (
    STDERR_HEAD_BYTES,
    ExecOutcome,
    ExecResult,
    ExecSpec,
    OutputChunkSink,
    OutputIdleSink,
    ProcessCancellation,
    StderrDisposition,
    StderrLogSink,
)
from .messages import translate


_DWORD = ctypes.c_uint32
_WORD = ctypes.c_uint16
_BOOL = ctypes.c_int32
_HANDLE = ctypes.c_void_p
_SIZE_T = ctypes.c_size_t
_ULONG_PTR = ctypes.c_size_t

_CREATE_SUSPENDED = 0x00000004
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_CREATE_NO_WINDOW = 0x08000000
_STARTF_USESTDHANDLES = 0x00000100
_PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
_HANDLE_FLAG_INHERIT = 0x00000001
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_OPEN_EXISTING = 3
_WAIT_OBJECT_0 = 0
_WAIT_TIMEOUT = 258
_WAIT_FAILED = 0xFFFFFFFF
_INFINITE = 0xFFFFFFFF
_STILL_ACTIVE = 259
_ERROR_BROKEN_PIPE = 109
_ERROR_HANDLE_EOF = 38
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_MAX_COMMAND_LINE_UNITS = 32766
_READ_BYTES = 64 * 1024
_MAX_DRAIN_CHUNKS = 16
_POLL_MS = 10


class _SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [
        ("nLength", _DWORD),
        ("lpSecurityDescriptor", ctypes.c_void_p),
        ("bInheritHandle", _BOOL),
    ]


class _STARTUPINFOW(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [
        ("cb", _DWORD),
        ("lpReserved", ctypes.c_wchar_p),
        ("lpDesktop", ctypes.c_wchar_p),
        ("lpTitle", ctypes.c_wchar_p),
        ("dwX", _DWORD),
        ("dwY", _DWORD),
        ("dwXSize", _DWORD),
        ("dwYSize", _DWORD),
        ("dwXCountChars", _DWORD),
        ("dwYCountChars", _DWORD),
        ("dwFillAttribute", _DWORD),
        ("dwFlags", _DWORD),
        ("wShowWindow", _WORD),
        ("cbReserved2", _WORD),
        ("lpReserved2", ctypes.POINTER(ctypes.c_ubyte)),
        ("hStdInput", _HANDLE),
        ("hStdOutput", _HANDLE),
        ("hStdError", _HANDLE),
    ]


class _STARTUPINFOEXW(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [
        ("StartupInfo", _STARTUPINFOW),
        ("lpAttributeList", ctypes.c_void_p),
    ]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [
        ("hProcess", _HANDLE),
        ("hThread", _HANDLE),
        ("dwProcessId", _DWORD),
        ("dwThreadId", _DWORD),
    ]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", _DWORD),
        ("MinimumWorkingSetSize", _SIZE_T),
        ("MaximumWorkingSetSize", _SIZE_T),
        ("ActiveProcessLimit", _DWORD),
        ("Affinity", _ULONG_PTR),
        ("PriorityClass", _DWORD),
        ("SchedulingClass", _DWORD),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", _SIZE_T),
        ("JobMemoryLimit", _SIZE_T),
        ("PeakProcessMemoryUsed", _SIZE_T),
        ("PeakJobMemoryUsed", _SIZE_T),
    ]


class _Win32ExecutionError(RuntimeError):
    """Safe native failure containing only an operation and numeric code."""

    def __init__(self, operation: str, code: int) -> None:
        if not isinstance(operation, str) or not operation:
            raise ValueError("Windows execution operation must be non-empty")
        if type(code) is not int or not 0 <= code <= 0xFFFFFFFF:
            raise ValueError("Windows execution error code must be unsigned 32-bit")
        super().__init__(f"{operation} failed (Win32 error {code})")
        self.operation = operation
        self.code = code


class _WindowsPipeReadStatus(str, Enum):
    DATA = "data"
    WOULD_BLOCK = "would-block"
    END_OF_STREAM = "end-of-stream"


@dataclass(frozen=True, slots=True)
class _WindowsPipeRead:
    status: _WindowsPipeReadStatus
    data: bytes = b""

    def __post_init__(self) -> None:
        if not isinstance(self.status, _WindowsPipeReadStatus):
            raise TypeError("Windows pipe read status must be typed")
        if not isinstance(self.data, bytes):
            raise TypeError("Windows pipe read data must be bytes")
        if (self.status is _WindowsPipeReadStatus.DATA) != bool(self.data):
            raise ValueError("only data reads may carry a non-empty payload")


class _WindowsOwnedProcess(Protocol):
    def read_stdout(self, max_bytes: int) -> _WindowsPipeRead: ...

    def read_stderr(self, max_bytes: int) -> _WindowsPipeRead: ...

    def wait(self, timeout_ms: int) -> bool: ...

    def exit_code(self) -> int: ...

    def terminate_tree(self) -> None: ...

    def close(self) -> None: ...


class _WindowsProcessApi(Protocol):
    def start(self, spec: ExecSpec) -> _WindowsOwnedProcess: ...


def _last_error_code() -> int:
    getter = cast(Callable[[], int], getattr(ctypes, "get_last_error"))
    return int(getter())


def _handle_value(value: Any, operation: str) -> int:
    selected = ctypes.cast(value, ctypes.c_void_p).value
    if selected is None or selected == _INVALID_HANDLE_VALUE:
        raise _Win32ExecutionError(operation, _last_error_code())
    return int(selected)


def _utf16_units(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def _quote_windows_argument(argument: str) -> str:
    """Invert the Microsoft C-runtime command-line parser for one argv item."""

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


def _effective_environment(
    spec: ExecSpec,
    inherited: Mapping[str, str],
) -> dict[str, tuple[str, str]]:
    selected: dict[str, tuple[str, str]] = {}
    if not spec.env_clear:
        for key, value in inherited.items():
            selected[key.casefold()] = (key, value)
    for key, value in spec.env.items():
        selected[key.casefold()] = (key, value)
    return selected


def _windows_command_line(
    spec: ExecSpec,
    inherited: Mapping[str, str],
) -> str:
    if spec.shell:
        effective = _effective_environment(spec, inherited)
        shell = effective.get("comspec", ("COMSPEC", "cmd.exe"))[1] or "cmd.exe"
        selected = (
            _quote_windows_argument(shell) + ' /D /S /C "' + spec.shell_command + '"'
        )
    else:
        selected = " ".join(_quote_windows_argument(item) for item in spec.argv)
    if _utf16_units(selected) > _MAX_COMMAND_LINE_UNITS:
        raise _Win32ExecutionError("CreateProcessW command line", 206)
    return selected


def _windows_environment_block(
    spec: ExecSpec,
    inherited: Mapping[str, str],
) -> str:
    entries = sorted(
        _effective_environment(spec, inherited).values(),
        key=lambda item: item[0].casefold(),
    )
    if not entries:
        return "\x00\x00"
    return "".join(f"{key}={value}\x00" for key, value in entries) + "\x00"


def _safe_error(operation: str, error: BaseException) -> str:
    if isinstance(error, _Win32ExecutionError):
        return str(error)
    return f"{operation} failed: {type(error).__name__}"


def _duration_ms(start_ns: int) -> int:
    return max(0, (time.monotonic_ns() - start_ns) // 1_000_000)


def _require_process(value: object) -> _WindowsOwnedProcess:
    required = (
        "read_stdout",
        "read_stderr",
        "wait",
        "exit_code",
        "terminate_tree",
        "close",
    )
    if any(not callable(getattr(value, name, None)) for name in required):
        raise _Win32ExecutionError("Windows process adapter", 13)
    return value  # type: ignore[return-value]


def run_windows_process(
    spec: ExecSpec,
    cancellation: ProcessCancellation,
    on_stdout_chunk: OutputChunkSink | None,
    stderr_log: StderrLogSink | None,
    *,
    on_output_idle: OutputIdleSink | None,
    retain_stdout: bool,
    api: _WindowsProcessApi,
    start_ns: int | None = None,
) -> ExecResult:
    """Supervise one injected or native Windows Job Object process tree."""

    selected_start = time.monotonic_ns() if start_ns is None else start_ns
    try:
        process = _require_process(api.start(spec))
    except BaseException as spawn_error:
        return ExecResult(
            ExecOutcome.SPAWN_FAILED,
            duration_ms=_duration_ms(selected_start),
            error=_safe_error("process spawn", spawn_error),
        )

    stdout = bytearray()
    stdout_seen = 0
    stderr_head = bytearray()
    stdout_open = True
    stderr_open = True
    process_done = False
    outcome = ExecOutcome.EXITED
    result_error = ""
    killed = False
    log_failed = False
    deadline = time.monotonic() + spec.timeout_ms / 1000.0 if spec.timeout_ms else None

    def terminate_tree() -> None:
        nonlocal process_done
        try:
            process.terminate_tree()
        except BaseException as terminate_error:
            teardown_errors.append(
                _safe_error("process-tree termination", terminate_error)
            )
        try:
            process_done = process.wait(_INFINITE)
        except BaseException as wait_error:
            teardown_errors.append(_safe_error("process wait", wait_error))

    teardown_errors: list[str] = []

    def fail(
        selected_outcome: ExecOutcome,
        detail: str,
        *,
        terminate: bool = True,
    ) -> None:
        nonlocal outcome, result_error, killed
        if killed:
            return
        outcome = selected_outcome
        result_error = detail
        killed = terminate
        if terminate:
            terminate_tree()

    def pump_stdout() -> None:
        nonlocal stdout_open, stdout_seen
        for _ in range(_MAX_DRAIN_CHUNKS):
            try:
                read = process.read_stdout(_READ_BYTES)
            except BaseException as read_error:
                stdout_open = False
                fail(
                    ExecOutcome.SPAWN_FAILED,
                    _safe_error("stdout read", read_error),
                )
                return
            if read.status is _WindowsPipeReadStatus.WOULD_BLOCK:
                return
            if read.status is _WindowsPipeReadStatus.END_OF_STREAM:
                stdout_open = False
                return
            room = spec.max_output - min(stdout_seen, spec.max_output)
            delivered = read.data[:room]
            if delivered:
                stdout_seen += len(delivered)
                if retain_stdout:
                    try:
                        stdout.extend(delivered)
                    except MemoryError:
                        fail(
                            ExecOutcome.SPAWN_FAILED,
                            "stdout buffer allocation failed",
                        )
                        return
                if on_stdout_chunk is not None:
                    try:
                        on_stdout_chunk(delivered)
                    except BaseException:
                        fail(
                            ExecOutcome.SPAWN_FAILED,
                            "stdout chunk sink failed: internal",
                        )
                        return
            if len(read.data) > room:
                fail(
                    ExecOutcome.TRUNCATED,
                    translate(
                        "data.command.output_exceeded",
                        {"max_output": Argument.number(spec.max_output)},
                    ),
                )
                return

    def pump_stderr() -> None:
        nonlocal stderr_open, log_failed
        for _ in range(_MAX_DRAIN_CHUNKS):
            try:
                read = process.read_stderr(_READ_BYTES)
            except BaseException as read_error:
                stderr_open = False
                fail(
                    ExecOutcome.SPAWN_FAILED,
                    _safe_error("stderr read", read_error),
                )
                return
            if read.status is _WindowsPipeReadStatus.WOULD_BLOCK:
                return
            if read.status is _WindowsPipeReadStatus.END_OF_STREAM:
                stderr_open = False
                return
            if (
                spec.stderr_mode is StderrDisposition.LOG
                and stderr_log is not None
                and not log_failed
            ):
                try:
                    stderr_log(read.data)
                except BaseException:
                    log_failed = True
            room = STDERR_HEAD_BYTES - len(stderr_head)
            if room > 0:
                try:
                    stderr_head.extend(read.data[:room])
                except MemoryError:
                    fail(
                        ExecOutcome.SPAWN_FAILED,
                        "stderr buffer allocation failed",
                    )
                    return

    try:
        while stdout_open or stderr_open or not process_done:
            if not killed and cancellation.requested:
                fail(ExecOutcome.CANCELLED, "execution cancelled")
            elif not killed and deadline is not None and time.monotonic() >= deadline:
                fail(
                    ExecOutcome.TIMEOUT,
                    translate(
                        "data.command.timeout",
                        {"timeout_ms": Argument.number(spec.timeout_ms)},
                    ),
                )

            if stdout_open:
                pump_stdout()
            if stderr_open:
                pump_stderr()

            if not process_done:
                try:
                    process_done = process.wait(_POLL_MS)
                except BaseException as wait_error:
                    fail(
                        ExecOutcome.SPAWN_FAILED,
                        _safe_error("process wait", wait_error),
                    )
            elif stdout_open or stderr_open:
                time.sleep(0.001)

            if on_output_idle is not None and not killed:
                try:
                    on_output_idle()
                except BaseException:
                    fail(
                        ExecOutcome.SPAWN_FAILED,
                        "output idle sink failed: internal",
                    )

        exit_code: int | None = None
        if outcome is ExecOutcome.EXITED:
            try:
                exit_code = process.exit_code()
            except BaseException as exit_error:
                outcome = ExecOutcome.SPAWN_FAILED
                result_error = _safe_error("process exit query", exit_error)
        if log_failed and not result_error:
            result_error = "stderr log sink failed: internal"
        if teardown_errors and not result_error:
            result_error = teardown_errors[0]
        return ExecResult(
            outcome,
            exit_code,
            None,
            bytes(stdout),
            bytes(stderr_head),
            _duration_ms(selected_start),
            result_error,
        )
    finally:
        try:
            process.close()
        except BaseException:
            pass


class _ProcThreadAttributes:
    def __init__(self, kernel32: Any, inherited_handles: Sequence[int]) -> None:
        self._kernel32 = kernel32
        self._storage: ctypes.Array[ctypes.c_char] | None = None
        self._list: ctypes.c_void_p | None = None
        self._handles: ctypes.Array[ctypes.c_void_p] | None = None
        required = _SIZE_T()
        kernel32.InitializeProcThreadAttributeList(
            None,
            _DWORD(1),
            _DWORD(0),
            ctypes.byref(required),
        )
        if required.value == 0:
            raise _Win32ExecutionError(
                "process handle-list size",
                _last_error_code(),
            )
        try:
            storage = ctypes.create_string_buffer(required.value)
        except (MemoryError, OverflowError) as error:
            raise _Win32ExecutionError("process handle-list allocation", 8) from error
        selected = ctypes.cast(storage, ctypes.c_void_p)
        if not kernel32.InitializeProcThreadAttributeList(
            selected,
            _DWORD(1),
            _DWORD(0),
            ctypes.byref(required),
        ):
            raise _Win32ExecutionError(
                "process handle-list initialization",
                _last_error_code(),
            )
        self._storage = storage
        self._list = selected
        handles_type = _HANDLE * len(inherited_handles)
        handles = handles_type(*(ctypes.c_void_p(item) for item in inherited_handles))
        self._handles = handles
        if not kernel32.UpdateProcThreadAttribute(
            selected,
            _DWORD(0),
            _SIZE_T(_PROC_THREAD_ATTRIBUTE_HANDLE_LIST),
            ctypes.cast(handles, ctypes.c_void_p),
            _SIZE_T(ctypes.sizeof(handles)),
            None,
            None,
        ):
            self.close()
            raise _Win32ExecutionError(
                "process handle-list update",
                _last_error_code(),
            )

    @property
    def pointer(self) -> ctypes.c_void_p:
        if self._list is None:
            raise _Win32ExecutionError("process handle-list", 87)
        return self._list

    def close(self) -> None:
        if self._list is not None:
            self._kernel32.DeleteProcThreadAttributeList(self._list)
            self._list = None
            self._handles = None
            self._storage = None


class _CtypesWindowsOwnedProcess:
    def __init__(
        self,
        kernel32: Any,
        *,
        stdout_read: int,
        stderr_read: int | None,
        process: int,
        job: int,
    ) -> None:
        self._kernel32 = kernel32
        self._lock = threading.Lock()
        self._stdout_read: int | None = stdout_read
        self._stderr_read: int | None = stderr_read
        self._process: int | None = process
        self._job: int | None = job
        self._closed = False

    @staticmethod
    def _native(handle: int) -> ctypes.c_void_p:
        return ctypes.c_void_p(handle)

    def _close_handle(self, handle: int, operation: str) -> None:
        if not self._kernel32.CloseHandle(self._native(handle)):
            raise _Win32ExecutionError(operation, _last_error_code())

    def _read_pipe(self, attribute: str, max_bytes: int) -> _WindowsPipeRead:
        if type(max_bytes) is not int or not 0 < max_bytes <= 0xFFFFFFFF:
            raise ValueError("Windows pipe read bound must be unsigned 32-bit")
        with self._lock:
            handle = cast(int | None, getattr(self, attribute))
        if handle is None:
            return _WindowsPipeRead(_WindowsPipeReadStatus.END_OF_STREAM)
        available = _DWORD()
        if not self._kernel32.PeekNamedPipe(
            self._native(handle),
            None,
            _DWORD(0),
            None,
            ctypes.byref(available),
            None,
        ):
            code = _last_error_code()
            if code in (_ERROR_BROKEN_PIPE, _ERROR_HANDLE_EOF):
                self._close_pipe(attribute, handle)
                return _WindowsPipeRead(_WindowsPipeReadStatus.END_OF_STREAM)
            raise _Win32ExecutionError("PeekNamedPipe", code)
        if available.value == 0:
            return _WindowsPipeRead(_WindowsPipeReadStatus.WOULD_BLOCK)
        wanted = min(max_bytes, int(available.value))
        buffer = ctypes.create_string_buffer(wanted)
        received = _DWORD()
        if not self._kernel32.ReadFile(
            self._native(handle),
            buffer,
            _DWORD(wanted),
            ctypes.byref(received),
            None,
        ):
            code = _last_error_code()
            if code in (_ERROR_BROKEN_PIPE, _ERROR_HANDLE_EOF):
                self._close_pipe(attribute, handle)
                return _WindowsPipeRead(_WindowsPipeReadStatus.END_OF_STREAM)
            raise _Win32ExecutionError("ReadFile", code)
        if received.value == 0:
            self._close_pipe(attribute, handle)
            return _WindowsPipeRead(_WindowsPipeReadStatus.END_OF_STREAM)
        return _WindowsPipeRead(
            _WindowsPipeReadStatus.DATA,
            bytes(buffer.raw[: received.value]),
        )

    def _close_pipe(self, attribute: str, expected: int) -> None:
        with self._lock:
            handle = cast(int | None, getattr(self, attribute))
            if handle != expected:
                return
            setattr(self, attribute, None)
        self._close_handle(expected, "process pipe close")

    def read_stdout(self, max_bytes: int) -> _WindowsPipeRead:
        return self._read_pipe("_stdout_read", max_bytes)

    def read_stderr(self, max_bytes: int) -> _WindowsPipeRead:
        return self._read_pipe("_stderr_read", max_bytes)

    def wait(self, timeout_ms: int) -> bool:
        if type(timeout_ms) is not int or not 0 <= timeout_ms <= 0xFFFFFFFF:
            raise ValueError("Windows process wait must be unsigned 32-bit")
        with self._lock:
            process = self._process
        if process is None:
            raise _Win32ExecutionError("WaitForSingleObject", 6)
        selected = int(
            self._kernel32.WaitForSingleObject(
                self._native(process),
                _DWORD(timeout_ms),
            )
        )
        if selected == _WAIT_OBJECT_0:
            return True
        if selected == _WAIT_TIMEOUT:
            return False
        if selected == _WAIT_FAILED:
            raise _Win32ExecutionError("WaitForSingleObject", _last_error_code())
        raise _Win32ExecutionError("WaitForSingleObject", 13)

    def exit_code(self) -> int:
        with self._lock:
            process = self._process
        if process is None:
            raise _Win32ExecutionError("GetExitCodeProcess", 6)
        code = _DWORD()
        if not self._kernel32.GetExitCodeProcess(
            self._native(process),
            ctypes.byref(code),
        ):
            raise _Win32ExecutionError("GetExitCodeProcess", _last_error_code())
        if code.value == _STILL_ACTIVE:
            raise _Win32ExecutionError("GetExitCodeProcess", 13)
        return int(code.value)

    def terminate_tree(self) -> None:
        with self._lock:
            job = self._job
            process = self._process
        if job is None:
            return
        if not self._kernel32.TerminateJobObject(self._native(job), _DWORD(1)):
            with self._lock:
                if self._job == job:
                    self._job = None
            try:
                self._close_handle(job, "process Job Object close")
            except _Win32ExecutionError:
                if process is not None:
                    self._kernel32.TerminateProcess(
                        self._native(process),
                        _DWORD(1),
                    )
                raise

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            stdout_read = self._stdout_read
            stderr_read = self._stderr_read
            process = self._process
            job = self._job
            self._stdout_read = None
            self._stderr_read = None
            self._process = None
            self._job = None
        for handle, operation in (
            (job, "process Job Object close"),
            (stdout_read, "process stdout close"),
            (stderr_read, "process stderr close"),
            (process, "process handle close"),
        ):
            if handle is not None:
                try:
                    self._close_handle(handle, operation)
                except _Win32ExecutionError:
                    continue


class _CtypesWindowsProcessApi:
    def __init__(self) -> None:
        if os.name != "nt":
            raise RuntimeError("native Windows process API requires Windows")
        loader = cast(Callable[..., Any], getattr(ctypes, "WinDLL"))
        self._kernel32: Any = loader("kernel32", use_last_error=True)
        self._declare_functions()

    def _declare_functions(self) -> None:
        kernel32 = self._kernel32
        kernel32.CreatePipe.argtypes = [
            ctypes.POINTER(_HANDLE),
            ctypes.POINTER(_HANDLE),
            ctypes.POINTER(_SECURITY_ATTRIBUTES),
            _DWORD,
        ]
        kernel32.CreatePipe.restype = _BOOL
        kernel32.SetHandleInformation.argtypes = [_HANDLE, _DWORD, _DWORD]
        kernel32.SetHandleInformation.restype = _BOOL
        kernel32.CreateFileW.argtypes = [
            ctypes.c_wchar_p,
            _DWORD,
            _DWORD,
            ctypes.POINTER(_SECURITY_ATTRIBUTES),
            _DWORD,
            _DWORD,
            _HANDLE,
        ]
        kernel32.CreateFileW.restype = _HANDLE
        kernel32.CloseHandle.argtypes = [_HANDLE]
        kernel32.CloseHandle.restype = _BOOL
        kernel32.InitializeProcThreadAttributeList.argtypes = [
            ctypes.c_void_p,
            _DWORD,
            _DWORD,
            ctypes.POINTER(_SIZE_T),
        ]
        kernel32.InitializeProcThreadAttributeList.restype = _BOOL
        kernel32.UpdateProcThreadAttribute.argtypes = [
            ctypes.c_void_p,
            _DWORD,
            _SIZE_T,
            ctypes.c_void_p,
            _SIZE_T,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        kernel32.UpdateProcThreadAttribute.restype = _BOOL
        kernel32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
        kernel32.DeleteProcThreadAttributeList.restype = None
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel32.CreateJobObjectW.restype = _HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            _HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            _DWORD,
        ]
        kernel32.SetInformationJobObject.restype = _BOOL
        kernel32.CreateProcessW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            _BOOL,
            _DWORD,
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_void_p,
            ctypes.POINTER(_PROCESS_INFORMATION),
        ]
        kernel32.CreateProcessW.restype = _BOOL
        kernel32.AssignProcessToJobObject.argtypes = [_HANDLE, _HANDLE]
        kernel32.AssignProcessToJobObject.restype = _BOOL
        kernel32.ResumeThread.argtypes = [_HANDLE]
        kernel32.ResumeThread.restype = _DWORD
        kernel32.TerminateProcess.argtypes = [_HANDLE, _DWORD]
        kernel32.TerminateProcess.restype = _BOOL
        kernel32.TerminateJobObject.argtypes = [_HANDLE, _DWORD]
        kernel32.TerminateJobObject.restype = _BOOL
        kernel32.WaitForSingleObject.argtypes = [_HANDLE, _DWORD]
        kernel32.WaitForSingleObject.restype = _DWORD
        kernel32.GetExitCodeProcess.argtypes = [_HANDLE, ctypes.POINTER(_DWORD)]
        kernel32.GetExitCodeProcess.restype = _BOOL
        kernel32.PeekNamedPipe.argtypes = [
            _HANDLE,
            ctypes.c_void_p,
            _DWORD,
            ctypes.c_void_p,
            ctypes.POINTER(_DWORD),
            ctypes.c_void_p,
        ]
        kernel32.PeekNamedPipe.restype = _BOOL
        kernel32.ReadFile.argtypes = [
            _HANDLE,
            ctypes.c_void_p,
            _DWORD,
            ctypes.POINTER(_DWORD),
            ctypes.c_void_p,
        ]
        kernel32.ReadFile.restype = _BOOL
        kernel32.GetEnvironmentStringsW.argtypes = []
        kernel32.GetEnvironmentStringsW.restype = ctypes.c_void_p
        kernel32.FreeEnvironmentStringsW.argtypes = [ctypes.c_void_p]
        kernel32.FreeEnvironmentStringsW.restype = _BOOL

    @staticmethod
    def _security_attributes() -> _SECURITY_ATTRIBUTES:
        selected = _SECURITY_ATTRIBUTES()
        selected.nLength = ctypes.sizeof(selected)
        selected.bInheritHandle = _BOOL(True)
        return selected

    def _close_quietly(self, handle: int | None) -> None:
        if handle is not None:
            self._kernel32.CloseHandle(ctypes.c_void_p(handle))

    def _make_pipe(self, operation: str) -> tuple[int, int]:
        read = _HANDLE()
        write = _HANDLE()
        security = self._security_attributes()
        if not self._kernel32.CreatePipe(
            ctypes.byref(read),
            ctypes.byref(write),
            ctypes.byref(security),
            _DWORD(0),
        ):
            raise _Win32ExecutionError(operation, _last_error_code())
        read_value = _handle_value(read, operation)
        write_value = _handle_value(write, operation)
        if not self._kernel32.SetHandleInformation(
            ctypes.c_void_p(read_value),
            _DWORD(_HANDLE_FLAG_INHERIT),
            _DWORD(0),
        ):
            code = _last_error_code()
            self._close_quietly(write_value)
            self._close_quietly(read_value)
            raise _Win32ExecutionError("SetHandleInformation", code)
        return read_value, write_value

    def _open_null(self, access: int) -> int:
        security = self._security_attributes()
        return _handle_value(
            self._kernel32.CreateFileW(
                "NUL",
                _DWORD(access),
                _DWORD(_FILE_SHARE_READ | _FILE_SHARE_WRITE),
                ctypes.byref(security),
                _DWORD(_OPEN_EXISTING),
                _DWORD(0),
                None,
            ),
            "CreateFileW(NUL)",
        )

    def _environment(self) -> dict[str, str]:
        address = self._kernel32.GetEnvironmentStringsW()
        if not address:
            raise _Win32ExecutionError("GetEnvironmentStringsW", _last_error_code())
        selected: dict[str, str] = {}
        try:
            pointer = ctypes.cast(address, ctypes.POINTER(ctypes.c_wchar))
            offset = 0
            while pointer[offset] != "\x00":
                characters: list[str] = []
                while pointer[offset] != "\x00":
                    characters.append(pointer[offset])
                    offset += 1
                offset += 1
                entry = "".join(characters)
                separator = entry.find("=", 1 if entry.startswith("=") else 0)
                if separator >= 0:
                    selected[entry[:separator]] = entry[separator + 1 :]
        finally:
            self._kernel32.FreeEnvironmentStringsW(address)
        return selected

    def start(self, spec: ExecSpec) -> _WindowsOwnedProcess:
        inherited = {} if spec.env_clear else self._environment()
        command_line_text = _windows_command_line(spec, inherited)
        command_line = ctypes.create_unicode_buffer(command_line_text)
        environment_text = _windows_environment_block(spec, inherited)
        environment = (ctypes.c_wchar * len(environment_text))(*environment_text)

        stdout_read: int | None = None
        stdout_write: int | None = None
        stderr_read: int | None = None
        stderr_write: int | None = None
        null_input: int | None = None
        null_error: int | None = None
        job: int | None = None
        process: int | None = None
        thread: int | None = None
        attributes: _ProcThreadAttributes | None = None
        try:
            stdout_read, stdout_write = self._make_pipe("stdout pipe creation")
            capture_stderr = spec.stderr_mode in {
                StderrDisposition.CAPTURE,
                StderrDisposition.LOG,
            }
            if capture_stderr:
                stderr_read, stderr_write = self._make_pipe("stderr pipe creation")
            null_input = self._open_null(_GENERIC_READ)
            stderr_target: int | None
            if spec.stderr_mode is StderrDisposition.MERGE:
                stderr_target = stdout_write
            elif spec.stderr_mode is StderrDisposition.IGNORE:
                null_error = self._open_null(_GENERIC_WRITE)
                stderr_target = null_error
            else:
                stderr_target = stderr_write
            if stderr_target is None:
                raise _Win32ExecutionError("stderr handle selection", 6)

            inherited_handles = tuple(
                dict.fromkeys((null_input, stdout_write, stderr_target))
            )
            attributes = _ProcThreadAttributes(
                self._kernel32,
                inherited_handles,
            )
            job = _handle_value(
                self._kernel32.CreateJobObjectW(None, None),
                "CreateJobObjectW",
            )
            limits = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            limits.BasicLimitInformation.LimitFlags = (
                _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            )
            if not self._kernel32.SetInformationJobObject(
                ctypes.c_void_p(job),
                _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                ctypes.byref(limits),
                _DWORD(ctypes.sizeof(limits)),
            ):
                raise _Win32ExecutionError(
                    "SetInformationJobObject",
                    _last_error_code(),
                )

            startup = _STARTUPINFOEXW()
            startup.StartupInfo.cb = ctypes.sizeof(startup)
            startup.StartupInfo.dwFlags = _STARTF_USESTDHANDLES
            startup.StartupInfo.hStdInput = ctypes.c_void_p(null_input)
            startup.StartupInfo.hStdOutput = ctypes.c_void_p(stdout_write)
            startup.StartupInfo.hStdError = ctypes.c_void_p(stderr_target)
            startup.lpAttributeList = attributes.pointer
            process_info = _PROCESS_INFORMATION()
            flags = (
                _CREATE_SUSPENDED
                | _CREATE_UNICODE_ENVIRONMENT
                | _CREATE_NO_WINDOW
                | _EXTENDED_STARTUPINFO_PRESENT
            )
            if not self._kernel32.CreateProcessW(
                None,
                command_line,
                None,
                None,
                _BOOL(True),
                _DWORD(flags),
                ctypes.cast(environment, ctypes.c_void_p),
                spec.cwd or None,
                ctypes.byref(startup),
                ctypes.byref(process_info),
            ):
                raise _Win32ExecutionError("CreateProcessW", _last_error_code())
            process = _handle_value(process_info.hProcess, "CreateProcessW")
            thread = _handle_value(process_info.hThread, "CreateProcessW")
            if not self._kernel32.AssignProcessToJobObject(
                ctypes.c_void_p(job),
                ctypes.c_void_p(process),
            ):
                code = _last_error_code()
                self._kernel32.TerminateProcess(ctypes.c_void_p(process), _DWORD(1))
                self._kernel32.WaitForSingleObject(
                    ctypes.c_void_p(process),
                    _DWORD(_INFINITE),
                )
                raise _Win32ExecutionError("AssignProcessToJobObject", code)
            if int(self._kernel32.ResumeThread(ctypes.c_void_p(thread))) == 0xFFFFFFFF:
                code = _last_error_code()
                self._kernel32.TerminateJobObject(ctypes.c_void_p(job), _DWORD(1))
                self._kernel32.WaitForSingleObject(
                    ctypes.c_void_p(process),
                    _DWORD(_INFINITE),
                )
                raise _Win32ExecutionError("ResumeThread", code)

            self._close_quietly(thread)
            thread = None
            self._close_quietly(stdout_write)
            stdout_write = None
            self._close_quietly(stderr_write)
            stderr_write = None
            self._close_quietly(null_error)
            null_error = None
            self._close_quietly(null_input)
            null_input = None
            selected = _CtypesWindowsOwnedProcess(
                self._kernel32,
                stdout_read=stdout_read,
                stderr_read=stderr_read,
                process=process,
                job=job,
            )
            stdout_read = None
            stderr_read = None
            process = None
            job = None
            return selected
        finally:
            if attributes is not None:
                attributes.close()
            self._close_quietly(thread)
            if process is not None:
                self._kernel32.TerminateProcess(
                    ctypes.c_void_p(process),
                    _DWORD(1),
                )
                self._kernel32.WaitForSingleObject(
                    ctypes.c_void_p(process),
                    _DWORD(_INFINITE),
                )
            self._close_quietly(stdout_write)
            self._close_quietly(stderr_write)
            self._close_quietly(null_error)
            self._close_quietly(null_input)
            self._close_quietly(stdout_read)
            self._close_quietly(stderr_read)
            self._close_quietly(process)
            self._close_quietly(job)


def make_windows_process_api() -> _WindowsProcessApi:
    return _CtypesWindowsProcessApi()


__all__ = ["make_windows_process_api", "run_windows_process"]
