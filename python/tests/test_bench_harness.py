"""Local benchmark harness contract (AVUI-PERF-006, AVUI-TEST-038/039/040).

Covers the result-document shape, canonical serialization, bounded store
retention, deterministic statistics, the run loop's warmup/run protocol, and
the exact environment block.
"""

from __future__ import annotations

import json

import pytest

from avui.errors import ValidationError
from avui.testing.bench import (
    SCHEMA_ID,
    canonical_result_json,
    collect_environment,
    run_case,
    summarize,
    validate_result,
)
from avui.testing.bench.cases import build_python_cases
from avui.testing.bench.result import schema_json
from avui.testing.bench.store import ResultStore


def _document() -> dict[str, object]:
    return {
        "schema": SCHEMA_ID,
        "benchmark": "unit.case",
        "runtime": "python",
        "mode": "developer",
        "profile": "headless-deterministic",
        "unit": "s/op",
        "ops_per_sample": 1,
        "runs": 30,
        "requirement_ids": ["AVUI-PERF-006"],
        "dataset": {"size": 1},
        "threshold": {
            "p95_s": 0.01,
            "status": "provisional",
            "basis": "provisional: test budget",
        },
        "gate": False,
        "statistics": {
            "count": 30,
            "warmup_discarded": 5,
            "p50_s": 0.001,
            "p95_s": 0.002,
            "mean_s": 0.0011,
            "min_s": 0.0009,
            "max_s": 0.002,
            "stdev_s": 0.0002,
        },
        "verdict": "pass",
        "verdict_failures": [],
        "environment": collect_environment(
            runtime={"kind": "python", "version": "test"}
        ),
        "rationale": "harness self-test",
    }


def test_valid_document_round_trips_and_validates_clean() -> None:
    document = _document()
    assert validate_result(document) == []
    text = canonical_result_json(document)
    assert json.loads(text) == document
    assert canonical_result_json(json.loads(text)) == text


def test_schema_document_matches_closed_fields() -> None:
    schema = json.loads(schema_json())
    assert schema["$id"] == SCHEMA_ID
    document = _document()
    for field in schema["required"]:
        assert field in document
    assert "comparison" not in document  # additive-optional


def test_validate_rejects_unknown_missing_and_gate_records() -> None:
    document = _document()
    document["unexpected"] = 1
    problems = validate_result(document)
    assert any("unknown top-level fields" in problem for problem in problems)
    del document["unexpected"]

    document = _document()
    del document["threshold"]
    assert any("missing top-level fields" in problem for problem in
               validate_result(document))

    document = _document()
    document["gate"] = True
    assert any("never gates" in problem for problem in validate_result(document))

    document = _document()
    document["threshold"]["status"] = "gate"  # type: ignore[index]
    assert any("provisional" in problem for problem in validate_result(document))

    with pytest.raises(ValidationError):
        canonical_result_json(["not", "an", "object"])  # type: ignore[arg-type]


def test_summarize_is_exact_nearest_rank_over_sorted_samples() -> None:
    samples = [0.005, 0.001, 0.003, 0.002, 0.004] * 6  # 30 samples
    statistics = summarize(samples, warmup_discarded=5)
    assert statistics["count"] == 30
    assert statistics["warmup_discarded"] == 5
    assert statistics["min_s"] == 0.001
    assert statistics["max_s"] == 0.005
    # Nearest-rank p50 of 30 samples: rank 15 -> sorted[14]; p95: rank 29.
    ordered = sorted(samples)
    assert statistics["p50_s"] == ordered[14]
    assert statistics["p95_s"] == ordered[28]
    assert summarize(samples, warmup_discarded=5) == statistics


def test_collect_environment_is_bounded_and_exact() -> None:
    environment = collect_environment(
        runtime={"kind": "python", "version": "test"},
        commit=("deadbeef", True),
        timestamp_utc="2026-01-01T00:00:00Z",
    )
    assert environment["commit"] == "deadbeef"
    assert environment["commit_dirty"] is True
    assert environment["generated_utc"] == "2026-01-01T00:00:00Z"
    assert environment["terminal_profile"] == "headless"
    assert set(environment["host"]) == {
        "hostname",
        "machine",
        "cpu_model",
        "cpu_count",
        "kernel",
        "ram_total",
    }
    text = canonical_result_json({"environment": environment})
    for value in json.loads(text)["environment"]["host"].values():
        assert len(str(value)) <= 256


def test_store_writes_canonical_records_and_prunes_to_retention() -> None:
    store = ResultStore("/tmp/q4-bench-store-test", keep=3)
    for index in range(5):
        document = _document()
        document["benchmark"] = f"unit.case{index}"
        store.write(document)
    records = store.records()
    assert len(records) == 3
    assert "unit.case2" in records[0].name
    assert "unit.case4" in records[-1].name
    payload = records[-1].read_text(encoding="utf-8")
    assert payload.endswith("\n")
    assert json.loads(payload)["benchmark"] == "unit.case4"
    for record in records:
        record.unlink()


# Covers AVUI-PERF-005: threshold breaches fail the local perf gate.
def test_run_case_discards_warmup_and_flags_threshold_failures() -> None:
    from avui.testing.bench.runner import BenchmarkCase

    calls = {"count": 0}

    def sample() -> float:
        calls["count"] += 1
        return 0.000004

    case = BenchmarkCase(
        identifier="unit.run",
        title="run-loop self test",
        requirement_ids=("AVUI-PERF-006",),
        unit="s/op",
        ops_per_sample=4,
        sample=sample,
        threshold_p95_s=0.0000001,
        threshold_basis="provisional: intentionally unreachable",
        rationale="harness self-test",
        dataset={"calls": "bounded"},
    )
    document = run_case(case, runtime="python", runs=30, warmup=7)
    assert calls["count"] == 37
    assert document["statistics"]["warmup_discarded"] == 7
    assert document["statistics"]["p50_s"] == 0.000001
    assert document["verdict"] == "fail"
    assert document["verdict_failures"]
    assert validate_result(document) == []


def test_python_cases_carry_requirements_thresholds_and_datasets() -> None:
    cases = build_python_cases()
    identifiers = {case.identifier for case in cases}
    assert len(identifiers) == len(cases)
    for case in cases:
        assert case.requirement_ids
        assert all(
            requirement.startswith("AVUI-") for requirement in case.requirement_ids
        )
        assert case.threshold_p95_s > 0
        assert case.threshold_basis.startswith("provisional:")
        assert case.rationale
        assert case.dataset
        assert case.mode in ("normative", "developer")


def test_cheap_python_cases_sample_successfully() -> None:
    cases = {case.identifier: case for case in build_python_cases()}
    for identifier in (
        "py.layout.nested.10x20",
        "py.control.envelope.roundtrip",
        "py.virtualization.window.100k",
    ):
        sample = cases[identifier].sample()
        assert sample > 0.0, identifier
