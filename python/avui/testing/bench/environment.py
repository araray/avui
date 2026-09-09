"""Exact environment identity for benchmark records (AVUI-TEST-038).

Every record carries the hardware, OS/kernel, CPU/RAM, toolchain, harness
version, and commit under test. All strings are bounded; nothing here may
read or mutate ambient process state beyond read-only system introspection.
"""

from __future__ import annotations

import datetime as _datetime
import os
import platform
import subprocess
from typing import Any

HARNESS_NAME = "avui-bench"
HARNESS_VERSION = "avui.bench/v1"

_MAX_TEXT = 256


def _bounded(value: object) -> str:
    text = str(value)
    return text[:_MAX_TEXT]


def _cpu_model() -> str:
    try:
        with open("/proc/cpuinfo", encoding="ascii", errors="replace") as handle:
            for line in handle:
                if line.startswith("model name") and ":" in line:
                    return _bounded(line.split(":", 1)[1].strip())
    except OSError:
        pass
    return "unavailable"


def _ram_total_mb() -> str:
    try:
        with open("/proc/meminfo", encoding="ascii", errors="replace") as handle:
            for line in handle:
                if line.startswith("MemTotal:"):
                    fields = line.split()
                    if len(fields) >= 2 and fields[1] == "kB":
                        return str(int(fields[1]) // 1024) + " MiB"
    except (OSError, ValueError):
        pass
    return "unavailable"


def git_commit() -> tuple[str, bool]:
    """Return ``(commit, dirty)``; unknown commits are reported honestly."""

    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout.strip()
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return "unavailable", False
    return _bounded(commit), bool(status.strip())


def python_runtime() -> dict[str, str]:
    return {
        "kind": "python",
        "implementation": _bounded(platform.python_implementation()),
        "version": _bounded(platform.python_version()),
        "flags": "interpreted",
    }


def cpp_runtime(compiler: str, version: str, flags: str) -> dict[str, str]:
    return {
        "kind": "cpp",
        "compiler": _bounded(compiler),
        "version": _bounded(version),
        "flags": _bounded(flags),
    }


def collect_environment(
    *,
    runtime: dict[str, str],
    commit: tuple[str, bool] | None = None,
    timestamp_utc: str | None = None,
) -> dict[str, Any]:
    """Assemble the exact, bounded environment block of one record."""

    if commit is None:
        commit = git_commit()
    if timestamp_utc is None:
        timestamp_utc = (
            _datetime.datetime.now(_datetime.timezone.utc)
            .replace(microsecond=0)
            .isoformat()
            .replace("+00:00", "Z")
        )
    return {
        "harness": {"name": HARNESS_NAME, "version": HARNESS_VERSION},
        "commit": commit[0],
        "commit_dirty": commit[1],
        "generated_utc": _bounded(timestamp_utc),
        "host": {
            "hostname": _bounded(platform.node() or "unavailable"),
            "machine": _bounded(platform.machine()),
            "cpu_model": _cpu_model(),
            "cpu_count": os.cpu_count() or 0,
            "kernel": _bounded(platform.release()),
            "ram_total": _ram_total_mb(),
        },
        "os": {
            "system": _bounded(platform.system()),
            "release": _bounded(platform.version()),
        },
        "runtime": {key: _bounded(value) for key, value in sorted(runtime.items())},
        "terminal_profile": "headless",
    }


__all__ = [
    "HARNESS_NAME",
    "HARNESS_VERSION",
    "collect_environment",
    "cpp_runtime",
    "git_commit",
    "python_runtime",
]
