"""Local execution harness for the AC-16 ABI/bindings scenario pack (B07-S9).

Everything here is environment plumbing only: locating the worktree, probing
the binding toolchains honestly, ensuring the native build tree exists with
the host's proven CMake incantation (``env -u LD_LIBRARY_PATH
/usr/bin/cmake`` — the session ``LD_LIBRARY_PATH`` breaks CMake module lookup
and the bare ``cmake`` on PATH is a broken 4.0.3), running the B05-owned
scripts verbatim, and scanning ``/proc`` for leaked child processes. No ABI
behavior is reimplemented: every scenario drives the existing B05 fixtures.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

PACK_ROOT = Path(__file__).resolve().parent
REPO_ROOT = PACK_ROOT.parents[2]
NATIVE_BUILD_DIR = REPO_ROOT / "build-s9"


def native_build_ready() -> bool:
    """True when the C ABI archives from a previous build are present."""

    return all(
        (NATIVE_BUILD_DIR / "cpp" / f"lib{target}.a").is_file()
        for target in (
            "avui_core",
            "avui_config",
            "avui_terminal",
            "avui_adapters",
            "avui_c",
        )
    )
HOST_CHILD_BUILD_DIR = REPO_ROOT / "build-s9-hostchild"

# The session LD_LIBRARY_PATH breaks this host's CMake module lookup; the
# bare `cmake` first on PATH (4.0.3, /usr/local) is broken. The proven local
# recipe is /usr/bin/cmake (3.22.1) with LD_LIBRARY_PATH unset. A "CMAKE_ROOT"
# stderr line it prints is cosmetic noise; success is judged by the exit code.
CMAKE = "/usr/bin/cmake"

_MAX_LOG_BYTES = 12_000


@dataclass(frozen=True)
class ToolchainProbe:
    """One honestly recorded binding-toolchain probe."""

    name: str
    available: bool
    version: str
    evidence: str


def run(
    command: list[str],
    *,
    cwd: Path | str | None = None,
    env: dict[str, str] | None = None,
    timeout: float = 1800.0,
) -> subprocess.CompletedProcess[str]:
    """Run one subprocess with a bounded wall-clock timeout."""

    return subprocess.run(
        [str(part) for part in command],
        cwd=None if cwd is None else str(cwd),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def clean_cmake_env() -> dict[str, str]:
    """Environment for CMake on this host: LD_LIBRARY_PATH stripped."""

    environment = dict(os.environ)
    environment.pop("LD_LIBRARY_PATH", None)
    return environment


def ensure_native_build() -> dict[str, Any]:
    """Ensure build-s9 exists (configure + core/adapters targets).

    Reuses the standard CMake superproject. The adapters archive is needed
    by the pure-Go host child; tests/examples are not required here.
    """

    targets = ["avui_core", "avui_config", "avui_terminal", "avui_adapters", "avui_c"]
    wanted = [NATIVE_BUILD_DIR / "cpp" / f"lib{t}.a" for t in targets]
    generated = NATIVE_BUILD_DIR / "cpp" / "generated"
    if all(path.is_file() for path in wanted) and generated.is_dir():
        return {"configured": True, "built": True, "reused": True}
    environment = clean_cmake_env()
    configure = run(
        [
            CMAKE,
            "-S",
            REPO_ROOT,
            "-B",
            NATIVE_BUILD_DIR,
            "-DCMAKE_BUILD_TYPE=Debug",
            "-DAVUI_BUILD_ADAPTERS=ON",
        ],
        env=environment,
    )
    if configure.returncode != 0:
        return {
            "configured": False,
            "built": False,
            "stderr_tail": _tail(configure.stderr or configure.stdout),
        }
    build = run(
        [CMAKE, "--build", NATIVE_BUILD_DIR, "-j", str(os.cpu_count() or 2), "--target", *targets],
        env=environment,
        timeout=3600.0,
    )
    return {
        "configured": True,
        "built": build.returncode == 0 and all(path.is_file() for path in wanted),
        "stderr_tail": _tail(build.stderr or build.stdout),
    }


@lru_cache(maxsize=1)
def probe_toolchains() -> dict[str, ToolchainProbe]:
    """Probe every binding toolchain and record presence/absence honestly."""

    probes: dict[str, ToolchainProbe] = {}
    for name, version_flag in (
        ("cargo", ["--version"]),
        ("go", ["version"]),
        ("dotnet", ["--version"]),
        ("swift", ["--version"]),
    ):
        from shutil import which

        path = which(name)
        if path is None:
            probes[name] = ToolchainProbe(
                name=name,
                available=False,
                version="toolchain-absent",
                evidence=f"{name}: not found on PATH (shutil.which)",
            )
            continue
        result = run([path, *version_flag], timeout=60.0)
        first_line = (result.stdout or result.stderr).strip().splitlines()
        version = first_line[0] if first_line else ""
        probes[name] = ToolchainProbe(
            name=name,
            available=result.returncode == 0 and bool(version),
            version=version[:200] if result.returncode == 0 else f"exit-{result.returncode}",
            evidence=(
                f"{name} -> {path}: {version[:200]}"
                if result.returncode == 0
                else f"{name} -> {path}: exit {result.returncode}; "
                + _tail(result.stderr or result.stdout, 400)
            ),
        )
    # g++/gcc compile the standalone recipes and the pure-C consumer.
    for name in ("g++", "gcc"):
        result = run([name, "--version"], timeout=60.0)
        first_line = (result.stdout or "").strip().splitlines()
        probes[name] = ToolchainProbe(
            name=name,
            available=result.returncode == 0 and bool(first_line),
            version=first_line[0] if first_line else f"exit-{result.returncode}",
            evidence=f"{name}: {first_line[0] if first_line else 'unavailable'}",
        )
    return probes


def _tail(text: str, limit: int = _MAX_LOG_BYTES) -> str:
    """A bounded tail of a log for evidence artifacts."""

    cleaned = text or ""
    if len(cleaned) > limit:
        cleaned = f"...[truncated {len(cleaned) - limit} chars]...\n" + cleaned[-limit:]
    return cleaned


def bounded_log(result: subprocess.CompletedProcess[str]) -> str:
    """Bounded combined command log for an evidence artifact."""

    command = " ".join(str(part) for part in result.args)
    return (
        f"$ {command}\n--- stdout ---\n{_tail(result.stdout)}\n"
        f"--- stderr ---\n{_tail(result.stderr)}\n--- exit {result.returncode} ---\n"
    )


def count_process(name: str) -> int:
    """Count live processes whose comm equals ``name`` (bounded /proc scan)."""

    matches = 0
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            comm = (entry / "comm").read_text().strip()
        except OSError:
            continue
        if comm == name:
            matches += 1
    return matches


_GTEST_PASSED = re.compile(r"\[\s+PASSED\s+\]\s+(\d+) tests")


def gtest_passed_count(output: str) -> int | None:
    """Parse the gtest summary's passed-test count, if present."""

    match = _GTEST_PASSED.search(output)
    return int(match.group(1)) if match else None


def go_package_cache_env() -> dict[str, str]:
    """Environment for Go runs: keep the shared module/build cache."""

    environment = dict(os.environ)
    environment.pop("LD_LIBRARY_PATH", None)
    return environment


def make_cmake_shim(directory: Path) -> Path:
    """Create a PATH shim so B05 scripts' bare `cmake` resolves to 3.22.1.

    The dotnet native-build script invokes bare ``cmake``; on this host the
    first ``cmake`` on PATH is broken. The shim execs the working one with
    LD_LIBRARY_PATH stripped, without editing the B05-owned script.
    """

    directory.mkdir(parents=True, exist_ok=True)
    shim = directory / "cmake"
    shim.write_text(
        "#!/bin/sh\nexec env -u LD_LIBRARY_PATH /usr/bin/cmake \"$@\"\n",
        encoding="utf-8",
    )
    shim.chmod(0o755)
    return directory


__all__ = [
    "CMAKE",
    "HOST_CHILD_BUILD_DIR",
    "NATIVE_BUILD_DIR",
    "PACK_ROOT",
    "REPO_ROOT",
    "ToolchainProbe",
    "bounded_log",
    "clean_cmake_env",
    "count_process",
    "ensure_native_build",
    "go_package_cache_env",
    "gtest_passed_count",
    "make_cmake_shim",
    "probe_toolchains",
    "run",
]
