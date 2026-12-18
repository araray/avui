"""Focused AC-21 qualification test for the Python migrate adapter (M3).

Runs the neutral scenario runner (avui.migration_scenarios) with the
in-process Python adapter executor over the M0 corpus, including the
headless render-golden equivalence check, and pins the machine-readable
qualification result against the frozen document at
tests/migration/qualification/avui.ac21-results-python.v1.json.

The AC-21 definition is the AVUI-TEST-057 live case: one scenario
definition runs in both runtimes (the native executor mirrors it in
cpp/tests/config/test_migration_qualification.cpp) over the shared M0
corpus, with canonical results pinned byte-for-byte.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from avui.config.construction import load_fully_validated_app
from avui.config.plain_render import render_plain_frame
from avui.migration_scenarios import (
    RESULTS_SCHEMA,
    python_executor,
    run_ac21_qualification,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CORPUS_DIR = REPO_ROOT / "tests" / "migration"
FROZEN_RESULTS = (
    REPO_ROOT / "tests" / "cli" / "avui.ac21-results-python.v1.json"
)


def _render_checker(published: Path) -> dict[str, object] | None:
    """Headless render equivalence against the corpus golden (80x24)."""

    golden = CORPUS_DIR / "render" / "avui2_all_components.80x24.txt"
    if "avui2_all_components" not in published.name:
        return None
    loaded = load_fully_validated_app(published)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    from avui.geometry import Size

    frame = render_plain_frame(
        loaded.plan,
        loaded.source.document,
        published,
        force_ascii=True,
        viewport=Size(80, 24),
    )
    expected = golden.read_text(encoding="utf-8").removesuffix("\n")
    return {
        "golden": str(golden.relative_to(REPO_ROOT)),
        "terminal": "80x24",
        "match": frame == expected,
    }


def test_ac21_qualification_python_matches_frozen_results() -> None:
    results = run_ac21_qualification(
        python_executor,
        corpus_dir=CORPUS_DIR,
        executor_name="python",
        render_checker=_render_checker,
    )
    assert results["schema"] == RESULTS_SCHEMA
    assert results["qualified"] is True
    frozen: dict[str, Any] = json.loads(FROZEN_RESULTS.read_text(encoding="utf-8"))
    assert results == frozen, "live qualification diverged from frozen results"


def test_frozen_results_cover_every_corpus_fixture_and_no_clobber_case() -> None:
    manifest = json.loads(
        (CORPUS_DIR / "avui.migration-corpus.v1.json").read_text(encoding="utf-8")
    )
    frozen = json.loads(FROZEN_RESULTS.read_text(encoding="utf-8"))
    assert [record["fixture"] for record in frozen["fixture_results"]] == [
        entry["id"] for entry in manifest["fixtures"]
    ]
    assert [record["id"] for record in frozen["no_clobber_results"]] == [
        case["id"] for case in manifest["no_clobber_cases"]
    ]
