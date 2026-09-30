"""Resource samplers for the soak harness (AVUI-TEST-007 evidence).

Each sampler reports what the current platform can actually observe. A field
that cannot be measured is ``None`` and :func:`sampling_capabilities` records
that fact in the result document, so the evidence never claims an unobserved
resource. No sampler retains data beyond one bounded sample.
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading

try:  # POSIX rusage; the sampler reports None where unobservable.
    import resource
except ImportError:  # pragma: no cover - Windows
    resource = None
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ResourceSample:
    """One bounded point-in-time resource observation."""

    rss_kib: int | None
    ru_maxrss_kib: int | None
    fd_count: int | None
    os_thread_count: int | None
    python_thread_count: int
    asyncio_task_count: int | None
    child_processes: int | None
    child_zombies: int | None


def _proc_status_kib(path: str, field: bytes) -> int | None:
    try:
        with open(path, "rb") as handle:
            for line in handle:
                if line.startswith(field):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        return int(parts[1])
                    return None
    except OSError:
        return None
    return None


def _rss_kib() -> int | None:
    if os.name == "nt":
        # Windows: the working set of this process (psapi), in KiB.
        import ctypes

        class _MemoryCounters(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong),
                ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = _MemoryCounters()
        counters.cb = ctypes.sizeof(_MemoryCounters)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        psapi.GetProcessMemoryInfo.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_MemoryCounters),
            ctypes.c_ulong,
        ]
        psapi.GetProcessMemoryInfo.restype = ctypes.c_int
        handle = kernel32.GetCurrentProcess()
        if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            return int(counters.WorkingSetSize // 1024)
        return None
    return _proc_status_kib("/proc/self/status", b"VmRSS:")


def _os_thread_count() -> int | None:
    return _proc_status_kib("/proc/self/status", b"Threads:")


def _fd_count() -> int | None:
    try:
        return len(os.listdir("/proc/self/fd"))
    except OSError:
        return None


def _windows_child_processes() -> tuple[int, int] | None:
    """(live, zombie) direct children on Windows via the process snapshot.

    Windows has no zombie state: exited children vanish from the snapshot
    once reaped, so the zombie count is structurally zero.
    """
    import ctypes
    from ctypes import wintypes

    class _Entry(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(wintypes.ULONG)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    TH32CS_SNAPPROCESS = 0x2
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Entry)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Entry)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot in (None, wintypes.HANDLE(-1)):
        return None
    try:
        entry = _Entry()
        entry.dwSize = ctypes.sizeof(_Entry)
        self_pid = os.getpid()
        live = 0
        have = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while have:
            if entry.th32ParentProcessID == self_pid:
                live += 1
            entry = _Entry()
            entry.dwSize = ctypes.sizeof(_Entry)
            have = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        return live, 0
    finally:
        kernel32.CloseHandle(snapshot)


def _child_processes() -> tuple[int, int] | None:
    """Return (live, zombie) direct child counts, or None when unobservable."""

    if os.name == "nt":
        return _windows_child_processes()
    try:
        self_pid = os.getpid()
        live = 0
        zombies = 0
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            try:
                with open(f"/proc/{entry}/stat", "rb") as handle:
                    stat = handle.read()
            except OSError:
                continue
            close = stat.rfind(b")")
            if close < 0:
                continue
            fields = stat[close + 2 :].split()
            if len(fields) < 3:
                continue
            if fields[1] != str(self_pid).encode():
                continue
            state = fields[0]
            if state == b"Z":
                zombies += 1
            else:
                live += 1
        return live, zombies
    except OSError:
        return None


def _ru_maxrss_kib() -> int | None:
    try:
        if resource is None:
            return None
        return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    except (OSError, ValueError):  # pragma: no cover - platform dependent
        return None


def sampling_capabilities() -> dict[str, bool]:
    """Report which resource samplers work on this platform."""

    probe = sample_resources(None)
    return {
        "rss": probe.rss_kib is not None,
        "ru_maxrss": probe.ru_maxrss_kib is not None,
        "fd_count": probe.fd_count is not None,
        "os_thread_count": probe.os_thread_count is not None,
        "asyncio_task_count": probe.asyncio_task_count is not None,
        "child_processes": probe.child_processes is not None,
    }


def sample_resources(loop: asyncio.AbstractEventLoop | None) -> ResourceSample:
    """Take one bounded resource sample of the current process."""

    children = _child_processes()
    task_count: int | None = None
    if loop is not None and not loop.is_closed():
        try:
            task_count = len(asyncio.all_tasks(loop))
        except RuntimeError:  # pragma: no cover - loop shutting down
            task_count = None
    live_children: int | None = None
    zombie_children: int | None = None
    if children is not None:
        live_children, zombie_children = children
    return ResourceSample(
        rss_kib=_rss_kib(),
        ru_maxrss_kib=_ru_maxrss_kib(),
        fd_count=_fd_count(),
        os_thread_count=_os_thread_count(),
        python_thread_count=threading.active_count(),
        asyncio_task_count=task_count,
        child_processes=live_children,
        child_zombies=zombie_children,
    )


def process_environment() -> dict[str, object]:
    """Bounded environment description recorded with every result."""

    sample = sample_resources(None)
    environment: dict[str, object] = {
        "platform": os.name,
        "pid": os.getpid(),
        "cpu_count": os.cpu_count(),
        "capabilities": sampling_capabilities(),
        "python_thread_count_baseline": sample.python_thread_count,
    }
    uname = os.uname() if hasattr(os, "uname") else None
    if uname is not None:
        environment["os_sysname"] = uname.sysname
        environment["os_release"] = uname.release
        environment["machine"] = uname.machine
    return environment


def executable_path() -> str:
    """Return the current interpreter path for subprocess fixtures."""

    return sys.executable


__all__ = [
    "ResourceSample",
    "process_environment",
    "sample_resources",
    "sampling_capabilities",
]
