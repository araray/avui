"""Declarative CLI acceptance tests (AVUI-CLI-002–004/007–009)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml  # type: ignore[import-untyped]

import avui
from avui.cli import main
from avui.config_schema import published_schema_text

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
) -> None:
    assert main(["version", "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report == {
        "schema": "avui.version/v1",
        "tool": {"name": "avui", "version": avui.__version__},
        "artifacts": {
            "app": "avui.app/v1",
            "profiles": "avui.profiles/v1",
            "lints": "avui.lints/v1",
        },
        "abi": {"status": "not-published", "version": None},
    }

    assert main(["version"]) == 0
    text = capsys.readouterr().out
    assert f"avui {avui.__version__}\n" in text
    assert "application schema: avui.app/v1\n" in text
    assert "profile matrix: avui.profiles/v1\n" in text
    assert "lint catalog: avui.lints/v1\n" in text
    assert "ABI: not-published\n" in text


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
    assert normalized["settings"] == {"target_fps": 45, "unknown_keys": "error"}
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
