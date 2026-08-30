"""Native Windows isolated-View process boundary (AVUI-RUN-017)."""

from __future__ import annotations

from collections.abc import Callable
import ctypes
import os
import threading
from typing import Any, ClassVar, cast

from .ipc import (
    DEFAULT_MAX_FRAME,
    IpcDecodeBatch,
    IpcFrame,
    IpcFrameDecoder,
    encode_ipc_frame,
)
from .worker_process import (
    ViewWorkerProcessError,
    WindowsViewWorkerLauncher,
    WindowsViewWorkerOwnedProcess,
    WindowsWorkerRead,
    WindowsWorkerReadStatus,
)
from .worker_supervisor import ViewWorkerConfig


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
_FILE_TYPE_PIPE = 3
_MAX_COMMAND_LINE_UNITS = 32766
_READ_BYTES = 64 * 1024

WORKER_IPC_READ_HANDLE_ENV = "AVUI_WORKER_IPC_READ_HANDLE"
WORKER_IPC_WRITE_HANDLE_ENV = "AVUI_WORKER_IPC_WRITE_HANDLE"
WORKER_PARENT_PID_ENV = "AVUI_WORKER_PARENT_PID"
WORKER_VIEW_ID_ENV = "AVUI_WORKER_VIEW_ID"
WORKER_PEER_ID_ENV = "AVUI_WORKER_PEER_ID"
_RESERVED_ENV = frozenset(
    {
        WORKER_IPC_READ_HANDLE_ENV,
        WORKER_IPC_WRITE_HANDLE_ENV,
        WORKER_PARENT_PID_ENV,
        WORKER_VIEW_ID_ENV,
        WORKER_PEER_ID_ENV,
    }
)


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


def _last_error() -> int:
    getter = cast(Callable[[], int], getattr(ctypes, "get_last_error"))
    return int(getter())


def _fail(operation: str, code: int | None = None) -> ViewWorkerProcessError:
    selected = _last_error() if code is None else code
    return ViewWorkerProcessError(
        f"{operation} failed (Win32 error {selected})"
    )


def _handle_value(value: Any, operation: str) -> int:
    selected = ctypes.cast(value, ctypes.c_void_p).value
    if selected is None or selected == _INVALID_HANDLE_VALUE:
        raise _fail(operation)
    return int(selected)


def _quote_argument(argument: str) -> str:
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


def _command_line(argv: tuple[str, ...]) -> str:
    selected = " ".join(_quote_argument(argument) for argument in argv)
    if len(selected.encode("utf-16-le")) // 2 + 1 > _MAX_COMMAND_LINE_UNITS:
        raise ViewWorkerProcessError("worker command line exceeds Windows bound")
    return selected


def _effective_environment(
    inherited: dict[str, str], updates: dict[str, str]
) -> dict[str, tuple[str, str]]:
    selected: dict[str, tuple[str, str]] = {}
    for key, value in inherited.items():
        selected[key.casefold()] = (key, value)
    for key, value in updates.items():
        selected[key.casefold()] = (key, value)
    return selected


def _environment_block(values: dict[str, tuple[str, str]]) -> str:
    ordered = sorted(values.values(), key=lambda item: item[0].casefold())
    if not ordered:
        return "\x00\x00"
    return "".join(f"{key}={value}\x00" for key, value in ordered) + "\x00"


class _ProcThreadAttributes:
    def __init__(self, kernel32: Any, handles: tuple[int, ...]) -> None:
        self._kernel32 = kernel32
        self._storage: ctypes.Array[ctypes.c_char] | None = None
        self._list: ctypes.c_void_p | None = None
        self._handles: Any = None
        size = _SIZE_T()
        kernel32.InitializeProcThreadAttributeList(
            None, _DWORD(1), _DWORD(0), ctypes.byref(size)
        )
        if size.value == 0:
            raise _fail("InitializeProcThreadAttributeList")
        self._storage = ctypes.create_string_buffer(size.value)
        self._list = ctypes.cast(self._storage, ctypes.c_void_p)
        if not kernel32.InitializeProcThreadAttributeList(
            self._list, _DWORD(1), _DWORD(0), ctypes.byref(size)
        ):
            raise _fail("InitializeProcThreadAttributeList")
        handle_array = _HANDLE * len(handles)
        self._handles = handle_array(*(ctypes.c_void_p(value) for value in handles))
        if not kernel32.UpdateProcThreadAttribute(
            self._list,
            _DWORD(0),
            _SIZE_T(_PROC_THREAD_ATTRIBUTE_HANDLE_LIST),
            ctypes.cast(self._handles, ctypes.c_void_p),
            _SIZE_T(ctypes.sizeof(self._handles)),
            None,
            None,
        ):
            code = _last_error()
            self.close()
            raise _fail("UpdateProcThreadAttribute", code)

    @property
    def pointer(self) -> ctypes.c_void_p:
        if self._list is None:
            raise _fail("process attribute list", 87)
        return self._list

    def close(self) -> None:
        if self._list is not None:
            self._kernel32.DeleteProcThreadAttributeList(self._list)
            self._list = None
            self._handles = None
            self._storage = None


class _CtypesWindowsWorkerProcess(WindowsViewWorkerOwnedProcess):
    def __init__(
        self,
        kernel32: Any,
        *,
        process_id: int,
        read_handle: int,
        write_handle: int,
        process_handle: int,
        job_handle: int,
    ) -> None:
        self._kernel32 = kernel32
        self._pid = process_id
        self._read_handle: int | None = read_handle
        self._write_handle: int | None = write_handle
        self._process_handle: int | None = process_handle
        self._job_handle: int | None = job_handle
        self._lock = threading.RLock()
        self._closed = False

    @property
    def pid(self) -> int:
        return self._pid

    @staticmethod
    def _native(handle: int) -> ctypes.c_void_p:
        return ctypes.c_void_p(handle)

    def _close_native(self, handle: int) -> None:
        self._kernel32.CloseHandle(self._native(handle))

    def read(self, max_bytes: int) -> WindowsWorkerRead:
        if type(max_bytes) is not int or not 0 < max_bytes <= 0xFFFFFFFF:
            raise ValueError("Windows worker read bound must be uint32")
        with self._lock:
            handle = self._read_handle
        if handle is None:
            return WindowsWorkerRead(WindowsWorkerReadStatus.END_OF_STREAM)
        available = _DWORD()
        if not self._kernel32.PeekNamedPipe(
            self._native(handle), None, _DWORD(0), None, ctypes.byref(available), None
        ):
            code = _last_error()
            if code in {_ERROR_BROKEN_PIPE, _ERROR_HANDLE_EOF}:
                with self._lock:
                    if self._read_handle == handle:
                        self._read_handle = None
                self._close_native(handle)
                return WindowsWorkerRead(WindowsWorkerReadStatus.END_OF_STREAM)
            raise _fail("PeekNamedPipe", code)
        if available.value == 0:
            return WindowsWorkerRead(WindowsWorkerReadStatus.WOULD_BLOCK)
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
            code = _last_error()
            if code in {_ERROR_BROKEN_PIPE, _ERROR_HANDLE_EOF}:
                with self._lock:
                    if self._read_handle == handle:
                        self._read_handle = None
                self._close_native(handle)
                return WindowsWorkerRead(WindowsWorkerReadStatus.END_OF_STREAM)
            raise _fail("ReadFile", code)
        if received.value == 0:
            return WindowsWorkerRead(WindowsWorkerReadStatus.END_OF_STREAM)
        return WindowsWorkerRead(
            WindowsWorkerReadStatus.DATA,
            bytes(buffer.raw[: received.value]),
        )

    def write(self, data: bytes) -> None:
        if not isinstance(data, bytes):
            raise TypeError("Windows worker write requires bytes")
        with self._lock:
            handle = self._write_handle
        if handle is None:
            raise _fail("WriteFile", 6)
        offset = 0
        while offset < len(data):
            amount = min(len(data) - offset, 0xFFFFFFFF)
            written = _DWORD()
            chunk = data[offset : offset + amount]
            buffer = ctypes.create_string_buffer(chunk, len(chunk))
            if not self._kernel32.WriteFile(
                self._native(handle),
                buffer,
                _DWORD(amount),
                ctypes.byref(written),
                None,
            ) or written.value == 0:
                raise _fail("WriteFile")
            offset += int(written.value)

    def wait(self, timeout_ms: int) -> bool:
        if type(timeout_ms) is not int or not 0 <= timeout_ms <= 0xFFFFFFFF:
            raise ValueError("Windows worker wait bound must be uint32")
        with self._lock:
            process = self._process_handle
        if process is None:
            raise _fail("WaitForSingleObject", 6)
        selected = int(
            self._kernel32.WaitForSingleObject(
                self._native(process), _DWORD(timeout_ms)
            )
        )
        if selected == _WAIT_OBJECT_0:
            return True
        if selected == _WAIT_TIMEOUT:
            return False
        if selected == _WAIT_FAILED:
            raise _fail("WaitForSingleObject")
        raise _fail("WaitForSingleObject", 13)

    def exit_code(self) -> int:
        with self._lock:
            process = self._process_handle
        if process is None:
            raise _fail("GetExitCodeProcess", 6)
        selected = _DWORD()
        if not self._kernel32.GetExitCodeProcess(
            self._native(process), ctypes.byref(selected)
        ):
            raise _fail("GetExitCodeProcess")
        if selected.value == _STILL_ACTIVE:
            raise _fail("GetExitCodeProcess", 13)
        return int(selected.value)

    def terminate_process(self) -> None:
        with self._lock:
            process = self._process_handle
        if process is not None:
            if not self._kernel32.TerminateProcess(
                self._native(process), _DWORD(1)
            ):
                raise _fail("TerminateProcess")

    def terminate_job(self) -> None:
        with self._lock:
            job = self._job_handle
        if job is not None:
            if not self._kernel32.TerminateJobObject(
                self._native(job), _DWORD(1)
            ):
                raise _fail("TerminateJobObject")

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            handles = (
                self._job_handle,
                self._read_handle,
                self._write_handle,
                self._process_handle,
            )
            self._job_handle = None
            self._read_handle = None
            self._write_handle = None
            self._process_handle = None
        for handle in handles:
            if handle is not None:
                self._close_native(handle)


class _CtypesWindowsWorkerApi:
    def __init__(self) -> None:
        if os.name != "nt":
            raise RuntimeError("native Windows worker API requires Windows")
        loader = cast(Callable[..., Any], getattr(ctypes, "WinDLL"))
        self._kernel32: Any = loader("kernel32", use_last_error=True)
        self._declare()

    def _declare(self) -> None:
        kernel32 = self._kernel32
        kernel32.CreatePipe.argtypes = [
            ctypes.POINTER(_HANDLE), ctypes.POINTER(_HANDLE),
            ctypes.POINTER(_SECURITY_ATTRIBUTES), _DWORD,
        ]
        kernel32.CreatePipe.restype = _BOOL
        kernel32.SetHandleInformation.argtypes = [_HANDLE, _DWORD, _DWORD]
        kernel32.SetHandleInformation.restype = _BOOL
        kernel32.CreateFileW.argtypes = [
            ctypes.c_wchar_p, _DWORD, _DWORD,
            ctypes.POINTER(_SECURITY_ATTRIBUTES), _DWORD, _DWORD, _HANDLE,
        ]
        kernel32.CreateFileW.restype = _HANDLE
        kernel32.CloseHandle.argtypes = [_HANDLE]
        kernel32.CloseHandle.restype = _BOOL
        kernel32.InitializeProcThreadAttributeList.argtypes = [
            ctypes.c_void_p, _DWORD, _DWORD, ctypes.POINTER(_SIZE_T),
        ]
        kernel32.InitializeProcThreadAttributeList.restype = _BOOL
        kernel32.UpdateProcThreadAttribute.argtypes = [
            ctypes.c_void_p, _DWORD, _SIZE_T, ctypes.c_void_p, _SIZE_T,
            ctypes.c_void_p, ctypes.c_void_p,
        ]
        kernel32.UpdateProcThreadAttribute.restype = _BOOL
        kernel32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
        kernel32.DeleteProcThreadAttributeList.restype = None
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel32.CreateJobObjectW.restype = _HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            _HANDLE, ctypes.c_int, ctypes.c_void_p, _DWORD,
        ]
        kernel32.SetInformationJobObject.restype = _BOOL
        kernel32.CreateProcessW.argtypes = [
            ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_void_p,
            _BOOL, _DWORD, ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_void_p,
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
            _HANDLE, ctypes.c_void_p, _DWORD, ctypes.c_void_p,
            ctypes.POINTER(_DWORD), ctypes.c_void_p,
        ]
        kernel32.PeekNamedPipe.restype = _BOOL
        kernel32.ReadFile.argtypes = [
            _HANDLE, ctypes.c_void_p, _DWORD, ctypes.POINTER(_DWORD), ctypes.c_void_p,
        ]
        kernel32.ReadFile.restype = _BOOL
        kernel32.WriteFile.argtypes = [
            _HANDLE, ctypes.c_void_p, _DWORD, ctypes.POINTER(_DWORD), ctypes.c_void_p,
        ]
        kernel32.WriteFile.restype = _BOOL
        kernel32.GetFileType.argtypes = [_HANDLE]
        kernel32.GetFileType.restype = _DWORD
        kernel32.GetEnvironmentStringsW.argtypes = []
        kernel32.GetEnvironmentStringsW.restype = ctypes.c_void_p
        kernel32.FreeEnvironmentStringsW.argtypes = [ctypes.c_void_p]
        kernel32.FreeEnvironmentStringsW.restype = _BOOL

    @staticmethod
    def _security() -> _SECURITY_ATTRIBUTES:
        selected = _SECURITY_ATTRIBUTES()
        selected.nLength = ctypes.sizeof(selected)
        selected.bInheritHandle = _BOOL(True)
        return selected

    def _close(self, handle: int | None) -> None:
        if handle is not None:
            self._kernel32.CloseHandle(ctypes.c_void_p(handle))

    def _pipe(self, parent_reads: bool) -> tuple[int, int]:
        read = _HANDLE()
        write = _HANDLE()
        security = self._security()
        if not self._kernel32.CreatePipe(
            ctypes.byref(read), ctypes.byref(write), ctypes.byref(security), _DWORD(0)
        ):
            raise _fail("CreatePipe")
        read_value = _handle_value(read, "CreatePipe")
        write_value = _handle_value(write, "CreatePipe")
        parent = read_value if parent_reads else write_value
        if not self._kernel32.SetHandleInformation(
            ctypes.c_void_p(parent), _DWORD(_HANDLE_FLAG_INHERIT), _DWORD(0)
        ):
            code = _last_error()
            self._close(read_value)
            self._close(write_value)
            raise _fail("SetHandleInformation", code)
        return read_value, write_value

    def _null(self, access: int) -> int:
        security = self._security()
        return _handle_value(
            self._kernel32.CreateFileW(
                "NUL", _DWORD(access),
                _DWORD(_FILE_SHARE_READ | _FILE_SHARE_WRITE),
                ctypes.byref(security), _DWORD(_OPEN_EXISTING), _DWORD(0), None,
            ),
            "CreateFileW(NUL)",
        )

    def _environment(self) -> dict[str, str]:
        address = self._kernel32.GetEnvironmentStringsW()
        if not address:
            raise _fail("GetEnvironmentStringsW")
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

    def start(self, config: ViewWorkerConfig) -> WindowsViewWorkerOwnedProcess:
        reserved = {key.casefold() for key in _RESERVED_ENV}
        if any(key.casefold() in reserved for key in config.env):
            raise ViewWorkerProcessError(
                "worker environment overrides a reserved AVUI process field"
            )
        child_read: int | None = None
        parent_write: int | None = None
        parent_read: int | None = None
        child_write: int | None = None
        null_input: int | None = None
        null_output: int | None = None
        process: int | None = None
        thread: int | None = None
        job: int | None = None
        attributes: _ProcThreadAttributes | None = None
        try:
            child_read, parent_write = self._pipe(parent_reads=False)
            parent_read, child_write = self._pipe(parent_reads=True)
            null_input = self._null(_GENERIC_READ)
            null_output = self._null(_GENERIC_WRITE)
            inherited_handles = tuple(
                dict.fromkeys((child_read, child_write, null_input, null_output))
            )
            attributes = _ProcThreadAttributes(self._kernel32, inherited_handles)
            environment = _effective_environment(
                self._environment(),
                {
                    **dict(config.env),
                    WORKER_IPC_READ_HANDLE_ENV: str(child_read),
                    WORKER_IPC_WRITE_HANDLE_ENV: str(child_write),
                    WORKER_PARENT_PID_ENV: str(os.getpid()),
                    WORKER_VIEW_ID_ENV: config.view_id,
                    WORKER_PEER_ID_ENV: config.peer_id,
                },
            )
            environment_text = _environment_block(environment)
            environment_block = (ctypes.c_wchar * len(environment_text))(
                *environment_text
            )
            command_text = _command_line(config.argv)
            command_line = ctypes.create_unicode_buffer(command_text)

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
                raise _fail("SetInformationJobObject")

            startup = _STARTUPINFOEXW()
            startup.StartupInfo.cb = ctypes.sizeof(startup)
            startup.StartupInfo.dwFlags = _STARTF_USESTDHANDLES
            startup.StartupInfo.hStdInput = ctypes.c_void_p(null_input)
            startup.StartupInfo.hStdOutput = ctypes.c_void_p(null_output)
            startup.StartupInfo.hStdError = ctypes.c_void_p(null_output)
            startup.lpAttributeList = attributes.pointer
            information = _PROCESS_INFORMATION()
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
                ctypes.cast(environment_block, ctypes.c_void_p),
                config.cwd or None,
                ctypes.byref(startup),
                ctypes.byref(information),
            ):
                raise _fail("CreateProcessW")
            process = _handle_value(information.hProcess, "CreateProcessW")
            thread = _handle_value(information.hThread, "CreateProcessW")
            process_id = int(information.dwProcessId)
            if not self._kernel32.AssignProcessToJobObject(
                ctypes.c_void_p(job), ctypes.c_void_p(process)
            ):
                code = _last_error()
                self._kernel32.TerminateProcess(ctypes.c_void_p(process), _DWORD(1))
                self._kernel32.WaitForSingleObject(
                    ctypes.c_void_p(process), _DWORD(_INFINITE)
                )
                raise _fail("AssignProcessToJobObject", code)
            if int(self._kernel32.ResumeThread(ctypes.c_void_p(thread))) == 0xFFFFFFFF:
                code = _last_error()
                self._kernel32.TerminateJobObject(ctypes.c_void_p(job), _DWORD(1))
                self._kernel32.WaitForSingleObject(
                    ctypes.c_void_p(process), _DWORD(_INFINITE)
                )
                raise _fail("ResumeThread", code)

            self._close(thread)
            thread = None
            self._close(child_read)
            child_read = None
            self._close(child_write)
            child_write = None
            self._close(null_input)
            null_input = None
            self._close(null_output)
            null_output = None
            selected = _CtypesWindowsWorkerProcess(
                self._kernel32,
                process_id=process_id,
                read_handle=parent_read,
                write_handle=parent_write,
                process_handle=process,
                job_handle=job,
            )
            parent_read = None
            parent_write = None
            process = None
            job = None
            return selected
        finally:
            if attributes is not None:
                attributes.close()
            if process is not None:
                self._kernel32.TerminateProcess(
                    ctypes.c_void_p(process), _DWORD(1)
                )
                self._kernel32.WaitForSingleObject(
                    ctypes.c_void_p(process), _DWORD(_INFINITE)
                )
            for handle in (
                thread,
                child_read,
                parent_write,
                parent_read,
                child_write,
                null_input,
                null_output,
                process,
                job,
            ):
                self._close(handle)


class WindowsViewWorkerChildConnection:
    """Worker-side blocking connection over inherited Win32 pipe handles."""

    def __init__(
        self,
        kernel32: Any,
        read_handle: int,
        write_handle: int,
        parent_pid: int,
        view_id: str,
        peer_id: str,
        max_frame: int,
    ) -> None:
        self._kernel32 = kernel32
        self._read_handle = read_handle
        self._write_handle = write_handle
        self._parent_pid = parent_pid
        self._view_id = view_id
        self._peer_id = peer_id
        self._max_frame = max_frame
        self._decoder = IpcFrameDecoder(max_frame)
        self._closed = False
        self._lock = threading.Lock()

    @classmethod
    def from_environment(
        cls, *, max_frame: int = DEFAULT_MAX_FRAME
    ) -> WindowsViewWorkerChildConnection:
        if os.name != "nt":
            raise ViewWorkerProcessError(
                "Windows worker child connection requires Windows"
            )
        try:
            read_handle = int(os.environ[WORKER_IPC_READ_HANDLE_ENV])
            write_handle = int(os.environ[WORKER_IPC_WRITE_HANDLE_ENV])
            parent_pid = int(os.environ[WORKER_PARENT_PID_ENV])
            view_id = os.environ[WORKER_VIEW_ID_ENV]
            peer_id = os.environ[WORKER_PEER_ID_ENV]
        except (KeyError, TypeError, ValueError) as error:
            raise ViewWorkerProcessError(
                "missing or invalid Windows worker environment"
            ) from error
        loader = cast(Callable[..., Any], getattr(ctypes, "WinDLL"))
        kernel32: Any = loader("kernel32", use_last_error=True)
        kernel32.GetFileType.argtypes = [_HANDLE]
        kernel32.GetFileType.restype = _DWORD
        kernel32.ReadFile.argtypes = [
            _HANDLE, ctypes.c_void_p, _DWORD, ctypes.POINTER(_DWORD), ctypes.c_void_p,
        ]
        kernel32.ReadFile.restype = _BOOL
        kernel32.WriteFile.argtypes = [
            _HANDLE, ctypes.c_void_p, _DWORD, ctypes.POINTER(_DWORD), ctypes.c_void_p,
        ]
        kernel32.WriteFile.restype = _BOOL
        kernel32.CloseHandle.argtypes = [_HANDLE]
        kernel32.CloseHandle.restype = _BOOL
        if (
            read_handle <= 0
            or write_handle <= 0
            or parent_pid <= 0
            or not view_id
            or not peer_id
            or int(kernel32.GetFileType(ctypes.c_void_p(read_handle)))
            != _FILE_TYPE_PIPE
            or int(kernel32.GetFileType(ctypes.c_void_p(write_handle)))
            != _FILE_TYPE_PIPE
        ):
            raise ViewWorkerProcessError("invalid Windows worker pipe handles")
        return cls(
            kernel32,
            read_handle,
            write_handle,
            parent_pid,
            view_id,
            peer_id,
            max_frame,
        )

    @property
    def parent_pid(self) -> int:
        return self._parent_pid

    @property
    def view_id(self) -> str:
        return self._view_id

    @property
    def peer_id(self) -> str:
        return self._peer_id

    def send(self, frame: IpcFrame) -> None:
        encoded = encode_ipc_frame(frame, max_frame=self._max_frame)
        with self._lock:
            if self._closed:
                raise ViewWorkerProcessError("Windows worker channel is closed")
            offset = 0
            while offset < len(encoded):
                chunk = encoded[offset:]
                buffer = ctypes.create_string_buffer(chunk, len(chunk))
                written = _DWORD()
                if not self._kernel32.WriteFile(
                    ctypes.c_void_p(self._write_handle),
                    buffer,
                    _DWORD(len(chunk)),
                    ctypes.byref(written),
                    None,
                ) or written.value == 0:
                    raise _fail("WriteFile")
                offset += int(written.value)

    def receive(self) -> IpcDecodeBatch | None:
        while not self._closed:
            buffer = ctypes.create_string_buffer(_READ_BYTES)
            received = _DWORD()
            if not self._kernel32.ReadFile(
                ctypes.c_void_p(self._read_handle),
                buffer,
                _DWORD(_READ_BYTES),
                ctypes.byref(received),
                None,
            ):
                code = _last_error()
                if code in {_ERROR_BROKEN_PIPE, _ERROR_HANDLE_EOF}:
                    self.close()
                    return None
                raise _fail("ReadFile", code)
            if received.value == 0:
                self.close()
                return None
            batch = self._decoder.feed(bytes(buffer.raw[: received.value]))
            if batch.frames or batch.errors:
                return batch
        return None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._kernel32.CloseHandle(ctypes.c_void_p(self._read_handle))
        self._kernel32.CloseHandle(ctypes.c_void_p(self._write_handle))

    def __enter__(self) -> WindowsViewWorkerChildConnection:
        return self

    def __exit__(self, *_details: object) -> None:
        self.close()


def make_windows_worker_launcher() -> WindowsViewWorkerLauncher:
    api = _CtypesWindowsWorkerApi()
    return api.start


__all__ = [
    "WindowsViewWorkerChildConnection",
    "make_windows_worker_launcher",
]
