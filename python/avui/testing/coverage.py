"""Mechanical requirement-coverage report (AVUI-TEST-053).

The report maps every canonical requirement ID to the test sources and
evidence artifacts that cover it and flags orphans both ways: canonical
IDs with no covering test or artifact, and test sources citing no
requirement ID. Coverage evidence comes only from the test tree and the
machine-readable evidence map — never from the progress matrix's own
prose claims — so a coverage gap on a Done row fails the check loudly
instead of being silently accepted. The report is canonical JSON,
regenerable byte-for-byte, and is published with the progress-matrix
regeneration in the same change set (AVUI-TEST-020/025).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from avui.errors import AvuiError, ValidationError

SCHEMA_ID = "avui.coverage-report/v1"
GENERATED_BY = "avui.testing.coverage"

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_MATRIX = REPO_ROOT / "docs" / "progress_matrix.md"
DEFAULT_EVIDENCE_MAP = REPO_ROOT / "docs" / "audit" / "requirement-evidence-map.json"
DEFAULT_LEDGER = REPO_ROOT / "docs" / "audit" / "requirement-ledger.json"
DEFAULT_TEST_TREES = (
    REPO_ROOT / "python" / "tests",
    REPO_ROOT / "cpp" / "tests",
)

EXIT_PASS = 0
EXIT_GAPS = 1
EXIT_USAGE = 2

ID_RE = re.compile(r"AVUI-([A-Z][A-Z0-9]{1,4})-(\d{3})")
_TERM_RE = re.compile(
    r"(?:AVUI-)?[A-Z][A-Z0-9]{1,4}-"
    r"\d{3}(?:…\d{3})?(?:/\d{3}(?:…\d{3})?)*"
)

STATUSES = frozenset({
    "done",
    "partial",
    "active",
    "not started",
    "reconciliation required",
    "deferred / optional",
    "deferred",
    "n/a",
})
DONE = "Done"
N_A = "N/A"

GAP_CHECK = "COV-GAP-001"

_MAX_CITED_FILES = 4096
_MAX_UNCITED_TESTS = 4096


class CoverageError(AvuiError, ValueError):
    """The coverage inputs or report document are structurally invalid."""


@dataclass(frozen=True, slots=True)
class MatrixRow:
    expression: str
    ids: tuple[str, ...]
    cpp_status: str
    python_status: str
    line: int

    @property
    def done(self) -> bool:
        return self.cpp_status == DONE or self.python_status == DONE

    @property
    def specific(self) -> bool:
        """A single-ID row states one requirement's status exactly."""
        return len(self.ids) == 1 and self.expression == self.ids[0]


@dataclass(frozen=True, slots=True)
class TestScan:
    root: str
    files: tuple[str, ...]
    citations: dict[str, tuple[str, ...]] = field(default_factory=dict)
    uncited_tests: tuple[str, ...] = ()

    @property
    def cited_ids(self) -> set[str]:
        return set(self.citations)


def _split_code_aware(line: str) -> list[str]:
    """Split a table row, treating ``|`` inside backticks as literal.

    Progress-matrix evidence cells embed raw pipes both inside inline code
    and in plain prose (for example ``Dialog|Overlay``); overflow cells
    are re-joined by the caller.
    """

    body = line.strip()[1:-1]
    cells: list[str] = []
    current: list[str] = []
    in_code = False
    index = 0
    while index < len(body):
        char = body[index]
        if char == "`":
            in_code = not in_code
            current.append(char)
            index += 1
            continue
        if char == "\\" and index + 1 < len(body) and body[index + 1] == "|":
            current.append("|")
            index += 2
            continue
        if char == "|" and not in_code:
            cells.append("".join(current).strip())
            current = []
            index += 1
            continue
        current.append(char)
        index += 1
    cells.append("".join(current).strip())
    return cells


def expand_ids(expression: str) -> tuple[str, ...]:
    """Expand one progress-matrix ID cell into canonical IDs.

    Accepted grammar (as used by ``docs/progress_matrix.md``): terms
    separated by ``,`` or ``+``; a term carries an area either fully
    qualified (``AVUI-TEST-001``), area-qualified (``PORT-010``), or
    bare numbers continuing the previous area (``009…011``); items
    inside a term are slash-separated singles or ``…`` ranges.
    """

    ids: list[str] = []
    area: str | None = None
    for term in (t.strip() for t in re.split(r",|\+", expression)):
        if not term:
            continue
        full = re.fullmatch(r"AVUI-([A-Z][A-Z0-9]{1,4})-(.+)", term)
        if full is not None:
            area, rest = full.group(1), full.group(2)
        else:
            bare = re.fullmatch(r"([A-Z][A-Z0-9]{1,4})-(.+)", term)
            if bare is not None:
                area, rest = bare.group(1), bare.group(2)
            else:
                if area is None:
                    raise CoverageError(
                        f"ID expression {expression!r} continues an area "
                        "before naming one"
                    )
                rest = term
        assert area is not None
        for item in rest.split("/"):
            if "…" in item:
                first, _, last = item.partition("…")
                if not (first.isdigit() and last.isdigit()):
                    raise CoverageError(
                        f"ID expression {expression!r} has a malformed "
                        f"range item {item!r}"
                    )
                ids.extend(
                    f"AVUI-{area}-{n:03d}"
                    for n in range(int(first), int(last) + 1)
                )
            elif item.isdigit():
                ids.append(f"AVUI-{area}-{int(item):03d}")
            else:
                raise CoverageError(
                    f"ID expression {expression!r} has a malformed "
                    f"item {item!r}"
                )
    if not ids:
        raise CoverageError(f"ID expression {expression!r} expands to nothing")
    return tuple(ids)


def parse_progress_matrix(text: str) -> tuple[list[MatrixRow], list[str]]:
    """Parse requirement rows out of the progress matrix.

    Returns the parsed rows and visible parse issues for rows whose first
    cell is AVUI-shaped but whose cells do not form a valid requirement
    row (unknown status spellings, malformed ID expressions).
    """

    rows: list[MatrixRow] = []
    issues: list[str] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.startswith("| AVUI"):
            continue
        cells = _split_code_aware(line)
        if len(cells) < 5:
            issues.append(f"line {lineno}: row has fewer than 5 cells")
            continue
        if not _TERM_RE.match(cells[0]):
            issues.append(f"line {lineno}: ID cell {cells[0]!r} is malformed")
            continue
        cpp_status = cells[2]
        python_status = cells[3]
        if (
            cpp_status.lower() not in STATUSES
            or python_status.lower() not in STATUSES
        ):
            issues.append(
                f"line {lineno}: row {cells[0]!r} carries unrecognized "
                f"status columns {cpp_status!r}/{python_status!r}"
            )
            continue
        try:
            ids = expand_ids(cells[0])
        except CoverageError as error:
            issues.append(f"line {lineno}: {error}")
            continue
        rows.append(
            MatrixRow(
                expression=cells[0],
                ids=ids,
                cpp_status=cpp_status,
                python_status=python_status,
                line=lineno,
            )
        )
    if not rows:
        raise CoverageError("progress matrix carries no requirement rows")
    return rows, issues


def _normalize_status(cell: str) -> str:
    """Map a status cell onto its canonical legend spelling."""

    lowered = cell.lower()
    if lowered == "deferred":
        return "Deferred / optional"
    if lowered == "n/a":
        return N_A
    for canonical in ("Done", "Partial", "Active", "Not started"):
        if lowered == canonical.lower():
            return canonical
    if lowered == "reconciliation required":
        return "Reconciliation required"
    return "Deferred / optional" if lowered == "deferred / optional" else cell


@dataclass(frozen=True, slots=True)
class MatrixStatus:
    cpp: str
    python: str
    rows: tuple[str, ...]

    @property
    def done(self) -> bool:
        return self.cpp == DONE or self.python == DONE


def resolve_statuses(
    rows: list[MatrixRow],
) -> tuple[dict[str, MatrixStatus], list[str]]:
    """Resolve per-ID statuses, honoring specific rows over grouped rows.

    A row expanding to exactly one ID states that requirement's status
    exactly, so it overrides any grouped row that also claims the ID;
    disagreements are flagged. Grouped-row disagreements resolve to the
    most specific (fewest IDs, then lowest line) claim.
    """

    claims: dict[str, list[MatrixRow]] = {}
    for row in rows:
        for ident in row.ids:
            claims.setdefault(ident, []).append(row)
    statuses: dict[str, MatrixStatus] = {}
    conflicts: list[str] = []
    for ident, claimants in claims.items():
        ordered = sorted(claimants, key=lambda r: (not r.specific, len(r.ids), r.line))
        chosen = ordered[0]
        pair = (
            _normalize_status(chosen.cpp_status),
            _normalize_status(chosen.python_status),
        )
        for other in ordered[1:]:
            other_pair = (
                _normalize_status(other.cpp_status),
                _normalize_status(other.python_status),
            )
            if other_pair != pair:
                conflicts.append(
                    f"{ident}: rows {chosen.expression!r} and "
                    f"{other.expression!r} disagree on status "
                    f"({pair[0]}/{pair[1]} vs "
                    f"{other_pair[0]}/{other_pair[1]})"
                )
        statuses[ident] = MatrixStatus(pair[0], pair[1], tuple(
            row.expression for row in sorted(claimants, key=lambda r: r.line)
        ))
    return statuses, sorted(conflicts)


def scan_test_tree(root: str | Path) -> TestScan:
    """Scan one test tree for requirement-ID citations.

    Python test roots contribute ``test_*.py`` files; C++ test roots
    contribute ``test_*`` sources. Cited paths are reported relative to
    the given root and prefixed with it, so citations read like
    ``python/tests/test_bench_harness.py``.
    """

    base = Path(root)
    if not base.is_dir():
        raise CoverageError(f"test tree {root!r} is not a directory")
    try:
        label_root = base.relative_to(REPO_ROOT)
    except ValueError:
        label_root = base
    if base.suffix == ".py" or base.name.startswith("test_"):
        suffixes: tuple[str, ...] = ("py",)
    else:
        suffixes = ("cpp", "cc", "cxx", "hpp", "h", "py")
    files: list[Path] = []
    for suffix in suffixes:
        files.extend(
            path
            for path in sorted(base.rglob(f"test_*.{suffix}"))
            if "__pycache__" not in path.parts
        )
    citations: dict[str, set[str]] = {}
    uncited: list[str] = []
    for path in sorted(set(files)):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as error:
            raise CoverageError(
                f"cannot read test source {path}: {error}"
            ) from error
        label = f"{label_root.as_posix().rstrip('/')}/{path.relative_to(base).as_posix()}"
        cited = set(ID_RE.findall(text))
        cited = {f"AVUI-{area}-{seq}" for area, seq in cited}
        if not cited:
            uncited.append(label)
            continue
        for ident in sorted(cited):
            if len(citations.setdefault(ident, set())) < _MAX_CITED_FILES:
                citations[ident].add(label)
    return TestScan(
        root=label_root.as_posix().rstrip("/"),
        files=tuple(sorted({f"{label_root.as_posix().rstrip('/')}/{p.relative_to(base).as_posix()}" for p in files})),
        citations={k: tuple(sorted(v)) for k, v in sorted(citations.items())},
        uncited_tests=tuple(sorted(uncited)),
    )


def load_canonical_ids(text: str) -> set[str]:
    """Read the ratified requirement ledger's canonical ID set."""

    try:
        document = json.loads(text)
    except (UnicodeError, json.JSONDecodeError) as error:
        raise CoverageError(f"cannot parse requirement ledger: {error}") from error
    if not isinstance(document, dict):
        raise CoverageError("requirement ledger root must be an object")
    requirements = document.get("requirements")
    if not isinstance(requirements, list):
        raise CoverageError("requirement ledger carries no requirements array")
    ids = {
        item["id"]
        for item in requirements
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    if not ids:
        raise CoverageError("requirement ledger carries no canonical IDs")
    return ids


def load_evidence_artifacts(text: str) -> dict[str, tuple[str, ...]]:
    """Fold the evidence map into per-ID artifact citations."""

    try:
        document = json.loads(text)
    except (UnicodeError, json.JSONDecodeError) as error:
        raise CoverageError(f"cannot parse evidence map: {error}") from error
    if not isinstance(document, dict):
        raise CoverageError("evidence map root must be an object")
    records = document.get("records")
    if not isinstance(records, list):
        raise CoverageError("evidence map carries no records array")
    artifacts: dict[str, tuple[str, ...]] = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        ident = record.get("id")
        if not isinstance(ident, str):
            continue
        cited: set[str] = set()
        for key in ("acceptance", "referenceApps", "guides", "adrs"):
            value = record.get(key)
            if isinstance(value, list):
                cited.update(str(item) for item in value if item)
        if cited:
            artifacts[ident] = tuple(sorted(cited))
    return artifacts


def build_report(
    matrix_text: str,
    test_scans: list[TestScan],
    *,
    evidence_text: str | None = None,
    canonical_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Build the canonical ``avui.coverage-report/v1`` document."""

    rows, parse_issues = parse_progress_matrix(matrix_text)
    statuses, conflicts = resolve_statuses(rows)
    if canonical_ids is None:
        canonical_ids = set(statuses)
    else:
        canonical_ids = set(canonical_ids) | set(statuses)
    scans = list(test_scans)
    if not scans:
        raise CoverageError("coverage report requires at least one test tree")

    tests_by_id: dict[str, set[str]] = {}
    uncited_tests: list[str] = []
    scanned_files = 0
    for scan in scans:
        uncited_tests.extend(scan.uncited_tests)
        scanned_files += len(scan.files)
        for ident, files in scan.citations.items():
            tests_by_id.setdefault(ident, set()).update(files)
    artifacts = (
        load_evidence_artifacts(evidence_text) if evidence_text is not None else {}
    )

    matrix_ids = set(statuses)
    unknown_citations = sorted(
        (set(tests_by_id) | set(artifacts)) - canonical_ids
    )
    missing_rows = sorted(canonical_ids - matrix_ids)
    duplicate_ids = sorted(
        ident
        for ident, status in statuses.items()
        if len(set(status.rows)) > 1
    )

    requirements: list[dict[str, Any]] = []
    covered_count = 0
    done_ids: list[str] = []
    done_uncovered: list[str] = []
    uncovered_ids: list[str] = []
    for ident in sorted(canonical_ids):
        status = statuses.get(ident)
        tests = sorted(tests_by_id.get(ident, ()))
        artifact_list = sorted(artifacts.get(ident, ()))
        covered = bool(tests) or bool(artifact_list)
        area = ident.split("-", 2)[1] if ident.count("-") >= 2 else ""
        if covered:
            covered_count += 1
        else:
            uncovered_ids.append(ident)
        done = status is not None and status.done
        entry: dict[str, Any] = {
            "id": ident,
            "area": area,
            "covered": covered,
            "tests": tests,
            "artifacts": artifact_list,
        }
        if status is None:
            entry["matrix_row"] = None
            entry["cpp_status"] = None
            entry["python_status"] = None
            entry["done"] = False
        else:
            entry["matrix_row"] = (
                status.rows[0] if len(status.rows) == 1 else list(status.rows)
            )
            entry["cpp_status"] = status.cpp
            entry["python_status"] = status.python
            entry["done"] = done
        if done:
            done_ids.append(ident)
            if not covered:
                done_uncovered.append(ident)
        if not covered:
            entry["uncovered"] = True
        requirements.append(entry)

    scans_summary = [
        {
            "root": scan.root,
            "test_files": len(scan.files),
            "cited_ids": len(scan.citations),
            "uncited_tests": len(scan.uncited_tests),
        }
        for scan in scans
    ]
    report: dict[str, Any] = {
        "$schema": SCHEMA_ID,
        "generated_by": GENERATED_BY,
        "inputs": {
            "matrix": "docs/progress_matrix.md",
            "test_trees": [scan.root for scan in scans],
            "evidence_map": (
                "docs/audit/requirement-evidence-map.json"
                if evidence_text is not None
                else None
            ),
            "ledger": "docs/audit/requirement-ledger.json"
            if canonical_ids and matrix_ids <= canonical_ids
            else None,
        },
        "matrix": {
            "rows": len(rows),
            "ids": len(matrix_ids),
            "duplicate_ids": duplicate_ids,
            "missing_rows": missing_rows,
            "status_conflicts": conflicts,
            "parse_issues": parse_issues,
        },
        "requirements": requirements,
        "orphans": {
            "uncovered_ids": uncovered_ids,
            "uncited_tests": sorted(uncited_tests),
            "unknown_citations": unknown_citations,
        },
        "summary": {
            "canonical_ids": len(canonical_ids),
            "requirements": len(requirements),
            "covered": covered_count,
            "uncovered": len(uncovered_ids),
            "done_ids": len(done_ids),
            "done_uncovered": len(done_uncovered),
            "test_files": scanned_files,
            "uncited_tests": len(uncited_tests),
            "unknown_citations": len(unknown_citations),
            "scans": scans_summary,
        },
    }
    return report


def check_report(report: dict[str, Any]) -> list[str]:
    """Return the loud failures; a Done-row coverage gap fails here."""

    if not isinstance(report, dict):
        return ["report: expected object"]
    if report.get("$schema") != SCHEMA_ID:
        return [f"report: expected $schema {SCHEMA_ID!r}"]
    failures: list[str] = []
    for entry in report.get("requirements", []):
        if not isinstance(entry, dict) or not entry.get("done"):
            continue
        if not entry.get("covered"):
            row = entry.get("matrix_row")
            failures.append(
                f"{GAP_CHECK}: {entry.get('id')}: Done matrix row "
                f"{row!r} has no covering test or artifact"
            )
    for issue in report.get("matrix", {}).get("parse_issues", []):
        failures.append(f"COV-MATRIX-001: progress matrix: {issue}")
    return failures


def canonical_report_json(report: dict[str, Any]) -> str:
    """Serialize the report canonically (byte-stable regeneration)."""

    if not isinstance(report, dict):
        raise ValidationError(
            "coverage report must be an object",
            code="testing.coverage_report_not_object",
            context={"actual_type": type(report).__name__},
        )
    return (
        json.dumps(
            report,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
        + "\n"
    )


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise CoverageError(f"cannot read {path}: {error}") from error


def build_default_report() -> dict[str, Any]:
    """Build the report from the repository's own governance inputs."""

    scans = [scan_test_tree(root) for root in DEFAULT_TEST_TREES]
    canonical_ids = load_canonical_ids(_read(DEFAULT_LEDGER))
    return build_report(
        _read(DEFAULT_MATRIX),
        scans,
        evidence_text=_read(DEFAULT_EVIDENCE_MAP),
        canonical_ids=canonical_ids,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m avui.testing.coverage",
        description=(
            "Map every canonical requirement ID to its covering tests "
            "and artifacts (AVUI-TEST-053)."
        ),
    )
    parser.add_argument("--matrix", type=Path, default=DEFAULT_MATRIX)
    parser.add_argument(
        "--tests",
        type=Path,
        action="append",
        default=None,
        help="test tree to scan (repeatable; default both runtime suites)",
    )
    parser.add_argument("--evidence-map", type=Path, default=DEFAULT_EVIDENCE_MAP)
    parser.add_argument(
        "--no-evidence-map",
        action="store_true",
        help="build the report without the evidence-map artifact dimension",
    )
    parser.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER)
    parser.add_argument("--stdout", action="store_true")
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument(
        "--check",
        action="store_true",
        help="fail loudly when a Done row lacks coverage (exit 1)",
    )
    args = parser.parse_args(argv)

    try:
        roots = [str(p) for p in (args.tests or DEFAULT_TEST_TREES)]
        scans = [scan_test_tree(root) for root in roots]
        evidence_text = (
            None
            if args.no_evidence_map
            else _read(args.evidence_map)
        )
        ledger_text = _read(args.ledger) if args.ledger.is_file() else None
        report = build_report(
            _read(args.matrix),
            scans,
            evidence_text=evidence_text,
            canonical_ids=(
                load_canonical_ids(ledger_text) if ledger_text else None
            ),
        )
        artifact = canonical_report_json(report)
    except CoverageError as error:
        print(f"coverage: {error}", file=sys.stderr)
        return EXIT_USAGE

    failures = check_report(report)
    if args.stdout or (args.output is None and not args.check):
        sys.stdout.write(artifact)
    if args.output is not None:
        try:
            args.output.write_text(artifact, encoding="utf-8", newline="\n")
        except OSError as error:
            print(f"coverage: cannot write output: {error}", file=sys.stderr)
            return EXIT_USAGE
    if failures:
        for failure in failures:
            print(f"FAIL {failure}", file=sys.stderr)
        summary = report["summary"]
        print(
            f"coverage: {summary['done_uncovered']} of "
            f"{summary['done_ids']} Done-row requirements lack covering "
            "tests or artifacts (AVUI-TEST-053)",
            file=sys.stderr,
        )
        return EXIT_GAPS
    return EXIT_PASS


__all__ = [
    "DEFAULT_EVIDENCE_MAP",
    "DEFAULT_LEDGER",
    "DEFAULT_MATRIX",
    "DEFAULT_TEST_TREES",
    "EXIT_GAPS",
    "EXIT_PASS",
    "EXIT_USAGE",
    "GAP_CHECK",
    "GENERATED_BY",
    "SCHEMA_ID",
    "CoverageError",
    "MatrixRow",
    "MatrixStatus",
    "TestScan",
    "build_default_report",
    "build_report",
    "canonical_report_json",
    "check_report",
    "expand_ids",
    "load_canonical_ids",
    "load_evidence_artifacts",
    "parse_progress_matrix",
    "resolve_statuses",
    "scan_test_tree",
]


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
