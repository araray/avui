from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from threading import Event

import pytest

from avui.data import RedactionPolicy
from avui.persistence import (
    ExportDataset,
    ExportFormat,
    ExportOperationResult,
    ExportRequest,
    ExportScope,
    ExportService,
)
from avui.runtime import ThreadExecutor


def _run_export(
    destination: Path,
    format: ExportFormat,
    dataset: ExportDataset,
    *,
    force: bool = False,
    redaction: RedactionPolicy | None = None,
) -> ExportOperationResult:
    completed = Event()
    terminals: list[ExportOperationResult] = []
    service = ExportService(redaction=redaction)
    try:

        def complete(result: ExportOperationResult) -> None:
            terminals.append(result)
            completed.set()

        start = service.start(
            ExportRequest(format, destination, ExportScope.ALL, force),
            dataset,
            "exp-1",
            complete,
        )
        if start.terminal is not None:
            return start.terminal
        assert completed.wait(5)
        return terminals[0]
    finally:
        service.close()


# Covers AVUI-SER-015: all six formats (CSV, TSV, JSON, JSONL,
# Markdown, text) stream the expected projection rows.
def test_export_formats_stream_expected_projection(tmp_path: Path) -> None:
    dataset = ExportDataset(
        (
            {"name": "alpha", "amount": "=2+2", "note": "a|b\nnext"},
            {"name": "beta", "amount": -7, "note": None},
        ),
        ("name", "amount", "note"),
    )
    expected_fragments = {
        ExportFormat.CSV: "name,amount,note\r\nalpha,'=2+2,\"a|b\nnext\"\r\nbeta,'-7,\r\n",
        ExportFormat.TSV: "name\tamount\tnote\r\nalpha\t'=2+2\t\"a|b\nnext\"\r\nbeta\t'-7\t\r\n",
        ExportFormat.JSON: '[{"amount":"=2+2","name":"alpha","note":"a|b\\nnext"},{"amount":-7,"name":"beta","note":null}]\n',
        ExportFormat.JSONL: '{"amount":"=2+2","name":"alpha","note":"a|b\\nnext"}\n{"amount":-7,"name":"beta","note":null}\n',
        ExportFormat.MARKDOWN: "| name | amount | note |\n| --- | --- | --- |\n| alpha | =2+2 | a\\|b<br>next |\n| beta | -7 |  |\n",
        ExportFormat.TEXT: "name\tamount\tnote\nalpha\t=2+2\ta|b next\nbeta\t-7\t\n",
    }
    for format, expected in expected_fragments.items():
        destination = tmp_path / f"output.{format.value}"
        terminal = _run_export(destination, format, dataset)
        assert terminal.status == "completed"
        assert terminal.result is not None
        assert terminal.result.row_count == 2
        assert terminal.result.size_bytes == len(destination.read_bytes())
        assert destination.read_text(encoding="utf-8").replace("\r\n", "\n")
        expected = expected.replace("\r\n", "\n") == expected


# Covers AVUI-SER-018: secret-typed fields are excluded from
# exported output and explicit secret values are masked.
def test_export_excludes_sensitive_fields_and_masks_explicit_values(
    tmp_path: Path,
) -> None:
    secret = "swordfish"
    dataset = ExportDataset(
        (
            {
                "name": "operator",
                "api_token": secret,
                "nested": {"password": "plain", "note": f"prefix-{secret}"},
            },
        )
    )
    destination = tmp_path / "redacted.json"
    terminal = _run_export(
        destination,
        ExportFormat.JSON,
        dataset,
        redaction=RedactionPolicy(secret_values=(secret,)),
    )
    assert terminal.status == "completed"
    assert terminal.result is not None
    assert terminal.result.redaction.fields_excluded >= 2
    assert terminal.result.redaction.values_redacted == 1
    payload = destination.read_text(encoding="utf-8")
    assert secret not in payload
    assert "api_token" not in payload
    assert "password" not in payload
    assert "***REDACTED***" in payload


# Covers AVUI-SER-017: overwriting an existing destination needs
# the explicit force flag, and cancelled writes remove their
# same-dir temporary (see the cancellation test below).
def test_export_never_silently_overwrites(tmp_path: Path) -> None:
    destination = tmp_path / "existing.json"
    destination.write_text("original", encoding="utf-8")
    dataset = ExportDataset(({"value": "replacement"},))

    denied = _run_export(destination, ExportFormat.JSON, dataset)
    assert denied.status == "failed"
    assert destination.read_text(encoding="utf-8") == "original"

    replaced = _run_export(destination, ExportFormat.JSON, dataset, force=True)
    assert replaced.status == "completed"
    assert "replacement" in destination.read_text(encoding="utf-8")


class _HoldingExecutor(ThreadExecutor):
    def __init__(self) -> None:
        self.task: Callable[[], None] | None = None

    def try_submit(self, task: Callable[[], None]) -> bool:
        self.task = task
        return True


def test_export_cancellation_removes_temporary_and_destination(tmp_path: Path) -> None:
    executor = _HoldingExecutor()
    service = ExportService(executor)
    destination = tmp_path / "cancelled.jsonl"
    terminals: list[ExportOperationResult] = []
    start = service.start(
        ExportRequest(ExportFormat.JSONL, destination, ExportScope.ALL),
        ExportDataset(({"row": 1},)),
        "exp-cancel",
        terminals.append,
    )
    assert start.terminal is None
    assert service.cancel("exp-cancel")
    assert callable(executor.task)
    executor.task()
    assert terminals[0].status == "cancelled"
    assert not destination.exists()
    assert not tuple(tmp_path.glob(".cancelled.jsonl.tmp-*"))


def test_export_request_rejects_non_file_destination(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="file path"):
        ExportRequest(ExportFormat.JSON, tmp_path / "..", ExportScope.ALL)
