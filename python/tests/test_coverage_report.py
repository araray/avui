"""Mechanical coverage-report contract (AVUI-TEST-053, AVUI-TEST-025).

Fixtures prove the report mechanics: ID-expression expansion, progress-matrix
parsing (including raw-pipe evidence cells), specific-row status override,
test-tree citation scanning, evidence-map artifacts, orphans both ways, and
the loud Done-row coverage-gap failure. Live-corpus tests assert only
input-derived invariants so they stay green across ratification fold-ins.

This is the AVUI-TEST-025 release tooling: the machine-readable scan of
AVUI-* identifiers across code and tests that reports requirement IDs
lacking a covering test or artifact.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from avui.errors import ValidationError
from avui.testing.coverage import (
    EXIT_GAPS,
    EXIT_PASS,
    EXIT_USAGE,
    GAP_CHECK,
    SCHEMA_ID,
    CoverageError,
    build_default_report,
    build_report,
    canonical_report_json,
    check_report,
    expand_ids,
    load_canonical_ids,
    load_evidence_artifacts,
    main,
    parse_progress_matrix,
    resolve_statuses,
    scan_test_tree,
)

MATRIX_HEADER = (
    "| Requirement IDs | Work item | C++ | Python "
    "| Current evidence / remaining work |\n"
    "|---|---|---:|---:|---|\n"
)

CANONICAL = [
    "AVUI-RUN-001", "AVUI-RUN-002", "AVUI-RUN-003", "AVUI-DOC-001",
]
BASE_ROWS = [
    ("AVUI-RUN-001", "covered by a citing test", "Done", "Done"),
    ("AVUI-RUN-002", "covered only via an artifact", "Done", "Partial"),
    ("AVUI-RUN-003", "uncovered but not done", "Partial", "Partial"),
    ("AVUI-DOC-001", "not applicable", "N/A", "N/A"),
]


def matrix_text(rows: list[tuple[str, str, str, str]]) -> str:
    body = MATRIX_HEADER
    for ident, work, cpp, python in rows:
        body += f"| {ident} | {work} | {cpp} | {python} | evidence |\n"
    return body


def make_tests(root: Path, files: dict[str, str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (root / name).write_text(content, encoding="utf-8")
    return root


def label(root: Path, name: str) -> str:
    return f"{root.as_posix()}/{name}"


def evidence_text(records: list[dict[str, Any]]) -> str:
    return json.dumps({"records": records})


def ledger_text(ids: list[str]) -> str:
    return json.dumps({"requirements": [{"id": i} for i in ids]})


def build_fixture(
    tmp_path: Any,
    *,
    rows: list[tuple[str, str, str, str]] | None = None,
    files: dict[str, str] | None = None,
    evidence: list[dict[str, Any]] | None = None,
    canonical: list[str] | None = None,
) -> tuple[dict[str, Any], Path]:
    matrix = matrix_text(rows if rows is not None else BASE_ROWS)
    test_files = files if files is not None else {
        "test_covered.py": "covers AVUI-RUN-001 (AVUI-RUN-001)\n",
        "test_orphan.py": "no requirement citation here\n",
    }
    root = make_tests(tmp_path / "tests", test_files)
    scan = scan_test_tree(root)
    records = evidence if evidence is not None else [
        {"id": "AVUI-RUN-002", "acceptance": ["AC-01-RUN-TWO"]},
    ]
    ids = canonical if canonical is not None else CANONICAL
    report = build_report(
        matrix,
        [scan],
        evidence_text=evidence_text(records),
        canonical_ids=load_canonical_ids(ledger_text(ids)),
    )
    return report, root


# ---------------------------------------------------------------------------
# ID-expression grammar
# ---------------------------------------------------------------------------


def test_expand_ids_ranges_lists_and_continuations() -> None:
    assert expand_ids("AVUI-DOC-001…007, 009…011") == (
        "AVUI-DOC-001", "AVUI-DOC-002", "AVUI-DOC-003", "AVUI-DOC-004",
        "AVUI-DOC-005", "AVUI-DOC-006", "AVUI-DOC-007", "AVUI-DOC-009",
        "AVUI-DOC-010", "AVUI-DOC-011",
    )
    assert expand_ids("AVUI-DOM-010/011, RUN-047") == (
        "AVUI-DOM-010", "AVUI-DOM-011", "AVUI-RUN-047",
    )
    assert expand_ids("AVUI-BCK-020 + PORT-010/011/014") == (
        "AVUI-BCK-020", "AVUI-PORT-010", "AVUI-PORT-011", "AVUI-PORT-014",
    )
    assert expand_ids("AVUI-A11Y-001…007") == tuple(
        f"AVUI-A11Y-{n:03d}" for n in range(1, 8)
    )


def test_expand_ids_rejects_malformed_expressions() -> None:
    with pytest.raises(CoverageError):
        expand_ids("AVUI-RUN-abc")
    with pytest.raises(CoverageError):
        expand_ids("009…011")
    with pytest.raises(CoverageError):
        expand_ids("AVUI-RUN-001…abc")
    with pytest.raises(CoverageError):
        expand_ids("no ids at all")


# ---------------------------------------------------------------------------
# Matrix parsing
# ---------------------------------------------------------------------------


def test_parse_progress_matrix_rows_with_raw_pipes() -> None:
    text = (
        MATRIX_HEADER
        + "| AVUI-CLI-005 | Migration CLI | Done | Done | Native "
        "`avui config migrate` handles `python|cpp` dialects and "
        "Dialog|Overlay parity |\n"
    )
    rows, issues = parse_progress_matrix(text)
    assert issues == []
    assert len(rows) == 1
    assert rows[0].ids == ("AVUI-CLI-005",)
    assert rows[0].done


def test_parse_progress_matrix_flags_broken_rows() -> None:
    text = (
        MATRIX_HEADER
        + "| AVUI-RUN-001 | work | Bogus | Done | evidence |\n"
        + "| AVUI-RUN-00 | work | Done | Done | evidence |\n"
        + "| AVUI-RUN-002 | work | Done | Done | evidence |\n"
    )
    rows, issues = parse_progress_matrix(text)
    assert [row.expression for row in rows] == ["AVUI-RUN-002"]
    assert len(issues) == 2
    assert any("AVUI-RUN-00" in issue for issue in issues)
    assert any("Bogus" in issue for issue in issues)


def test_parse_progress_matrix_requires_rows() -> None:
    with pytest.raises(CoverageError):
        parse_progress_matrix("# no table here\n")


def test_specific_row_overrides_grouped_and_flags_conflict() -> None:
    text = matrix_text([
        ("AVUI-OBS-001…004, 017…021", "grouped", "Partial", "Partial"),
        ("AVUI-OBS-018", "specific", "Done", "Done"),
    ])
    rows, issues = parse_progress_matrix(text)
    assert issues == []
    statuses, conflicts = resolve_statuses(rows)
    assert statuses["AVUI-OBS-018"].done
    assert not statuses["AVUI-OBS-001"].done
    assert statuses["AVUI-OBS-001"].cpp == "Partial"
    assert len(conflicts) == 1
    assert "AVUI-OBS-018" in conflicts[0]


# ---------------------------------------------------------------------------
# Test-tree scanning
# ---------------------------------------------------------------------------


def test_scan_maps_citations_and_flags_orphan_tests(tmp_path: Any) -> None:
    root = make_tests(tmp_path / "tests", {
        "test_alpha.py": "covers AVUI-RUN-001 and AVUI-RUN-002\n",
        "test_beta.cpp": "covers AVUI-RUN-001\n",
        "test_orphan.py": "nothing canonical\n",
        "helper.py": "uncollected: cites AVUI-RUN-001 but is not a test\n",
    })
    scan = scan_test_tree(root)
    assert scan.citations["AVUI-RUN-001"] == (
        label(root, "test_alpha.py"), label(root, "test_beta.cpp"),
    )
    assert scan.citations["AVUI-RUN-002"] == (label(root, "test_alpha.py"),)
    assert scan.uncited_tests == (label(root, "test_orphan.py"),)
    assert not any("helper.py" in file for file in scan.files)


def test_scan_rejects_missing_tree(tmp_path: Any) -> None:
    with pytest.raises(CoverageError):
        scan_test_tree(tmp_path / "nope")


# ---------------------------------------------------------------------------
# Report construction and the loud Done-gap check
# ---------------------------------------------------------------------------


def test_report_maps_ids_tests_and_artifacts(tmp_path: Any) -> None:
    report, root = build_fixture(tmp_path)
    assert report["$schema"] == SCHEMA_ID
    by_id = {entry["id"]: entry for entry in report["requirements"]}
    assert len(by_id) == 4
    assert by_id["AVUI-RUN-001"]["covered"] is True
    assert by_id["AVUI-RUN-001"]["tests"] == [
        label(root, "test_covered.py")
    ]
    assert by_id["AVUI-RUN-002"]["artifacts"] == ["AC-01-RUN-TWO"]
    assert by_id["AVUI-RUN-002"]["covered"] is True
    assert by_id["AVUI-RUN-003"]["covered"] is False
    assert by_id["AVUI-DOC-001"]["done"] is False
    assert report["orphans"]["uncovered_ids"] == [
        "AVUI-DOC-001", "AVUI-RUN-003",
    ]
    assert report["orphans"]["uncited_tests"] == [
        label(root, "test_orphan.py")
    ]
    assert report["summary"]["canonical_ids"] == 4
    assert report["summary"]["covered"] == 2
    assert report["summary"]["uncovered"] == 2
    assert report["summary"]["done_ids"] == 2
    assert report["summary"]["done_uncovered"] == 0


def test_done_gap_fails_loudly(tmp_path: Any) -> None:
    report, _ = build_fixture(tmp_path, files={
        "test_covered.py": "covers AVUI-RUN-001 only\n",
    }, evidence=[])
    by_id = {entry["id"]: entry for entry in report["requirements"]}
    failures = check_report(report)
    assert failures == [
        f"{GAP_CHECK}: AVUI-RUN-002: Done matrix row "
        f"{by_id['AVUI-RUN-002']['matrix_row']!r} has no covering "
        "test or artifact"
    ]
    assert report["summary"]["done_uncovered"] == 1
    assert report["orphans"]["uncovered_ids"] == [
        "AVUI-DOC-001", "AVUI-RUN-002", "AVUI-RUN-003",
    ]
    # Partial and N/A rows without coverage are flagged, never failed.
    assert not any("AVUI-RUN-003" in f for f in failures)
    assert not any("AVUI-DOC-001" in f for f in failures)


def test_done_gap_failure_clears_when_coverage_arrives(tmp_path: Any) -> None:
    files = {"test_covered.py": "covers AVUI-RUN-001 only\n"}
    report, _ = build_fixture(tmp_path, files=files, evidence=[])
    assert check_report(report)
    files["test_covered.py"] += "now also AVUI-RUN-002\n"
    report, _ = build_fixture(tmp_path, files=files, evidence=[])
    assert check_report(report) == []
    assert report["summary"]["done_uncovered"] == 0


def test_unknown_citations_are_visible_never_coverage(tmp_path: Any) -> None:
    report, _ = build_fixture(tmp_path, files={
        "test_typo.py": "cites AVUI-XRUN-003 (a fixture-only ID)\n",
    })
    assert report["orphans"]["unknown_citations"] == ["AVUI-XRUN-003"]
    for entry in report["requirements"]:
        assert "AVUI-XRUN-003" not in entry["tests"]
        assert "AVUI-XRUN-003" not in entry["artifacts"]


def test_missing_matrix_rows_flagged_for_canonical_ids(tmp_path: Any) -> None:
    report, _ = build_fixture(tmp_path, canonical=CANONICAL + ["AVUI-CLI-009"])
    assert report["matrix"]["missing_rows"] == ["AVUI-CLI-009"]
    by_id = {entry["id"]: entry for entry in report["requirements"]}
    assert by_id["AVUI-CLI-009"]["matrix_row"] is None
    assert by_id["AVUI-CLI-009"]["done"] is False


def test_report_is_byte_stable(tmp_path: Any) -> None:
    first, _ = build_fixture(tmp_path)
    second, _ = build_fixture(tmp_path)
    assert canonical_report_json(first) == canonical_report_json(second)
    text = canonical_report_json(first)
    assert text.endswith("\n")
    assert json.loads(text) == first
    with pytest.raises(ValidationError):
        canonical_report_json(["not", "a", "report"])  # type: ignore[arg-type]


def test_canonical_json_rejects_nan() -> None:
    with pytest.raises(ValueError):
        canonical_report_json({"$schema": SCHEMA_ID, "value": float("nan")})


def test_cli_check_exit_codes(tmp_path: Any) -> None:
    matrix = tmp_path / "matrix.md"
    matrix.write_text(matrix_text(BASE_ROWS), encoding="utf-8")
    ledger = tmp_path / "ledger.json"
    ledger.write_text(ledger_text(CANONICAL), encoding="utf-8")
    emap = tmp_path / "emap.json"
    emap.write_text(evidence_text([
        {"id": "AVUI-RUN-002", "acceptance": ["AC-01-RUN-TWO"]},
    ]), encoding="utf-8")
    tests = make_tests(tmp_path / "cli" / "tests", {
        "test_covered.py": "covers AVUI-RUN-001\n",
    })
    base = [
        "--matrix", str(matrix), "--ledger", str(ledger),
        "--evidence-map", str(emap), "--tests", str(tests),
    ]
    # The artifact dimension covers AVUI-RUN-002, so the check passes.
    out = tmp_path / "report.json"
    assert main([*base, "--check", "--output", str(out)]) == EXIT_PASS
    assert out.is_file()
    document = json.loads(out.read_text(encoding="utf-8"))
    assert document["$schema"] == SCHEMA_ID
    assert document["summary"]["done_uncovered"] == 0
    # Removing the artifact dimension exposes the Done-row gap loudly.
    assert main([*base, "--no-evidence-map", "--check"]) == EXIT_GAPS
    # Restoring coverage through the test tree clears it again.
    (tests / "test_covered.py").write_text(
        "covers AVUI-RUN-001 and AVUI-RUN-002\n", encoding="utf-8")
    assert main([*base, "--no-evidence-map", "--check"]) == EXIT_PASS
    # A missing test tree is a usage error.
    assert main([*base, "--tests", str(tmp_path / "nope"), "--check"]) == (
        EXIT_USAGE
    )


# ---------------------------------------------------------------------------
# Evidence-map folding
# ---------------------------------------------------------------------------


def test_evidence_artifacts_count_as_coverage(tmp_path: Any) -> None:
    report, _ = build_fixture(tmp_path, files={
        "test_covered.py": "covers AVUI-RUN-001 only\n",
    })
    by_id = {entry["id"]: entry for entry in report["requirements"]}
    assert by_id["AVUI-RUN-002"]["covered"] is True
    assert check_report(report) == []


def test_load_evidence_artifacts_rejects_broken_input() -> None:
    with pytest.raises(CoverageError):
        load_evidence_artifacts("[]")
    with pytest.raises(CoverageError):
        load_evidence_artifacts(json.dumps({"records": "nope"}))


def test_load_canonical_ids_rejects_broken_input() -> None:
    with pytest.raises(CoverageError):
        load_canonical_ids("null")
    with pytest.raises(CoverageError):
        load_canonical_ids(json.dumps({"requirements": []}))


# ---------------------------------------------------------------------------
# Live corpus: input-derived invariants plus current-state truths that only
# docs edits can change (flagged for the ratification fold-in).
# ---------------------------------------------------------------------------


def test_live_report_is_deterministic_and_complete() -> None:
    first = build_default_report()
    second = build_default_report()
    assert canonical_report_json(first) == canonical_report_json(second)
    summary = first["summary"]
    assert summary["canonical_ids"] == summary["requirements"]
    assert len(first["requirements"]) == summary["canonical_ids"]
    ids = [entry["id"] for entry in first["requirements"]]
    assert ids == sorted(ids)
    assert len(ids) == len(set(ids))
    base_keys = {
        "id", "area", "covered", "tests", "artifacts",
        "matrix_row", "cpp_status", "python_status", "done",
    }
    for entry in first["requirements"]:
        assert set(entry) in (base_keys, base_keys | {"uncovered"})
    assert first["inputs"]["matrix"] == "docs/progress_matrix.md"
    assert first["inputs"]["test_trees"] == ["python/tests", "cpp/tests"]
    assert first["inputs"]["evidence_map"] == (
        "docs/audit/requirement-evidence-map.json"
    )
    assert first["inputs"]["ledger"] == "docs/audit/requirement-ledger.json"


def test_live_done_gaps_fail_exactly_once_per_id() -> None:
    report = build_default_report()
    failures = check_report(report)
    done_uncovered = {
        entry["id"]
        for entry in report["requirements"]
        if entry["done"] and not entry["covered"]
    }
    attributed = {failure.split(":")[1].strip() for failure in failures}
    assert len(failures) == len(done_uncovered)
    assert attributed == done_uncovered
    assert all(failure.startswith(f"{GAP_CHECK}: ") for failure in failures)
    covered = {
        entry["id"]
        for entry in report["requirements"]
        if entry["done"] and entry["covered"]
    }
    # A covered sibling ID may legitimately appear inside a group row
    # expression quoted in a gap message; only the attributed ID field
    # must never point at a covered requirement.
    assert not (attributed & covered)


def test_live_spot_mappings() -> None:
    report = build_default_report()
    by_id = {entry["id"]: entry for entry in report["requirements"]}
    assert "python/tests/test_bench_harness.py" in (
        by_id["AVUI-PERF-006"]["tests"]
    )
    assert by_id["AVUI-TEST-035"]["covered"] is True
    assert by_id["AVUI-TEST-035"]["done"] is True
    assert by_id["AVUI-DOC-008"]["cpp_status"] == "N/A"


def test_live_matrix_data_quality_is_surfaced() -> None:
    report = build_default_report()
    matrix = report["matrix"]
    assert matrix["parse_issues"] == []
    # R7 wave-end matrix hygiene (commit c15925d) fixed the deliberate
    # AVUI-OBS-018/019 duplicate+conflict canaries (the group row now
    # reads "017, 020..021"). The live data-quality shape to surface now
    # is the informational R7e evidence-row overlap — requirement rows
    # cited again by the swarm evidence row — plus the cleaned state:
    # no missing rows, no status conflicts.
    assert "AVUI-REL-016" in matrix["duplicate_ids"]
    assert "AVUI-TEST-041" in matrix["duplicate_ids"]
    assert "AVUI-OBS-018" not in matrix["duplicate_ids"]
    assert "AVUI-OBS-019" not in matrix["duplicate_ids"]
    assert matrix["missing_rows"] == []
    assert matrix["status_conflicts"] == []
    by_id = {entry["id"]: entry for entry in report["requirements"]}
    assert by_id["AVUI-OBS-018"]["done"] is True
    assert by_id["AVUI-OBS-018"]["cpp_status"] == "Done"
    assert by_id["AVUI-OBS-001"]["cpp_status"] == "Partial"


def test_live_orphans_both_ways_are_visible() -> None:
    report = build_default_report()
    orphans = report["orphans"]
    assert orphans["uncovered_ids"]
    assert orphans["uncited_tests"]
    scans = report["summary"]["scans"]
    assert {scan["root"] for scan in scans} == {"python/tests", "cpp/tests"}
    for scan in scans:
        assert scan["test_files"] > 0
        assert scan["cited_ids"] > 0
        assert scan["uncited_tests"] >= 0
    cited_labels = {
        file_label
        for entry in report["requirements"]
        for file_label in entry["tests"]
    }
    assert cited_labels
    assert set(orphans["uncited_tests"]) & cited_labels == set()


def test_live_cli_exit_code_is_pass_or_gaps() -> None:
    assert main(["--stdout"]) in (EXIT_PASS, EXIT_GAPS)
