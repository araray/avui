"""Contract tests for scripts/i18n_lint.py (AVUI-I18N-001/002): catalog
completeness sweeps, marker-call extraction, and the forbidden
cross-boundary string-composition review.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO_ROOT / "scripts" / "i18n_lint.py"
_DATA_DIR = _REPO_ROOT / "tests" / "i18n"
_RESOURCES_DIR = _REPO_ROOT / "resources" / "i18n"
_CANONICAL_ENGLISH = _RESOURCES_DIR / "avui.catalog.en.v1.json"
_LINT_DIR = _DATA_DIR / "lint"

_SPEC = importlib.util.spec_from_file_location("i18n_lint", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
i18n_lint = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(i18n_lint)


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_catalog_lint_passes_the_canonical_set() -> None:
    assert (
        i18n_lint.lint_catalog(
            [_CANONICAL_ENGLISH, _DATA_DIR / "catalogs" / "fr.json"]
        )
        == []
    )


def test_catalog_lint_reports_missing_and_divergent_messages() -> None:
    findings = i18n_lint.lint_catalog(
        [
            _CANONICAL_ENGLISH,
            _LINT_DIR / "catalogs" / "fr_broken.json",
        ]
    )
    missing = [f for f in findings if "'cli.command.failed' missing" in f]
    divergent = [f for f in findings if "placeholder signature" in f]
    assert missing, findings
    assert divergent, findings


def test_catalog_lint_rejects_invalid_documents(tmp_path: Path) -> None:
    broken = tmp_path / "broken.json"
    broken.write_text("{ not json", encoding="utf-8")
    findings = i18n_lint.lint_catalog([_CANONICAL_ENGLISH, broken])
    assert any("invalid catalog" in finding for finding in findings)


def test_catalog_lint_reports_schema_violations(tmp_path: Path) -> None:
    document: dict[str, Any] = json.loads(_CANONICAL_ENGLISH.read_text("utf-8"))
    document["version"] = "not-semver"
    path = tmp_path / "bad_version.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    findings = i18n_lint.lint_catalog([path])
    assert findings
    # Schema validation fires in addition to the loader grammar check.
    assert any("schema violation" in finding for finding in findings)


def test_extract_lint_flags_unknown_ids_only() -> None:
    clean = _LINT_DIR / "extract_clean.py"
    broken = _LINT_DIR / "extract_bad.py"
    assert (
        i18n_lint.lint_extract([clean], _CANONICAL_ENGLISH, ["translate"]) == []
    )
    findings = i18n_lint.lint_extract([broken], _CANONICAL_ENGLISH, ["translate"])
    assert any("core.task.complet" in finding for finding in findings)


@pytest.mark.parametrize(
    "fixture",
    ["composition_bad.py", "composition_bad.cpp"],
)
def test_composition_lint_rejects_fragment_assembly(fixture: str) -> None:
    findings = i18n_lint.lint_composition([_LINT_DIR / fixture])
    assert findings
    assert any("concatenat" in finding or "assembled" in finding for finding in findings)


def test_composition_lint_passes_clean_sources() -> None:
    assert (
        i18n_lint.lint_composition([_LINT_DIR / "composition_clean.py"]) == []
    )


@pytest.mark.parametrize(
    "command",
    [
        ["catalog", str(_CANONICAL_ENGLISH), str(_DATA_DIR / "catalogs" / "fr.json")],
        ["composition", str(_LINT_DIR / "composition_clean.py")],
        [
            "extract",
            str(_CANONICAL_ENGLISH),
            "--markers",
            "translate",
            str(_LINT_DIR / "extract_clean.py"),
        ],
    ],
)
def test_cli_exit_codes(command: list[str]) -> None:
    assert _run(*command).returncode == 0
    failure = _run("composition", str(_LINT_DIR / "composition_bad.py"))
    assert failure.returncode == 1
    assert "i18n-composition-" in failure.stdout


def test_cli_flags_broken_catalog_set() -> None:
    completed = _run(
        "catalog",
        str(_CANONICAL_ENGLISH),
        str(_LINT_DIR / "catalogs" / "fr_broken.json"),
    )
    assert completed.returncode == 1
    assert "missing" in completed.stdout
