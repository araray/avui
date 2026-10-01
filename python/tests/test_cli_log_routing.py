"""Focused C2 CLI tests: global log routing, plugin-path coverage, output parity.

Covers the B01/C2 clauses of AVUI-CLI-001/002/007/008/011/013: the global
``--log``/``--log-level`` flags on every command routed through the O1
observability session (never global handlers, never stdout/stderr),
``--plugin-path`` coverage and hygiene for ``validate``/``inspect``,
output-write failures, malformed levels/paths, repeat rules, and the honest
absence of ``reload`` until B02.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

import avui.cli as cli_module
from avui.cli import _CliLogRouter, main


def write_config(path: Path, source: str) -> None:
    path.write_text(source, encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o600)


def minimal_source(extra: str = "") -> str:
    return (
        "schema: avui.app/v1\n"
        "application: {name: Demo, id: com.example.demo, profile: core}\n"
        f"{extra}"
    )


def invalid_source() -> str:
    return "schema: avui.app/v1\nviews: {}\n"


def view_source() -> str:
    return minimal_source(
        "views:\n"
        "  main:\n"
        "    children:\n"
        "      - type: stack\n"
        "        id: root\n"
        "        children:\n"
        "          - {type: label, id: title, text: Hello}\n"
    )


class _ExplodingStream:
    """A stream whose every write raises, like a terminal that owns the screen."""

    def __init__(self) -> None:
        self.calls = 0

    def write(self, _text: str) -> int:
        self.calls += 1
        raise OSError("stream is owned by the terminal backend")

    def flush(self) -> None:
        self.calls += 1
        raise OSError("stream is owned by the terminal backend")


# --- global --log / --log-level on every command -------------------------


def test_log_flag_routes_lifecycle_and_diagnostics_through_the_session(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "app.yaml"
    write_config(config, invalid_source())
    log = tmp_path / "avui.log"

    assert main(["validate", str(config), "--log", str(log)]) == 1
    captured = capsys.readouterr()
    assert "AVC-STRUCTURE" in captured.out
    lines = log.read_text(encoding="utf-8").splitlines()
    assert any("command validate started" in line for line in lines)
    assert any("command validate finished" in line for line in lines)
    assert any(line.startswith("error ") for line in lines)
    # Log content never touches the command's stdout/stderr surfaces.
    assert "command validate" not in captured.out
    assert not any("command validate" in line for line in captured.err.splitlines())


def test_log_flag_is_accepted_by_every_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "app.yaml"
    write_config(config, view_source())
    for command in (
        ["version"],
        ["schema"],
        ["doctor"],
        ["inspect", str(config)],
        ["explain-layout", str(config)],
        ["config", "normalize", str(config)],
        ["check", str(config)],
        ["run", str(config), "--safe-mode"],
    ):
        log = tmp_path / f"avui-{command[0]}.log"
        assert main([*command, "--log", str(log)]) == 0, command
        capsys.readouterr()
        assert log.exists(), command


def test_log_level_threshold_filters_records_by_severity(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "app.yaml"
    write_config(config, invalid_source())
    log = tmp_path / "avui.log"

    assert main(["validate", str(config), "--log", str(log), "--log-level", "info"]) == 1
    info_lines = log.read_text(encoding="utf-8").splitlines()
    assert any("command validate started" in line for line in info_lines)
    assert any(line.startswith("error ") for line in info_lines)

    log.write_text("", encoding="utf-8")
    assert main(["validate", str(config), "--log", str(log), "--log-level", "error"]) == 1
    error_lines = log.read_text(encoding="utf-8").splitlines()
    assert any(line.startswith("error ") for line in error_lines)
    assert not any("command validate started" in line for line in error_lines)


def test_warning_diagnostics_respect_the_log_level_threshold(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    if os.name == "nt":
        pytest.skip("POSIX permission bits are required to produce the warning")
    config = tmp_path / "app.yaml"
    write_config(config, minimal_source())
    config.chmod(0o666)
    log = tmp_path / "avui.log"

    assert main(["validate", str(config), "--log", str(log), "--log-level", "warning"]) == 0
    assert any(
        "AVC-SECURITY-FILE-PERMISSION" in line
        for line in log.read_text(encoding="utf-8").splitlines()
    )

    log.write_text("", encoding="utf-8")
    assert main(["validate", str(config), "--log", str(log), "--log-level", "error"]) == 0
    assert not any(
        "AVC-SECURITY-FILE-PERMISSION" in line
        for line in log.read_text(encoding="utf-8").splitlines()
    )


def test_faults_are_mirrored_into_the_log_as_warning_class_records(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "app.yaml"
    write_config(config, minimal_source())
    log = tmp_path / "avui.log"

    assert main(["config", "normalize", str(config), "--out", str(config), "--log", str(log)]) == 2
    captured = capsys.readouterr()
    assert "refuses to overwrite its input" in captured.err
    assert any(
        "refuses to overwrite its input" in line
        for line in log.read_text(encoding="utf-8").splitlines()
    )


def test_repeated_log_flag_follows_the_last_spelling(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "app.yaml"
    write_config(config, minimal_source())
    first = tmp_path / "first.log"
    second = tmp_path / "second.log"

    assert main(["validate", str(config), "--log", str(first), "--log", str(second)]) == 0
    capsys.readouterr()
    # The last spelling wins; the earlier target is never even opened.
    assert not first.exists()
    assert "command validate finished" in second.read_text(encoding="utf-8")


def test_log_level_without_a_log_target_is_accepted_and_inert(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "app.yaml"
    write_config(config, minimal_source())
    assert main(["validate", str(config), "--log-level", "debug", "--format", "json"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["schema"] == "avui.validation/v1"
    assert captured.err == ""


# --- malformed levels and paths ------------------------------------------


def test_malformed_log_level_is_a_usage_fault(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "app.yaml"
    write_config(config, minimal_source())
    with pytest.raises(SystemExit) as usage:
        main(["validate", str(config), "--log-level", "verbose"])
    assert usage.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


def test_unopenable_log_target_is_an_environment_fault_exit_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "app.yaml"
    write_config(config, minimal_source())
    unreachable = tmp_path / "missing-directory" / "avui.log"

    assert main(["validate", str(config), "--log", str(unreachable)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "cannot be opened for append" in captured.err


def test_log_target_that_is_a_directory_is_an_environment_fault(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "app.yaml"
    write_config(config, minimal_source())
    assert main(["validate", str(config), "--log", str(tmp_path)]) == 2
    assert "cannot be opened for append" in capsys.readouterr().err


# --- bounded, sanitized, terminal-safe log routing ------------------------


def test_log_sink_lines_are_sanitized_bounded_and_capped_visibly(
    tmp_path: Path,
) -> None:
    from avui.cli import _LOG_LINE_MAX_BYTES, _LOG_LINE_MAX_COUNT, _LOG_TRUNCATION_MARKER
    from avui.observability import LogCategory, LogLevel
    from avui.observability.logs import LogRecord

    log = tmp_path / "avui.log"
    router = _CliLogRouter(log, "debug")
    sink = router._sink  # bounds property of the injected sink itself
    payload = "x" * (_LOG_LINE_MAX_BYTES + 256)
    for index in range(_LOG_LINE_MAX_COUNT + 64):
        sink(
            LogRecord(
                LogCategory.CONFIG,
                LogLevel.INFO,
                index,
                index,
                payload + "\t\x1b[31msecret\x07",
                {},
                0,
            )
        )
    router.close()
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == _LOG_LINE_MAX_COUNT + 1
    assert lines[-1] == _LOG_TRUNCATION_MARKER
    assert all(len(line) <= _LOG_LINE_MAX_BYTES for line in lines[:-1])
    assert "\x1b" not in lines[0] and "\x07" not in lines[0] and "\t" not in lines[0]


def test_log_routing_never_writes_the_terminal_owned_streams(
    tmp_path: Path,
) -> None:
    log = tmp_path / "avui.log"
    router = _CliLogRouter(log, "debug")
    exploding = _ExplodingStream()
    original_out: Any = sys.stdout
    original_err: Any = sys.stderr
    sys.stdout = exploding
    sys.stderr = exploding
    try:
        router.command_started("validate")
        router.diagnostic(
            severity="error",
            code="AVC-STRUCTURE-UNKNOWN",
            message="unknown key",
            object_path="/bogus",
            file=str(tmp_path / "app.yaml"),
            line=3,
            column=1,
        )
        router.fault("mirrored fault")
        router.command_finished("validate", 1)
    finally:
        sys.stdout = original_out
        sys.stderr = original_err
    router.close()
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 4
    assert exploding.calls == 0


def test_log_routing_closes_idempotently_and_keeps_earlier_records(
    tmp_path: Path,
) -> None:
    log = tmp_path / "avui.log"
    router = _CliLogRouter(log, "info")
    router.command_started("doctor")
    router.close()
    router.close()
    lines = log.read_text(encoding="utf-8").splitlines()
    assert lines == ["info command doctor started"]


# --- output-write failures map to exit 2 (AVUI-CLI-003 parity) ------------


def test_output_write_failure_is_an_environment_fault(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = tmp_path / "app.yaml"
    write_config(config, minimal_source())
    exploding = _ExplodingStream()
    monkeypatch.setattr(sys, "stdout", exploding)
    assert main(["validate", str(config), "--format", "json"]) == 2
    assert "cannot write validation report" in capsys.readouterr().err
    assert exploding.calls > 0


def test_output_write_failure_on_version_is_an_environment_fault(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    exploding = _ExplodingStream()
    monkeypatch.setattr(sys, "stdout", exploding)
    assert main(["version", "--format", "json"]) == 2
    assert "cannot write version report" in capsys.readouterr().err


def test_output_write_failure_on_inspect_is_an_environment_fault(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = tmp_path / "app.yaml"
    write_config(config, minimal_source())
    exploding = _ExplodingStream()
    monkeypatch.setattr(sys, "stdout", exploding)
    assert main(["inspect", str(config), "--format", "json"]) == 2
    assert "cannot write inspection report" in capsys.readouterr().err


# --- --plugin-path coverage and hygiene for validate and inspect ----------


def test_validate_and_inspect_accept_repeatable_plugin_paths(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "app.yaml"
    write_config(config, minimal_source())
    plugin_root = tmp_path / "plugins"
    plugin_root.mkdir()
    if os.name == "posix":
        # Default umasks can leave the directory group-writable, which the
        # C1-parity hygiene contract rejects; a hygienic root is required.
        plugin_root.chmod(0o755)
    for command in ("validate", "inspect"):
        assert (
            main(
                [
                    command,
                    str(config),
                    "--plugin-path",
                    str(plugin_root),
                    "--plugin-path",
                    str(plugin_root),
                ]
            )
            == 0
        )
        capsys.readouterr()


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission hygiene contract")
def test_plugin_path_hygiene_rejects_unsafe_paths_before_any_load(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "app.yaml"
    write_config(config, minimal_source())
    missing = tmp_path / "missing"
    plain_file = tmp_path / "plain.txt"
    plain_file.write_text("data", encoding="utf-8")
    world_writable = tmp_path / "world-writable"
    world_writable.mkdir()
    world_writable.chmod(0o777)

    for spelling, message in (
        (missing, "is not a directory"),
        (plain_file, "is not a directory"),
        (world_writable, "is group- or world-writable"),
    ):
        for command in ("validate", "inspect"):
            assert main([command, str(config), "--plugin-path", str(spelling)]) == 2
            captured = capsys.readouterr()
            assert message in captured.err, (command, spelling)
            assert captured.out == ""


@pytest.mark.skipif(
    os.name == "nt" or os.getuid() == 0,
    reason="ownership hygiene needs a non-root invoking user",
)
def test_plugin_path_owned_by_another_user_is_rejected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "app.yaml"
    write_config(config, minimal_source())
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    try:
        os.chown(foreign, 1, 1)
    except PermissionError:
        pytest.skip("the environment forbids chown for the ownership fixture")
    try:
        assert main(["validate", str(config), "--plugin-path", str(foreign)]) == 2
        assert "not owned by the invoking user" in capsys.readouterr().err
    finally:
        os.chown(foreign, os.getuid(), os.getgid())


def test_repeated_plugin_paths_fail_on_the_first_violation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "app.yaml"
    write_config(config, minimal_source())
    plugin_root = tmp_path / "plugins"
    plugin_root.mkdir()
    world_writable = tmp_path / "world-writable"
    world_writable.mkdir()
    from test_plugins_discovery import make_dir_world_writable

    unsafe = make_dir_world_writable(world_writable)
    try:
        assert (
            main(
                [
                    "validate",
                    str(config),
                    "--plugin-path",
                    str(plugin_root),
                    "--plugin-path",
                    str(world_writable),
                ]
            )
            == 2
        )
        assert "world-writable" in capsys.readouterr().err
    finally:
        unsafe.cleanup()


def test_plugin_path_hygiene_runs_before_document_validation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    if os.name == "nt":
        pytest.skip("POSIX permission hygiene contract")
    config = tmp_path / "app.yaml"
    write_config(config, invalid_source())
    world_writable = tmp_path / "world-writable"
    world_writable.mkdir()
    world_writable.chmod(0o777)

    assert main(["validate", str(config), "--plugin-path", str(world_writable)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "group- or world-writable" in captured.err


# --- precedence, closed flag sets, and honest staging ---------------------


def test_set_repeats_follow_the_last_spelling(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "app.yaml"
    write_config(
        config,
        minimal_source(
            "views:\n"
            "  main:\n"
            "    children:\n"
            "      - {type: label, id: title, text: '${arg:title}'}\n"
        ),
    )
    assert (
        main(
            [
                "run",
                str(config),
                "--render-once",
                "--set",
                "title=first",
                "--set",
                "title=second",
            ]
        )
        == 0
    )
    frame = capsys.readouterr().out
    assert "second" in frame
    assert "first" not in frame


def test_unknown_option_and_unknown_command_are_usage_faults(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "app.yaml"
    write_config(config, minimal_source())
    with pytest.raises(SystemExit) as usage:
        main(["validate", str(config), "--invented"])
    assert usage.value.code == 2
    assert "unrecognized arguments" in capsys.readouterr().err

    with pytest.raises(SystemExit) as unknown:
        main(["frobnicate", str(config)])
    assert unknown.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


def test_reload_requires_explicit_endpoint_once_registered(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "app.yaml"
    write_config(config, minimal_source())
    # Registered in B02 (I02): no ambient discovery exists (ADR-0002 D6),
    # so a reload without an explicit `--control` endpoint fails closed at
    # the resolve step (exit 2).
    assert main(["reload", str(config)]) == 2
    assert "no control endpoint was provided" in capsys.readouterr().err


def test_replay_and_record_commands_accept_the_log_flags(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    recording = tmp_path / "missing.avuirecording"
    log = tmp_path / "avui.log"
    assert main(["replay", str(recording), "--log", str(log)]) == 2
    capsys.readouterr()
    lines = log.read_text(encoding="utf-8").splitlines()
    assert any("command replay started" in line for line in lines)
    assert any(line.startswith("error ") for line in lines)


def test_safe_mode_with_logging_stays_inert_and_writes_no_terminal_noise(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "app.yaml"
    write_config(config, minimal_source())
    log = tmp_path / "avui.log"
    assert main(["run", str(config), "--safe-mode", "--log", str(log)]) == 0
    captured = capsys.readouterr()
    assert "AVUI safe mode" in captured.out
    lines = log.read_text(encoding="utf-8").splitlines()
    assert any("command run started" in line for line in lines)
    assert any("command run finished" in line for line in lines)
    assert not any("AVUI safe mode" in line for line in lines)


def test_module_entry_point_exposes_the_router_machinery(
    tmp_path: Path,
) -> None:
    from avui.observability import LogLevel

    log = tmp_path / "avui.log"
    router = cli_module._CliLogRouter(log, "warning")
    assert router.threshold is LogLevel.WARNING
    router.close()
    assert log.exists()
