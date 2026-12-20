"""Declarative CLI acceptance tests (AVUI-CLI-002–004/007–009/011)."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml  # type: ignore[import-untyped]

import avui
import avui.cli as cli
from avui._agent_profile import release_identity_verdict
from avui.backend import CapabilityProfile
from avui.cli import main
from avui.config_schema import published_schema_text
from avui.core import Size
from avui.persistence import ApplicationRecorder
from avui.render import DisplayList
from avui.runtime import AppState

ROOT = Path(__file__).resolve().parents[2]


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


def headless_host_stub(options_seen: list[object]) -> type:
    """Build a host stand-in satisfying the asyncio headless-drive protocol.

    The headless capture path drives ``host.start()``, bounded settle
    pumps, ``session.run_cycle()`` to quiet, and a shutdown handshake;
    the stub captures the canonical startup streams so the finalized
    recording is non-empty and byte-comparable across spellings.
    """

    class Host:
        def __init__(
            self,
            _plan: object,
            _document: object,
            _path: Path,
            options: object,
            _backend: object = None,
        ) -> None:
            options_seen.append(options)
            self.options = options
            self._state = AppState.RUNNING

        def start(self) -> None:
            recorder = self.options.recording
            assert isinstance(recorder, ApplicationRecorder)
            recorder.capture_capabilities(1, CapabilityProfile())
            recorder.capture_frame(7, DisplayList(seq=2, size=Size(4, 1)))

        def close(self) -> None:
            return None

        @property
        def application(self) -> Host:
            return self

        @property
        def session(self) -> Host:
            return self

        @property
        def state(self) -> AppState:
            return self._state

        def drain(self, _bound: int) -> int:
            return 0

        def run_cycle(self) -> argparse.Namespace:
            return argparse.Namespace(did_work=False)

        def request_shutdown(self, _reason: str) -> None:
            self._state = AppState.TERMINATED

    return Host


def faulting_host_stub(expected_exit: int) -> type:
    """Build a host stand-in that captures startup streams, then faults.

    The run flow's ``finish`` finalizes the recording on every reachable
    exit, so a host fault raised after frames were captured still writes
    the partial recording and reaches the metadata report — the seam for
    the finalized-anyway parity contract across the record/run spellings.
    A content fault (exit 1) and an environment fault (exit 2) are both
    reachable this way, so the parity pin covers both exit categories.
    """

    class Host:
        def __init__(
            self,
            _plan: object,
            _document: object,
            _path: Path,
            options: object,
            _backend: object = None,
        ) -> None:
            self.options = options

        def start(self) -> None:
            recorder = self.options.recording
            assert isinstance(recorder, ApplicationRecorder)
            recorder.capture_capabilities(1, CapabilityProfile())
            recorder.capture_frame(7, DisplayList(seq=2, size=Size(4, 1)))
            raise cli.RuntimeHostError(
                "/runtime/backend",
                "fault injected mid-capture",
                environment_error=(expected_exit == 2),
            )

        def close(self) -> None:
            return None

    return Host


def test_render_once_reports_widget_construction_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "invalid-color.yaml"
    write_config(
        config,
        minimal_source(
            """views:
  main:
    children:
      - {type: label, id: title, text: Hello, style: {fg: red}}
"""
        ),
    )
    assert main(["run", str(config), "--trust", "trusted", "--render-once"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "widget 'title' at /views/main/children/0/style" in captured.err
    assert "Traceback" not in captured.err


@pytest.mark.parametrize("kind", ["app", "profiles", "lints"])
def test_schema_emits_exact_published_artifact(
    kind: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["schema", "--kind", kind]) == 0
    assert capsys.readouterr().out == published_schema_text(kind)


def test_schema_defaults_to_app_and_has_human_summary(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["schema"]) == 0
    assert capsys.readouterr().out == published_schema_text("app")

    assert main(["schema", "--kind", "profiles", "--format", "text"]) == 0
    assert capsys.readouterr().out == (
        "kind: profiles\nschema: avui.profiles/v1\nprofiles: 6\n"
    )


def test_version_reports_all_owned_versions_without_inventing_an_abi(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AVUI_DISTRIBUTION_VERSION", raising=False)
    profile = avui.agent_ui_profile()
    verdict = release_identity_verdict(
        profile.distribution_version, profile.build_identity
    )
    # In the clean development environment the metadata version,0.0.0,
    # resolves identically at import time and per lookup.
    assert profile.distribution_version == avui.__version__

    assert main(["version", "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report == {
        "schema": "avui.version/v1",
        "tool": {"name": "avui", "version": profile.distribution_version},
        "identity": {
            "version": profile.distribution_version,
            "buildIdentity": profile.build_identity,
            "status": verdict.status,
            "promotable": verdict.promotable,
            "reasons": list(verdict.reasons),
        },
        "artifacts": {
            "app": "avui.app/v1",
            "profiles": "avui.profiles/v1",
            "lints": "avui.lints/v1",
        },
        "abi": {"status": "not-published", "version": None},
    }
    # AGT-033: the placeholder source checkout is never promotable.
    assert report["identity"]["status"] == "placeholder"
    assert report["identity"]["promotable"] is False

    assert main(["version"]) == 0
    text = capsys.readouterr().out
    assert f"avui {profile.distribution_version}\n" in text
    assert (
        "distribution identity: "
        f"{profile.distribution_version} ({verdict.status})\n"
    ) in text
    assert "application schema: avui.app/v1\n" in text
    assert "profile matrix: avui.profiles/v1\n" in text
    assert "lint catalog: avui.lints/v1\n" in text
    assert "ABI: not-published\n" in text


def test_inspect_reports_resolved_document_references_graphs_and_provenance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    component = tmp_path / "component.yaml"
    write_config(
        component,
        "schema: avui.app/v1\n"
        "application: {name: Component, id: com.example.component, profile: trusted}\n"
        "providers: {base: {type: static, value: 7}}\n",
    )
    marker = tmp_path / "must-not-exist"
    config = tmp_path / "app.yaml"
    write_config(
        config,
        "schema: avui.app/v1\n"
        "application: {name: Demo, id: com.example.demo, profile: trusted}\n"
        "imports: [{from: component.yaml, as: metrics}]\n"
        "providers:\n"
        "  local: {type: static, value: 2}\n"
        "  combined: {type: combined, sources: [provider:metrics/base, provider:local]}\n"
        f"  job: {{type: command, argv: [/usr/bin/touch, {marker}]}}\n"
        "models:\n"
        "  host: {type: scalar}\n"
        "  child: {type: selection, host: model:host}\n"
        "bindings:\n"
        "  - {id: show, source: provider:combined.value, target: widget:status.text, transform: [to_number]}\n"
        "commands: {next: {command: command:list.cursor_move}}\n"
        "keymaps: [{key: n, command: command:next}]\n"
        "themes: [{name: night, styles: {}}]\n"
        "views:\n"
        "  main:\n"
        "    focus: apply\n"
        "    children:\n"
        "      - type: stack\n"
        "        id: root\n"
        "        children:\n"
        "          - {type: label, id: status, text: Ready, theme: theme:night}\n"
        "          - {type: button, id: apply, text: Apply, command: command:next}\n"
        "control: {mcp: {enabled: false}}\n",
    )

    assert main(["inspect", str(config), "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["schema"] == "avui.inspect/v1"
    assert report["ok"] is True
    assert report["profile"] == "trusted"
    assert report["trust"] == "inspect-only"
    assert report["classification"]["executable_artifact"] is True
    assert "imports" not in report["document"]
    assert report["document"]["providers"]["metrics/base"]["value"] == 7
    references = {item["object_path"]: item for item in report["references"]}
    assert references["/providers/combined/sources/0"]["target"] == "metrics/base"
    binding_target = references["/bindings/0/target"]
    assert binding_target["namespace"] == "widget"
    assert binding_target["target"] == "status"
    assert binding_target["property_path"] == "text"
    assert binding_target["origin"] == "document"
    assert binding_target["resolved"] is True
    assert references["/bindings/0/transform/0"]["origin"] == "registry"
    assert references["/commands/next/command"]["origin"] == "registry"
    provider_graph = report["graphs"]["providers"]
    assert [node["id"] for node in provider_graph["nodes"]] == [
        "combined",
        "job",
        "local",
        "metrics/base",
    ]
    assert {(edge["from"], edge["to"]) for edge in provider_graph["edges"]} == {
        ("local", "combined"),
        ("metrics/base", "combined"),
    }
    assert report["graphs"]["bindings"]["edges"][0]["id"] == "show"
    provider_path = next(
        item
        for item in report["provenance"]
        if item["object_path"] == "/providers/metrics~1base"
    )
    assert provider_path["location"]["file"] == str(component)
    assert provider_path["import_chain"][0]["file"] == str(config)
    assert report["control"] == {"mcp": {"enabled": False}}
    assert report["capability_profile"]["profile"] == "avui.capability/v1"
    assert report["capability_profile"]["controlPlane"]["operations"] == [
        "inspect",
        "list",
        "get",
        "watch",
        "command.invoke",
        "property.set",
        "focus.set",
        "selection.apply",
        "scroll.to",
        "input.inject",
        "provider.refresh",
        "binding.update",
        "model.export",
        "snapshot.capture",
        "snapshot.restore",
        "approval.decide",
        "lifecycle.control",
    ]
    assert report["capability_profile"]["protocols"]["mcp"]["present"] is False
    assert report["construction_plan"]["provider_order"] == [
        "metrics/base",
        "local",
        "combined",
        "job",
    ]
    assert not marker.exists()

    assert main(["inspect", str(config)]) == 0
    text = capsys.readouterr().out
    assert f"inspection: {config}\n" in text
    assert "profile: trusted\n" in text
    assert "classification: executable\n" in text
    assert "4 providers / 2 dependencies" in text
    assert not marker.exists()


def test_inspect_redacts_inline_sensitive_values_but_keeps_secret_references(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "secrets.yaml"
    write_config(
        config,
        minimal_source(
            "x-private:\n"
            "  token: do-not-print-this\n"
            '  credential: "${secret:vault/key}"\n'
        ),
    )
    assert main(["inspect", str(config), "--format", "json"]) == 0
    output = capsys.readouterr().out
    assert "do-not-print-this" not in output
    report = json.loads(output)
    assert report["document"]["x-private"] == {
        "credential": "${secret:vault/key}",
        "token": "[REDACTED]",
    }
    assert report["construction_plan"]["declarations"]["extensions"]["x-private"] == {
        "credential": "${secret:vault/key}",
        "token": "[REDACTED]",
    }


def test_inspect_reports_partial_content_errors_and_environment_faults(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    invalid = tmp_path / "invalid.yaml"
    write_config(
        invalid,
        "schema: avui.app/v1\n"
        "application: {name: Demo, id: bad, profile: core}\n"
        "bindings: [{id: broken, source: provider:missing, target: widget:nope.text}]\n",
    )
    assert main(["inspect", str(invalid), "--format", "json"]) == 1
    content = json.loads(capsys.readouterr().out)
    assert content["ok"] is False
    assert content["document"]["application"]["id"] == "bad"
    assert content["references"][0]["resolved"] is False
    assert "AVC-REFERENCE-DANGLING" in {item["code"] for item in content["diagnostics"]}

    missing = tmp_path / "missing.yaml"
    assert main(["inspect", str(missing), "--format", "json"]) == 2
    environment = json.loads(capsys.readouterr().out)
    assert environment["environment_error"] is True
    assert environment["document"] is None
    assert environment["diagnostics"][0]["code"] == "AVC-IO-READ"


def test_validate_and_check_emit_versioned_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "app.yaml"
    write_config(config, minimal_source())

    assert main(["validate", str(config), "--format", "json"]) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["schema"] == "avui.validation/v1"
    assert first["ok"] is True
    assert first["classification"] == {
        "executable_artifact": False,
        "requested_capabilities": [],
        "required_capabilities": [],
    }
    assert first["diagnostics"] == []

    assert main(["check", str(config), "--format", "json"]) == 0
    second = json.loads(capsys.readouterr().out)
    assert second == first


def test_validate_accumulates_content_errors_with_exit_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "bad.yaml"
    write_config(
        config,
        "schema: avui.app/v1\n"
        "application: {id: bad, profile: nowhere}\n"
        "unexpected: true\n",
    )
    assert main(["validate", str(config), "--format", "json"]) == 1
    report = json.loads(capsys.readouterr().out)
    codes = {item["code"] for item in report["diagnostics"]}
    assert report["ok"] is False
    assert report["environment_error"] is False
    assert {
        "AVC-STRUCTURE-REQUIRED",
        "AVC-STRUCTURE-PATTERN",
        "AVC-STRUCTURE-ENUM",
        "AVC-STRUCTURE-UNKNOWN",
        "AVC-REGISTRY-PROFILE",
    } <= codes


def test_validate_maps_io_faults_to_exit_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "missing.yaml"
    assert main(["validate", str(missing), "--format", "json"]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["environment_error"] is True
    assert report["diagnostics"][0]["code"] == "AVC-IO-READ"


def test_set_is_typed_and_strict_promotes_error_leaning_lints(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "arguments.yaml"
    write_config(
        config,
        minimal_source(
            'settings: {target_fps: "${arg:fps}"}\n'
            "views: {main: {children: [{type: label, id: title}]}}\n"
        ),
    )
    assert (
        main(
            [
                "validate",
                str(config),
                "--set",
                "fps=45",
                "--format",
                "json",
            ]
        )
        == 0
    )
    ordinary = json.loads(capsys.readouterr().out)
    focus = next(
        item for item in ordinary["diagnostics"] if item["code"] == "AVL-FOCUS-NONE"
    )
    assert focus["severity"] == "warning"

    assert (
        main(
            [
                "validate",
                str(config),
                "--set",
                "fps=45",
                "--strict",
                "--format",
                "json",
            ]
        )
        == 1
    )
    strict = json.loads(capsys.readouterr().out)
    promoted = next(
        item for item in strict["diagnostics"] if item["code"] == "AVL-FOCUS-NONE"
    )
    assert promoted["severity"] == "error"


def test_trust_and_no_shell_are_explicit_cli_gates(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    command = tmp_path / "command.yaml"
    write_config(
        command,
        "schema: avui.app/v1\n"
        "application: {name: Demo, id: com.example.demo, profile: trusted}\n"
        "providers: {job: {type: command, argv: [/bin/true]}}\n",
    )
    assert (
        main(
            [
                "validate",
                str(command),
                "--trust",
                "trusted",
                "--format",
                "json",
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["classification"]["executable_artifact"] is True
    assert report["classification"]["required_capabilities"] == ["process.execute"]

    shell = tmp_path / "shell.yaml"
    write_config(
        shell,
        "schema: avui.app/v1\n"
        "application: {name: Demo, id: com.example.demo, profile: trusted}\n"
        'providers: {job: {type: command, cmd: "printf ok", shell: true}}\n',
    )
    assert (
        main(
            [
                "validate",
                str(shell),
                "--trust",
                "trusted",
                "--no-shell",
                "--format",
                "json",
            ]
        )
        == 1
    )
    denied = json.loads(capsys.readouterr().out)
    assert "AVC-SECURITY-SHELL" in {item["code"] for item in denied["diagnostics"]}


def test_validate_never_executes_declared_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    marker = tmp_path / "must-not-exist"
    config = tmp_path / "hostile.yaml"
    write_config(
        config,
        "schema: avui.app/v1\n"
        "application: {name: Demo, id: com.example.demo, profile: trusted}\n"
        f"providers: {{job: {{type: command, argv: [/usr/bin/touch, {marker}]}}}}\n",
    )
    assert (
        main(
            [
                "validate",
                str(config),
                "--trust",
                "trusted",
                "--format",
                "json",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert not marker.exists()


# Covers AVUI-ARCH-002: the CLI runner drives the same semantic core.
def test_run_constructs_python_runtime_host_with_stable_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "app.yaml"
    write_config(config, minimal_source())
    calls: list[tuple[object, object, Path, object]] = []
    monkeypatch.setenv("TERM", "xterm-256color")

    class Host:
        def __init__(self, plan: object, document: object, path: Path, options: object):
            calls.append((plan, document, path, options))

        def __enter__(self) -> Host:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def run(self) -> None:
            return None

    monkeypatch.setattr(cli, "DeclarativeRuntimeHost", Host)
    assert (
        main(
            [
                "run",
                str(config),
                "--set",
                "answer=42",
                "--no-shell",
                "--profile",
                "core",
                "--trust",
                "trusted",
                "--strict",
                "--strict-stdio",
                "--fps",
                "45",
                "--theme",
                "night",
                "--state",
                str(tmp_path / "runtime-state.json"),
                "--no-persist",
                "--ascii",
                "--colors",
                "256",
            ]
        )
        == 0
    )
    assert len(calls) == 1 and calls[0][2] == config
    options = calls[0][3]
    assert options.target_fps == 45
    assert options.theme == "night"
    assert options.state_path == tmp_path / "runtime-state.json"
    assert options.persistence_enabled is False
    assert options.force_ascii is True
    assert options.colors == "256"
    assert options.session.strict_stdio is True


def test_record_command_and_run_flag_are_exact_equivalent_machine_surfaces(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = tmp_path / "app.yaml"
    write_config(config, minimal_source())
    monkeypatch.setenv("TERM", "xterm-256color")

    options_seen: list[object] = []
    monkeypatch.setattr(
        cli, "DeclarativeRuntimeHost", headless_host_stub(options_seen)
    )
    positional = tmp_path / "positional.json"
    flagged = tmp_path / "flagged.json"
    state = tmp_path / "runtime-state.json"
    # Table 8.10: `record` is exactly `run --record`, so the full
    # capture-compatible run surface rides on both spellings and reaches
    # the same RuntimeHostConfig fields.
    capture_flags = [
        "--fps",
        "45",
        "--theme",
        "night",
        "--state",
        str(state),
        "--set",
        "answer=42",
        "--no-persist",
        "--ascii",
        "--colors",
        "256",
    ]

    assert (
        main(
            [
                "record",
                str(config),
                str(positional),
                "--format",
                "json",
                *capture_flags,
            ]
        )
        == 0
    )
    positional_report = json.loads(capsys.readouterr().out)
    assert positional_report["$schema"] == "avui.record-metadata/v1"
    assert positional_report["streams"] == {
        "capabilities": 1,
        "clock": 1,
        "display": 1,
        "inputs": 0,
        "providers": 0,
    }

    assert (
        main(
            [
                "run",
                str(config),
                "--record",
                str(flagged),
                "--format",
                "json",
                *capture_flags,
            ]
        )
        == 0
    )
    flagged_report = json.loads(capsys.readouterr().out)
    assert flagged_report["streams"] == positional_report["streams"]
    positional_document = json.loads(positional.read_text(encoding="utf-8"))
    flagged_document = json.loads(flagged.read_text(encoding="utf-8"))
    assert positional_document == flagged_document
    assert len(options_seen) == 2
    for options in options_seen:
        assert options.target_fps == 45
        assert options.theme == "night"
        assert options.state_path == state
        assert options.persistence_enabled is False
        assert options.force_ascii is True
        assert options.colors == "256"


def test_record_and_run_accept_fps_with_shared_bounds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = tmp_path / "app.yaml"
    write_config(config, minimal_source())
    monkeypatch.setenv("TERM", "xterm-256color")

    options_seen: list[object] = []
    monkeypatch.setattr(
        cli, "DeclarativeRuntimeHost", headless_host_stub(options_seen)
    )
    # Table 8.10: `record` is exactly `run --record`, so both spellings
    # accept --fps and plumb the same host target_fps.
    assert (
        main(
            ["record", str(config), str(tmp_path / "positional.json"), "--fps", "45"]
        )
        == 0
    )
    assert (
        main(
            [
                "run",
                str(config),
                "--record",
                str(tmp_path / "flagged.json"),
                "--fps",
                "45",
            ]
        )
        == 0
    )
    assert [options.target_fps for options in options_seen] == [45, 45]

    # Out-of-range values fault at the parser on both spellings (exit 2),
    # matching the native CLI's validated_fps surface check.
    for bad in ("0", "121"):
        for argv in (
            ["record", str(config), str(tmp_path / "unused.json"), "--fps", bad],
            [
                "run",
                str(config),
                "--record",
                str(tmp_path / "unused.json"),
                "--fps",
                bad,
            ],
        ):
            with pytest.raises(SystemExit) as exit_error:
                main(argv)
            assert exit_error.value.code == 2


@pytest.mark.parametrize(
    "incompatible",
    [
        ["--render-once"],
        ["--safe-mode"],
        ["--crash-report", "crash.json"],
    ],
)
def test_record_run_flag_refusals_match_run_spelling_stderr_exactly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    incompatible: list[str],
) -> None:
    """Recognized run flags are rejected by the shared run check, verbatim.

    Table 8.10 makes the spellings one contract: ``record CONFIG PATH
    <flag>`` exits 2 with the exact stderr text of ``run CONFIG --record
    PATH <flag>`` — the message comes from the run flow's own check, and
    the record command adds no second diagnostic line.
    """

    config = tmp_path / "app.yaml"
    write_config(config, minimal_source())
    monkeypatch.setenv("TERM", "xterm-256color")
    target = tmp_path / "refused.json"

    assert main(["record", str(config), str(target), *incompatible]) == 2
    record_stderr = capsys.readouterr().err
    assert not target.exists()

    assert main(["run", str(config), "--record", str(target), *incompatible]) == 2
    run_stderr = capsys.readouterr().err

    assert record_stderr == run_stderr
    assert record_stderr.startswith("avui: ")


def test_record_content_validation_faults_match_run_spelling_stderr_exactly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Content validation failures are the run flow's report, verbatim.

    The common exit-1 path returns from the run flow before the recorder
    exists, so nothing was captured: Table 8.10 parity makes the record
    spelling print the same diagnostics as ``run <config> --record
    PATH`` — no second ``cannot finalize`` line, no metadata report,
    and no recording file on either spelling.
    """

    invalid = tmp_path / "invalid.yaml"
    write_config(invalid, "schema: avui.app/v1\napplication: {}\n")
    monkeypatch.setenv("TERM", "xterm-256color")

    def host_must_not_construct(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("an invalid document must not construct a host")

    monkeypatch.setattr(cli, "DeclarativeRuntimeHost", host_must_not_construct)
    record_target = tmp_path / "recorded.json"
    run_target = tmp_path / "flagged.json"

    assert main(["record", str(invalid), str(record_target)]) == 1
    record_captured = capsys.readouterr()
    assert not record_target.exists()

    assert main(["run", str(invalid), "--record", str(run_target)]) == 1
    run_captured = capsys.readouterr()
    assert not run_target.exists()

    assert record_captured.err == run_captured.err
    assert record_captured.err.startswith(str(invalid))
    assert "cannot finalize recording" not in record_captured.err
    assert record_captured.out == ""
    assert run_captured.out == ""


@pytest.mark.parametrize("expected_exit", [1, 2])
def test_record_and_run_report_a_finalized_capture_identically_on_midrun_faults(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    expected_exit: int,
) -> None:
    """A fault after capture still finalizes; both spellings report it alike.

    The run flow's ``finish`` finalizes the recording on every reachable
    exit, so a host fault that lands after frames were captured still
    writes the partial recording and prints its metadata report on the
    run spelling. The record spelling prints the same diagnostics
    (byte-identical stderr) plus its own renderer's report — the two
    renderers agree except for the self-referencing recording path — with
    no extra line, mirroring the exit category exactly. Both exit
    categories are pinned: a content fault (1) and an environment
    fault (2).
    """

    config = tmp_path / "app.yaml"
    write_config(config, minimal_source())
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setattr(
        cli, "DeclarativeRuntimeHost", faulting_host_stub(expected_exit)
    )
    record_target = tmp_path / "faulted-record.json"
    run_target = tmp_path / "faulted-run.json"

    assert (
        main(["record", str(config), str(record_target), "--format", "json"])
        == expected_exit
    )
    record_captured = capsys.readouterr()
    assert record_target.exists()

    assert (
        main(
            [
                "run",
                str(config),
                "--record",
                str(run_target),
                "--format",
                "json",
            ]
        )
        == expected_exit
    )
    run_captured = capsys.readouterr()
    assert run_target.exists()

    assert record_captured.err == run_captured.err
    assert record_captured.err.startswith("avui: ")
    record_report = json.loads(record_captured.out)
    run_report = json.loads(run_captured.out)
    assert record_report["$schema"] == "avui.record-metadata/v1"
    assert run_report["$schema"] == "avui.record-metadata/v1"
    # Each spelling printed its own renderer's JSON rendering of the
    # finalized metadata; the documents agree on every field except the
    # self-referencing recording path.
    record_report.pop("path")
    run_report.pop("path")
    assert record_report == run_report


def test_replay_and_run_replay_verify_without_loading_config_or_live_sources(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    recording = tmp_path / "recording.json"
    recorder = ApplicationRecorder(
        application_id="com.example.replay",
        application_version="1",
        configuration={"schema": "avui.app/v1"},
    )
    recorder.capture_capabilities(1, CapabilityProfile())
    recorder.capture_frame(9, DisplayList(seq=2, size=Size(3, 1)))
    recorder.finalize(recording)

    def host_must_not_construct(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("replay must not construct a live runtime host")

    monkeypatch.setattr(cli, "DeclarativeRuntimeHost", host_must_not_construct)
    # Stored verification (the recording above embeds no valid
    # reconstruction document, so `auto` reconstruction is unavailable —
    # the R4 outcome table maps that to exit 1).
    assert (
        main(
            [
                "replay",
                str(recording),
                "--replay-mode",
                "stored",
                "--format",
                "json",
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["$schema"] == "avui.replay-metadata/v1"
    assert report["ok"] is True
    assert report["frames_verified"] == 1
    assert report["live_sources_activated"] is False
    assert report["network_accessed"] is False

    # `run --replay` is exactly `replay` (Table 8.10): the same adapter
    # engines run, here without a stored-mode selector, so the embedded
    # invalid reconstruction document is reported unavailable (exit 1).
    assert main(["run", "--replay", str(recording)]) == 1
    text = capsys.readouterr().out
    assert "frames verified: 0\n" in text
    assert "outcome: reconstruction-unavailable\n" in text


def test_record_replay_validation_usage_and_environment_exit_codes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    invalid = tmp_path / "invalid.yaml"
    write_config(invalid, "schema: avui.app/v1\napplication: {}\n")
    output = tmp_path / "must-not-exist.json"

    def host_must_not_construct(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("invalid recording input must not construct a host")

    monkeypatch.setattr(cli, "DeclarativeRuntimeHost", host_must_not_construct)
    monkeypatch.setenv("TERM", "xterm-256color")
    assert main(["record", str(invalid), str(output)]) == 1
    assert not output.exists()
    capsys.readouterr()

    missing = tmp_path / "missing.json"
    assert main(["replay", str(missing)]) == 2
    assert "cannot read recording" in capsys.readouterr().err

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{}", encoding="utf-8")
    assert main(["replay", str(corrupt)]) == 1
    assert "invalid recording" in capsys.readouterr().err

    valid_config = tmp_path / "valid.yaml"
    write_config(valid_config, minimal_source())
    assert main(["run", str(valid_config), "--replay", str(corrupt)]) == 2
    assert "cannot be combined with a configuration" in capsys.readouterr().err

    assert main(["run", "--replay", str(corrupt), "--theme", "night"]) == 2
    assert "accepts only replay PATH" in capsys.readouterr().err

    # AVUI-BCK-010: a dumb terminal records headlessly (startup streams
    # only) instead of faulting on interactive acquisition.
    monkeypatch.setattr(cli, "DeclarativeRuntimeHost", headless_host_stub([]))
    monkeypatch.setenv("TERM", "dumb")
    assert main(["record", str(valid_config), str(output)]) == 0
    assert output.exists()


def test_run_loads_selected_repl_adapter_before_host_and_degrades_on_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plugin_root = tmp_path / "plugins"
    package_dir = plugin_root / "com.example.repl"
    package_dir.mkdir(parents=True)
    if os.name != "nt":
        plugin_root.chmod(0o700)
        package_dir.chmod(0o700)
    module = package_dir / "adapter.py"
    module.write_text(
        "def avui_repl_adapter_plugin(api):\n"
        "    api.register('example.complete', "
        "lambda config: (lambda request, sink: None))\n",
        encoding="utf-8",
    )
    manifest = package_dir / "com.example.repl.avui-repl-plugin.json"
    manifest.write_text(
        json.dumps(
            {
                "schema": "avui.repl-adapter-plugin/v1",
                "name": "com.example.repl",
                "version": "1.2.3",
                "publisher": "com.example",
                "framework": ">=0.0.0 <1.0.0",
                "module": "adapter.py",
                "adapters": [
                    {
                        "name": "example.complete",
                        "kind": "completion",
                        "schema": {
                            "type": "object",
                            "additionalProperties": False,
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    if os.name != "nt":
        module.chmod(0o600)
        manifest.chmod(0o600)
    config = tmp_path / "adapter-app.yaml"
    write_config(
        config,
        """schema: avui.app/v1
application: {name: Adapter Demo, id: com.example.adapter, profile: trusted}
plugins:
  - {name: com.example.repl, version: '^1.0.0', capabilities: []}
views:
  main:
    children:
      - {type: agent-composer, id: composer, completion_adapter: example.complete}
""",
    )
    host_configs: list[object] = []

    class Host:
        def __init__(
            self, _plan: object, _document: object, _path: Path, options: object
        ) -> None:
            host_configs.append(options)

        def __enter__(self) -> Host:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def run(self) -> None:
            return None

    monkeypatch.setattr(cli, "DeclarativeRuntimeHost", Host)
    monkeypatch.setenv("TERM", "xterm-256color")
    command = [
        "run",
        str(config),
        "--trust",
        "trusted",
        "--plugin-path",
        str(plugin_root),
    ]
    assert main(command) == 0
    captured = capsys.readouterr()
    assert "optional adapter disabled" not in captured.err
    loaded = host_configs[-1]
    assert loaded.repl_adapter_registry.names == ("example.complete",)
    assert loaded.agent_completion_registry.lookup("example.complete") is not None

    module.write_text(
        "def avui_repl_adapter_plugin(api):\n"
        "    raise RuntimeError('adapter unavailable')\n",
        encoding="utf-8",
    )
    if os.name != "nt":
        module.chmod(0o600)
    assert main(command) == 0
    captured = capsys.readouterr()
    assert "optional adapter disabled: adapter unavailable" in captured.err
    failed = host_configs[-1]
    assert failed.repl_adapter_registry.names == ()
    assert failed.agent_completion_registry.lookup("example.complete") is None


def test_run_render_once_is_in_process_exact_and_provider_inert(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    marker = tmp_path / "provider-must-not-run"
    config = tmp_path / "plain.yaml"
    write_config(
        config,
        minimal_source(
            "providers:\n"
            f"  dangerous: {{type: command, argv: [/usr/bin/touch, {marker}]}}\n"
            "views:\n"
            "  main:\n"
            "    children:\n"
            "      - type: stack\n"
            "        id: root\n"
            "        children:\n"
            "          - {type: label, id: hello, text: Hello plain text}\n"
            "          - {type: progress-bar, id: meter, min: 0, max: 100, value: 50}\n"
        ),
    )
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setattr(
        cli,
        "DeclarativeRuntimeHost",
        lambda *_args: pytest.fail("render-once must not construct the live host"),
    )
    assert (
        main(
            [
                "run",
                str(config),
                "--profile",
                "dashboard",
                "--trust",
                "trusted",
                "--render-once",
                "--ascii",
            ]
        )
        == 0
    )
    captured = capsys.readouterr()
    assert "using render-once/plain-text mode" in captured.err
    lines = captured.out.splitlines()
    assert lines[0] == "Hello plain text"
    assert lines[1] == "#" * 39 + "50" + "-" * 39
    assert len(lines) == 24
    assert "\x1b" not in captured.out
    assert not marker.exists()

    external = tmp_path / "external-theme.yaml"
    write_config(
        external,
        "schema: avui.theme/v1\n"
        "name: external\n"
        "version: 1.0.0\n"
        "glyphs: {requested: ascii, sets: [ascii]}\n",
    )
    assert (
        main(
            [
                "run",
                str(config),
                "--trust",
                "trusted",
                "--profile",
                "dashboard",
                "--theme",
                str(external),
                "--render-once",
            ]
        )
        == 0
    )
    assert "Hello plain text" in capsys.readouterr().out
    assert not marker.exists()


def test_run_term_dumb_uses_in_process_ascii_rendering(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = tmp_path / "dumb.yaml"
    write_config(
        config,
        minimal_source(
            "views: {main: {children: [{type: label, id: hello, text: Dumb mode}]}}\n"
        ),
    )
    monkeypatch.setenv("TERM", "dumb")
    monkeypatch.setattr(
        cli,
        "DeclarativeRuntimeHost",
        lambda *_args: pytest.fail("TERM=dumb must not construct the live host"),
    )
    assert main(["run", str(config), "--trust", "trusted"]) == 0
    captured = capsys.readouterr()
    assert captured.out.startswith("Dumb mode\n")
    assert captured.out.isascii()
    assert "TERM=dumb; using render-once/plain-text mode" in captured.err


def test_run_safe_mode_is_in_process_and_provider_inert(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    config = tmp_path / "app.yaml"
    marker = tmp_path / "provider-must-not-run"
    write_config(
        config,
        minimal_source(
            "providers:\n"
            f"  job: {{type: command, argv: [/usr/bin/touch, {marker}]}}\n"
            "commands:\n"
            "  refresh: {command: command:app.quit}\n"
            "views:\n"
            "  main:\n"
            "    children: [{type: label, id: greeting, text: hello}]\n"
        ),
    )
    monkeypatch.setattr(
        cli,
        "DeclarativeRuntimeHost",
        lambda *_args: pytest.fail("safe mode must not construct the live host"),
    )
    assert main(["run", str(config), "--safe-mode"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out == (
        "AVUI safe mode\n"
        "configuration: valid\n"
        "application: com.example.demo\n"
        "profile: core\n"
        "classification: executable\n"
        "views: 1\n"
        "widgets: 1\n"
        "providers: disabled (1 declared)\n"
        "commands: disabled (1 declared)\n"
        "plugins: disabled (0 declared)\n"
        "control transports: disabled\n"
        "terminal: not acquired\n"
        "crash report: none\n"
        "crash summary: none\n"
        "diagnostics export: not requested\n"
    )
    assert not marker.exists()


def test_safe_mode_summarizes_crash_and_exports_diagnostics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    config = tmp_path / "app.yaml"
    write_config(
        config,
        minimal_source(
            "views:\n"
            "  main:\n"
            "    children: [{type: label, id: greeting, text: hello}]\n"
        ),
    )
    crash_path = tmp_path / "input" / "demo.crash.json"
    cli.write_crash_report(
        crash_path,
        cli.build_crash_report(
            application_id="com.example.demo",
            application_version="1.0.0",
            lifecycle_state="failed",
            error=RuntimeError("provider failed"),
            created_at="2026-09-01T12:00:00.000Z",
        ),
    )
    export_path = tmp_path / "output" / "diagnostics.json"

    assert (
        main(
            [
                "run",
                str(config),
                "--safe-mode",
                "--crash-report",
                str(crash_path),
                "--export-diagnostics",
                str(export_path),
            ]
        )
        == 0
    )
    captured = capsys.readouterr()
    assert captured.err == ""
    assert f"crash report: {crash_path}\n" in captured.out
    assert "crash summary: RuntimeError: provider failed\n" in captured.out
    assert f"diagnostics export: {export_path.absolute()}\n" in captured.out
    exported = json.loads(export_path.read_text(encoding="utf-8"))
    assert exported["schema"] == "avui.diagnostics/v1"
    assert exported["runtimeServices"] == "disabled"
    assert exported["terminal"] == "not-acquired"
    assert exported["crashReport"]["schema"] == "avui.crash/v1"


def test_live_fatal_report_is_written_only_after_host_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("TERM", "xterm-256color")
    config = tmp_path / "app.yaml"
    state_path = tmp_path / "state" / "snapshot.json"
    write_config(
        config,
        minimal_source(
            "views:\n"
            "  main:\n"
            "    children: [{type: label, id: greeting, text: hello}]\n"
        ),
    )
    observations: list[str] = []

    class FakeState:
        value = "terminated"

    class FakeApplication:
        state = FakeState()

    class FailingHost:
        application = FakeApplication()
        diagnostics = ["bounded diagnostic"]

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def __enter__(self) -> FailingHost:
            return self

        def __exit__(self, *_args: object) -> None:
            observations.append("closed")

        def run(self) -> None:
            observations.append("run")
            raise RuntimeError("secret failure detail")

    real_write = cli.write_crash_report

    def observed_write(path: Path, report: dict[str, object]) -> Path:
        observations.append("write")
        return real_write(path, report)

    monkeypatch.setattr(cli, "DeclarativeRuntimeHost", FailingHost)
    monkeypatch.setattr(cli, "write_crash_report", observed_write)
    assert main(["run", str(config), "--state", str(state_path)]) == 1
    captured = capsys.readouterr()
    crash_path = state_path.parent / "com.example.demo.crash.json"
    assert observations == ["run", "closed", "write"]
    assert captured.err.endswith(
        f"avui: fatal error; crash report: {crash_path.absolute()}\n"
    )
    assert "secret failure detail" not in captured.err
    report = json.loads(crash_path.read_text(encoding="utf-8"))
    assert report["lifecycleState"] == "terminated"
    assert report["recentEvents"][-1]["summary"] == "bounded diagnostic"


@pytest.mark.parametrize("native", [False, True], ids=["python", "native"])
def test_explain_layout_selects_a_named_view(native: bool) -> None:
    runner = ROOT / "build/cpp/avui-run"
    if native and not runner.is_file():
        pytest.skip("native declarative runner was not built")
    command = [str(runner)] if native else [sys.executable, "-m", "avui"]
    config = ROOT / "examples/declarative/studio/travessia.yaml"
    args = [*command, "explain-layout", str(config), "--widget", "#voltar", "--format", "json"]
    for view in ("main", "missing", "return"):
        result = subprocess.run(
            [*args, "--view", view], text=True, capture_output=True, timeout=30
        )
        assert result.returncode == (0 if view == "return" else 1), result.stderr
        if view == "return":
            report = json.loads(result.stdout)
            assert report["view"] == view
            assert '"voltar"' in json.dumps(report["roots"])
        else:
            assert "Traceback" not in result.stderr


# Covers AVUI-CFG-030: explain-layout reports the stable JSON derivation
# (avui.layout-explanation/v1) from the file alone, never executing
# providers or constructing the live host.
def test_explain_layout_runs_in_process_with_selector_and_stable_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = tmp_path / "app.yaml"
    marker = tmp_path / "provider-must-not-run"
    write_config(
        config,
        minimal_source(
            "providers:\n"
            f"  job: {{type: command, argv: [/usr/bin/touch, {marker}]}}\n"
            "views:\n"
            "  main:\n"
            "    children:\n"
            "      - type: stack\n"
            "        id: root\n"
            "        children:\n"
            "          - {type: label, id: title, text: Hello}\n"
            "          - {type: button, id: action, text: Go}\n"
        ),
    )
    monkeypatch.setattr(
        cli,
        "DeclarativeRuntimeHost",
        lambda *_args: pytest.fail(
            "layout explanation must not construct the live host"
        ),
    )
    assert (
        main(
            [
                "explain-layout",
                str(config),
                "--widget",
                "Label",
                "--format",
                "json",
            ]
        )
        == 0
    )
    captured = capsys.readouterr()
    assert captured.err == ""
    report = json.loads(captured.out)
    assert report["schema"] == "avui.layout-explanation/v1"
    assert report["config"] == str(config)
    assert report["view"] == "main"
    assert report["viewport"] == {"width": 80, "height": 24}
    assert report["epoch"] == 0
    assert report["pass"] == 2
    assert report["settled"] is True
    assert report["selector"] == "Label"
    assert report["roots"][0]["id"] == "root"
    assert [child["id"] for child in report["roots"][0]["children"]] == ["title"]
    assert report["roots"][0]["children"][0]["selected"] is True
    assert not marker.exists()

    assert main(["explain-layout", str(config), "--widget", "#missing"]) == 1
    assert "matched no widgets" in capsys.readouterr().err
    assert main(["explain-layout", str(config), "--widget", "???"]) == 2
    assert "invalid --widget selector" in capsys.readouterr().err


def test_doctor_runs_in_process_with_stable_diagnostic_flags(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first = tmp_path / "plugins-a"
    second = tmp_path / "plugins-b"
    first.mkdir()
    second.mkdir()
    assert (
        main(
            [
                "doctor",
                "--plugin-path",
                str(first),
                "--plugin-path",
                str(second),
                "--format",
                "json",
            ]
        )
        == 0
    )
    captured = capsys.readouterr()
    assert captured.err == ""
    report = json.loads(captured.out)
    assert report["schema"] == "avui.doctor/v1"
    assert report["capability_profile"]["profile"] == "avui.capability/v1"
    assert report["capability_profile"]["controlPlane"]["operations"] == [
        "inspect",
        "list",
        "get",
        "watch",
        "command.invoke",
        "property.set",
        "focus.set",
        "selection.apply",
        "scroll.to",
        "input.inject",
        "provider.refresh",
        "binding.update",
        "model.export",
        "snapshot.capture",
        "snapshot.restore",
        "approval.decide",
        "lifecycle.control",
    ]
    checks = {item["id"]: item for item in report["checks"]}
    persistence = checks["persistence.policy"]
    assert persistence["details"]["default_max_size_bytes"] == 16 * 1024 * 1024
    assert persistence["details"]["default_write_interval_ms"] == 5_000
    assert persistence["details"]["state_override_flag"] == "--state"
    assert persistence["details"]["disable_flag"] == "--no-persist"
    assert [item["path"] for item in checks["plugins.hygiene"]["details"]["paths"]] == [
        str(first),
        str(second),
    ]

    assert main(["doctor"]) == 0
    assert capsys.readouterr().out.startswith("AVUI doctor: ")


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission observations")
def test_python_doctor_is_read_only_and_reports_degraded_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_base = tmp_path / "config-base-is-a-file"
    state_base = tmp_path / "state-base-is-a-file"
    config_base.write_text("config sentinel", encoding="utf-8")
    state_base.write_text("state sentinel", encoding="utf-8")
    unsafe_plugins = tmp_path / "unsafe-plugins"
    unsafe_plugins.mkdir()
    unsafe_plugins.chmod(0o777)
    (unsafe_plugins / "keep.txt").write_text("unchanged", encoding="utf-8")
    missing_plugins = tmp_path / "missing-plugins"

    def snapshot() -> list[tuple[str, str, int, bytes | None]]:
        values: list[tuple[str, str, int, bytes | None]] = []
        for path in sorted(tmp_path.rglob("*")):
            values.append(
                (
                    str(path.relative_to(tmp_path)),
                    "directory" if path.is_dir() else "file",
                    path.stat().st_mode & 0o7777,
                    path.read_bytes() if path.is_file() else None,
                )
            )
        return values

    monkeypatch.setenv("TERM", "dumb")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_base))
    monkeypatch.setenv("XDG_STATE_HOME", str(state_base))
    before = snapshot()
    assert (
        main(
            [
                "doctor",
                "--plugin-path",
                str(unsafe_plugins),
                "--plugin-path",
                str(missing_plugins),
                "--format",
                "json",
            ]
        )
        == 0
    )
    captured = capsys.readouterr()
    assert captured.err == ""
    assert "\x1b" not in captured.out
    report = json.loads(captured.out)
    assert report["status"] == "degraded"
    checks = {item["id"]: item for item in report["checks"]}
    assert set(checks) == {
        "terminal.capabilities",
        "backend.availability",
        "paths.permissions",
        "persistence.policy",
        "plugins.hygiene",
        "secrets.reachability",
    }
    assert (
        checks["terminal.capabilities"]["details"]["capabilities"]["terminal"]["term"]
        == "dumb"
    )
    assert checks["backend.availability"]["details"]["backends"][0]["name"] == (
        "headless"
    )
    assert all(
        not item["healthy"] for item in checks["paths.permissions"]["details"]["paths"]
    )
    plugin_paths = checks["plugins.hygiene"]["details"]["paths"]
    assert plugin_paths[0]["group_or_world_writable"] is True
    assert plugin_paths[0]["healthy"] is False
    assert plugin_paths[1]["exists"] is False
    assert checks["secrets.reachability"]["status"] == "not-configured"
    assert snapshot() == before
    assert not missing_plugins.exists()


def test_run_defaults_to_restricted_python_host_and_reports_environment_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("TERM", "xterm-256color")
    config = tmp_path / "app.yaml"
    write_config(config, minimal_source())
    calls: list[object] = []

    class Host:
        def __init__(self, plan: object, *_args: object):
            calls.append(plan)

        def __enter__(self) -> Host:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def run(self) -> None:
            return None

    monkeypatch.setattr(cli, "DeclarativeRuntimeHost", Host)
    assert main(["run", str(config)]) == 0
    assert len(calls) == 1

    class BrokenHost(Host):
        def __init__(self, *_args: object):
            raise cli.RuntimeHostError(
                "/runtime/backend", "no terminal", environment_error=True
            )

    monkeypatch.setattr(cli, "DeclarativeRuntimeHost", BrokenHost)
    assert main(["run", str(config)]) == 2
    assert "no terminal" in capsys.readouterr().err


def test_native_runner_preserves_usage_environment_and_content_exit_codes(
    tmp_path: Path,
) -> None:
    runner = ROOT / "build" / "cpp" / "avui-run"
    if not runner.is_file():
        pytest.skip("native ANSI/VT runner was not built")

    help_result = subprocess.run(
        [runner, "--help"], check=False, capture_output=True, text=True
    )
    assert help_result.returncode == 0
    assert help_result.stdout.startswith("usage: avui")

    usage = subprocess.run(
        [runner, "--invented"], check=False, capture_output=True, text=True
    )
    assert usage.returncode == 2
    assert "unknown command" in usage.stderr

    missing = subprocess.run(
        [runner, "run", tmp_path / "missing.yaml"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert missing.returncode == 2
    assert "AVC-IO-READ" in missing.stderr

    invalid = tmp_path / "invalid.yaml"
    write_config(invalid, "schema: avui.app/v1\napplication: {id: bad}\n")
    rejected = subprocess.run(
        [runner, "run", invalid], check=False, capture_output=True, text=True
    )
    assert rejected.returncode == 1
    assert "AVC-STRUCTURE-REQUIRED" in rejected.stderr

    valid = tmp_path / "valid.yaml"
    write_config(valid, minimal_source())
    inspect_only = subprocess.run(
        [runner, "run", valid, "--trust", "inspect-only"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert inspect_only.returncode == 1
    assert "trust=inspect-only (explicit)" in inspect_only.stderr
    assert "does not permit execution" in inspect_only.stderr


@pytest.mark.skipif(os.name == "nt", reason="requires a POSIX pseudo-terminal")
def test_native_runner_exits_after_one_interactive_lifecycle(tmp_path: Path) -> None:
    import errno
    import fcntl
    import pty
    import select
    import struct
    import termios
    import time

    runner = ROOT / "build" / "cpp" / "avui-run"
    if not runner.is_file():
        pytest.skip("native ANSI/VT runner was not built")

    plugin_source = (
        ROOT
        / "build"
        / "cpp"
        / "tests"
        / (
            "avui_repl_adapter_test_plugin.dll"
            if os.name == "nt"
            else "avui_repl_adapter_test_plugin.so"
        )
    )
    if not plugin_source.is_file():
        pytest.skip("native REPL adapter test module was not built")
    plugin_root = tmp_path / "plugins"
    package_dir = plugin_root / "com.example.repl"
    package_dir.mkdir(parents=True)
    plugin_module = package_dir / plugin_source.name
    plugin_module.write_bytes(plugin_source.read_bytes())
    manifest = package_dir / "com.example.repl.avui-repl-plugin.json"
    manifest.write_text(
        json.dumps(
            {
                "schema": "avui.repl-adapter-plugin/v1",
                "name": "com.example.repl",
                "version": "1.2.3",
                "publisher": "com.example",
                "framework": ">=0.0.0 <1.0.0",
                "module": plugin_module.name,
                "adapters": [
                    {
                        "name": f"example.{kind}",
                        "kind": spelling,
                        "schema": {
                            "type": "object",
                            "additionalProperties": False,
                        },
                    }
                    for kind, spelling in (
                        ("line", "line-editing"),
                        ("complete", "completion"),
                        ("history", "history-import"),
                        ("events", "event-stream"),
                    )
                ],
            }
        ),
        encoding="utf-8",
    )
    plugin_root.chmod(0o700)
    package_dir.chmod(0o700)
    plugin_module.chmod(0o500)
    manifest.chmod(0o600)

    config = tmp_path / "interactive.yaml"
    write_config(
        config,
        """schema: avui.app/v1
application: {name: Adapter Demo, id: com.example.adapter, profile: trusted}
plugins:
  - name: com.example.repl
    version: '^1.0.0'
    capabilities: []
    path: plugins/com.example.repl/com.example.repl.avui-repl-plugin.json
views:
  main:
    children:
      - type: stack
        id: surface
        children:
          - {type: agent-composer, id: composer, completion_adapter: example.complete}
          - {type: label, id: ready, text: Ready}
""",
    )

    master_fd, slave_fd = pty.openpty()
    fcntl.ioctl(
        slave_fd,
        termios.TIOCSWINSZ,
        struct.pack("HHHH", 24, 80, 0, 0),
    )

    def acquire_controlling_terminal() -> None:
        os.setsid()
        fcntl.ioctl(slave_fd, termios.TIOCSCTTY, 0)

    process = subprocess.Popen(
        [
            runner,
            "run",
            config,
            "--trust",
            "trusted",
            "--plugin-path",
            plugin_root,
            "--hardened-plugins",
        ],
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        close_fds=True,
        preexec_fn=acquire_controlling_terminal,
        env={**os.environ, "TERM": "xterm-256color"},
    )
    os.close(slave_fd)
    output = bytearray()
    input_sent = False
    deadline = time.monotonic() + 10.0
    try:
        while process.poll() is None and time.monotonic() < deadline:
            readable, _, _ = select.select([master_fd], [], [], 0.1)
            if readable:
                try:
                    output.extend(os.read(master_fd, 65536))
                except OSError as error:
                    if error.errno != errno.EIO:
                        raise
                    break
            if not input_sent and b"Ready" in output:
                os.write(master_fd, b"\x1b[21~")  # Emergency F10 -> app.quit
                input_sent = True
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=2.0)
        os.close(master_fd)

    transcript = output.decode("utf-8", errors="replace")
    assert input_sent, transcript
    assert process.returncode == 0, transcript
    assert "optional adapter disabled" not in transcript
    assert "runtime environment failure" not in transcript


def test_core_only_runner_retains_every_backend_neutral_mode(tmp_path: Path) -> None:
    runner = ROOT / "build" / "cpp" / "avui-run-core-only"
    if not runner.is_file():
        pytest.skip("core-only native runner test target was not built")

    config = tmp_path / "core-only.yaml"
    write_config(
        config,
        minimal_source(
            "views:\n"
            "  main:\n"
            "    children: [{type: label, id: ready, text: Core only}]\n"
        ),
    )
    environment = {**os.environ, "TERM": "xterm-256color"}

    help_result = subprocess.run(
        [runner, "--help"], check=False, capture_output=True, text=True
    )
    assert help_result.returncode == 0

    safe = subprocess.run(
        [runner, "run", config, "--safe-mode"],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    assert safe.returncode == 0
    assert "terminal: not acquired" in safe.stdout

    rendered = subprocess.run(
        [runner, "run", config, "--render-once"],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    assert rendered.returncode == 0
    assert "Core only" in rendered.stdout
    assert "\x1b" not in rendered.stdout

    explained = subprocess.run(
        [runner, "explain-layout", config, "--format", "json"],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    assert explained.returncode == 0
    assert json.loads(explained.stdout)["schema"] == "avui.layout-explanation/v1"

    doctor = subprocess.run(
        [runner, "doctor", "--format", "json"],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    assert doctor.returncode == 0
    checks = {item["id"]: item for item in json.loads(doctor.stdout)["checks"]}
    backends = {
        item["name"]: item
        for item in checks["backend.availability"]["details"]["backends"]
    }
    assert backends["headless"]["usable"] is True
    assert backends["ansi-vt"]["compiled"] is False

    interactive = subprocess.run(
        [runner, "run", config],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    assert interactive.returncode == 2
    assert "interactive ANSI/VT backend was not built" in interactive.stderr
    assert "\x1b" not in interactive.stdout + interactive.stderr


def test_native_runner_renders_plain_text_explicitly_and_for_term_dumb(
    tmp_path: Path,
) -> None:
    runner = ROOT / "build" / "cpp" / "avui-run"
    if not runner.is_file():
        pytest.skip("native ANSI/VT runner was not built")

    marker = tmp_path / "provider-must-not-run"
    config = tmp_path / "plain.yaml"
    write_config(
        config,
        minimal_source(
            "providers:\n"
            f"  dangerous: {{type: command, argv: [/usr/bin/touch, {marker}]}}\n"
            "views:\n"
            "  main:\n"
            "    children:\n"
            "      - type: stack\n"
            "        id: root\n"
            "        children:\n"
            "          - {type: label, id: hello, text: Hello plain text}\n"
            "          - {type: progress-bar, id: meter, min: 0, max: 100, value: 50}\n"
        ),
    )

    explicit_env = os.environ.copy()
    explicit_env["TERM"] = "xterm-256color"
    explicit = subprocess.run(
        [
            runner,
            "run",
            config,
            "--profile",
            "dashboard",
            "--trust",
            "trusted",
            "--render-once",
            "--ascii",
        ],
        check=False,
        capture_output=True,
        text=True,
        env=explicit_env,
    )
    assert explicit.returncode == 0
    assert "Hello plain text" in explicit.stdout
    assert "#" in explicit.stdout
    assert "\x1b" not in explicit.stdout
    assert "using render-once/plain-text mode" in explicit.stderr
    assert not marker.exists()

    dumb_env = os.environ.copy()
    dumb_env["TERM"] = "dumb"
    dumb_env["LC_ALL"] = "C"
    automatic = subprocess.run(
        [runner, "run", config, "--profile", "dashboard", "--trust", "trusted"],
        check=False,
        capture_output=True,
        text=True,
        env=dumb_env,
    )
    assert automatic.returncode == 0
    assert "Hello plain text" in automatic.stdout
    assert "#" in automatic.stdout
    assert "\x1b" not in automatic.stdout
    assert automatic.stdout.isascii()
    assert "TERM=dumb; using render-once/plain-text mode" in automatic.stderr
    assert not marker.exists()


def test_native_runner_safe_mode_validates_without_starting_runtime_services(
    tmp_path: Path,
) -> None:
    runner = ROOT / "build" / "cpp" / "avui-run"
    if not runner.is_file():
        pytest.skip("native ANSI/VT runner was not built")

    marker = tmp_path / "provider-must-not-run"
    config = tmp_path / "safe.yaml"
    write_config(
        config,
        "schema: avui.app/v1\n"
        "application: {name: Recovery, id: com.example.recovery, profile: dashboard}\n"
        "providers:\n"
        f"  dangerous: {{type: command, argv: [/usr/bin/touch, {marker}]}}\n"
        "commands: {quit: {command: command:app.quit}}\n"
        "views:\n"
        "  main:\n"
        "    children: [{type: label, id: status, text: Never constructed}]\n",
    )

    result = subprocess.run(
        [runner, "run", config, "--safe-mode"],
        check=False,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "TERM": "xterm-256color",
            "XDG_STATE_HOME": str(tmp_path / "state"),
        },
    )
    assert result.returncode == 0
    assert not marker.exists()
    assert "trust=inspect-only (safe-mode)" in result.stderr
    assert result.stdout == (
        "AVUI safe mode\n"
        "configuration: valid\n"
        "application: com.example.recovery\n"
        "profile: dashboard\n"
        "classification: executable\n"
        "views: 1\n"
        "widgets: 1\n"
        "providers: disabled (1 declared)\n"
        "commands: disabled (1 declared)\n"
        "plugins: disabled (0 declared)\n"
        "control transports: disabled\n"
        "terminal: not acquired\n"
        "crash report: none\n"
        "crash summary: none\n"
        "diagnostics export: not requested\n"
    )
    assert "\x1b" not in result.stdout

    crash_path = tmp_path / "input" / "native.crash.json"
    cli.write_crash_report(
        crash_path,
        cli.build_crash_report(
            application_id="com.example.recovery",
            application_version="1.0.0",
            lifecycle_state="failed",
            error=RuntimeError("native recovery fixture"),
            created_at="2026-09-01T12:00:00.000Z",
        ),
    )
    export_path = tmp_path / "output" / "native-diagnostics.json"
    inspected = subprocess.run(
        [
            runner,
            "run",
            config,
            "--safe-mode",
            "--crash-report",
            crash_path,
            "--export-diagnostics",
            export_path,
        ],
        check=False,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "TERM": "xterm-256color",
            "XDG_STATE_HOME": str(tmp_path / "state"),
        },
    )
    assert inspected.returncode == 0
    assert f"crash report: {crash_path}\n" in inspected.stdout
    assert "crash summary: RuntimeError: native recovery fixture\n" in inspected.stdout
    exported = json.loads(export_path.read_text(encoding="utf-8"))
    assert exported["schema"] == "avui.diagnostics/v1"
    assert exported["runtimeServices"] == "disabled"

    incompatible = subprocess.run(
        [runner, "run", config, "--safe-mode", "--render-once"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert incompatible.returncode == 2
    assert "cannot be combined" in incompatible.stderr


def test_native_runner_runtime_failure_writes_crash_pointer(
    tmp_path: Path,
) -> None:
    runner = ROOT / "build" / "cpp" / "avui-run"
    if not runner.is_file():
        pytest.skip("native ANSI/VT runner was not built")
    config = tmp_path / "fatal.yaml"
    write_config(
        config,
        minimal_source(
            "views:\n  main:\n    children: [{type: label, id: status, text: Ready}]\n"
        ),
    )
    state_root = tmp_path / "state"

    result = subprocess.run(
        [runner, "run", config],
        check=False,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "TERM": "xterm-256color",
            "XDG_STATE_HOME": str(state_root),
        },
    )
    crash_path = (
        state_root / "avui" / "com.example.demo" / "com.example.demo.crash.json"
    )
    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr.count("avui: fatal error; crash report:") == 1
    assert result.stderr.endswith(f"crash report: {crash_path}\n")
    assert "runtime environment failure" not in result.stderr
    report = json.loads(crash_path.read_text(encoding="utf-8"))
    assert report["schema"] == "avui.crash/v1"
    assert report["application"]["id"] == "com.example.demo"
    assert report["retention"]["payloadPolicy"] == "metadata-only"

    if sys.platform == "linux":
        prefix = result.stderr.partition("avui: fatal error;")[0].encode()
        _check_watchdog_after_restoration(runner, config, tmp_path / "slow", prefix)


def _check_watchdog_after_restoration(
    runner: Path, config: Path, state: Path, prefix: bytes
) -> None:
    """Hold the crash pointer in a full pipe and deliver a late watchdog tick."""
    import fcntl
    import signal
    import time

    report = state / "avui/com.example.demo/com.example.demo.crash.json"
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, "rb", buffering=0) as reader, os.fdopen(
        write_fd, "wb", buffering=0
    ) as writer:
        # Leave space only for the CLI diagnostics preceding the fatal line.
        capacity = fcntl.fcntl(write_fd, fcntl.F_SETPIPE_SZ, 4096)
        padding = b"." * (capacity - len(prefix))
        assert writer.write(padding) == len(padding)
        with subprocess.Popen(
            [runner, "run", config],
            env={**os.environ, "TERM": "xterm-256color", "XDG_STATE_HOME": str(state)},
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=writer,
        ) as child:
            writer.close()
            try:
                deadline = time.monotonic() + 30
                while not report.exists() and time.monotonic() < deadline:
                    assert child.poll() is None
                    time.sleep(0.005)
                assert report.exists()
                # No real ten-second timeout needed. The guard must already
                # ignore SIGALRM when storage and diagnostic output begin.
                child.send_signal(signal.SIGALRM)
                assert reader.read(capacity) == padding + prefix
                assert child.wait(timeout=10) == 2
                assert reader.read().endswith(f"crash report: {report}\n".encode())
            finally:
                if child.poll() is None:
                    child.kill()


def test_native_runner_selects_named_and_file_themes_with_stable_exit_codes(
    tmp_path: Path,
) -> None:
    runner = ROOT / "build" / "cpp" / "avui-run"
    if not runner.is_file():
        pytest.skip("native ANSI/VT runner was not built")

    config = tmp_path / "theme-app.yaml"
    write_config(
        config,
        minimal_source(
            "themes:\n"
            "  - name: inline-night\n"
            "    version: 1.0.0\n"
            "    styles:\n"
            "      glyphs: {requested: ascii, sets: [ascii]}\n"
            "  - {name: file-night, path: external-theme.yaml}\n"
            "views:\n"
            "  main:\n"
            "    children: [{type: label, id: status, text: Themed}]\n"
        ),
    )
    environment = {**os.environ, "TERM": "xterm-256color"}

    named = subprocess.run(
        [runner, "run", config, "--theme", "inline-night", "--render-once"],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    assert named.returncode == 0
    assert "Themed" in named.stdout

    external = tmp_path / "external-theme.yaml"
    write_config(
        external,
        "schema: avui.theme/v1\n"
        "name: external\n"
        "version: 1.0.0\n"
        "glyphs: {requested: ascii, sets: [ascii]}\n",
    )
    file_selected = subprocess.run(
        [runner, "run", config, "--theme", "file-night", "--render-once"],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    assert file_selected.returncode == 0
    assert "Themed" in file_selected.stdout

    write_config(external, "schema: wrong/v1\nname: broken\nversion: 1\n")
    invalid = subprocess.run(
        [runner, "run", config, "--theme", str(external), "--render-once"],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    assert invalid.returncode == 1
    assert "AVC-THEME-STRUCTURE" in invalid.stderr

    missing = subprocess.run(
        [runner, "run", config, "--theme", str(tmp_path / "missing-theme.yaml")],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    assert missing.returncode == 2
    assert "AVC-IO-READ" in missing.stderr


def test_native_runner_resolves_config_state_path_and_honors_cli_overrides(
    tmp_path: Path,
) -> None:
    runner = ROOT / "build" / "cpp" / "avui-run"
    if not runner.is_file():
        pytest.skip("native declarative runner was not built")

    config = tmp_path / "persistence-app.yaml"
    write_config(
        config,
        "schema: avui.app/v1\n"
        "application: {name: Persistence CLI, id: com.example.persistence-cli, profile: dashboard}\n"
        "models:\n"
        "  rows:\n"
        "    type: table\n"
        "    key: id\n"
        "    values: [{id: a, name: Alpha}]\n"
        "    columns: [{key: id, name: ID, type: string}, {key: name, name: Name, type: string}]\n"
        "persistence:\n"
        "  path: relative-state.json\n"
        "  fields:\n"
        "    - {key: rows-table.columns, type: column-widths, default: auto, sensitivity: public}\n"
        "views:\n"
        "  main:\n"
        "    children: [{type: table, id: rows-table, model: model:rows, row_key: id}]\n",
    )
    common = [
        runner,
        "run",
        config,
        "--profile",
        "dashboard",
        "--trust",
        "trusted",
        "--render-once",
    ]
    environment = {**os.environ, "TERM": "xterm-256color"}

    declared = subprocess.run(
        common,
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    assert declared.returncode == 0, declared.stderr
    assert (tmp_path / "relative-state.json").is_file()

    override = tmp_path / "override-state.json"
    overridden = subprocess.run(
        [*common, "--state", override],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    assert overridden.returncode == 0, overridden.stderr
    assert override.is_file()

    disabled = tmp_path / "disabled-state.json"
    no_persist = subprocess.run(
        [*common, "--state", disabled, "--no-persist"],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    assert no_persist.returncode == 0, no_persist.stderr
    assert not disabled.exists()


# Covers AVUI-CFG-030: the human table and --format json forms carry the
# same requested/measured/arranged/overflow/source fields, with the
# include-provenance source line.
def test_native_explain_layout_is_structured_filtered_and_non_executing(
    tmp_path: Path,
) -> None:
    runner = ROOT / "build" / "cpp" / "avui-run"
    if not runner.is_file():
        pytest.skip("native declarative runner was not built")

    marker = tmp_path / "provider-must-not-run"
    component = tmp_path / "component.yaml"
    write_config(
        component,
        "schema: avui.app/v1\n"
        "application: {name: Component, id: com.example.component, profile: trusted}\n"
        f'providers: {{job: {{type: command, argv: [/usr/bin/touch, "{marker}"]}}}}\n'
        "views:\n"
        "  main:\n"
        "    children:\n"
        "      - type: stack\n"
        "        id: root\n"
        "        children:\n"
        "          - {type: label, id: greeting, text: Hello layout}\n",
    )
    config = tmp_path / "app.yaml"
    write_config(
        config,
        "schema: avui.app/v1\n"
        "application: {name: Demo, id: com.example.demo, profile: trusted}\n"
        "imports: [{from: component.yaml, as: ui}]\n",
    )

    explained = subprocess.run(
        [runner, "explain-layout", config, "--format", "json"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert explained.returncode == 0
    assert not marker.exists()
    assert "\x1b" not in explained.stdout
    report = json.loads(explained.stdout)
    assert report["schema"] == "avui.layout-explanation/v1"
    assert report["view"] == "ui/main"
    assert report["viewport"] == {"width": 80, "height": 24}
    assert report["settled"] is True
    root = report["roots"][0]
    assert root["id"] == "ui/root"
    assert root["requested"]["arranged_by"] == "root"
    assert root["source"]["file"] == str(component)
    assert root["source"]["import_chain"][0]["file"] == str(config)
    assert {"requested", "measured", "arranged", "overflow", "source"} <= set(root)
    greeting = root["children"][0]
    assert greeting["id"] == "ui/greeting"
    assert greeting["requested"]["arranged_by"] == "stack:vertical"

    human = subprocess.run(
        [runner, "explain-layout", config],
        check=False,
        capture_output=True,
        text=True,
    )
    assert human.returncode == 0
    assert "widget | requested | measured | arranged | overflow | source" in (
        human.stdout
    )
    for field in ("requested", "measured", "arranged", "overflow", "source"):
        compact = json.dumps(
            root[field], ensure_ascii=False, separators=(",", ":"), sort_keys=True
        )
        assert compact in human.stdout
    assert not marker.exists()

    filtered = subprocess.run(
        [
            runner,
            "explain-layout",
            config,
            "--format",
            "json",
            "--widget",
            "Label",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert filtered.returncode == 0
    filtered_root = json.loads(filtered.stdout)["roots"][0]
    assert [child["id"] for child in filtered_root["children"]] == ["ui/greeting"]
    assert filtered_root["children"][0]["selected"] is True

    missing = subprocess.run(
        [runner, "explain-layout", config, "--widget", "#missing"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert missing.returncode == 1
    assert "widget selector matched no widgets" in missing.stderr
    assert not marker.exists()

    malformed = subprocess.run(
        [runner, "explain-layout", config, "--widget", "???"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert malformed.returncode == 2
    assert malformed.stdout == ""
    assert "invalid --widget selector" in malformed.stderr
    assert not marker.exists()

    invalid = tmp_path / "invalid.yaml"
    write_config(
        invalid,
        "schema: avui.app/v1\n"
        "application: {name: Invalid, id: com.example.invalid, profile: nowhere}\n",
    )
    rejected = subprocess.run(
        [runner, "explain-layout", invalid, "--format", "json"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert rejected.returncode == 1
    assert rejected.stdout == ""
    assert "AVC-REGISTRY-PROFILE" in rejected.stderr

    unavailable = subprocess.run(
        [runner, "explain-layout", tmp_path / "missing.yaml"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert unavailable.returncode == 2
    assert unavailable.stdout == ""


def test_native_doctor_reports_degradation_without_mutating_environment(
    tmp_path: Path,
) -> None:
    runner = ROOT / "build" / "cpp" / "avui-run"
    if not runner.is_file():
        pytest.skip("native declarative runner was not built")

    config_base = tmp_path / "config-base-is-a-file"
    state_base = tmp_path / "state-base-is-a-file"
    config_base.write_text("config sentinel", encoding="utf-8")
    state_base.write_text("state sentinel", encoding="utf-8")
    unsafe_plugins = tmp_path / "unsafe-plugins"
    unsafe_plugins.mkdir()
    unsafe_plugins.chmod(0o777)
    plugin_sentinel = unsafe_plugins / "keep.txt"
    plugin_sentinel.write_text("unchanged", encoding="utf-8")
    missing_plugins = tmp_path / "missing-plugins"

    def snapshot() -> list[tuple[str, str, int, bytes | None]]:
        values: list[tuple[str, str, int, bytes | None]] = []
        for path in sorted(tmp_path.rglob("*")):
            kind = "directory" if path.is_dir() else "file"
            content = path.read_bytes() if path.is_file() else None
            values.append(
                (
                    str(path.relative_to(tmp_path)),
                    kind,
                    path.stat().st_mode & 0o7777,
                    content,
                )
            )
        return values

    before = snapshot()
    environment = {
        **os.environ,
        "TERM": "dumb",
        "XDG_CONFIG_HOME": str(config_base),
        "XDG_STATE_HOME": str(state_base),
    }
    command = [
        runner,
        "doctor",
        "--plugin-path",
        unsafe_plugins,
        "--plugin-path",
        missing_plugins,
    ]
    diagnosed = subprocess.run(
        [*command, "--format", "json"],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    assert diagnosed.returncode == 0
    assert diagnosed.stderr == ""
    assert "\x1b" not in diagnosed.stdout
    report = json.loads(diagnosed.stdout)
    assert report["schema"] == "avui.doctor/v1"
    assert report["status"] == "degraded"
    assert report["capability_profile"]["implementation"]["name"] == "AVUI/C++"
    assert report["capability_profile"]["controlPlane"]["operations"] == [
        "inspect",
        "list",
        "get",
        "watch",
        "command.invoke",
        "property.set",
        "focus.set",
        "selection.apply",
        "scroll.to",
        "input.inject",
        "provider.refresh",
        "binding.update",
        "model.export",
        "snapshot.capture",
        "snapshot.restore",
        "approval.decide",
        "lifecycle.control",
    ]
    assert report["capability_profile"]["protocols"]["mcp"]["present"] is False
    checks = {item["id"]: item for item in report["checks"]}
    assert set(checks) == {
        "terminal.capabilities",
        "backend.availability",
        "paths.permissions",
        "persistence.policy",
        "plugins.hygiene",
        "secrets.reachability",
    }

    terminal = checks["terminal.capabilities"]
    assert terminal["status"] == "warning"
    assert terminal["details"]["interactive"] is False
    assert terminal["details"]["capabilities"]["terminal"]["term"] == "dumb"
    assert terminal["remediations"]

    backends = checks["backend.availability"]
    backend_states = {
        item["name"]: item["usable"] for item in backends["details"]["backends"]
    }
    assert backend_states["headless"] is True
    assert backend_states["ansi-vt"] is False

    paths = checks["paths.permissions"]
    assert paths["status"] == "warning"
    assert all(not item["healthy"] for item in paths["details"]["paths"])
    assert {item["name"] for item in paths["details"]["paths"]} == {
        "config",
        "state",
    }

    persistence = checks["persistence.policy"]
    assert persistence["status"] == "ok"
    assert persistence["details"]["private_file_mode"] == "0600"
    assert persistence["details"]["private_directory_mode"] == "0700"
    assert persistence["details"]["permission_gap_recorded"] is False

    plugins = checks["plugins.hygiene"]
    assert plugins["status"] == "warning"
    plugin_paths = plugins["details"]["paths"]
    assert plugin_paths[0]["group_or_world_writable"] is True
    assert plugin_paths[0]["healthy"] is False
    assert plugin_paths[1]["exists"] is False
    assert plugin_paths[1]["healthy"] is False

    secrets = checks["secrets.reachability"]
    assert secrets["status"] == "not-configured"
    assert secrets["details"] == {
        "configured": False,
        "probe_performed": False,
        "providers": [],
        "reachable": False,
    }
    assert secrets["remediations"]

    human = subprocess.run(
        [*command, "--format", "text"],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    assert human.returncode == 0
    assert human.stderr == ""
    assert human.stdout.startswith("AVUI doctor: degraded\n")
    for item in report["checks"]:
        assert item["id"] in human.stdout
        assert item["summary"] in human.stdout
        compact = json.dumps(
            item["details"], ensure_ascii=False, separators=(",", ":"), sort_keys=True
        )
        assert compact in human.stdout
        for remediation in item["remediations"]:
            assert remediation in human.stdout

    assert snapshot() == before
    assert not (config_base / "avui").exists()
    assert not (state_base / "avui").exists()
    assert not missing_plugins.exists()


def test_normalize_expands_imports_and_materializes_defaults(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    component = tmp_path / "component.yaml"
    write_config(
        component,
        minimal_source("providers: {source: {type: static, value: 7}}\n"),
    )
    config = tmp_path / "app.yaml"
    original = minimal_source(
        "imports: [{from: component.yaml, as: metrics}]\n"
        "settings: {target_fps: 45}\n"
        'x-note: {secret: "${secret:vault/key}"}\n'
        "views: {main: {children: [{type: button, id: apply, text: Apply}]}}\n"
    )
    write_config(config, original)

    assert main(["config", "normalize", str(config)]) == 0
    captured = capsys.readouterr()
    normalized = json.loads(captured.out)
    assert config.read_text(encoding="utf-8") == original
    assert "imports" not in normalized
    assert normalized["providers"]["metrics/source"]["value"] == 7
    assert normalized["settings"] == {
        "target_fps": 45,
        "unknown_keys": "error",
        "clipboard_write": "off",
    }
    button = normalized["views"]["main"]["children"][0]
    assert button["variant"] == "default"
    assert button["disabled"] is False
    assert normalized["x-note"]["secret"] == "${secret:vault/key}"
    assert (
        captured.out
        == json.dumps(normalized, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    )

    normalized_path = tmp_path / "normalized.json"
    write_config(normalized_path, captured.out)
    assert main(["config", "normalize", str(normalized_path)]) == 0
    assert capsys.readouterr().out == captured.out


def test_normalize_text_and_atomic_out_are_model_equivalent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "app.yaml"
    source = minimal_source("views: {main: {children: [{type: button, id: apply}]}}\n")
    write_config(config, source)
    output = tmp_path / "nested" / "normalized.yaml"
    output.parent.mkdir()
    assert (
        main(
            [
                "config",
                "normalize",
                str(config),
                "--format",
                "text",
                "--out",
                str(output),
            ]
        )
        == 0
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert config.read_text(encoding="utf-8") == source
    text_model = yaml.safe_load(output.read_text(encoding="utf-8"))

    assert main(["config", "normalize", str(config)]) == 0
    json_model = json.loads(capsys.readouterr().out)
    assert text_model == json_model
    assert not list(output.parent.glob(f".{output.name}.*.tmp"))


def test_normalize_refuses_errors_and_input_overwrite(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    invalid = tmp_path / "invalid.yaml"
    write_config(invalid, "schema: avui.app/v1\napplication: broken\n")
    output = tmp_path / "must-not-exist.json"
    assert (
        main(
            [
                "config",
                "normalize",
                str(invalid),
                "--out",
                str(output),
            ]
        )
        == 1
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "AVC-STRUCTURE-TYPE" in captured.err
    assert not output.exists()

    original = invalid.read_bytes()
    assert main(["config", "normalize", str(invalid), "--out", str(invalid)]) == 2
    assert "refuses to overwrite" in capsys.readouterr().err
    assert invalid.read_bytes() == original


def test_module_entry_point_and_unknown_flags(tmp_path: Path) -> None:
    config = tmp_path / "app.yaml"
    write_config(config, minimal_source())
    environment = {**os.environ, "PYTHONPATH": str(ROOT / "python")}
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "avui",
            "check",
            str(config),
            "--format",
            "json",
        ],
        cwd=ROOT,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0
    assert json.loads(completed.stdout)["schema"] == "avui.validation/v1"

    usage = subprocess.run(
        [sys.executable, "-m", "avui", "validate", str(config), "--invented"],
        cwd=ROOT,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )
    assert usage.returncode == 2
    assert "unrecognized arguments" in usage.stderr
