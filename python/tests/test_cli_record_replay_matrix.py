"""Python executor of the shared record/replay CLI command matrix.

Runs every case of tests/cli/avui_cli_record_replay_matrix_v1.json against
the standalone record/replay adapter (python/avui/cli_recording.py) wired
into a local registration shim exactly as I02 will register it on the
central command surface. The native executor of the same matrix lives at
cpp/tests/cli/test_cli_recording_adapter.cpp.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
from pathlib import Path
from typing import Any

import pytest

from avui.cli_recording import (
    add_run_recording_flags,
    configure_record_parser,
    configure_replay_parser,
    handle_record,
    handle_replay,
    install_recording_runner,
    validate_run_recording,
)
from avui.cli_recording import _RECORDING_RUNNER  # noqa: PLC2701 — test seam
from test_cli_recording_adapter import _headless_recording_runner, _record_real_run

MATRIX_PATH = (
    Path(__file__).resolve().parents[2] / "tests" / "cli" /
    "avui_cli_record_replay_matrix_v1.json"
)


@pytest.fixture(scope="module")
def matrix() -> dict[str, Any]:
    document = json.loads(MATRIX_PATH.read_text(encoding="utf-8"))
    assert document["schema"] == "avui.cli-record-replay-matrix/v1"
    return document


def _build_parsers() -> dict[str, argparse.ArgumentParser]:
    replay = argparse.ArgumentParser(prog="avui replay")
    configure_replay_parser(replay)

    record = argparse.ArgumentParser(prog="avui record")
    configure_record_parser(record)

    run = argparse.ArgumentParser(prog="avui run")
    run.add_argument("config", nargs="?", type=Path)
    add_run_recording_flags(run)
    run.add_argument("--format", choices=["text", "json"], default="text")
    run.add_argument("--ascii", action="store_true")
    run.add_argument(
        "--colors", choices=["auto", "truecolor", "256", "16", "8", "mono"]
    )

    return {"replay": replay, "record": record, "run": run}


def _dispatch(argv: list[str]) -> int:
    parsers = _build_parsers()
    command = argv[0]
    parser = parsers[command]
    args = parser.parse_args(argv[1:])
    if command == "replay":
        return handle_replay(args)
    if command == "record":
        return handle_record(args)
    code = validate_run_recording(args)
    if code is not None:
        return code
    if args.replay is not None:
        return handle_replay(args)
    if args.record is not None:
        return handle_record(args)
    raise AssertionError("run case without a recording surface")


@pytest.fixture(scope="module")
def fixtures(
    tmp_path_factory: pytest.TempPathFactory, matrix: dict[str, Any]
) -> dict[str, str]:
    root = tmp_path_factory.mktemp("record-replay-matrix")
    config = root / "probe.yaml"
    config.write_text(matrix["documents"]["valid"], encoding="utf-8")
    recording = root / "probe.recording.json"
    _record_real_run(config, recording)
    plain = root / "plain.recording.json"
    _record_real_run(config, plain, document=False)
    invalid = root / "invalid.recording.json"
    invalid.write_text("certainly not a recording\n", encoding="utf-8")
    return {
        "config": str(config),
        "recording": str(recording),
        "plain-recording": str(plain),
        "missing-recording": str(root / "absent.recording.json"),
        "invalid-recording": str(invalid),
        "output": str(root / "out.recording.json"),
        "preexisting": str(root / "preexisting.recording.json"),
    }


def test_every_shared_record_replay_case(
    matrix: dict[str, Any], fixtures: dict[str, str], tmp_path: Path
) -> None:
    _RECORDING_RUNNER.clear()
    install_recording_runner(_headless_recording_runner)
    try:
        for case in matrix["cases"]:
            argv = [case["argv"][0]]
            for spelling in case["argv"][1:]:
                for name, value in fixtures.items():
                    spelling = spelling.replace("{" + name + "}", value)
                argv.append(spelling)
            # Fresh fixture state per case for the write targets.
            output = Path(fixtures["output"])
            output.unlink(missing_ok=True)
            preexisting = Path(fixtures["preexisting"])
            preexisting.write_text("keep me\n", encoding="utf-8")

            stdout = io.StringIO()
            stderr = io.StringIO()
            code = 0
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(
                stderr
            ):
                try:
                    code = _dispatch(argv)
                except SystemExit as exit_error:
                    code = exit_error.code

            assert code == case["exit"], f"{case['id']}: exit {code}"
            expected_stdout = case["stdout"]
            produced = stdout.getvalue()
            if expected_stdout["kind"] == "json":
                payload = json.loads(produced)
                if "schema" in expected_stdout:
                    assert payload.get("$schema") == expected_stdout["schema"], (
                        case["id"]
                    )
                for key, value in expected_stdout.get("fields", {}).items():
                    assert payload.get(key) == value, f"{case['id']}: {key}"
            else:
                for needle in expected_stdout.get("contains", []):
                    assert needle in produced, f"{case['id']}: {needle!r}"
            expected_stderr = case["stderr"]
            if expected_stderr == "empty":
                assert stderr.getvalue() == "", f"{case['id']}: stderr"
    finally:
        _RECORDING_RUNNER.clear()


def test_matrix_file_has_run_and_positional_spellings_paired(
    matrix: dict[str, Any],
) -> None:
    ids = [case["id"] for case in matrix["cases"]]
    # The Table 8.10 singular contract: both spellings of each form appear
    # and agree on their exit rows.
    assert "replay-verified-text" in ids and "run-replay-flag-spelling-replays" in ids
    assert (
        "record-round-trip-text-metadata" in ids
        and "run-record-flag-spelling-records" in ids
    )
    assert "run-replay-record-mixing-refused" in ids
