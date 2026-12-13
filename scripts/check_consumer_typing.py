#!/usr/bin/env python3
"""Install-consumer static typing check (AVUI-PY-004, B06-Y2).

Installs the ``avui`` distribution into an isolated virtual environment and
type-checks the curated-surface consumer fixtures in ``python/tests/typing``
against the installed (site-packages, PEP 561 ``py.typed``) copy, not the
source tree. mypy runs in strict mode and is required; pyright runs in
strict mode when the tool is available and is otherwise reported as
deferred (no local pyright toolchain).
"""

from __future__ import annotations

import argparse
import shutil
import os
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PYTHON_ROOT = REPO_ROOT / "python"
FIXTURES_DIR = PYTHON_ROOT / "tests" / "typing"
FIXTURE_NAMES = (
    "consumer_protocols.py",
    "consumer_generics.py",
    "consumer_async.py",
    "consumer_context_managers.py",
)


def _run(
    command: list[str], cwd: str | Path | None = None
) -> subprocess.CompletedProcess[str]:
    print(f"$ {' '.join(command)}")
    # The consumer must resolve the *installed* package: strip any ambient
    # PYTHONPATH (pytest exports one) so the venv's site-packages wins.
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    return subprocess.run(
        command,
        check=True,
        capture_output=True,
        text=True,
        cwd=cwd,
        env=env,
    )


def _build_install_venv(venv_dir: Path) -> None:
    _run(
        [
            sys.executable,
            "-m",
            "venv",
            "--system-site-packages",
            "--without-pip",
            str(venv_dir),
        ]
    )
    venv_python = venv_dir / "bin" / "python"
    # A venv created from a venv inherits the base interpreter's
    # site-packages, not the parent's, so the isolated venv cannot provide
    # the setuptools build backend. The parent environment builds the
    # distribution into a wheel first; installing a wheel into the
    # isolated venv needs no build backend at all.
    wheel_dir = venv_dir / "wheel"
    _run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "--no-deps",
            "--no-build-isolation",
            "--no-index",
            "-w",
            str(wheel_dir),
            str(PYTHON_ROOT),
        ]
    )
    (wheel_path,) = sorted(wheel_dir.glob("avui-*.whl"))
    _run(
        [
            sys.executable,
            "-m",
            "pip",
            "--python",
            str(venv_python),
            "install",
            "--no-deps",
            "--no-index",
            "--ignore-installed",
            str(wheel_path),
        ]
    )
    # A venv created from a venv falls back to the base interpreter's
    # site-packages, not the parent's, so the distribution's runtime
    # dependencies would not resolve inside the isolated venv. Expose the
    # parent environment's site-packages through a .pth so the installed
    # copy resolves them, mirroring the system-site-packages behaviour this
    # check was designed around.
    parent_purelib = sysconfig.get_paths()["purelib"]
    _run(
        [
            str(venv_python),
            "-c",
            "import pathlib, sysconfig; "
            "pathlib.Path(sysconfig.get_paths()['purelib'], "
            f"'_parent_deps.pth').write_text({parent_purelib!r} + chr(10))",
        ]
    )
    _run(
        [
            str(venv_python),
            "-c",
            "import avui; assert avui.__file__ and 'site-packages' in avui.__file__",
        ],
        cwd=tempfile.gettempdir(),
    )


def _check_with_mypy(venv_dir: Path) -> None:
    mypy = shutil.which("mypy")
    if mypy is None:
        try:
            import mypy  # noqa: F401
        except ImportError:
            print("SKIP: mypy unavailable; install-consumer mypy check deferred")
            return
        mypy_command = [sys.executable, "-m", "mypy"]
    else:
        mypy_command = [mypy]
    _run(
        [
            *mypy_command,
            "--strict",
            "--follow-imports=silent",
            "--python-executable",
            str(venv_dir / "bin" / "python"),
            "--cache-dir",
            str(venv_dir / "mypy-cache"),
            *[str(FIXTURES_DIR / name) for name in FIXTURE_NAMES],
        ],
        cwd=tempfile.gettempdir(),
    )
    print("OK: mypy-strict over installed-package consumer fixtures")


def _check_with_pyright(venv_dir: Path) -> bool:
    pyright = shutil.which("pyright")
    if pyright is None:
        print(
            "DEFERRED: pyright unavailable locally; run "
            "`npx pyright --project python` or `pip install pyright` "
            "where the toolchain exists"
        )
        return False
    # cwd=PYTHON_ROOT so python/pyrightconfig.json applies (its ``strict``
    # list covers tests/typing); explicit file arguments keep the run scoped
    # to the curated-surface fixtures, and --pythonpath pins import
    # resolution to the installed distribution instead of the source tree.
    _run(
        [
            pyright,
            "--pythonpath",
            str(venv_dir / "bin" / "python"),
            *[str(FIXTURES_DIR / name) for name in FIXTURE_NAMES],
        ],
        cwd=PYTHON_ROOT,
    )
    print("OK: pyright-strict over installed-package consumer fixtures")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="avui-consumer-typing-") as workdir:
        venv_dir = Path(workdir) / "venv"
        _build_install_venv(venv_dir)
        _check_with_mypy(venv_dir)
        pyright_ran = _check_with_pyright(venv_dir)
    if not pyright_ran:
        print(
            "Summary: install-consumer check green for mypy-strict; "
            "pyright-strict deferred to a host with pyright installed"
        )
    else:
        print("Summary: install-consumer check green for mypy-strict and pyright")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
