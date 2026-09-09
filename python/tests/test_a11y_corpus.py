"""B06 A0 shared accessibility / semantic conformance corpus (AVUI-A11Y-001..007).

The corpus itself lives implementation-neutral at ``tests/a11y/corpus`` and is
shared with the native driver (``tests/a11y/cpp_corpus_driver.cpp``). These
tests pin the corpus's structural contract and run the Python runtime
conformance driver. Genuine runtime deviations are reported as validator
findings (never silently normalized); the set of documented findings expected
at this commit is asserted below so any semantic regression or A1 remediation
changes this test explicitly.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).parents[2]
sys.path.insert(0, str(ROOT / "tests" / "a11y"))

from validate_corpus import RESULT_SCHEMA, run_validation  # noqa: E402

CORPUS = ROOT / "tests" / "a11y" / "corpus"

# Findings documented for A1 (accessibility remediation) at this commit. Each
# entry is (kind, case, path). New findings must fail the corpus; removing one
# of these through remediation must update this tuple in the same commit.
DOCUMENTED_FINDINGS: tuple[tuple[str, str, str], ...] = (
    ("missing-field", "core/text-view-content-value", "value"),
    ("mismatch", "core/text-view-content-value", "value"),
    ("missing-field", "core/frame-title-name", "name"),
    ("mismatch", "core/frame-title-name", "name"),
    ("mismatch", "shell/status-bar-fields", "children"),
    ("mismatch", "collections/table-grid", "children[2].name"),
    ("mismatch", "collections/table-grid", "children[3].name"),
    ("mismatch", "collections/table-row-coordinates", "children[1].table.rowIndex"),
    ("mismatch", "collections/table-row-coordinates", "children[1].table.rowCount"),
)


def _document() -> dict[str, object]:
    report = run_validation(CORPUS, runtime="python")
    document = report.to_json()
    assert document["errors"] == [], document["errors"]
    return document


def test_corpus_is_structurally_valid_and_complete() -> None:
    report = run_validation(CORPUS, runtime="python")
    document = report.to_json()
    assert document["schema"] == RESULT_SCHEMA
    assert document["errors"] == [], document["errors"]
    kinds = {check["kind"] for check in document["checks"]}
    assert {"semantic", "keyboard", "keyboard-modal", "profiles", "control"} <= kinds
    # AC-10 foundations: the ladder, markers, reduced motion, and invariance.
    profile_ids = {
        check["id"]
        for check in document["checks"]
        if check["kind"] == "profiles" and check["passed"]
    }
    assert {
        "profiles/presentation-markers",
        "profiles/reduced-motion",
        "profiles/ac10-ladder",
    } <= profile_ids


def test_python_runtime_conformance_matches_documented_findings() -> None:
    document = _document()
    observed = {
        (finding["kind"], finding["case"], finding["path"])
        for finding in document["findings"]
    }
    expected = set(DOCUMENTED_FINDINGS)
    assert observed == expected, (
        f"undocumented: {sorted(observed - expected)}; "
        f"resolved: {sorted(expected - observed)}"
    )


def test_python_control_envelope_serves_semantic_tree() -> None:
    document = _document()
    control = {
        check["id"]: check["passed"]
        for check in document["checks"]
        if check["kind"] == "control"
    }
    assert control.get("control/tree-read-granted") is True
    assert control.get("control/tree-read-denied") is True


def test_corpus_files_are_bounded_and_ascii() -> None:
    files = sorted(CORPUS.rglob("*.json"))
    assert files
    for path in files:
        document = json.loads(path.read_text(encoding="utf-8"))
        text = json.dumps(document, ensure_ascii=True)
        assert text.isascii(), path
        assert len(text) < 256 * 1024, path
