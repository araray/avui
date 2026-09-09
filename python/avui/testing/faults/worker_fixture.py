"""Stdlib-only CPU-worker callables used by the fault-injection scenarios.

The runtime resolves CPU calls by qualified module path inside the worker
subprocess, so this module must never import AVUI (or anything beyond the
standard library). Keep every function small, pickling-safe, and
side-effect free.
"""

from __future__ import annotations

import os
import time
from pathlib import Path


def busy_wait(milliseconds: int) -> int:
    time.sleep(max(0, int(milliseconds)) / 1000.0)
    return os.getpid()


def wait_for_release(started_path: str, release_path: str) -> int:
    """Block until the harness creates ``release_path``; bounded at 10 s."""

    Path(started_path).write_text(str(os.getpid()), encoding="ascii")
    deadline = time.monotonic() + 10.0
    while not Path(release_path).exists():
        if time.monotonic() >= deadline:
            raise TimeoutError("fault-harness CPU fixture release timed out")
        time.sleep(0.005)
    return os.getpid()


def fail() -> int:
    raise ValueError("private CPU failure detail (fault-injected)")


__all__ = ["busy_wait", "fail", "wait_for_release"]
