"""Deterministic local scenario runner: setup/steps/assertions/cleanup.

The runner executes a registered scenario under an injected virtual clock,
records per-step assertions, classifies outcomes into the closed pass/fail/
skip/quarantined state machine with permitted reasons, captures first-
difference evidence on assertion failure, and emits one canonical result
record with integrity (AVUI-TEST-029/032 foundations). Wall-clock time is
never observed: deadlines are enforced in virtual milliseconds.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from .artifacts import BoundedArtifactDir
from .environment import environment_drift
from .errors import (
    FrameworkError,
    ScenarioAssertionError,
    ScenarioTimeoutError,
)
from .registry import ScenarioRegistry
from .result import (
    RECORDING_SCHEMA_ID,
    SCHEMA_ID,
    STATUS_FAIL,
    STATUS_PASS,
    STATUS_QUARANTINED,
    STATUS_SKIP,
    finalize_result,
    first_difference_path,
    write_result,
)
from .identifiers import validate_milestone

MAX_MESSAGE_LENGTH = 1024


class Clock(Protocol):
    """Minimal virtual-clock protocol; ``avui.runtime.VirtualClock`` fits."""

    @property
    def now_ms(self) -> int: ...

    def advance(self, milliseconds: int) -> int: ...


@dataclass
class StepClock:
    """A stdlib stand-in clock for scenarios that need no real time."""

    _now_ms: int = 0

    @property
    def now_ms(self) -> int:
        return self._now_ms

    def advance(self, milliseconds: int) -> int:
        if type(milliseconds) is not int or milliseconds < 0:
            raise FrameworkError("virtual clock cannot advance by negative time")
        self._now_ms += milliseconds
        return self._now_ms


class ScenarioContext:
    """What a scenario step may touch: the clock, adapters, and assertions."""

    def __init__(
        self,
        *,
        clock: Clock,
        timeout_ms: int,
        adapters: dict[str, Any],
    ) -> None:
        self._clock = clock
        self._timeout_ms = timeout_ms
        self._adapters = adapters
        self._cancelled = False
        self._deadline_ms = 0
        self._step_id = ""
        self._assertions: list[dict[str, Any]] = []
        self._failed_assertion: dict[str, Any] | None = None
        self._failed_path: str | None = None

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    @property
    def step_id(self) -> str:
        return self._step_id

    @property
    def assertions(self) -> tuple[dict[str, Any], ...]:
        return tuple(self._assertions)

    @property
    def failed_assertion(self) -> dict[str, Any] | None:
        return self._failed_assertion

    @property
    def failed_path(self) -> str | None:
        return self._failed_path

    def adapters(self, name: str) -> Any:
        """Return a named adapter installed by the caller (harness, recorder)."""

        return self._adapters[name]

    def cancel(self, reason: str = "cancelled") -> None:
        """Request cooperative cancellation at the next step boundary."""

        del reason
        self._cancelled = True

    def advance(self, milliseconds: int) -> int:
        """Advance virtual time and enforce the step deadline."""

        now = self._clock.advance(milliseconds)
        self.check_deadline()
        return now

    def check_deadline(self) -> None:
        """Enforce the current step's virtual-time deadline."""

        if self._clock.now_ms > self._deadline_ms:
            raise ScenarioTimeoutError(
                f"step {self._step_id!r} exceeded its {self._timeout_ms} ms "
                "virtual-time deadline",
            )

    def assert_equal(self, assertion_id: str, expected: Any, observed: Any) -> None:
        """Record one JSON-comparable assertion; raise on first difference."""

        if not isinstance(assertion_id, str) or not assertion_id:
            raise FrameworkError("assertion ID must be non-empty text")
        self.check_deadline()
        difference = first_difference_path(expected, observed)
        entry = {
            "id": assertion_id,
            "expected": expected,
            "observed": observed,
            "passed": difference is None,
        }
        self._assertions.append(entry)
        if difference is not None:
            self._failed_assertion = entry
            self._failed_path = difference
            raise ScenarioAssertionError(
                f"assertion {assertion_id!r} failed at {difference} in step "
                f"{self._step_id!r}",
            )

    # -- runner-side plumbing ------------------------------------------------
    def begin_step(self, step_id: str) -> None:
        self._step_id = step_id
        self._deadline_ms = self._clock.now_ms + self._timeout_ms
        self._failed_assertion = None
        self._failed_path = None

    def reset_assertions(self) -> None:
        self._assertions = []


@dataclass
class _RunState:
    status: str = STATUS_PASS
    failure: dict[str, Any] | None = None
    skip_reason: str | None = None
    first_difference: dict[str, Any] | None = None
    steps: list[dict[str, Any]] = field(default_factory=list)
    recording: dict[str, Any] | None = None


def _bounded_message(message: str) -> str:
    text = str(message)
    if len(text) > MAX_MESSAGE_LENGTH:
        return text[: MAX_MESSAGE_LENGTH - 3] + "..."
    return text


def run_scenario(
    registry: ScenarioRegistry,
    scenario_id: str,
    *,
    environment: dict[str, Any],
    current_milestone: str,
    implementation: str = "python",
    supported_capabilities: tuple[str, ...] | frozenset[str] = (),
    clock: Clock | None = None,
    adapters: dict[str, Any] | None = None,
    recorder: Any | None = None,
    artifacts: BoundedArtifactDir | None = None,
    expected_environment: dict[str, Any] | None = None,
    commit: str | None = None,
    result_path: str | None = None,
) -> dict[str, Any]:
    """Run one registered scenario and return its finalized result record."""

    definition = registry.get(scenario_id)
    validate_milestone(current_milestone)
    registry.check_quarantine(scenario_id, current_milestone)

    quarantine = registry.quarantine_entry(scenario_id)
    state = _RunState()
    if quarantine is not None:
        # A quarantined scenario is not executed: rerunning it would silently
        # retry the nondeterminism the quarantine exists to isolate.
        state.status = STATUS_QUARANTINED
        state.steps = []
        record = _build_record(
            definition=definition,
            environment=environment,
            implementation=implementation,
            state=state,
            quarantine={
                "defect": quarantine.defect,
                "expires_milestone": quarantine.expires_milestone,
                "reason": quarantine.reason,
            },
            commit=commit,
        )
        return _finish(record, artifacts, result_path)

    if definition.implementation != "any" and definition.implementation != implementation:
        state.status = STATUS_SKIP
        state.skip_reason = "missing-implementation"
        record = _build_record(
            definition=definition,
            environment=environment,
            implementation=implementation,
            state=state,
            commit=commit,
        )
        return _finish(record, artifacts, result_path)

    if expected_environment is not None:
        drift = environment_drift(expected_environment, environment)
        if drift:
            state.status = STATUS_FAIL
            state.failure = {
                "kind": "environment-drift",
                "message": _bounded_message(
                    f"environment drifted from the reference record at {drift}",
                ),
                "step": None,
                "cleanup_error": None,
            }
            record = _build_record(
                definition=definition,
                environment=environment,
                implementation=implementation,
                state=state,
                commit=commit,
            )
            return _finish(record, artifacts, result_path)

    required = set(definition.capabilities)
    provided = set(supported_capabilities)
    if recorder is not None:
        provided.add("recording")
    if definition.capabilities and not required.issubset(provided):
        state.status = STATUS_SKIP
        state.skip_reason = "unsupported-capability"
        record = _build_record(
            definition=definition,
            environment=environment,
            implementation=implementation,
            state=state,
            commit=commit,
        )
        return _finish(record, artifacts, result_path)

    selected_clock = clock if clock is not None else StepClock()
    context = ScenarioContext(
        clock=selected_clock,
        timeout_ms=min(
            definition.timeout_ms,
            environment["limits"]["step_timeout_ms"],
        ),
        adapters=dict(adapters or {}),
    )
    context.begin_step("setup")

    _run_setup(definition, context, state, artifacts)
    _run_steps(definition, context, state, artifacts)
    _run_cleanup(definition, context, state)
    _finish_recording(recorder, definition, artifacts, state)

    record = _build_record(
        definition=definition,
        environment=environment,
        implementation=implementation,
        state=state,
        commit=commit,
    )
    return _finish(record, artifacts, result_path)


def _run_setup(
    definition: Any,
    context: ScenarioContext,
    state: _RunState,
    artifacts: BoundedArtifactDir | None,
) -> None:
    if definition.setup is None:
        return
    try:
        definition.setup(context)
    except ScenarioTimeoutError as error:
        state.status = STATUS_FAIL
        state.failure = {
            "kind": "timeout",
            "message": _bounded_message(str(error)),
            "step": None,
            "cleanup_error": None,
        }
    except ScenarioAssertionError as error:
        state.status = STATUS_FAIL
        state.failure = {
            "kind": "assertion",
            "message": _bounded_message(str(error)),
            "step": None,
            "cleanup_error": None,
        }
        _capture_first_difference(context, state, artifacts)
    except Exception as error:  # noqa: BLE001 - the boundary is the point
        state.status = STATUS_FAIL
        state.failure = {
            "kind": "error",
            "message": _bounded_message(
                f"{type(error).__name__}: {error}",
            ),
            "step": None,
            "cleanup_error": None,
        }
    context.reset_assertions()


def _run_steps(
    definition: Any,
    context: ScenarioContext,
    state: _RunState,
    artifacts: BoundedArtifactDir | None,
) -> None:
    cancelled = False
    for step in definition.steps:
        if state.status != STATUS_PASS:
            state.steps.append({"id": step.id, "status": "skipped", "assertions": []})
            continue
        if context.cancelled:
            cancelled = True
            state.steps.append({"id": step.id, "status": "skipped", "assertions": []})
            continue
        context.reset_assertions()
        context.begin_step(step.id)
        try:
            step.run(context)
        except ScenarioTimeoutError as error:
            state.status = STATUS_FAIL
            state.failure = {
                "kind": "timeout",
                "message": _bounded_message(str(error)),
                "step": step.id,
                "cleanup_error": None,
            }
        except ScenarioAssertionError as error:
            state.status = STATUS_FAIL
            state.failure = {
                "kind": "assertion",
                "message": _bounded_message(str(error)),
                "step": step.id,
                "cleanup_error": None,
            }
        except Exception as error:  # noqa: BLE001 - the boundary is the point
            state.status = STATUS_FAIL
            state.failure = {
                "kind": "error",
                "message": _bounded_message(f"{type(error).__name__}: {error}"),
                "step": step.id,
                "cleanup_error": None,
            }
        state.steps.append(
            {
                "id": step.id,
                "status": "fail" if state.status == STATUS_FAIL else "pass",
                "assertions": list(context.assertions),
            }
        )
        if state.status == STATUS_FAIL:
            _capture_first_difference(context, state, artifacts)
    if cancelled and state.status == STATUS_PASS:
        state.status = STATUS_SKIP
        state.skip_reason = "cancelled"


def _capture_first_difference(
    context: ScenarioContext,
    state: _RunState,
    artifacts: BoundedArtifactDir | None,
) -> None:
    failed = context.failed_assertion
    failed_path = context.failed_path
    if failed is None or failed_path is None:
        return
    difference = {
        "path": failed_path,
        "expected": failed["expected"],
        "observed": failed["observed"],
        "artifact": None,
    }
    if artifacts is not None:
        try:
            entry = artifacts.write_json(
                "first-difference.json",
                {
                    "assertion": failed["id"],
                    "expected": failed["expected"],
                    "observed": failed["observed"],
                    "path": failed_path,
                    "step": context.step_id,
                },
            )
            difference["artifact"] = entry["name"]
        except FrameworkError:
            difference["artifact"] = None
    state.first_difference = difference


def _run_cleanup(
    definition: Any,
    context: ScenarioContext,
    state: _RunState,
) -> None:
    if definition.cleanup is None:
        return
    cleanup_error: str | None = None
    try:
        definition.cleanup(context)
    except Exception as error:  # noqa: BLE001 - cleanup failure is evidence
        cleanup_error = _bounded_message(f"{type(error).__name__}: {error}")
    if cleanup_error is None:
        return
    if state.failure is not None:
        state.failure["cleanup_error"] = cleanup_error
        return
    state.status = STATUS_FAIL
    state.failure = {
        "kind": "cleanup",
        "message": cleanup_error,
        "step": None,
        "cleanup_error": cleanup_error,
    }


def _finish_recording(
    recorder: Any | None,
    definition: Any,
    artifacts: BoundedArtifactDir | None,
    state: _RunState,
) -> None:
    if recorder is None:
        return
    frames = recorder.frames
    artifact_name: str | None = None
    verified = False
    reason: str | None = None
    if artifacts is not None:
        artifact_name = f"{definition.id.lower()}.recording.json"
        try:
            metadata = recorder.finalize(artifacts.root / artifact_name)
            frames = metadata.frames
            artifacts.record_file(artifact_name)
            verified = True
        except Exception as error:  # noqa: BLE001 - recording failure is evidence
            artifact_name = None
            reason = _bounded_message(f"{type(error).__name__}: {error}")
    else:
        reason = "no artifact directory; recording not finalized"
    state.recording = {
        "schema": RECORDING_SCHEMA_ID,
        "verified": verified,
        "frames": frames,
        "artifact": artifact_name,
        "reason": reason,
    }


def _build_record(
    *,
    definition: Any,
    environment: dict[str, Any],
    implementation: str,
    state: _RunState,
    quarantine: dict[str, Any] | None = None,
    commit: str | None = None,
) -> dict[str, Any]:
    if quarantine is not None:
        state.status = STATUS_QUARANTINED
    document: dict[str, Any] = {
        "schema": SCHEMA_ID,
        "implementation": implementation,
        "status": state.status,
        "skip_reason": state.skip_reason,
        "failure": state.failure,
        "quarantine": quarantine,
        "provisional": definition.provisional,
        "scenario": {
            "id": definition.id,
            "title": definition.title,
            "family": definition.family,
            "requirements": list(definition.requirements),
            "profile": definition.profile,
        },
        "steps": state.steps,
        "first_difference": state.first_difference,
        "commit": commit,
        "environment": environment,
        "artifacts": [],
    }
    if state.recording is not None:
        document["recording"] = state.recording
    return document


def _finish(
    record: dict[str, Any],
    artifacts: BoundedArtifactDir | None,
    result_path: str | None,
) -> dict[str, Any]:
    if artifacts is not None:
        record["artifacts"] = list(artifacts.manifest)
    finalized = finalize_result(record)
    if result_path is not None:
        write_result(finalized, result_path)
    return finalized


__all__ = [
    "Clock",
    "ScenarioContext",
    "StepClock",
    "run_scenario",
]
