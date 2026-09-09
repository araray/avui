"""Mask-by-construction secret values and scoped reveal hostile tests.

Sinks are attacked in every direction the card names — repr, format, JSON,
exception, callback, log, audit, redaction pipeline, recording-style
payloads, hostile consumer, process-fatal rendering — and each must observe
only the fixed mask. Reveal scopes are attacked for unauthorized opens,
expiry, exhaustion, and stale tokens (AVUI-SEC-006/018/019).
"""

from __future__ import annotations

import copy
import json
import logging
import pickle
import threading
from typing import cast

import pytest

from avui.data.models import JsonObject
from avui.data.redaction import REDACTION_MASK, Redactor
from avui.secrets import (
    SECRET_MASK,
    SecretError,
    SecretProbeResult,
    SecretProvider,
    SecretRevealAuditEvent,
    SecretRevealAuthority,
    SecretRevealErrorKind,
    SecretRevealFailure,
    SecretRevealLimits,
    SecretRevealScope,
    SecretRevealToken,
    SecretResolver,
    SecretResult,
    SecretValue,
    reveal_error_message,
)


PLAINTEXT = "hunter2-do-not-leak"


class MapSecretProvider(SecretProvider):
    def __init__(self) -> None:
        self.calls = 0

    def resolve(self, provider: str, path: str) -> SecretResult:
        self.calls += 1
        if provider == "vault" and path == "token":
            return SecretResult.success(PLAINTEXT)
        return SecretResult.failure(SecretError.NOT_FOUND)

    def configured_providers(self) -> tuple[str, ...]:
        return ("vault",)

    def probe(self, provider: str) -> SecretProbeResult:
        return (
            SecretProbeResult.reachable_result()
            if provider == "vault"
            else SecretProbeResult.failure(SecretError.NOT_FOUND)
        )


class RecordingAudit:
    def __init__(self) -> None:
        self.events: list[SecretRevealAuditEvent] = []
        self.explode = False

    def __call__(self, event: SecretRevealAuditEvent) -> None:
        if self.explode:
            raise RuntimeError("audit sink is hostile")
        self.events.append(event)


def make_secret() -> SecretValue:
    return SecretValue(PLAINTEXT)


def open_scope(authority: SecretRevealAuthority) -> SecretRevealScope:
    scope = authority.open_scope("operator-prompt")
    return scope


# --- parity with the shared redaction surface --------------------------------


def test_secret_mask_is_the_canonical_redaction_mask() -> None:
    assert SECRET_MASK == REDACTION_MASK
    assert SECRET_MASK == "***REDACTED***"


def test_reveal_error_spellings_are_the_cross_runtime_contract() -> None:
    spellings = {
        SecretRevealErrorKind.NONE: "none",
        SecretRevealErrorKind.NOT_AUTHORIZED: "not-authorized",
        SecretRevealErrorKind.SCOPE_CLOSED: "scope-closed",
        SecretRevealErrorKind.SCOPE_EXPIRED: "scope-expired",
        SecretRevealErrorKind.SCOPE_EXHAUSTED: "scope-exhausted",
        SecretRevealErrorKind.INVALID_PURPOSE: "invalid-purpose",
        SecretRevealErrorKind.TOO_LARGE: "too-large",
        SecretRevealErrorKind.INTERNAL: "internal",
    }
    for kind, spelling in spellings.items():
        assert kind.value == spelling
        if kind is not SecretRevealErrorKind.NONE:
            assert spelling in reveal_error_message(kind)
    assert "internal" in reveal_error_message(SecretRevealErrorKind.NONE)


# --- mask by construction across every string sink ----------------------------


def test_string_sinks_yield_only_mask() -> None:
    secret = make_secret()
    assert str(secret) == SECRET_MASK
    assert repr(secret) == f"SecretValue({SECRET_MASK})"
    assert PLAINTEXT not in repr(secret)
    assert format(secret) == SECRET_MASK
    assert format(secret, ">20") == SECRET_MASK
    assert f"{secret}" == SECRET_MASK
    assert f"{secret!r}" == f"SecretValue({SECRET_MASK})"
    assert "%s" % secret == SECRET_MASK  # noqa: S001
    assert secret.masked() == SECRET_MASK
    assert secret.byte_size() == len(PLAINTEXT.encode())
    assert not secret.empty


def test_exception_text_and_process_fatal_rendering_carry_no_value() -> None:
    secret = make_secret()
    error = RuntimeError(f"process-fatal: secret={secret}")
    assert SECRET_MASK in str(error)
    assert PLAINTEXT not in str(error)
    assert PLAINTEXT not in repr(error)
    # The traceback machinery renders repr/str — both masked above.
    try:
        raise error
    except RuntimeError as caught:  # noqa: BLE001
        assert PLAINTEXT not in "".join(
            (str(caught), repr(caught), caught.__class__.__name__)
        )


def test_json_serialization_cannot_leak_the_value() -> None:
    secret = make_secret()
    with pytest.raises(TypeError):
        json.dumps({"credentials": secret})
    # Any ``default`` hook only ever sees the masked forms.
    rendered = json.dumps({"credentials": secret}, default=str)
    assert PLAINTEXT not in rendered
    assert SECRET_MASK in rendered
    rendered = json.dumps([secret], default=lambda item: repr(item))
    assert PLAINTEXT not in rendered
    assert SECRET_MASK in rendered


def test_logging_a_callback_and_debug_paths_yield_mask(
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = make_secret()
    with caplog.at_level(logging.DEBUG, logger="avui.test.hostile"):
        logging.getLogger("avui.test.hostile").debug("token=%s", secret)
        logging.getLogger("avui.test.hostile").debug("token=%r", secret)
    joined = caplog.text
    assert PLAINTEXT not in joined
    assert SECRET_MASK in joined


def test_copy_pickle_and_equality_paths_are_protected() -> None:
    secret = make_secret()
    with pytest.raises(TypeError):
        copy.copy(secret)
    with pytest.raises(TypeError):
        copy.deepcopy(secret)
    with pytest.raises(TypeError):
        pickle.dumps(secret)
    with pytest.raises(TypeError):
        secret == secret  # noqa: B015
    with pytest.raises(TypeError):
        secret != secret  # noqa: B015
    with pytest.raises(TypeError):
        hash(secret)
    with pytest.raises(TypeError):
        {secret: "set-membership"}
    with pytest.raises(TypeError):
        sorted([make_secret(), make_secret()])  # type: ignore[type-var]


def test_hostile_consumer_finds_no_value_through_normal_surfaces() -> None:
    secret = make_secret()
    # No attribute or mapping surface hands out the plaintext; deliberate
    # private-attribute introspection is a documented non-protection.
    with pytest.raises(AttributeError):
        _ = secret.value  # type: ignore[attr-defined] # noqa: B018
    with pytest.raises(TypeError):
        _ = list(secret)  # type: ignore[call-overload]
    with pytest.raises(TypeError):
        _ = bytes(secret)  # type: ignore[call-overload]
    rendered = json.dumps(
        secret, default=lambda item: getattr(item, "value", str(item))
    )
    assert PLAINTEXT not in rendered


def test_clear_zeroizes_and_move_keeps_mask() -> None:
    secret = make_secret()
    moved = secret
    secret.clear()
    assert secret.empty
    assert str(secret) == SECRET_MASK
    assert str(moved) == SECRET_MASK
    with pytest.raises(TypeError):
        SecretValue(b"bytes")  # type: ignore[arg-type]


# --- scoped reveal ------------------------------------------------------------


def test_missing_gate_defaults_to_deny() -> None:
    audit = RecordingAudit()
    authority = SecretRevealAuthority(audit=audit)
    secret = make_secret()
    with pytest.raises(SecretRevealFailure) as denied:
        authority.open_scope("operator-prompt")
    assert denied.value.detail.kind is SecretRevealErrorKind.NOT_AUTHORIZED
    assert denied.value.detail.purpose == "operator-prompt"
    assert PLAINTEXT not in str(denied.value)
    scope = SecretRevealScope()
    with pytest.raises(SecretRevealFailure) as closed:
        scope.reveal(secret, "vault/token")
    assert closed.value.detail.kind is SecretRevealErrorKind.SCOPE_CLOSED
    assert audit.events[-1].outcome == "denied"


def test_authorized_reveal_is_scoped_single_purpose_and_audited() -> None:
    audit = RecordingAudit()
    authority = SecretRevealAuthority(audit=audit)
    authority.set_authorization_gate(lambda purpose: purpose == "operator-prompt")
    secret = make_secret()
    with open_scope(authority) as scope:
        assert scope.live
        assert scope.purpose == "operator-prompt"
        token = scope.reveal(secret, "vault/token")
        assert isinstance(token, SecretRevealToken)
        assert token.valid
        assert token.value == PLAINTEXT
        with pytest.raises(SecretRevealFailure) as exhausted:
            scope.reveal(secret, "vault/token")
        assert exhausted.value.detail.kind is SecretRevealErrorKind.SCOPE_EXHAUSTED
    assert not scope.live
    with pytest.raises(SecretRevealFailure) as stale:
        _ = token.value
    assert stale.value.detail.kind is SecretRevealErrorKind.SCOPE_CLOSED
    assert audit.events[0].outcome == "granted"
    assert audit.events[0].operation == "secrets.reveal.open-scope"
    assert [event.outcome for event in audit.events[1:]] == [
        "granted",
        "denied",
        "granted",  # close-scope
    ]
    assert audit.events[-1].operation == "secrets.reveal.close-scope"


def test_close_and_expiry_invalidate_outstanding_tokens() -> None:
    audit = RecordingAudit()
    now_ms = 1_000
    authority = SecretRevealAuthority(
        SecretRevealLimits(scope_ttl_ms=500),
        audit=audit,
        clock=lambda: now_ms,
    )
    authority.set_authorization_gate(lambda purpose: True)
    secret = make_secret()
    scope = open_scope(authority)
    token = scope.reveal(secret, "vault/token")
    assert token.value == PLAINTEXT
    now_ms += 501
    assert not token.valid
    with pytest.raises(SecretRevealFailure) as expired:
        _ = token.value
    assert expired.value.detail.kind is SecretRevealErrorKind.SCOPE_EXPIRED
    with pytest.raises(SecretRevealFailure) as denied:
        scope.reveal(secret, "vault/token")
    assert denied.value.detail.kind is SecretRevealErrorKind.SCOPE_EXPIRED
    scope.close()
    assert not scope.live
    with pytest.raises(SecretRevealFailure) as closed:
        scope.reveal(secret, "vault/token")
    assert closed.value.detail.kind is SecretRevealErrorKind.SCOPE_CLOSED


def test_cleared_secret_starves_its_token() -> None:
    audit = RecordingAudit()
    authority = SecretRevealAuthority(audit=audit)
    authority.set_authorization_gate(lambda purpose: True)
    secret = make_secret()
    with open_scope(authority) as scope:
        token = scope.reveal(secret, "vault/token")
        assert token.value == PLAINTEXT
        secret.clear()
        assert token.value == ""
    assert audit.events[-1].operation == "secrets.reveal.close-scope"


def test_purpose_bounds_and_active_scope_capacity() -> None:
    audit = RecordingAudit()
    authority = SecretRevealAuthority(
        SecretRevealLimits(max_active_scopes=2), audit=audit
    )
    authority.set_authorization_gate(lambda purpose: True)
    with pytest.raises(SecretRevealFailure) as empty:
        authority.open_scope("")
    assert empty.value.detail.kind is SecretRevealErrorKind.INVALID_PURPOSE
    with pytest.raises(SecretRevealFailure) as nul:
        authority.open_scope("bad\x00purpose")
    assert nul.value.detail.kind is SecretRevealErrorKind.INVALID_PURPOSE
    with pytest.raises(SecretRevealFailure) as large:
        authority.open_scope("p" * 256)
    assert large.value.detail.kind is SecretRevealErrorKind.TOO_LARGE
    first = authority.open_scope("one")
    second = authority.open_scope("two")
    with pytest.raises(SecretRevealFailure) as capacity:
        authority.open_scope("three")
    assert capacity.value.detail.kind is SecretRevealErrorKind.SCOPE_EXHAUSTED
    first.close()
    third = authority.open_scope("three")
    third.close()
    second.close()


def test_hostile_audit_sink_is_contained_and_value_free() -> None:
    audit = RecordingAudit()
    audit.explode = True
    authority = SecretRevealAuthority(audit=audit)
    authority.set_authorization_gate(lambda purpose: True)
    secret = make_secret()
    with open_scope(authority) as scope:
        token = scope.reveal(secret, "vault/token")
        assert token.value == PLAINTEXT
    audit.explode = False


def test_concurrent_reveal_single_budget_admits_exactly_one() -> None:
    audit = RecordingAudit()
    authority = SecretRevealAuthority(
        SecretRevealLimits(max_reveals_per_scope=1), audit=audit
    )
    authority.set_authorization_gate(lambda purpose: True)
    secret = make_secret()
    scope = open_scope(authority)
    outcomes: list[str] = ["", ""]

    def attempt(index: int) -> None:
        try:
            scope.reveal(secret, "vault/token")
            outcomes[index] = "granted"
        except SecretRevealFailure as failure:
            outcomes[index] = failure.detail.kind.value

    threads = [threading.Thread(target=attempt, args=(index,)) for index in (0, 1)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ["granted", "scope-exhausted"]
    scope.close()


def test_audit_events_never_carry_secret_material() -> None:
    audit = RecordingAudit()
    authority = SecretRevealAuthority(
        SecretRevealLimits(max_reveals_per_scope=4), audit=audit
    )
    authority.set_authorization_gate(lambda purpose: True)
    secret = make_secret()
    for _ in range(2):
        with open_scope(authority) as scope:
            scope.reveal(secret, "vault/token")
            try:
                scope.reveal(secret, "vault/token")
            except SecretRevealFailure:
                pass
    assert audit.events
    for event in audit.events:
        rendered = json.dumps(
            {
                "operation": event.operation,
                "purpose": event.purpose,
                "reference": event.reference,
                "outcome": event.outcome,
                "reason": event.reason,
                "at_ms": event.at_ms,
            }
        )
        assert PLAINTEXT not in rendered
        if event.outcome == "denied":
            assert event.reason
        else:
            assert event.reason == ""


# --- redaction pipeline and resolver integration ------------------------------


def test_redaction_pipeline_masks_nested_secret_values() -> None:
    redactor = Redactor()
    secret = make_secret()
    payload = {
        "credentials": secret,
        "nested": {"items": [secret], "plain": "visible"},
    }
    redacted = cast(JsonObject, redactor.redact(payload))
    assert redacted["credentials"] == REDACTION_MASK
    nested = cast(JsonObject, redacted["nested"])
    assert nested["items"] == [REDACTION_MASK]
    assert nested["plain"] == "visible"
    explicit = cast(JsonObject, redactor.redact_explicit(payload))
    assert explicit["credentials"] == REDACTION_MASK
    rendered = json.dumps(redacted, default=str)
    assert PLAINTEXT not in rendered


def test_resolver_resolve_secret_produces_masked_carrier() -> None:
    provider = MapSecretProvider()
    resolver = SecretResolver(provider)
    secret = resolver.resolve_secret("vault", "token")
    assert str(secret) == SECRET_MASK
    assert provider.calls == 1
    audit = RecordingAudit()
    authority = SecretRevealAuthority(audit=audit)
    authority.set_authorization_gate(lambda purpose: True)
    with open_scope(authority) as scope:
        token = scope.reveal(secret, "vault/token")
        assert token.value == PLAINTEXT
    with pytest.raises(TypeError) as wrong_type:
        resolver.resolve_secret(1, "token")  # type: ignore[arg-type]
    assert "secret reference parts must be text" in str(wrong_type.value)


def test_reopening_does_not_close_an_outstanding_scope() -> None:
    audit = RecordingAudit()
    authority = SecretRevealAuthority(
        SecretRevealLimits(max_active_scopes=2), audit=audit
    )
    authority.set_authorization_gate(lambda purpose: True)
    scope = open_scope(authority)
    reopened = authority.open_scope("operator-prompt")
    assert scope.live
    assert reopened.live
    reopened.close()
    assert scope.live
    scope.close()
    assert not scope.live
    assert authority._active_scopes == 0  # noqa: SLF001
