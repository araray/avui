"""Closed, bounded subprocess protocol for scoped CPU work.

This module is intentionally stdlib-only.  It is also executed directly as the
worker program, so starting a CPU worker does not import AVUI's package facade
or any terminal backend.
"""

from __future__ import annotations

import argparse
import base64
from collections.abc import Callable
import ctypes
import importlib
import inspect
import json
import math
import os
import pickle
import struct
import sys
import threading
from typing import Any, ClassVar, cast


CPU_CALL_SCHEMA = "avui.cpu-call/v1"
CPU_RESULT_SCHEMA = "avui.cpu-result/v1"
DEFAULT_CPU_PAYLOAD_LIMIT = 16 * 1024 * 1024
MIN_CPU_PAYLOAD_LIMIT = 1024
MAX_CPU_PAYLOAD_LIMIT = DEFAULT_CPU_PAYLOAD_LIMIT
CPU_MAX_VALUE_DEPTH = 64
CPU_MAX_VALUE_NODES = 1_000_000
CPU_MAX_FUNCTION_NAME_BYTES = 512
CPU_WORKER_SCRIPT = os.path.abspath(__file__)

_DWORD = ctypes.c_uint32
_SIZE_T = ctypes.c_size_t
_ULONG_PTR = ctypes.c_size_t
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
_SYNCHRONIZE = 0x00100000
_INFINITE = 0xFFFFFFFF
_WINDOWS_JOB_HANDLE: int | None = None


class _JobBasicLimitInformation(ctypes.Structure):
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


class _IoCounters(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JobExtendedLimitInformation(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [
        ("BasicLimitInformation", _JobBasicLimitInformation),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", _SIZE_T),
        ("JobMemoryLimit", _SIZE_T),
        ("PeakProcessMemoryUsed", _SIZE_T),
        ("PeakJobMemoryUsed", _SIZE_T),
    ]


class _CpuProtocolError(ValueError):
    """A closed protocol, callable, pickling, or payload rule was violated."""

    def __init__(
        self,
        kind: str,
        message: str,
        *,
        exception_type: str = "",
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.exception_type = exception_type


# Internal parent/child code uses this local alias to keep the protocol module
# stdlib-only. CpuWorkerFacility always translates it to structured CpuWorkerError
# before it can cross the application boundary.
CpuProtocolError = _CpuProtocolError


def _validate_limit(limit: int) -> int:
    if (
        type(limit) is not int
        or not MIN_CPU_PAYLOAD_LIMIT <= limit <= MAX_CPU_PAYLOAD_LIMIT
    ):
        raise ValueError(
            "CPU payload limit must be between "
            f"{MIN_CPU_PAYLOAD_LIMIT} and {MAX_CPU_PAYLOAD_LIMIT} bytes"
        )
    return limit


def _identifier(value: str) -> bool:
    if not value or not (value[0].isalpha() or value[0] == "_"):
        return False
    return all(character.isalnum() or character == "_" for character in value[1:])


def _qualified_name_shape(value: object) -> tuple[str, str]:
    if (
        not isinstance(value, str)
        or not value
        or "\x00" in value
        or len(value.encode("utf-8")) > CPU_MAX_FUNCTION_NAME_BYTES
        or value.count(":") != 1
    ):
        raise CpuProtocolError(
            "callable_not_importable",
            "CPU work requires a bounded importable callable name",
        )
    module_name, qualname = value.split(":", 1)
    if (
        module_name == "__main__"
        or any(not _identifier(part) for part in module_name.split("."))
        or any(not _identifier(part) for part in qualname.split("."))
    ):
        raise CpuProtocolError(
            "callable_not_importable",
            "CPU work requires an importable module-level or static callable",
        )
    return module_name, qualname


def resolve_cpu_callable(value: str) -> Callable[..., object]:
    module_name, qualname = _qualified_name_shape(value)
    try:
        resolved: object = importlib.import_module(module_name)
        for attribute in qualname.split("."):
            resolved = getattr(resolved, attribute)
    except (ImportError, AttributeError) as error:
        raise CpuProtocolError(
            "callable_not_importable",
            "CPU callable cannot be imported by its qualified name",
        ) from error
    if not callable(resolved) or inspect.isclass(resolved):
        raise CpuProtocolError(
            "callable_not_importable",
            "CPU work requires an importable function or built-in callable",
        )
    return cast(Callable[..., object], resolved)


def qualified_cpu_callable_name(function: object) -> str:
    if (
        not callable(function)
        or inspect.isclass(function)
        or inspect.ismethod(function)
    ):
        raise CpuProtocolError(
            "callable_not_importable",
            "CPU work requires an importable function or built-in callable",
        )
    module_name = getattr(function, "__module__", None)
    qualname = getattr(function, "__qualname__", None)
    if (
        not isinstance(module_name, str)
        or not isinstance(qualname, str)
        or "<locals>" in qualname
        or "<lambda>" in qualname
    ):
        raise CpuProtocolError(
            "callable_not_importable",
            "CPU closures and lambdas are not spawn-safe; use an importable function",
        )
    selected = f"{module_name}:{qualname}"
    if resolve_cpu_callable(selected) is not function:
        raise CpuProtocolError(
            "callable_not_importable",
            "CPU callable is not reachable by its qualified name",
        )
    return selected


def _wire_value(value: object, depth: int, nodes: list[int]) -> dict[str, object]:
    nodes[0] += 1
    if nodes[0] > CPU_MAX_VALUE_NODES or depth > CPU_MAX_VALUE_DEPTH:
        raise CpuProtocolError(
            "unsupported_value",
            "CPU value exceeds structural bounds",
        )
    if value is None:
        return {"t": "none"}
    if type(value) is bool:
        return {"t": "bool", "v": value}
    if type(value) is int:
        digits = str(value)
        if len(digits) > 4096:
            raise CpuProtocolError("unsupported_value", "CPU integer is too large")
        return {"t": "int", "v": digits}
    if type(value) is float:
        if not math.isfinite(value):
            raise CpuProtocolError("unsupported_value", "CPU float must be finite")
        return {"t": "float", "v": value}
    if type(value) is str:
        return {"t": "str", "v": value}
    if type(value) is bytes:
        return {
            "t": "bytes",
            "v": base64.b64encode(value).decode("ascii"),
        }
    if type(value) is bytearray:
        return {
            "t": "bytearray",
            "v": base64.b64encode(value).decode("ascii"),
        }
    if isinstance(value, (list, tuple, set, frozenset)) and type(value) in {
        list,
        tuple,
        set,
        frozenset,
    }:
        items = [_wire_value(item, depth + 1, nodes) for item in value]
        if type(value) in {set, frozenset}:
            items.sort(
                key=lambda item: json.dumps(
                    item,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    sort_keys=True,
                )
            )
        tag = (
            "list"
            if type(value) is list
            else "tuple"
            if type(value) is tuple
            else "set"
            if type(value) is set
            else "frozenset"
        )
        return {"t": tag, "v": items}
    if type(value) is dict:
        pairs = [
            [
                _wire_value(key, depth + 1, nodes),
                _wire_value(item, depth + 1, nodes),
            ]
            for key, item in value.items()
        ]
        return {"t": "dict", "v": pairs}
    raise CpuProtocolError(
        "unsupported_value",
        "CPU arguments and results must use the bounded safe-value subset",
        exception_type=type(value).__name__,
    )


def _from_wire(value: object, depth: int, nodes: list[int]) -> object:
    nodes[0] += 1
    if nodes[0] > CPU_MAX_VALUE_NODES or depth > CPU_MAX_VALUE_DEPTH:
        raise CpuProtocolError("protocol", "CPU wire value exceeds structural bounds")
    if not isinstance(value, dict) or set(value) not in ({"t"}, {"t", "v"}):
        raise CpuProtocolError("protocol", "CPU wire value has an invalid shape")
    tag = value.get("t")
    payload = value.get("v")
    if tag == "none" and set(value) == {"t"}:
        return None
    if tag == "bool" and type(payload) is bool:
        return payload
    if tag == "int" and isinstance(payload, str) and len(payload) <= 4096:
        digits = payload[1:] if payload.startswith("-") else payload
        if (
            not digits
            or not digits.isascii()
            or not digits.isdigit()
            or (len(digits) > 1 and digits.startswith("0"))
            or payload == "-0"
        ):
            raise CpuProtocolError("protocol", "CPU integer is not canonical")
        try:
            return int(payload)
        except ValueError as error:
            raise CpuProtocolError("protocol", "CPU integer is invalid") from error
    if tag == "float" and type(payload) is float and math.isfinite(payload):
        return payload
    if tag == "str" and isinstance(payload, str):
        return payload
    if tag in {"bytes", "bytearray"} and isinstance(payload, str):
        try:
            decoded = base64.b64decode(payload, validate=True)
        except (ValueError, UnicodeEncodeError) as error:
            raise CpuProtocolError("protocol", "CPU byte payload is invalid") from error
        return decoded if tag == "bytes" else bytearray(decoded)
    if tag in {"list", "tuple", "set", "frozenset"} and isinstance(payload, list):
        items = [_from_wire(item, depth + 1, nodes) for item in payload]
        try:
            if tag == "list":
                return items
            if tag == "tuple":
                return tuple(items)
            if tag == "set":
                selected_set = set(items)
                if len(selected_set) != len(items):
                    raise CpuProtocolError("protocol", "CPU set contains duplicates")
                return selected_set
            selected_frozen = frozenset(items)
            if len(selected_frozen) != len(items):
                raise CpuProtocolError("protocol", "CPU set contains duplicates")
            return selected_frozen
        except TypeError as error:
            raise CpuProtocolError("protocol", "CPU set contains an unhashable value") from error
    if tag == "dict" and isinstance(payload, list):
        selected: dict[object, object] = {}
        try:
            for pair in payload:
                if not isinstance(pair, list) or len(pair) != 2:
                    raise CpuProtocolError("protocol", "CPU mapping pair is invalid")
                key = _from_wire(pair[0], depth + 1, nodes)
                if key in selected:
                    raise CpuProtocolError("protocol", "CPU mapping key is duplicated")
                selected[key] = _from_wire(pair[1], depth + 1, nodes)
        except TypeError as error:
            raise CpuProtocolError("protocol", "CPU mapping key is unhashable") from error
        return selected
    raise CpuProtocolError("protocol", "CPU wire value has an unknown type")


def _encode_json(value: object, limit: int, kind: str) -> bytes:
    try:
        encoded = json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as error:
        raise CpuProtocolError(kind, "CPU payload cannot be encoded") from error
    if len(encoded) > limit:
        raise CpuProtocolError(kind, "CPU payload exceeds the configured byte bound")
    return encoded


def frame_cpu_payload(payload: bytes, limit: int) -> bytes:
    selected_limit = _validate_limit(limit)
    if len(payload) > selected_limit:
        raise CpuProtocolError("payload_too_large", "CPU frame exceeds its byte bound")
    return struct.pack(">I", len(payload)) + payload


def prepare_cpu_request(
    function: object,
    args: tuple[object, ...],
    kwargs: dict[str, object],
    limit: int = DEFAULT_CPU_PAYLOAD_LIMIT,
) -> bytes:
    selected_limit = _validate_limit(limit)
    function_name = qualified_cpu_callable_name(function)
    selected = resolve_cpu_callable(function_name)
    try:
        inspect.signature(selected).bind(*args, **kwargs)
    except (TypeError, ValueError) as error:
        raise CpuProtocolError(
            "arguments_invalid",
            "CPU arguments do not match the callable signature",
        ) from error
    try:
        pickled = pickle.dumps((args, kwargs), protocol=5)
    except Exception as error:
        raise CpuProtocolError(
            "arguments_not_picklable",
            "CPU arguments are not picklable",
            exception_type=type(error).__name__,
        ) from error
    if len(pickled) > selected_limit:
        raise CpuProtocolError(
            "payload_too_large",
            "CPU argument payload exceeds the configured byte bound",
        )
    document = {
        "args": _wire_value(args, 0, [0]),
        "function": function_name,
        "kwargs": _wire_value(kwargs, 0, [0]),
        "limit": selected_limit,
        "schema": CPU_CALL_SCHEMA,
    }
    return frame_cpu_payload(
        _encode_json(document, selected_limit, "payload_too_large"),
        selected_limit,
    )


def parse_cpu_response(
    payload: bytes,
    limit: int = DEFAULT_CPU_PAYLOAD_LIMIT,
) -> object:
    selected_limit = _validate_limit(limit)
    if not isinstance(payload, bytes) or len(payload) > selected_limit:
        raise CpuProtocolError("protocol", "CPU response exceeds its byte bound")
    try:
        document = _strict_json_loads(payload)
    except (json.JSONDecodeError, UnicodeError, RecursionError) as error:
        raise CpuProtocolError("protocol", "CPU response is not valid JSON") from error
    if not isinstance(document, dict) or document.get("schema") != CPU_RESULT_SCHEMA:
        raise CpuProtocolError("protocol", "CPU response schema is invalid")
    ok = document.get("ok")
    if ok is True and set(document) == {"schema", "ok", "result"}:
        return _from_wire(document["result"], 0, [0])
    if ok is False and set(document) == {
        "schema",
        "ok",
        "error",
        "exception_type",
    }:
        kind = document.get("error")
        exception_type = document.get("exception_type")
        if not isinstance(kind, str) or not isinstance(exception_type, str):
            raise CpuProtocolError("protocol", "CPU error response is invalid")
        raise CpuProtocolError(
            kind,
            "CPU worker rejected or failed the call",
            exception_type=exception_type[:128],
        )
    raise CpuProtocolError("protocol", "CPU response shape is invalid")


def _error_document(kind: str, exception_type: str = "") -> dict[str, object]:
    return {
        "error": kind[:64],
        "exception_type": exception_type[:128],
        "ok": False,
        "schema": CPU_RESULT_SCHEMA,
    }


def _strict_json_loads(payload: bytes) -> object:
    def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
        selected: dict[str, object] = {}
        for key, value in pairs:
            if key in selected:
                raise CpuProtocolError("protocol", "CPU JSON key is duplicated")
            selected[key] = value
        return selected

    return json.loads(payload, object_pairs_hook=unique_object)


def _read_exact(stream: object, length: int) -> bytes:
    reader = getattr(stream, "read", None)
    if not callable(reader):
        raise CpuProtocolError("protocol", "CPU request stream is unreadable")
    selected = bytearray()
    while len(selected) < length:
        chunk = reader(length - len(selected))
        if not isinstance(chunk, bytes) or not chunk:
            break
        selected.extend(chunk)
    return bytes(selected)


def _read_request(limit: int) -> bytes:
    header = _read_exact(sys.stdin.buffer, 4)
    if len(header) != 4:
        raise CpuProtocolError("protocol", "CPU request header is truncated")
    (length,) = struct.unpack(">I", header)
    if length > limit:
        raise CpuProtocolError("payload_too_large", "CPU request exceeds its byte bound")
    payload = _read_exact(sys.stdin.buffer, length)
    if len(payload) != length or sys.stdin.buffer.read(1):
        raise CpuProtocolError("protocol", "CPU request frame is malformed")
    return payload


def _redirect_stdio() -> int:
    response_fd = os.dup(sys.stdout.fileno())
    os.set_inheritable(response_fd, False)
    null_fd = os.open(os.devnull, os.O_RDWR)
    try:
        for descriptor in (0, 1, 2):
            os.dup2(null_fd, descriptor, inheritable=False)
    finally:
        if null_fd > 2:
            os.close(null_fd)
    return response_fd


def _install_parent_death_guard(parent_pid: int) -> None:
    if parent_pid <= 0:
        return
    if os.name == "nt":
        _install_windows_job_and_parent_guard(parent_pid)
        return
    if sys.platform.startswith("linux"):
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            prctl = libc.prctl
            prctl.argtypes = [
                ctypes.c_int,
                ctypes.c_ulong,
                ctypes.c_ulong,
                ctypes.c_ulong,
                ctypes.c_ulong,
            ]
            prctl.restype = ctypes.c_int
            if prctl(1, 9, 0, 0, 0) != 0 or os.getppid() != parent_pid:
                os._exit(70)
        except (AttributeError, OSError):
            pass

    def observe_parent() -> None:
        while True:
            if os.getppid() != parent_pid:
                os._exit(70)
            threading.Event().wait(1.0)

    threading.Thread(
        target=observe_parent,
        name="avui-cpu-parent-guard",
        daemon=True,
    ).start()


def _install_windows_job_and_parent_guard(parent_pid: int) -> None:
    global _WINDOWS_JOB_HANDLE

    loader = getattr(ctypes, "WinDLL", None)
    if not callable(loader):
        raise OSError("Windows process isolation API is unavailable")
    kernel32: Any = loader("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = ctypes.c_void_p
    kernel32.SetInformationJobObject.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        _DWORD,
    ]
    kernel32.SetInformationJobObject.restype = ctypes.c_int
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.AssignProcessToJobObject.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    kernel32.AssignProcessToJobObject.restype = ctypes.c_int
    kernel32.OpenProcess.argtypes = [_DWORD, ctypes.c_int, _DWORD]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, _DWORD]
    kernel32.WaitForSingleObject.restype = _DWORD
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise OSError("CPU worker Job Object creation failed")
    job_value = ctypes.cast(job, ctypes.c_void_p).value
    if job_value is None:
        raise OSError("CPU worker Job Object handle is invalid")
    information = _JobExtendedLimitInformation()
    information.BasicLimitInformation.LimitFlags = (
        _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    )
    if not kernel32.SetInformationJobObject(
        job,
        _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
        ctypes.byref(information),
        ctypes.sizeof(information),
    ) or not kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess()):
        kernel32.CloseHandle(job)
        raise OSError("CPU worker could not enter its kill-on-close Job Object")
    _WINDOWS_JOB_HANDLE = int(job_value)

    parent = kernel32.OpenProcess(_SYNCHRONIZE, False, parent_pid)
    if not parent:
        raise OSError("CPU worker cannot monitor its parent process")

    def observe_windows_parent() -> None:
        kernel32.WaitForSingleObject(parent, _INFINITE)
        kernel32.CloseHandle(parent)
        os._exit(70)

    threading.Thread(
        target=observe_windows_parent,
        name="avui-cpu-parent-guard",
        daemon=True,
    ).start()


def _decode_request(payload: bytes, limit: int) -> tuple[Callable[..., object], tuple[object, ...], dict[str, object]]:
    try:
        document = _strict_json_loads(payload)
    except (json.JSONDecodeError, UnicodeError, RecursionError) as error:
        raise CpuProtocolError("protocol", "CPU request is not valid JSON") from error
    if not isinstance(document, dict) or set(document) != {
        "args",
        "function",
        "kwargs",
        "limit",
        "schema",
    }:
        raise CpuProtocolError("protocol", "CPU request shape is invalid")
    if document.get("schema") != CPU_CALL_SCHEMA or document.get("limit") != limit:
        raise CpuProtocolError("protocol", "CPU request contract is invalid")
    function_name = document.get("function")
    if not isinstance(function_name, str):
        raise CpuProtocolError("protocol", "CPU callable name is invalid")
    args = _from_wire(document["args"], 0, [0])
    kwargs = _from_wire(document["kwargs"], 0, [0])
    if not isinstance(args, tuple) or not isinstance(kwargs, dict) or any(
        not isinstance(key, str) for key in kwargs
    ):
        raise CpuProtocolError("protocol", "CPU call arguments are invalid")
    return resolve_cpu_callable(function_name), args, cast(dict[str, object], kwargs)


def _execute_request(payload: bytes, limit: int) -> dict[str, object]:
    try:
        function, args, kwargs = _decode_request(payload, limit)
        result = function(*args, **kwargs)
        if inspect.isawaitable(result):
            close = getattr(result, "close", None)
            if callable(close):
                close()
            raise CpuProtocolError(
                "awaitable_result",
                "CPU callable returned an awaitable",
            )
        try:
            pickled = pickle.dumps(result, protocol=5)
        except Exception as error:
            raise CpuProtocolError(
                "result_not_picklable",
                "CPU result is not picklable",
                exception_type=type(error).__name__,
            ) from error
        if len(pickled) > limit:
            raise CpuProtocolError("result_too_large", "CPU result is too large")
        try:
            wire_result = _wire_value(result, 0, [0])
        except CpuProtocolError as error:
            if error.kind != "unsupported_value":
                raise
            raise CpuProtocolError(
                "unsupported_result",
                "CPU result is outside the safe-value subset",
                exception_type=error.exception_type,
            ) from error
        return {
            "ok": True,
            "result": wire_result,
            "schema": CPU_RESULT_SCHEMA,
        }
    except CpuProtocolError as error:
        return _error_document(error.kind, error.exception_type)
    except BaseException as error:
        return _error_document("function_failed", type(error).__name__)


def worker_main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--limit", type=int, required=True)
    parser.add_argument("--parent-pid", type=int, required=True)
    options = parser.parse_args(arguments)
    if not options.worker:
        return 64
    try:
        limit = _validate_limit(options.limit)
        payload = _read_request(limit)
    except (CpuProtocolError, ValueError):
        return 65
    response_fd = _redirect_stdio()
    try:
        _install_parent_death_guard(options.parent_pid)
    except OSError as error:
        document = _error_document("isolation_failed", type(error).__name__)
    else:
        document = _execute_request(payload, limit)
    try:
        body = _encode_json(document, limit, "result_too_large")
    except CpuProtocolError as error:
        body = _encode_json(
            _error_document(error.kind, error.exception_type),
            limit,
            "protocol",
        )
    try:
        with os.fdopen(response_fd, "wb", closefd=True) as response:
            response.write(frame_cpu_payload(body, limit))
            response.flush()
    except OSError:
        return 74
    return 0


if __name__ == "__main__":
    raise SystemExit(worker_main())


__all__ = [
    "CPU_MAX_FUNCTION_NAME_BYTES",
    "CPU_MAX_VALUE_DEPTH",
    "CPU_MAX_VALUE_NODES",
    "CPU_WORKER_SCRIPT",
    "DEFAULT_CPU_PAYLOAD_LIMIT",
    "MAX_CPU_PAYLOAD_LIMIT",
    "MIN_CPU_PAYLOAD_LIMIT",
    "frame_cpu_payload",
    "parse_cpu_response",
    "prepare_cpu_request",
    "qualified_cpu_callable_name",
    "resolve_cpu_callable",
    "worker_main",
]
