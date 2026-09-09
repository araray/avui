"""Suite runner for the local fault-injection harness.

The runner executes selected scenarios in declared order, enforces the
per-scenario wall-clock budget, contains ordinary scenario failures as
failed verdicts, and assembles one machine-readable ``avui.fault-result/v1``
document. Process-fatal exceptions still propagate untouched.

This is local acceptance evidence, not production code and not a CI job;
importing this module has no side effects.
"""

from __future__ import annotations

import asyncio
import sys
import time
from collections.abc import Callable, Sequence
from typing import Any

from avui.errors import ArgumentError, LifecycleError, is_process_fatal
from avui.testing.soak.resources import process_environment

from .config import FaultConfig
from .evidence import ScenarioEvidence
from .scenarios import SCENARIO_IDS, SCENARIO_REGISTRY

SCHEMA_ID = "avui.fault-result/v1"

MONOTONIC = Callable[[], float]


def _round(value: float, digits: int = 3) -> float:
    rounded = round(float(value), digits)
    return 0.0 if rounded == 0.0 else rounded


class FaultSuite:
    """Own one local fault-injection suite run."""

    def __init__(
        self,
        config: FaultConfig,
        *,
        monotonic: MONOTONIC = time.monotonic,
    ) -> None:
        if not isinstance(config, FaultConfig):
            raise ArgumentError(
                "fault suite requires a FaultConfig",
                parameter="config",
                source="avui.testing.faults.FaultSuite",
                context={"actual_type": type(config).__name__},
            )
        if not callable(monotonic):
            raise ArgumentError(
                "fault suite monotonic source must be callable",
                parameter="monotonic",
                source="avui.testing.faults.FaultSuite",
            )
        self._config = config
        self._monotonic = monotonic
        self._started_monotonic: float | None = None

    # ------------------------------------------------------------------
    # Execution

    async def run(self, selected: Sequence[str] | None = None) -> dict[str, Any]:
        """Run the selected scenarios and return the result document."""

        if self._started_monotonic is not None:
            raise LifecycleError(
                "fault suite has already been executed",
                code="testing.faults_already_run",
                context={"mode": self._config.mode},
                remediation="Create a new FaultSuite for another run.",
            )
        self._started_monotonic = self._monotonic()
        chosen = self._resolve_selection(selected)
        budget = self._config.scenario_budget_s

        scenario_documents: list[dict[str, Any]] = []
        scenario_durations: list[float] = []
        for scenario_id, title, function in SCENARIO_REGISTRY:
            if scenario_id not in chosen:
                continue
            scenario_documents.append(
                await self._run_scenario(scenario_id, title, function, budget)
            )
            scenario_durations.append(scenario_documents[-1]["duration_s"])

        suite_verdict = (
            "pass"
            if scenario_documents
            and all(document["verdict"] == "pass" for document in scenario_documents)
            else "fail"
        )
        return {
            "schema": SCHEMA_ID,
            "mode": self._config.mode,
            "verdict": suite_verdict,
            "duration_s": _round(self._monotonic() - self._started_monotonic),
            "environment": self._environment(),
            "config": self._config.to_json(),
            "scenarios": scenario_documents,
            "scenario_max_duration_s": (
                _round(max(scenario_durations)) if scenario_durations else 0.0
            ),
            "checks": self._suite_checks(scenario_documents),
            "verdict_failures": [
                failure
                for document in scenario_documents
                for failure in document["verdict_failures"]
            ],
        }

    def _resolve_selection(self, selected: Sequence[str] | None) -> set[str]:
        if selected is None:
            return set(SCENARIO_IDS)
        unknown = sorted(set(selected) - set(SCENARIO_IDS))
        if unknown:
            raise ArgumentError(
                "fault suite selection names an unknown scenario",
                parameter="selected",
                source="avui.testing.faults.FaultSuite.run",
                context={"unknown": unknown[:16], "known": list(SCENARIO_IDS)},
            )
        if not selected:
            raise ArgumentError(
                "fault suite selection is empty",
                parameter="selected",
                source="avui.testing.faults.FaultSuite.run",
            )
        return set(selected)

    async def _run_scenario(
        self,
        scenario_id: str,
        title: str,
        function: Callable[[FaultConfig], Any],
        budget_s: float,
    ) -> dict[str, Any]:
        started = self._monotonic()
        try:
            evidence: ScenarioEvidence = await asyncio.wait_for(
                function(self._config), timeout=budget_s
            )
            document = evidence.to_json()
        except asyncio.CancelledError:
            raise
        except BaseException as error:  # noqa: BLE001 - contained per scenario
            if is_process_fatal(error):
                raise
            document = ScenarioEvidence(scenario_id, title).to_json()
            document["events"].append(
                {
                    "event": "scenario_error",
                    "error": type(error).__name__,
                    "detail": str(error)[:256],
                }
            )
            document["checks"] = [
                {
                    "id": f"{scenario_id}-scenario-error",
                    "description": "scenario completed without unexpected exceptions",
                    "threshold": "no unexpected exception",
                    "observed": f"{type(error).__name__}: {str(error)[:160]}",
                    "passed": False,
                }
            ]
            document["verdict_failures"] = [f"{scenario_id}-scenario-error"]
            document["verdict"] = "fail"
        document["duration_s"] = _round(self._monotonic() - started)
        if document["duration_s"] > budget_s:
            document["events"].append(
                {"event": "scenario_over_budget", "budget_s": budget_s}
            )
        return document

    # ------------------------------------------------------------------
    # Evidence assembly

    def _environment(self) -> dict[str, Any]:
        environment: dict[str, Any] = {
            **process_environment(),
            "platform": sys.platform,
            "python_version": sys.version.split()[0],
        }
        return environment

    def _suite_checks(
        self, scenario_documents: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        return [
            {
                "id": "suite-scenarios-executed",
                "description": "at least one scenario executed to a verdict",
                "threshold": ">= 1 scenario",
                "observed": len(scenario_documents),
                "passed": bool(scenario_documents),
            },
            {
                "id": "suite-scenario-budget",
                "description": (
                    "every scenario stayed within its declared wall-clock budget"
                ),
                "threshold": f"max <= {self._config.scenario_budget_s} s",
                "observed": _round(
                    max(
                        (document["duration_s"] for document in scenario_documents),
                        default=0.0,
                    )
                ),
                "passed": all(
                    document["duration_s"] <= self._config.scenario_budget_s
                    for document in scenario_documents
                ),
            },
        ]


__all__ = ["SCHEMA_ID", "FaultSuite"]
