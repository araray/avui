"""Export/pager decline conformance (OBS-036/037/038).

OBS-036 holds the frame-export surface to its shipped shape: exactly the
six text-safe ``ExportFormat`` members, and no SVG/HTML writer code
anywhere in the package — display-list goldens (AVUI-TEST-035) supersede
pixel-approximation exporters, so a future landing trips the scan loudly
instead of drifting in silently.

OBS-038 holds the pager decline the same way: no ``SystemPager``,
no ``pydoc`` chain, no ``PAGER`` token — the sanctioned pattern is
``await app.suspend_for(run_host_pager(...))`` over the host terminal.

OBS-037 proves the crash text/markdown export routes its exception
chain through the registered ``traceback`` transform by name: the
exported artifact and the displayed safe-mode surface share one renderer
and are byte-for-byte identical, the registry is injectable (equality
holds for a test-local stub exactly as for the builtin), and an empty
registry yields the typed ``transform.unknown`` failure.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

import pytest

from avui import Application
from avui.data import TransformRegistry, TransformResult
from avui.persistence import (
    ExportFormat,
    render_crash_chain,
    write_crash_text_export,
)
from avui.persistence.crash_report import build_crash_report

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCAN_ROOTS = (
    _REPO_ROOT / "python" / "avui",
    _REPO_ROOT / "cpp" / "src",
    _REPO_ROOT / "cpp" / "include",
)

_SVG_HTML_TOKENS = (
    "<svg",
    "save_svg",
    "export_html",
    "CONSOLE_SVG_FORMAT",
)
_PAGER_TOKENS = (
    "SystemPager",
    "get_pager",
    "pydoc",
    "PAGER",
)


def _source_files(root: Path, suffixes: tuple[str, ...]) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted(
        path
        for path in root.rglob("*")
        if path.is_file() and path.suffix in suffixes
    )


def _decline_report() -> dict[str, object]:
    return build_crash_report(
        application_id="avui-declines",
        application_version="1.0.0",
        lifecycle_state="crashed",
        error=RuntimeError("decline-suite boom"),
        terminal_profile="headless",
        platform_info={
            "system": "Linux",
            "release": "6.1.0",
            "machine": "x86_64",
        },
        created_at="2026-12-14T00:00:00.000Z",
    )


def _stub_traceback(value: Any, _args: Mapping[str, Any]) -> TransformResult:
    lines: list[str] = []
    for index, record in enumerate(value):
        lines.append(
            f"traceback[{index}] {record['type']}: {record['summary']}"
        )
    return TransformResult.success("\n".join(lines))


# --- AVUI-OBS-036: the six text-safe formats, and nothing else ---


def test_export_format_enum_is_exactly_the_six_text_safe_formats() -> None:
    assert {member.value for member in ExportFormat} == {
        "csv",
        "tsv",
        "json",
        "jsonl",
        "markdown",
        "text",
    }
    # SVG and HTML are declined formats, not members.
    with pytest.raises(ValueError):
        ExportFormat("svg")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        ExportFormat("html")  # type: ignore[arg-type]


def test_no_svg_or_html_writer_code_has_landed() -> None:
    scanned = 0
    for root in _SCAN_ROOTS:
        for path in _source_files(root, (".py", ".hpp", ".h", ".cpp")):
            scanned += 1
            source = path.read_text(encoding="utf-8", errors="replace")
            for token in _SVG_HTML_TOKENS:
                assert token not in source, f"{path} mentions {token!r}"
    assert scanned > 20, "the absence scan must cover the real source tree"


# --- AVUI-OBS-038: no pager code; suspend_for is the sanctioned seam ---


def test_no_pager_code_has_landed() -> None:
    scanned = 0
    for root in _SCAN_ROOTS:
        for path in _source_files(root, (".py", ".hpp", ".h", ".cpp")):
            scanned += 1
            source = path.read_text(encoding="utf-8", errors="replace")
            for token in _PAGER_TOKENS:
                assert token not in source, f"{path} mentions {token!r}"
    assert scanned > 20, "the absence scan must cover the real source tree"


def test_suspend_for_remains_the_runtime_seam_both_languages_shape() -> None:
    # The Python seam: an async context manager shaped suspend-for exists on
    # Application (RUN-006 semantics; the C++ twin is asserted in the
    # mirrored ctest leg over avui::runtime::RuntimeSession::suspend_for).
    assert callable(Application.suspend_for)


# --- AVUI-OBS-037: one traceback renderer for artifact and surface ---


def test_crash_text_export_equals_the_registered_traceback_rendering(
    tmp_path: Path,
) -> None:
    report = _decline_report()
    chain = report["exceptionChain"]
    assert isinstance(chain, list) and chain[0].get("type") == "RuntimeError"

    # The injected test-local registry: equality holds for any conforming
    # traceback transform, so the writer never grows a private renderer.
    stub_registry = TransformRegistry()
    stub_registry.add("traceback", _stub_traceback, "test stub")
    stub_rendered = render_crash_chain(report, stub_registry)
    assert "RuntimeError: decline-suite boom" in stub_rendered
    assert render_crash_chain(report, stub_registry) == stub_rendered

    for fmt in (ExportFormat.TEXT, ExportFormat.MARKDOWN):
        artifact = write_crash_text_export(
            tmp_path / f"crash-declines.{fmt.value}",
            report,
            stub_registry,
            format=fmt,
        )
        assert artifact.read_bytes() == stub_rendered.encode("utf-8")

    # The builtin registry carries the shipped traceback transform; the
    # default path renders through it with the same byte-for-byte contract.
    builtin_rendered = render_crash_chain(report)
    assert builtin_rendered == render_crash_chain(report)
    for fmt in (ExportFormat.TEXT, ExportFormat.MARKDOWN):
        artifact = write_crash_text_export(
            tmp_path / f"crash-builtin.{fmt.value}", report, format=fmt
        )
        assert artifact.read_bytes() == builtin_rendered.encode("utf-8")


def test_crash_text_export_without_the_transform_fails_typed(
    tmp_path: Path,
) -> None:
    report = _decline_report()
    empty = TransformRegistry()
    with pytest.raises(ValueError, match="transform.unknown"):
        render_crash_chain(report, empty)
    with pytest.raises(ValueError, match="transform.unknown"):
        write_crash_text_export(tmp_path / "never-written.txt", report, empty)
    assert not (tmp_path / "never-written.txt").exists()


def test_crash_text_export_validates_format_and_ceiling(
    tmp_path: Path,
) -> None:
    report = _decline_report()
    registry = TransformRegistry.with_builtins()
    with pytest.raises(TypeError):
        write_crash_text_export(
            tmp_path / "crash.bad",  # type: ignore[arg-type]
            report,
            registry,
            format="text",
        )
    with pytest.raises(ValueError):
        write_crash_text_export(
            tmp_path / "crash.json",
            report,
            registry,
            format=ExportFormat.JSON,
        )
    with pytest.raises(ValueError, match="size ceiling"):
        write_crash_text_export(
            tmp_path / "crash.capped",
            report,
            registry,
            max_size_bytes=8,
        )
