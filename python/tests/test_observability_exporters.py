"""Focused tests for the shipped observability exporter artifacts.

Covers the JSONL audit exporter end to end: canonical line serialization,
append-across-batches behavior, fail-fast destination validation, the
no-implicit-path-creation posture, and registration through the ordinary
``serializers``-kind seam under the shipped name.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from avui.control.audit import AuditClientIdentity, AuditEntry, AuditLog
from avui.errors import AvuiError
from avui.observability.export_seam import attach_audit_sink
from avui.observability.exporters import (
    JSONL_EXPORTER_NAME,
    make_jsonl_audit_sink,
    register_builtin_exporters,
)
from avui.plugins import UnifiedPluginRegistry


def _log_with_sink(sink: object) -> AuditLog:
    return AuditLog(record_sink=sink)  # type: ignore[arg-type]


def _entry(event: str = "operation.invoke") -> AuditEntry:
    return AuditEntry(
        session_id="internal",
        adapter="host",
        client_identity=AuditClientIdentity(
            name="exporter-test", version="1.0.0", transport="local", origin="test"
        ),
        trace_id="trace-export-1",
        event=event,
        operation="app.quit",
        status="ok",
    )


def _canonical(record: object) -> str:
    return json.dumps(
        record.to_json(),  # type: ignore[attr-defined]
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def test_jsonl_sink_writes_canonical_lines_and_appends(tmp_path: Path) -> None:
    destination = tmp_path / "audit-export.jsonl"
    sink = make_jsonl_audit_sink(destination)
    log = _log_with_sink(sink)
    first = log.append(_entry())
    second = log.append(_entry("operation.result"))
    text = destination.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert lines == [_canonical(first), _canonical(second)]
    assert text.endswith("\n")


def test_jsonl_sink_validates_destination_before_first_record(
    tmp_path: Path,
) -> None:
    with pytest.raises(AvuiError) as missing:
        make_jsonl_audit_sink(tmp_path / "missing-dir" / "out.jsonl")
    assert missing.value.code == "observability.export_destination_invalid"
    with pytest.raises(AvuiError) as directory:
        make_jsonl_audit_sink(tmp_path)
    assert directory.value.code == "observability.export_destination_invalid"
    with pytest.raises(AvuiError) as empty:
        make_jsonl_audit_sink("")
    assert empty.value.code == "observability.export_destination_invalid"


def test_builtin_exporter_registers_through_the_seam(tmp_path: Path) -> None:
    registry = UnifiedPluginRegistry()
    destination = tmp_path / "shipped.jsonl"
    register_builtin_exporters(registry, jsonl_destination=destination)
    entry = registry.view("serializers").get(JSONL_EXPORTER_NAME)
    assert entry is not None
    assert entry.origin.package == "avui-core"
    sink = attach_audit_sink(registry, JSONL_EXPORTER_NAME)
    log = _log_with_sink(sink)
    record = log.append(_entry())
    assert destination.read_text(encoding="utf-8").splitlines() == [
        _canonical(record)
    ]


def test_builtin_exporter_factory_validates_on_resolution(
    tmp_path: Path,
) -> None:
    registry = UnifiedPluginRegistry()
    register_builtin_exporters(
        registry, jsonl_destination=tmp_path / "missing" / "out.jsonl"
    )
    with pytest.raises(AvuiError) as invalid:
        attach_audit_sink(registry, JSONL_EXPORTER_NAME)
    assert invalid.value.code == "observability.export_destination_invalid"
