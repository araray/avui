"""ctypes realization of the backend-private hosted ConPTY API."""

from __future__ import annotations

from collections.abc import Callable
import ctypes
import os
import threading
from typing import Any, ClassVar, cast

from avui.core import Size

from .windows_conpty import (
    HostedTerminalSpec,
    _ConptyApiError,
    _ConptyNativeApi,
    _ConptyNativeProcess,
    _windows_command_line,
    _windows_environment_block,
)


_DWORD = ctypes.c_uint32
_WORD = ctypes.c_uint16
_BOOL = ctypes.c_int32
_HANDLE = ctypes.c_void_p
_SIZE_T = ctypes.c_size_t
_ULONG_PTR = ctypes.c_size_t
_HRESULT = ctypes.c_int32

_CREATE_SUSPENDED = 0x00000004
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
_WAIT_OBJECT_0 = 0
_INFINITE = 0xFFFFFFFF
_STILL_ACTIVE = 259
_ERROR_BROKEN_PIPE = 109
_ERROR_HANDLE_EOF = 38
_ERROR_NOT_SUPPORTED = 50
_E_NOTIMPL = 0x80004001
_HRESULT_NOT_SUPPORTED = 0x80070032
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class _COORD(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [
        ("X", ctypes.c_int16),
        ("Y", ctypes.c_int16),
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


def _last_error_code() -> int:
    getter = cast(Callable[[], int], getattr(ctypes, "get_last_error"))
    return int(getter())


def _unsigned_hresult(value: int) -> int:
    return ctypes.c_uint32(value).value


def _failed_hresult(value: int) -> bool:
    return bool(_unsigned_hresult(value) & 0x80000000)


def _handle_value(value: Any, context: str) -> int:
    selected = ctypes.cast(value, ctypes.c_void_p).value
    if selected is None or selected == _INVALID_HANDLE_VALUE:
        raise _ConptyApiError(context, _last_error_code())
    return int(selected)


class _ProcThreadAttributes:
    def __init__(self, kernel32: Any, pseudo_console: int) -> None:
        self._kernel32 = kernel32
        self._storage: ctypes.Array[ctypes.c_char] | None = None
        self._list: ctypes.c_void_p | None = None
        required = _SIZE_T()
        kernel32.InitializeProcThreadAttributeList(
            None,
            _DWORD(1),
            _DWORD(0),
            ctypes.byref(required),
        )
        if required.value == 0:
            raise _ConptyApiError(
                "ConPTY attribute-list size",
                _last_error_code(),
            )
        try:
            storage = ctypes.create_string_buffer(required.value)
        except (MemoryError, OverflowError) as error:
            raise _ConptyApiError("ConPTY attribute-list allocation", 8) from error
        selected = ctypes.cast(storage, ctypes.c_void_p)
        if not kernel32.InitializeProcThreadAttributeList(
            selected,
            _DWORD(1),
            _DWORD(0),
            ctypes.byref(required),
        ):
            raise _ConptyApiError(
                "ConPTY attribute-list initialization",
                _last_error_code(),
            )
        self._storage = storage
        self._list = selected
        if not kernel32.UpdateProcThreadAttribute(
            selected,
            _DWORD(0),
            _SIZE_T(_PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE),
            ctypes.c_void_p(pseudo_console),
            _SIZE_T(ctypes.sizeof(_HANDLE)),
            None,
            None,
        ):
            self.close()
            raise _ConptyApiError(
                "ConPTY process attribute",
                _last_error_code(),
            )

    @property
    def pointer(self) -> ctypes.c_void_p:
        if self._list is None:
            raise _ConptyApiError("ConPTY process attribute", 87)
        return self._list

    def close(self) -> None:
        if self._list is not None:
            self._kernel32.DeleteProcThreadAttributeList(self._list)
            self._list = None
            self._storage = None


class _CtypesConptyProcess:
    def __init__(
        self,
        kernel32: Any,
        resize_pseudo_console: Any,
        close_pseudo_console: Any,
        *,
        pseudo_console: int,
        input_write: int,
        output_read: int,
        process: int,
        job: int,
    ) -> None:
        self._kernel32 = kernel32
        self._resize_pseudo_console = resize_pseudo_console
        self._close_pseudo_console = close_pseudo_console
        self._lock = threading.Lock()
        self._pseudo_console: int | None = pseudo_console
        self._input_write: int | None = input_write
        self._output_read: int | None = output_read
        self._process: int | None = process
        self._job: int | None = job
        self._closed = False

    @staticmethod
    def _native(handle: int) -> ctypes.c_void_p:
        return ctypes.c_void_p(handle)

    def _close_handle(self, handle: int, context: str) -> None:
        if not self._kernel32.CloseHandle(self._native(handle)):
            raise _ConptyApiError(context, _last_error_code())

    def write_input(self, data: bytes) -> int:
        if not isinstance(data, bytes) or not data:
            raise ValueError("native ConPTY writes require non-empty bytes")
        with self._lock:
            handle = self._input_write
        if handle is None:
            raise _ConptyApiError("ConPTY input write", 6)
        buffer = ctypes.create_string_buffer(data, len(data))
        written = _DWORD()
        if not self._kernel32.WriteFile(
            self._native(handle),
            buffer,
            _DWORD(len(data)),
            ctypes.byref(written),
            None,
        ):
            raise _ConptyApiError("ConPTY input write", _last_error_code())
        return int(written.value)

    def close_input(self) -> None:
        with self._lock:
            handle = self._input_write
            self._input_write = None
        if handle is not None:
            self._close_handle(handle, "ConPTY input close")

    def read_output(self, max_bytes: int) -> bytes:
        if type(max_bytes) is not int or not 0 < max_bytes <= 0xFFFFFFFF:
            raise ValueError("native ConPTY read bound must be unsigned 32-bit")
        with self._lock:
            handle = self._output_read
        if handle is None:
            return b""
        buffer = ctypes.create_string_buffer(max_bytes)
        received = _DWORD()
        if not self._kernel32.ReadFile(
            self._native(handle),
            buffer,
            _DWORD(max_bytes),
            ctypes.byref(received),
            None,
        ):
            code = _last_error_code()
            if code in (_ERROR_BROKEN_PIPE, _ERROR_HANDLE_EOF):
                return b""
            raise _ConptyApiError("ConPTY output read", code)
        if received.value == 0:
            return b""
        return bytes(buffer.raw[: received.value])

    def close_output(self) -> None:
        with self._lock:
            handle = self._output_read
            self._output_read = None
        if handle is not None:
            self._close_handle(handle, "ConPTY output close")

    def wait_process(self) -> int:
        with self._lock:
            process = self._process
        if process is None:
            raise _ConptyApiError("ConPTY process wait", 6)
        selected = int(
            self._kernel32.WaitForSingleObject(
                self._native(process),
                _DWORD(_INFINITE),
            )
        )
        if selected != _WAIT_OBJECT_0:
            raise _ConptyApiError("ConPTY process wait", _last_error_code())
        code = _DWORD()
        if not self._kernel32.GetExitCodeProcess(
            self._native(process),
            ctypes.byref(code),
        ):
            raise _ConptyApiError("ConPTY process exit query", _last_error_code())
        if code.value == _STILL_ACTIVE:
            raise _ConptyApiError("ConPTY process exit query", 13)
        return int(code.value)

    def resize(self, size: Size) -> None:
        with self._lock:
            pseudo = self._pseudo_console
            if pseudo is None or self._closed:
                raise _ConptyApiError("ResizePseudoConsole", 6)
            selected = int(
                self._resize_pseudo_console(
                    ctypes.c_void_p(pseudo),
                    _COORD(size.width, size.height),
                )
            )
        if _failed_hresult(selected):
            raise _ConptyApiError(
                "ResizePseudoConsole",
                _unsigned_hresult(selected),
                hresult=True,
            )

    def terminate_tree(self) -> None:
        with self._lock:
            job = self._job
        if job is None:
            return
        if not self._kernel32.TerminateJobObject(self._native(job), _DWORD(1)):
            with self._lock:
                if self._job == job:
                    self._job = None
            try:
                self._close_handle(job, "ConPTY Job Object close")
            except _ConptyApiError:
                return

    def close_pseudo_console(self) -> None:
        with self._lock:
            pseudo = self._pseudo_console
            self._pseudo_console = None
        if pseudo is not None:
            self._close_pseudo_console(ctypes.c_void_p(pseudo))

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        actions = (
            self.close_input,
            self.close_output,
            self.close_pseudo_console,
            self._close_process,
            self._close_job,
        )
        for action in actions:
            try:
                action()
            except BaseException:
                continue

    def _close_process(self) -> None:
        with self._lock:
            handle = self._process
            self._process = None
        if handle is not None:
            self._close_handle(handle, "ConPTY process close")

    def _close_job(self) -> None:
        with self._lock:
            handle = self._job
            self._job = None
        if handle is not None:
            self._close_handle(handle, "ConPTY Job Object close")


class _CtypesConptyApi:
    def __init__(self) -> None:
        if os.name != "nt":
            raise RuntimeError("native ConPTY API requires Windows")
        loader = cast(Callable[..., Any], getattr(ctypes, "WinDLL"))
        self._kernel32: Any = loader("kernel32", use_last_error=True)
        self._declare_functions()

    def _declare_functions(self) -> None:
        kernel32 = self._kernel32
        kernel32.CreatePipe.argtypes = [
            ctypes.POINTER(_HANDLE),
            ctypes.POINTER(_HANDLE),
            ctypes.c_void_p,
            _DWORD,
        ]
        kernel32.CreatePipe.restype = _BOOL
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
        kernel32.WriteFile.argtypes = [
            _HANDLE,
            ctypes.c_void_p,
            _DWORD,
            ctypes.POINTER(_DWORD),
            ctypes.c_void_p,
        ]
        kernel32.WriteFile.restype = _BOOL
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

    def _qualify_conpty(self) -> tuple[Any, Any, Any]:
        try:
            create = self._kernel32.CreatePseudoConsole
            resize = self._kernel32.ResizePseudoConsole
            close = self._kernel32.ClosePseudoConsole
        except AttributeError as error:
            raise _ConptyApiError(
                "ConPTY API qualification",
                _ERROR_NOT_SUPPORTED,
                unavailable=True,
            ) from error
        create.argtypes = [
            _COORD,
            _HANDLE,
            _HANDLE,
            _DWORD,
            ctypes.POINTER(_HANDLE),
        ]
        create.restype = _HRESULT
        resize.argtypes = [_HANDLE, _COORD]
        resize.restype = _HRESULT
        close.argtypes = [_HANDLE]
        close.restype = None
        return create, resize, close

    def _close_quietly(self, handle: int | None) -> None:
        if handle is not None:
            self._kernel32.CloseHandle(ctypes.c_void_p(handle))

    def _make_pipe(self, context: str) -> tuple[int, int]:
        read = _HANDLE()
        write = _HANDLE()
        if not self._kernel32.CreatePipe(
            ctypes.byref(read),
            ctypes.byref(write),
            None,
            _DWORD(0),
        ):
            raise _ConptyApiError(context, _last_error_code())
        return (
            _handle_value(read, context),
            _handle_value(write, context),
        )

    def _environment(self) -> dict[str, str]:
        address = self._kernel32.GetEnvironmentStringsW()
        if not address:
            raise _ConptyApiError(
                "GetEnvironmentStringsW",
                _last_error_code(),
            )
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

    def start(self, spec: HostedTerminalSpec) -> _ConptyNativeProcess:
        create_pseudo, resize_pseudo, close_pseudo = self._qualify_conpty()
        command_line = ctypes.create_unicode_buffer(_windows_command_line(spec.argv))
        inherited = {} if spec.env_clear else self._environment()
        environment_text = _windows_environment_block(spec, inherited)
        environment = (ctypes.c_wchar * len(environment_text))(*environment_text)

        pseudo_input: int | None = None
        host_input: int | None = None
        host_output: int | None = None
        pseudo_output: int | None = None
        pseudo_console: int | None = None
        job: int | None = None
        process: int | None = None
        thread: int | None = None
        attributes: _ProcThreadAttributes | None = None
        try:
            pseudo_input, host_input = self._make_pipe("ConPTY input pipe creation")
            host_output, pseudo_output = self._make_pipe("ConPTY output pipe creation")
            selected_pseudo = _HANDLE()
            result = int(
                create_pseudo(
                    _COORD(spec.initial_size.width, spec.initial_size.height),
                    ctypes.c_void_p(pseudo_input),
                    ctypes.c_void_p(pseudo_output),
                    _DWORD(0),
                    ctypes.byref(selected_pseudo),
                )
            )
            if _failed_hresult(result):
                code = _unsigned_hresult(result)
                raise _ConptyApiError(
                    "CreatePseudoConsole",
                    code,
                    hresult=True,
                    unavailable=code in (_E_NOTIMPL, _HRESULT_NOT_SUPPORTED),
                )
            pseudo_console = _handle_value(
                selected_pseudo,
                "CreatePseudoConsole",
            )
            self._close_quietly(pseudo_input)
            pseudo_input = None
            self._close_quietly(pseudo_output)
            pseudo_output = None

            attributes = _ProcThreadAttributes(self._kernel32, pseudo_console)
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
                raise _ConptyApiError(
                    "SetInformationJobObject",
                    _last_error_code(),
                )

            startup = _STARTUPINFOEXW()
            startup.StartupInfo.cb = ctypes.sizeof(startup)
            startup.lpAttributeList = attributes.pointer
            process_info = _PROCESS_INFORMATION()
            flags = (
                _CREATE_SUSPENDED
                | _CREATE_UNICODE_ENVIRONMENT
                | _EXTENDED_STARTUPINFO_PRESENT
            )
            if not self._kernel32.CreateProcessW(
                None,
                command_line,
                None,
                None,
                _BOOL(False),
                _DWORD(flags),
                ctypes.cast(environment, ctypes.c_void_p),
                spec.cwd or None,
                ctypes.byref(startup),
                ctypes.byref(process_info),
            ):
                raise _ConptyApiError("CreateProcessW", _last_error_code())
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
                raise _ConptyApiError("AssignProcessToJobObject", code)
            if int(self._kernel32.ResumeThread(ctypes.c_void_p(thread))) == 0xFFFFFFFF:
                code = _last_error_code()
                self._kernel32.TerminateJobObject(ctypes.c_void_p(job), _DWORD(1))
                self._kernel32.WaitForSingleObject(
                    ctypes.c_void_p(process),
                    _DWORD(_INFINITE),
                )
                raise _ConptyApiError("ResumeThread", code)
            self._close_quietly(thread)
            thread = None
            selected = _CtypesConptyProcess(
                self._kernel32,
                resize_pseudo,
                close_pseudo,
                pseudo_console=pseudo_console,
                input_write=host_input,
                output_read=host_output,
                process=process,
                job=job,
            )
            pseudo_console = None
            host_input = None
            host_output = None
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
            self._close_quietly(host_output)
            self._close_quietly(host_input)
            self._close_quietly(pseudo_output)
            self._close_quietly(pseudo_input)
            if pseudo_console is not None:
                close_pseudo(ctypes.c_void_p(pseudo_console))
            self._close_quietly(process)
            self._close_quietly(job)


def make_native_conpty_api() -> _ConptyNativeApi:
    return _CtypesConptyApi()


__all__ = ["make_native_conpty_api"]
