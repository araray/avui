"""Self-tests for the committed schema copies and example records."""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema

from framework.examples import (
    example_environment,
    example_fail_record,
    example_pass_record,
)
from framework.result import (
    SCHEMA_ID,
    canonical_result_json,
    schema_json,
    validate_result,
    verify_result_integrity,
)

ROOT = Path(__file__).resolve().parents[4]
SCHEMA_COPIES = (
    ROOT / "schemas" / "avui.acceptance-result.v1.schema.json",
    ROOT / "python" / "avui" / "schemas" / "avui.acceptance-result.v1.schema.json",
)
EXAMPLE_RECORDS = (
    ROOT / "tests" / "acceptance" / "examples" / "AC-LOCAL-EXAMPLE-PASS.result.json",
    ROOT / "tests" / "acceptance" / "examples" / "AC-LOCAL-EXAMPLE-FAIL.result.json",
)


def test_committed_schema_copies_match_the_generated_schema():
    generated = schema_json()
    for copy in SCHEMA_COPIES:
        assert copy.is_file(), copy
        assert copy.read_text("utf-8") == generated


def test_example_records_match_a_fresh_deterministic_run():
    expected = [
        canonical_result_json(example_pass_record()) + "\n",
        canonical_result_json(example_fail_record()) + "\n",
    ]
    for path, payload in zip(EXAMPLE_RECORDS, expected, strict=True):
        assert path.is_file(), path
        assert path.read_text("utf-8") == payload


def test_example_records_validate_against_the_committed_schema():
    schema = json.loads(SCHEMA_COPIES[0].read_text("utf-8"))
    validator = jsonschema.Draft202012Validator(schema)
    for path in EXAMPLE_RECORDS:
        record = json.loads(path.read_text("utf-8"))
        assert record["schema"] == SCHEMA_ID
        assert validate_result(record) == []
        assert verify_result_integrity(record) is True
        assert list(validator.iter_errors(record)) == []


def test_example_environment_is_complete_and_stable():
    first = example_environment()
    second = example_environment()
    assert first == second
    shell = {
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
        "environment": first,
        "scenario": {
            "id": "AC-LOCAL-EXAMPLE-PASS",
            "title": "probe",
            "family": "framework-demo",
            "requirements": ["AVUI-TEST-032"],
            "profile": "TP-HEADLESS-80x24",
        },
        "integrity": {
            "algorithm": "sha256",
            "digest": "sha256:" + "0" * 64,
            "scope": "shell probe",
        },
    }
    assert validate_result(shell) == []
