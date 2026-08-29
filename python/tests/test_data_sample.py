"""Schema 7.1 sample-envelope conformance and isolation."""

from __future__ import annotations

import json
import math
from typing import Any

import pytest

from avui.data import (
    Sample,
    SampleError,
    SampleQuality,
    valid_provider_address,
)


SOURCE = "avui://app/ops/provider/container_stats"


def make_sample(**changes: Any) -> Sample:
    fields: dict[str, Any] = {
        "value": {
            "container": "web",
            "cpu_pct": 12.4,
            "mem_bytes": 402653184,
        },
        "timestamp_ms": 88123412,
        "wall_timestamp_ms": 1787702400123,
        "sequence": 1042,
        "source_id": SOURCE,
        "quality": SampleQuality.GOOD,
        "metadata": {
            "duration_ms": 38,
            "exit_code": 0,
            "malformed": 0,
            "records": 17,
        },
    }
    fields.update(changes)
    return Sample(**fields)


def test_sample_round_trip_is_canonical_and_cross_runtime_exact() -> None:
    sample = make_sample()
    expected = (
        '{"$schema":"avui.sample/v1","metadata":{"duration_ms":38,'
        '"exit_code":0,"malformed":0,"records":17},"quality":"good",'
        '"sequence":1042,"source_id":"avui://app/ops/provider/'
        'container_stats","timestamp_ms":88123412,"value":{"container":'
        '"web","cpu_pct":12.4,"mem_bytes":402653184},'
        '"wall_timestamp_ms":1787702400123}'
    )
    assert sample.serialize() == expected
    assert Sample.deserialize(expected) == sample
    assert Sample.from_json(json.loads(expected)) == sample


def test_sample_optional_wall_time_serializes_as_null() -> None:
    sample = make_sample(wall_timestamp_ms=None)
    assert sample.to_json()["wall_timestamp_ms"] is None
    document = sample.to_json()
    del document["wall_timestamp_ms"]
    assert Sample.from_json(document).wall_timestamp_ms is None


def test_sample_structured_fields_are_isolated_on_input_and_access() -> None:
    value = {"rows": [{"id": 1}]}
    metadata = {"facts": {"count": 1}}
    sample = make_sample(value=value, metadata=metadata)

    value["rows"][0]["id"] = 99
    metadata["facts"]["count"] = 99
    projected_value = sample.value
    projected_metadata = sample.metadata
    projected_value["rows"][0]["id"] = 42
    projected_metadata["facts"]["count"] = 42

    assert sample.value == {"rows": [{"id": 1}]}
    assert sample.metadata == {"facts": {"count": 1}}
    document = sample.to_json()
    document["value"]["rows"].clear()
    assert sample.value == {"rows": [{"id": 1}]}


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"timestamp_ms": -1}, "timestamp_ms"),
        ({"timestamp_ms": True}, "timestamp_ms"),
        ({"timestamp_ms": 2**63}, "timestamp_ms"),
        ({"wall_timestamp_ms": -1}, "wall_timestamp_ms"),
        ({"wall_timestamp_ms": True}, "wall_timestamp_ms"),
        ({"sequence": -1}, "sequence"),
        ({"sequence": True}, "sequence"),
        ({"sequence": 2**64}, "sequence"),
        ({"source_id": "avui://app/ops/widget/x"}, "source_id"),
        ({"source_id": "avui://app/%6fps/provider/x"}, "source_id"),
        ({"quality": "good"}, "quality"),
        ({"metadata": []}, "metadata"),
        ({"metadata": {1: "not a JSON object key"}}, "object key"),
        ({"value": (1, 2)}, "unsupported tuple"),
        ({"value": math.nan}, "non-finite"),
        ({"value": math.inf}, "non-finite"),
        ({"value": 2**65}, "integer outside"),
    ],
)
def test_sample_rejects_non_exact_envelopes(
    changes: dict[str, Any], message: str
) -> None:
    with pytest.raises(SampleError, match=message):
        make_sample(**changes)


@pytest.mark.parametrize(
    "payload",
    [
        "[]",
        "{}",
        '{"$schema":"wrong"}',
        '{"$schema":"avui.sample/v1","value":NaN}',
        "not-json",
        b'"\xff"',
    ],
)
def test_sample_deserialize_rejects_invalid_documents(payload: str | bytes) -> None:
    with pytest.raises(SampleError):
        Sample.deserialize(payload)


def test_sample_deserialize_requires_typed_fields() -> None:
    document = make_sample().to_json()
    document["timestamp_ms"] = 1.5
    with pytest.raises(SampleError, match="timestamp_ms"):
        Sample.from_json(document)
    document = make_sample().to_json()
    document["sequence"] = "1042"
    with pytest.raises(SampleError, match="sequence"):
        Sample.from_json(document)
    document = make_sample().to_json()
    document["quality"] = "unknown"
    with pytest.raises(SampleError, match="quality"):
        Sample.from_json(document)


def test_provider_address_validation_requires_canonical_segments() -> None:
    assert valid_provider_address(SOURCE)
    assert valid_provider_address("avui://app/caf%C3%A9/provider/m%C3%A9tricas")
    assert not valid_provider_address("avui://app/caf%c3%a9/provider/x")
    assert valid_provider_address("avui://app/a%2Fb/provider/x")
    assert not valid_provider_address("avui://app/a/b/provider/x")
    assert not valid_provider_address("avui://app//provider/x")
    assert not valid_provider_address("avui://app/x/provider/")
    assert not valid_provider_address("avui://app/x/provider/x/extra")
