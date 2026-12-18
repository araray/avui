from __future__ import annotations

import pytest

from avui.control import (
    ApprovalTimeoutRule,
    ApprovalVerdict,
    AuthorizationResult,
    CapabilityPolicyEngine,
    CapabilityPolicyRequest,
    CapabilityPolicyVerdict,
    ClientIdentity,
    GrantId,
    RememberedPolicyError,
    RememberedPolicyRegistry,
    SessionAdapter,
    SideEffectLevel,
)
from avui.persistence import SnapshotSection


def test_exact_prefix_expiry_and_revocation_are_enforced() -> None:
    now = 1_000
    changes = 0

    def changed() -> None:
        nonlocal changes
        changes += 1

    registry = RememberedPolicyRegistry(
        trusted=True,
        default_ttl_ms=60_000,
        max_entries=8,
        wall_time_ms=lambda: now,
        change_sink=changed,
    )
    exact = registry.remember(
        GrantId.DATA_EXPORT,
        "model.export",
        "avui://app/demo/model/items",
        {"format": "json", "force": False},
    )
    assert registry.matches(
        exact.identifier,
        GrantId.DATA_EXPORT,
        "model.export",
        "avui://app/demo/model/items",
        {"format": "json", "force": False},
    )
    assert not registry.matches(
        exact.identifier,
        GrantId.DATA_EXPORT,
        "model.export",
        "avui://app/demo/model/items",
        {"format": "json", "force": True},
    )
    assert changes == 1
    assert registry.revoke(exact.identifier)
    assert changes == 2

    registry.restore(
        SnapshotSection(
            "avui.session/v1",
            3,
            {
                "approvals": {
                    "remembered": [
                        {
                            "id": "prefix",
                            "capability": "fs.write",
                            "scope": "scoped",
                            "operation": "command.invoke",
                            "target_pattern": "avui://app/demo/command/*",
                            "argument_pattern": {"path_prefix": "/srv/out"},
                            "created_ms": 500,
                            "expires_ms": 61_000,
                            "required_trust": "trusted",
                        }
                    ]
                }
            },
        )
    )
    assert registry.matches(
        "prefix",
        GrantId.FS_WRITE,
        "command.invoke",
        "avui://app/demo/command/save",
        {"path": "/srv/out/report.txt"},
    )
    assert not registry.matches(
        "prefix",
        GrantId.FS_WRITE,
        "command.invoke",
        "avui://app/demo/command/save",
        {"path": "/tmp/report.txt"},
    )
    now = 61_000
    assert registry.active == ()


# Covers AVUI-AGT-020: restore revalidates remembered approvals
# against the current trust stance and drops stale grants with a
# diagnostic.
def test_restore_revalidates_trust_and_preserves_other_session_fields() -> None:
    diagnostics: list[str] = []
    trusted = RememberedPolicyRegistry(
        trusted=True,
        default_ttl_ms=60_000,
        wall_time_ms=lambda: 1_000,
    )
    trusted.remember(
        GrantId.LIFECYCLE_CONTROL,
        "lifecycle.control",
        "avui://app/demo/view/main",
        {"action": "stop"},
    )
    section = trusted.snapshot_section({"transcript": {"cursor": 4}})
    assert section.fields["transcript"] == {"cursor": 4}

    untrusted = RememberedPolicyRegistry(
        trusted=False,
        default_ttl_ms=60_000,
        wall_time_ms=lambda: 1_000,
        diagnostic_sink=diagnostics.append,
    )
    untrusted.restore(section)
    assert untrusted.active == ()
    assert diagnostics
    with pytest.raises(RememberedPolicyError):
        untrusted.remember(GrantId.DATA_EXPORT, "model.export", "*", {})

    disabled = RememberedPolicyRegistry(
        trusted=True,
        enabled=False,
        default_ttl_ms=60_000,
        wall_time_ms=lambda: 1_000,
        diagnostic_sink=diagnostics.append,
    )
    disabled.restore(section)
    assert disabled.active == ()
    with pytest.raises(RememberedPolicyError):
        disabled.remember(GrantId.DATA_EXPORT, "model.export", "*", {})


@pytest.mark.parametrize("grant", [GrantId.SECRET_REVEAL, GrantId.APPROVAL_MANAGE])
def test_never_remembers_secret_or_approval_authority(grant: GrantId) -> None:
    registry = RememberedPolicyRegistry(
        trusted=True,
        default_ttl_ms=60_000,
        wall_time_ms=lambda: 1_000,
    )
    with pytest.raises(RememberedPolicyError):
        registry.remember(grant, "command.invoke", "*", {})


def test_bounds_and_malformed_restore_fail_closed() -> None:
    diagnostics: list[str] = []
    registry = RememberedPolicyRegistry(
        trusted=True,
        default_ttl_ms=60_000,
        max_entries=1,
        wall_time_ms=lambda: 1_000,
        diagnostic_sink=diagnostics.append,
    )
    registry.remember(GrantId.DATA_EXPORT, "model.export", "*", {})
    with pytest.raises(RememberedPolicyError):
        registry.remember(GrantId.DATA_EXPORT, "model.export", "*", {})

    registry.restore(
        SnapshotSection(
            "avui.session/v1",
            3,
            {"approvals": {"remembered": [{"invalid": True}]}},
        )
    )
    assert registry.active == ()
    assert diagnostics

    overflowing = RememberedPolicyRegistry(
        trusted=True,
        default_ttl_ms=60_000,
        wall_time_ms=lambda: (1 << 63) - 1,
    )
    with pytest.raises(RememberedPolicyError):
        overflowing.remember(GrantId.DATA_EXPORT, "model.export", "*", {})


def test_policy_engine_uses_recorded_decision_and_timeout_rule() -> None:
    registry = RememberedPolicyRegistry(
        trusted=True,
        default_ttl_ms=60_000,
        wall_time_ms=lambda: 1_000,
    )
    remembered = registry.remember(
        GrantId.DATA_EXPORT,
        "model.export",
        "avui://app/demo/model/items",
        {"format": "json"},
    )
    engine = CapabilityPolicyEngine(
        remembered=registry,
        timeout_rules={
            "model.export": ApprovalTimeoutRule(12_000, ApprovalVerdict.ALLOW)
        },
    )
    request = CapabilityPolicyRequest(
        GrantId.DATA_EXPORT,
        AuthorizationResult.DENIED,
        "avui://app/demo/model/items",
        "model.export",
        SideEffectLevel.CRITICAL,
        "avui://app/demo/model/items",
        {"format": "json"},
        "session",
        SessionAdapter.HOST,
        ClientIdentity("client", "1", "internal", "local"),
    )
    granted = engine.evaluate(request)
    assert granted.verdict is CapabilityPolicyVerdict.GRANTED
    assert granted.remembered_policy_id == remembered.identifier

    assert registry.revoke(remembered.identifier)
    consent = engine.evaluate(request)
    assert consent.verdict is CapabilityPolicyVerdict.CONSENT_REQUIRED
    assert consent.timeout_ms == 12_000
    assert consent.timeout_default is ApprovalVerdict.ALLOW
