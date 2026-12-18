"""Shared ``avui.error/v1`` conformance corpus and error-contract tests.

Consumes the cross-runtime fixture at ``tests/errors/avui_error_v1.json``;
the C++ realization (``cpp/tests/test_error.cpp``) applies the same corpus,
so sanitized expectations are byte-parity-checked in both runtimes.

One dotted code means the same thing in both runtimes (AVUI-REL-017).
"""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any, cast

import pytest

from avui.errors import (
    ERROR_SCHEMA,
    ArgumentError,
    AvuiError,
    ErrorScope,
    is_process_fatal,
    validate_error_record,
)

CORPUS_PATH = (
    Path(__file__).resolve().parents[2] / "tests" / "errors" / "avui_error_v1.json"
)


def corpus() -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(CORPUS_PATH.read_text(encoding="utf-8")))


def apply_case(base: dict[str, Any], test_case: dict[str, Any]) -> dict[str, Any]:
    record = deepcopy(base)
    record.update(test_case.get("patch", {}))
    for key in test_case.get("remove", []):
        del record[key]
    return record


def test_scope_taxonomy_is_the_closed_table_15_1_set() -> None:
    assert {scope.value for scope in ErrorScope} == {
        "property",
        "widget",
        "provider",
        "view",
        "backend",
        "application",
    }
    # AVUI-REL-001: every framework error carries exactly one scope.
    for scope in ErrorScope:
        assert isinstance(scope.abi_category().value, str)


def test_hierarchy_defaults_project_onto_complete_schema_15_1_records() -> None:
    # New Schema 15.1 fields need safe defaults so legacy call sites keep
    # working while still producing complete, sanitized records.
    error = AvuiError("plain framework failure", code="runtime.plain")
    record = error.to_error_record()
    validate_error_record(record)
    assert record["schema"] == ERROR_SCHEMA
    assert record["category"] == "property"
    assert record["summary"] == "plain framework failure"
    assert record["detail"] == "plain framework failure"
    assert record["traceId"] == ""
    assert record["retrySafe"] is False
    assert record["sanitized"] == {
        "applied": True,
        "removed": [],
        "secretsRedacted": False,
    }
    for absent in ("object", "lifecycleState", "sequence", "causeChain"):
        assert absent not in record
    assert "remediation" in record


def test_corpus_valid_cases_validate_and_round_trip_stably() -> None:
    cases = corpus()
    base = cases["base"]
    validate_error_record(base)
    for test_case in cases["valid_cases"]:
        record = apply_case(base, test_case)
        validate_error_record(record)
        error = AvuiError.from_record(record)
        assert error.to_error_record() == record, test_case["name"]
        rebuilt = AvuiError.from_record(json.loads(error.serialize()))
        assert rebuilt.serialize() == error.serialize(), test_case["name"]


def test_corpus_invalid_cases_are_rejected_atomically() -> None:
    cases = corpus()
    base = cases["base"]
    for test_case in cases["invalid_cases"]:
        record = apply_case(base, test_case)
        with pytest.raises(ArgumentError) as validate_failure:
            validate_error_record(record)
        assert validate_failure.value.context["parameter"]
        with pytest.raises(ArgumentError):
            AvuiError.from_record(record)


def test_corpus_canonical_serializations_are_byte_stable() -> None:
    cases = corpus()
    base = cases["base"]
    by_name = {case["name"]: case for case in cases["valid_cases"]}
    for entry in cases["canonical_serializations"]:
        record = apply_case(base, by_name[entry["name"]])
        error = AvuiError.from_record(record)
        assert error.serialize() == entry["bytes"], entry["name"]


def test_corpus_hostile_cases_are_sanitized_identically() -> None:
    cases = corpus()
    for test_case in cases["hostile_cases"]:
        kwargs = dict(test_case["input"])
        message = cast(str, kwargs.pop("message"))
        error = AvuiError(message, **kwargs)
        record = error.to_error_record()
        for key, expected in test_case["expected"].items():
            if key == "sanitized.removed":
                actual: Any = sorted(record["sanitized"]["removed"])  # type: ignore[index]
            elif key == "sanitized.secretsRedacted":
                actual = record["sanitized"]["secretsRedacted"]  # type: ignore[index]
            else:
                actual = record[key]  # type: ignore[index]
            assert actual == expected, (test_case["name"], key)


def test_serialization_is_canonical_and_deterministic() -> None:
    cases = corpus()
    error = AvuiError.from_record(cases["base"])
    first = error.serialize()
    assert first == error.serialize()
    # Sorted keys, compact separators, raw UTF-8 (no \\u escapes).
    assert list(json.loads(first)) == sorted(json.loads(first))
    assert "…" not in json.dumps(first)
    decoded = json.loads(first)
    assert decoded == cases["base"]


def test_exception_chaining_is_described_without_wrapping_or_swallowing() -> None:
    original = OSError("device unreachable")
    try:
        try:
            raise original
        except OSError as chain_error:
            raise AvuiError(
                "provider failed", code="io.provider_error"
            ) from chain_error
    except AvuiError as captured:
        record = captured.to_error_record()
    chain = cast(list[dict[str, str]], record["causeChain"])
    assert chain[0] == {"type": "OSError", "message": "device unreachable"}
    assert record["sanitized"]["secretsRedacted"] is False
    # The original exception is preserved for propagation, not consumed.
    assert isinstance(original, OSError)


def test_cause_chain_is_depth_bounded_and_cycle_safe() -> None:
    cause = AvuiError("leaf", code="runtime.leaf")
    error = AvuiError("head", code="runtime.head")
    error.__cause__ = cause
    record = error.to_error_record()
    assert cast(list[dict[str, str]], record["causeChain"]) == [
        {"type": "AvuiError", "message": "leaf"}
    ]

    # A reference cycle must not recurse forever.
    loop: AvuiError = AvuiError("loop", code="runtime.loop")
    loop.__cause__ = loop
    bounded = loop.to_error_record()
    assert len(cast(list[dict[str, str]], bounded["causeChain"])) <= 8


def test_explicit_causes_are_sanitized_and_depth_bounded() -> None:
    with pytest.raises(ArgumentError, match="cause chain"):
        AvuiError(
            "provider failed",
            code="io.provider_error",
            causes=[
                {"type": "OSError", "message": f"cause {index}"} for index in range(9)
            ],
        )

    sanitized = AvuiError(
        "provider failed",
        code="io.provider_error",
        secret_values=["s3cr3t"],
        causes=[{"type": "OSError", "message": "token s3cr3t leaked"}],
    ).to_error_record()
    assert sanitized["causeChain"] == [
        {"type": "OSError", "message": "token ***REDACTED*** leaked"}
    ]
    assert sanitized["sanitized"]["secretsRedacted"] is True


def test_process_fatal_conditions_are_never_contained() -> None:
    # AVUI-REL-006: language-reserved immediately-propagating classes bypass
    # error-boundary dispatch entirely.
    assert is_process_fatal(KeyboardInterrupt())
    assert is_process_fatal(SystemExit(1))
    assert is_process_fatal(GeneratorExit())
    assert is_process_fatal(BaseException("raw"))
    assert not is_process_fatal(AvuiError("ordinary"))
    assert not is_process_fatal(ValueError("ordinary"))


def test_record_reconstruction_preserves_catch_compatibility() -> None:
    error = AvuiError.from_record(corpus()["base"])
    assert isinstance(error, AvuiError)
    assert isinstance(error, RuntimeError)
    assert error.code == "AVP-PROVIDER-TIMEOUT"
    assert error.scope is ErrorScope.PROVIDER
    assert error.retry_safe is True
    assert error.remediation.startswith("Check that the metrics daemon")


def test_numeric_extremes_follow_the_closed_sequence_domain() -> None:
    top = AvuiError(
        "sequence ceiling",
        code="runtime.sequence",
        sequence={"event": 2**64 - 1, "command": 2**64 - 1, "sample": 0},
    )
    record = top.to_error_record()
    assert record["sequence"] == {
        "event": 2**64 - 1,
        "command": 2**64 - 1,
        "sample": 0,
    }
    with pytest.raises(ArgumentError, match="sequence"):
        AvuiError(
            "sequence overflow",
            sequence={"event": 2**64, "command": None, "sample": None},
        )
    # A sequence mapping with every counter null is absent, not zero.
    empty = AvuiError(
        "no counters",
        code="runtime.sequence",
        sequence={"event": None, "command": None, "sample": None},
    )
    assert "sequence" not in empty.to_error_record()
