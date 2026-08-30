"""Single-threaded POSIX launcher for an isolated AVUI worker process."""

from __future__ import annotations

import ctypes
import os
import signal
import sys

from .worker_process import WORKER_CWD_ENV, WORKER_PARENT_PID_ENV


_PR_SET_PDEATHSIG = 1


def _arm_linux_parent_death(parent_pid: int) -> None:
    if not sys.platform.startswith("linux"):
        return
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
    if prctl(_PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_PDEATHSIG) failed")
    if os.getppid() != parent_pid:
        os.kill(os.getpid(), signal.SIGKILL)


def main() -> int:
    if len(sys.argv) < 2:
        return 126
    try:
        parent_pid = int(os.environ[WORKER_PARENT_PID_ENV])
        if parent_pid <= 0:
            return 126
        _arm_linux_parent_death(parent_pid)
        cwd = os.environ.get(WORKER_CWD_ENV, "")
        if cwd:
            os.chdir(cwd)
        os.execvpe(sys.argv[1], sys.argv[1:], os.environ)
    except (KeyError, OSError, ValueError):
        return 126
    return 126


if __name__ == "__main__":
    raise SystemExit(main())
