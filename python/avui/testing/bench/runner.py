"""Benchmark case model and run loop.

One case measures an exactly-described workload: ``sample()`` returns the
wall-time seconds for ``ops_per_sample`` operations; the runner discards the
configured warmup, retains at least :data:`MIN_RUNS` samples (AVUI-TEST-039's
30-run protocol), normalizes every sample to seconds per operation, and
publishes p50/p95 against a threshold that is always labeled ``provisional``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .environment import collect_environment
from .stats import summarize

MIN_RUNS = 30
MIN_WARMUP = 5


@dataclass(frozen=True)
class BenchmarkCase:
    """One bounded, exactly-described benchmark workload."""

    identifier: str
    title: str
    requirement_ids: tuple[str, ...]
    unit: str
    ops_per_sample: int
    sample: Callable[[], float]
    threshold_p95_s: float
    threshold_basis: str
    rationale: str
    dataset: Mapping[str, Any] = field(default_factory=dict)
    mode: str = "developer"
    baseline_identifier: str | None = None

    def __post_init__(self) -> None:
        if not self.identifier:
            raise ValueError("benchmark case requires an identifier")
        if not self.requirement_ids:
            raise ValueError(
                f"benchmark case {self.identifier!r} requires requirement IDs"
            )
        if self.ops_per_sample < 1:
            raise ValueError(
                f"benchmark case {self.identifier!r} requires >=1 op per sample"
            )
        if self.threshold_p95_s <= 0:
            raise ValueError(
                f"benchmark case {self.identifier!r} requires a positive threshold"
            )
        if self.mode not in ("normative", "developer"):
            raise ValueError(
                f"benchmark case {self.identifier!r} has an unknown mode"
            )


def run_case(
    case: BenchmarkCase,
    *,
    runtime: str,
    runs: int = MIN_RUNS,
    warmup: int = MIN_WARMUP,
    commit: tuple[str, bool] | None = None,
) -> dict[str, Any]:
    """Run one case; return its validated-shape result document."""

    if runs < MIN_RUNS:
        raise ValueError(f"benchmark runs must be >= {MIN_RUNS} (AVUI-TEST-039)")
    if warmup < 0:
        raise ValueError("benchmark warmup must be non-negative")
    for _ in range(warmup):
        case.sample()
    samples = [
        elapsed / case.ops_per_sample for elapsed in
        (case.sample() for _ in range(runs))
    ]
    statistics = summarize(samples, warmup_discarded=warmup)
    failures: list[str] = []
    p95 = float(statistics["p95_s"])
    if p95 > case.threshold_p95_s:
        failures.append(
            f"p95 {p95:.9f}s exceeds the provisional ceiling "
            f"{case.threshold_p95_s:.9f}s"
        )
    document: dict[str, Any] = {
        "schema": "avui.bench-result/v1",
        "benchmark": case.identifier,
        "runtime": runtime,
        "mode": case.mode,
        "profile": "headless-deterministic",
        "unit": case.unit,
        "ops_per_sample": case.ops_per_sample,
        "runs": runs,
        "requirement_ids": list(case.requirement_ids),
        "dataset": dict(case.dataset),
        "threshold": {
            "p95_s": case.threshold_p95_s,
            "status": "provisional",
            "basis": case.threshold_basis,
        },
        "gate": False,
        "statistics": statistics,
        "verdict": "fail" if failures else "pass",
        "verdict_failures": failures,
        "environment": collect_environment(
            runtime=_runtime_identity(runtime), commit=commit
        ),
        "rationale": case.rationale,
    }
    if case.baseline_identifier is not None:
        document["comparison"] = {
            "baseline_identifier": case.baseline_identifier,
        }
    return document


def _runtime_identity(runtime: str) -> dict[str, str]:
    if runtime == "python":
        import platform

        return {
            "kind": "python",
            "implementation": platform.python_implementation(),
            "version": platform.python_version(),
            "flags": "interpreted",
        }
    return {"kind": "cpp"}


__all__ = ["MIN_RUNS", "MIN_WARMUP", "BenchmarkCase", "run_case"]
