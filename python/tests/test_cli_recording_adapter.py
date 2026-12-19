"""Focused tests for the record/replay CLI adapter module (AVUI-CLI-010).

Drives python/avui/cli_recording.py — the standalone adapter that I02
registers on the shared command surface — through real recordings produced by
real headless probe sessions (never display-list echoing), asserting the
stable exit categories, safe overwrite, metadata output, trust posture, and
the terminal-acquisition rule.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path

import pytest

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.cli import _recording_runner  # noqa: PLC2701 — test seam
import avui.cli as cli
from avui.cli_recording import (
    EXIT_CONTENT_FAILURE,
    EXIT_SUCCESS,
    EXIT_USAGE_FAILURE,
    LiveTerminalSession,
    RecordingContentFault,
    RecordingUsageFault,
    configure_record_parser,
    configure_replay_parser,
    handle_record,
    handle_replay,
    install_recording_runner,
    validate_run_recording,
)
from avui.cli_recording import _RECORDING_RUNNER  # noqa: PLC2701 — test seam
from avui.config import (
    DeclarativeRuntimeHost,
    RuntimeHostConfig,
    load_fully_validated_app,
    normalize_app_document,
)
from avui.core import Size
from avui.persistence import ApplicationRecorder
from avui.persistence.recording import _application_default_clock  # noqa: PLC2701
from avui.runtime import Event, VirtualClock

PROBE_APP = """\
schema: avui.app/v1
application:
  name: Recording Probe
  id: com.example.recording-probe
  profile: core
views:
  main:
    children:
      - type: stack
        id: root
        children:
          - {type: label, id: status, text: Idle}
          - {type: text-input, id: entry, placeholder: type here}
"""


def _write_probe_app(tmp_path: Path) -> Path:
    path = tmp_path / "probe.yaml"
    path.write_text(PROBE_APP, encoding="utf-8")
    return path


def _record_real_run(app_path: Path, recording_path: Path, *, document: bool = True):
    """Produce a real recording from a real headless session (R2 pattern)."""

    loaded = load_fully_validated_app(app_path)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    metadata = (
        loaded.source.document.value.get("application")
        if isinstance(loaded.source.document.value, dict)
        else {}
    )
    metadata = metadata if isinstance(metadata, dict) else {}
    recorder = ApplicationRecorder(
        application_id=str(metadata.get("id", "avui")),
        application_version=str(metadata.get("version", "0")),
        configuration=normalize_app_document(loaded) if document else {"kind": "none"},
    )
    clock = VirtualClock()
    backend = HeadlessBackend(HeadlessConfig(Size(40, 8)))
    with _application_default_clock(clock):
        host = DeclarativeRuntimeHost(
            loaded.plan,
            loaded.source.document,
            app_path,
            RuntimeHostConfig(
                activate_providers=True,
                force_ascii=True,
                persistence_enabled=False,
                recording=recorder,
            ),
            backend,
        )
    try:
        host.start()
        for text in ("x", "y"):
            clock.advance(40)
            backend.push_event(
                Event(
                    "input.text",
                    ts_ms=clock.now_ms,
                    source="backend:headless",
                    payload={"text": text},
                )
            )
            host.session.run_cycle()
    finally:
        host.close()
    return recorder.finalize(recording_path)


def _headless_recording_runner(args: argparse.Namespace):
    recording_path: Path = getattr(args, "record", None) or getattr(
        args, "record_path"
    )
    app_path: Path = args.config
    return _record_real_run(app_path, recording_path)


@pytest.fixture(autouse=True)
def _install_headless_runner():
    _RECORDING_RUNNER.clear()
    install_recording_runner(_headless_recording_runner)
    yield
    _RECORDING_RUNNER.clear()


def _replay_args(path: Path, **overrides: object) -> argparse.Namespace:
    values: dict[str, object] = {
        "recording_path": path,
        "replay": None,
        "replay_mode": "auto",
        "interactive": False,
        "trust": None,
        "format": "text",
        "ascii": False,
        "colors": None,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


@pytest.fixture()
def real_recording(tmp_path: Path) -> Path:
    app_path = _write_probe_app(tmp_path)
    recording = tmp_path / "probe.recording.json"
    _record_real_run(app_path, recording)
    return recording


@pytest.fixture()
def plain_recording(tmp_path: Path) -> Path:
    app_path = _write_probe_app(tmp_path)
    recording = tmp_path / "plain.recording.json"
    _record_real_run(app_path, recording, document=False)
    return recording


# ---------------------------------------------------------------------------
# Verification replay: real reconstruction, stable exits
# ---------------------------------------------------------------------------


def test_verification_replay_reports_verified_exit_zero(
    real_recording: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert handle_replay(_replay_args(real_recording)) == EXIT_SUCCESS
    out = capsys.readouterr().out
    assert "replay: verified" in out
    assert "outcome: verified" in out


def test_replay_json_metadata_is_versioned(
    real_recording: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert handle_replay(_replay_args(real_recording, format="json")) == EXIT_SUCCESS
    payload = json.loads(capsys.readouterr().out)
    assert payload["$schema"] == "avui.replay-metadata/v1"
    assert payload["outcome"] == "verified"
    assert payload["live_sources_activated"] is False
    assert payload["network_accessed"] is False


def test_stored_mode_reports_stored_outcome(
    real_recording: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        handle_replay(_replay_args(real_recording, replay_mode="stored"))
        == EXIT_SUCCESS
    )
    out = capsys.readouterr().out
    assert "outcome: verified-stored" in out


def test_kind_none_recording_replays_stored_under_auto_and_fails_reconstruct(
    plain_recording: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert handle_replay(_replay_args(plain_recording, format="json")) == EXIT_SUCCESS
    assert json.loads(capsys.readouterr().out)["outcome"] == "verified-stored"
    code = handle_replay(_replay_args(plain_recording, replay_mode="reconstruct"))
    assert code == EXIT_CONTENT_FAILURE
    assert "reconstruction-unavailable" in capsys.readouterr().out


def test_diverged_recording_is_a_content_failure(
    real_recording: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = json.loads(real_recording.read_text(encoding="utf-8"))
    streams = document["streams"]
    assert isinstance(streams, dict) and streams["display"]
    first_frame = streams["display"][0]
    assert isinstance(first_frame, dict)
    first_frame["ops"] = []
    envelope = {key: value for key, value in document.items() if key != "integrity"}
    document["integrity"]["digest"] = _resign_digest(envelope)
    mutated = tmp_path / "mutated.recording.json"
    mutated.write_text(
        json.dumps(document, sort_keys=True, separators=(",", ":")),
        encoding="utf-8",
    )
    code = handle_replay(_replay_args(mutated, format="json"))
    assert code == EXIT_CONTENT_FAILURE
    payload = json.loads(capsys.readouterr().out)
    assert payload["outcome"] == "diverged"


def _resign_digest(envelope: dict[str, object]) -> str:
    from hashlib import sha256

    canonical = json.dumps(
        envelope, allow_nan=False, separators=(",", ":"), sort_keys=True
    ).encode("utf-8")
    return "sha256:" + sha256(canonical).hexdigest()


# ---------------------------------------------------------------------------
# Structured failures: schema/version/integrity/truncation, IO, usage
# ---------------------------------------------------------------------------


def test_missing_recording_is_environment_fault(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        handle_replay(_replay_args(tmp_path / "absent.json")) == EXIT_USAGE_FAILURE
    )
    assert "cannot read recording" in capsys.readouterr().err


def test_invalid_recording_content_is_content_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "invalid.json"
    path.write_text("certainly not a recording", encoding="utf-8")
    assert handle_replay(_replay_args(path)) == EXIT_CONTENT_FAILURE
    assert "invalid recording" in capsys.readouterr().err


def test_stdin_stream_is_not_a_recording_target(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert handle_replay(_replay_args(Path("-"))) == EXIT_USAGE_FAILURE
    assert "stdin" in capsys.readouterr().err


def test_unknown_mode_is_usage_fault(capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        handle_replay(_replay_args(Path("whatever.json"), replay_mode="fastest"))
        == EXIT_USAGE_FAILURE
    )
    assert "--replay-mode" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# run --record / run --replay option-model validation
# ---------------------------------------------------------------------------


def _run_args(**overrides: object) -> argparse.Namespace:
    values: dict[str, object] = {
        "config": None,
        "record": None,
        "replay": None,
        "force": False,
        "replay_mode": "auto",
        "interactive": False,
        "trust": None,
        "format": "text",
        "assignments": [],
        "no_shell": False,
        "profile": None,
        "state": None,
        "no_persist": False,
        "plugin_paths": [],
        "fps": None,
        "theme": None,
        "strict": False,
        "render_once": False,
        "safe_mode": False,
        "crash_report": None,
        "export_diagnostics": None,
        "hardened_plugins": False,
        "strict_stdio": False,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def test_run_replay_validation_matrix(tmp_path: Path) -> None:
    recording = tmp_path / "r.json"
    recording.write_text("{}", encoding="utf-8")
    assert validate_run_recording(_run_args(replay=recording)) is None
    assert validate_run_recording(_run_args(config=Path("a.yaml"), record=recording)) is None
    assert (
        validate_run_recording(
            _run_args(replay=recording, record=tmp_path / "out.json")
        )
        == EXIT_USAGE_FAILURE
    )
    assert (
        validate_run_recording(_run_args(replay=recording, config=Path("a.yaml")))
        == EXIT_USAGE_FAILURE
    )
    assert (
        validate_run_recording(_run_args(replay=recording, theme="dark"))
        == EXIT_USAGE_FAILURE
    )
    assert validate_run_recording(_run_args(config=Path("a.yaml"))) is None
    assert (
        validate_run_recording(
            _run_args(config=Path("a.yaml"), record=recording, render_once=True)
        )
        == EXIT_USAGE_FAILURE
    )
    assert validate_run_recording(_run_args()) is None


def test_run_replay_reaches_the_same_handler(
    real_recording: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = _run_args(replay=real_recording)
    assert validate_run_recording(args) is None
    assert handle_replay(args) == EXIT_SUCCESS
    assert "replay: verified" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# record: explicit paths, safe overwrite, metadata
# ---------------------------------------------------------------------------


def test_record_requires_explicit_config_and_path(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert (
        handle_record(argparse.Namespace(config=None, record_path=Path("x")))
        == EXIT_USAGE_FAILURE
    )
    assert "record requires CONFIG" in capsys.readouterr().err
    assert (
        handle_record(argparse.Namespace(config=Path("a.yaml"), record_path=None))
        == EXIT_USAGE_FAILURE
    )
    assert "explicit recording PATH" in capsys.readouterr().err


def test_record_stdin_target_refused(capsys: pytest.CaptureFixture[str]) -> None:
    code = handle_record(
        argparse.Namespace(config=Path("a.yaml"), record_path=Path("-"))
    )
    assert code == EXIT_USAGE_FAILURE
    assert "stdin" in capsys.readouterr().err


def test_record_refuses_existing_target_without_force(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "exists.json"
    target.write_text("keep me", encoding="utf-8")
    code = handle_record(
        argparse.Namespace(
            config=_write_probe_app(tmp_path), record_path=target, force=False
        )
    )
    assert code == EXIT_USAGE_FAILURE
    assert "pass --force" in capsys.readouterr().err
    assert target.read_text(encoding="utf-8") == "keep me"


def test_record_force_overwrites_existing_target(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "exists.json"
    target.write_text("keep me", encoding="utf-8")
    code = handle_record(
        argparse.Namespace(
            config=_write_probe_app(tmp_path),
            record_path=target,
            force=True,
            format="text",
        )
    )
    assert code == EXIT_SUCCESS
    assert "--force" in capsys.readouterr().err
    assert target.read_text(encoding="utf-8").startswith("{")


class _FakeTty:
    """A fake interactive terminal pair for the overwrite prompt."""

    def __init__(self, answer: str) -> None:
        self.answer = answer
        self.written: list[str] = []

    def isatty(self) -> bool:
        return True

    def write(self, text: str) -> int:
        self.written.append(text)
        return len(text)

    def flush(self) -> None:
        return None

    def readline(self) -> str:
        return self.answer


def test_record_confirm_prompt_accepts_and_declines(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "exists.json"
    target.write_text("keep me", encoding="utf-8")
    app_path = _write_probe_app(tmp_path)
    stdin = _FakeTty("n\n")
    stdout = _FakeTty("")
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", stdout)
    stdin.answer = "n\n"
    assert (
        handle_record(
            argparse.Namespace(config=app_path, record_path=target, force=False)
        )
        == EXIT_CONTENT_FAILURE
    )
    assert target.read_text(encoding="utf-8") == "keep me"
    stdin.answer = "y\n"
    assert (
        handle_record(
            argparse.Namespace(
                config=app_path, record_path=target, force=False, format="text"
            )
        )
        == EXIT_SUCCESS
    )
    assert target.read_text(encoding="utf-8").startswith("{")


def test_record_metadata_json_and_real_round_trip(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app_path = _write_probe_app(tmp_path)
    recording = tmp_path / "probe.recording.json"
    code = handle_record(
        argparse.Namespace(
            config=app_path, record_path=recording, format="json", force=False
        )
    )
    assert code == EXIT_SUCCESS
    payload = json.loads(capsys.readouterr().out)
    assert payload["$schema"] == "avui.record-metadata/v1"
    assert payload["recording_schema"] == "avui.record/v1"
    assert payload["reconstructable"] is True
    assert recording.exists()
    # The recorded artifact replays verified through the same adapter.
    assert handle_replay(_replay_args(recording)) == EXIT_SUCCESS
    assert "replay: verified" in capsys.readouterr().out


def test_record_without_installed_runner_fails_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _RECORDING_RUNNER.clear()
    code = handle_record(
        argparse.Namespace(
            config=_write_probe_app(tmp_path),
            record_path=tmp_path / "out.json",
            force=False,
        )
    )
    assert code == EXIT_USAGE_FAILURE
    assert "no recording runner is installed" in capsys.readouterr().err


def test_record_headless_without_a_terminal_records_and_replays(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real run path captures headlessly with no TTY anywhere (BCK-010)."""

    stdout = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setenv("TERM", "dumb")
    install_recording_runner(_recording_runner)
    app_path = _write_probe_app(tmp_path)
    target = tmp_path / "headless.recording.json"
    code = handle_record(
        argparse.Namespace(config=app_path, record_path=target, force=True)
    )
    assert code == EXIT_SUCCESS
    assert target.exists()
    assert "recording:" in stdout.getvalue()
    assert handle_replay(_replay_args(target)) == EXIT_SUCCESS
    assert "replay: verified" in stdout.getvalue()


def test_record_headless_overwrite_gate_fails_fast(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stderr = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    monkeypatch.setattr(sys, "stderr", stderr)
    install_recording_runner(_recording_runner)
    target = tmp_path / "exists.json"
    target.write_text("keep me", encoding="utf-8")
    code = handle_record(
        argparse.Namespace(
            config=_write_probe_app(tmp_path), record_path=target, force=False
        )
    )
    assert code == EXIT_USAGE_FAILURE
    assert "pass --force" in stderr.getvalue()
    assert target.read_text(encoding="utf-8") == "keep me"


def test_record_content_fault_mirrors_the_exit_category_silently(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The exit-1 mirror of the silent usage-fault catch (Table 8.10)."""

    def content_fault_runner(_args: argparse.Namespace):
        raise RecordingContentFault("recording run failed (exit 1)")

    code = handle_record(
        argparse.Namespace(
            config=_write_probe_app(tmp_path),
            record_path=tmp_path / "out.json",
            force=False,
        ),
        runner=content_fault_runner,
    )
    assert code == EXIT_CONTENT_FAILURE
    assert capsys.readouterr().err == ""


def test_recording_runner_renders_the_finalized_report_before_the_content_fault(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The runner renders what the run spelling already printed, then faults.

    ``finish`` hands the finalized metadata to the runner's sink on
    every reachable run exit, so on a content fault the runner renders
    the report with the record spelling's own renderer and report
    format — the same handle_record uses on success — before raising
    the silent mirror fault.
    """

    app_path = _write_probe_app(tmp_path)
    metadata = _record_real_run(app_path, tmp_path / "partial.json")

    def faulting_run(run_args: argparse.Namespace) -> int:
        sink = run_args.recording_metadata_sink
        assert sink is not None
        sink(metadata)
        return 1

    monkeypatch.setattr(cli, "_run", faulting_run)
    with pytest.raises(RecordingContentFault):
        _recording_runner(
            argparse.Namespace(
                config=app_path,
                record_path=tmp_path / "out.json",
                force=True,
                format="json",
            )
        )
    report = json.loads(capsys.readouterr().out)
    assert report["$schema"] == "avui.record-metadata/v1"
    assert report["path"] == str(metadata.path)


@pytest.mark.parametrize(
    ("exit_code", "fault_type"),
    [(1, RecordingContentFault), (2, RecordingUsageFault)],
)
def test_recording_runner_faults_without_a_report_when_nothing_was_captured(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    exit_code: int,
    fault_type: type[Exception],
) -> None:
    """Validation faults never reach the recorder, so no report may appear.

    The refusal-parity guard: when the sink never fired, the run spelling
    printed no metadata report either, so the runner mirrors the exit
    category with no output of its own.
    """

    def run_without_capture(run_args: argparse.Namespace) -> int:
        assert run_args.recording_metadata_sink is not None
        return exit_code

    monkeypatch.setattr(cli, "_run", run_without_capture)
    with pytest.raises(fault_type):
        _recording_runner(
            argparse.Namespace(
                config=_write_probe_app(tmp_path),
                record_path=tmp_path / "out.json",
                force=True,
            )
        )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


# ---------------------------------------------------------------------------
# Trust posture: restricted default, attributable elevation, classification
# ---------------------------------------------------------------------------


def test_reconstruction_default_posture_and_trust_elevation(
    real_recording: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert handle_replay(_replay_args(real_recording)) == EXIT_SUCCESS
    out = capsys.readouterr().out
    assert "classification: executable" in out
    assert "trust stance: restricted (no --trust grant)" in out
    code = handle_replay(_replay_args(real_recording, trust="trusted"))
    assert code == EXIT_SUCCESS
    out = capsys.readouterr().out
    assert "trust stance: trusted (--trust grant attributed to this invocation)" in out
    assert "replay: verified" in out


def test_unknown_trust_spelling_is_usage_fault(real_recording: Path) -> None:
    assert (
        handle_replay(_replay_args(real_recording, trust="sudo"))
        == EXIT_USAGE_FAILURE
    )


# ---------------------------------------------------------------------------
# Terminal acquisition: only interactive scrub
# ---------------------------------------------------------------------------


class _ScriptedTerminal:
    def __init__(self) -> None:
        self.entered = False
        self.exited = False
        self.keys = iter(["n", "n", ""])

    def __enter__(self) -> "_ScriptedTerminal":
        self.entered = True
        return self

    def read_key(self) -> str:
        return next(self.keys)

    def __exit__(self, *exc: object) -> None:
        self.exited = True


def test_interactive_scrub_acquires_terminal_and_renders_stored_frames(
    real_recording: Path,
) -> None:
    terminal = _ScriptedTerminal()
    frames: list[int] = []
    code = handle_replay(
        _replay_args(real_recording, interactive=True),
        terminal_factory=lambda: terminal,
        presenter=lambda _scrubber, index: frames.append(index),
    )
    assert code == EXIT_SUCCESS
    assert terminal.entered and terminal.exited
    assert len(frames) >= 2
    assert frames == sorted(frames)


def test_verification_replay_never_acquires_terminal(real_recording: Path) -> None:
    def _fail_factory() -> LiveTerminalSession:
        raise AssertionError("verification replay must not acquire the terminal")

    assert handle_replay(
        _replay_args(real_recording), terminal_factory=_fail_factory
    ) == EXIT_SUCCESS


def test_interactive_scrub_without_terminal_is_usage_fault(
    real_recording: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = handle_replay(
        _replay_args(real_recording, interactive=True),
        terminal_factory=LiveTerminalSession,
    )
    assert code == EXIT_USAGE_FAILURE
    assert "live terminal" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Parser builders
# ---------------------------------------------------------------------------


def test_parser_builders_match_the_option_models() -> None:
    replay_parser = argparse.ArgumentParser(prog="replay")
    configure_replay_parser(replay_parser)
    args = replay_parser.parse_args(
        ["rec.json", "--replay-mode", "reconstruct", "--trust", "trusted"]
    )
    assert args.recording_path == Path("rec.json")
    assert args.replay_mode == "reconstruct"
    assert args.trust == "trusted"
    with pytest.raises(SystemExit) as exc:
        replay_parser.parse_args(["rec.json", "--replay-mode", "fastest"])
    assert exc.value.code == 2

    record_parser = argparse.ArgumentParser(prog="record")
    configure_record_parser(record_parser)
    record_args = record_parser.parse_args(["app.yaml", "out.json", "--force"])
    assert record_args.config == Path("app.yaml")
    assert record_args.record_path == Path("out.json")
    assert record_args.force is True
    fps_args = record_parser.parse_args(["app.yaml", "out.json", "--fps", "45"])
    assert fps_args.fps == 45
    for bad in ("0", "121"):
        with pytest.raises(SystemExit) as fps_exc:
            record_parser.parse_args(["app.yaml", "out.json", "--fps", bad])
        assert fps_exc.value.code == 2

    # The full capture-compatible run surface parses with the run-flag
    # helper's own dests, so the recording runner forwards the namespace
    # into the run flow untouched (Table 8.10 single contract).
    rich_record_args = record_parser.parse_args(
        [
            "app.yaml",
            "out.json",
            "--set",
            "answer=42",
            "--no-shell",
            "--profile",
            "core",
            "--trust",
            "trusted",
            "--strict",
            "--strict-stdio",
            "--theme",
            "night",
            "--state",
            "state.json",
            "--no-persist",
            "--plugin-path",
            "plugins",
            "--hardened-plugins",
            "--ascii",
            "--crash-report",
            "crash.json",
            "--export-diagnostics",
            "diagnostics.json",
            "--colors",
            "256",
        ]
    )
    assert rich_record_args.assignments == ["answer=42"]
    assert rich_record_args.no_shell is True
    assert rich_record_args.profile == "core"
    assert rich_record_args.trust == "trusted"
    assert rich_record_args.strict is True
    assert rich_record_args.strict_stdio is True
    assert rich_record_args.theme == "night"
    assert rich_record_args.state == Path("state.json")
    assert rich_record_args.no_persist is True
    assert rich_record_args.plugin_paths == [Path("plugins")]
    assert rich_record_args.hardened_plugins is True
    assert rich_record_args.ascii is True
    assert rich_record_args.crash_report == Path("crash.json")
    assert rich_record_args.export_diagnostics == Path("diagnostics.json")
    assert rich_record_args.colors == "256"
    bare_record_args = record_parser.parse_args(["app.yaml", "out.json"])
    for dest, default in (
        ("assignments", []),
        ("no_shell", False),
        ("profile", None),
        ("trust", None),
        ("strict", False),
        ("strict_stdio", False),
        ("fps", None),
        ("theme", None),
        ("state", None),
        ("no_persist", False),
        ("plugin_paths", []),
        ("hardened_plugins", False),
        ("ascii", False),
        ("render_once", False),
        ("safe_mode", False),
        ("crash_report", None),
        ("export_diagnostics", None),
        ("colors", "auto"),
        ("output_format", "text"),
    ):
        assert getattr(bare_record_args, dest) == default, dest
    with pytest.raises(SystemExit) as mutex_exc:
        record_parser.parse_args(
            ["app.yaml", "out.json", "--render-once", "--safe-mode"]
        )
    assert mutex_exc.value.code == 2


def test_replay_command_rejects_document_argument() -> None:
    replay_parser = argparse.ArgumentParser(prog="replay")
    configure_replay_parser(replay_parser)
    with pytest.raises(SystemExit) as exc:
        replay_parser.parse_args(["rec.json", "app.yaml"])
    assert exc.value.code == 2
