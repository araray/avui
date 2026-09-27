"""Subprocess invocation of the two real AVUI CLI executables.

Every scenario in this pack drives the ratified command surface end to end:
the Python realization through its installed console script and the C++
realization through the locally built integrated runner. Invocations are
time-boxed, run with an isolated state directory (crash reports never reach
the user's real state tree), a fixed environment, and no terminal attached
(stdin is closed, stdout/stderr are pipes), which is exactly the posture the
"no terminal acquisition for tooling" assertions observe.
"""

from __future__ import annotations

import os
import shutil
import subprocess  # nosec - fixed local executables, no shell
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

REPO_ROOT = Path(__file__).resolve().parents[3]
DEADLINE = "deadline-exceeded"

DEFAULT_TIMEOUT_S = 60
_HANG_PROBE_TIMEOUT_S = 5


@dataclass(frozen=True)
class Invocation:
    """One time-boxed CLI invocation and its captured observable."""

    exit_code: int | str
    stdout: bytes
    stderr: bytes
    timed_out: bool

    @property
    def text(self) -> str:
        return self.stdout.decode("utf-8", "replace")

    @property
    def error_text(self) -> str:
        return self.stderr.decode("utf-8", "replace")

    @property
    def has_ansi_escape(self) -> bool:
        return b"\x1b" in self.stdout or b"\x1b" in self.stderr


def python_cli() -> str:
    """Resolve the Python realization's console script."""

    override = os.environ.get("AVUI_ACCEPTANCE_PYTHON_CLI")
    if override:
        return override
    venv = Path("/av/venvs/avui-b07-s4/bin/avui")
    if venv.is_file():
        return str(venv)
    discovered = shutil.which("avui")
    if discovered:
        return discovered
    raise RuntimeError(
        "no avui console script found; set AVUI_ACCEPTANCE_PYTHON_CLI",
    )


def cpp_cli() -> str:
    """Resolve the C++ realization's locally built integrated runner."""

    override = os.environ.get("AVUI_ACCEPTANCE_CPP_CLI")
    if override:
        return override
    # Prefer the most recently built runner: stale build trees from earlier
    # eras must not shadow a fresh one (alphabetical order would pick the
    # oldest ``build/`` directory first).
    candidates = [
        candidate
        for pattern in ("build*/cpp*/*/avui-run", "build*/cpp*/avui-run")
        for candidate in REPO_ROOT.glob(pattern)
        if candidate.is_file()
    ]
    if candidates:
        return str(max(candidates, key=lambda path: path.stat().st_mtime))
    raise RuntimeError(
        "no built avui-run runner found; build it or set "
        "AVUI_ACCEPTANCE_CPP_CLI",
    )


def cpp_cli_available() -> bool:
    """True when a native runner can be resolved for cross-runtime rows."""

    try:
        cpp_cli()
    except RuntimeError:
        return False
    return True


def _base_env(state_dir: Path) -> dict[str, str]:
    environment = dict(os.environ)
    environment["XDG_STATE_HOME"] = str(state_dir)
    # The tooling posture must not depend on a terminal being attached.
    environment.pop("TERM", None)
    environment.pop("COLORTERM", None)
    environment.pop("NO_COLOR", None)
    environment.pop("CLICOLOR_FORCE", None)
    for name in (
        "AVUI_ACCEPTANCE_PYTHON_CLI",
        "AVUI_ACCEPTANCE_CPP_CLI",
    ):
        environment.pop(name, None)
    return environment


def invoke(
    argv: list[str],
    *,
    cwd: Path,
    state_dir: Path,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    env_extra: Mapping[str, str] | None = None,
) -> Invocation:
    """Run one CLI invocation time-boxed; a deadline is an observable."""

    environment = _base_env(state_dir)
    if env_extra:
        environment.update(env_extra)
    try:
        completed = subprocess.run(  # nosec - argv list, no shell
            argv,
            cwd=str(cwd),
            env=environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as expired:
        stdout = expired.stdout or b""
        stderr = expired.stderr or b""
        return Invocation(
            exit_code=DEADLINE,
            stdout=stdout if isinstance(stdout, bytes) else b"",
            stderr=stderr if isinstance(stderr, bytes) else b"",
            timed_out=True,
        )
    return Invocation(
        exit_code=completed.returncode,
        stdout=completed.stdout,
        stderr=completed.stderr,
        timed_out=False,
    )


def hang_probe(
    argv: list[str],
    *,
    cwd: Path,
    state_dir: Path,
) -> Invocation:
    """Invoke with the short deadline reserved for known-hang fixtures."""

    return invoke(
        argv,
        cwd=cwd,
        state_dir=state_dir,
        timeout_s=_HANG_PROBE_TIMEOUT_S,
    )


__all__ = [
    "DEADLINE",
    "Invocation",
    "cpp_cli",
    "hang_probe",
    "invoke",
    "python_cli",
]
