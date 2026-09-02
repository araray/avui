"""Bounded native system snapshots for the core ``system`` provider."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, replace
from enum import Enum
import math
import os
import sys
from typing import Any

from avui.errors import ArgumentError

from .file import FileRunResult, FileSpec, run_file_read
from .parsers import ParserSpec
from .provider import (
    CoalesceMode,
    PollResult,
    Provider,
    ProviderConfig,
    ProviderMode,
)


LOADAVG_PATH = "/proc/loadavg"
MEMINFO_PATH = "/proc/meminfo"
CPU_STAT_PATH = "/proc/stat"
PROCESS_STATUS_PATH = "/proc/self/status"
NETWORK_DEV_PATH = "/proc/net/dev"
MAX_SYSTEM_FILE_BYTES = 1024 * 1024
_UINT64_MAX = (1 << 64) - 1
_MAX_INTERFACES = 1024
_MAX_INTERFACE_NAME_BYTES = 256
_MAX_LOGICAL_CPUS = 1024
_MAX_PROCESS_TABLE_ROWS = 65_536


def _system_argument(
    message: str,
    parameter: str,
    source: str,
    *,
    context: Mapping[str, object] | None = None,
) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
        context=context,
    )


class _SystemDataError(ValueError):
    """Contained signal for malformed or inconsistent platform counters."""


class SystemMetric(str, Enum):
    LOADAVG = "loadavg"
    MEMINFO = "meminfo"
    CPU = "cpu"
    MEMORY = "memory"
    PROCESS = "process"
    FILESYSTEM = "filesystem"
    NETWORK = "network"


@dataclass(frozen=True, slots=True)
class SystemSpec:
    metric: SystemMetric = SystemMetric.CPU
    path: str | None = None

    def __post_init__(self) -> None:
        source = "avui.data.SystemSpec"
        if not isinstance(self.metric, SystemMetric):
            raise _system_argument(
                "system metric must be a SystemMetric",
                "metric",
                source,
            )
        if self.metric is SystemMetric.FILESYSTEM:
            if self.path is not None and not isinstance(self.path, str):
                raise _system_argument(
                    "filesystem metric path must be text or None",
                    "path",
                    source,
                    context={"maximum_utf8_bytes": 4096},
                )
            selected = os.sep if self.path is None else self.path
            try:
                encoded = selected.encode("utf-8", errors="strict")
            except UnicodeEncodeError as error:
                raise _system_argument(
                    "filesystem metric path must be valid Unicode",
                    "path",
                    source,
                    context={"maximum_utf8_bytes": 4096},
                ) from error
            if not selected or "\0" in selected or len(encoded) > 4096:
                raise _system_argument(
                    "filesystem metric path must be non-empty, NUL-free, and at most 4096 UTF-8 bytes",
                    "path",
                    source,
                    context={"maximum_utf8_bytes": 4096},
                )
            object.__setattr__(self, "path", selected)
        elif self.path is not None:
            raise _system_argument(
                "system metric path is valid only for filesystem",
                "path",
                source,
            )


SystemFileRead = Callable[[FileSpec], FileRunResult]


def _loadavg_spec() -> FileSpec:
    return FileSpec(
        LOADAVG_PATH,
        max_bytes=4096,
        parser=ParserSpec(
            "columns",
            {
                "names": ["load1", "load5", "load15", "run", "last_pid"],
                "maxsplit": 4,
            },
        ),
        errors="strict",
    )


def _meminfo_spec() -> FileSpec:
    return FileSpec(
        MEMINFO_PATH,
        max_bytes=MAX_SYSTEM_FILE_BYTES,
        parser=ParserSpec("proc", {"format": "meminfo"}),
        errors="strict",
    )


def _raw_spec(path: str, max_bytes: int = MAX_SYSTEM_FILE_BYTES) -> FileSpec:
    return FileSpec(
        path,
        max_bytes=max_bytes,
        parser=ParserSpec("raw"),
        errors="strict",
    )


def _failure(metric: SystemMetric, message: str) -> PollResult:
    result = PollResult.failure(message)
    result.metadata["metric"] = metric.value
    return result


def _read_result(
    metric: SystemMetric,
    spec: FileSpec,
    read_file: SystemFileRead,
) -> PollResult:
    try:
        result = read_file(spec)
    except Exception:
        return _failure(metric, f"system: {metric.value} reader failed: internal")
    if not isinstance(result, FileRunResult) or result.poll is None:
        return _failure(
            metric,
            f"system: {metric.value} reader returned an invalid result",
        )
    poll = result.poll
    if not poll.ok:
        return _failure(
            metric,
            f"system: cannot read {spec.path}",
        )
    return poll


def _raw_lines(poll: PollResult, source: str) -> list[str]:
    if not isinstance(poll.value, list):
        raise _SystemDataError(f"malformed {source} record list")
    lines: list[str] = []
    for record in poll.value:
        if (
            type(record) is not dict
            or set(record) != {"line"}
            or type(record["line"]) is not str
        ):
            raise _SystemDataError(f"malformed {source} record")
        lines.append(record["line"])
    return lines


def _bounded_uint(value: int, name: str) -> int:
    if type(value) is not int or not 0 <= value <= _UINT64_MAX:
        raise _SystemDataError(f"invalid {name}")
    return value


def _checked_add(*values: int) -> int:
    return _bounded_uint(sum(values), "counter sum")


def _checked_scale(value: int, scale: int, name: str) -> int:
    return _bounded_uint(value * scale, name)


def _metadata(metric: SystemMetric, **facts: object) -> dict[str, object]:
    return {"metric": metric.value, **facts}


def _decimal(value: object, name: str) -> int:
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal():
        raise _SystemDataError(f"invalid {name}")
    return _bounded_uint(int(value), name)


def _load(value: object, name: str) -> float:
    if not isinstance(value, str):
        raise _SystemDataError(f"invalid {name}")
    selected = float(value)
    if not math.isfinite(selected) or selected < 0.0:
        raise _SystemDataError(f"invalid {name}")
    return selected


def _collect_linux_cpu(read_file: SystemFileRead) -> PollResult:
    metric = SystemMetric.CPU
    poll = _read_result(metric, _raw_spec(CPU_STAT_PATH, 64 * 1024), read_file)
    if not poll.ok:
        return poll
    try:
        lines = _raw_lines(poll, CPU_STAT_PATH)
        aggregate = next(line for line in lines if line.startswith("cpu "))
        fields = aggregate.split()
        if len(fields) < 9 or fields[0] != "cpu":
            raise _SystemDataError("invalid aggregate")
        counters = [_decimal(field, "CPU counter") for field in fields[1:9]]
        user_ticks = _checked_add(counters[0], counters[1])
        system_ticks = _checked_add(counters[2], counters[5], counters[6])
        idle_ticks = _checked_add(counters[3], counters[4])
        other_ticks = counters[7]
        total_ticks = _checked_add(user_ticks, system_ticks, idle_ticks, other_ticks)
        logical_ids: set[int] = set()
        for line in lines:
            label = line.split(maxsplit=1)[0] if line else ""
            suffix = label[3:] if label.startswith("cpu") else ""
            if not suffix.isascii() or not suffix.isdecimal():
                continue
            identifier = _decimal(suffix, "CPU identifier")
            if identifier in logical_ids or len(logical_ids) >= _MAX_LOGICAL_CPUS:
                raise _SystemDataError("invalid CPU topology")
            logical_ids.add(identifier)
        logical_count = len(logical_ids)
        tick_hz = os.sysconf("SC_CLK_TCK")
        if type(tick_hz) is not int or tick_hz <= 0 or logical_count <= 0:
            raise _SystemDataError("invalid CPU topology")
        value = {
            "logical_count": logical_count,
            "tick_hz": tick_hz,
            "user_ticks": user_ticks,
            "system_ticks": system_ticks,
            "idle_ticks": idle_ticks,
            "other_ticks": other_ticks,
            "total_ticks": total_ticks,
        }
    except (OSError, StopIteration, ValueError):
        return _failure(metric, f"system: malformed {CPU_STAT_PATH}")
    return PollResult(
        value=value,
        metadata=_metadata(metric, bytes=poll.metadata.get("bytes", 0)),
    )


def _meminfo_values(records: object) -> dict[str, int]:
    if not isinstance(records, list):
        raise _SystemDataError("invalid meminfo records")
    values: dict[str, int] = {}
    for record in records:
        if type(record) is not dict or "_error" in record:
            continue
        name = record.get("name")
        value = record.get("value")
        unit = record.get("unit", "")
        if type(name) is not str or type(value) is not int or value < 0:
            raise _SystemDataError("invalid meminfo record")
        scale = 1024 if unit == "kB" else 1 if unit == "" else 0
        if scale == 0:
            continue
        values[name] = _checked_scale(value, scale, name)
    return values


def _collect_linux_memory(read_file: SystemFileRead) -> PollResult:
    metric = SystemMetric.MEMORY
    poll = _read_result(metric, _meminfo_spec(), read_file)
    if not poll.ok:
        return poll
    try:
        values = _meminfo_values(poll.value)
        total = values["MemTotal"]
        free = values["MemFree"]
        available = values.get(
            "MemAvailable",
            _checked_add(
                free,
                values.get("Buffers", 0),
                values.get("Cached", 0),
            ),
        )
        if available > total:
            raise _SystemDataError("available exceeds total")
        cached = _checked_add(values.get("Cached", 0), values.get("SReclaimable", 0))
        value = {
            "total_bytes": total,
            "available_bytes": available,
            "used_bytes": total - available,
            "free_bytes": free,
            "cached_bytes": cached,
            "swap_total_bytes": values.get("SwapTotal", 0),
            "swap_free_bytes": values.get("SwapFree", 0),
        }
    except (KeyError, ValueError):
        return _failure(metric, "system: malformed /proc/meminfo snapshot")
    return PollResult(
        value=value,
        malformed=poll.malformed,
        degraded=poll.degraded,
        error=poll.error,
        metadata=_metadata(metric, bytes=poll.metadata.get("bytes", 0)),
    )


def _status_kib(lines: list[str], name: str) -> int:
    prefix = f"{name}:"
    line = next(line for line in lines if line.startswith(prefix))
    fields = line[len(prefix) :].split()
    if len(fields) != 2 or fields[1] != "kB":
        raise _SystemDataError(f"invalid {name}")
    return _checked_scale(_decimal(fields[0], name), 1024, name)


def _status_uint(lines: list[str], name: str) -> int:
    prefix = f"{name}:"
    line = next(line for line in lines if line.startswith(prefix))
    fields = line[len(prefix) :].split()
    if len(fields) != 1:
        raise _SystemDataError(f"invalid {name}")
    return _decimal(fields[0], name)


def _collect_linux_process(read_file: SystemFileRead) -> PollResult:
    metric = SystemMetric.PROCESS
    poll = _read_result(metric, _raw_spec(PROCESS_STATUS_PATH), read_file)
    if not poll.ok:
        return poll
    try:
        import resource

        lines = _raw_lines(poll, PROCESS_STATUS_PATH)
        usage = resource.getrusage(resource.RUSAGE_SELF)
        user_cpu_ms = _bounded_uint(round(usage.ru_utime * 1000), "user CPU")
        system_cpu_ms = _bounded_uint(round(usage.ru_stime * 1000), "system CPU")
        value = {
            "pid": os.getpid(),
            "parent_pid": os.getppid(),
            "resident_bytes": _status_kib(lines, "VmRSS"),
            "virtual_bytes": _status_kib(lines, "VmSize"),
            "thread_count": _status_uint(lines, "Threads"),
            "user_cpu_ms": user_cpu_ms,
            "system_cpu_ms": system_cpu_ms,
        }
    except (ImportError, OSError, StopIteration, ValueError):
        return _failure(metric, f"system: malformed {PROCESS_STATUS_PATH}")
    return PollResult(
        value=value,
        metadata=_metadata(metric, bytes=poll.metadata.get("bytes", 0)),
    )


def _collect_filesystem(spec: SystemSpec) -> PollResult:
    metric = SystemMetric.FILESYSTEM
    assert spec.path is not None
    try:
        facts = os.statvfs(spec.path)
        scale = facts.f_frsize or facts.f_bsize
        total = _checked_scale(facts.f_blocks, scale, "filesystem total")
        free = _checked_scale(facts.f_bfree, scale, "filesystem free")
        available = _checked_scale(facts.f_bavail, scale, "filesystem available")
        if free > total or available > total:
            raise _SystemDataError("filesystem counters exceed total")
        readonly_flag = getattr(os, "ST_RDONLY", 1)
        value = {
            "path": spec.path,
            "total_bytes": total,
            "used_bytes": total - free,
            "free_bytes": free,
            "available_bytes": available,
            "readonly": bool(facts.f_flag & readonly_flag),
        }
    except (OSError, ValueError):
        return _failure(metric, "system: filesystem counter query failed")
    return PollResult(value=value, metadata=_metadata(metric, path=spec.path))


def _collect_linux_network(read_file: SystemFileRead) -> PollResult:
    metric = SystemMetric.NETWORK
    poll = _read_result(metric, _raw_spec(NETWORK_DEV_PATH), read_file)
    if not poll.ok:
        return poll
    try:
        lines = _raw_lines(poll, NETWORK_DEV_PATH)
        interfaces: list[dict[str, object]] = []
        total_rx = 0
        total_tx = 0
        names: set[str] = set()
        for line in lines[2:]:
            if ":" not in line:
                raise _SystemDataError("missing interface separator")
            name, fields_text = line.split(":", 1)
            name = name.strip()
            fields = fields_text.split()
            if (
                not name
                or name in names
                or len(name.encode("utf-8")) > _MAX_INTERFACE_NAME_BYTES
                or len(fields) < 16
            ):
                raise _SystemDataError("invalid interface row")
            rx_bytes = _decimal(fields[0], "network receive bytes")
            tx_bytes = _decimal(fields[8], "network transmit bytes")
            total_rx = _checked_add(total_rx, rx_bytes)
            total_tx = _checked_add(total_tx, tx_bytes)
            interfaces.append(
                {"name": name, "rx_bytes": rx_bytes, "tx_bytes": tx_bytes}
            )
            names.add(name)
            if len(interfaces) > 1024:
                raise _SystemDataError("too many interfaces")
        if not interfaces:
            raise _SystemDataError("no interfaces")
        value = {
            "interface_count": len(interfaces),
            "rx_bytes": total_rx,
            "tx_bytes": total_tx,
            "interfaces": interfaces,
        }
    except (UnicodeEncodeError, ValueError):
        return _failure(metric, f"system: malformed {NETWORK_DEV_PATH}")
    return PollResult(
        value=value,
        metadata=_metadata(metric, bytes=poll.metadata.get("bytes", 0)),
    )


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


class _ProcessMemoryCountersEx(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


class _ProcessEntry32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


class _MibIfRow(ctypes.Structure):
    _fields_ = [
        ("wszName", wintypes.WCHAR * 256),
        ("dwIndex", wintypes.DWORD),
        ("dwType", wintypes.DWORD),
        ("dwMtu", wintypes.DWORD),
        ("dwSpeed", wintypes.DWORD),
        ("dwPhysAddrLen", wintypes.DWORD),
        ("bPhysAddr", wintypes.BYTE * 8),
        ("dwAdminStatus", wintypes.DWORD),
        ("dwOperStatus", wintypes.DWORD),
        ("dwLastChange", wintypes.DWORD),
        ("dwInOctets", wintypes.DWORD),
        ("dwInUcastPkts", wintypes.DWORD),
        ("dwInNUcastPkts", wintypes.DWORD),
        ("dwInDiscards", wintypes.DWORD),
        ("dwInErrors", wintypes.DWORD),
        ("dwInUnknownProtos", wintypes.DWORD),
        ("dwOutOctets", wintypes.DWORD),
        ("dwOutUcastPkts", wintypes.DWORD),
        ("dwOutNUcastPkts", wintypes.DWORD),
        ("dwOutDiscards", wintypes.DWORD),
        ("dwOutErrors", wintypes.DWORD),
        ("dwOutQLen", wintypes.DWORD),
        ("dwDescrLen", wintypes.DWORD),
        ("bDescr", wintypes.BYTE * 256),
    ]


class _DarwinVmStatistics64(ctypes.Structure):
    _fields_ = [
        ("free_count", ctypes.c_uint32),
        ("active_count", ctypes.c_uint32),
        ("inactive_count", ctypes.c_uint32),
        ("wire_count", ctypes.c_uint32),
        ("zero_fill_count", ctypes.c_uint64),
        ("reactivations", ctypes.c_uint64),
        ("pageins", ctypes.c_uint64),
        ("pageouts", ctypes.c_uint64),
        ("faults", ctypes.c_uint64),
        ("cow_faults", ctypes.c_uint64),
        ("lookups", ctypes.c_uint64),
        ("hits", ctypes.c_uint64),
        ("purges", ctypes.c_uint64),
        ("purgeable_count", ctypes.c_uint32),
        ("speculative_count", ctypes.c_uint32),
        ("decompressions", ctypes.c_uint64),
        ("compressions", ctypes.c_uint64),
        ("swapins", ctypes.c_uint64),
        ("swapouts", ctypes.c_uint64),
        ("compressor_page_count", ctypes.c_uint32),
        ("throttled_count", ctypes.c_uint32),
        ("external_page_count", ctypes.c_uint32),
        ("internal_page_count", ctypes.c_uint32),
        ("total_uncompressed_pages_in_compressor", ctypes.c_uint64),
        ("swapped_count", ctypes.c_uint64),
    ]


class _DarwinXswUsage(ctypes.Structure):
    _fields_ = [
        ("xsu_total", ctypes.c_uint64),
        ("xsu_avail", ctypes.c_uint64),
        ("xsu_used", ctypes.c_uint64),
        ("xsu_pagesize", ctypes.c_uint32),
        ("xsu_encrypted", ctypes.c_int32),
    ]


class _DarwinProcTaskInfo(ctypes.Structure):
    _fields_ = [
        ("pti_virtual_size", ctypes.c_uint64),
        ("pti_resident_size", ctypes.c_uint64),
        ("pti_total_user", ctypes.c_uint64),
        ("pti_total_system", ctypes.c_uint64),
        ("pti_threads_user", ctypes.c_uint64),
        ("pti_threads_system", ctypes.c_uint64),
        ("pti_policy", ctypes.c_int32),
        ("pti_faults", ctypes.c_int32),
        ("pti_pageins", ctypes.c_int32),
        ("pti_cow_faults", ctypes.c_int32),
        ("pti_messages_sent", ctypes.c_int32),
        ("pti_messages_received", ctypes.c_int32),
        ("pti_syscalls_mach", ctypes.c_int32),
        ("pti_syscalls_unix", ctypes.c_int32),
        ("pti_csw", ctypes.c_int32),
        ("pti_threadnum", ctypes.c_int32),
        ("pti_numrunning", ctypes.c_int32),
        ("pti_priority", ctypes.c_int32),
    ]


class _DarwinSockaddr(ctypes.Structure):
    _fields_ = [
        ("sa_len", ctypes.c_uint8),
        ("sa_family", ctypes.c_uint8),
        ("sa_data", ctypes.c_char * 14),
    ]


class _DarwinIfAddrs(ctypes.Structure):
    pass


_DarwinIfAddrs._fields_ = [
    ("ifa_next", ctypes.POINTER(_DarwinIfAddrs)),
    ("ifa_name", ctypes.c_char_p),
    ("ifa_flags", ctypes.c_uint32),
    ("ifa_addr", ctypes.POINTER(_DarwinSockaddr)),
    ("ifa_netmask", ctypes.POINTER(_DarwinSockaddr)),
    ("ifa_dstaddr", ctypes.POINTER(_DarwinSockaddr)),
    ("ifa_data", ctypes.c_void_p),
]


class _DarwinIfDataPrefix(ctypes.Structure):
    _fields_ = [
        ("ifi_type", ctypes.c_uint8),
        ("ifi_typelen", ctypes.c_uint8),
        ("ifi_physical", ctypes.c_uint8),
        ("ifi_addrlen", ctypes.c_uint8),
        ("ifi_hdrlen", ctypes.c_uint8),
        ("ifi_recvquota", ctypes.c_uint8),
        ("ifi_xmitquota", ctypes.c_uint8),
        ("ifi_unused1", ctypes.c_uint8),
        ("ifi_mtu", ctypes.c_uint32),
        ("ifi_metric", ctypes.c_uint32),
        ("ifi_baudrate", ctypes.c_uint32),
        ("ifi_ipackets", ctypes.c_uint32),
        ("ifi_ierrors", ctypes.c_uint32),
        ("ifi_opackets", ctypes.c_uint32),
        ("ifi_oerrors", ctypes.c_uint32),
        ("ifi_collisions", ctypes.c_uint32),
        ("ifi_ibytes", ctypes.c_uint32),
        ("ifi_obytes", ctypes.c_uint32),
    ]


def _filetime_ticks(value: wintypes.FILETIME) -> int:
    return (int(value.dwHighDateTime) << 32) | int(value.dwLowDateTime)


def _windows_library(name: str) -> Any:
    try:
        factory = getattr(ctypes, "WinDLL")
        return factory(name, use_last_error=True)
    except (AttributeError, OSError, TypeError) as error:
        raise OSError("Windows system library unavailable") from error


def _collect_windows_cpu() -> PollResult:
    metric = SystemMetric.CPU
    try:
        kernel32 = _windows_library("kernel32")
        get_times = kernel32.GetSystemTimes
        get_times.argtypes = [
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
        ]
        get_times.restype = wintypes.BOOL
        idle = wintypes.FILETIME()
        kernel = wintypes.FILETIME()
        user = wintypes.FILETIME()
        if not get_times(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            raise OSError("GetSystemTimes")
        idle_ticks = _filetime_ticks(idle)
        kernel_ticks = _filetime_ticks(kernel)
        user_ticks = _filetime_ticks(user)
        if kernel_ticks < idle_ticks:
            raise _SystemDataError("kernel below idle")
        system_ticks = kernel_ticks - idle_ticks
        total_ticks = _checked_add(user_ticks, system_ticks, idle_ticks)
        logical_count = os.cpu_count()
        if (
            type(logical_count) is not int
            or not 0 < logical_count <= _MAX_LOGICAL_CPUS
        ):
            raise _SystemDataError("invalid CPU topology")
        value = {
            "logical_count": logical_count,
            "tick_hz": 10_000_000,
            "user_ticks": user_ticks,
            "system_ticks": system_ticks,
            "idle_ticks": idle_ticks,
            "other_ticks": 0,
            "total_ticks": total_ticks,
        }
    except (OSError, ValueError):
        return _failure(metric, "system: CPU counter query failed")
    return PollResult(value=value, metadata=_metadata(metric))


def _collect_windows_memory() -> PollResult:
    metric = SystemMetric.MEMORY
    try:
        kernel32 = _windows_library("kernel32")
        query = kernel32.GlobalMemoryStatusEx
        query.argtypes = [ctypes.POINTER(_MemoryStatusEx)]
        query.restype = wintypes.BOOL
        status = _MemoryStatusEx()
        status.dwLength = ctypes.sizeof(status)
        if not query(ctypes.byref(status)) or status.ullAvailPhys > status.ullTotalPhys:
            raise OSError("GlobalMemoryStatusEx")
        swap_total = max(0, status.ullTotalPageFile - status.ullTotalPhys)
        swap_free = min(
            swap_total,
            max(0, status.ullAvailPageFile - status.ullAvailPhys),
        )
        value = {
            "total_bytes": status.ullTotalPhys,
            "available_bytes": status.ullAvailPhys,
            "used_bytes": status.ullTotalPhys - status.ullAvailPhys,
            "free_bytes": status.ullAvailPhys,
            "cached_bytes": 0,
            "swap_total_bytes": swap_total,
            "swap_free_bytes": swap_free,
        }
    except OSError:
        return _failure(metric, "system: memory counter query failed")
    return PollResult(value=value, metadata=_metadata(metric))


def _collect_windows_process() -> PollResult:
    metric = SystemMetric.PROCESS
    snapshot: int | None = None
    try:
        kernel32 = _windows_library("kernel32")
        psapi = _windows_library("psapi")
        get_current_process = kernel32.GetCurrentProcess
        get_current_process.restype = wintypes.HANDLE
        process = get_current_process()
        memory = _ProcessMemoryCountersEx()
        memory.cb = ctypes.sizeof(memory)
        get_memory = psapi.GetProcessMemoryInfo
        get_memory.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_ProcessMemoryCountersEx),
            wintypes.DWORD,
        ]
        get_memory.restype = wintypes.BOOL
        if not get_memory(process, ctypes.byref(memory), ctypes.sizeof(memory)):
            raise OSError("GetProcessMemoryInfo")

        get_times = kernel32.GetProcessTimes
        get_times.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
        ]
        get_times.restype = wintypes.BOOL
        created = wintypes.FILETIME()
        exited = wintypes.FILETIME()
        kernel = wintypes.FILETIME()
        user = wintypes.FILETIME()
        if not get_times(
            process,
            ctypes.byref(created),
            ctypes.byref(exited),
            ctypes.byref(kernel),
            ctypes.byref(user),
        ):
            raise OSError("GetProcessTimes")

        create_snapshot = kernel32.CreateToolhelp32Snapshot
        create_snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        create_snapshot.restype = wintypes.HANDLE
        snapshot = create_snapshot(0x00000002, 0)
        invalid_handle = ctypes.c_void_p(-1).value
        if snapshot == invalid_handle:
            raise OSError("CreateToolhelp32Snapshot")
        first = kernel32.Process32FirstW
        next_entry = kernel32.Process32NextW
        first.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry32W)]
        next_entry.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry32W)]
        first.restype = next_entry.restype = wintypes.BOOL
        pid = os.getpid()
        parent_pid = 0
        thread_count = 0
        entry = _ProcessEntry32W()
        entry.dwSize = ctypes.sizeof(entry)
        present = bool(first(snapshot, ctypes.byref(entry)))
        scanned = 0
        while present:
            scanned += 1
            if scanned > _MAX_PROCESS_TABLE_ROWS:
                raise _SystemDataError("process table exceeds bound")
            if entry.th32ProcessID == pid:
                parent_pid = int(entry.th32ParentProcessID)
                thread_count = int(entry.cntThreads)
                break
            present = bool(next_entry(snapshot, ctypes.byref(entry)))
        if thread_count <= 0:
            raise OSError("current process not enumerated")
        value = {
            "pid": pid,
            "parent_pid": parent_pid,
            "resident_bytes": memory.WorkingSetSize,
            "virtual_bytes": memory.PrivateUsage,
            "thread_count": thread_count,
            "user_cpu_ms": _filetime_ticks(user) // 10_000,
            "system_cpu_ms": _filetime_ticks(kernel) // 10_000,
        }
    except (OSError, ValueError):
        return _failure(metric, "system: process counter query failed")
    finally:
        if snapshot not in {None, ctypes.c_void_p(-1).value}:
            try:
                kernel32.CloseHandle(snapshot)
            except (NameError, OSError):
                pass
    return PollResult(value=value, metadata=_metadata(metric))


def _collect_windows_filesystem(spec: SystemSpec) -> PollResult:
    metric = SystemMetric.FILESYSTEM
    assert spec.path is not None
    try:
        kernel32 = _windows_library("kernel32")
        query = kernel32.GetDiskFreeSpaceExW
        query.argtypes = [
            wintypes.LPCWSTR,
            ctypes.POINTER(ctypes.c_ulonglong),
            ctypes.POINTER(ctypes.c_ulonglong),
            ctypes.POINTER(ctypes.c_ulonglong),
        ]
        query.restype = wintypes.BOOL
        available = ctypes.c_ulonglong()
        total = ctypes.c_ulonglong()
        free = ctypes.c_ulonglong()
        if (
            not query(
                spec.path,
                ctypes.byref(available),
                ctypes.byref(total),
                ctypes.byref(free),
            )
            or free.value > total.value
            or available.value > total.value
        ):
            raise OSError("GetDiskFreeSpaceExW")
        value = {
            "path": spec.path,
            "total_bytes": total.value,
            "used_bytes": total.value - free.value,
            "free_bytes": free.value,
            "available_bytes": available.value,
            "readonly": not os.access(spec.path, os.W_OK),
        }
    except (OSError, ValueError):
        return _failure(metric, "system: filesystem counter query failed")
    return PollResult(value=value, metadata=_metadata(metric, path=spec.path))


def _collect_windows_network() -> PollResult:
    metric = SystemMetric.NETWORK
    try:
        iphlpapi = _windows_library("iphlpapi")
        query = iphlpapi.GetIfTable
        query.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(wintypes.ULONG),
            wintypes.BOOL,
        ]
        query.restype = wintypes.DWORD
        size = wintypes.ULONG()
        row_size = ctypes.sizeof(_MibIfRow)
        table_limit = ctypes.sizeof(wintypes.DWORD) + _MAX_INTERFACES * row_size
        if (
            query(None, ctypes.byref(size), False) != 122
            or size.value < ctypes.sizeof(wintypes.DWORD)
            or size.value > table_limit
        ):
            raise OSError("GetIfTable sizing")
        capacity = size.value
        storage = ctypes.create_string_buffer(capacity)
        if query(storage, ctypes.byref(size), False) != 0 or size.value > capacity:
            raise OSError("GetIfTable")
        count = wintypes.DWORD.from_buffer(storage).value
        if not 0 < count <= _MAX_INTERFACES:
            raise _SystemDataError("invalid interface count")
        if ctypes.sizeof(wintypes.DWORD) + count * row_size > size.value:
            raise _SystemDataError("truncated interface table")
        interfaces: list[dict[str, object]] = []
        names: set[str] = set()
        rx_total = 0
        tx_total = 0
        for index in range(count):
            row = _MibIfRow.from_buffer(
                storage,
                ctypes.sizeof(wintypes.DWORD) + index * row_size,
            )
            name = str(row.wszName)
            if (
                not name
                or name in names
                or len(name.encode("utf-8")) > _MAX_INTERFACE_NAME_BYTES
            ):
                raise _SystemDataError("invalid interface name")
            rx_total = _checked_add(rx_total, int(row.dwInOctets))
            tx_total = _checked_add(tx_total, int(row.dwOutOctets))
            interfaces.append(
                {
                    "name": name,
                    "rx_bytes": int(row.dwInOctets),
                    "tx_bytes": int(row.dwOutOctets),
                }
            )
            names.add(name)
        interfaces.sort(key=lambda row: str(row["name"]))
        value = {
            "interface_count": len(interfaces),
            "rx_bytes": rx_total,
            "tx_bytes": tx_total,
            "interfaces": interfaces,
        }
    except (OSError, UnicodeEncodeError, ValueError):
        return _failure(metric, "system: network counter query failed")
    return PollResult(value=value, metadata=_metadata(metric))


def _darwin_library(name: str) -> Any:
    try:
        return ctypes.CDLL(name, use_errno=True)
    except (AttributeError, OSError, TypeError) as error:
        raise OSError("macOS system library unavailable") from error


def _darwin_sysctl_into(library: Any, name: bytes, value: Any) -> bool:
    query = library.sysctlbyname
    query.argtypes = [
        ctypes.c_char_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_size_t),
        ctypes.c_void_p,
        ctypes.c_size_t,
    ]
    query.restype = ctypes.c_int
    size = ctypes.c_size_t(ctypes.sizeof(value))
    return query(
        name, ctypes.byref(value), ctypes.byref(size), None, 0
    ) == 0 and size.value == ctypes.sizeof(value)


def _collect_darwin_cpu() -> PollResult:
    metric = SystemMetric.CPU
    library: Any | None = None
    raw_info = ctypes.POINTER(ctypes.c_int32)()
    allocated_bytes = 0
    released = True
    failed = False
    value: dict[str, int] = {}
    try:
        library = _darwin_library("/usr/lib/libSystem.B.dylib")
        host_self = library.mach_host_self
        host_self.argtypes = []
        host_self.restype = ctypes.c_uint32
        query = library.host_processor_info
        query.argtypes = [
            ctypes.c_uint32,
            ctypes.c_int32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.POINTER(ctypes.c_int32)),
            ctypes.POINTER(ctypes.c_uint32),
        ]
        query.restype = ctypes.c_int32
        processor_count = ctypes.c_uint32()
        info_count = ctypes.c_uint32()
        query_status = query(
            host_self(),
            2,
            ctypes.byref(processor_count),
            ctypes.byref(raw_info),
            ctypes.byref(info_count),
        )
        if raw_info and info_count.value > 0:
            allocated_bytes = info_count.value * ctypes.sizeof(ctypes.c_int32)
        if query_status != 0:
            raise OSError("host_processor_info")
        required = processor_count.value * 4
        if (
            not 0 < processor_count.value <= _MAX_LOGICAL_CPUS
            or info_count.value != required
            or not raw_info
        ):
            raise _SystemDataError("invalid CPU topology")
        counters = ctypes.cast(raw_info, ctypes.POINTER(ctypes.c_uint32))
        user_ticks = 0
        system_ticks = 0
        idle_ticks = 0
        for index in range(processor_count.value):
            base = index * 4
            user_ticks = _checked_add(
                user_ticks, int(counters[base]), int(counters[base + 3])
            )
            system_ticks = _checked_add(system_ticks, int(counters[base + 1]))
            idle_ticks = _checked_add(idle_ticks, int(counters[base + 2]))
        tick_hz = os.sysconf("SC_CLK_TCK")
        if type(tick_hz) is not int or tick_hz <= 0:
            raise _SystemDataError("invalid CPU clock")
        value = {
            "logical_count": processor_count.value,
            "tick_hz": tick_hz,
            "user_ticks": user_ticks,
            "system_ticks": system_ticks,
            "idle_ticks": idle_ticks,
            "other_ticks": 0,
            "total_ticks": _checked_add(user_ticks, system_ticks, idle_ticks),
        }
    except (AttributeError, OSError, OverflowError, TypeError, ValueError):
        failed = True
    finally:
        if library is not None and raw_info and allocated_bytes > 0:
            try:
                task_self = ctypes.c_uint32.in_dll(library, "mach_task_self_").value
                release = library.vm_deallocate
                release.argtypes = [
                    ctypes.c_uint32,
                    ctypes.c_size_t,
                    ctypes.c_size_t,
                ]
                release.restype = ctypes.c_int32
                address = ctypes.cast(raw_info, ctypes.c_void_p).value
                released = (
                    address is not None
                    and release(task_self, address, allocated_bytes) == 0
                )
            except (AttributeError, OSError, TypeError, ValueError):
                released = False
    if failed or not released:
        return _failure(metric, "system: CPU counter query failed")
    return PollResult(value=value, metadata=_metadata(metric))


def _collect_darwin_memory() -> PollResult:
    metric = SystemMetric.MEMORY
    try:
        library = _darwin_library("/usr/lib/libSystem.B.dylib")
        total = ctypes.c_uint64()
        if not _darwin_sysctl_into(library, b"hw.memsize", total) or total.value <= 0:
            raise OSError("hw.memsize")

        host_self = library.mach_host_self
        host_self.argtypes = []
        host_self.restype = ctypes.c_uint32
        query = library.host_statistics64
        query.argtypes = [
            ctypes.c_uint32,
            ctypes.c_int32,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        query.restype = ctypes.c_int32
        stats = _DarwinVmStatistics64()
        count = ctypes.c_uint32(ctypes.sizeof(stats) // ctypes.sizeof(ctypes.c_int32))
        if query(host_self(), 4, ctypes.byref(stats), ctypes.byref(count)) != 0:
            raise OSError("host_statistics64")
        required_count = (
            _DarwinVmStatistics64.external_page_count.offset
            + ctypes.sizeof(ctypes.c_uint32)
        ) // ctypes.sizeof(ctypes.c_int32)
        if count.value < required_count:
            raise _SystemDataError("truncated virtual memory statistics")
        page_size = os.sysconf("SC_PAGE_SIZE")
        if type(page_size) is not int or page_size <= 0:
            raise _SystemDataError("invalid page size")
        free_bytes = _checked_scale(stats.free_count, page_size, "free memory")
        available_bytes = min(
            total.value,
            _checked_scale(
                _checked_add(stats.free_count, stats.inactive_count),
                page_size,
                "available memory",
            ),
        )
        cached_bytes = min(
            total.value,
            _checked_scale(stats.external_page_count, page_size, "cached memory"),
        )
        swap = _DarwinXswUsage()
        if (
            not _darwin_sysctl_into(library, b"vm.swapusage", swap)
            or swap.xsu_avail > swap.xsu_total
            or swap.xsu_used > swap.xsu_total
        ):
            raise OSError("vm.swapusage")
        value = {
            "total_bytes": total.value,
            "available_bytes": available_bytes,
            "used_bytes": total.value - available_bytes,
            "free_bytes": min(total.value, free_bytes),
            "cached_bytes": cached_bytes,
            "swap_total_bytes": swap.xsu_total,
            "swap_free_bytes": swap.xsu_avail,
        }
    except (AttributeError, OSError, OverflowError, TypeError, ValueError):
        return _failure(metric, "system: memory counter query failed")
    return PollResult(value=value, metadata=_metadata(metric))


def _collect_darwin_process() -> PollResult:
    metric = SystemMetric.PROCESS
    try:
        import resource

        library = _darwin_library("/usr/lib/libproc.dylib")
        query = library.proc_pidinfo
        query.argtypes = [
            ctypes.c_int32,
            ctypes.c_int32,
            ctypes.c_uint64,
            ctypes.c_void_p,
            ctypes.c_int32,
        ]
        query.restype = ctypes.c_int32
        info = _DarwinProcTaskInfo()
        pid = os.getpid()
        if (
            query(pid, 4, 0, ctypes.byref(info), ctypes.sizeof(info))
            != ctypes.sizeof(info)
            or info.pti_threadnum <= 0
        ):
            raise OSError("proc_pidinfo")
        usage = resource.getrusage(resource.RUSAGE_SELF)
        value = {
            "pid": pid,
            "parent_pid": os.getppid(),
            "resident_bytes": info.pti_resident_size,
            "virtual_bytes": info.pti_virtual_size,
            "thread_count": info.pti_threadnum,
            "user_cpu_ms": _bounded_uint(round(usage.ru_utime * 1000), "user CPU"),
            "system_cpu_ms": _bounded_uint(round(usage.ru_stime * 1000), "system CPU"),
        }
    except (
        AttributeError,
        ImportError,
        OSError,
        OverflowError,
        TypeError,
        ValueError,
    ):
        return _failure(metric, "system: process counter query failed")
    return PollResult(value=value, metadata=_metadata(metric))


def _collect_darwin_network() -> PollResult:
    metric = SystemMetric.NETWORK
    head = ctypes.POINTER(_DarwinIfAddrs)()
    library: Any | None = None
    failed = False
    interfaces: list[dict[str, object]] = []
    rx_total = 0
    tx_total = 0
    try:
        library = _darwin_library("/usr/lib/libSystem.B.dylib")
        query = library.getifaddrs
        query.argtypes = [ctypes.POINTER(ctypes.POINTER(_DarwinIfAddrs))]
        query.restype = ctypes.c_int32
        if query(ctypes.byref(head)) != 0 or not head:
            raise OSError("getifaddrs")
        cursor = head
        scanned = 0
        names: set[str] = set()
        while cursor:
            scanned += 1
            if scanned > _MAX_INTERFACES * 8:
                raise _SystemDataError("interface list exceeds bound")
            entry = cursor.contents
            if (
                entry.ifa_addr
                and entry.ifa_addr.contents.sa_family == 18
                and entry.ifa_data
                and entry.ifa_name
            ):
                encoded_name = bytes(entry.ifa_name)
                name = encoded_name.decode("utf-8", errors="strict")
                if (
                    not name
                    or len(encoded_name) > _MAX_INTERFACE_NAME_BYTES
                    or name in names
                    or len(interfaces) >= _MAX_INTERFACES
                ):
                    raise _SystemDataError("invalid interface name")
                names.add(name)
                counters = ctypes.cast(
                    entry.ifa_data, ctypes.POINTER(_DarwinIfDataPrefix)
                ).contents
                rx_total = _checked_add(rx_total, int(counters.ifi_ibytes))
                tx_total = _checked_add(tx_total, int(counters.ifi_obytes))
                interfaces.append(
                    {
                        "name": name,
                        "rx_bytes": int(counters.ifi_ibytes),
                        "tx_bytes": int(counters.ifi_obytes),
                    }
                )
            cursor = entry.ifa_next
        if not interfaces:
            raise _SystemDataError("no network interfaces")
        interfaces.sort(key=lambda row: str(row["name"]))
    except (
        AttributeError,
        OSError,
        OverflowError,
        TypeError,
        UnicodeDecodeError,
        ValueError,
    ):
        failed = True
    finally:
        if library is not None and head:
            try:
                release = library.freeifaddrs
                release.argtypes = [ctypes.POINTER(_DarwinIfAddrs)]
                release.restype = None
                release(head)
            except (AttributeError, OSError, TypeError):
                failed = True
    if failed:
        return _failure(metric, "system: network counter query failed")
    return PollResult(
        value={
            "interface_count": len(interfaces),
            "rx_bytes": rx_total,
            "tx_bytes": tx_total,
            "interfaces": interfaces,
        },
        metadata=_metadata(metric),
    )


def collect_system_metric(
    spec: SystemSpec,
    *,
    read_file: SystemFileRead = run_file_read,
) -> PollResult:
    """Collect one bounded system snapshot through the total parser path."""

    source = "avui.data.collect_system_metric"
    if not isinstance(spec, SystemSpec):
        raise _system_argument(
            "system collection requires a SystemSpec",
            "spec",
            source,
        )
    if not callable(read_file):
        raise _system_argument(
            "system file reader must be callable",
            "read_file",
            source,
            context={"metric": spec.metric.value},
        )
    if sys.platform == "win32":
        if spec.metric is SystemMetric.CPU:
            return _collect_windows_cpu()
        if spec.metric is SystemMetric.MEMORY:
            return _collect_windows_memory()
        if spec.metric is SystemMetric.PROCESS:
            return _collect_windows_process()
        if spec.metric is SystemMetric.FILESYSTEM:
            return _collect_windows_filesystem(spec)
        if spec.metric is SystemMetric.NETWORK:
            return _collect_windows_network()
        return _failure(
            spec.metric,
            "system: legacy Linux metric is unavailable on Windows",
        )
    if sys.platform == "darwin":
        if spec.metric is SystemMetric.CPU:
            return _collect_darwin_cpu()
        if spec.metric is SystemMetric.MEMORY:
            return _collect_darwin_memory()
        if spec.metric is SystemMetric.PROCESS:
            return _collect_darwin_process()
        if spec.metric is SystemMetric.FILESYSTEM:
            return _collect_filesystem(spec)
        if spec.metric is SystemMetric.NETWORK:
            return _collect_darwin_network()
        return _failure(
            spec.metric,
            "system: legacy Linux metric is unavailable on macOS",
        )
    if spec.metric is SystemMetric.FILESYSTEM:
        return _collect_filesystem(spec)
    if sys.platform != "linux":
        return _failure(
            spec.metric,
            f"system: {spec.metric.value} counters are unavailable on this platform",
        )
    if spec.metric is SystemMetric.CPU:
        return _collect_linux_cpu(read_file)
    if spec.metric is SystemMetric.MEMORY:
        return _collect_linux_memory(read_file)
    if spec.metric is SystemMetric.PROCESS:
        return _collect_linux_process(read_file)
    if spec.metric is SystemMetric.NETWORK:
        return _collect_linux_network(read_file)
    if spec.metric is SystemMetric.MEMINFO:
        poll = _read_result(spec.metric, _meminfo_spec(), read_file)
        if not poll.ok:
            return poll
        if not isinstance(poll.value, list) or not all(
            isinstance(record, dict) for record in poll.value
        ):
            return _failure(
                spec.metric,
                "system: malformed /proc/meminfo parser result",
            )
        metadata = {
            "metric": spec.metric.value,
            "bytes": poll.metadata.get("bytes", 0),
            "records": len(poll.value),
        }
        return PollResult(
            value=poll.value,
            malformed=poll.malformed,
            degraded=poll.degraded,
            error=poll.error,
            metadata=metadata,
        )

    poll = _read_result(spec.metric, _loadavg_spec(), read_file)
    if not poll.ok:
        return poll
    try:
        if (
            not isinstance(poll.value, list)
            or len(poll.value) != 1
            or not isinstance(poll.value[0], dict)
        ):
            raise _SystemDataError("invalid record count")
        record = poll.value[0]
        run = record.get("run")
        if not isinstance(run, str) or run.count("/") != 1:
            raise _SystemDataError("invalid runnable field")
        runnable_text, threads_text = run.split("/", 1)
        runnable = _decimal(runnable_text, "runnable")
        threads = _decimal(threads_text, "threads")
        if runnable > threads:
            raise _SystemDataError("runnable exceeds threads")
        value = {
            "load1": _load(record.get("load1"), "load1"),
            "load5": _load(record.get("load5"), "load5"),
            "load15": _load(record.get("load15"), "load15"),
            "runnable": runnable,
            "threads": threads,
            "last_pid": _decimal(record.get("last_pid"), "last_pid"),
        }
    except (OverflowError, ValueError):
        return _failure(spec.metric, "system: malformed /proc/loadavg")
    return PollResult(
        value=value,
        metadata={
            "metric": spec.metric.value,
            "bytes": poll.metadata.get("bytes", 0),
        },
    )


class SystemProvider(Provider):
    """Pull/replace access to bounded native system snapshots."""

    def __init__(
        self,
        config: ProviderConfig,
        spec: SystemSpec = SystemSpec(),
        *,
        read_file: SystemFileRead = run_file_read,
    ) -> None:
        source = "avui.data.SystemProvider"
        if not isinstance(config, ProviderConfig):
            raise _system_argument(
                "system provider requires a ProviderConfig",
                "config",
                source,
            )
        if not isinstance(spec, SystemSpec):
            raise _system_argument(
                "system provider requires a SystemSpec",
                "spec",
                source,
                context={"provider_id": config.id},
            )
        if not callable(read_file):
            raise _system_argument(
                "system provider file reader must be callable",
                "read_file",
                source,
                context={"provider_id": config.id, "metric": spec.metric.value},
            )
        super().__init__(
            replace(
                config,
                mode=ProviderMode.PULL,
                coalesce=CoalesceMode.LATEST_VALUE,
                default_merge="replace",
            )
        )
        self._spec = spec
        self._read_file = read_file

    @property
    def system_spec(self) -> SystemSpec:
        return self._spec

    def poll(self) -> PollResult:
        return collect_system_metric(self._spec, read_file=self._read_file)


__all__ = [
    "CPU_STAT_PATH",
    "LOADAVG_PATH",
    "MAX_SYSTEM_FILE_BYTES",
    "MEMINFO_PATH",
    "NETWORK_DEV_PATH",
    "PROCESS_STATUS_PATH",
    "SystemFileRead",
    "SystemMetric",
    "SystemProvider",
    "SystemSpec",
    "collect_system_metric",
]
