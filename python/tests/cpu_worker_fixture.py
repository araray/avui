"""Stdlib-only importable callables used by CPU worker subprocess tests."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import signal
import sys
import threading
import time


def _descriptor_is_terminal(descriptor: int) -> bool:
    """True only for a real console: Windows os.isatty(NUL) is True."""
    import sys

    if sys.platform != "win32":
        return os.isatty(descriptor)
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=False)
    handle = kernel32.GetStdHandle((-10, -11, -12)[descriptor])
    mode = ctypes.c_uint(0)
    return bool(kernel32.GetConsoleMode(handle, ctypes.byref(mode)))



def inspect_environment(value: object) -> object:
    return {
        "backend_modules": sorted(
            name for name in sys.modules if name.startswith("avui.backend")
        ),
        "pid": os.getpid(),
        "stdio_isatty": [_descriptor_is_terminal(descriptor) for descriptor in (0, 1, 2)],
        "value": value,
    }


def wait_for_release(started_path: str, release_path: str) -> int:
    Path(started_path).write_text(str(os.getpid()), encoding="ascii")
    deadline = time.monotonic() + 10
    while not Path(release_path).exists():
        if time.monotonic() >= deadline:
            raise TimeoutError("CPU fixture release timed out")
        time.sleep(0.005)
    return os.getpid()


def ignore_termination(started_path: str) -> None:
    if os.name == "posix":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    Path(started_path).write_text(str(os.getpid()), encoding="ascii")
    while True:
        time.sleep(0.05)


def fail() -> None:
    raise ValueError("private CPU failure detail")


def return_unpicklable() -> object:
    return threading.Lock()


def return_unsupported() -> object:
    return complex(1, 2)


def return_bytes(size: int) -> bytes:
    return b"x" * size


def return_awaitable() -> object:
    async def selected() -> int:
        await asyncio.sleep(0)
        return 1

    return selected()
