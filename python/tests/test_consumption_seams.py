"""AVUI-OBS-033 consumption seams: the safe-mode crash display equals the
exported artifact byte for byte, and TEXT/MARKDOWN export cells route
container values through the registered `pretty` transform."""

from __future__ import annotations

import json
import os
from pathlib import Path
from threading import Event
from typing import Any

import pytest

from avui.cli import main
from avui.data.transforms import TransformRegistry
from avui.persistence import (
    ExportDataset,
    ExportFormat,
    ExportOperationResult,
    ExportRequest,
    ExportScope,
    ExportService,
    build_crash_report,
    render_crash_chain,
    write_crash_report,
    write_crash_text_export,
)

_MINIMAL = (
    "schema: avui.app/v1\n"
    "application: {name: Demo, id: com.example.demo, profile: core}\n"
    "views:\n"
    "  main:\n"
    "    children: [{type: label, id: greeting, text: hello}]\n"
)


def _write_config(path: Path, source: str) -> None:
    path.write_text(source, encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o600)


def _report(error: BaseException) -> dict[str, Any]:
    return build_crash_report(
        application_id="com.example.demo",
        application_version="1.0.0",
        lifecycle_state="failed",
        error=error,
        created_at="2026-12-14T12:00:00.000Z",
    )


def _run_export(
    destination: Path,
    format: ExportFormat,
    dataset: ExportDataset,
) -> ExportOperationResult:
    completed = Event()
    terminals: list[ExportOperationResult] = []
    service = ExportService()
    try:

        def complete(result: ExportOperationResult) -> None:
            terminals.append(result)
            completed.set()

        start = service.start(
            ExportRequest(format, destination, ExportScope.ALL),
            dataset,
            "seam-1",
            complete,
        )
        if start.terminal is not None:
            return start.terminal
        assert completed.wait(15), f"export did not finish for {destination}"
        return terminals[0]
    finally:
        service.close()


def test_safe_mode_displays_the_exported_crash_artifact(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    config = tmp_path / "app.yaml"
    _write_config(config, _MINIMAL)
    error = RuntimeError("provider failed")
    error.add_note("operator context")
    report = _report(error)
    crash_path = tmp_path / "demo.crash.json"
    write_crash_report(crash_path, report)

    assert (
        main(["run", str(config), "--safe-mode", "--crash-report", str(crash_path)])
        == 0
    )
    captured = capsys.readouterr()
    assert captured.err == ""
    rendered = render_crash_chain(report)
    assert rendered in captured.out
    assert "note: operator context" in captured.out
    artifact = write_crash_text_export(tmp_path / "artifact.txt", report)
    assert artifact.read_bytes() == rendered.encode("utf-8")


def test_safe_mode_rejecting_chain_stays_typed_and_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    config = tmp_path / "app.yaml"
    _write_config(config, _MINIMAL)
    report = _report(ValueError("boom"))
    report["exceptionChain"][0]["sanitized"] = False  # type: ignore[index]
    crash_path = tmp_path / "demo.crash.json"
    crash_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    if os.name != "nt":
        crash_path.chmod(0o600)

    assert (
        main(["run", str(config), "--safe-mode", "--crash-report", str(crash_path)])
        == 0
    )
    captured = capsys.readouterr()
    assert "crash summary: unavailable" in captured.out
    assert "traceback (" not in captured.out
    assert "exception 1/1" not in captured.out


def test_export_text_and_markdown_route_containers_through_pretty(
    tmp_path: Path,
) -> None:
    registry = TransformRegistry.with_builtins()
    payload: dict[str, Any] = {"outer": {"b": 2, "a": 1}, "items": [1, 2]}
    dataset = ExportDataset(
        ({"name": "row", "shape": payload},), ("name", "shape")
    )
    pretty = registry.apply("pretty", payload)
    assert pretty.ok and isinstance(pretty.value, str)

    text = _run_export(tmp_path / "out.text", ExportFormat.TEXT, dataset)
    assert text.status == "completed"
    body = (tmp_path / "out.text").read_text(encoding="utf-8").replace(
        "\r\n", "\n"
    )
    flat = pretty.value.replace("\r", " ").replace("\n", " ")
    assert f"row\t{flat}" in body

    markdown = _run_export(tmp_path / "out.md", ExportFormat.MARKDOWN, dataset)
    assert markdown.status == "completed"
    markdown_body = (tmp_path / "out.md").read_text(encoding="utf-8")
    breaks = (
        pretty.value.replace("\r\n", "<br>")
        .replace("\r", "<br>")
        .replace("\n", "<br>")
    )
    assert f"| row | {breaks} |" in markdown_body


def test_export_csv_keeps_machine_compact_containers(tmp_path: Path) -> None:
    payload: dict[str, Any] = {"outer": {"b": 2, "a": 1}, "items": [1, 2]}
    dataset = ExportDataset(
        ({"name": "row", "shape": payload},), ("name", "shape")
    )
    terminal = _run_export(tmp_path / "out.csv", ExportFormat.CSV, dataset)
    assert terminal.status == "completed"
    body = (tmp_path / "out.csv").read_text(encoding="utf-8").replace(
        "\r\n", "\n"
    )
    compact = json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    )
    assert compact in body.replace('""', '"')
    assert "object (" not in body


def test_export_records_still_reject_arbitrary_live_objects() -> None:
    with pytest.raises(ValueError, match="export record 0"):
        ExportDataset(({"name": "row", "shape": object()},))
