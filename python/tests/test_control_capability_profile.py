from __future__ import annotations

import json
from pathlib import Path

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
import pytest

import avui.control.capabilities as capability_module
from avui.control import (
    CAPABILITY_PROFILE,
    CONTROL_ENVELOPE,
    CONTROL_GRANTS,
    CONTROL_OPERATIONS,
    CapabilityProfileError,
    ImplementationCapabilityProfile,
    current_implementation_capability_profile,
)

ROOT = Path(__file__).resolve().parents[2]


def _corpus() -> dict[str, object]:
    value = json.loads(
        (ROOT / "tests/control/capability_profiles.json").read_text(encoding="utf-8")
    )
    assert isinstance(value, dict)
    return value


def test_published_schema_is_packaged_identically_and_accepts_valid_corpus() -> None:
    published_text = (ROOT / "schemas/avui.capability.v1.schema.json").read_text(
        encoding="utf-8"
    )
    packaged_text = (
        ROOT / "python/avui/schemas/avui.capability.v1.schema.json"
    ).read_text(encoding="utf-8")
    assert packaged_text == published_text
    schema = json.loads(published_text)
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    valid = _corpus()["valid"]
    assert isinstance(valid, list)
    for fixture in valid:
        assert isinstance(fixture, dict)
        validator.validate(fixture["document"])


def test_shared_valid_corpus_round_trips_exactly() -> None:
    valid = _corpus()["valid"]
    assert isinstance(valid, list)
    for fixture in valid:
        assert isinstance(fixture, dict)
        document = fixture["document"]
        profile = ImplementationCapabilityProfile.from_json(document)
        assert profile.to_json() == document, fixture["name"]
        assert (
            ImplementationCapabilityProfile.deserialize(profile.serialize()) == profile
        )


def test_shared_invalid_corpus_is_rejected() -> None:
    invalid = _corpus()["invalid"]
    assert isinstance(invalid, list)
    for fixture in invalid:
        assert isinstance(fixture, dict)
        with pytest.raises(CapabilityProfileError):
            ImplementationCapabilityProfile.from_json(fixture["document"])


def test_catalog_is_the_complete_file_10_closed_vocabulary() -> None:
    complete = _corpus()["valid"]
    assert isinstance(complete, list)
    fixture = complete[1]
    assert isinstance(fixture, dict)
    document = fixture["document"]
    assert isinstance(document, dict)
    control_plane = document["controlPlane"]
    assert isinstance(control_plane, dict)
    assert tuple(control_plane["operations"]) == CONTROL_OPERATIONS
    assert tuple(document["grants"]) == CONTROL_GRANTS


def test_current_profile_advertises_only_the_complete_control_rows() -> None:
    profile = current_implementation_capability_profile().to_json()
    assert profile["profile"] == CAPABILITY_PROFILE
    implementation = profile["implementation"]
    control_plane = profile["controlPlane"]
    protocols = profile["protocols"]
    assert isinstance(implementation, dict)
    assert isinstance(control_plane, dict)
    assert isinstance(protocols, dict)
    runtime = implementation["runtime"]
    assert isinstance(runtime, str)
    assert "supported CPython 3.11-3.14" in runtime
    assert control_plane["envelopeVersions"] == [CONTROL_ENVELOPE]
    assert control_plane["operations"] == [
        "inspect",
        "list",
        "get",
        "watch",
        "command.invoke",
        "property.set",
        "focus.set",
        "selection.apply",
        "scroll.to",
        "input.inject",
        "provider.refresh",
        "binding.update",
        "model.export",
        "snapshot.capture",
        "snapshot.restore",
        "approval.decide",
        "lifecycle.control",
    ]
    assert profile["grants"] == list(CONTROL_GRANTS)
    assert profile["limits"]["maxSessions"] == 8
    assert profile["limits"]["maxSubscriptionsPerSession"] == 64
    assert protocols["mcp"]["present"] is False
    assert protocols["ahp"]["present"] is False


def test_non_posix_profile_records_the_persistence_permission_gap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(capability_module.os, "name", "nt")
    deviations = current_implementation_capability_profile().to_json()["deviations"]
    assert deviations == [
        {
            "id": "PLATFORM-SER-013",
            "statement": (
                "AVUI-SER-013: POSIX snapshot file mode 0600 and directory "
                "mode 0700 have no equivalent on this platform"
            ),
            "reason": "platform",
            "requirementIds": ["AVUI-SER-013"],
            "causeClass": "platform",
            "remediationHorizon": "post-v1 platform pass",
        }
    ]


def test_current_v2_profile_advertises_adapters_with_conformance_evidence() -> None:
    from avui.control import (
        CAPABILITY_PROFILE_V2,
        current_implementation_capability_profile_v2,
    )

    document = current_implementation_capability_profile_v2()
    assert document["profile"] == CAPABILITY_PROFILE_V2

    schema = json.loads(
        (ROOT / "python/avui/schemas/avui.capability.v2.schema.json").read_text(
            encoding="utf-8"
        )
    )
    Draft202012Validator(schema).validate(document)

    protocols = document["protocols"]
    assert protocols["mcp"] == {
        "present": True,
        "baseline": "2026-07-28",
        "compat": ["2025-11-25"],
        "transports": ["stdio", "streamable-http", "websocket"],
        "extensions": [],
        "enabled": False,
        "conformance": {
            "suite": "avui-adapter-conformance",
            "suiteVersion": "1.0",
            "evidence": [
                {"requirementId": f"AVUI-MCP-{index:03d}", "status": "pass"}
                for index in range(1, 16)
            ],
        },
    }
    assert protocols["ahp"] == {
        "present": True,
        "versions": ["0.8.0"],
        "transports": ["websocket", "ipc"],
        "enabled": False,
        "conformance": {
            "suite": "avui-adapter-conformance",
            "suiteVersion": "1.0",
            "evidence": [
                {"requirementId": f"AVUI-AHP-{index:03d}", "status": "pass"}
                for index in range(1, 16)
            ],
        },
    }
    assert document["unimplementedRequirements"] == []
    assert document["compatibilityHorizon"] == {
        "profileVersions": ["avui.capability/v1", "avui.capability/v2"],
        "controlEnvelopes": ["avui.control/v1"],
    }
