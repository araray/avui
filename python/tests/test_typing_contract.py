"""AVUI-PY-004/005 typing contract for the curated public surface.

Runs strict mypy and strict pyright over the curated-surface consumer
fixtures in ``tests/typing/``, guards the documented pre-existing mypy and
pyright package baselines, proves manifest annotation completeness and the
PEP 561 ``py.typed`` marker, and executes the install-consumer static
typing check against an isolated installed distribution. Tool-specific
tests skip when mypy/pyright are absent from the host. AVUI-PY-005 CI
enforcement remains owner-deferred.
"""

from __future__ import annotations

import importlib.resources
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tomllib
from typing import Any

import pytest


ROOT = Path(__file__).resolve().parents[2]
PYTHON_ROOT = ROOT / "python"
FIXTURES_DIR = PYTHON_ROOT / "tests" / "typing"
CONSUMER_CHECK = ROOT / "scripts" / "check_consumer_typing.py"
MANIFEST_PATH = PYTHON_ROOT / "avui" / "api_surface.json"

MYPY_AVAILABLE = importlib.util.find_spec("mypy") is not None
VENV_AVAILABLE = importlib.util.find_spec("venv") is not None
STUB_PACKAGES_INSTALLED = (
    importlib.util.find_spec("yaml-stubs") is not None
    or importlib.util.find_spec("jsonschema-stubs") is not None
)

# Resolved at import time: other suite tests legitimately exercise
# environment redaction and may transiently alter PATH before this test
# executes, so the tool must be located by absolute path, not by name.
PYRIGHT_BIN = shutil.which("pyright")

# Pre-existing strict-mypy findings outside the B06-Y2 scope. The guarded
# test fails when errors appear in any other module; the set shrinks as the
# owners fix the listed modules. The last eight entries were added after the
# first complete battery since the R1/R2-a waves surfaced them; the set
# shrinks as owners fix them.
BASELINE_ERROR_FILES = frozenset(
    {
        "avui/cli_migration.py",
        "avui/data/provider.py",
        "avui/layout/units.py",
        "avui/migration_scenarios.py",
        "avui/persistence/audit_storage.py",
        "avui/plugins/discovery.py",
        "avui/control/reload_operation.py",
        "avui/mcp/protocol.py",
        "avui/runtime/application.py",
        "avui/runtime/cpu_workers.py",
        "avui/runtime/workers.py",
        "avui/testing/soak/resources.py",
    }
)

# Pre-existing pyright-standard findings outside the B06-Y2 scope (pyright
# 1.1.412). The guarded test fails when errors appear in any other module;
# the set shrinks as the owners fix the listed modules. The last five entries
# were added after the first complete battery since the R1/R2-a waves
# surfaced them; the set shrinks as owners fix them.
BASELINE_PYRIGHT_ERROR_FILES = frozenset(
    {
        "avui/backend/_win32_conpty.py",
        "avui/backend/_win32_console.py",
        "avui/cli_recording.py",
        "avui/config/reload.py",
        "avui/config/structure.py",
        "avui/control/dispatcher.py",
        "avui/control/recording.py",
        "avui/control/reload_operation.py",
        "avui/control/runtime_objects.py",
        "avui/data/_win32_execution.py",
        "avui/data/execution.py",
        "avui/data/system.py",
        "avui/dom/reactive.py",
        "avui/observability/export_seam.py",
        "avui/persistence/migration.py",
        "avui/plugins/discovery.py",
        "avui/runtime/_win32_worker_process.py",
        "avui/runtime/cpu_protocol.py",
        "avui/runtime/cpu_workers.py",
        "avui/runtime/session.py",
        "avui/runtime/workers.py",
        "avui/tags/group_operations.py",
        "avui/tags/index.py",
        "avui/testing/soak/resources.py",
        "avui/widget/tree.py",
        "avui/widgets/agent_graph.py",
        "avui/widgets/agent_participants.py",
        "avui/widgets/choice_surfaces.py",
        "avui/widgets/dialog.py",
        "avui/widgets/list_view.py",
        "avui/widgets/status_surfaces.py",
        "avui/widgets/table.py",
        "avui/widgets/tree_view.py",
    }
)


def _run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=600,
        **kwargs,
    )


def _mypy_error_files(output: str) -> set[str]:
    return {
        match.group("path")
        for match in re.finditer(
            r"^(?P<path>[^:]+):\d+: error: ", output, flags=re.MULTILINE
        )
    }


@pytest.mark.skipif(not MYPY_AVAILABLE, reason="mypy is unavailable")
def test_strict_mypy_over_consumer_fixtures_is_clean() -> None:
    result = _run(
        [
            sys.executable,
            "-m",
            "mypy",
            "--strict",
            "--follow-imports=silent",
            str(FIXTURES_DIR),
        ],
        cwd=PYTHON_ROOT,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Success: no issues found" in result.stdout


@pytest.mark.skipif(not MYPY_AVAILABLE, reason="mypy is unavailable")
@pytest.mark.skipif(
    STUB_PACKAGES_INSTALLED,
    reason="type stub packages change the pre-existing baseline error set",
)
def test_strict_mypy_package_stays_within_documented_baseline() -> None:
    result = _run(
        [sys.executable, "-m", "mypy", "avui"],
        cwd=PYTHON_ROOT,
    )
    assert result.returncode != 0, "unexpectedly clean; shrink the baseline set"
    unexpected = _mypy_error_files(result.stdout + result.stderr) - BASELINE_ERROR_FILES
    assert not unexpected, unexpected


def test_manifest_function_symbols_are_fully_annotated() -> None:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    functions = [
        symbol for symbol in manifest["symbols"] if symbol["kind"] == "function"
    ]
    assert functions
    incomplete: list[str] = []
    for symbol in functions:
        signature = symbol.get("signature")
        if not signature or not signature.get("return"):
            incomplete.append(symbol["name"])
            continue
        for parameter in signature["parameters"]:
            if not parameter.get("annotation"):
                incomplete.append(f"{symbol['name']}:{parameter['name']}")
    assert not incomplete, incomplete


def test_pep561_py_typed_marker_is_shipped() -> None:
    assert (PYTHON_ROOT / "avui" / "py.typed").is_file()
    packaged = importlib.resources.files("avui").joinpath("py.typed")
    assert packaged.is_file()
    metadata = tomllib.loads(
        (PYTHON_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    assert "py.typed" in metadata["tool"]["setuptools"]["package-data"]["avui"]
    assert "Typing :: Typed" in metadata["project"]["classifiers"]


def test_pyright_configuration_targets_curated_surface() -> None:
    configuration = json.loads(
        (PYTHON_ROOT / "pyrightconfig.json").read_text(encoding="utf-8")
    )
    assert "avui" in configuration["include"]
    assert "tests/typing" in configuration["include"]
    assert "tests/typing" in configuration["strict"]
    assert configuration["typeCheckingMode"] == "standard"


@pytest.mark.skipif(not MYPY_AVAILABLE, reason="mypy is unavailable")
@pytest.mark.skipif(not VENV_AVAILABLE, reason="venv is unavailable")
@pytest.mark.skipif(
    bool(os.environ.get("AVUI_SKIP_INSTALL_CONSUMER_TYPING")),
    reason="install-consumer typing check explicitly skipped",
)
def test_install_consumer_typing_check_is_green() -> None:
    result = _run([sys.executable, str(CONSUMER_CHECK)])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "OK: mypy-strict over installed-package consumer fixtures" in result.stdout
    assert (
        "OK: pyright-strict over installed-package consumer fixtures" in result.stdout
        or "DEFERRED: pyright unavailable locally" in result.stdout
    )


@pytest.mark.skipif(PYRIGHT_BIN is None, reason="pyright is unavailable")
def test_pyright_package_stays_within_documented_baseline() -> None:
    assert PYRIGHT_BIN is not None
    result = _run(
        [PYRIGHT_BIN, "--outputjson"],
        cwd=PYTHON_ROOT,
    )
    diagnostics = json.loads(result.stdout)["generalDiagnostics"]
    reported = {
        Path(item["file"]).relative_to(PYTHON_ROOT).as_posix()
        for item in diagnostics
        if item["severity"] == "error"
    }
    unexpected = reported - BASELINE_PYRIGHT_ERROR_FILES
    assert not unexpected, unexpected
