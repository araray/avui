"""Execute the shared C1/C2 CLI command matrix on the Python runtime.

The canonical matrix lives at ``tests/cli/avui_cli_matrix_v1.json``; the
native executor (``cpp/tests/cli/test_cli_matrix.cpp``, B01/C1 dispatcher)
runs the identical rows against ``avui::cli::dispatch``. Exit classes are
the AVUI-CLI-003 contract; machine output is the AVUI-CLI-007 contract.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

import pytest

from avui.cli import main

MATRIX_PATH = (
    Path(__file__).resolve().parents[2]
    / "tests"
    / "cli"
    / "avui_cli_matrix_v1.json"
)


def _load_matrix() -> dict[str, Any]:
    document = json.loads(MATRIX_PATH.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise AssertionError("matrix fixture must be a JSON object")
    assert document["schema"] == "avui.cli-matrix/v1"
    return document


def _argv_placeholders(argv: list[str], fixtures: dict[str, str]) -> list[str]:
    return [fragment.format(**fixtures) for fragment in argv]


def _run_case(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    try:
        exit_code = main(argv)
    except SystemExit as usage:
        exit_code = int(usage.code or 0)
    captured = capsys.readouterr()
    return exit_code, captured.out, captured.err


def _assert_stdout(expectation: object, stdout: str) -> None:
    if expectation == "empty":
        assert stdout == ""
        return
    assert isinstance(expectation, dict)
    assert stdout != ""
    if expectation.get("kind") == "json":
        report = json.loads(stdout)
        if "schema" in expectation:
            assert report["schema"] == expectation["schema"]
        if "ok" in expectation:
            assert report["ok"] is expectation["ok"]
    for fragment in expectation.get("contains", ()):
        assert fragment in stdout
    if expectation.get("nonempty"):
        assert stdout.strip() != ""


def _assert_stderr(expectation: object, stderr: str) -> None:
    if expectation == "any":
        return
    if expectation == "empty":
        assert stderr == ""
        return
    if expectation == "nonempty":
        assert stderr != ""
        return
    assert isinstance(expectation, dict)
    for fragment in expectation.get("contains", ()):
        assert fragment in stderr


@pytest.mark.parametrize("case", _load_matrix()["cases"], ids=lambda case: case["id"])
def test_shared_cli_command_matrix_case(
    case: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    if case.get("platform") == "posix" and os.name == "nt":
        pytest.skip("case requires POSIX permission bits")

    documents: dict[str, str] = _load_matrix()["documents"]
    config = tmp_path / "app.yaml"
    source = documents[case["document"]] if "document" in case else ""
    config.write_text(source, encoding="utf-8")
    if os.name != "nt":
        config.chmod(0o600)

    world_writable = tmp_path / "world-writable"
    world_writable.mkdir()
    if os.name == "posix":
        world_writable.chmod(stat.S_IRWXU | stat.S_IRWXG | stat.S_IRWXO)
    logfile = tmp_path / "avui.log"
    missing_dir = tmp_path / "missing-dir"

    fixtures = {
        "config": str(config),
        "logfile": str(logfile),
        "missing-dir": str(missing_dir),
        "world-writable": str(world_writable),
    }
    exit_code, stdout, stderr = _run_case(
        _argv_placeholders(case["argv"], fixtures), capsys
    )
    assert exit_code == case["exit"], (case["id"], stdout, stderr)
    _assert_stdout(case.get("stdout", "empty"), stdout)
    _assert_stderr(case.get("stderr", "empty"), stderr)
    if case.get("logfile") == "created":
        assert logfile.exists()
