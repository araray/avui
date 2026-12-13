#!/usr/bin/env python3
"""AVUI mechanical governance and traceability auditor (AVUI-DOC-001..011).

Deterministic, stdlib-only auditor for the 17-file specification master set
(docs/specs/00-governance.md .. 16-appendices.md). It validates the corpus
against file 00's own governance tables and cross-checks the file 15
consolidated traceability matrix (AVUI-TEST-020..024), then emits:

* a machine-readable requirement ledger (JSON), and
* a human-readable audit summary (Markdown).

Normative basis (docs/specs/00-governance.md): ID grammar and area registry
(§1.1.3), keyword binding (§1.1.1), five-field row format (§1.1.4/AVUI-DOC-003),
applicability domains (AVUI-DOC-004), traceability policy (§1.3.1/AVUI-DOC-005),
verification-phrase registry (§1.3.1/AVUI-DOC-011), document control
(§1.3.2/AVUI-DOC-007), heading depth (§1.1.4), and table numbering/citation
conventions (§1.1.4). Matrix mechanics: docs/specs/15-acceptance-roadmap-
migration.md §16.1.1 (AVUI-TEST-020..024).

The tool never edits the corpus. Uncovered findings fail the run with a
non-zero exit status and bounded, stable-ordered diagnostics. Accepted
current exceptions are explicit data in scripts/governance_audit_exceptions.json,
never hard-coded skips; a stale exception (one that no longer matches a
finding) is itself an error.

Usage:
    python3 scripts/audit_governance.py [--specs DIR] [--exceptions FILE]
        [--output-json PATH] [--output-summary PATH] [--no-write] [--quiet]
    python3 scripts/audit_governance.py --design DIR [--design-exceptions FILE]
        [--output-json PATH] [--output-summary PATH] [--no-write] [--quiet]

With --design DIR the tool audits the DESIGN authoring corpus (16
numbered parts 00, 01, 02, 10-22 plus README.md; parts 03-09
reserved-absent) under the D-* check family instead of docs/specs, per
DESIGN/21-quality-invariants.md AVUI-D-21.10. Registries (area codes,
verification phrases, release-applicability domain, provenance bounds)
are read in-process from docs/specs/00-governance.md. TEST-055
(DESIGN/18-testing-devtools.md) semantics: (a) registered verification
vocabulary only, enforced mechanically by D-FLD-003; (b) acceptance-plan
gates must be local, reproducible commands (no CI, ADR-0012); (c) every
row joins/extends an AC family or mints a pack. (b)/(c) findings carry
severity "routed": they return to the owning author and never fail the
run. The emitted ledger must equal part 22's global requirement-ID
ledger (AGT-032).

Exit codes: 0 audit pass, 1 usage/IO error, 2 audit failure (uncovered
error-severity findings or stale exceptions; routed findings never fail).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

TOOL_VERSION = "1.0.0"
LEDGER_VERSION = "1.0.0"

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SPECS = REPO_ROOT / "docs" / "specs"
DEFAULT_EXCEPTIONS = REPO_ROOT / "scripts" / "governance_audit_exceptions.json"
DEFAULT_LEDGER = REPO_ROOT / "docs" / "audit" / "requirement-ledger.json"
DEFAULT_SUMMARY = REPO_ROOT / "docs" / "audit" / "governance-summary.md"
DEFAULT_DESIGN_EXCEPTIONS = REPO_ROOT / "scripts" / "design_audit_exceptions.json"
DEFAULT_DESIGN_LEDGER = REPO_ROOT / "docs" / "audit" / "design-requirement-ledger.json"
DEFAULT_DESIGN_SUMMARY = REPO_ROOT / "docs" / "audit" / "design-governance-summary.md"

FILE_00 = "00-governance.md"
FILE_15 = "15-acceptance-roadmap-migration.md"
FILE_22_DESIGN = "22-roadmap.md"
DESIGN_README = "README.md"

FIVE_FIELD_HEADER = (
    "canonical id",
    "normative statement",
    "verification method",
    "release applicability",
    "provenance",
)
MATRIX_HEADER = (
    "canonical id",
    "owning file/section",
    "release applicability",
    "verification method(s)",
    "provenance",
    "acceptance/verification artifact",
)

ID_FULL_RE = re.compile(r"^AVUI-([A-Z][A-Z0-9]{1,4})-(\d{3})$")
ID_ANY_RE = re.compile(r"\bAVUI-[A-Z][A-Z0-9]{1,4}-\d{3}\b")
# RFC 2119/8174 keywords; only the exact uppercase form is normative (§1.1.1).
KEYWORD_RE = re.compile(
    r"\b(MUST NOT|SHALL NOT|SHOULD NOT|RECOMMENDED|REQUIRED"
    r"|MUST|SHALL|SHOULD|MAY|OPTIONAL)\b"
)
TABLE_CAPTION_RE = re.compile(r"\*\*(Table|Schema|FSM) ([0-9]+\.[0-9]+)\b")
TABLE_REF_RE = re.compile(r"\b(Table|Schema) ([0-9]+)\.([0-9]+)\b")
INLINE_CODE_RE = re.compile(r"`[^`]*`")
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CONTROL_LINE_RE = re.compile(
    r"\*\*Document control:\*\* version `([^`]+)`; status: ([A-Za-z-]+);"
    r" master file `([^`]+)`"
)
MATRIX_SOURCE_RE = re.compile(r"\[file (\d{2}), §([0-9.]+)\]")
ALLOWED_STATUSES = ("draft", "in-review", "approved")

# Check registry: (code, severity, title, normative citation).
CHECKS: tuple[tuple[str, str, str, str], ...] = (
    ("AUD-SET-001", "error", "Master-set composition",
     "docs/specs/00-governance.md §1.1.4; AVUI-DOC-008"),
    ("AUD-SET-002", "error", "Chapter numbering and titles",
     "docs/specs/00-governance.md §1.1.4"),
    ("AUD-DOC-001", "error", "Document-control line fields",
     "docs/specs/00-governance.md §1.3.2; AVUI-DOC-007"),
    ("AUD-DOC-002", "error", "Shared specification version",
     "docs/specs/00-governance.md §1.3.2; AVUI-DOC-007"),
    ("AUD-DOC-003", "error", "Version-history block",
     "docs/specs/00-governance.md §1.3.2; AVUI-DOC-007"),
    ("AUD-DOC-004", "error", "Affected-IDs field validity",
     "docs/specs/00-governance.md §1.3.2"),
    ("AUD-DOC-005", "error", "Heading depth and chapter title",
     "docs/specs/00-governance.md §1.1.4"),
    ("AUD-ID-001", "error", "Requirement-ID grammar",
     "docs/specs/00-governance.md §1.1.3; AVUI-DOC-002"),
    ("AUD-ID-002", "error", "Registered area code",
     "docs/specs/00-governance.md §1.1.3 (area registry)"),
    ("AUD-ID-003", "error", "Duplicate definition",
     "docs/specs/00-governance.md §1.1.3; AVUI-DOC-002"),
    ("AUD-ID-004", "error", "Allocated sequence gap",
     "docs/specs/00-governance.md §1.1.3"),
    ("AUD-ID-005", "error", "Tombstone marker validity",
     "docs/specs/00-governance.md §1.1.3 (immutability rules)"),
    ("AUD-FLD-001", "error", "Row field count",
     "docs/specs/00-governance.md §1.1.4; AVUI-DOC-003"),
    ("AUD-FLD-002", "error", "Release applicability domain",
     "docs/specs/00-governance.md §1.1.4; AVUI-DOC-004"),
    ("AUD-FLD-003", "error", "Verification-phrase registry",
     "docs/specs/00-governance.md §1.3.1; AVUI-DOC-011"),
    ("AUD-FLD-004", "error", "Provenance traceability",
     "docs/specs/00-governance.md §1.3.1; AVUI-DOC-005"),
    ("AUD-FLD-005", "error", "Provenance token range",
     "docs/specs/00-governance.md §1.1.2, §1.3.1"),
    ("AUD-FLD-006", "error", "Empty required field",
     "docs/specs/00-governance.md §1.1.4; AVUI-DOC-003"),
    ("AUD-STR-001", "error", "Stray requirement-format row",
     "docs/specs/00-governance.md §1.1.4; AVUI-DOC-003"),
    ("AUD-KEY-001", "error", "Unbound normative keyword",
     "docs/specs/00-governance.md §1.1.1; AVUI-DOC-001"),
    ("AUD-REF-001", "error", "Unresolvable table/schema reference",
     "docs/specs/00-governance.md §1.1.4 (numbering, citations)"),
    ("AUD-MTX-001", "error", "Matrix coverage",
     "docs/specs/15-acceptance-roadmap-migration.md §16.1.1; AVUI-TEST-020"),
    ("AUD-MTX-002", "error", "Matrix field parity with owning row",
     "docs/specs/15-acceptance-roadmap-migration.md §16.1.1; AVUI-TEST-021"),
    ("AUD-MTX-003", "error", "Matrix owning file/section anchor",
     "docs/specs/15-acceptance-roadmap-migration.md §16.1.1; AVUI-TEST-020"),
    ("AUD-MTX-004", "error", "Matrix artifact column",
     "docs/specs/15-acceptance-roadmap-migration.md §16.1.1; AVUI-TEST-023"),
    ("AUD-EXC-001", "error", "Stale accepted exception",
     "scripts/governance_audit_exceptions.json (explicit-data contract)"),
)

# DESIGN-mode constants. Corpus composition per the DESIGN README: 16 numbered
# parts (00, 01, 02, 10-22); parts 03-09 are reserved-absent.
DESIGN_PART_NUMBERS = (0, 1, 2) + tuple(range(10, 23))
DESIGN_RESERVED_PARTS = tuple(
    f"{n:02d}" for n in range(23) if n not in DESIGN_PART_NUMBERS
)

# DESIGN-mode check registry (AVUI-D-21.10; AVUI-TEST-055; AGT-032). The
# D-T055 severity "routed" never fails the run: findings return to authors.
DESIGN_CHECKS: tuple[tuple[str, str, str, str], ...] = (
    ("D-SET-001", "error", "DESIGN-set composition",
     "DESIGN/README.md corpus map; docs/specs/00-governance.md §1.1.4; "
     "AVUI-DOC-008"),
    ("D-ID-001", "error", "Proposed-ID grammar",
     "docs/specs/00-governance.md §1.1.3; AVUI-DOC-002"),
    ("D-ID-002", "error", "Registered area code",
     "docs/specs/00-governance.md §1.1.3 (area registry)"),
    ("D-ID-003", "error", "Duplicate proposed ID",
     "docs/specs/00-governance.md §1.1.3; AVUI-DOC-002"),
    ("D-ID-004", "error", "Proposed sequence gap",
     "docs/specs/00-governance.md §1.1.3"),
    ("D-FLD-001", "error", "Row field shape",
     "docs/specs/00-governance.md §1.1.4; AVUI-DOC-003"),
    ("D-FLD-002", "error", "Release applicability domain",
     "docs/specs/00-governance.md §1.1.4; AVUI-DOC-004"),
    ("D-FLD-003", "error", "Verification-phrase registry",
     "docs/specs/00-governance.md §1.3.1; AVUI-DOC-011; AVUI-TEST-055(a)"),
    ("D-FLD-004", "error", "Provenance traceability",
     "docs/specs/00-governance.md §1.3.1; AVUI-DOC-005"),
    ("D-KEY-001", "error", "Unbound normative keyword",
     "docs/specs/00-governance.md §1.1.1; AVUI-DOC-001"),
    ("D-LED-001", "error", "Global requirement-ID ledger parity",
     "DESIGN/22-roadmap.md §Global requirement-ID ledger; AGT-032"),
    ("D-T055", "routed", "TEST-055 acceptance-routing audit",
     "DESIGN/18-testing-devtools.md AVUI-TEST-055; ADR-0012"),
    ("D-EXC-001", "error", "Stale accepted exception",
     "scripts/design_audit_exceptions.json (explicit-data contract)"),
)

# DESIGN-mode regexes.
DESIGN_ROW_ID_RE = re.compile(r"(?:AVUI-)?([A-Z][A-Z0-9]{1,4})-(\d{3})")
DESIGN_ID_XREF_RE = re.compile(r"\b(?:AVUI-)?[A-Z][A-Z0-9]{1,4}-\d{3}\b")
DESIGN_SHORT_ID_RE = re.compile(r"\b([A-Z][A-Z0-9]{1,4})-(\d{3})\b")
DESIGN_LEDGER_TOKEN_RE = re.compile(
    r"(?:AVUI-)?([A-Z][A-Z0-9]{1,4})-(\d{3})(?:[…/](\d{3}))?"
)
DESIGN_COMMAND_START_RE = re.compile(
    r"^\s*(?:\$ )?(?:python|pytest|scripts/|avui-|make|cmake|cargo|pip"
    r"|git|\./)\S*"
)
DESIGN_CI_RE = re.compile(r"\bCI\b", re.I)
DESIGN_CI_STANCE_RE = re.compile(
    r"no CI|no-CI|ADR-0012|CI-equivalent|local equivalent of CI"
    r"|CI exists|CI jobs|without CI",
    re.I,
)
DESIGN_AC_TOKEN_RE = re.compile(
    r"\bAC-?\d{1,2}\b|\bAC\d{2}-WD-\d\b|\bpacks?\s+ac\d|\bacceptance pack\b",
    re.I,
)
# Approved external-evidence forms for DESIGN provenance candidates, in
# addition to the registered retained/N/D/[RAT §n] forms.
DESIGN_PROVENANCE_RES = (
    re.compile(r"\[?RAT\s*§\d+"),
    re.compile(r"\[?SRC-[AB]\s*§"),
    re.compile(r"\b[rpt]/\d{1,2}\b"),
    re.compile(r"\b(?:rich|ptk|textual)/\d{1,2}\b"),
    re.compile(r"\bADR-\d{4}\b"),
    re.compile(r"\bspec\s?\d{2}\b"),
    re.compile(r"`[^`]*[./][^`]*`"),
    re.compile(r"\binvariants?\s+\d+\b"),
    re.compile(r"\bAC-?\d{1,2}\b"),
    re.compile(r"\bAC\d{2}-WD-\d\b"),
)


@dataclass
class Finding:
    code: str
    file: str
    line: int
    message: str
    ident: str | None = None
    quote: str | None = None
    area: str | None = None
    seqs: tuple[int, ...] = ()
    accepted_by: int | None = None

    def key(self) -> tuple[str, str, int, str, str]:
        return (self.code, self.file, self.line, self.ident or "", self.quote or "")


@dataclass
class VerificationPhrase:
    phrase: str
    base: str
    method: str
    file: str
    line: int


@dataclass
class Governance:
    version: str
    areas: dict[str, int]  # area code -> registry line
    phrases: dict[str, VerificationPhrase]  # base phrase -> record
    applicability: list[str]
    bounds: dict[str, int]  # retained, n_feature, decision, correction maxima
    source_lines: dict[str, int]


@dataclass
class RequirementRow:
    ident: str
    area: str
    seq: int
    file: str
    line: int
    statement: str
    verification_raw: str
    applicability: str
    provenance_raw: str
    section: str
    section_chain: list[str]
    tombstone: dict[str, str] | None = None

    @property
    def phrases(self) -> list[str]:
        return split_top_level(self.verification_raw)


@dataclass
class MatrixRow:
    ident: str
    file: str
    line: int
    owning_ref: str
    applicability: str
    verification_raw: str
    provenance_raw: str
    artifact: str


@dataclass
class HistoryRow:
    file: str
    line: int
    version: str
    date: str
    change_summary: str
    affected_raw: str
    reviewer: str


@dataclass
class DocFile:
    name: str
    number: int
    chapter: int
    chapter_title: str
    sha256: str
    control_version: str | None = None
    control_status: str | None = None
    control_master: str | None = None
    bullet_last_change: str | None = None
    bullet_summary: str | None = None
    bullet_affected: str | None = None
    bullet_reviewer: str | None = None
    history_heading_line: int | None = None
    history_rows: list[HistoryRow] = field(default_factory=list)


@dataclass
class Corpus:
    files: list[DocFile]
    governance: Governance
    requirements: list[RequirementRow]
    matrix_rows: list[MatrixRow]


@dataclass
class ExceptionRule:
    index: int
    check: str
    file: str | None
    ident: str | None
    quote: str | None
    area: str | None
    seq_from: int | None
    seq_to: int | None
    justification: str
    disposition: str
    owner: str

    def matches(self, finding: Finding) -> bool:
        if finding.code != self.check:
            return False
        if self.file is not None and self.file not in ("*", finding.file):
            return False
        if self.ident is not None and self.ident != finding.ident:
            return False
        if self.quote is not None:
            if not finding.quote or not normalize_ws(finding.quote).startswith(self.quote):
                return False
        if self.area is not None:
            if finding.area != self.area or not finding.seqs:
                return False
            lo, hi = self.seq_from or 0, self.seq_to or 0
            if not all(lo <= s <= hi for s in finding.seqs):
                return False
        return True


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------


def split_cells(line: str) -> list[str]:
    """Split a Markdown table row into cells, honoring ``\\|`` escapes."""
    body = line.strip()[1:-1]
    cells: list[str] = []
    current: list[str] = []
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body) and body[i + 1] == "|":
            current.append("|")
            i += 2
            continue
        if ch == "|":
            cells.append("".join(current).strip())
            current = []
            i += 1
            continue
        current.append(ch)
        i += 1
    cells.append("".join(current).strip())
    return cells


def split_code_aware(line: str) -> list[str]:
    """Split a table row, treating ``|`` inside backticks as literal.

    DESIGN-mode tables embed raw pipes in inline code (for example
    ``CompiledTheme | None)``); the default ``\\|``-honoring splitter
    stays untouched for the docs/specs corpus.
    """
    body = line.strip()[1:-1]
    cells: list[str] = []
    current: list[str] = []
    i = 0
    in_code = False
    while i < len(body):
        ch = body[i]
        if ch == "`":
            in_code = not in_code
            current.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < len(body) and body[i + 1] == "|":
            current.append("|")
            i += 2
            continue
        if ch == "|" and not in_code:
            cells.append("".join(current).strip())
            current = []
            i += 1
            continue
        current.append(ch)
        i += 1
    cells.append("".join(current).strip())
    return cells


def normalize_ws(text: str) -> str:
    return " ".join(text.split())


def strip_parens(text: str) -> str:
    """Remove balanced parenthetical groups (used to strip phrase qualifiers)."""
    out: list[str] = []
    depth = 0
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            if depth > 0:
                depth -= 1
            continue
        if depth == 0:
            out.append(ch)
    return normalize_ws("".join(out))


def split_top_level(text: str) -> list[str]:
    """Split on semicolons that are outside parentheses (file 00 §1.3.1 note)."""
    parts: list[str] = []
    current: list[str] = []
    depth = 0
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        if ch == ";" and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    parts.append("".join(current))
    return [normalize_ws(p) for p in parts if normalize_ws(p)]


def expand_affected_ids(field_text: str) -> list[str]:
    """Expand an affected-IDs field, including ``…`` ranges."""
    ids: list[str] = []
    for token in re.findall(r"AVUI-[A-Z][A-Z0-9]{1,4}-\d{3}(?:…\d{3})?", field_text):
        if "…" in token:
            head, _, tail = token.partition("…")
            prefix, _, first = head.rpartition("-")
            ids.extend(
                f"{prefix}-{n:03d}" for n in range(int(first), int(tail) + 1)
            )
        else:
            ids.append(token)
    return ids


def mask_fenced_blocks(lines: list[str]) -> list[str]:
    """Blank out fenced code-block bodies so scanners see prose only."""
    masked: list[str] = []
    inside = False
    for line in lines:
        if line.lstrip().startswith("```"):
            inside = not inside
            masked.append("")
            continue
        masked.append("" if inside else line)
    return masked


# ---------------------------------------------------------------------------
# Corpus parsing
# ---------------------------------------------------------------------------


def parse_master_set(specs_dir: Path, findings: list[Finding]) -> list[DocFile]:
    expected = {f"{n:02d}-*.md" for n in range(17)}
    found = sorted(p for p in specs_dir.glob("*.md"))
    for pattern in expected:
        if not list(specs_dir.glob(pattern)):
            findings.append(Finding("AUD-SET-001", FILE_00, 0,
                                    f"missing master-set file matching {pattern}"))
    docs: list[DocFile] = []
    for path in found:
        if not re.fullmatch(r"\d{2}-[a-z0-9-]+\.md", path.name):
            findings.append(Finding("AUD-SET-001", path.name, 0,
                                    "file name does not match the NN-name.md convention"))
            continue
        number = int(path.name[:2])
        raw_lines = path.read_text(encoding="utf-8").splitlines()
        masked = mask_fenced_blocks(raw_lines)
        doc = DocFile(
            name=path.name,
            number=number,
            chapter=number + 1,
            chapter_title="",
            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        h2 = [ln for ln in masked if re.match(r"^## ", ln)]
        if len(h2) == 1:
            doc.chapter_title = h2[0][3:].strip()
            if not re.match(rf"^{doc.chapter}\.\s", doc.chapter_title):
                findings.append(Finding(
                    "AUD-SET-002", path.name,
                    masked.index(h2[0]) + 1,
                    f"chapter title does not begin with '{doc.chapter}. '",
                ))
        else:
            findings.append(Finding(
                "AUD-SET-002", path.name, 0,
                f"expected exactly one H2 chapter title, found {len(h2)}",
            ))
        deep = [(i + 1, ln) for i, ln in enumerate(masked) if re.match(r"^#{5,} ", ln)]
        for lineno, ln in deep:
            findings.append(Finding("AUD-DOC-005", path.name, lineno,
                                    f"heading deeper than H4: {ln[:60]}"))
        docs.append(doc)
    return docs


def parse_control_blocks(docs: list[DocFile], masked: dict[str, list[str]],
                         findings: list[Finding]) -> None:
    for doc in docs:
        lines = masked[doc.name]
        for lineno, line in enumerate(lines, 1):
            m = CONTROL_LINE_RE.search(line)
            if m:
                doc.control_version, doc.control_status, doc.control_master = m.groups()
                break
        if doc.control_version is None:
            findings.append(Finding("AUD-DOC-001", doc.name, 0,
                                    "no '**Document control:**' line found"))
        else:
            if doc.control_master != doc.name:
                findings.append(Finding(
                    "AUD-DOC-001", doc.name, 0,
                    f"control block names master file '{doc.control_master}'",
                ))
            if doc.control_status not in ALLOWED_STATUSES:
                findings.append(Finding(
                    "AUD-DOC-001", doc.name, 0,
                    f"control status '{doc.control_status}' is not one of "
                    f"{', '.join(ALLOWED_STATUSES)}",
                ))
        for lineno, line in enumerate(lines, 1):
            if line.startswith("- **Last change:**"):
                m = re.match(r"- \*\*Last change:\*\* (\S+)", line)
                if m:
                    doc.bullet_last_change = m.group(1)
                    if not DATE_RE.match(doc.bullet_last_change):
                        findings.append(Finding(
                            "AUD-DOC-001", doc.name, lineno,
                            f"last-change date '{doc.bullet_last_change}' "
                            "is not YYYY-MM-DD",
                        ))
            elif line.startswith("- **Change summary:**"):
                doc.bullet_summary = normalize_ws(line.split(":", 1)[-1])
            elif line.startswith("- **Affected canonical requirement IDs:**"):
                doc.bullet_affected = normalize_ws(line.split(":", 1)[-1])
            elif line.startswith("- **Reviewer / approver:**"):
                doc.bullet_reviewer = normalize_ws(line.split(":", 1)[-1])
            elif line.startswith("## ") and doc.bullet_summary is not None:
                break
        for lineno, line in enumerate(lines, 1):
            if "Version History" in line and re.match(r"^#{2,4} ", line):
                doc.history_heading_line = lineno
                break
        if doc.history_heading_line is None:
            findings.append(Finding("AUD-DOC-003", doc.name, 0,
                                    "no version-history block found"))
            continue
        parse_history_table(doc, lines, findings)


def parse_history_table(doc: DocFile, lines: list[str],
                        findings: list[Finding]) -> None:
    # Map history columns onto the §1.3.2 field names; version is implicit.
    wanted = ("version", "date", "change summary",
              "affected canonical requirement ids", "reviewer / approver")
    header_cells: list[str] | None = None
    for lineno in range(doc.history_heading_line or 1, len(lines) + 1):
        line = lines[lineno - 1]
        if line.startswith("|"):
            cells = [normalize_ws(c.lower()) for c in split_cells(line)]
            if header_cells is None:
                header_cells = cells
                missing = [w for w in wanted if w not in cells]
                if missing:
                    findings.append(Finding(
                        "AUD-DOC-003", doc.name, lineno,
                        "version-history table is missing column(s): "
                        + ", ".join(missing),
                    ))
                    return
                continue
            if all(set(c) <= {"-", " "} for c in cells):
                continue
            row: dict[str, str] = {
                name: cells[header_cells.index(name)]
                if name in header_cells else ""
                for name in wanted
            }
            if "status" in header_cells:
                row["status"] = cells[header_cells.index("status")]
            if not SEMVER_RE.match(row["version"]):
                findings.append(Finding(
                    "AUD-DOC-003", doc.name, lineno,
                    f"history version '{row['version']}' is not SemVer",
                ))
            if not DATE_RE.match(row["date"]):
                findings.append(Finding(
                    "AUD-DOC-003", doc.name, lineno,
                    f"history date '{row['date']}' is not YYYY-MM-DD",
                ))
            if not row["change summary"]:
                findings.append(Finding("AUD-DOC-003", doc.name, lineno,
                                        "history row has an empty change summary"))
            if not row["reviewer / approver"]:
                findings.append(Finding("AUD-DOC-003", doc.name, lineno,
                                        "history row has no reviewer/approver"))
            status_col = next((c for c in header_cells if c == "status"), None)
            if status_col is not None and row.get("status", "") not in ALLOWED_STATUSES:
                findings.append(Finding(
                    "AUD-DOC-003", doc.name, lineno,
                    f"history status '{row.get('status')}' is not one of "
                    f"{', '.join(ALLOWED_STATUSES)}",
                ))
            doc.history_rows.append(HistoryRow(
                file=doc.name,
                line=lineno,
                version=row["version"],
                date=row["date"],
                change_summary=row["change summary"],
                affected_raw=row["affected canonical requirement ids"],
                reviewer=row["reviewer / approver"],
            ))
        elif header_cells is not None:
            break
    if not doc.history_rows:
        findings.append(Finding("AUD-DOC-003", doc.name, 0,
                                "version-history table has no rows"))


def has_doc_field(doc: DocFile, which: str) -> bool:
    if which == "last_change":
        if doc.bullet_last_change is not None:
            return True
        return bool(doc.history_rows) and all(r.date for r in doc.history_rows)
    if which == "change_summary":
        return doc.bullet_summary is not None or any(
            r.change_summary for r in doc.history_rows)
    if which == "affected":
        return doc.bullet_affected is not None or any(
            r.affected_raw for r in doc.history_rows)
    if which == "reviewer":
        return doc.bullet_reviewer is not None or any(
            r.reviewer for r in doc.history_rows)
    raise ValueError(f"unknown document-control field {which!r}")


def check_doc_fields(docs: list[DocFile], findings: list[Finding]) -> None:
    for doc in docs:
        for which, label in (
            ("last_change", "last-change date"),
            ("change_summary", "change summary"),
            ("affected", "affected canonical requirement IDs"),
            ("reviewer", "reviewer/approver identity"),
        ):
            if not has_doc_field(doc, which):
                findings.append(Finding(
                    "AUD-DOC-001", doc.name, 0,
                    f"document-control field missing: {label} "
                    "(neither control bullet nor history row)",
                ))


def parse_governance(doc: DocFile, masked: list[str],
                     findings: list[Finding]) -> Governance:
    areas: dict[str, int] = {}
    phrases: dict[str, VerificationPhrase] = {}
    applicability: list[str] = []
    bounds: dict[str, int] = {}
    source_lines: dict[str, int] = {}

    header_kind: str | None = None
    for lineno, line in enumerate(masked, 1):
        if line.startswith("|"):
            cells_raw = [normalize_ws(c) for c in split_cells(line)]
            cells = [c.lower() for c in cells_raw]
            if cells[:3] == ["area", "scope", "area"]:
                header_kind = "areas"
                continue
            if cells[:2] == ["method-specific phrase", "base method"]:
                header_kind = "phrases"
                continue
            if cells[:1] == ["canonical id"] and "normative statement" in cells:
                header_kind = "requirements"
                continue
            if header_kind == "areas":
                for cell in cells_raw:
                    if re.fullmatch(r"`?([A-Z][A-Z0-9]{1,4})`?", cell):
                        areas.setdefault(cell.strip("`"), lineno)
                continue
            if header_kind == "phrases" and len(cells_raw) >= 2 and cells_raw[0]:
                if all(set(c) <= {"-", " "} for c in cells_raw):
                    continue
                base = strip_parens(cells_raw[0])
                phrases[base] = VerificationPhrase(
                    phrase=cells_raw[0], base=base, method=cells_raw[1],
                    file=doc.name, line=lineno,
                )
                continue
            if header_kind == "requirements":
                if cells_raw and ID_FULL_RE.match(cells_raw[0]):
                    ident = cells_raw[0]
                    if ident == "AVUI-DOC-004":
                        for token in re.findall(r"`([^`]+)`", cells_raw[1]):
                            if re.fullmatch(r"[a-z][a-z0-9.-]*", token):
                                applicability.append(token)
                        source_lines["applicability"] = lineno
        else:
            header_kind = None

    text = "\n".join(masked)
    for key, pattern, label in (
        ("retained", r"retained items?\s*\(?1\s*[–-]\s*(\d+)\)?", "retained items"),
        ("n_feature", r"N-01\s*\.\.\s*N-(\d+)", "N-features"),
        ("decision", r"D-01\s*\.\.\s*D-(\d+)", "decisions"),
        ("correction", r"C-01\s*\.\.\s*C-(\d+)", "corrections"),
    ):
        m = re.search(pattern, text)
        if m:
            bounds[key] = int(m.group(1))
            source_lines[label] = text[:m.start()].count("\n") + 1
        else:
            findings.append(Finding(
                "AUD-SET-001", doc.name, 0,
                f"file 00 does not state the approved {label} bound "
                f"(pattern {pattern!r} not found)",
            ))

    if not areas:
        findings.append(Finding("AUD-SET-001", doc.name, 0,
                                "area registry table not found in file 00"))
    if not phrases:
        findings.append(Finding("AUD-SET-001", doc.name, 0,
                                "verification-phrase registry not found in file 00"))
    if len(applicability) != 4:
        findings.append(Finding(
            "AUD-SET-001", doc.name, source_lines.get("applicability", 0),
            "AVUI-DOC-004 does not enumerate exactly four applicability values: "
            + repr(applicability),
        ))

    version = ""
    if doc.control_version:
        version = doc.control_version
    return Governance(
        version=version, areas=areas, phrases=phrases, applicability=applicability,
        bounds=bounds, source_lines=source_lines,
    )


def section_numbers(chain: list[str]) -> list[str]:
    out: list[str] = []
    for text in chain:
        m = re.match(r"^(\d+(?:\.\d+)*)\.?\s", text)
        if m:
            out.append(m.group(1))
    return out


def parse_requirement_rows(docs: list[DocFile], masked: dict[str, list[str]],
                           findings: list[Finding]) -> tuple[
        list[RequirementRow], list[MatrixRow]]:
    requirements: list[RequirementRow] = []
    matrix_rows: list[MatrixRow] = []
    for doc in docs:
        lines = masked[doc.name]
        header_kind: str | None = None
        chain: list[str] = []
        for lineno, line in enumerate(lines, 1):
            heading = re.match(r"^(#{2,4}) (.*)$", line)
            if heading:
                depth = len(heading.group(1))
                chain = chain[:depth - 2] + [heading.group(2)]
                header_kind = None
                continue
            if not line.startswith("|"):
                header_kind = None
                continue
            cells = [normalize_ws(c) for c in split_cells(line)]
            lowered = [c.lower() for c in cells]
            if lowered[:1] == ["canonical id"]:
                if FIVE_FIELD_HEADER == tuple(lowered[:5]):
                    header_kind = "requirements"
                elif MATRIX_HEADER == tuple(lowered[:6]):
                    header_kind = "matrix"
                else:
                    header_kind = None
                continue
            if header_kind is None or not cells or not ID_FULL_RE.match(cells[0]):
                if cells and ID_FULL_RE.match(cells[0]):
                    findings.append(Finding(
                        "AUD-STR-001", doc.name, lineno,
                        f"requirement-format row for {cells[0]} outside a "
                        "recognized five-field or matrix table",
                    ))
                elif (cells and cells[0].startswith("AVUI-")
                      and header_kind is not None):
                    findings.append(Finding(
                        "AUD-ID-001", doc.name, lineno,
                        f"requirement-table first cell {cells[0]!r} does not "
                        "match the AVUI-<AREA>-<NNN> grammar of file 00 §1.1.3",
                        ident=cells[0],
                    ))
                continue
            ident = cells[0]
            m = ID_FULL_RE.match(ident)
            assert m is not None
            area, seq = m.group(1), int(m.group(2))
            if header_kind == "requirements":
                if len(cells) != 5:
                    findings.append(Finding(
                        "AUD-FLD-001", doc.name, lineno,
                        f"{ident}: expected 5 fields, found {len(cells)}",
                        ident=ident,
                    ))
                    continue
                statement = cells[1]
                tombstone: dict[str, str] | None = None
                if "DEPRECATED" in statement:
                    tombstone = parse_tombstone(doc.name, lineno, ident, statement,
                                                findings)
                requirements.append(RequirementRow(
                    ident=ident, area=area, seq=seq, file=doc.name, line=lineno,
                    statement=statement, verification_raw=cells[2],
                    applicability=cells[3], provenance_raw=cells[4],
                    section=section_numbers(chain)[-1] if section_numbers(chain) else "",
                    section_chain=section_numbers(chain),
                    tombstone=tombstone,
                ))
            else:
                if len(cells) != 6:
                    findings.append(Finding(
                        "AUD-FLD-001", doc.name, lineno,
                        f"{ident}: matrix row expected 6 fields, found {len(cells)}",
                        ident=ident,
                    ))
                    continue
                matrix_rows.append(MatrixRow(
                    ident=ident, file=doc.name, line=lineno,
                    owning_ref=cells[1], applicability=cells[2],
                    verification_raw=cells[3], provenance_raw=cells[4],
                    artifact=cells[5],
                ))
    return requirements, matrix_rows


def parse_tombstone(file: str, line: int, ident: str, statement: str,
                    findings: list[Finding]) -> dict[str, str] | None:
    m = re.search(r"DEPRECATED — (superseded by (AVUI-[A-Z][A-Z0-9]{1,4}-\d{3})"
                  r"|withdrawn by ([A-Z0-9.-]+))", statement)
    if not m:
        findings.append(Finding(
            "AUD-ID-005", file, line,
            f"{ident}: tombstone marker must read 'DEPRECATED — superseded by "
            "<ID>' or 'DEPRECATED — withdrawn by <ADR>'",
            ident=ident,
        ))
        return None
    if m.group(2):
        return {"kind": "superseded_by", "target": m.group(2)}
    return {"kind": "withdrawn_by", "target": m.group(3)}


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------


def check_ids(requirements: list[RequirementRow],
              governance: Governance,
              exceptions: list[ExceptionRule],
              findings: list[Finding]) -> None:
    seen: dict[str, RequirementRow] = {}
    for row in requirements:
        if not ID_FULL_RE.match(row.ident):
            findings.append(Finding("AUD-ID-001", row.file, row.line,
                                    f"malformed requirement ID {row.ident!r}",
                                    ident=row.ident))
        if row.area not in governance.areas:
            findings.append(Finding(
                "AUD-ID-002", row.file, row.line,
                f"{row.ident}: area code '{row.area}' is not in the file 00 "
                "§1.1.3 registry",
                ident=row.ident,
            ))
        if row.ident in seen:
            findings.append(Finding(
                "AUD-ID-003", row.file, row.line,
                f"{row.ident}: duplicate definition (first at "
                f"{seen[row.ident].file}:{seen[row.ident].line})",
                ident=row.ident,
            ))
        else:
            seen[row.ident] = row
    by_area: dict[str, list[int]] = {}
    for row in requirements:
        by_area.setdefault(row.area, []).append(row.seq)
    for area in sorted(by_area):
        seqs = sorted(set(by_area[area]))
        missing = [
            n for n in range(1, max(seqs) + 1) if n not in set(seqs)
        ]
        for run in contiguous_runs(missing):
            findings.append(Finding(
                "AUD-ID-004", FILE_00, 0,
                f"area {area}: allocated sequence gap "
                f"{run[0]:03d}..{run[-1]:03d} (no definition row; tombstones "
                "must keep the row present)",
                area=area, seqs=tuple(run),
            ))
    for row in requirements:
        if row.tombstone and row.tombstone["kind"] == "superseded_by":
            target = row.tombstone["target"]
            if target not in seen:
                findings.append(Finding(
                    "AUD-ID-005", row.file, row.line,
                    f"{row.ident}: tombstone successor {target} is not defined",
                    ident=row.ident,
                ))


def contiguous_runs(values: list[int]) -> list[list[int]]:
    runs: list[list[int]] = []
    for value in values:
        if runs and value == runs[-1][-1] + 1:
            runs[-1].append(value)
        else:
            runs.append([value])
    return runs


def check_fields(requirements: list[RequirementRow],
                 governance: Governance,
                 findings: list[Finding]) -> None:
    applicability_set = set(governance.applicability)
    phrase_bases = set(governance.phrases)
    for row in requirements:
        if not row.statement:
            findings.append(Finding("AUD-FLD-006", row.file, row.line,
                                    f"{row.ident}: empty normative statement",
                                    ident=row.ident))
        if not row.verification_raw:
            findings.append(Finding("AUD-FLD-006", row.file, row.line,
                                    f"{row.ident}: empty verification-method field",
                                    ident=row.ident))
        if not row.provenance_raw:
            findings.append(Finding("AUD-FLD-006", row.file, row.line,
                                    f"{row.ident}: empty provenance field",
                                    ident=row.ident))
        if row.applicability not in applicability_set:
            findings.append(Finding(
                "AUD-FLD-002", row.file, row.line,
                f"{row.ident}: release applicability '{row.applicability}' is not "
                f"one of {', '.join(governance.applicability)}",
                ident=row.ident,
            ))
        for phrase in row.phrases:
            base = strip_parens(phrase)
            if base not in phrase_bases:
                findings.append(Finding(
                    "AUD-FLD-003", row.file, row.line,
                    f"{row.ident}: verification phrase '{phrase}' (base '{base}') "
                    "is not registered in file 00 §1.3.1",
                    ident=row.ident, quote=phrase,
                ))
        check_provenance(row, governance, findings)


def check_provenance(row: RequirementRow, governance: Governance,
                     findings: list[Finding]) -> None:
    text = row.provenance_raw
    approved: list[str] = []
    out_of_range: list[str] = []
    retained_max = governance.bounds.get("retained", 153)
    n_max = governance.bounds.get("n_feature", 62)
    d_max = governance.bounds.get("decision", 34)
    c_max = governance.bounds.get("correction", 12)

    for m in re.finditer(r"retained items?\s+([\d,\s–-]+)", text):
        for token in re.findall(r"\d+", m.group(1)):
            value = int(token)
            label = f"retained item {value}"
            if 1 <= value <= retained_max:
                approved.append(label)
            else:
                out_of_range.append(label)
    for m in re.finditer(r"\bN-(\d{2,})\b", text):
        value = int(m.group(1))
        label = f"N-{value:02d}"
        if 1 <= value <= n_max:
            approved.append(label)
        else:
            out_of_range.append(label)
    for m in re.finditer(r"\bD-(\d{2,})\b", text):
        value = int(m.group(1))
        label = f"D-{value:02d}"
        if 1 <= value <= d_max:
            approved.append(label)
        else:
            out_of_range.append(label)
    if re.search(r"\[?RAT\s*§\d+", text):
        approved.append("RAT")
    for m in re.finditer(r"\bC-(\d{2,})\b", text):
        value = int(m.group(1))
        label = f"C-{value:02d}"
        if not 1 <= value <= c_max:
            out_of_range.append(label)
    if not approved:
        findings.append(Finding(
            "AUD-FLD-004", row.file, row.line,
            f"{row.ident}: provenance names no approved source (retained item "
            "1-153, N-feature, D-decision, or [RAT §n])",
            ident=row.ident,
        ))
    for label in out_of_range:
        findings.append(Finding("AUD-FLD-005", row.file, row.line,
                                f"{row.ident}: provenance token out of range: {label}",
                                ident=row.ident, quote=label))


def check_matrix(requirements: list[RequirementRow],
                 matrix_rows: list[MatrixRow],
                 findings: list[Finding]) -> None:
    by_id = {row.ident: row for row in requirements}
    matrix_by_id: dict[str, list[MatrixRow]] = {}
    for row in matrix_rows:
        matrix_by_id.setdefault(row.ident, []).append(row)
    missing = sorted(set(by_id) - set(matrix_by_id))
    unknown = sorted(set(matrix_by_id) - set(by_id))
    for ident in missing:
        absent = by_id[ident]
        findings.append(Finding("AUD-MTX-001", absent.file, absent.line,
                                f"{ident}: defined row absent from the file 15 "
                                "consolidated matrix", ident=ident))
    for ident in unknown:
        row = matrix_by_id[ident][0]
        findings.append(Finding("AUD-MTX-001", row.file, row.line,
                                f"{ident}: matrix row with no defining "
                                "requirement row", ident=ident))
    for ident, rows in sorted(matrix_by_id.items()):
        if len(rows) > 1:
            findings.append(Finding("AUD-MTX-001", rows[1].file, rows[1].line,
                                    f"{ident}: duplicate matrix row", ident=ident))
    artifact_item_re = re.compile(
        r"^(AC-[A-Z0-9]+(?: \((?:family|audit artifact|AC-\d+)\))?"
        r"|All families \(catalog-wide\))$")

    def artifact_valid(artifact: str) -> bool:
        return all(
            artifact_item_re.match(item)
            for item in artifact.split(", ")
            if item
        )

    for row in matrix_rows:
        defined = by_id.get(row.ident)
        if defined is None:
            continue
        if row.applicability != defined.applicability:
            findings.append(Finding(
                "AUD-MTX-002", row.file, row.line,
                f"{row.ident}: matrix applicability '{row.applicability}' differs "
                f"from owning row '{defined.applicability}'",
                ident=row.ident,
            ))
        if row.verification_raw != defined.verification_raw:
            findings.append(Finding(
                "AUD-MTX-002", row.file, row.line,
                f"{row.ident}: matrix verification field differs from owning row",
                ident=row.ident, quote=row.verification_raw,
            ))
        if row.provenance_raw != defined.provenance_raw:
            findings.append(Finding(
                "AUD-MTX-002", row.file, row.line,
                f"{row.ident}: matrix provenance field differs from owning row",
                ident=row.ident, quote=row.provenance_raw,
            ))
        m = MATRIX_SOURCE_RE.search(row.owning_ref)
        if not m or int(m.group(1)) != int(defined.file[:2]):
            findings.append(Finding(
                "AUD-MTX-003", row.file, row.line,
                f"{row.ident}: matrix owning file/section '{row.owning_ref}' does "
                f"not name the defining file {defined.file}",
                ident=row.ident,
            ))
        else:
            claimed = m.group(2).rstrip(".")
            if claimed not in defined.section_chain:
                findings.append(Finding(
                    "AUD-MTX-003", row.file, row.line,
                    f"{row.ident}: matrix owning section §{claimed} is not in the "
                    f"defining row's section chain "
                    f"{' > '.join(defined.section_chain)}",
                    ident=row.ident,
                ))
        if not row.artifact or "code exists" in row.artifact.lower():
            findings.append(Finding(
                "AUD-MTX-004", row.file, row.line,
                f"{row.ident}: artifact column '{row.artifact}' is empty or the "
                "forbidden 'code exists' pseudo-artifact",
                ident=row.ident,
            ))
        elif not artifact_valid(row.artifact):
            findings.append(Finding(
                "AUD-MTX-004", row.file, row.line,
                f"{row.ident}: artifact column '{row.artifact}' is not a scenario "
                "ID, scenario family, or audit artifact",
                ident=row.ident,
            ))


def check_table_refs(docs: list[DocFile], masked: dict[str, list[str]],
                     findings: list[Finding]) -> tuple[int, int, list[Finding]]:
    captions: dict[tuple[int, str, tuple[int, int]], tuple[str, int]] = {}
    refs: list[tuple[str, int, str, int, int]] = []
    total_refs = 0
    for doc in docs:
        lines = masked[doc.name]
        for lineno, line in enumerate(lines, 1):
            for m in TABLE_CAPTION_RE.finditer(line):
                chapter_part, _, index_part = m.group(2).partition(".")
                captions[(doc.chapter, m.group(1),
                          (int(chapter_part), int(index_part)))] = (doc.name, lineno)
            probe = TABLE_CAPTION_RE.sub("", line)
            for m in TABLE_REF_RE.finditer(probe):
                refs.append((doc.name, lineno, m.group(1),
                             int(m.group(2)), int(m.group(3))))
    for file, lineno, kind, chapter, index in refs:
        total_refs += 1
        if (chapter, kind, (chapter, index)) not in captions:
            findings.append(Finding(
                "AUD-REF-001", file, lineno,
                f"'{kind} {chapter}.{index}' resolves to no '**{kind} "
                f"{chapter}.{index}*' caption in chapter {chapter} "
                f"(file {chapter - 1:02d})",
                quote=f"{kind} {chapter}.{index}",
            ))
    return len(captions), total_refs, findings


def check_affected_ids(docs: list[DocFile], defined: set[str],
                       findings: list[Finding]) -> int:
    """Validate affected-IDs fields in control bullets and history rows."""
    checked = 0
    for doc in docs:
        sources: list[tuple[int, str]] = []
        if doc.bullet_affected is not None:
            sources.append((0, doc.bullet_affected))
        sources.extend((row.line, row.affected_raw) for row in doc.history_rows)
        for lineno, field_text in sources:
            for ident in expand_affected_ids(field_text):
                checked += 1
                if ident not in defined:
                    findings.append(Finding(
                        "AUD-DOC-004", doc.name, lineno,
                        f"affected-IDs field names {ident}, which is not defined "
                        "in the master set",
                        ident=ident,
                    ))
    return checked


def check_keywords(docs: list[DocFile], masked: dict[str, list[str]],
                   findings: list[Finding]) -> dict[str, int]:
    stats = {"units": 0, "rows": 0, "cross_reference": 0}
    for doc in docs:
        lines = masked[doc.name]
        header_kind: str | None = None
        for lineno, line in enumerate(lines, 1):
            if not line.startswith("|"):
                header_kind = None
                segments = [line]
            else:
                cells = [normalize_ws(c.lower()) for c in split_cells(line)]
                if cells[:1] == ["canonical id"]:
                    header_kind = (
                        "requirements"
                        if FIVE_FIELD_HEADER == tuple(cells[:5])
                        else None
                    )
                segments = split_cells(line)
            for segment in segments:
                for unit in sentence_units(segment):
                    stats["units"] += 1
                    if not KEYWORD_RE.search(unit):
                        continue
                    if header_kind == "requirements":
                        stats["rows"] += 1
                        continue
                    if ID_ANY_RE.search(unit):
                        stats["cross_reference"] += 1
                        continue
                    findings.append(Finding(
                        "AUD-KEY-001", doc.name, lineno,
                        "uppercase RFC 2119 keyword without a binding "
                        "requirement row or canonical-ID cross-reference: "
                        f"{normalize_ws(unit)}",
                        quote=normalize_ws(unit),
                    ))
    return stats


def sentence_units(line: str) -> list[str]:
    """Split a line into clause units on sentence-ending punctuation."""
    text = INLINE_CODE_RE.sub("", line)
    text = re.sub(r"^\|", " ", text.strip())
    text = re.sub(r"\|$", " ", text)
    return [u for u in re.split(r"(?<=[.;])\s+", text) if u.strip()]


# ---------------------------------------------------------------------------
# Exceptions, ledger, summary
# ---------------------------------------------------------------------------


def load_exceptions(path: Path, findings: list[Finding],
                    missing_code: str = "AUD-SET-001",
                    missing_file: str = FILE_00) -> list[ExceptionRule]:
    if not path.exists():
        findings.append(Finding(missing_code, missing_file, 0,
                                f"exceptions data file not found: {path}"))
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    rules: list[ExceptionRule] = []
    for index, entry in enumerate(raw.get("exceptions", [])):
        match = entry.get("match", {})
        rules.append(ExceptionRule(
            index=index,
            check=entry["check"],
            file=match.get("file"),
            ident=match.get("id"),
            quote=match.get("quote"),
            area=match.get("area"),
            seq_from=match.get("seq_from"),
            seq_to=match.get("seq_to"),
            justification=entry.get("justification", ""),
            disposition=entry.get("disposition", ""),
            owner=entry.get("owner", ""),
        ))
    return rules


def apply_exceptions(findings: list[Finding],
                     rules: list[ExceptionRule],
                     exceptions_file: str,
                     stale_code: str = "AUD-EXC-001") -> tuple[int, list[Finding]]:
    """Accept findings matched by explicit exception data; flag stale rules."""
    for finding in findings:
        for rule in rules:
            if finding.accepted_by is None and rule.matches(finding):
                finding.accepted_by = rule.index
    stale = 0
    for rule in rules:
        if not any(f.accepted_by == rule.index for f in findings):
            stale += 1
            findings.append(Finding(
                stale_code, exceptions_file, 0,
                f"stale accepted exception #{rule.index} (check {rule.check}):"
                " no current finding matches it; remove or update the entry in"
                " the exceptions data file",
                ident=rule.ident or rule.quote or rule.area or rule.check,
            ))
    return stale, findings


def uncovered(findings: list[Finding]) -> list[Finding]:
    return [f for f in findings if f.accepted_by is None]


def build_ledger(corpus: Corpus, findings: list[Finding],
                 rules: list[ExceptionRule], keyword_stats: dict[str, int],
                 caption_count: int, ref_count: int,
                 stale_count: int, affected_checked: int) -> dict[str, Any]:
    docs = corpus.files
    ledger: dict[str, Any] = {
        "ledger_version": LEDGER_VERSION,
        "tool": "scripts/audit_governance.py",
        "tool_version": TOOL_VERSION,
        "spec_set": {
            "directory": "docs/specs",
            "content_sha256": hashlib.sha256(
                "".join(
                    sorted(
                        f"{d.name}:{d.sha256}\n" for d in docs
                    )
                ).encode("utf-8")
            ).hexdigest(),
            "files": [
                {
                    "file": d.name,
                    "chapter": d.chapter,
                    "chapter_title": d.chapter_title,
                    "sha256": d.sha256,
                }
                for d in docs
            ],
        },
        "governance": {
            "version": corpus.governance.version,
            "areas": sorted(corpus.governance.areas),
            "area_registry_lines": {
                a: corpus.governance.areas[a]
                for a in sorted(corpus.governance.areas)
            },
            "verification_registry": [
                {
                    "phrase": p.phrase,
                    "base": p.base,
                    "method": p.method,
                    "file": p.file,
                    "line": p.line,
                }
                for _, p in sorted(corpus.governance.phrases.items())
            ],
            "release_applicability": list(corpus.governance.applicability),
            "provenance_bounds": dict(sorted(corpus.governance.bounds.items())),
        },
        "areas": area_ledger(corpus, findings),
        "requirements": [
            {
                "id": r.ident,
                "area": r.area,
                "seq": r.seq,
                "file": r.file,
                "line": r.line,
                "section": r.section,
                "statement": r.statement,
                "verification": {
                    "raw": r.verification_raw,
                    "phrases": [
                        {
                            "phrase": p,
                            "base": strip_parens(p),
                            "method": corpus.governance.phrases[
                                strip_parens(p)
                            ].method,
                        }
                        for p in r.phrases
                        if strip_parens(p) in corpus.governance.phrases
                    ],
                },
                "release_applicability": r.applicability,
                "provenance": {"raw": r.provenance_raw},
                "tombstone": r.tombstone,
            }
            for r in sorted(requirements_of(corpus), key=lambda r: r.ident)
        ],
        "matrix": matrix_ledger(corpus, findings),
        "keyword_binding": {
            **keyword_stats,
            "unbound": [
                {
                    "file": f.file,
                    "line": f.line,
                    "quote": f.quote,
                    "accepted_by": f.accepted_by,
                }
                for f in sorted(findings, key=Finding.key)
                if f.code == "AUD-KEY-001"
            ],
        },
        "table_references": {
            "captions": caption_count,
            "references_checked": ref_count,
            "affected_id_tokens_checked": affected_checked,
            "unresolved": [
                {
                    "file": f.file,
                    "line": f.line,
                    "reference": f.quote,
                    "accepted_by": f.accepted_by,
                }
                for f in sorted(findings, key=Finding.key)
                if f.code == "AUD-REF-001"
            ],
        },
        "document_control": [
            {
                "file": d.name,
                "version": d.control_version,
                "status": d.control_status,
                "history_rows": len(d.history_rows),
                "fields": {
                    "last_change": first_non_empty(
                        d.bullet_last_change,
                        d.history_rows[0].date if d.history_rows else "",
                    ),
                    "change_summary_source": (
                        "bullet" if d.bullet_summary is not None else "history"
                    ),
                    "affected_ids_source": (
                        "bullet" if d.bullet_affected is not None else "history"
                    ),
                    "reviewer_source": (
                        "bullet" if d.bullet_reviewer is not None else "history"
                    ),
                },
            }
            for d in docs
        ],
        "exceptions": [
            {
                "index": rule.index,
                "check": rule.check,
                "file": rule.file,
                "id": rule.ident,
                "quote": rule.quote,
                "area": rule.area,
                "seqs": [rule.seq_from, rule.seq_to] if rule.area else None,
                "justification": rule.justification,
                "disposition": rule.disposition,
                "owner": rule.owner,
                "matched_findings": sum(
                    1 for f in findings if f.accepted_by == rule.index
                ),
                "stale": not any(
                    f.accepted_by == rule.index for f in findings
                ),
            }
            for rule in rules
        ],
        "findings": [
            {
                "code": f.code,
                "severity": next(s for c, s, _, _ in CHECKS if c == f.code),
                "file": f.file,
                "line": f.line,
                "id": f.ident,
                "quote": f.quote,
                "area": f.area,
                "seqs": list(f.seqs) if f.seqs else None,
                "message": f.message,
                "accepted_by": f.accepted_by,
            }
            for f in sorted(findings, key=Finding.key)
        ],
        "summary": {},
    }
    uncovered_list = uncovered(findings)
    failed = sorted({f.code for f in uncovered_list})
    summary_block: dict[str, Any] = {
        "master_files": len(docs),
        "requirements": len(requirements_of(corpus)),
        "unique_ids": len({r.ident for r in requirements_of(corpus)}),
        "matrix_rows": len(corpus.matrix_rows),
        "checks_total": len(CHECKS),
        "checks_failed": failed,
        "findings_total": len(findings),
        "findings_uncovered": len(uncovered_list),
        "accepted_findings": len(findings) - len(uncovered_list),
        "exceptions_total": len(rules),
        "stale_exceptions": stale_count,
        "result": "pass" if not uncovered_list and stale_count == 0 else "fail",
    }
    ledger["summary"] = summary_block
    return ledger


def requirements_of(corpus: Corpus) -> list[RequirementRow]:
    return corpus.requirements


def area_ledger(corpus: Corpus, findings: list[Finding]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    by_area: dict[str, set[int]] = {}
    for r in corpus.requirements:
        by_area.setdefault(r.area, set()).add(r.seq)
    for area in sorted(by_area):
        seqs = by_area[area]
        gaps = sorted(set(range(1, max(seqs) + 1)) - seqs)
        accepted = [
            f for f in findings
            if f.code == "AUD-ID-004" and f.area == area and f.accepted_by is not None
        ]
        rows.append({
            "area": area,
            "count": len(seqs),
            "min_seq": min(seqs),
            "max_seq": max(seqs),
            "contiguous": not gaps,
            "gaps": [list(run) for run in contiguous_runs(gaps)],
            "accepted_gap_runs": len(accepted),
        })
    return rows


def matrix_ledger(corpus: Corpus, findings: list[Finding]) -> dict[str, object]:
    by_id = {r.ident: r for r in corpus.requirements}
    return {
        "file": FILE_15,
        "table": "Table 16.3",
        "rows": len(corpus.matrix_rows),
        "missing_ids": sorted(set(by_id) - {m.ident for m in corpus.matrix_rows}),
        "unknown_ids": sorted({m.ident for m in corpus.matrix_rows} - set(by_id)),
        "mismatched": [
            {
                "id": f.ident,
                "file": f.file,
                "line": f.line,
                "message": f.message,
                "accepted_by": f.accepted_by,
            }
            for f in sorted(findings, key=Finding.key)
            if f.code in ("AUD-MTX-002", "AUD-MTX-003") and f.ident
        ],
    }


def first_non_empty(*values: str | None) -> str:
    for value in values:
        if value:
            return value
    return ""


def render_summary(ledger: dict[str, Any]) -> str:
    summary = ledger["summary"]
    spec_set = ledger["spec_set"]
    lines: list[str] = []
    lines.append("# AVUI governance and traceability audit — summary")
    lines.append("")
    lines.append(
        f"Tool: `scripts/audit_governance.py` v{TOOL_VERSION}; "
        f"ledger version {LEDGER_VERSION}; "
        f"specification version `{ledger['governance']['version']}`."
    )
    lines.append("")
    lines.append(
        f"Result: **{summary['result'].upper()}** — "
        f"{summary['findings_total']} finding(s), "
        f"{summary['accepted_findings']} accepted by explicit data exceptions, "
        f"{summary['findings_uncovered']} uncovered, "
        f"{summary['stale_exceptions']} stale exception(s)."
    )
    lines.append("")
    lines.append("## Corpus")
    lines.append("")
    lines.append(
        f"Master set `{spec_set['directory']}`: {summary['master_files']} files, "
        f"{summary['requirements']} five-field requirement rows, "
        f"{summary['unique_ids']} unique canonical IDs, "
        f"{summary['matrix_rows']} matrix rows. "
        "Chapter 03 is the language-neutral architecture and chapters 11/12 the "
        "exactly-two implementation realizations (AVUI-ARCH-001 structural "
        "evidence); file 16 allocates no requirement IDs."
    )
    lines.append("")
    lines.append("| file | chapter | title |")
    lines.append("|---|---|---|")
    for entry in spec_set["files"]:
        title = entry["chapter_title"]
        lines.append(f"| {entry['file']} | {entry['chapter']} | {title} |")
    lines.append("")
    lines.append("## Check results")
    lines.append("")
    lines.append("| code | severity | title | findings | accepted | uncovered |")
    lines.append("|---|---|---|---|---|---|")
    findings = ledger["findings"]
    for code, severity, title, _citation in CHECKS:
        total = sum(1 for f in findings if f["code"] == code)
        accepted = sum(1 for f in findings if f["code"] == code
                       and f["accepted_by"] is not None)
        uncovered = total - accepted
        lines.append(
            f"| {code} | {severity} | {title} | {total} | {accepted} "
            f"| {uncovered} |"
        )
    lines.append("")
    lines.append("## Accepted exceptions (explicit data, never silent)")
    lines.append("")
    lines.append(
        "| # | check | location | disposition | owner | justification |")
    lines.append("|---|---|---|---|---|---|")
    for exc in ledger["exceptions"]:
        location = exc["file"] or exc["id"] or exc["area"] or ""
        if exc["area"]:
            location = f"area {exc['area']} seqs {exc['seqs']}"
        lines.append(
            f"| {exc['index']} | {exc['check']} | {location} "
            f"| {exc['disposition']} | {exc['owner']} | {exc['justification']} |"
        )
    lines.append("")
    lines.append("## Uncovered findings")
    lines.append("")
    raw = [f for f in findings if f["accepted_by"] is None]
    if not raw:
        lines.append("None. The audit passes on the current corpus.")
    else:
        lines.append("| code | file:line | id | message |")
        lines.append("|---|---|---|---|")
        for f in raw[:40]:
            lines.append(
                f"| {f['code']} | {f['file']}:{f['line']} | {f['id'] or ''} "
                f"| {f['message']} |"
            )
        if len(raw) > 40:
            lines.append(f"| … | | | {len(raw) - 40} more finding(s) |")
    lines.append("")
    lines.append("## Per-area sequence ledger")
    lines.append("")
    lines.append("| area | count | min | max | contiguous | gaps |")
    lines.append("|---|---|---|---|---|---|")
    for area in ledger["areas"]:
        gaps = (
            "; ".join(f"{run[0]:03d}..{run[-1]:03d}" for run in area["gaps"])
            or "—"
        )
        lines.append(
            f"| {area['area']} | {area['count']} | {area['min_seq']:03d} "
            f"| {area['max_seq']:03d} | {str(area['contiguous']).lower()} | {gaps} |"
        )
    lines.append("")
    lines.append(
        "Deterministic output: byte-stable for a given corpus; no timestamps. "
        "Regenerate with `python3 scripts/audit_governance.py` after any "
        "requirement-row, decision, or correction change (AVUI-TEST-021)."
    )
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# DESIGN-mode audit (AVUI-D-21.10; AVUI-TEST-055; AGT-032)
# ---------------------------------------------------------------------------


@dataclass
class DesignPart:
    name: str
    number: int  # -1 for README.md
    sha256: str
    lines: list[str]
    masked: list[str]


@dataclass
class DesignRow:
    ident: str
    area: str
    seq: int
    file: str
    line: int
    statement: str
    verification_raw: str
    applicability: str
    provenance_raw: str
    fields_complete: bool


def design_severity(code: str) -> str:
    return next((s for c, s, _, _ in DESIGN_CHECKS if c == code), "error")


def parse_design_set(design_dir: Path,
                    findings: list[Finding]) -> list[DesignPart]:
    paths = sorted(design_dir.glob("*.md"))
    names = {p.name for p in paths}
    for number in DESIGN_PART_NUMBERS:
        if not any(re.fullmatch(rf"{number:02d}-[a-z0-9-]+\.md", name)
                 for name in names):
            findings.append(Finding(
                "D-SET-001", f"{number:02d}-*.md", 0,
                f"missing DESIGN part file matching {number:02d}-*.md"))
    if DESIGN_README not in names:
        findings.append(Finding("D-SET-001", DESIGN_README, 0,
                                "missing DESIGN README.md"))
    parts: list[DesignPart] = []
    for path in paths:
        number = -1
        if re.fullmatch(r"\d{2}-[a-z0-9-]+\.md", path.name):
            number = int(path.name[:2])
            if number not in DESIGN_PART_NUMBERS:
                findings.append(Finding(
                    "D-SET-001", path.name, 0,
                    f"part number {number:02d} is outside the DESIGN "
                    "composition (00, 01, 02, 10-22); parts 03-09 are "
                    "reserved-absent"))
                continue
        elif path.name != DESIGN_README:
            findings.append(Finding(
                "D-SET-001", path.name, 0,
                "file name does not match the NN-name.md or README.md "
                "convention"))
            continue
        raw_lines = path.read_text(encoding="utf-8").splitlines()
        parts.append(DesignPart(
            name=path.name,
            number=number,
            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            lines=raw_lines,
            masked=mask_fenced_blocks(raw_lines),
        ))
    return parts


def map_design_header(lowered: list[str]) -> dict[str, int]:
    """Map a DESIGN requirement-table header onto the five-field roles."""
    roles: dict[str, int] = {}
    for idx, cell in enumerate(lowered):
        if idx == 0:
            continue
        if "normative statement" in cell or "requirement" in cell:
            roles.setdefault("statement", idx)
        elif "verification" in cell or "acceptance criteria" in cell:
            roles.setdefault("verification", idx)
        elif ("release" in cell or "applicability" in cell
              or cell == "target"):
            roles.setdefault("release", idx)
        elif "provenance" in cell:
            roles.setdefault("provenance", idx)
    return roles


def parse_design_rows(parts: list[DesignPart],
                      findings: list[Finding]) -> list[DesignRow]:
    """Parse proposed requirement rows, accepting the corpus's recorded
    header variants (Canonical ID/ID, five- or six-column shapes with an
    annotation column, full/short/bold ID spellings)."""
    rows: list[DesignRow] = []
    for part in sorted(parts, key=lambda p: p.number):
        table_kind: str | None = None
        roles: dict[str, int] = {}
        expected_cols = 0
        for lineno, line in enumerate(part.masked, 1):
            if not line.startswith("|"):
                table_kind = None
                continue
            cells = [normalize_ws(c) for c in split_code_aware(line)]
            lowered = [c.lower() for c in cells]
            if lowered[0] in ("canonical id", "id") and len(lowered) >= 3:
                mapped = map_design_header(lowered)
                if {"statement", "verification"} <= set(mapped):
                    expected_cols = len(cells)
                    roles = mapped
                    if {"release", "provenance"} <= set(mapped):
                        table_kind = "requirements"
                    else:
                        table_kind = "partial"
                        findings.append(Finding(
                            "D-FLD-001", part.name, lineno,
                            "requirement table header lacks the canonical "
                            "five-field shape (no release/provenance role "
                            "column): " + " | ".join(lowered),
                            quote=normalize_ws(line),
                        ))
                else:
                    table_kind = None
                    roles = {}
                continue
            if table_kind is None:
                continue
            if all(set(c) <= {"-", ":", " "} for c in cells):
                continue
            first = cells[0].strip("*").strip()
            if not first:
                continue
            m = DESIGN_ROW_ID_RE.fullmatch(first)
            if not m:
                findings.append(Finding(
                    "D-ID-001", part.name, lineno,
                    f"requirement-row first cell {first!r} does not match "
                    "the AVUI-<AREA>-<NNN> grammar of docs/specs/00 "
                    "§1.1.3 (short AREA-NNN and bold forms normalize)",
                    ident=first, quote=first,
                ))
                continue
            ident = f"AVUI-{m.group(1)}-{m.group(2)}"
            if len(cells) != expected_cols:
                findings.append(Finding(
                    "D-FLD-001", part.name, lineno,
                    f"{ident}: expected {expected_cols} table fields "
                    f"(header shape), found {len(cells)}",
                    ident=ident,
                ))
                continue
            rows.append(DesignRow(
                ident=ident,
                area=m.group(1),
                seq=int(m.group(2)),
                file=part.name,
                line=lineno,
                statement=cells[roles["statement"]],
                verification_raw=cells[roles["verification"]],
                applicability=(cells[roles["release"]]
                                if "release" in roles else ""),
                provenance_raw=(cells[roles["provenance"]]
                                if "provenance" in roles else ""),
                fields_complete=table_kind == "requirements",
            ))
    return rows


def check_design_ids(rows: list[DesignRow], governance: Governance,
                     findings: list[Finding]) -> None:
    seen: dict[str, DesignRow] = {}
    for row in rows:
        if row.area not in governance.areas:
            findings.append(Finding(
                "D-ID-002", row.file, row.line,
                f"{row.ident}: area code '{row.area}' is not in the "
                "docs/specs file 00 §1.1.3 registry",
                ident=row.ident,
            ))
        if row.ident in seen:
            findings.append(Finding(
                "D-ID-003", row.file, row.line,
                f"{row.ident}: duplicate proposed ID (first at "
                f"{seen[row.ident].file}:{seen[row.ident].line})",
                ident=row.ident,
            ))
        else:
            seen[row.ident] = row
    by_area: dict[str, list[int]] = {}
    for row in rows:
        by_area.setdefault(row.area, []).append(row.seq)
    for area in sorted(by_area):
        seqs = sorted(set(by_area[area]))
        missing = [n for n in range(min(seqs), max(seqs) + 1)
                   if n not in set(seqs)]
        for run in contiguous_runs(missing):
            findings.append(Finding(
                "D-ID-004", FILE_22_DESIGN, 0,
                f"area {area}: proposed sequence gap {run[0]:03d}.."
                f"{run[-1]:03d} inside the allocated range (no defining row)",
                area=area, seqs=tuple(run),
            ))


def check_design_provenance(row: DesignRow, governance: Governance,
                          ratified: dict[str, RequirementRow],
                          findings: list[Finding]) -> None:
    text = row.provenance_raw
    approved = False
    retained_max = governance.bounds.get("retained", 153)
    n_max = governance.bounds.get("n_feature", 62)
    d_max = max(governance.bounds.get("decision", 0), 35)
    for m in re.finditer(r"retained items?\s+([\d,\s–-]+)", text):
        for token in re.findall(r"\d+", m.group(1)):
            if 1 <= int(token) <= retained_max:
                approved = True
    for pattern, hi in ((r"\bN-(\d{2,})\b", n_max), (r"\bD-(\d{2,})\b", d_max)):
        for m in re.finditer(pattern, text):
            if 1 <= int(m.group(1)) <= hi:
                approved = True
    for pattern in DESIGN_PROVENANCE_RES:
        if pattern.search(text):
            approved = True
    for m in DESIGN_SHORT_ID_RE.finditer(text):
        full = f"AVUI-{m.group(1)}-{m.group(2)}"
        if full in ratified:
            approved = True
    if not approved:
        findings.append(Finding(
            "D-FLD-004", row.file, row.line,
            f"{row.ident}: provenance names no approved source (retained "
            "item, N-feature, D-decision, [RAT §n], recorded survey "
            "pointer, ratified spec ID, ADR, spec citation, external "
            "artifact, or AC family)",
            ident=row.ident, quote=normalize_ws(text),
        ))


def check_design_fields(rows: list[DesignRow], governance: Governance,
                       ratified: dict[str, RequirementRow],
                       findings: list[Finding]) -> None:
    applicability_set = set(governance.applicability)
    phrase_bases = set(governance.phrases)
    for row in rows:
        if not row.fields_complete:
            continue
        for label, value in (
            ("normative statement", row.statement),
            ("verification field", row.verification_raw),
            ("release applicability", row.applicability),
            ("provenance", row.provenance_raw),
        ):
            if not value:
                findings.append(Finding(
                    "D-FLD-001", row.file, row.line,
                    f"{row.ident}: empty {label} field", ident=row.ident))
        release = strip_parens(row.applicability)
        if release not in applicability_set:
            findings.append(Finding(
                "D-FLD-002", row.file, row.line,
                f"{row.ident}: release applicability '{row.applicability}' "
                f"is not one of {', '.join(governance.applicability)} "
                "(parenthetical qualifiers are accepted)",
                ident=row.ident,
            ))
        for phrase in split_top_level(row.verification_raw):
            base = strip_parens(phrase)
            if base not in phrase_bases:
                findings.append(Finding(
                    "D-FLD-003", row.file, row.line,
                    f"{row.ident}: verification phrase '{phrase}' (base "
                    f"'{base}') is not registered in docs/specs/00 §1.3.1 "
                    "(TEST-055(a))",
                    ident=row.ident, quote=phrase,
                ))
        check_design_provenance(row, governance, ratified, findings)


def check_design_keywords(parts: list[DesignPart],
                          findings: list[Finding]) -> dict[str, int]:
    stats = {"units": 0, "rows": 0, "cross_reference": 0, "unbound": 0}
    for part in sorted(parts, key=lambda p: p.number):
        in_requirements = False
        for lineno, line in enumerate(part.masked, 1):
            if not line.startswith("|"):
                in_requirements = False
                segments = [line]
            else:
                cells = [normalize_ws(c) for c in split_code_aware(line)]
                lowered = [c.lower() for c in cells]
                if lowered[0] in ("canonical id", "id") and len(lowered) >= 3:
                    mapped = map_design_header(lowered)
                    in_requirements = (
                        {"statement", "verification"} <= set(mapped)
                    )
                segments = cells
            for segment in segments:
                for unit in sentence_units(segment):
                    stats["units"] += 1
                    if not KEYWORD_RE.search(unit):
                        continue
                    if in_requirements:
                        stats["rows"] += 1
                    elif DESIGN_ID_XREF_RE.search(unit):
                        stats["cross_reference"] += 1
                    else:
                        stats["unbound"] += 1
                        findings.append(Finding(
                            "D-KEY-001", part.name, lineno,
                            "uppercase RFC 2119 keyword without a binding "
                            "requirement row or ID cross-reference: "
                            f"{normalize_ws(unit)}",
                            quote=normalize_ws(unit),
                        ))
    return stats


def parse_global_ledger(parts: list[DesignPart], findings: list[Finding]
                        ) -> tuple[dict[int, dict[str, Any]], int | None,
                                       int | None]:
    """Parse part 22's global requirement-ID ledger table (AGT-032)."""
    part22 = next((p for p in parts if p.number == 22), None)
    ledger: dict[int, dict[str, Any]] = {}
    total_count: int | None = None
    claimed_area_codes: int | None = None
    if part22 is None:
        findings.append(Finding(
            "D-LED-001", FILE_22_DESIGN, 0,
            "part 22 not found; the global requirement-ID ledger is unreadable"))
        return ledger, total_count, claimed_area_codes
    header_seen = False
    for lineno, line in enumerate(part22.masked, 1):
        if not line.startswith("|"):
            if header_seen:
                break
            continue
        cells = [normalize_ws(c) for c in split_code_aware(line)]
        if not header_seen:
            if cells[:1] == ["Part"] and "Area(s) minted" in cells:
                header_seen = True
            continue
        if all(set(c) <= {"-", ":", " "} for c in cells):
            continue
        first = cells[0].strip("*").strip()
        if first.lower() == "total":
            digits = re.sub(r"\D", "", cells[3])
            total_count = int(digits) if digits else None
            m = re.search(r"(\d+)\s*area codes?", cells[1])
            claimed_area_codes = int(m.group(1)) if m else None
            continue
        m = re.match(r"^(\d{2})\b", first)
        if not m or int(m.group(1)) not in DESIGN_PART_NUMBERS:
            findings.append(Finding(
                "D-LED-001", part22.name, lineno,
                f"unparsable global-ledger row: {normalize_ws(line)}",
                quote=normalize_ws(line),
            ))
            continue
        num = int(m.group(1))
        ids: list[str] = []
        for token in cells[2].split(";"):
            token = token.strip()
            if not token:
                continue
            tm = DESIGN_LEDGER_TOKEN_RE.fullmatch(token)
            if not tm:
                findings.append(Finding(
                    "D-LED-001", part22.name, lineno,
                    f"part {num:02d}: unparsable ledger range token "
                    f"{token!r}",
                    quote=token,
                ))
                continue
            first_seq = int(tm.group(2))
            last_seq = int(tm.group(3)) if tm.group(3) else first_seq
            ids.extend(f"AVUI-{tm.group(1)}-{n:03d}"
                       for n in range(first_seq, last_seq + 1))
        digits = re.sub(r"\D", "", cells[3])
        ledger[num] = {
            "ids": ids,
            "count": int(digits) if digits else None,
            "line": lineno,
        }
    return ledger, total_count, claimed_area_codes


def check_design_ledger(rows: list[DesignRow],
                        ledger22: dict[int, dict[str, Any]],
                        total22: int | None,
                        ratified: dict[str, RequirementRow],
                        findings: list[Finding]) -> None:
    emitted_by_part: dict[int, set[str]] = {}
    for row in rows:
        emitted_by_part.setdefault(int(row.file[:2]), set()).add(row.ident)
    for num in sorted(set(ledger22) | set(emitted_by_part)):
        entry = ledger22.get(num)
        emitted_ids = emitted_by_part.get(num, set())
        ledger_ids = set(entry["ids"]) if entry else set()
        line = entry["line"] if entry else 0
        for ident in sorted(ledger_ids - emitted_ids):
            findings.append(Finding(
                "D-LED-001", FILE_22_DESIGN, line,
                f"part {num:02d}: the global ledger assigns {ident} to this "
                "part but the part defines no such row",
                ident=ident,
            ))
        for row in sorted(rows, key=lambda r: r.ident):
            if row.ident in emitted_ids - ledger_ids:
                findings.append(Finding(
                    "D-LED-001", row.file, row.line,
                    f"{row.ident}: defined in part {num:02d} but the part "
                    "22 global ledger assigns it elsewhere or nowhere",
                    ident=row.ident,
                ))
        if entry is not None and entry["count"] is not None:
            if len(emitted_ids) != entry["count"]:
                findings.append(Finding(
                    "D-LED-001", FILE_22_DESIGN, line,
                    f"part {num:02d}: corpus defines {len(emitted_ids)} "
                    "proposed row(s) but the global ledger count says "
                    f"{entry['count']}",
                ))
    if total22 is not None and len(rows) != total22:
        findings.append(Finding(
            "D-LED-001", FILE_22_DESIGN, 0,
            f"corpus defines {len(rows)} proposed rows but the ledger "
            f"Total row says {total22}",
        ))
    for row in sorted(rows, key=lambda r: r.ident):
        ratified_row = ratified.get(row.ident)
        if (ratified_row is not None
                and "DESIGN" not in ratified_row.provenance_raw):
            findings.append(Finding(
                "D-LED-001", row.file, row.line,
                f"{row.ident}: also defined in docs/specs "
                f"({ratified_row.file}:{ratified_row.line}) without a DESIGN "
                "ratification marker in its provenance",
                ident=row.ident,
            ))


def check_test055(parts: list[DesignPart], rows: list[DesignRow],
                  findings: list[Finding]) -> dict[str, Any]:
    """AVUI-TEST-055 routing audit. (a) is enforced mechanically by
    D-FLD-003; (b) and (c) findings are severity "routed" and never
    fail the run."""
    b_stats = {"acceptance_sections": 0, "candidate_lines": 0,
               "flagged_lines": 0}
    b_findings: list[Finding] = []
    for part in sorted(parts, key=lambda p: p.number):
        in_acceptance = False
        in_fence = False
        for lineno, line in enumerate(part.lines, 1):
            if line.lstrip().startswith("```"):
                in_fence = not in_fence
            if re.match(r"^## ", line):
                in_acceptance = line.startswith("## Acceptance")
                if in_acceptance:
                    b_stats["acceptance_sections"] += 1
                continue
            if not in_acceptance:
                continue
            candidate = (in_fence
                          or bool(DESIGN_COMMAND_START_RE.match(line))
                          or "gate" in line.lower()
                          or "matrix entry" in line.lower())
            if not candidate:
                continue
            b_stats["candidate_lines"] += 1
            if (DESIGN_CI_RE.search(line)
                    and not DESIGN_CI_STANCE_RE.search(line)):
                b_stats["flagged_lines"] += 1
                finding = Finding(
                    "D-T055", part.name, lineno,
                    "TEST-055(b): gate/command line names 'CI' — gates "
                    "must be local, reproducible commands (ADR-0012; no CI)",
                    quote=normalize_ws(line),
                )
                findings.append(finding)
                b_findings.append(finding)
    c_stats = {"rows_checked": len(rows), "satisfied": 0, "routed_rows": 0}
    c_findings: list[Finding] = []
    notes: dict[tuple[str, str], list[str]] = {}
    for part in parts:
        for line in part.masked:
            for m in DESIGN_SHORT_ID_RE.finditer(line):
                key = (part.name, f"{m.group(1)}-{m.group(2)}")
                notes.setdefault(key, []).append(line)
    for row in sorted(rows, key=lambda r: r.ident):
        key = (row.file, f"{row.area}-{row.seq:03d}")
        note_lines = notes.get(key, [])
        if any(DESIGN_AC_TOKEN_RE.search(note) for note in note_lines):
            c_stats["satisfied"] += 1
        else:
            c_stats["routed_rows"] += 1
            finding = Finding(
                "D-T055", row.file, row.line,
                "TEST-055(c): acceptance notes name no AC family or minted "
                "pack for this row (join/extend an AC family or mint a "
                "pack; routed to author)",
                ident=row.ident,
            )
            findings.append(finding)
            c_findings.append(finding)
    return {"b": b_stats, "c": c_stats,
            "b_findings": b_findings, "c_findings": c_findings}


def load_spec_governance(findings: list[Finding]) -> tuple[
        Governance, dict[str, RequirementRow]]:
    """Read docs/specs registries and ratified rows in-process. The passed
    findings list is a throwaway: docs/specs defects never pollute
    DESIGN-mode findings (the corpus is validated by the default mode)."""
    specs_dir = DEFAULT_SPECS
    if not specs_dir.is_dir():
        raise SystemExit(f"docs/specs not found at {specs_dir}; the DESIGN "
                         "audit reads its registries from there")
    path00 = specs_dir / FILE_00
    raw00 = path00.read_text(encoding="utf-8").splitlines()
    masked00 = mask_fenced_blocks(raw00)
    doc00 = DocFile(name=FILE_00, number=0, chapter=1, chapter_title="",
                   sha256=hashlib.sha256(path00.read_bytes()).hexdigest())
    for line in masked00:
        m = CONTROL_LINE_RE.search(line)
        if m:
            doc00.control_version = m.group(1)
            break
    governance = parse_governance(doc00, masked00, findings)
    docs: list[DocFile] = []
    masked: dict[str, list[str]] = {}
    for path in sorted(specs_dir.glob("*.md")):
        if not re.fullmatch(r"\d{2}-[a-z0-9-]+\.md", path.name):
            continue
        raw = path.read_text(encoding="utf-8").splitlines()
        docs.append(DocFile(
            name=path.name, number=int(path.name[:2]),
            chapter=int(path.name[:2]) + 1, chapter_title="",
            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        ))
        masked[path.name] = mask_fenced_blocks(raw)
    requirements, _matrix = parse_requirement_rows(docs, masked, findings)
    return governance, {r.ident: r for r in requirements}


def design_area_ledger(rows: list[DesignRow],
                       findings: list[Finding]) -> list[dict[str, object]]:
    rows_out: list[dict[str, object]] = []
    by_area: dict[str, set[int]] = {}
    for r in rows:
        by_area.setdefault(r.area, set()).add(r.seq)
    for area in sorted(by_area):
        seqs = by_area[area]
        gaps = sorted(set(range(min(seqs), max(seqs) + 1)) - seqs)
        accepted = [f for f in findings
                   if f.code == "D-ID-004" and f.area == area
                   and f.accepted_by is not None]
        rows_out.append({
            "area": area,
            "count": len(seqs),
            "min_seq": min(seqs),
            "max_seq": max(seqs),
            "contiguous": not gaps,
            "gaps": [list(run) for run in contiguous_runs(gaps)],
            "accepted_gap_runs": len(accepted),
        })
    return rows_out


def build_design_ledger(design_dir: Path, parts: list[DesignPart],
                        rows: list[DesignRow], governance: Governance,
                        findings: list[Finding], rules: list[ExceptionRule],
                        keyword_stats: dict[str, int],
                        ledger22: dict[int, dict[str, Any]],
                        total22: int | None, claimed_areas: int | None,
                        t055: dict[str, Any],
                        stale_count: int) -> dict[str, Any]:
    rows_by_file: dict[str, int] = {}
    for row in rows:
        rows_by_file[row.file] = rows_by_file.get(row.file, 0) + 1
    emitted_by_part: dict[int, set[str]] = {}
    for row in rows:
        emitted_by_part.setdefault(int(row.file[:2]), set()).add(row.ident)
    ledger: dict[str, Any] = {
        "ledger_version": LEDGER_VERSION,
        "tool": "scripts/audit_governance.py",
        "tool_version": TOOL_VERSION,
        "mode": "design",
        "design_set": {
            "directory": str(design_dir),
            "content_sha256": hashlib.sha256("".join(sorted(
                f"{p.name}:{p.sha256}\n" for p in parts)
            ).encode("utf-8")).hexdigest(),
            "files": [
                {"file": p.name, "part": p.number, "sha256": p.sha256,
                 "proposed_ids": rows_by_file.get(p.name, 0)}
                for p in sorted(
                    parts, key=lambda p: (p.number if p.number >= 0 else 99,
                                          p.name))
            ],
            "reserved_absent_parts": list(DESIGN_RESERVED_PARTS),
        },
        "governance": {
            "source": "docs/specs/00-governance.md",
            "version": governance.version,
            "areas": sorted(governance.areas),
            "area_registry_lines": {
                a: governance.areas[a] for a in sorted(governance.areas)
            },
            "verification_registry": [
                {
                    "phrase": p.phrase,
                    "base": p.base,
                    "method": p.method,
                    "file": p.file,
                    "line": p.line,
                }
                for _, p in sorted(governance.phrases.items())
            ],
            "release_applicability": list(governance.applicability),
            "provenance_bounds": dict(sorted(governance.bounds.items())),
        },
        "requirements": [
            {
                "id": r.ident,
                "area": r.area,
                "seq": r.seq,
                "status": "PROPOSED",
                "file": r.file,
                "line": r.line,
                "statement": r.statement,
                "verification": {
                    "raw": r.verification_raw,
                    "phrases": [
                        {
                            "phrase": p,
                            "base": strip_parens(p),
                            "method": governance.phrases[
                                strip_parens(p)
                            ].method,
                        }
                        for p in split_top_level(r.verification_raw)
                        if strip_parens(p) in governance.phrases
                    ],
                },
                "release_applicability": r.applicability,
                "provenance": {"raw": r.provenance_raw},
                "fields_complete": r.fields_complete,
            }
            for r in sorted(rows, key=lambda r: r.ident)
        ],
        "per_part_counts": {
            f"{num:02d}": len(emitted_by_part[num])
            for num in sorted(emitted_by_part)
        },
        "global_ledger_22": {
            "per_part_counts": {
                f"{num:02d}": ledger22[num]["count"]
                for num in sorted(ledger22)
            },
            "total": total22,
            "claimed_area_codes": claimed_areas,
            "area_codes_observed": len({r.area for r in rows}),
        },
        "areas": design_area_ledger(rows, findings),
        "keyword_binding": {
            **keyword_stats,
            "unbound": [
                {
                    "file": f.file,
                    "line": f.line,
                    "quote": f.quote,
                    "accepted_by": f.accepted_by,
                }
                for f in sorted(findings, key=Finding.key)
                if f.code == "D-KEY-001"
            ],
        },
        "test055": {
            "gate": "AVUI-TEST-055 (DESIGN/18-testing-devtools.md); ADR-0012",
            "a_registered_vocabulary": {
                "enforced_by": "D-FLD-003",
                "findings": sum(1 for f in findings
                               if f.code == "D-FLD-003"),
                "accepted": sum(1 for f in findings
                               if f.code == "D-FLD-003"
                               and f.accepted_by is not None),
            },
            "b_local_gates": {
                **t055["b"],
                "findings": [
                    {"file": f.file, "line": f.line, "quote": f.quote,
                     "accepted_by": f.accepted_by}
                    for f in t055["b_findings"]
                ],
            },
            "c_acceptance_routing": {
                **t055["c"],
                "routed": [
                    {"id": f.ident, "file": f.file, "line": f.line,
                     "accepted_by": f.accepted_by}
                    for f in t055["c_findings"]
                ],
            },
            "severity": "routed",
            "note": "Routed findings return to the owning part's author and "
                    "never fail the run (TEST-055(d) renders them in the "
                    "summary).",
        },
        "exceptions": [
            {
                "index": rule.index,
                "check": rule.check,
                "file": rule.file,
                "id": rule.ident,
                "quote": rule.quote,
                "area": rule.area,
                "seqs": [rule.seq_from, rule.seq_to] if rule.area else None,
                "justification": rule.justification,
                "disposition": rule.disposition,
                "owner": rule.owner,
                "matched_findings": sum(
                    1 for f in findings if f.accepted_by == rule.index
                ),
                "stale": not any(
                    f.accepted_by == rule.index for f in findings
                ),
            }
            for rule in rules
        ],
        "findings": [
            {
                "code": f.code,
                "severity": design_severity(f.code),
                "file": f.file,
                "line": f.line,
                "id": f.ident,
                "quote": f.quote,
                "area": f.area,
                "seqs": list(f.seqs) if f.seqs else None,
                "message": f.message,
                "accepted_by": f.accepted_by,
            }
            for f in sorted(findings, key=Finding.key)
        ],
    }
    uncovered_errors = [f for f in findings
                        if f.accepted_by is None
                        and design_severity(f.code) == "error"]
    routed = [f for f in findings
              if f.accepted_by is None and design_severity(f.code) == "routed"]
    ledger["summary"] = {
        "design_files": len(parts),
        "proposed_ids": len(rows),
        "unique_ids": len({r.ident for r in rows}),
        "checks_total": len(DESIGN_CHECKS),
        "checks_failed": sorted({f.code for f in uncovered_errors}),
        "findings_total": len(findings),
        "findings_uncovered": len(uncovered_errors),
        "routed_to_author": len(routed),
        "accepted_findings": len(findings) - len(uncovered_errors)
                              - len(routed),
        "exceptions_total": len(rules),
        "stale_exceptions": stale_count,
        "result": ("pass" if not uncovered_errors and stale_count == 0
                   else "fail"),
    }
    return ledger


def render_design_summary(ledger: dict[str, Any]) -> str:
    summary = ledger["summary"]
    design_set = ledger["design_set"]
    lines: list[str] = []
    lines.append("# AVUI DESIGN-set governance audit — summary")
    lines.append("")
    lines.append(
        f"Tool: `scripts/audit_governance.py` v{TOOL_VERSION}; "
        f"ledger version {LEDGER_VERSION}; DESIGN corpus "
        f"`{design_set['directory']}`; registries read in-process from "
        f"`docs/specs/00-governance.md` (specification version "
        f"`{ledger['governance']['version']}`)."
    )
    lines.append("")
    lines.append(
        f"Result: **{summary['result'].upper()}** — "
        f"{summary['findings_total']} finding(s), "
        f"{summary['accepted_findings']} accepted by explicit data "
        f"exceptions, {summary['findings_uncovered']} uncovered, "
        f"{summary['routed_to_author']} routed to authors "
        "(AVUI-TEST-055 review gate; routed findings never fail the run), "
        f"{summary['stale_exceptions']} stale exception(s)."
    )
    lines.append("")
    lines.append("## Corpus")
    lines.append("")
    claimed = ledger["global_ledger_22"]["claimed_area_codes"]
    observed = ledger["global_ledger_22"]["area_codes_observed"]
    lines.append(
        f"DESIGN set: {summary['design_files']} files — 16 numbered parts "
        "(00, 01, 02, 10-22; parts 03-09 reserved-absent per the README) "
        f"plus README.md — {summary['proposed_ids']} proposed IDs "
        f"({summary['unique_ids']} unique) across {observed} area codes. "
        f"Part 22's ledger total row claims {claimed} area codes; the "
        "difference is recorded here as data, not checked."
    )
    lines.append("")
    lines.append("| file | part | proposed IDs |")
    lines.append("|---|---|---|")
    for entry in design_set["files"]:
        part = f"{entry['part']:02d}" if entry["part"] >= 0 else "—"
        lines.append(f"| {entry['file']} | {part} | {entry['proposed_ids']} |")
    lines.append("")
    lines.append("## Check results")
    lines.append("")
    lines.append(
        "| code | severity | title | findings | accepted | routed | "
        "uncovered |")
    lines.append("|---|---|---|---|---|---|---|")
    findings = ledger["findings"]
    for code, severity, title, _citation in DESIGN_CHECKS:
        total = sum(1 for f in findings if f["code"] == code)
        accepted = sum(1 for f in findings if f["code"] == code
                       and f["accepted_by"] is not None)
        routed = sum(1 for f in findings if f["code"] == code
                     and f["accepted_by"] is None
                     and severity == "routed")
        uncovered = sum(1 for f in findings if f["code"] == code
                         and f["accepted_by"] is None
                         and severity != "routed")
        lines.append(
            f"| {code} | {severity} | {title} | {total} | {accepted} "
            f"| {routed} | {uncovered} |"
        )
    lines.append("")
    lines.append("## Routed to authors (AVUI-TEST-055 review gate)")
    lines.append("")
    lines.append(
        "Routed findings never fail the audit. TEST-055(a) is enforced "
        "mechanically by D-FLD-003 above; the findings below are the (b) "
        "gates naming 'CI' (ADR-0012: gates are local, reproducible "
        "commands) and (c) rows whose acceptance notes name neither an AC "
        "family nor a minted pack. DESIGN 22 amendment 24: flagged rows "
        "return to their authors, never waved through."
    )
    lines.append("")
    routed_rows = [f for f in findings
                   if f["accepted_by"] is None and f["severity"] == "routed"]
    if not routed_rows:
        lines.append(
            "None. Every gate is local and every row carries an AC family "
            "or pack citation.")
    else:
        lines.append("| file:line | id | message |")
        lines.append("|---|---|---|")
        for f in sorted(routed_rows,
                       key=lambda f: (f["file"], f["line"], f["id"] or "")):
            lines.append(
                f"| {f['file']}:{f['line']} | {f['id'] or ''} "
                f"| {f['message']} |"
            )
    lines.append("")
    lines.append("## Accepted exceptions (explicit data, never silent)")
    lines.append("")
    lines.append(
        "| # | check | location | disposition | owner | justification |")
    lines.append("|---|---|---|---|---|---|")
    for exc in ledger["exceptions"]:
        location = exc["file"] or exc["id"] or exc["area"] or ""
        if exc["area"]:
            location = f"area {exc['area']} seqs {exc['seqs']}"
        lines.append(
            f"| {exc['index']} | {exc['check']} | {location} "
            f"| {exc['disposition']} | {exc['owner']} "
            f"| {exc['justification']} |"
        )
    lines.append("")
    lines.append("## Uncovered findings")
    lines.append("")
    raw = [f for f in findings
          if f["accepted_by"] is None and f["severity"] != "routed"]
    if not raw:
        lines.append("None. The audit passes on the current corpus.")
    else:
        lines.append("| code | file:line | id | message |")
        lines.append("|---|---|---|---|")
        for f in raw[:40]:
            lines.append(
                f"| {f['code']} | {f['file']}:{f['line']} "
                f"| {f['id'] or ''} | {f['message']} |"
            )
        if len(raw) > 40:
            lines.append(f"| … | | | {len(raw) - 40} more finding(s) |")
    lines.append("")
    lines.append(
        "## Per-part proposed-ID counts vs the part 22 global ledger")
    lines.append("")
    lines.append("| part | corpus rows | ledger count | match |")
    lines.append("|---|---|---|---|")
    emitted = ledger["per_part_counts"]
    ledger_counts = ledger["global_ledger_22"]["per_part_counts"]
    for key in sorted(set(emitted) | set(ledger_counts)):
        corpus_n = emitted.get(key)
        ledger_n = ledger_counts.get(key)
        if corpus_n is None:
            match = "no rows in corpus"
        elif ledger_n is None:
            match = "no ledger row"
        else:
            match = "true" if corpus_n == ledger_n else "false"
        lines.append(
            f"| {key} | {corpus_n if corpus_n is not None else '—'} "
            f"| {ledger_n if ledger_n is not None else '—'} | {match} |")
    total22 = ledger["global_ledger_22"]["total"]
    lines.append(
        f"| **Total** | {summary['proposed_ids']} | {total22} | "
        f"{'true' if summary['proposed_ids'] == total22 else 'false'} |")
    lines.append("")
    lines.append("## Per-area sequence ledger")
    lines.append("")
    lines.append("| area | count | min | max | contiguous | gaps |")
    lines.append("|---|---|---|---|---|---|")
    for area in ledger["areas"]:
        gaps = ("; ".join(f"{run[0]:03d}..{run[-1]:03d}"
                            for run in area["gaps"]) or "—")
        lines.append(
            f"| {area['area']} | {area['count']} | {area['min_seq']:03d} "
            f"| {area['max_seq']:03d} | {str(area['contiguous']).lower()} "
            f"| {gaps} |"
        )
    lines.append("")
    lines.append(
        "Deterministic output: byte-stable for a given corpus and "
        "docs/specs registry state; no timestamps. Regenerate with "
        "`python3 scripts/audit_governance.py --design <DIR>` after any "
        "DESIGN requirement-row change (AVUI-D-21.10; AGT-032)."
    )
    lines.append("")
    return "\n".join(lines)


def audit_design(design_dir: Path,
                exceptions_path: Path) -> tuple[dict[str, Any], str]:
    findings: list[Finding] = []
    if not design_dir.is_dir():
        raise SystemExit(f"DESIGN directory not found: {design_dir}")
    parts = parse_design_set(design_dir, findings)
    spec_findings: list[Finding] = []
    governance, ratified = load_spec_governance(spec_findings)
    rows = parse_design_rows(parts, findings)
    check_design_ids(rows, governance, findings)
    check_design_fields(rows, governance, ratified, findings)
    keyword_stats = check_design_keywords(parts, findings)
    ledger22, total22, claimed_areas = parse_global_ledger(parts, findings)
    check_design_ledger(rows, ledger22, total22, ratified, findings)
    t055 = check_test055(parts, rows, findings)
    rules = load_exceptions(exceptions_path, findings,
                           missing_code="D-EXC-001",
                           missing_file=exceptions_path.name)
    stale_count, findings = apply_exceptions(findings, rules,
                                             exceptions_path.name,
                                             stale_code="D-EXC-001")
    ledger = build_design_ledger(design_dir, parts, rows, governance, findings,
                               rules, keyword_stats, ledger22, total22,
                               claimed_areas, t055, stale_count)
    return ledger, render_design_summary(ledger)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def audit(specs_dir: Path, exceptions_path: Path) -> tuple[dict[str, Any], str]:
    findings: list[Finding] = []
    if not specs_dir.is_dir():
        raise SystemExit(f"specs directory not found: {specs_dir}")
    docs = parse_master_set(specs_dir, findings)
    masked = {d.name: mask_fenced_blocks(
        (specs_dir / d.name).read_text(encoding="utf-8").splitlines()
    ) for d in docs}
    parse_control_blocks(docs, masked, findings)
    check_doc_fields(docs, findings)
    doc00 = next(d for d in docs if d.name == FILE_00)
    governance = parse_governance(doc00, masked[FILE_00], findings)
    requirements, matrix_rows = parse_requirement_rows(docs, masked, findings)
    corpus = Corpus(files=docs, governance=governance,
                    requirements=requirements, matrix_rows=matrix_rows)
    check_ids(requirements, governance, [], findings)
    check_fields(requirements, governance, findings)
    check_matrix(requirements, matrix_rows, findings)
    caption_count, ref_count, _ = check_table_refs(docs, masked, findings)
    keyword_stats = check_keywords(docs, masked, findings)
    affected_checked = check_affected_ids(
        docs, {r.ident for r in requirements}, findings)
    rules = load_exceptions(exceptions_path, findings)
    stale_count, findings = apply_exceptions(findings, rules,
                                             exceptions_path.name)
    ledger = build_ledger(corpus, findings, rules, keyword_stats,
                          caption_count, ref_count, stale_count,
                          affected_checked)
    return ledger, render_summary(ledger)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="AVUI mechanical governance and traceability auditor",
    )
    parser.add_argument("--specs", type=Path, default=DEFAULT_SPECS,
                        help="specification master-set directory")
    parser.add_argument("--design", type=Path, default=None, metavar="DIR",
                        help="audit the DESIGN authoring corpus at DIR "
                             "instead of the docs/specs master set")
    parser.add_argument("--exceptions", type=Path, default=None,
                        help="accepted-exceptions data file (default: "
                             "scripts/governance_audit_exceptions.json; "
                             "scripts/design_audit_exceptions.json with "
                             "--design)")
    parser.add_argument("--design-exceptions", type=Path, default=None,
                        help="accepted-exceptions data file for DESIGN mode "
                             "(default: scripts/design_audit_exceptions"
                             ".json)")
    parser.add_argument("--output-json", type=Path, default=None,
                        help="machine-readable ledger output path "
                             "(default: docs/audit/requirement-ledger.json; "
                             "docs/audit/design-requirement-ledger.json "
                             "with --design)")
    parser.add_argument("--output-summary", type=Path, default=None,
                        help="human-readable summary output path "
                             "(default: docs/audit/governance-summary.md; "
                             "docs/audit/design-governance-summary.md "
                             "with --design)")
    parser.add_argument("--no-write", action="store_true",
                        help="do not write outputs; audit only")
    parser.add_argument("--quiet", action="store_true",
                        help="print nothing on success")
    args = parser.parse_args(argv)

    if args.design is not None:
        exceptions = (args.design_exceptions or args.exceptions
                      or DEFAULT_DESIGN_EXCEPTIONS)
        output_json = args.output_json or DEFAULT_DESIGN_LEDGER
        output_summary = args.output_summary or DEFAULT_DESIGN_SUMMARY
        ledger, summary = audit_design(args.design, exceptions)
        mode = "design"
    else:
        exceptions = args.exceptions or DEFAULT_EXCEPTIONS
        output_json = args.output_json or DEFAULT_LEDGER
        output_summary = args.output_summary or DEFAULT_SUMMARY
        ledger, summary = audit(args.specs, exceptions)
        mode = "default"

    result = ledger["summary"]["result"]
    if not args.no_write:
        output_json.parent.mkdir(parents=True, exist_ok=True)
        output_summary.parent.mkdir(parents=True, exist_ok=True)
        output_json.write_text(
            json.dumps(ledger, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        output_summary.write_text(summary, encoding="utf-8")
    uncovered_list = uncovered_in(ledger, include_routed=mode != "design")
    prefix = ("design governance audit" if mode == "design"
              else "governance audit")
    if result == "pass":
        if not args.quiet:
            if mode == "design":
                print(f"design governance audit: PASS "
                      f"({ledger['summary']['proposed_ids']} proposed "
                      "IDs, "
                      f"{ledger['summary']['findings_total']} findings, "
                      f"{ledger['summary']['accepted_findings']} accepted "
                      "by explicit exceptions, "
                      f"{ledger['summary']['routed_to_author']} routed "
                      "to authors)")
            else:
                print(f"governance audit: PASS "
                      f"({ledger['summary']['requirements']} "
                      "requirements, "
                      f"{ledger['summary']['findings_total']} findings, "
                      f"{ledger['summary']['accepted_findings']} accepted "
                      "by explicit exceptions)")
        return 0
    print(f"{prefix}: FAIL "
          f"({ledger['summary']['findings_uncovered']} uncovered "
          f"finding(s), {ledger['summary']['stale_exceptions']} stale "
          "exception(s))",
          file=sys.stderr)
    for finding in uncovered_list[:40]:
        location = f"{finding['file']}:{finding['line']}"
        ident = f" {finding['id']}" if finding["id"] else ""
        print(f"  {finding['code']}{ident} {location}: {finding['message']}",
              file=sys.stderr)
    if len(uncovered_list) > 40:
        print(f"  … and {len(uncovered_list) - 40} more", file=sys.stderr)
    return 2


def uncovered_in(ledger: dict[str, Any],
                 include_routed: bool = True) -> list[dict[str, Any]]:
    return [
        f for f in ledger["findings"]
        if f["accepted_by"] is None
        and (include_routed or f.get("severity") != "routed")
    ]


if __name__ == "__main__":
    sys.exit(main())
