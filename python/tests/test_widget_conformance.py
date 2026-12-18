"""Custom-widget conformance kit (AVUI-WID-035) — focused tests.

The kit itself lives in :mod:`avui.testing.widget_conformance`; these tests
pin the canonical result document, the shared cross-runtime check catalog at
``tests/widget/widget_conformance_checks.json`` (consumed byte-stable by the
native suite), and the failure containment of the check runner.

Purity checks pin paint-twice-identical and measure (AVUI-STA-005).
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

from avui.testing.widget_conformance import (
    SCHEMA_ID,
    ConformanceFailure,
    _Checks,
    canonical_result_json,
    check_catalog,
    load_shared_catalog,
    run_widget_conformance,
    validate_result,
)

ROOT = Path(__file__).parents[2]
SHARED_CATALOG = ROOT / "tests" / "widget" / "widget_conformance_checks.json"


def test_full_fixture_passes_and_result_is_valid() -> None:
    result = run_widget_conformance()
    assert result.passed, [(c.id, c.detail) for c in result.checks if not c.passed]
    assert result.failed_ids == ()
    assert result.runtime == "python"
    assert result.widget_type == "Conformance-spark"
    document = result.to_json()
    assert validate_result(document) == []
    assert document["status"] == "pass"
    assert document["passed"] == len(document["checks"])
    assert [check["id"] for check in document["checks"]] == [
        check_id for check_id, _description in check_catalog()
    ]


def test_result_document_is_canonical_and_deterministic() -> None:
    first = canonical_result_json(run_widget_conformance().to_json())
    second = canonical_result_json(run_widget_conformance().to_json())
    assert first == second
    # Canonical form: sorted keys, no insignificant whitespace.
    assert first == json.dumps(
        json.loads(first),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
        allow_nan=False,
    )
    assert validate_result(json.loads(first)) == []


def test_check_catalog_matches_shared_cross_runtime_fixture() -> None:
    shared = load_shared_catalog(SHARED_CATALOG)
    assert shared == check_catalog()
    # The shared fixture is canonical JSON with the kit's schema id.
    document = json.loads(SHARED_CATALOG.read_text(encoding="utf-8"))
    assert document["schema"] == SCHEMA_ID
    assert document == json.loads(
        json.dumps(document, sort_keys=True, separators=(",", ":"))
    )


def test_one_command_emits_canonical_machine_readable_result() -> None:
    python_root = ROOT / "python"
    completed = subprocess.run(
        [sys.executable, "-m", "avui.testing.widget_conformance", "--quiet"],
        check=False,
        capture_output=True,
        text=True,
        cwd=python_root,
    )
    assert completed.returncode == 0, completed.stderr
    document = json.loads(completed.stdout)
    assert document["schema"] == SCHEMA_ID
    assert document["status"] == "pass"
    assert validate_result(document) == []
    # The command's result is byte-identical to an in-process run.
    assert completed.stdout.strip() == canonical_result_json(
        run_widget_conformance().to_json()
    )


def test_result_document_option_writes_canonical_file(tmp_path: Path) -> None:
    python_root = ROOT / "python"
    target = tmp_path / "result.json"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "avui.testing.widget_conformance",
            "--quiet",
            "--result",
            str(target),
        ],
        check=False,
        capture_output=True,
        text=True,
        cwd=python_root,
    )
    assert completed.returncode == 0, completed.stderr
    payload = target.read_text(encoding="utf-8")
    assert payload.endswith("\n")
    assert validate_result(json.loads(payload)) == []
    assert completed.stdout == ""


def test_result_shape_validation_rejects_malformed_documents() -> None:
    assert validate_result([]) == ["document: expected object"]
    document = run_widget_conformance().to_json()
    broken = dict(document, schema="avui.other/v1")
    assert "schema: expected 'avui.widget-conformance/v1'" in validate_result(broken)
    broken = dict(document, unexpected=1)
    failures = validate_result(broken)
    assert any("unknown top-level fields" in failure for failure in failures)
    broken = dict(document, status="maybe")
    assert "status: expected 'pass' or 'fail'" in validate_result(broken)
    broken = dict(document, checks=[])
    assert "checks: expected a non-empty array" in validate_result(broken)
    broken = dict(document, checks=[{"id": "x"}])
    assert any("missing" in failure for failure in validate_result(broken))


def test_check_runner_contains_failures_without_arbitrary_text() -> None:
    checks = _Checks()

    def failing() -> str:
        raise ConformanceFailure("expected clause did not hold")

    def unexpected() -> str:
        raise RuntimeError("boom: secret detail")

    checks.attempt("registry.schema-metadata", failing)
    checks.attempt("registry.construction", unexpected)
    checks.attempt("identity.stable-address-tags", lambda: "ok")
    finished = {check.id: check for check in checks.finish()}
    assert not finished["registry.schema-metadata"].passed
    assert finished["registry.schema-metadata"].detail == (
        "expected clause did not hold"
    )
    assert not finished["registry.construction"].passed
    # Arbitrary exception text is not retained — only the class name.
    assert finished["registry.construction"].detail == "unexpected RuntimeError"
    assert finished["identity.stable-address-tags"].passed
    assert finished["identity.stable-address-tags"].detail == "ok"
