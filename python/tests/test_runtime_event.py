"""Cross-runtime Schema 5.3 and fail-fast payload conformance (AVUI-EVT-002)."""

from __future__ import annotations

from copy import deepcopy
import json
import math
from pathlib import Path
from typing import Any, cast

import pytest

from avui.runtime import (
    Event,
    EventEmitter,
    EventEmitterOrigin,
    EventError,
    EventErrorKind,
    VirtualClock,
    valid_event_type,
)


_CORPUS_PATH = (
    Path(__file__).resolve().parents[2]
    / "tests"
    / "events"
    / "event_conformance.json"
)


def corpus() -> dict[str, Any]:
    return cast(
        dict[str, Any],
        json.loads(_CORPUS_PATH.read_text(encoding="utf-8")),
    )


def apply_case(
    base: dict[str, Any], test_case: dict[str, Any]
) -> dict[str, Any]:
    record = deepcopy(base)
    record.update(test_case["patch"])
    if "remove" in test_case:
        del record[test_case["remove"]]
    return record


def test_shared_taxonomy_corpus() -> None:
    cases = corpus()
    assert all(valid_event_type(value) for value in cases["valid_types"])
    assert not any(valid_event_type(value) for value in cases["invalid_types"])


def test_shared_schema_corpus_round_trips_canonically() -> None:
    cases = corpus()
    for test_case in cases["valid_cases"]:
        record = apply_case(cases["base"], test_case)
        event = Event.from_json(record)
        assert event.to_json() == record, test_case["name"]
        assert Event.deserialize(event.serialize()).to_json() == record
    for test_case in cases["invalid_cases"]:
        record = apply_case(cases["base"], test_case)
        with pytest.raises(EventError):
            Event.from_json(record)


@pytest.mark.parametrize(
    "payload",
    [
        math.nan,
        math.inf,
        object(),
        (1, 2),
        {"bad": {1, 2}},
        {"surrogate": "\ud800"},
        {"\ud800": 1},
        -(1 << 63) - 1,
        1 << 64,
    ],
)
def test_emitter_rejects_non_json_payload_without_consuming_sequence(
    payload: object,
) -> None:
    calls = 0

    def next_sequence() -> int:
        nonlocal calls
        calls += 1
        return calls

    emitter = EventEmitter(next_sequence, VirtualClock(), "test")
    with pytest.raises(EventError) as caught:
        emitter.emit("timer.fired", payload)
    assert caught.value.kind is EventErrorKind.INVALID_PAYLOAD
    assert calls == 0


def test_payload_cycles_and_excessive_depth_fail_fast() -> None:
    cycle: list[object] = []
    cycle.append(cycle)
    emitter = EventEmitter(lambda: 1, VirtualClock(), "test")
    with pytest.raises(EventError) as caught:
        emitter.emit("timer.fired", cycle)
    assert caught.value.kind is EventErrorKind.INVALID_PAYLOAD

    too_deep: object = None
    for _ in range(65):
        too_deep = [too_deep]
    with pytest.raises(EventError) as caught:
        emitter.emit("timer.fired", too_deep)
    assert caught.value.kind is EventErrorKind.INVALID_PAYLOAD


def test_payload_is_defensively_copied_and_revalidated_after_mutation() -> None:
    original = {"items": [{"value": 1}]}
    event = Event("timer.fired", payload=original)
    original["items"][0]["value"] = 2
    assert event.payload == {"items": [{"value": 1}]}

    event.payload["items"].append(object())
    with pytest.raises(EventError) as caught:
        event.validate()
    assert caught.value.kind is EventErrorKind.INVALID_PAYLOAD
    with pytest.raises(EventError):
        event.to_json()


def test_user_namespace_requires_application_emitter() -> None:
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    framework = EventEmitter(next_sequence, VirtualClock(), "framework")
    with pytest.raises(EventError) as caught:
        framework.emit("user.refresh")
    assert caught.value.kind is EventErrorKind.RESERVED_NAMESPACE
    assert sequence == 0

    application = EventEmitter(
        next_sequence,
        VirtualClock(),
        "application",
        EventEmitterOrigin.APPLICATION,
    )
    assert application.emit("user.refresh").type == "user.refresh"


def test_invalid_envelope_does_not_consume_a_sequence() -> None:
    calls = 0

    def next_sequence() -> int:
        nonlocal calls
        calls += 1
        return calls

    emitter = EventEmitter(next_sequence, VirtualClock(), "test")
    with pytest.raises(EventError) as caught:
        emitter.emit("made.up.type")
    assert caught.value.kind is EventErrorKind.INVALID_TYPE
    assert calls == 0


def test_deserialize_wraps_parser_failures_as_event_errors() -> None:
    with pytest.raises(EventError) as caught:
        Event.deserialize("{")
    assert caught.value.kind is EventErrorKind.INVALID_SHAPE
