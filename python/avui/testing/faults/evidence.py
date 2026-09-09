"""Bounded evidence containers for the fault-injection harness.

A scenario records checks (``id``/``description``/``threshold``/``observed``/
``passed``), bounded events, counters, and resource observations. Nothing
unbounded is ever retained: event lists are truncated at the declared bound
and the truncation is counted.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

MAX_EVENTS_PER_SCENARIO = 256
MAX_EVENT_DETAIL_CHARS = 256


@dataclass(slots=True)
class Check:
    id: str
    description: str
    threshold: str
    observed: Any
    passed: bool

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "description": self.description,
            "threshold": self.threshold,
            "observed": self.observed,
            "passed": self.passed,
        }


@dataclass(slots=True)
class ScenarioEvidence:
    """Everything one fault scenario contributes to the result document."""

    scenario: str
    title: str
    checks: list[Check] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    events_overflow: int = 0
    counters: dict[str, Any] = field(default_factory=dict)
    resources_before: dict[str, Any] = field(default_factory=dict)
    resources_after: dict[str, Any] = field(default_factory=dict)
    duration_s: float = 0.0

    def event(self, name: str, **details: Any) -> None:
        if len(self.events) >= MAX_EVENTS_PER_SCENARIO:
            self.events_overflow += 1
            return
        entry: dict[str, Any] = {"event": name}
        for key, value in details.items():
            entry[key] = str(value)[:MAX_EVENT_DETAIL_CHARS]
        self.events.append(entry)

    def check(
        self,
        identifier: str,
        description: str,
        threshold: str,
        observed: Any,
        passed: bool,
    ) -> None:
        self.checks.append(
            Check(
                id=identifier,
                description=description,
                threshold=threshold,
                observed=observed,
                passed=bool(passed),
            )
        )

    @property
    def failed_check_ids(self) -> list[str]:
        return [check.id for check in self.checks if not check.passed]

    @property
    def verdict(self) -> str:
        return "pass" if self.checks and not self.failed_check_ids else "fail"

    def to_json(self) -> dict[str, Any]:
        return {
            "scenario": self.scenario,
            "title": self.title,
            "verdict": self.verdict,
            "duration_s": round(self.duration_s, 3),
            "events": list(self.events),
            "events_overflow": self.events_overflow,
            "counters": dict(self.counters),
            "resources_before": dict(self.resources_before),
            "resources_after": dict(self.resources_after),
            "checks": [check.to_json() for check in self.checks],
            "verdict_failures": self.failed_check_ids,
        }


__all__ = ["Check", "MAX_EVENTS_PER_SCENARIO", "ScenarioEvidence"]
