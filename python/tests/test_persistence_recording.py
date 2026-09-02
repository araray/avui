"""Application recording/replay mechanics (AVUI-SER-021–024)."""

from __future__ import annotations

from dataclasses import replace
import json
import os
from pathlib import Path

import pytest

from avui.backend import CapabilityProfile
from avui.core import Point, Size
from avui.data import Sample
from avui.persistence import (
    MINIMUM_MAX_RECORDING_BYTES,
    ApplicationRecorder,
    RecordingError,
    decode_recording,
    load_recording,
    verify_recording,
)
from avui.render import (
    Canvas,
    Cell,
    Cursor,
    CursorShape,
    Style,
    display_list_from_canvas,
)
from avui.runtime import Event


def frame(sequence: int, *, title: str = "Recorded frame"):
    canvas = Canvas(Size(12, 2))
    canvas.set_cell(Point(1, 0), Cell(grapheme="A", style=Style()))
    canvas.set_cell(Point(2, 0), Cell.wide_lead("界", Style()))
    return replace(
        display_list_from_canvas(canvas),
        seq=sequence,
        epoch=4,
        cursor=Cursor(Point(3, 1), CursorShape.BAR),
        title=title,
    )


def populated_recorder() -> ApplicationRecorder:
    recorder = ApplicationRecorder(
        application_id="com.example.recording",
        application_version="1.2.3",
        configuration={
            "schema": "avui.app/v1",
            "application": {"id": "com.example.recording"},
            "api_token": "must-not-survive",
        },
    )
    assert recorder.capture_input(
        Event(
            "input.text",
            seq=1,
            ts_ms=10,
            source="backend:test",
            payload={"text": "x"},
            trace_id="trace-1",
        )
    )
    assert recorder.capture_provider(
        Sample(
            {"token": "must-not-survive", "value": 7},
            11,
            2,
            "avui://app/com.example.recording/provider/data",
        )
    )
    assert recorder.capture_capabilities(3, CapabilityProfile())
    assert recorder.capture_capabilities(4, CapabilityProfile())
    assert recorder.capture_frame(12, frame(5))
    return recorder


def test_recording_round_trip_redacts_bounds_and_verifies_headlessly(
    tmp_path: Path,
) -> None:
    path = tmp_path / "session.avui-record.json"
    metadata = populated_recorder().finalize(path)

    assert metadata.path == path
    assert metadata.frames == 1
    assert metadata.input_events == 1
    assert metadata.provider_samples == 1
    assert metadata.capability_profiles == 1
    assert metadata.clock_ticks == 1
    assert metadata.redaction_applied is True
    assert metadata.size_bytes == path.stat().st_size
    assert "must-not-survive" not in path.read_text(encoding="utf-8")
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600

    loaded = load_recording(path)
    assert loaded.providers[0].value == {
        "token": "***REDACTED***",
        "value": 7,
    }
    assert loaded.clock == ((5, 12),)
    assert loaded.display == (frame(5),)
    result = verify_recording(loaded)
    assert result.ok is True
    assert result.frames_verified == 1
    assert result.first_divergent_frame is None
    assert result.to_json()["live_sources_activated"] is False
    assert result.to_json()["network_accessed"] is False


def test_recording_integrity_and_exact_envelope_shape_are_enforced(
    tmp_path: Path,
) -> None:
    path = tmp_path / "session.json"
    populated_recorder().finalize(path)
    document = json.loads(path.read_text(encoding="utf-8"))

    document["streams"]["display"][0]["title"] = "tampered"
    with pytest.raises(RecordingError, match="integrity digest"):
        decode_recording(json.dumps(document).encode())

    document = json.loads(path.read_text(encoding="utf-8"))
    document["unexpected"] = True
    with pytest.raises(RecordingError, match="unknown or missing"):
        decode_recording(json.dumps(document).encode())


def test_recording_size_ceiling_finalizes_with_clean_truncation_marker(
    tmp_path: Path,
) -> None:
    recorder = ApplicationRecorder(
        application_id="com.example.bound",
        application_version="1",
        configuration={"schema": "avui.app/v1"},
        max_bytes=MINIMUM_MAX_RECORDING_BYTES,
    )
    sequence = 1
    while not recorder.truncated:
        assert sequence < 100
        recorder.capture_frame(sequence, frame(sequence, title="x" * 4_096))
        sequence += 1
    path = tmp_path / "bounded.json"
    metadata = recorder.finalize(path)
    loaded = load_recording(path)

    assert path.stat().st_size <= MINIMUM_MAX_RECORDING_BYTES
    assert metadata.truncated is True
    assert loaded.truncated is True
    assert len(loaded.clock) == len(loaded.display)
    assert verify_recording(loaded).ok is True


def test_empty_recording_is_valid_storage_but_not_a_replay(tmp_path: Path) -> None:
    recorder = ApplicationRecorder(
        application_id="com.example.empty",
        application_version="1",
        configuration={"schema": "avui.app/v1"},
    )
    path = tmp_path / "empty.json"
    recorder.finalize(path)
    result = verify_recording(load_recording(path))
    assert result.ok is False
    assert result.reason == "recording contains no display frames"


def test_recorder_is_single_destination_and_rejects_capture_after_finalize(
    tmp_path: Path,
) -> None:
    recorder = populated_recorder()
    first = tmp_path / "first.json"
    assert recorder.finalize(first) == recorder.finalize(first)
    with pytest.raises(RecordingError, match="another path"):
        recorder.finalize(tmp_path / "second.json")
    with pytest.raises(RecordingError, match="after recording finalization"):
        recorder.capture_frame(13, frame(6))
