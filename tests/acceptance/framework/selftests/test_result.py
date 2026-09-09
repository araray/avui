"""Self-tests for result documents: canonical JSON, integrity, closed shape."""

from __future__ import annotations

import json

import pytest

from framework.errors import ResultError
from framework.examples import example_environment
from framework.result import (
    SCHEMA_ID,
    canonical_result_json,
    finalize_result,
    first_difference_path,
    result_digest,
    schema_document,
    validate_result,
    verify_result_integrity,
    write_result,
)


@pytest.fixture
def passing_record() -> dict:
    return finalize_result(
        {
            "schema": SCHEMA_ID,
            "implementation": "python",
            "status": "pass",
            "skip_reason": None,
            "failure": None,
            "quarantine": None,
            "provisional": False,
            "commit": "367d75c",
            "steps": [],
            "first_difference": None,
            "artifacts": [],
            "environment": example_environment(),
            "scenario": {
                "id": "AC-RESULT-PROBE",
                "title": "result probe",
                "family": "framework-demo",
                "requirements": ["AVUI-TEST-032"],
                "profile": "TP-HEADLESS-80x24",
            },
        }
    )


def test_canonical_json_is_sorted_compact_and_stable(passing_record):
    first = canonical_result_json(passing_record)
    second = canonical_result_json(passing_record)
    assert first == second
    assert first == json.dumps(
        passing_record,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
        allow_nan=False,
    )
    assert first.startswith('{"artifacts":[]')
    assert "\n" not in first


def test_integrity_covers_canonical_content_and_detects_tampering(passing_record):
    assert verify_result_integrity(passing_record) is True
    stamped = passing_record["integrity"]
    assert stamped["digest"] == result_digest(passing_record)
    tampered = dict(passing_record)
    tampered["provisional"] = True
    assert verify_result_integrity(tampered) is False
    with pytest.raises(ResultError):
        verify_result_integrity({"schema": SCHEMA_ID})


def test_first_difference_path_finds_the_first_divergence():
    expected = {"a": [1, {"b": 2}], "c": "x"}
    observed = {"a": [1, {"b": 3}], "c": "x"}
    assert first_difference_path(expected, observed) == "a[1].b"
    assert first_difference_path(expected, expected) is None
    assert first_difference_path({"a": 1}, {"a": 1, "b": 2}) == "b"
    assert first_difference_path([1, 2], [1, 2, 3]) == "[2]"
    assert first_difference_path("x", "y") == "$"


def test_validate_result_rejects_malformed_records(passing_record):
    assert validate_result(passing_record) == []

    mutated = dict(passing_record)
    mutated["status"] = "green"
    assert "status: expected one of ('pass', 'fail', 'skip', 'quarantined')" in validate_result(mutated)

    mutated = dict(passing_record)
    mutated["surprise"] = 1
    assert "document: unknown top-level fields ['surprise']" in validate_result(mutated)

    mutated = dict(passing_record)
    mutated["status"] = "skip"
    mutated["skip_reason"] = "because"
    assert "skip_reason: expected one of ('cancelled', 'missing-implementation', 'unsupported-capability')" in validate_result(mutated)

    mutated = dict(passing_record)
    mutated["status"] = "quarantined"
    mutated["quarantine"] = {"defect": None, "expires_milestone": "M6", "reason": "pass"}
    failures = validate_result(mutated)
    assert "quarantine.reason: expected one of ('nondeterministic-failure',)" in failures
    assert "quarantine.defect: expected bounded non-empty string" in failures

    mutated = dict(passing_record)
    mutated["integrity"] = {"algorithm": "sha256", "digest": "nope", "scope": "x"}
    assert "integrity.digest: expected a sha256: prefixed digest" in validate_result(mutated)


def test_validate_result_requires_exact_requirement_ids():
    scenario = {
        "id": "AC-DEMO",
        "title": "t",
        "family": "f",
        "profile": "TP-HEADLESS-80x24",
        "requirements": ["AVUI-TEST-032"],
    }
    document = finalize_result(
        {
            "schema": SCHEMA_ID,
            "implementation": "python",
            "status": "pass",
            "skip_reason": None,
            "failure": None,
            "quarantine": None,
            "provisional": False,
            "commit": None,
            "steps": [],
            "first_difference": None,
            "artifacts": [],
            "scenario": scenario,
            "environment": example_environment(),
        }
    )
    assert validate_result(document) == []
    broken = dict(document)
    broken["scenario"] = {**scenario, "requirements": ["REQUIREMENT-ONE"]}
    assert any(
        "expected an exact requirement ID" in failure for failure in validate_result(broken)
    )


def test_write_result_emits_canonical_bytes(passing_record, tmp_path):
    target = write_result(passing_record, tmp_path / "result.json")
    payload = target.read_text(encoding="utf-8")
    assert payload == canonical_result_json(passing_record) + "\n"


def test_schema_document_is_draft_2020_12_with_environment_defs():
    schema = schema_document()
    assert schema["$id"] == SCHEMA_ID
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert "environment" in schema["$defs"]
    required = schema["properties"]["environment"]["$ref"]
    assert required == "#/$defs/environment"
