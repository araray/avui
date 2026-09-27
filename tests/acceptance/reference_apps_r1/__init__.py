"""Shared helpers for the B07-R1 reference-application acceptance pack.

Locates the repository, the reference apps, their committed fixtures, and
— when a local native build exists — the C++ reference executables and
the `avui-run` runner, so the pack can assert cross-runtime parity where
the environment provides both runtimes and degrade to Python-only
otherwise (with an explicit, visible skip reason).
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
REFERENCE = REPO_ROOT / "examples" / "reference"


def load_app_module(app: str, program: str):
    """Import one reference app program as a module (public, no install)."""

    path = REFERENCE / app / "python" / program
    spec = importlib.util.spec_from_file_location(f"avui_reference_{app}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def load_fixture(app: str, name: str) -> Any:
    """Load one committed reference-app fixture as JSON."""

    return json.loads((REFERENCE / app / "fixtures" / name).read_text())


def native_binary(kind: str, name: str) -> Path | None:
    """Locate a locally built native artifact, or None when absent.

    ``kind`` selects the search family: "app" looks for the standalone
    reference consumer builds (`build*/ref-<app>/<name>`), "runner" looks
    for the `avui-run` CLI. Absence is reported honestly by the callers.
    """

    if kind == "app":
        # Directory names use hyphens, executable names underscores; the
        # declarative harness lives under ref-declarative.
        directory = "declarative" if name == "record_tour" else name.replace("_", "-")
        candidates = [
            build / f"ref-{directory}" / name
            for build in sorted(REPO_ROOT.glob("build*"))
        ]
    else:
        candidates = [
            REPO_ROOT / "build-r1" / "install" / "bin" / "avui-run",
            REPO_ROOT / "build-r1" / "cpp" / "avui-run",
        ]
        candidates += [
            build / "cpp" / "avui-run" for build in sorted(REPO_ROOT.glob("build*"))
        ]
    for candidate in candidates:
        if candidate.is_file() and candidate.stat().st_mode & 0o111:
            return candidate
    return None


def run_native(binary: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run a native artifact with a scrubbed LD_LIBRARY_PATH."""

    import os

    environment = dict(os.environ)
    environment.pop("LD_LIBRARY_PATH", None)
    return subprocess.run(
        [str(binary), *args],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=str(REPO_ROOT),
        env=environment,
        check=False,
    )
