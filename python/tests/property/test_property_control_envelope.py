"""Property tests for control envelopes: roundtrip, canonicalization, rejection.

Covers AVUI-TEST-003 / PY-030 property portion for parser/envelope domains
and control canonicalization. Seeds, bounds, and replay instructions: see
``_harness``.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from _harness import (
    Integers,
    JsonValue,
    Lists,
    SampledFrom,
    Text,
    Tuples,
    for_all,
)

from avui.control import (
    ControlEnvelope,
    ControlEnvelopeError,
    ControlErrorCode,
    decode_control_envelope,
    encode_control_envelope,
)
from avui.control.operation_catalog import operation_catalog
from avui.core.address import canonicalize_address

_DESCRIPTORS = operation_catalog().descriptors

_SAFE_ALPHABET = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"
IDENTIFIER = Text(_SAFE_ALPHABET, 1, 12)
_ARGUMENT_KEYS = Text("abcdefghij", 1, 6)


def _address_for(object_class: str, segment: str) -> str:
    if object_class == "app":
        return f"avui://app/{segment}"
    if object_class == "widget":
        return f"avui://app/{segment}/view/{segment}v/widget/{segment}w"
    return f"avui://app/{segment}/{object_class}/{segment}x"


@dataclass(frozen=True)
class EnvelopeCase:
    """One generated envelope input kept as plain data for shrinking."""

    method: str
    target_class: str
    target: str
    arguments: dict
    identifier: str
    trace_id: str
    token: str
    session_id: str | None
    timeout: int | None
    cancellation_token: str | None
    idempotency_key: str | None


class EnvelopeGen:
    """Valid control envelope inputs spanning the whole operation catalog."""

    def draw(self, rng) -> EnvelopeCase:
        descriptor = _DESCRIPTORS[rng.randrange(len(_DESCRIPTORS))]
        target_class = descriptor.target_classes[
            rng.randrange(len(descriptor.target_classes))
        ]
        segment = IDENTIFIER.draw(rng)
        target = _address_for(target_class, segment)
        timeout = rng.choice((None, 500, 1500, 300_000))
        return EnvelopeCase(
            method=descriptor.name,
            target_class=target_class,
            target=target,
            arguments=_draw_arguments(rng),
            identifier=IDENTIFIER.draw(rng),
            trace_id=IDENTIFIER.draw(rng),
            token="tok-" + IDENTIFIER.draw(rng),
            session_id=IDENTIFIER.draw(rng) if rng.random() < 0.5 else None,
            timeout=timeout,
            cancellation_token=(
                "c-" + IDENTIFIER.draw(rng) if rng.random() < 0.3 else None
            ),
            idempotency_key=(
                "i-" + IDENTIFIER.draw(rng) if rng.random() < 0.3 else None
            ),
        )

    def shrink(self, value: EnvelopeCase):
        for field in ("identifier", "trace_id"):
            for replacement in IDENTIFIER.shrink(getattr(value, field)):
                yield replace(value, **{field: replacement})
        for replacement in IDENTIFIER.shrink(
            value.target.removeprefix("avui://app/")
        ):
            candidate = replace(value, target=_address_for(value.target_class, replacement))
            try:
                canonicalize_address(candidate.target)
            except Exception:
                continue
            yield candidate


def _draw_arguments(rng) -> dict[str, object]:
    count = rng.randint(0, 3)
    return {
        _ARGUMENT_KEYS.draw(rng): JsonValue(max_depth=1, max_size=2).draw(rng)
        for _ in range(count)
    }


def _build(case: EnvelopeCase) -> ControlEnvelope:
    return ControlEnvelope(
        id=case.identifier,
        method=case.method,
        target=case.target,
        arguments=case.arguments,
        trace_id=case.trace_id,
        capability_token=case.token,
        session_id=case.session_id,
        timeout_ms=case.timeout,
        cancellation_token=case.cancellation_token,
        idempotency_key=case.idempotency_key,
    )


def test_envelope_json_roundtrip_is_stable() -> None:
    """to_json -> from_json -> to_json is a fixed point for valid envelopes."""

    def check(case: EnvelopeCase) -> None:
        envelope = _build(case)
        document = envelope.to_json()
        reparsed = ControlEnvelope.from_json(document)
        assert reparsed.to_json() == document
        # Target canonicalization: stored target is the canonical spelling.
        assert envelope.target == canonicalize_address(case.target)
        payload = encode_control_envelope(envelope)
        assert encode_control_envelope(envelope) == payload
        decoded = decode_control_envelope(payload)
        assert decoded.to_json() == document

    for_all(EnvelopeGen(), check, label="envelope/roundtrip", max_cases=200)


def test_envelope_timeout_is_clamped_to_descriptor_policy() -> None:
    """Effective timeouts stay inside the descriptor's [min, max] window."""

    def check(case: tuple[str, int]) -> None:
        method, requested = case
        descriptor = operation_catalog().descriptor(method)
        target_class = descriptor.target_classes[0]
        envelope = _build(
            EnvelopeCase(
                method=method,
                target_class=target_class,
                target=_address_for(target_class, "t"),
                arguments={},
                identifier="id",
                trace_id="tr",
                token="tok-t",
                session_id=None,
                timeout=requested,
                cancellation_token=None,
                idempotency_key=None,
            )
        )
        assert envelope.timeout_ms is not None
        assert descriptor.timeout.minimum_ms <= envelope.timeout_ms
        assert envelope.timeout_ms <= descriptor.timeout.maximum_ms

    gen = Tuples(
        SampledFrom(tuple(descriptor.name for descriptor in _DESCRIPTORS)),
        Integers(500, 300_000),
    )
    for_all(gen, check, label="envelope/timeout clamp", max_cases=200)


def test_envelope_rejects_malformed_documents() -> None:
    """Corrupted envelopes fail with typed control errors, never crash."""

    def check(pair: tuple[EnvelopeCase, int]) -> None:
        case, mutation = pair
        envelope = _build(case)
        document = envelope.to_json()
        if mutation == 0:
            document["method"] = "definitely.not.an.operation"
        elif mutation == 1:
            document["target"] = "not an avui address"
        elif mutation == 2:
            document["timeoutMs"] = 499
        elif mutation == 3:
            del document["id"]
        elif mutation == 4:
            document["arguments"] = {"x": float("nan")}
        try:
            ControlEnvelope.from_json(document)
        except ControlEnvelopeError as error:
            assert error.code in {
                ControlErrorCode.VALIDATION_FAILED,
                ControlErrorCode.UNSUPPORTED_VERSION,
                ControlErrorCode.ADDRESS_UNRESOLVABLE,
            }
        else:
            raise AssertionError(f"mutation {mutation} accepted: {document!r}")

    gen = Tuples(EnvelopeGen(), Integers(0, 4))
    for_all(gen, check, label="envelope/malformed rejection", max_cases=200)


def test_envelope_decode_rejects_duplicate_keys_and_nonfinite() -> None:
    """Raw JSON with duplicate keys or NaN constants is refused up front."""

    def check(case: EnvelopeCase) -> None:
        envelope = _build(case)
        base = json.dumps(envelope.to_json(), ensure_ascii=False)
        duplicated = base[:-1] + ', "id": "dup"}'
        assert _decode_error(duplicated)
        nan_payload = json.dumps(
            {**envelope.to_json(), "arguments": {"x": float("nan")}},
            ensure_ascii=False,
        )
        assert _decode_error(nan_payload)

    for_all(EnvelopeGen(), check, label="envelope/raw json guards", max_cases=120)


def _decode_error(payload: str) -> bool:
    try:
        decode_control_envelope(payload)
    except ControlEnvelopeError:
        return True
    return False


def _thaw(value: object) -> object:
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, str):
        return [_thaw(item) for item in value]
    return value


def test_envelope_arguments_survive_freeze_thaw_exactly() -> None:
    """Argument JSON values are preserved exactly through freeze/thaw."""

    def check(arguments: dict) -> None:
        envelope = _build(
            EnvelopeCase(
                method="inspect",
                target_class="app",
                target="avui://app/t",
                arguments=arguments,
                identifier="id",
                trace_id="tr",
                token="tok-t",
                session_id=None,
                timeout=None,
                cancellation_token=None,
                idempotency_key=None,
            )
        )
        payload = encode_control_envelope(envelope)
        decoded = decode_control_envelope(payload)
        assert _thaw(decoded.arguments) == arguments

    gen = Lists(
        Tuples(_ARGUMENT_KEYS, JsonValue(max_depth=2, max_size=2)), 0, 4
    ).map(dict)
    for_all(gen, check, label="envelope/argument fidelity", max_cases=200)
