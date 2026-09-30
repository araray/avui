"""Tracked paths must be creatable on every supported product platform.

The Windows clone broke once because a fuzz seed was named ``nul.bin`` —
``NUL`` is a reserved DOS device name, so git refused the whole checkout
(``error: invalid path``). This test walks the tracked tree and fails on
any path no Win32 filesystem can hold, so the class of defect is caught
locally long before it reaches a Windows host (AVUI-PORT-001, ADR-0012:
Windows is in V1 scope and its execution proof is pending).
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]

# Win32 reserves these device names as bare names and as `name.ext` forms
# (the stem before the first dot is the device). Case-insensitive.
_RESERVED = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}
_ILLEGAL = re.compile(r'[<>:"|?*\x00-\x1f]')


def _invalid_reason(path: str) -> str | None:
    for part in path.split("/"):
        if not part:
            continue
        if _ILLEGAL.search(part):
            return f"illegal character in segment {part!r}"
        stripped = part.rstrip(" .")
        if stripped != part:
            return f"trailing dot/space in segment {part!r}"
        stem = stripped.split(".")[0].lower()
        if stem in _RESERVED:
            return f"reserved Win32 device name in segment {part!r}"
    return None


def _tracked_files() -> list[str]:
    completed = subprocess.run(
        ["git", "-C", str(_REPO_ROOT), "ls-files", "-z"],
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        pytest.skip("git is unavailable or the tree is not a checkout")
    return [name for name in completed.stdout.split("\0") if name]


def test_tracked_paths_are_creatable_on_windows() -> None:
    offenders = [
        f"{name} ({reason})"
        for name in _tracked_files()
        if (reason := _invalid_reason(name)) is not None
    ]
    assert not offenders, (
        "tracked paths that no Win32 filesystem can hold (a single one "
        "breaks the entire Windows checkout): " + "; ".join(offenders)
    )
