from __future__ import annotations

import json
from pathlib import Path
from typing import cast

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
import pytest

from avui.control import (
    ControlEnvelope,
    ControlEnvelopeError,
    ControlErrorCode,
    decode_control_envelope,
    encode_control_envelope,
)

ROOT = Path(__file__).resolve().parents[2]


def _corpus() -> dict[str, object]:
    value = json.loads(
        (ROOT / "tests/control/envelopes.json").read_text(encoding="utf-8")
    )
    assert isinstance(value, dict)
    return value


def _fixtures(name: str) -> list[dict[str, object]]:
    selected = _corpus()[name]
    assert isinstance(selected, list)
    assert all(isinstance(value, dict) for value in selected)
    return cast(list[dict[str, object]], selected)


# Covers AVUI-CTL-015 (envelope leg): every invocation travels in the
# Schema 11.1 envelope with required fields validated pre-execution.
def test_published_schema_is_packaged_identically_and_accepts_valid_corpus() -> None:
    published_text = (ROOT / "schemas/avui.control.v1.schema.json").read_text(
        encoding="utf-8"
    )
    packaged_text = (
        ROOT / "python/avui/schemas/avui.control.v1.schema.json"
    ).read_text(encoding="utf-8")
    assert packaged_text == published_text
    schema = json.loads(published_text)
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    for fixture in _fixtures("valid"):
        validator.validate(fixture["document"])


def test_shared_valid_corpus_normalizes_and_round_trips() -> None:
    for fixture in _fixtures("valid"):
        document = fixture["document"]
        expected = fixture.get("normalized", document)
        envelope = ControlEnvelope.from_json(document)
        assert envelope.to_json() == expected, fixture["name"]
        assert (
            decode_control_envelope(encode_control_envelope(envelope)).to_json()
            == expected
        ), fixture["name"]


def test_shared_invalid_corpus_reports_canonical_error_codes() -> None:
    for fixture in _fixtures("invalid"):
        with pytest.raises(ControlEnvelopeError) as caught:
            if "payload" in fixture:
                decode_control_envelope(cast(str, fixture["payload"]))
            else:
                ControlEnvelope.from_json(fixture["document"])
        assert caught.value.code.value == fixture["code"], fixture["name"]


def test_default_timeout_and_arguments_are_immutable() -> None:
    envelope = ControlEnvelope.from_json(
        {
            "envelope": "avui.control/v1",
            "id": "req-immutable",
            "method": "inspect",
            "target": "avui://app/demo",
            "arguments": {"nested": {"values": [1, 2]}},
            "traceId": "trace-immutable",
        }
    )
    assert envelope.effective_timeout_ms == 2000
    nested = cast(dict[str, object], envelope.arguments["nested"])
    with pytest.raises(TypeError):
        nested["changed"] = True


def test_oversize_is_rejected_before_json_parsing() -> None:
    with pytest.raises(ControlEnvelopeError) as caught:
        decode_control_envelope("{" + ("x" * 1024), max_bytes=1024)
    assert caught.value.code is ControlErrorCode.VALIDATION_FAILED
    assert "ceiling" in str(caught.value)


def test_nonfinite_and_excessive_nesting_are_rejected() -> None:
    base: dict[str, object] = {
        "envelope": "avui.control/v1",
        "id": "req-bounds",
        "method": "inspect",
        "target": "avui://app/demo",
        "arguments": {"value": float("nan")},
        "traceId": "trace-bounds",
    }
    with pytest.raises(ControlEnvelopeError):
        ControlEnvelope.from_json(base)

    nested: dict[str, object] = {}
    cursor = nested
    for _ in range(66):
        child: dict[str, object] = {}
        cursor["child"] = child
        cursor = child
    base["arguments"] = nested
    with pytest.raises(ControlEnvelopeError):
        ControlEnvelope.from_json(base)
