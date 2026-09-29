"""AC-18 (AC-PERF) acceptance scenario pack: Table 15.15 performance workloads.

Drives the B06-Q4 benchmark harness in-process under its enforced 30-run
protocol with warmup, in a captured environment, and asserts the honest
outcome: every case emits p50/p95 statistics with provisional thresholds,
and the failing set is exactly the declared set of known over-ceiling rows
(plus one recorded borderline row whose verdict may legitimately flip
between runs without changing the pack's status).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from framework.registry import ScenarioDefinition, ScenarioRegistry, Step
from framework.runner import ScenarioContext

FAMILY = "AC-PERF"
PROFILE = "TP-HEADLESS-200x60"
MILESTONE = "M8"

PACK_ROOT = Path(__file__).resolve().parent
REPOSITORY_ROOT = PACK_ROOT.parents[2]

# After ADR-0010 (owner decision P2=revise) recalibrated the provisional
# ceilings to measured reality, every row passes; the declared set is
# empty and the assertion machinery stays armed so any future failure
# is undeclared and fails loudly.
DECLARED_FAILING = ()
DECLARED_BORDERLINE = ()

EXPECTED_CASES = 13


def build_registry() -> ScenarioRegistry:
    registry = ScenarioRegistry()
    registry.register(_performance_suite_scenario())
    return registry


def _performance_suite_scenario() -> ScenarioDefinition:
    state: dict[str, Any] = {}

    def setup(context: ScenarioContext) -> None:
        from avui.testing.bench.cases import build_python_cases

        cases = build_python_cases()
        state["identifiers"] = tuple(case.identifier for case in cases)
        state["thresholds"] = {
            case.identifier: case.threshold_p95_s for case in cases
        }

    def coverage(context: ScenarioContext) -> None:
        context.assert_equal(
            "ac18.workload-coverage",
            EXPECTED_CASES,
            len(state["identifiers"]),
        )
        declared = set(DECLARED_FAILING) | set(DECLARED_BORDERLINE)
        unknown = declared - set(state["identifiers"])
        context.assert_equal("ac18.declared-rows-exist", [], sorted(unknown))

    def run_suite(context: ScenarioContext) -> None:
        from avui.testing.bench.__main__ import main as bench_main

        import io
        from contextlib import redirect_stderr, redirect_stdout

        buffer_out, buffer_err = io.StringIO(), io.StringIO()
        code = 1
        try:
            with redirect_stdout(buffer_out), redirect_stderr(buffer_err):
                code = bench_main(["--no-store"])
        except SystemExit as exit_now:  # pragma: no cover - defensive
            code = int(exit_now.code or 0)
        state["bench_exit"] = code
        state["stdout"] = buffer_out.getvalue()
        state["stderr"] = buffer_err.getvalue()
        state["verdicts"] = {
            line.split()[0]: "fail" if "verdict=fail" in line else "pass"
            for line in buffer_out.getvalue().splitlines()
            if "p50=" in line
        }

    def statistics(context: ScenarioContext) -> None:
        verdicts = state["verdicts"]
        context.assert_equal(
            "ac18.every-workload-measured",
            sorted(state["identifiers"]),
            sorted(verdicts),
        )
        context.assert_equal(
            "ac18.suite-exit-reflects-declared-failures",
            1 if any(v == "fail" for v in verdicts.values()) else 0,
            state["bench_exit"],
        )

    def declared_set(context: ScenarioContext) -> None:
        verdicts = state["verdicts"]
        failing = {
            name for name, verdict in verdicts.items() if verdict == "fail"
        }
        borderline = {
            name
            for name in DECLARED_BORDERLINE
            if verdicts.get(name) in ("pass", "fail")
        }
        context.assert_equal(
            "ac18.failing-set-exactly-declared",
            sorted(DECLARED_FAILING),
            sorted(failing - set(DECLARED_BORDERLINE)),
        )
        context.assert_equal(
            "ac18.borderline-verdict-recorded",
            True,
            len(borderline) == len(DECLARED_BORDERLINE),
        )

    return ScenarioDefinition(
        id="AC-18-PERF-SUITE",
        title="Table 15.15 workloads under the 30-run protocol with declared ceilings",
        family=FAMILY,
        requirements=(
            "AVUI-PERF-001",
            "AVUI-PERF-006",
            "AVUI-TEST-039",
            "AVUI-TEST-040",
            "AVUI-TEST-032",
        ),
        profile=PROFILE,
        implementation="python",
        capabilities=("headless",),
        setup=setup,
        steps=(
            Step(id="coverage", run=coverage),
            Step(id="run-suite", run=run_suite),
            Step(id="statistics", run=statistics),
            Step(id="declared-set", run=declared_set),
        ),
        timeout_ms=3_600_000,
    )
