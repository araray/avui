from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from avui.data import RedactionPolicy
from avui.persistence import (
    CRASH_REPORT_SCHEMA,
    DIAGNOSTICS_EXPORT_SCHEMA,
    StoragePlatform,
    build_crash_report,
    load_crash_report,
    resolve_crash_report_path,
    summarize_crash_report,
    write_crash_report,
    write_diagnostics_export,
)


def test_build_is_bounded_redacted_and_payload_free() -> None:
    error = RuntimeError("token=ultra-secret failed\x1b]0;terminal-injection\a")
    setattr(
        error,
        "context",
        {"attempt": 3, "provider_payload": {"text": "must-not-survive"}},
    )
    events = [
        {
            "type": "diagnostic",
            "summary": f"event {index}",
            "payload": "must-not-survive",
        }
        for index in range(70)
    ]
    report = build_crash_report(
        application_id="demo",
        application_version="1.2.3",
        lifecycle_state="terminated",
        error=error,
        terminal_profile="ansi\x1b]52;c;bad\a-vt",
        recent_events=events,
        redaction_policy=RedactionPolicy(secret_values=("ultra-secret",)),
        created_at="2026-09-01T12:00:00.000Z",
        platform_info={"system": "test", "machine": "fixture"},
    )

    assert report["schema"] == CRASH_REPORT_SCHEMA
    assert len(report["recentEvents"]) == 64  # type: ignore[arg-type]
    serialized = json.dumps(report)
    assert "ultra-secret" not in serialized
    assert "terminal-injection" not in serialized
    assert "must-not-survive" not in serialized
    assert "***REDACTED***" in serialized
    chain = report["exceptionChain"]
    assert isinstance(chain, list)
    assert set(chain[0]) == {
        "type",
        "code",
        "category",
        "summary",
        "detail",
        "context",
        "source",
        "retrySafe",
        "remediation",
        "sanitized",
    }
    assert chain[0]["context"]["attempt"] == 3
    assert chain[0]["context"]["provider_payload"] == "[complex value omitted]"


def test_atomic_private_round_trip_and_diagnostics_export(tmp_path: Path) -> None:
    error = RuntimeError("boom")
    report = build_crash_report(
        application_id="demo",
        application_version="1.0.0",
        lifecycle_state="failed",
        error=error,
        created_at="2026-09-01T12:00:00.000Z",
    )
    path = tmp_path / "state" / "demo.crash.json"

    assert write_crash_report(path, report) == path.absolute()
    assert write_crash_report(path, report) == path.absolute()
    loaded = load_crash_report(path)
    summary = summarize_crash_report(path, loaded)
    assert summary.path == path
    assert summary.kind == "RuntimeError"
    assert summary.summary == "boom"
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600

    exported = tmp_path / "export" / "diagnostics.json"
    assert write_diagnostics_export(
        exported,
        application={"id": "demo"},
        configuration={"valid": True},
        crash_report=loaded,
    ) == exported.absolute()
    document = json.loads(exported.read_text(encoding="utf-8"))
    assert document["schema"] == DIAGNOSTICS_EXPORT_SCHEMA
    assert document["runtimeServices"] == "disabled"
    assert document["crashReport"]["schema"] == CRASH_REPORT_SCHEMA


def test_path_resolution_uses_xdg_state_root(tmp_path: Path) -> None:
    path = resolve_crash_report_path(
        "demo",
        platform=StoragePlatform.XDG,
        environment={"XDG_STATE_HOME": str(tmp_path)},
        home=tmp_path / "home",
    )
    assert path == tmp_path / "avui" / "demo" / "demo.crash.json"


def test_load_rejects_wrong_schema_and_oversize(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text('{"schema":"other"}', encoding="utf-8")
    with pytest.raises(ValueError, match="schema"):
        load_crash_report(path)
    with pytest.raises(ValueError, match="ceiling"):
        load_crash_report(path, max_size_bytes=2)
