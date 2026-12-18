"""Scenario registry: unique IDs, exact requirements, capabilities, quarantine.

The registry is the Table 16.7-style local catalog (AVUI-TEST-033): every
scenario registers a unique ID, the exact requirement IDs it evidences, its
inputs (implementation, terminal profile, capabilities), and its deterministic
steps. Nondeterministic failures are quarantined with a tracked defect and an
expiry milestone (AVUI-TEST-034); an expired quarantine raises instead of
silently retrying the scenario to green.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from .errors import QuarantineExpiredError, RegistrationError
from .identifiers import (
    milestone_order,
    validate_milestone,
    validate_requirement_ids,
    validate_scenario_id,
)
from .result import QUARANTINE_REASONS

SUPPORTED_CAPABILITIES = (
    "display-list-golden",
    "headless",
    "recording",
    "visible-terminal",
    "virtual-time",
)
IMPLEMENTATIONS = ("any", "cpp", "python")
DEFAULT_QUARANTINE_REASON = "nondeterministic-failure"

RunnerCallable = Callable[[Any], None]


@dataclass(frozen=True)
class Step:
    """One deterministic scenario step with a stable ID."""

    id: str
    run: RunnerCallable


@dataclass(frozen=True)
class QuarantineEntry:
    """A tracked quarantine disposition record (AVUI-TEST-034)."""

    defect: str
    reason: str
    expires_milestone: str


@dataclass(frozen=True)
class ScenarioDefinition:
    """The registered contract of one acceptance scenario."""

    id: str
    title: str
    family: str
    requirements: tuple[str, ...]
    profile: str
    implementation: str = "any"
    capabilities: tuple[str, ...] = ()
    setup: RunnerCallable | None = None
    steps: tuple[Step, ...] = ()
    cleanup: RunnerCallable | None = None
    timeout_ms: int = 5_000
    provisional: bool = False

    def validated(self) -> "ScenarioDefinition":
        validate_scenario_id(self.id)
        validate_requirement_ids(self.requirements)
        if not isinstance(self.title, str) or not self.title or len(self.title) > 256:
            raise RegistrationError("scenario title must be bounded non-empty text")
        if not isinstance(self.family, str) or not self.family or len(self.family) > 64:
            raise RegistrationError("scenario family must be bounded non-empty text")
        if not isinstance(self.profile, str) or not self.profile.startswith("TP-"):
            raise RegistrationError(
                "scenario profile must be a TP- prefixed terminal profile ID",
            )
        if self.implementation not in IMPLEMENTATIONS:
            raise RegistrationError(
                f"scenario implementation must be one of {IMPLEMENTATIONS}",
            )
        unknown = [
            capability
            for capability in self.capabilities
            if capability not in SUPPORTED_CAPABILITIES
        ]
        if unknown:
            raise RegistrationError(
                f"unsupported capability {unknown[0]!r}; "
                f"supported capabilities are {SUPPORTED_CAPABILITIES}",
            )
        if len(set(self.capabilities)) != len(self.capabilities):
            raise RegistrationError("scenario capabilities must be unique")
        if not self.steps:
            raise RegistrationError("a scenario must declare at least one step")
        step_ids = [step.id for step in self.steps]
        if len(set(step_ids)) != len(step_ids):
            raise RegistrationError("scenario step IDs must be unique")
        for step in self.steps:
            if not isinstance(step, Step):
                raise RegistrationError("scenario steps must be Step instances")
            if not isinstance(step.id, str) or not step.id or len(step.id) > 64:
                raise RegistrationError("step IDs must be bounded non-empty text")
            if not callable(step.run):
                raise RegistrationError(f"step {step.id!r} must be callable")
        if type(self.timeout_ms) is not int or not 1 <= self.timeout_ms <= 3_600_000:
            raise RegistrationError("scenario timeout_ms must be a bounded integer")
        return self


@dataclass
class ScenarioRegistry:
    """Owns scenario definitions and their quarantine state."""

    _scenarios: dict[str, ScenarioDefinition] = field(default_factory=dict)
    _quarantines: dict[str, QuarantineEntry] = field(default_factory=dict)

    def register(self, definition: ScenarioDefinition) -> ScenarioDefinition:
        validated = definition.validated()
        if validated.id in self._scenarios:
            raise RegistrationError(f"duplicate scenario ID {validated.id!r}")
        self._scenarios[validated.id] = validated
        return validated

    def get(self, scenario_id: str) -> ScenarioDefinition:
        try:
            return self._scenarios[scenario_id]
        except KeyError:
            raise RegistrationError(f"unknown scenario ID {scenario_id!r}") from None

    def scenario_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._scenarios))

    def quarantine(
        self,
        scenario_id: str,
        *,
        defect: str,
        expires_milestone: str,
        reason: str = DEFAULT_QUARANTINE_REASON,
    ) -> QuarantineEntry:
        self.get(scenario_id)
        if reason not in QUARANTINE_REASONS:
            raise RegistrationError(
                f"quarantine reason must be one of {QUARANTINE_REASONS}",
            )
        if not isinstance(defect, str) or not defect or len(defect) > 128:
            raise RegistrationError(
                "a quarantine must carry a bounded tracked defect identifier",
            )
        validate_milestone(expires_milestone)
        entry = QuarantineEntry(
            defect=defect,
            reason=reason,
            expires_milestone=expires_milestone,
        )
        self._quarantines[scenario_id] = entry
        return entry

    def release_quarantine(self, scenario_id: str) -> QuarantineEntry:
        """Disposition a quarantine explicitly; it never disappears silently."""

        try:
            return self._quarantines.pop(scenario_id)
        except KeyError:
            raise RegistrationError(
                f"scenario {scenario_id!r} is not quarantined",
            ) from None

    def quarantine_entry(self, scenario_id: str) -> QuarantineEntry | None:
        return self._quarantines.get(scenario_id)

    def check_quarantine(self, scenario_id: str, current_milestone: str) -> None:
        """Raise when a quarantine is past its expiry milestone.

        A quarantine beyond one milestone MUST be dispositioned at a phase
        gate (AVUI-TEST-034); the runner refuses to execute an expired one so
        a nondeterministic scenario is never silently retried to green.
        """

        entry = self.quarantine_entry(scenario_id)
        if entry is None:
            return
        validate_milestone(current_milestone)
        if milestone_order(entry.expires_milestone) < milestone_order(current_milestone):
            raise QuarantineExpiredError(
                f"quarantine for {scenario_id!r} (defect {entry.defect!r}) expired "
                f"at {entry.expires_milestone}; current milestone is "
                f"{current_milestone}. Disposition the quarantine at a phase gate "
                "before running the scenario again.",
            )

    def quarantined_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._quarantines))


__all__ = [
    "DEFAULT_QUARANTINE_REASON",
    "IMPLEMENTATIONS",
    "QuarantineEntry",
    "SUPPORTED_CAPABILITIES",
    "ScenarioDefinition",
    "ScenarioRegistry",
    "Step",
]
