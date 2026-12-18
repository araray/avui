"""The crash-report traceback consumption seams (AVUI-OBS-033,
AVUI-OBS-037 parity)."""

from __future__ import annotations

from pathlib import Path

import pytest

from avui.data import RedactionPolicy
from avui.data.transforms import TransformRegistry
from avui.persistence import (
    ExportFormat,
    build_crash_report,
    render_crash_chain,
    write_crash_text_export,
)


def _report(error: BaseException, **kwargs: object) -> dict[str, object]:
    return build_crash_report(
        application_id="demo",
        application_version="1.2.3",
        lifecycle_state="terminated",
        error=error,
        created_at="2026-12-14T12:00:00.000Z",
        platform_info={"system": "test", "machine": "fixture"},
        **kwargs,
    )


def test_render_crash_chain_equals_the_registered_transform() -> None:
    error = ValueError("boom")
    error.add_note("operator context")
    report = _report(error)
    registry = TransformRegistry.with_builtins()
    direct = registry.apply("traceback", report["exceptionChain"])
    assert direct.ok
    assert render_crash_chain(report) == direct.value


def test_text_and_markdown_exports_equal_the_displayed_surface(
    tmp_path: Path,
) -> None:
    report = _report(RuntimeError("exported boom"))
    rendered = render_crash_chain(report).encode("utf-8")
    text_path = write_crash_text_export(tmp_path / "crash.txt", report)
    markdown_path = write_crash_text_export(
        tmp_path / "crash.md", report, format=ExportFormat.MARKDOWN
    )
    assert text_path.read_bytes() == rendered
    assert markdown_path.read_bytes() == rendered


def test_planted_secrets_are_absent_end_to_end() -> None:
    error = RuntimeError("connection failed with token=sk-live-topsecret")
    setattr(
        error,
        "context",
        {"api_token": "sk-live-topsecret", "password": "hunter2", "attempt": 2},
    )
    report = _report(
        error, redaction_policy=RedactionPolicy(secret_values=("sk-live-topsecret",))
    )
    rendered = render_crash_chain(report)
    assert "sk-live-topsecret" not in rendered
    assert "hunter2" not in rendered
    assert "***REDACTED***" in rendered


def test_pep678_notes_render_from_the_captured_chain() -> None:
    error = ValueError("guarded failure")
    error.add_note("first operator note")
    error.add_note("second note with\nlinebreak")
    rendered = render_crash_chain(_report(error))
    assert "note: first operator note" in rendered
    assert "note: second note with linebreak" in rendered
    plain = render_crash_chain(_report(ValueError("no notes")))
    assert "note:" not in plain


def test_exception_group_flattens_end_to_end() -> None:
    group = ExceptionGroup(
        "several failures",
        [ValueError("first failed"), TypeError("second failed")],
    )
    report = _report(group)
    chain = report["exceptionChain"]
    assert len(chain) == 3
    rendered = render_crash_chain(report)
    assert rendered.startswith("traceback (3 exceptions)")
    assert "exception 1/3 ExceptionGroup runtime.failure (runtime)" in rendered
    assert "summary: several failures (2 sub-exceptions)" in rendered
    assert "exception 2/3 ValueError runtime.failure (runtime)" in rendered
    assert "summary: first failed" in rendered
    assert "exception 3/3 TypeError runtime.failure (runtime)" in rendered
    assert "summary: second failed" in rendered
    assert "group (" not in rendered


def test_render_failure_surfaces_as_value_error() -> None:
    report = _report(ValueError("boom"))
    report["exceptionChain"][0]["sanitized"] = False  # type: ignore[index]
    with pytest.raises(ValueError, match="crash traceback rendering failed"):
        render_crash_chain(report)
    empty_registry = TransformRegistry()
    with pytest.raises(ValueError, match="transform.unknown"):
        render_crash_chain(_report(ValueError("boom")), empty_registry)


def test_export_bounds_and_format_rejection(tmp_path: Path) -> None:
    report = _report(ValueError("boom"))
    with pytest.raises(TypeError):
        write_crash_text_export(tmp_path / "x", report, format="text")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="only text and markdown"):
        write_crash_text_export(
            tmp_path / "x", report, format=ExportFormat.JSON
        )
    with pytest.raises(ValueError, match="size ceiling"):
        write_crash_text_export(
            tmp_path / "x", report, max_size_bytes=len(
                render_crash_chain(report).encode("utf-8")
            ) - 1
        )
