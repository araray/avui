"""Focused tests for the mechanical governance and traceability auditor.

Covers AVUI-DOC-001..011 evidence, ARCH-001 structural evidence,
AVUI-TEST-020..024 matrix mechanics, and the task-card acceptance classes:
the former letter-only area parser failure, duplicate IDs, invalid ranges,
unbound MUST/SHALL, missing control fields, and the full current corpus.

Matrix mechanics named per ID: AVUI-TEST-021 regeneration currency (a
stale committed audit fails review), AVUI-TEST-022 artifact-mapping
grammar with verification-field parity, AVUI-TEST-023 forbidden "code
exists" and empty artifact columns, AVUI-TEST-024 phrase-registry
audit, and the AVUI-TEST-055 plan meta-contract clauses the same audit
enforces (registered vocabulary, AC-family artifact joins).
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO_ROOT / "scripts" / "audit_governance.py"
_SPEC = importlib.util.spec_from_file_location("audit_governance", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
audit_governance = importlib.util.module_from_spec(_SPEC)
sys.modules["audit_governance"] = audit_governance
_SPEC.loader.exec_module(audit_governance)

SPECS_DIR = _REPO_ROOT / "docs" / "specs"
EXCEPTIONS = _REPO_ROOT / "scripts" / "governance_audit_exceptions.json"
LEDGER_PATH = _REPO_ROOT / "docs" / "audit" / "requirement-ledger.json"
SUMMARY_PATH = _REPO_ROOT / "docs" / "audit" / "governance-summary.md"

FILE_NAMES = [f"{n:02d}-{slug}.md" for n, slug in enumerate([
    "governance", "vision-usecases", "concepts-model", "runtime-architecture",
    "rendering-layout-input", "widget-catalog", "data-command-sources",
    "declarative-cli", "tags-selectors", "agent-repl-profile",
    "agent-control-protocols", "cpp-implementation", "python-implementation",
    "persistence-plugins-observability", "quality-security-portability",
    "acceptance-roadmap-migration", "appendices",
])]

GOV_BASE = """## 1. Governance, Conventions, and Requirement Traceability

**Document control:** version `1.0.0-test.0`; status: draft; master file `00-governance.md` of the 17-file Markdown master set.

Approved provenance sources are retained items 1-153, N-features N-01..N-62, decisions D-01..D-34, corrections C-01..C-12 as qualifiers, and orchestrator ratifications ([RAT §n]).

### 1.1 Registries

| Area | Scope | Area | Scope | Area | Scope |
|---|---|---|---|---|---|
| `RUN` | runtime | `A11Y` | accessibility | `I18N` | internationalization |
| `DOC` | documentation | | | | |

| Method-specific phrase | Base method |
|---|---|
| Specification review | Inspection |
| Unit or property test | Test |

#### 1.3.1 Governance requirements

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-DOC-001 | Governance statements SHOULD bind to a canonical requirement ID. | Specification review | core-1.0 | retained item 153 |
| AVUI-DOC-002 | Requirement IDs MUST use the ratified grammar. | Specification review | core-1.0 | retained item 153 |
| AVUI-DOC-003 | Requirement rows MUST carry the five fields. | Specification review | core-1.0 | retained item 153 |
| AVUI-DOC-004 | Release applicability MUST be exactly one of `core-1.0`, `staged-1.0`, `optional-capability`, or `deferred`. | Specification review | core-1.0 | retained item 153 |

### 1.2 Version History

| Version | Date | Change summary | Affected canonical requirement IDs | Reviewer / approver |
|---|---|---|---|---|
| 1.0.0-test.0 | 2026-01-01 | initial fixture | AVUI-DOC-001…004 | fixture author |
"""

OTHER_BASE = """## {chapter}. Fixture chapter

**Document control:** version `1.0.0-test.0`; status: draft; master file `{name}` of the 17-file Markdown master set.

### {chapter}.9 Version History

| Version | Date | Change summary | Affected canonical requirement IDs | Reviewer / approver |
|---|---|---|---|---|
| 1.0.0-test.0 | 2026-01-01 | initial fixture | AVUI-DOC-001…004 | fixture author |
"""

MATRIX_HEADER = (
    "| Canonical ID | Owning file/section | Release applicability "
    "| Verification method(s) | Provenance "
    "| Acceptance/verification artifact |\n"
    "|---|---|---|---|---|---|\n"
)

DOC_MATRIX_ROWS = [
    ("AVUI-DOC-001", "[file 00, §1.3.1]", "core-1.0", "Specification review",
     "retained item 153"),
    ("AVUI-DOC-002", "[file 00, §1.3.1]", "core-1.0", "Specification review",
     "retained item 153"),
    ("AVUI-DOC-003", "[file 00, §1.3.1]", "core-1.0", "Specification review",
     "retained item 153"),
    ("AVUI-DOC-004", "[file 00, §1.3.1]", "core-1.0", "Specification review",
     "retained item 153"),
]


def file_01(section_rows: str = "") -> str:
    """File 01 with a numbered section for requirement rows."""
    return (
        "## 2. Vision, Use Cases, and Product Scope\n"
        "\n"
        "**Document control:** version `1.0.0-test.0`; status: draft;"
        " master file `01-vision-usecases.md` of the 17-file Markdown master"
        " set.\n"
        "\n"
        "#### 2.1.1 Scope\n"
        "\n"
        f"{section_rows}"
        "\n"
        "### 2.9 Version History\n"
        "\n"
        "| Version | Date | Change summary | Affected canonical requirement IDs"
        " | Reviewer / approver |\n"
        "|---|---|---|---|---|\n"
        "| 1.0.0-test.0 | 2026-01-01 | initial fixture | AVUI-DOC-001…004"
        " | fixture author |\n"
    )


def matrix_table(rows: list[tuple[str, str, str, str, str]]) -> str:
    body = MATRIX_HEADER
    for ident, ref, applicability, verification, provenance in rows:
        body += (
            f"| {ident} | {ref} | {applicability} | {verification} "
            f"| {provenance} | AC-GOV (audit artifact) |\n"
        )
    return body


def full_matrix(
    rows: list[tuple[str, str, str, str, str]] | None = None,
) -> str:
    return matrix_table(DOC_MATRIX_ROWS + (rows or []))


def make_specs(
    tmp_path: Any, overrides: dict[str, str] | None = None
) -> Any:
    """Write a complete, valid 17-file fixture set; return the specs dir."""
    specs = tmp_path / "specs"
    specs.mkdir(exist_ok=True)
    for name in FILE_NAMES:
        if overrides and name in overrides:
            content = overrides[name]
        elif name == "00-governance.md":
            content = GOV_BASE
        elif name == "15-acceptance-roadmap-migration.md":
            content = FILE_15_BASE.format(matrix=full_matrix())
        elif name == "01-vision-usecases.md":
            content = file_01()
        else:
            number = int(name[:2])
            content = OTHER_BASE.format(chapter=number + 1, name=name)
        (specs / name).write_text(content, encoding="utf-8")
    return specs


FILE_15_BASE = (
    "## 16. Acceptance, Roadmap, and Migration\n"
    "\n"
    "**Document control:** version `1.0.0-test.0`; status: draft; master file"
    " `15-acceptance-roadmap-migration.md` of the 17-file Markdown master"
    " set.\n"
    "\n"
    "{matrix}\n"
    "\n"
    "### 16.9 Version History\n"
    "\n"
    "| Version | Date | Change summary | Affected canonical requirement IDs "
    "| Reviewer / approver |\n"
    "|---|---|---|---|---|\n"
    "| 1.0.0-test.0 | 2026-01-01 | initial fixture | AVUI-DOC-001…004 "
    "| fixture author |\n"
)


def run_audit(specs_dir: Any, exceptions: Any = None) -> dict[str, Any]:
    """Audit a corpus; an exceptions value of None uses empty exception data."""
    if exceptions is None:
        exceptions = specs_dir.parent / "empty-exceptions.json"
        if not exceptions.exists():
            exceptions.write_text('{"exceptions": []}\n', encoding="utf-8")
    ledger, _summary = audit_governance.audit(specs_dir, exceptions)
    return ledger


def empty_exceptions(tmp_path: Any) -> Any:
    path = tmp_path / "exceptions.json"
    path.write_text('{"exceptions": []}\n', encoding="utf-8")
    return path


def uncovered_codes(ledger: dict[str, Any]) -> list[str]:
    return sorted({f["code"] for f in ledger["findings"]
                   if f["accepted_by"] is None})


REQ_TABLE_HEADER = (
    "| Canonical ID | Normative statement | Verification method "
    "| Release applicability | Provenance |\n"
    "|---|---|---|---|---|\n"
)


def fixture_row(ident: str, ref: str = "[file 01, §2.1.1]",
                applicability: str = "core-1.0",
                verification: str = "Specification review",
                provenance: str = "retained item 153",
                statement: str = "Implementations MUST do the thing.") -> str:
    return (
        f"| {ident} | {statement} | {verification} | {applicability} "
        f"| {provenance} |\n"
    )


def file_01_with_rows(rows: str) -> str:
    return file_01(REQ_TABLE_HEADER + rows)


def base_with_rows(
    rows: str, matrix: str | None = None,
) -> dict[str, str]:
    return {
        "01-vision-usecases.md": file_01_with_rows(rows),
        "15-acceptance-roadmap-migration.md": FILE_15_BASE.format(
            matrix=matrix if matrix is not None else full_matrix()),
    }


# ---------------------------------------------------------------------------
# Current corpus
# ---------------------------------------------------------------------------


def test_current_corpus_passes() -> None:
    ledger = run_audit(SPECS_DIR, EXCEPTIONS)
    assert ledger["summary"]["result"] == "pass"
    assert ledger["summary"]["findings_uncovered"] == 0
    assert ledger["summary"]["stale_exceptions"] == 0


def test_current_corpus_inventory() -> None:
    ledger = run_audit(SPECS_DIR, EXCEPTIONS)
    assert ledger["summary"]["master_files"] == 17
    # 685 ratified rows through the R1 implementation wave plus the five
    # RUN-048/049/050/053/055 rows of the R1 wave-end ratification, the
    # five STY-008..012 rows of the R2-a wave-end ratification, the two
    # WID-044/045 rows of the R2-b wave-end ratification, the 24
    # REN/TXT/LAY/STY rows of the R3 docs-only ratification, the 12
    # DOM/RUN/CMD/FOC/WID rows of the R4 wave-end ratification, and the 20
    # OBS/WID rows of the R5 wave-end ratification, and the 19 rows of the
    # R6 wave-end ratification (15 BCK/PORT/RUN engineering + the four
    # Phase-A formalizations), and the 26 rows of the R7 wave-end
    # ratification (19 TEST harness/goldens/devtools rows incl. the
    # pre-landed TEST-043, plus REL-016..020/SEC-026/027 from DESIGN 21).
    assert ledger["summary"]["requirements"] == 798
    assert ledger["summary"]["unique_ids"] == 798
    assert ledger["summary"]["matrix_rows"] == 798
    ids = [r["id"] for r in ledger["requirements"]]
    assert len(ids) == len(set(ids))
    assert "AVUI-DOC-001" in ids and "AVUI-TEST-037" in ids


def test_alphanumeric_area_codes_parsed() -> None:
    """Regression: the former letter-only area parser dropped A11Y and I18N."""
    ledger = run_audit(SPECS_DIR, EXCEPTIONS)
    areas = {a["area"] for a in ledger["areas"]}
    assert "A11Y" in areas
    assert "I18N" in areas
    ids = {r["id"] for r in ledger["requirements"]}
    assert {f"AVUI-A11Y-{n:03d}" for n in range(1, 8)} <= ids
    assert {f"AVUI-I18N-{n:03d}" for n in range(1, 5)} <= ids


def test_id_grammar_accepts_alphanumeric_areas() -> None:
    assert audit_governance.ID_FULL_RE.match("AVUI-A11Y-001")
    assert audit_governance.ID_FULL_RE.match("AVUI-I18N-001")
    assert audit_governance.ID_FULL_RE.match("AVUI-RUN-042")
    assert not audit_governance.ID_FULL_RE.match("AVUI-1RUN-001")
    assert not audit_governance.ID_FULL_RE.match("AVUI-RUN-42")


def test_corpus_determinism() -> None:
    ledger_a, summary_a = audit_governance.audit(SPECS_DIR, EXCEPTIONS)
    ledger_b, summary_b = audit_governance.audit(SPECS_DIR, EXCEPTIONS)
    assert json.dumps(ledger_a, indent=2) == json.dumps(ledger_b, indent=2)
    assert summary_a == summary_b


def test_committed_audit_outputs_are_current() -> None:
    """Committed docs/audit artifacts must match a fresh audit (byte-stable)."""
    ledger, summary = audit_governance.audit(SPECS_DIR, EXCEPTIONS)
    assert LEDGER_PATH.read_text(encoding="utf-8") == (
        json.dumps(ledger, indent=2, ensure_ascii=False) + "\n"
    )
    assert SUMMARY_PATH.read_text(encoding="utf-8") == summary


def test_accepted_exceptions_surface_open_i00_findings() -> None:
    ledger = run_audit(SPECS_DIR, EXCEPTIONS)
    accepted = ledger["exceptions"]
    key_001 = [e for e in accepted if e["check"] == "AUD-KEY-001"]
    assert len(key_001) == 7
    open_sites = [e for e in key_001 if e["owner"] == "I00"]
    assert len(open_sites) == 3
    quotes = {e["quote"] for e in open_sites}
    assert "order MUST NOT change the command schema" in quotes
    assert "Config-time validation: the target model MUST declare" in quotes
    assert "Default MUST be deny unless the trusted profile" in quotes
    assert all(e["disposition"].startswith("open") for e in open_sites)
    assert not [e for e in accepted if e["stale"]]


def test_current_corpus_area_ledger_and_matrix() -> None:
    ledger = run_audit(SPECS_DIR, EXCEPTIONS)
    maint = next(a for a in ledger["areas"] if a["area"] == "MAINT")
    assert maint["contiguous"] is False
    assert maint["gaps"] == [list(range(4, 16))]
    assert maint["accepted_gap_runs"] == 1
    assert ledger["matrix"]["missing_ids"] == []
    assert ledger["matrix"]["unknown_ids"] == []
    for entry in ledger["requirements"]:
        assert entry["release_applicability"] in {
            "core-1.0", "staged-1.0", "optional-capability", "deferred"}


# ---------------------------------------------------------------------------
# Synthetic fixtures: fault injection
# ---------------------------------------------------------------------------


def test_fixture_passes_without_injected_faults(tmp_path: Any) -> None:
    ledger = run_audit(make_specs(tmp_path))
    assert ledger["summary"]["result"] == "pass"


def test_duplicate_definition(tmp_path: Any) -> None:
    row = fixture_row("AVUI-RUN-001") + fixture_row("AVUI-RUN-001")
    overrides = base_with_rows(row, full_matrix([
        ("AVUI-RUN-001", "[file 01, §2.1.1]", "core-1.0",
         "Specification review", "retained item 153")]))
    ledger = run_audit(make_specs(tmp_path, overrides))
    assert "AUD-ID-003" in uncovered_codes(ledger)


def test_invalid_id_grammar_and_area(tmp_path: Any) -> None:
    rows = (fixture_row("AVUI-RUN-12") + fixture_row("AVUI-RUN-002")
            + fixture_row("AVUI-XRUN-003"))
    overrides = base_with_rows(rows, full_matrix([
        ("AVUI-RUN-002", "[file 01, §2.1.1]", "core-1.0",
         "Specification review", "retained item 153")]))
    ledger = run_audit(make_specs(tmp_path, overrides))
    assert "AUD-ID-001" in uncovered_codes(ledger)
    assert "AUD-ID-002" in uncovered_codes(ledger)
    assert "AUD-MTX-001" in uncovered_codes(ledger)


def test_sequence_gap_and_explicit_exception(tmp_path: Any) -> None:
    rows = fixture_row("AVUI-RUN-001") + fixture_row("AVUI-RUN-003")
    matrix = full_matrix([
        ("AVUI-RUN-001", "[file 01, §2.1.1]", "core-1.0",
         "Specification review", "retained item 153"),
        ("AVUI-RUN-003", "[file 01, §2.1.1]", "core-1.0",
         "Specification review", "retained item 153"),
    ])
    overrides = base_with_rows(rows, matrix)
    specs = make_specs(tmp_path, overrides)
    ledger = run_audit(specs)
    gaps = [f for f in ledger["findings"] if f["code"] == "AUD-ID-004"]
    assert len(gaps) == 1 and gaps[0]["area"] == "RUN"
    assert gaps[0]["seqs"] == [2]
    # Accepted via explicit data, never a hard-coded skip.
    exceptions_path = tmp_path / "exc.json"
    exceptions_path.write_text(json.dumps({
        "exceptions": [{
            "check": "AUD-ID-004",
            "match": {"area": "RUN", "seq_from": 2, "seq_to": 2},
            "justification": "documented intentional fixture gap",
            "disposition": "accepted-documented-gap",
            "owner": "none",
        }]
    }), encoding="utf-8")
    ledger = run_audit(specs, exceptions_path)
    assert ledger["summary"]["result"] == "pass"


def test_tombstone_validation(tmp_path: Any) -> None:
    good = fixture_row(
        "AVUI-RUN-001",
        statement="Old statement. DEPRECATED — superseded by AVUI-RUN-002.")
    bad = fixture_row(
        "AVUI-RUN-003", statement="DEPRECATED — deleted by whimsy.")
    rows = good + bad + fixture_row("AVUI-RUN-002")
    matrix = full_matrix([
        ("AVUI-RUN-001", "[file 01, §2.1.1]", "core-1.0",
         "Specification review", "retained item 153"),
        ("AVUI-RUN-002", "[file 01, §2.1.1]", "core-1.0",
         "Specification review", "retained item 153"),
        ("AVUI-RUN-003", "[file 01, §2.1.1]", "core-1.0",
         "Specification review", "retained item 153"),
    ])
    overrides = base_with_rows(rows, matrix)
    ledger = run_audit(make_specs(tmp_path, overrides))
    assert "AUD-ID-005" in uncovered_codes(ledger)
    by_id = {r["id"]: r for r in ledger["requirements"]}
    assert by_id["AVUI-RUN-001"]["tombstone"] == {
        "kind": "superseded_by", "target": "AVUI-RUN-002"}


def test_unbound_keyword_and_binding(tmp_path: Any) -> None:
    overrides = {
        "01-vision-usecases.md":
            file_01_with_rows(fixture_row("AVUI-RUN-001")
                              + fixture_row("AVUI-RUN-002"))
            + "\nProse below a table: the runtime MUST never sleep.\n",
        "15-acceptance-roadmap-migration.md": FILE_15_BASE.format(
            matrix=full_matrix([
                ("AVUI-RUN-001", "[file 01, §2.1.1]", "core-1.0",
                 "Specification review", "retained item 153"),
                ("AVUI-RUN-002", "[file 01, §2.1.1]", "core-1.0",
                 "Specification review", "retained item 153"),
            ])),
    }
    ledger = run_audit(make_specs(tmp_path, overrides))
    unbound = [f for f in ledger["findings"] if f["code"] == "AUD-KEY-001"]
    assert len(unbound) == 1
    assert "the runtime MUST never sleep" in unbound[0]["quote"]


def test_missing_control_fields(tmp_path: Any) -> None:
    broken = (
        "## 3. Chapter\n"
        "\n"
        "**Document control:** version `1.0.0-test.0`; status: bogus;"
        " master file `02-concepts-model.md` of the set.\n"
    )
    overrides = {"02-concepts-model.md": broken}
    ledger = run_audit(make_specs(tmp_path, overrides))
    docs_codes = {f["code"] for f in ledger["findings"]}
    assert "AUD-DOC-001" in docs_codes
    assert "AUD-DOC-003" in docs_codes
    messages = [f["message"] for f in ledger["findings"]
                if f["code"] == "AUD-DOC-001"]
    assert any("bogus" in m for m in messages)


def test_applicability_and_phrase_registry(tmp_path: Any) -> None:
    row = fixture_row("AVUI-RUN-001", applicability="beta-only",
                      verification="Unit test")
    overrides = base_with_rows(row, full_matrix([
        ("AVUI-RUN-001", "[file 01, §2.1.1]", "beta-only", "Unit test",
         "retained item 153")]))
    ledger = run_audit(make_specs(tmp_path, overrides))
    assert "AUD-FLD-002" in uncovered_codes(ledger)
    assert "AUD-FLD-003" in uncovered_codes(ledger)


def test_provenance_orphan_and_range(tmp_path: Any) -> None:
    row = fixture_row("AVUI-RUN-001", provenance="DS:LEGACY-001")
    row2 = fixture_row("AVUI-RUN-002", provenance="retained item 900")
    overrides = base_with_rows(row + row2, full_matrix([
        ("AVUI-RUN-001", "[file 01, §2.1.1]", "core-1.0",
         "Specification review", "DS:LEGACY-001"),
        ("AVUI-RUN-002", "[file 01, §2.1.1]", "core-1.0",
         "Specification review", "retained item 900"),
    ]))
    ledger = run_audit(make_specs(tmp_path, overrides))
    assert "AUD-FLD-004" in uncovered_codes(ledger)
    assert "AUD-FLD-005" in uncovered_codes(ledger)


def test_matrix_mismatch_and_artifact(tmp_path: Any) -> None:
    row = fixture_row("AVUI-RUN-001")
    bad_matrix = full_matrix([
        ("AVUI-RUN-001", "[file 02, §2.1.1]", "staged-1.0",
         "Specification review", "retained item 153"),
    ]).replace("AC-GOV (audit artifact)", "code exists")
    overrides = base_with_rows(row, bad_matrix)
    ledger = run_audit(make_specs(tmp_path, overrides))
    assert "AUD-MTX-002" in uncovered_codes(ledger)
    assert "AUD-MTX-003" in uncovered_codes(ledger)
    assert "AUD-MTX-004" in uncovered_codes(ledger)


def test_matrix_missing_row(tmp_path: Any) -> None:
    overrides = base_with_rows(fixture_row("AVUI-RUN-001"))
    ledger = run_audit(make_specs(tmp_path, overrides))
    assert "AUD-MTX-001" in uncovered_codes(ledger)


def test_unresolvable_table_reference(tmp_path: Any) -> None:
    overrides = {
        "01-vision-usecases.md": file_01() + "\nSee Table 2.9 for details.\n",
    }
    ledger = run_audit(make_specs(tmp_path, overrides))
    assert "AUD-REF-001" in uncovered_codes(ledger)


def test_stray_requirement_row(tmp_path: Any) -> None:
    broken = (
        "## 3. Chapter\n"
        "\n"
        "**Document control:** version `1.0.0-test.0`; status: draft;"
        " master file `02-concepts-model.md` of the 17-file Markdown master"
        " set.\n"
        "\n"
        "| Canonical ID | Statement |\n"
        "|---|---|\n"
        "| AVUI-RUN-001 | MUST work |\n"
        "\n"
        "### 3.9 Version History\n"
        "\n"
        "| Version | Date | Change summary | Affected canonical requirement IDs"
        " | Reviewer / approver |\n"
        "|---|---|---|---|---|\n"
        "| 1.0.0-test.0 | 2026-01-01 | initial | AVUI-DOC-001…004 "
        "| fixture author |\n"
    )
    overrides = {"02-concepts-model.md": broken}
    ledger = run_audit(make_specs(tmp_path, overrides))
    assert "AUD-STR-001" in uncovered_codes(ledger)


def test_stale_exception_is_an_error(tmp_path: Any) -> None:
    specs = make_specs(tmp_path)
    exceptions_path = tmp_path / "exc.json"
    exceptions_path.write_text(json.dumps({
        "exceptions": [{
            "check": "AUD-KEY-001",
            "match": {"file": "01-vision-usecases.md",
                      "quote": "no such sentence exists"},
            "justification": "stale",
            "disposition": "accepted",
            "owner": "none",
        }]
    }), encoding="utf-8")
    ledger = run_audit(specs, exceptions_path)
    assert "AUD-EXC-001" in uncovered_codes(ledger)
    assert ledger["summary"]["result"] == "fail"
    assert ledger["summary"]["stale_exceptions"] == 1


def broken_specs(tmp_path: Any) -> Any:
    rows = (
        fixture_row("AVUI-RUN-001", applicability="beta-only",
                    verification="Unit test", provenance="DS:X")
        + fixture_row("AVUI-RUN-001", applicability="beta-only",
                      verification="Unit test", provenance="DS:X")
    )
    return make_specs(tmp_path, base_with_rows(rows))


def test_exit_codes_and_stable_ordering(tmp_path: Any) -> None:
    specs = make_specs(tmp_path)
    out_json = tmp_path / "ledger.json"
    out_md = tmp_path / "summary.md"
    rc = audit_governance.main([
        "--specs", str(specs),
        "--exceptions", str(empty_exceptions(tmp_path)),
        "--output-json", str(out_json), "--output-summary", str(out_md),
        "--quiet",
    ])
    assert rc == 0
    rc = audit_governance.main([
        "--specs", str(broken_specs(tmp_path)),
        "--exceptions", str(empty_exceptions(tmp_path)),
        "--output-json", str(out_json), "--output-summary", str(out_md),
        "--no-write",
    ])
    assert rc == 2
    ledger = json.loads(out_json.read_text(encoding="utf-8"))
    keys = [(f["code"], f["file"], f["line"]) for f in ledger["findings"]]
    assert keys == sorted(keys)


def test_escaped_pipes_in_statements(tmp_path: Any) -> None:
    row = (
        "| AVUI-RUN-001 | Grammar `a\\|b` MUST split safely | "
        "Unit or property test | core-1.0 | retained item 153 |\n"
    )
    overrides = base_with_rows(row, full_matrix([
        ("AVUI-RUN-001", "[file 01, §2.1.1]", "core-1.0",
         "Unit or property test", "retained item 153"),
    ]))
    ledger = run_audit(make_specs(tmp_path, overrides))
    by_id = {r["id"]: r for r in ledger["requirements"]}
    assert by_id["AVUI-RUN-001"]["statement"].count("|") == 1
    assert ledger["summary"]["result"] == "pass"


def test_finding_codes_have_registry_entries() -> None:
    registered = {code for code, _, _, _ in audit_governance.CHECKS}
    for code in ("AUD-DOC-003", "AUD-ID-003", "AUD-KEY-001",
                 "AUD-FLD-004", "AUD-MTX-003", "AUD-EXC-001"):
        assert code in registered
