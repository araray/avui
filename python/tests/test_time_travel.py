"""Bounded time-travel buffer (AVUI-OBS-015/016; spec file 13 §14.4.3).

Focused behavior tests plus the shared cross-runtime corpus at
tests/timetravel/ (byte-identical with the native implementation).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from avui.core import Point, Size
from avui.data import Sample
from avui.data.redaction import RedactionPolicy
from avui.errors import ArgumentError
from avui.observability.time_travel import (
    DEFAULT_EVENT_CAPACITY,
    DEFAULT_FRAME_CAPACITY,
    DEFAULT_PROVIDER_DELTA_CAPACITY,
    SCRUB_STATE_SCHEMA,
    TimeTravelBuffer,
    TimeTravelError,
    canonical_scrub_state,
)
from avui.persistence.recording import (
    ApplicationRecorder,
    RecordingMetadata,
    decode_recording,
    verify_recording,
)
from avui.render import Cell, Cursor, DisplayList, RunOp, Style
from avui.runtime import Event

CORPUS = Path(__file__).resolve().parents[2] / "tests" / "timetravel"


def event(seq: int, ts_ms: int = 0, payload: object = None, trace: str = "tt-trace") -> Event:
    return Event(
        type="input.key.pressed",
        seq=seq,
        ts_ms=ts_ms,
        source="backend:headless",
        payload=payload,
        trace_id=trace,
    )


def sample(sequence: int, timestamp_ms: int = 0) -> Sample:
    return Sample(
        value={"price": sequence},
        timestamp_ms=timestamp_ms,
        sequence=sequence,
        source_id="avui://app/hello/provider/price",
    )


def frame(seq: int, title: str = "TT frame") -> DisplayList:
    style = Style()
    cells = tuple(Cell(grapheme=character, width=1, style=style) for character in "Hello")
    return DisplayList(
        seq=seq,
        epoch=0,
        size=Size(8, 3),
        ops=(RunOp(at=Point(0, 0), style=style, cells=cells),),
        cursor=Cursor(at=Point(len("Hello"), 0)),
        title=title,
    )


def filled_buffer(frames: int = 3) -> TimeTravelBuffer:
    buffer = TimeTravelBuffer()
    for seq in range(1, frames + 1):
        buffer.capture_event(event(seq, seq))
        buffer.capture_frame(seq * 10, frame(seq))
    return buffer


# --- bounds and capture -----------------------------------------------------


def test_defaults_match_the_specified_bounds() -> None:
    buffer = TimeTravelBuffer()
    state = buffer.scrub_state()
    assert state["bounds"] == {
        "eventCapacity": DEFAULT_EVENT_CAPACITY,
        "providerDeltaCapacity": DEFAULT_PROVIDER_DELTA_CAPACITY,
        "frameCapacity": DEFAULT_FRAME_CAPACITY,
        "maxAgeMs": None,
    }
    assert state["$schema"] == SCRUB_STATE_SCHEMA
    assert state["open"] is True
    assert state["cursor"] == {"live": True, "index": None, "seq": None}


@pytest.mark.parametrize(
    "kwargs",
    [
        {"event_capacity": 0},
        {"event_capacity": DEFAULT_EVENT_CAPACITY + 1},
        {"provider_delta_capacity": 0},
        {"frame_capacity": DEFAULT_FRAME_CAPACITY + 1},
        {"max_age_ms": 0},
    ],
)
def test_invalid_bounds_are_rejected_before_side_effects(kwargs: dict) -> None:
    with pytest.raises(ArgumentError):
        TimeTravelBuffer(**kwargs)


def test_capture_is_bounded_with_visible_eviction() -> None:
    buffer = TimeTravelBuffer(event_capacity=2, frame_capacity=2)
    for seq in range(1, 4):
        buffer.capture_event(event(seq))
    buffer.capture_frame(10, frame(1))
    buffer.capture_frame(20, frame(2))
    buffer.capture_frame(30, frame(3))
    state = buffer.scrub_state()
    assert state["counts"] == {"events": 2, "providerDeltas": 0, "frames": 2}
    assert state["eviction"] == {"events": 1, "providerDeltas": 0, "frames": 1}
    assert state["range"] == {
        "oldestSeq": 2,
        "newestSeq": 3,
        "oldestTickMs": 20,
        "newestTickMs": 30,
    }


def test_sequences_must_be_strictly_increasing_and_rejection_is_atomic() -> None:
    buffer = TimeTravelBuffer()
    buffer.capture_event(event(5))
    with pytest.raises(TimeTravelError) as error:
        buffer.capture_event(event(5))
    assert error.value.code == "observability.time_travel_sequence"
    assert buffer.scrub_state()["counts"]["events"] == 1
    with pytest.raises(TimeTravelError):
        buffer.capture_event(event(4))
    buffer.capture_provider_delta(sample(1))
    with pytest.raises(TimeTravelError):
        buffer.capture_provider_delta(sample(1))
    assert buffer.scrub_state()["counts"]["providerDeltas"] == 1
    buffer.capture_frame(0, frame(1))
    with pytest.raises(TimeTravelError):
        buffer.capture_frame(50, frame(1))
    assert buffer.scrub_state()["counts"]["frames"] == 1
    # The event sequence domain spans frames, not per-frame windows.
    with pytest.raises(TimeTravelError):
        buffer.capture_event(event(1))
    buffer.capture_event(event(6))


def test_frame_freezes_its_causative_event_window() -> None:
    buffer = TimeTravelBuffer()
    buffer.capture_event(event(1, trace="trace-a"))
    buffer.capture_event(event(2, trace="trace-a"))
    buffer.capture_frame(10, frame(1))
    buffer.capture_event(event(3, trace="trace-b"))
    evidence = buffer.evidence_window(1)
    assert len(evidence) == 1
    assert (evidence[0].first_event_seq, evidence[0].last_event_seq) == (1, 2)
    assert [item.seq for item in evidence[0].causative_events] == [1, 2]
    buffer.capture_frame(20, frame(2))
    evidence = buffer.evidence_window(2)
    assert evidence[1].first_event_seq == 3
    assert [item.trace_id for item in evidence[1].causative_events] == ["trace-b"]


def test_age_bound_evicts_old_frames_only() -> None:
    buffer = TimeTravelBuffer(frame_capacity=10, max_age_ms=100)
    for seq in range(1, 6):
        buffer.capture_frame((seq - 1) * 50, frame(seq))
    state = buffer.scrub_state()
    assert state["eviction"]["frames"] == 2
    assert state["range"]["oldestTickMs"] == 100
    assert state["range"]["newestTickMs"] == 200


def test_redaction_runs_before_entry_and_is_advertised() -> None:
    buffer = TimeTravelBuffer(
        redaction_policy=RedactionPolicy(secret_values=("tok-123",))
    )
    buffer.capture_event(event(1, payload={"password": "hunter2"}))
    buffer.capture_provider_delta(
        Sample(
            value={"price": 1},
            timestamp_ms=0,
            sequence=1,
            source_id="avui://app/hello/provider/price",
            metadata={"token": "tok-123"},
        )
    )
    buffer.capture_frame(0, frame(1, "session tok-123"))
    assert buffer.scrub_state()["redactionApplied"] is True
    evidence = buffer.evidence_window(1)[0]
    assert [item.seq for item in evidence.causative_events] == [1]
    assert evidence.causative_events[0].payload == {"password": "***REDACTED***"}
    # No secret survives anywhere in the projected state or evidence.
    projected = json.dumps(
        [buffer.scrub_state(), [item.to_json() for item in buffer.evidence_window(3)]]
    )
    assert "hunter2" not in projected
    assert "tok-123" not in projected


# --- scrub cursor -----------------------------------------------------------


def test_scrub_requires_retained_frames() -> None:
    buffer = TimeTravelBuffer()
    with pytest.raises(TimeTravelError) as error:
        buffer.scrub_oldest()
    assert error.value.code == "observability.time_travel_scrub_range"
    with pytest.raises(TimeTravelError):
        buffer.scrub_to_index(0)
    buffer.scrub_newest()
    assert buffer.cursor_live
    buffer.capture_frame(0, frame(1))
    buffer.scrub_oldest()
    assert (buffer.cursor_seq(), buffer.cursor_index()) == (1, 0)
    with pytest.raises(TimeTravelError):
        buffer.scrub_backward(1)
    assert buffer.cursor_seq() == 1
    buffer.scrub_newest()
    with pytest.raises(TimeTravelError):
        buffer.scrub_to_seq(9)
    assert buffer.cursor_live


def test_scrub_steps_inside_and_fails_outside_the_range() -> None:
    buffer = filled_buffer(3)
    buffer.scrub_to_index(1)
    assert buffer.cursor_seq() == 2
    buffer.scrub_forward(1)
    assert buffer.cursor_seq() == 3
    with pytest.raises(TimeTravelError):
        buffer.scrub_forward(1)
    assert buffer.cursor_seq() == 3
    buffer.scrub_backward(2)
    assert buffer.cursor_seq() == 1
    with pytest.raises(TimeTravelError):
        buffer.scrub_backward(1)
    buffer.scrub_to_seq(3)
    assert buffer.cursor_index() == 2
    with pytest.raises(TimeTravelError) as error:
        buffer.scrub_to_seq(99)
    assert error.value.code == "observability.time_travel_scrub_range"


def test_cursor_clamps_forward_on_eviction() -> None:
    buffer = TimeTravelBuffer(frame_capacity=2)
    for seq in range(1, 4):
        buffer.capture_frame((seq - 1) * 10, frame(seq))
    buffer.scrub_to_seq(2)
    assert buffer.cursor_seq() == 2
    buffer.capture_frame(30, frame(4))
    assert buffer.cursor_seq() == 3
    assert buffer.cursor_index() == 0


def test_scrubbing_never_mutates_retention() -> None:
    buffer = filled_buffer(3)
    before = buffer.scrub_state()
    buffer.scrub_oldest()
    buffer.scrub_forward()
    buffer.scrub_backward()
    buffer.scrub_to_index(2)
    after = buffer.scrub_state()
    assert before["counts"] == after["counts"]
    assert before["eviction"] == after["eviction"]
    assert before["range"] == after["range"]


def test_evidence_window_is_bounded_by_the_frame_capacity() -> None:
    buffer = filled_buffer(3)
    assert len(buffer.evidence_window(0)) == 0
    assert len(buffer.evidence_window(10)) == 3
    with pytest.raises(ArgumentError):
        buffer.evidence_window(DEFAULT_FRAME_CAPACITY + 1)


# --- lifecycle --------------------------------------------------------------


def test_close_is_terminal_and_idempotent_but_reads_survive() -> None:
    buffer = filled_buffer(1)
    buffer.close()
    buffer.close()
    with pytest.raises(TimeTravelError) as error:
        buffer.capture_event(event(2))
    assert error.value.code == "observability.time_travel_state"
    with pytest.raises(TimeTravelError):
        buffer.reset()
    assert buffer.scrub_state()["counts"]["events"] == 1
    assert len(buffer.evidence_window(1)) == 1


def test_reset_clears_every_retained_entry_and_counter() -> None:
    buffer = TimeTravelBuffer(event_capacity=1)
    buffer.capture_event(event(1))
    buffer.capture_event(event(2))
    buffer.capture_frame(0, frame(1))
    buffer.scrub_oldest()
    buffer.reset()
    state = buffer.scrub_state()
    assert state["counts"] == {"events": 0, "providerDeltas": 0, "frames": 0}
    assert state["eviction"] == {"events": 0, "providerDeltas": 0, "frames": 0}
    assert state["cursor"]["live"] is True
    assert state["open"] is True


# --- save -------------------------------------------------------------------


def test_save_round_trips_through_the_recording_codec(tmp_path: Path) -> None:
    buffer = TimeTravelBuffer()
    buffer.capture_event(event(1, payload={"key": "a"}, trace="trace-1"))
    buffer.capture_provider_delta(sample(1))
    buffer.capture_frame(10, frame(1, "TT save"))
    recorder = ApplicationRecorder(
        application_id="com.example.avui-hello",
        application_version="1.0.0",
        configuration=None,
        max_bytes=262144,
        implementation_name="avui-cpp",
        implementation_version="0.0.0",
    )
    before = canonical_scrub_state(buffer.scrub_state())
    metadata = buffer.save(tmp_path / "tt.json", recorder)
    assert canonical_scrub_state(buffer.scrub_state()) == before
    assert (metadata.input_events, metadata.provider_samples, metadata.frames) == (1, 1, 1)
    loaded = decode_recording((tmp_path / "tt.json").read_bytes())
    assert loaded.inputs[0].trace_id == "trace-1"
    assert loaded.display[0].title == "TT save"
    verification = verify_recording(loaded)
    assert verification.outcome == "verified-stored"
    assert verification.ok is True


def test_save_finalizes_at_the_empty_horizon(tmp_path: Path) -> None:
    buffer = TimeTravelBuffer()
    recorder = ApplicationRecorder(
        application_id="com.example.avui-hello",
        application_version="1.0.0",
        configuration=None,
        implementation_name="avui-cpp",
        implementation_version="0.0.0",
    )
    metadata = buffer.save(tmp_path / "empty.json", recorder)
    assert isinstance(metadata, RecordingMetadata)
    assert (metadata.input_events, metadata.frames) == (0, 0)
    loaded = decode_recording((tmp_path / "empty.json").read_bytes())
    assert loaded.inputs == ()
    assert loaded.display == ()
    assert verify_recording(loaded).outcome == "no-frames"


def test_save_requires_a_recording_codec(tmp_path: Path) -> None:
    buffer = TimeTravelBuffer()
    with pytest.raises(ArgumentError):
        buffer.save(tmp_path / "x.json", "not-a-recorder")  # type: ignore[arg-type]


# --- shared corpus ----------------------------------------------------------


def test_shared_corpus_reproduces_every_expected_document(
    tmp_path: Path,
) -> None:
    manifest = json.loads((CORPUS / "manifest.json").read_text("utf-8"))
    assert manifest["$schema"] == "avui.time-travel-corpus/v1"
    for row in manifest["scenarios"]:
        name = row["id"]
        inputs = json.loads(
            (CORPUS / row["inputs"]).read_text("utf-8")
        )
        bounds = inputs["bounds"]
        policy = inputs["redactionPolicy"]
        buffer = TimeTravelBuffer(
            event_capacity=bounds.get("eventCapacity") or DEFAULT_EVENT_CAPACITY,
            provider_delta_capacity=bounds.get("providerDeltaCapacity")
            or DEFAULT_PROVIDER_DELTA_CAPACITY,
            frame_capacity=bounds.get("frameCapacity") or DEFAULT_FRAME_CAPACITY,
            max_age_ms=bounds.get("maxAgeMs"),
            redaction_policy=None
            if policy is None
            else RedactionPolicy(
                extra_keys=tuple(policy["extraKeys"]),
                secret_values=tuple(policy["secretValues"]),
                mask=policy["mask"],
            ),
        )
        for capture in inputs["captures"]:
            if "event" in capture:
                buffer.capture_event(Event.from_json(capture["event"]))
            elif "sample" in capture:
                buffer.capture_provider_delta(Sample.from_json(capture["sample"]))
            else:
                encoded = capture["frame"]
                buffer.capture_frame(
                    encoded["tickMs"], DisplayList.from_json(encoded["frame"])
                )
        states = [canonical_scrub_state(buffer.scrub_state())]
        for step in inputs["script"]:
            _apply_step(buffer, step)
            states.append(canonical_scrub_state(buffer.scrub_state()))
        expected_states = json.loads(
            (CORPUS / row["expectedScrubStates"]).read_text("utf-8")
        )["states"]
        assert [
            item.decode("utf-8") + "\n" for item in states
        ] == [
            json.dumps(item, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
            + "\n"
            for item in expected_states
        ], name

        evidence = {
            "$schema": "avui.time-travel-evidence/v1",
            "scenario": name,
            "count": inputs["evidenceCount"],
            "evidence": [
                entry.to_json()
                for entry in buffer.evidence_window(inputs["evidenceCount"])
            ],
        }
        assert (CORPUS / row["expectedEvidence"]).read_text("utf-8") == json.dumps(
            evidence, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ) + "\n", name

        recorder_options = inputs["recorder"]
        recorder = ApplicationRecorder(
            application_id=recorder_options["application"]["id"],
            application_version=recorder_options["application"]["version"],
            configuration=None,
            max_bytes=recorder_options["maxBytes"],
            redaction_policy=None
            if policy is None
            else RedactionPolicy(
                extra_keys=tuple(policy["extraKeys"]),
                secret_values=tuple(policy["secretValues"]),
                mask=policy["mask"],
            ),
            implementation_name=recorder_options["implementation"]["name"],
            implementation_version=recorder_options["implementation"]["version"],
        )
        target = tmp_path / f"{name}.json"
        buffer.save(target, recorder)
        assert target.read_bytes() == (CORPUS / row["expectedRecording"]).read_bytes(), name

        expected_fields = json.loads(
            (CORPUS / row["expectedRecordingFields"]).read_text("utf-8")
        )
        metadata_json = json.loads(target.read_text("utf-8"))  # sanity only
        loaded = decode_recording(target.read_bytes())
        metadata = loaded.metadata.to_json()
        for key, value in expected_fields.items():
            assert metadata[key] == value, (name, key)
        assert metadata_json["$schema"] == "avui.record/v1"

        verification = verify_recording(loaded)
        assert verification.outcome == (
            "no-frames" if name == "empty" else "verified-stored"
        ), name


def _apply_step(buffer: TimeTravelBuffer, step: dict) -> None:
    action = step["action"]
    if action == "scrub_oldest":
        buffer.scrub_oldest()
    elif action == "scrub_newest":
        buffer.scrub_newest()
    elif action == "scrub_forward":
        buffer.scrub_forward(step["count"])
    elif action == "scrub_backward":
        buffer.scrub_backward(step["count"])
    elif action == "scrub_to_index":
        buffer.scrub_to_index(step["index"])
    elif action == "scrub_to_seq":
        buffer.scrub_to_seq(step["seq"])
    else:  # pragma: no cover - corpus fixture error
        raise AssertionError(f"unknown script action {action!r}")
