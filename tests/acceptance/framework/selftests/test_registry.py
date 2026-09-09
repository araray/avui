"""Self-tests for the scenario registry contract (AVUI-TEST-033/034)."""

from __future__ import annotations

import pytest

from framework.errors import QuarantineExpiredError, RegistrationError
from framework.registry import (
    SUPPORTED_CAPABILITIES,
    ScenarioDefinition,
    ScenarioRegistry,
    Step,
)


def registered(**overrides) -> ScenarioDefinition:
    fields = {
        "id": "AC-REGISTRY-1",
        "title": "registry fixture",
        "family": "framework-demo",
        "requirements": ("AVUI-TEST-032",),
        "profile": "TP-HEADLESS-80x24",
        "capabilities": ("virtual-time",),
        "steps": (Step(id="only", run=lambda context: None),),
    }
    fields.update(overrides)
    return ScenarioDefinition(**fields)


def test_register_accepts_a_valid_definition_and_lists_ids():
    registry = ScenarioRegistry()
    registry.register(registered())
    registry.register(registered(id="AC-REGISTRY-2"))
    assert registry.scenario_ids() == ("AC-REGISTRY-1", "AC-REGISTRY-2")
    assert registry.get("AC-REGISTRY-1").requirements == ("AVUI-TEST-032",)


def test_duplicate_scenario_ids_are_rejected():
    registry = ScenarioRegistry()
    registry.register(registered())
    with pytest.raises(RegistrationError, match="duplicate scenario ID"):
        registry.register(registered())


def test_missing_or_malformed_requirements_are_rejected():
    registry = ScenarioRegistry()
    with pytest.raises(RegistrationError, match="at least one exact requirement"):
        registry.register(registered(requirements=()))
    with pytest.raises(RegistrationError, match="requirement ID must match"):
        registry.register(registered(requirements=("TEST-032",)))
    with pytest.raises(RegistrationError, match="duplicate requirement"):
        registry.register(registered(requirements=("AVUI-TEST-032", "AVUI-TEST-032")))


def test_unsupported_capability_is_rejected_at_registration():
    registry = ScenarioRegistry()
    with pytest.raises(RegistrationError, match="unsupported capability 'teleport'"):
        registry.register(registered(capabilities=("virtual-time", "teleport")))
    assert "recording" in SUPPORTED_CAPABILITIES


def test_invalid_identity_fields_are_rejected():
    registry = ScenarioRegistry()
    with pytest.raises(RegistrationError, match="scenario ID must match"):
        registry.register(registered(id="scenario-1"))
    with pytest.raises(RegistrationError, match="TP- prefixed"):
        registry.register(registered(profile="HEADLESS"))
    with pytest.raises(RegistrationError, match="implementation must be one of"):
        registry.register(registered(implementation="rust"))
    with pytest.raises(RegistrationError, match="at least one step"):
        registry.register(registered(steps=()))
    with pytest.raises(RegistrationError, match="unknown scenario ID"):
        registry.get("AC-DOES-NOT-EXIST")


def test_quarantine_lifecycle_and_expiry():
    registry = ScenarioRegistry()
    registry.register(registered())
    entry = registry.quarantine(
        "AC-REGISTRY-1",
        defect="DEFECT-001",
        expires_milestone="M5",
    )
    assert entry.reason == "nondeterministic-failure"
    assert registry.quarantine_entry("AC-REGISTRY-1") == entry
    registry.check_quarantine("AC-REGISTRY-1", "M5")
    with pytest.raises(QuarantineExpiredError, match="Disposition the quarantine"):
        registry.check_quarantine("AC-REGISTRY-1", "M6")

    with pytest.raises(RegistrationError, match="reason must be one of"):
        registry.quarantine(
            "AC-REGISTRY-1",
            defect="DEFECT-002",
            expires_milestone="M9",
            reason="flaky-on-tuesdays",
        )
    with pytest.raises(RegistrationError, match="tracked defect"):
        registry.quarantine("AC-REGISTRY-1", defect="", expires_milestone="M9")

    assert registry.release_quarantine("AC-REGISTRY-1") == entry
    with pytest.raises(RegistrationError, match="not quarantined"):
        registry.release_quarantine("AC-REGISTRY-1")
    registry.check_quarantine("AC-REGISTRY-1", "M6")
