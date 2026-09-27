"""Shared support for the AC-22 (AC-PY) python-gates acceptance pack."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import venv as venv_module
from pathlib import Path
from typing import Any

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
PYTHON_ROOT = REPOSITORY_ROOT / "python"
DIST_DIR = PYTHON_ROOT / "dist"

CONSUMER_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "consumer_strict.py"


def console_script(name: str) -> str:
    """Resolve a console script installed in this interpreter's environment."""

    bin_dir = Path(sys.executable).parent
    candidate = bin_dir / name
    if candidate.is_file():
        return str(candidate)
    raise RuntimeError(f"console script {name!r} not found next to {sys.executable}")


def nested_venvs_supported() -> bool:
    """True when this host can create and drive fresh virtual environments.

    Some hosts wrap process execution in a way that poisons venv creation
    (bin/python resolves to the wrapper); the clean-install rows skip with
    this recorded reason there and run on hosts that support them.
    """

    import tempfile

    with tempfile.TemporaryDirectory(prefix="ac22-probe-") as root:
        try:
            venv_module.create(f"{root}/venv", with_pip=True)
        except OSError:
            # venv creation failing outright is an environment property we
            # report, not an error to propagate
            return False
        probe = Path(root) / "venv" / "bin" / "python"
        if not probe.is_file():
            return False
        # The symlink must not escape to an unrelated runtime binary.
        try:
            target = probe.resolve()
        except OSError:
            return False
        if "python" not in target.name:
            return False
        completed = subprocess.run(
            [str(probe), "-c", "import sys; print(sys.prefix)"],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if completed.returncode != 0:
            return False
        return root in completed.stdout.strip()


def run(
    argv: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: float = 900.0,
) -> dict[str, Any]:
    environment = dict(os.environ)
    environment.pop("LD_LIBRARY_PATH", None)
    if env:
        environment.update(env)
    completed = subprocess.run(
        argv,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=environment,
        check=False,
    )
    return {
        "argv": argv,
        "exit": completed.returncode,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
    }


def build_distributions() -> dict[str, Any]:
    """Build the sdist and wheel through the project's own script."""

    script = REPOSITORY_ROOT / "scripts" / "build_python_dists.sh"
    # The script shells out to `python3`; put this environment's interpreter
    # (>= 3.11 for tomllib) ahead of any older system default.
    result = run(
        ["bash", str(script)],
        cwd=REPOSITORY_ROOT,
        timeout=1800.0,
        env={"PATH": f"{Path(sys.executable).parent}:{os.environ.get('PATH', '')}"},
    )
    wheel = sorted(DIST_DIR.glob("avui-*.whl")) if DIST_DIR.is_dir() else []
    sdist = sorted(DIST_DIR.glob("avui-*.tar.gz")) if DIST_DIR.is_dir() else []
    return {
        "exit": result["exit"],
        "stdout_tail": result["stdout"][-2000:],
        "stderr_tail": result["stderr"][-2000:],
        "wheel": wheel[-1].name if wheel else "",
        "sdist": sdist[-1].name if sdist else "",
    }


def make_venv(path: Path) -> Path:
    venv_module.create(str(path), with_pip=True)
    return path / "bin" / "python"


def drive_workload(native: bool) -> dict[str, Any]:
    """One scripted headless workload through the sync or asyncio-native path."""

    from avui.app import Application
    from avui.backend import HeadlessBackend, HeadlessConfig
    from avui.core import Size
    from avui.runtime import VirtualClock
    from avui.widgets.label import Label

    observed: dict[str, Any] = {}
    if native:

        async def flow() -> dict[str, Any]:
            from avui.testing import HeadlessHarness

            harness = HeadlessHarness(
                Label("ac22 ready"), id="ac22-native", size=Size(40, 6)
            )
            await harness.start()
            await harness.wait_for_text("ac22 ready")
            text = harness.plain_text
            exit_code = await harness.stop(0)
            return {"frame": text, "exit": exit_code}

        observed.update(asyncio.run(flow()))
    else:
        backend = HeadlessBackend(HeadlessConfig(size=Size(40, 6)))
        clock = VirtualClock()
        app = Application(
            id="ac22-sync", backend=backend, clock=clock
        )
        app.set_root(Label("ac22 ready"))
        app.stop(0, reason="ac22 sync smoke")
        observed["exit"] = app.run()
        observed["frame"] = backend.plain_text()
    return observed


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
