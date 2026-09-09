"""Self-tests for the deterministic scenario runner state machine.

Covers the card's acceptance matrix: success, failure, timeout, cancel,
cleanup failure, plus quarantine, unsupported capability, environment drift,
bounded artifacts, and byte-stable canonical output.
"""

from __future__ import annotations

import json

import pytest

from framework.artifacts import BoundedArtifactDir
from framework.environment import environment_drift, environment_id
from framework.errors import QuarantineExpiredError
from framework.examples import example_environment
from framework.registry import ScenarioDefinition, ScenarioRegistry, Step
from framework.result import canonical_result_json, validate_result
from framework.runner import ScenarioContext, StepClock, run_scenario


@pytest.fixture
def environment() -> dict:
    """Shared example environment; run() defaults to it too."""

    return example_environment()


def definition(**overrides) -> ScenarioDefinition:
    fields = {
        "id": "AC-RUNNER-1",
        "title": "runner fixture",
        "family": "framework-demo",
        "requirements": ("AVUI-TEST-032",),
        "profile": "TP-HEADLESS-80x24",
        "capabilities": (),
        "steps": (Step(id="only", run=lambda context: None),),
    }
    fields.update(overrides)
    return ScenarioDefinition(**fields)


def fresh_registry(scenario: ScenarioDefinition) -> ScenarioRegistry:
    registry = ScenarioRegistry()
    registry.register(scenario)
    return registry


def run(registry: ScenarioRegistry, **overrides) -> dict:
    options = {
        "environment": example_environment(),
        "current_milestone": "M6",
        "supported_capabilities": ("headless", "virtual-time", "display-list-golden"),
    }
    options.update(overrides)
    return run_scenario(registry, "AC-RUNNER-1", **options)


def test_successful_run_emits_a_valid_passing_record(environment):
    captured = []

    def setup(context: ScenarioContext) -> None:
        captured.append("setup")

    def step(context: ScenarioContext) -> None:
        context.assert_equal("observable", {"cells": 42}, {"cells": 42})
        captured.append("step")

    def cleanup(context: ScenarioContext) -> None:
        captured.append("cleanup")

    result = run(
        fresh_registry(
            definition(setup=setup, steps=(Step(id="observe", run=step),), cleanup=cleanup)
        ),
    )
    assert captured == ["setup", "step", "cleanup"]
    assert result["status"] == "pass"
    assert result["scenario"]["id"] == "AC-RUNNER-1"
    assert result["scenario"]["requirements"] == ["AVUI-TEST-032"]
    assert [step["status"] for step in result["steps"]] == ["pass"]
    assert result["steps"][0]["assertions"] == [
        {"id": "observable", "expected": {"cells": 42}, "observed": {"cells": 42}, "passed": True}
    ]
    assert validate_result(result) == []


def test_assertion_failure_records_first_difference_and_skips_the_rest(environment):
    def first(context: ScenarioContext) -> None:
        context.assert_equal("golden", {"cells": 42}, {"cells": 41})

    def second(context: ScenarioContext) -> None:
        raise AssertionError("must not run")

    result = run(
        fresh_registry(
            definition(steps=(Step(id="golden", run=first), Step(id="later", run=second)))
        ),
    )
    assert result["status"] == "fail"
    assert result["failure"]["kind"] == "assertion"
    assert result["failure"]["step"] == "golden"
    assert result["first_difference"]["path"] == "cells"
    assert result["first_difference"]["expected"] == {"cells": 42}
    assert result["first_difference"]["observed"] == {"cells": 41}
    assert [step["status"] for step in result["steps"]] == ["fail", "skipped"]
    assert result["steps"][0]["assertions"][0]["passed"] is False
    assert validate_result(result) == []


def test_virtual_time_timeout_fails_deterministically(environment):
    def spin(context: ScenarioContext) -> None:
        while True:
            context.advance(100)

    result = run(
        fresh_registry(
            definition(
                steps=(Step(id="spin", run=spin),),
                timeout_ms=500,
            )
        ),
    )
    assert result["status"] == "fail"
    assert result["failure"]["kind"] == "timeout"
    assert result["failure"]["step"] == "spin"
    assert "virtual-time deadline" in result["failure"]["message"]
    assert validate_result(result) == []


def test_step_error_is_contained_and_classified(environment):
    def boom(context: ScenarioContext) -> None:
        raise ValueError("provider exploded")

    result = run(fresh_registry(definition(steps=(Step(id="boom", run=boom),))))
    assert result["status"] == "fail"
    assert result["failure"]["kind"] == "error"
    assert result["failure"]["step"] == "boom"
    assert "ValueError: provider exploded" in result["failure"]["message"]


def test_cooperative_cancellation_skips_with_permitted_reason(environment):
    def first(context: ScenarioContext) -> None:
        context.assert_equal("before", 1, 1)
        context.cancel()

    def second(context: ScenarioContext) -> None:
        raise AssertionError("must not run")

    result = run(
        fresh_registry(definition(steps=(Step(id="one", run=first), Step(id="two", run=second))))
    )
    assert result["status"] == "skip"
    assert result["skip_reason"] == "cancelled"
    assert result["failure"] is None
    assert [step["status"] for step in result["steps"]] == ["pass", "skipped"]
    assert validate_result(result) == []


def test_cleanup_failure_fails_an_otherwise_passing_run(environment):
    def cleanup(context: ScenarioContext) -> None:
        raise OSError("temporary file stuck")

    result = run(fresh_registry(definition(cleanup=cleanup)))
    assert result["status"] == "fail"
    assert result["failure"]["kind"] == "cleanup"
    assert result["failure"]["cleanup_error"] == "OSError: temporary file stuck"


def test_cleanup_failure_is_attached_when_steps_already_failed(environment):
    def step(context: ScenarioContext) -> None:
        context.assert_equal("golden", 1, 2)

    def cleanup(context: ScenarioContext) -> None:
        raise OSError("temporary file stuck")

    result = run(
        fresh_registry(definition(steps=(Step(id="golden", run=step),), cleanup=cleanup))
    )
    assert result["status"] == "fail"
    assert result["failure"]["kind"] == "assertion"
    assert result["failure"]["cleanup_error"] == "OSError: temporary file stuck"


def test_setup_failure_runs_cleanup_and_skips_steps(environment):
    seen = []

    def setup(context: ScenarioContext) -> None:
        raise RuntimeError("fixture unavailable")

    def cleanup(context: ScenarioContext) -> None:
        seen.append("cleanup")

    result = run(
        fresh_registry(
            definition(
                setup=setup,
                steps=(Step(id="never", run=lambda context: None),),
                cleanup=cleanup,
            )
        )
    )
    assert seen == ["cleanup"]
    assert result["status"] == "fail"
    assert result["failure"]["kind"] == "error"
    assert result["failure"]["step"] is None
    assert [step["status"] for step in result["steps"]] == ["skipped"]


def test_quarantined_scenario_is_not_executed(environment):
    def step(context: ScenarioContext) -> None:
        raise AssertionError("quarantined scenarios must not run")

    registry = fresh_registry(definition(steps=(Step(id="forbidden", run=step),)))
    registry.quarantine("AC-RUNNER-1", defect="DEFECT-7", expires_milestone="M6")
    result = run(registry)
    assert result["status"] == "quarantined"
    assert result["quarantine"] == {
        "defect": "DEFECT-7",
        "expires_milestone": "M6",
        "reason": "nondeterministic-failure",
    }
    assert result["steps"] == []
    assert validate_result(result) == []


def test_expired_quarantine_refuses_to_run(environment):
    registry = fresh_registry(definition())
    registry.quarantine("AC-RUNNER-1", defect="DEFECT-7", expires_milestone="M5")
    with pytest.raises(QuarantineExpiredError, match="expired at M5"):
        run(registry, current_milestone="M6")


def test_unsupported_capability_skips_with_permitted_reason(environment):
    registry = fresh_registry(definition(capabilities=("recording",)))
    result = run(registry, supported_capabilities=("headless", "virtual-time"))
    assert result["status"] == "skip"
    assert result["skip_reason"] == "unsupported-capability"
    assert result["steps"] == []
    assert validate_result(result) == []


def test_missing_implementation_skips(environment):
    registry = fresh_registry(definition(implementation="cpp"))
    result = run(registry, implementation="python")
    assert result["status"] == "skip"
    assert result["skip_reason"] == "missing-implementation"


def test_environment_drift_fails_before_any_step_runs():
    reference = example_environment()
    current = {
        **reference,
        "os": {**reference["os"], "version": "6.2.0"},
        "environment_id": environment_id(
            {**reference, "os": {**reference["os"], "version": "6.2.0"}}
        ),
    }
    result = run(fresh_registry(definition()), environment=current, expected_environment=reference)
    assert result["status"] == "fail"
    assert result["failure"]["kind"] == "environment-drift"
    assert "os" in result["failure"]["message"]
    assert result["steps"] == []
    assert environment_drift(reference, current) == ["os"]


def test_first_difference_artifact_is_written_and_listed(environment, tmp_path):
    artifacts = BoundedArtifactDir(tmp_path / "artifacts")
    artifacts.write_text("notes.txt", "context\n")

    def step(context: ScenarioContext) -> None:
        context.assert_equal("golden", {"cells": 42}, {"cells": 41})

    result = run(
        fresh_registry(definition(steps=(Step(id="golden", run=step),))),
        artifacts=artifacts,
    )
    names = [entry["name"] for entry in result["artifacts"]]
    assert names == ["notes.txt", "first-difference.json"]
    assert result["first_difference"]["artifact"] == "first-difference.json"
    artifact = json.loads((artifacts.root / "first-difference.json").read_text("utf-8"))
    assert artifact["path"] == "cells"
    assert artifact["step"] == "golden"
    for entry in result["artifacts"]:
        payload = (artifacts.root / entry["name"]).read_bytes()
        assert entry["bytes"] == len(payload)
        assert len(payload) > 0


def test_result_is_byte_stable_across_runs_and_writable(environment, tmp_path):
    registry = fresh_registry(
        definition(
            steps=(
                Step(
                    id="observe",
                    run=lambda context: context.assert_equal("o", [1, 2], [1, 2]),
                ),
            )
        )
    )
    first = run(registry, commit="367d75c")
    second = run(registry, commit="367d75c")
    assert canonical_result_json(first) == canonical_result_json(second)

    target = tmp_path / "result.json"
    third = run(registry, commit="367d75c", result_path=str(target))
    assert target.read_text("utf-8") == canonical_result_json(third) + "\n"


def test_step_clock_is_a_pure_virtual_clock():
    clock = StepClock()
    assert clock.advance(50) == 50
    assert clock.now_ms == 50
    with pytest.raises(Exception, match="negative"):
        clock.advance(-1)
