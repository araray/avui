"""Focused tests for the scoped observation tap (AVUI-TEST-044).

Covers the opt-in scope (typed not-started record, capture only while open),
the bounded 4096-record ring with counted visible overflow, ordinary
payload redaction, record identity with what record/replay persists
(AVUI-TEST-035 roundtrip), and the zero-behavioral-effect guarantee with
no tap open and after close.
"""

from __future__ import annotations


import pytest

from avui import ArgumentError, LifecycleError
from avui.data.redaction import REDACTION_MASK
from avui.errors import validate_error_record
from avui.persistence.recording import ApplicationRecorder, load_recording
from avui.runtime.event import Event
from avui.testing import HeadlessHarness
from avui.testing.events import (
    DEFAULT_TAP_CAPACITY,
    EventTap,
    observe_events,
)
from avui.widgets import Label


def _delivered_events() -> list[Event]:
    return [
        Event("input.key.pressed", seq=1, ts_ms=1, payload={"key": "A"}),
        Event("input.text", seq=2, ts_ms=2, payload={"text": "hi"}),
        Event(
            "input.key.pressed",
            seq=3,
            ts_ms=3,
            payload={"key": "X"},
        ),
        Event(
            "input.text",
            seq=4,
            ts_ms=4,
            payload={"text": "x", "token": "s3cr3t-token", "note": "plain"},
        ),
    ]


def test_tap_default_capacity_is_the_bounded_ring_4096() -> None:
    assert DEFAULT_TAP_CAPACITY == 4096
    tap = EventTap()
    assert tap.capacity == 4096
    assert tap.events == ()
    assert tap.overflow_count == 0
    assert tap.to_json() == {
        "capacity": 4096,
        "captured": 0,
        "observed": 0,
        "overflow": 0,
    }


def test_tap_ring_evicts_oldest_and_counts_overflow_visibly() -> None:
    tap = EventTap(capacity=4)
    events = _delivered_events()
    more = events + [
        Event("input.text", seq=5 + index, ts_ms=5 + index, payload={"text": "z"})
        for index in range(2)
    ]
    for event in more:
        tap.observe(event)

    assert tap.observed_count == 6
    assert tap.overflow_count == 2
    assert [record["seq"] for record in tap.events] == [3, 4, 5, 6]
    assert tap.to_json() == {
        "capacity": 4,
        "captured": 4,
        "observed": 6,
        "overflow": 2,
    }


def test_tap_rejects_invalid_capacity() -> None:
    for capacity in (0, -1, "4096", 40.96, None):
        with pytest.raises(ArgumentError):
            EventTap(capacity)  # type: ignore[arg-type]


def test_tap_applies_ordinary_payload_redaction() -> None:
    tap = EventTap()
    for event in _delivered_events():
        tap.observe(event)
    sensitive = tap.events[3]
    assert sensitive["payload"] == {
        "text": "x",
        "token": REDACTION_MASK,
        "note": "plain",
    }
    for record in tap.events:
        assert "s3cr3t" not in repr(record)


def test_tap_records_are_schema_53_event_documents() -> None:
    tap = EventTap()
    for event in _delivered_events():
        tap.observe(event)
    for record in tap.events:
        assert set(record) == {
            "$schema",
            "type",
            "seq",
            "ts_ms",
            "source",
            "target",
            "payload",
            "modifiers",
            "phase",
            "handled",
            "default_prevented",
            "trace_id",
        }
        assert record["$schema"] == "avui.event/v1"
        # The record revalidates as the event it captured.
        assert Event.from_json(record).to_json() == record


def test_tap_records_equal_record_replay_persistence(tmp_path) -> None:
    """A tap record is exactly what record/replay persists (TEST-035)."""

    events = _delivered_events()
    recorder = ApplicationRecorder(
        application_id="observe-app",
        application_version="1.0.0",
        configuration={"surface": "headless"},
    )
    for event in events:
        assert recorder.capture_input(event)
    tap = EventTap()
    for event in events:
        tap.observe(event)

    path = tmp_path / "recording.json"
    recorder.finalize(path)
    recording = load_recording(path)

    persisted = [event.to_json() for event in recording.inputs]
    assert persisted == list(tap.events)


def test_observe_events_requires_a_started_harness() -> None:
    harness = HeadlessHarness(Label("start"))
    with pytest.raises(LifecycleError) as raised:
        observe_events(harness)
    error = raised.value
    assert error.code == "testing.harness_not_started"
    record = error.to_error_record()
    validate_error_record(record)
    assert record["code"] == "testing.harness_not_started"


@pytest.mark.asyncio
async def test_observe_events_is_scoped_and_captures_delivered_events() -> None:
    harness = HeadlessHarness(Label("start"))
    async with harness:
        session = harness.application._owners.session
        original_handler = session._event_handler
        tap = observe_events(harness, capacity=64)
        assert tap.open
        assert session._event_handler is not original_handler

        harness.inject_key("T")
        harness.inject_text("tap")
        await harness.settle()
        assert [record["type"] for record in tap.events] == [
            "input.key.pressed",
            "input.text",
        ]
        assert tap.events[0]["seq"] >= 1
        assert tap.events[0]["ts_ms"] >= 1

        tap.close()
        assert not tap.open
        assert session._event_handler is original_handler

        # No tap open: injection still delivers and nothing is captured.
        harness.inject_key("U")
        await harness.settle()
        assert len(tap.events) == 2
        await harness.stop()


@pytest.mark.asyncio
async def test_no_open_tap_leaves_runtime_behavior_untouched() -> None:
    """With a tap open — and with none — the run must behave identically.

    Both arms install the same delivery spy on the session's event
    handler, so any swallowed or duplicated delivery by the tap shows up
    as a divergence between the arms.
    """

    async def run(with_tap: bool) -> tuple[str, int, int, list[dict], int]:
        harness = HeadlessHarness(Label("start"))
        async with harness:
            session = harness.application._owners.session
            original = session._event_handler
            seen: list[dict] = []

            def spy(event: Event) -> None:
                seen.append(event.to_json())
                original(event)

            session.set_event_handler(spy)
            tap = observe_events(harness) if with_tap else None

            harness.inject_key("A")
            harness.inject_text("one")
            await harness.settle()
            frames_after_input = len(harness.frames)
            if tap is not None:
                tap.close()
            harness.inject_key("B")
            harness.inject_text("two")
            await harness.settle()
            frames_after_close = len(harness.frames)
            plain = harness.plain_text
            captured = len(tap.events) if tap is not None else 0
            delivered = list(seen)
            await harness.stop()
            return plain, frames_after_input, frames_after_close, delivered, captured

    plain_a, frames_a1, frames_a2, delivered_a, captured_a = await run(False)
    plain_b, frames_b1, frames_b2, delivered_b, captured_b = await run(True)

    # Identical delivery, identical rendering, with and without the tap.
    assert delivered_a == delivered_b
    assert len(delivered_b) == 4
    assert plain_a == plain_b
    assert frames_a1 == frames_b1
    assert frames_a2 == frames_b2
    # The tap saw exactly the two events injected while it was open, and
    # those records equal what the real handler received.
    assert captured_a == 0
    assert captured_b == 2


@pytest.mark.asyncio
async def test_observe_events_context_manager_form_closes_on_exit() -> None:
    harness = HeadlessHarness(Label("start"))
    async with harness:
        with observe_events(harness) as tap:
            harness.inject_text("scoped")
            await harness.settle()
            assert tap.open
        assert not tap.open
        assert [record["type"] for record in tap.events] == ["input.text"]
        harness.inject_text("later")
        await harness.settle()
        assert len(tap.events) == 1
        await harness.stop()
    assert harness.exit_code == 0
