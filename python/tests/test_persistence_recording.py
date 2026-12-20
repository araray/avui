"""Application recording/replay mechanics (AVUI-SER-021–024)."""

from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path

import pytest

from avui.backend import CapabilityProfile
from avui.core import Point, Size
from avui.core.persistence import JsonValue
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
from avui.runtime import Event, RuntimeQueue
from avui.widget import SemanticTree, WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import Label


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


@pytest.mark.parametrize("last", [2, 3, 4])
def test_provider_sequence_is_local_to_source(tmp_path: Path, last: int) -> None:
    path = tmp_path / "interleaved.json"
    recorder = ApplicationRecorder(
        application_id="com.example.recording",
        application_version="1.2.3",
        configuration={"schema": "avui.app/v1", "application": {"id": "com.example.recording"}},
    )
    prefix = "avui://app/com.example.recording/provider/"
    samples = [
        Sample(20, 0, 3, prefix + "price"),
        Sample("ready", 1, 1, prefix + "status"),
        Sample(21, 2, last, prefix + "price"),
    ]
    for sample in samples:
        assert recorder.capture_provider(sample)
    assert recorder.capture_capabilities(1, CapabilityProfile())
    assert recorder.capture_frame(3, frame(1))
    if last <= 3:
        with pytest.raises(RecordingError, match="provider sequence"):
            recorder.finalize(path)
        assert not path.exists()
    else:
        recorder.finalize(path)
        assert list(load_recording(path).providers) == samples


def test_input_free_capture_finalizes_and_verifies_headlessly(
    tmp_path: Path,
) -> None:
    """The headless CLI capture shape: no input, one frame, still verifiable."""

    path = tmp_path / "input-free.avui-record.json"
    recorder = ApplicationRecorder(
        application_id="com.example.recording",
        application_version="1.2.3",
        configuration={
            "schema": "avui.app/v1",
            "application": {"id": "com.example.recording"},
        },
    )
    assert recorder.capture_provider(
        Sample(
            {"value": 7},
            11,
            2,
            "avui://app/com.example.recording/provider/data",
        )
    )
    assert recorder.capture_capabilities(5, CapabilityProfile())
    assert recorder.capture_frame(12, frame(5))
    metadata = recorder.finalize(path)

    assert metadata.input_events == 0
    assert metadata.provider_samples == 1
    assert metadata.frames == 1
    loaded = load_recording(path)
    assert loaded.inputs == ()
    assert loaded.display == (frame(5),)
    result = verify_recording(loaded)
    assert result.ok is True
    assert result.frames_verified == 1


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


def semantic_document(*, text: str = "Recorded readout") -> dict[str, JsonValue]:
    """A real widget-tree projection at the recording's semantic schema."""

    tree = WidgetTree(WidgetTreeConfig(RuntimeQueue()))
    label = Label(WidgetConfig("readout"))
    label.set_text(text)
    tree.mount_root(label)
    return SemanticTree(tree).snapshot()


def test_integrity_covers_algorithm_and_accepts_legacy_v1(tmp_path: Path) -> None:
    path = tmp_path / "digest.record"
    populated_recorder().finalize(path)
    document = json.loads(path.read_bytes())
    actual = document["integrity"]["digest"]
    document["integrity"]["digest"] = "sha256:" + "0" * 64
    canonical = json.dumps(
        document, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    assert actual == "sha256:" + sha256(canonical).hexdigest()
    legacy = decode_recording(_resign(document))
    assert legacy.integrity_digest != actual
    assert legacy.display == load_recording(path).display


def _resign(document: dict[str, object]) -> bytes:
    """Exercise the legacy v1 reader with modified application envelopes."""
    envelope = dict(document)
    envelope.pop("integrity")
    canonical = json.dumps(
        envelope,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    document["integrity"] = {
        "algorithm": "sha256",
        "digest": "sha256:" + sha256(canonical).hexdigest(),
    }
    return json.dumps(
        document,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def populated_semantic_recorder() -> ApplicationRecorder:
    recorder = ApplicationRecorder(
        application_id="com.example.semantic",
        application_version="1.0.0",
        configuration={"schema": "avui.app/v1"},
    )
    assert recorder.capture_frame(12, frame(5))
    assert recorder.capture_semantic(5, 12, semantic_document())
    return recorder


def test_semantic_snapshot_stream_round_trips_at_frame_boundaries(
    tmp_path: Path,
) -> None:
    path = tmp_path / "semantic.json"
    metadata = populated_semantic_recorder().finalize(path)

    assert metadata.frames == 1
    assert metadata.semantic_snapshots == 1
    assert metadata.size_bytes == path.stat().st_size

    document = json.loads(path.read_text(encoding="utf-8"))
    entries = document["streams"]["semantic"]
    assert len(entries) == 1
    assert entries[0]["sequence"] == 5
    assert entries[0]["tick_ms"] == 12
    assert entries[0]["tree"]["$schema"] == "avui.semantic/v1"

    loaded = load_recording(path)
    assert loaded.semantic == ((5, 12, semantic_document()),)
    assert loaded.metadata.semantic_snapshots == 1
    assert verify_recording(loaded).ok is True


def test_semantic_snapshot_is_redacted_before_retention(tmp_path: Path) -> None:
    recorder = ApplicationRecorder(
        application_id="com.example.semantic-secret",
        application_version="1",
        configuration={"schema": "avui.app/v1"},
    )
    assert recorder.capture_frame(12, frame(5))
    assert recorder.capture_semantic(
        5,
        12,
        {
            "$schema": "avui.semantic/v1",
            "address": "avui://app/avui/semantree/main",
            "roots": [
                {
                    "role": "label",
                    "name": "Token",
                    "token": "must-not-survive",
                }
            ],
        },
    )
    path = tmp_path / "redacted.json"
    metadata = recorder.finalize(path)

    assert metadata.redaction_applied is True
    assert "must-not-survive" not in path.read_text(encoding="utf-8")
    loaded = load_recording(path)
    roots = loaded.semantic[0][2]["roots"]
    assert isinstance(roots, list) and roots
    record = roots[0]
    assert isinstance(record, dict)
    assert record["token"] == "***REDACTED***"


def test_semantic_capture_requires_the_semantic_document_schema() -> None:
    recorder = ApplicationRecorder(
        application_id="com.example.semantic-shape",
        application_version="1",
        configuration={"schema": "avui.app/v1"},
    )
    with pytest.raises(TypeError, match="avui.semantic/v1"):
        recorder.capture_semantic(5, 12, {"role": "label"})


def test_semantic_stream_must_align_with_recorded_frames(tmp_path: Path) -> None:
    path = tmp_path / "aligned.json"
    populated_semantic_recorder().finalize(path)

    unrecorded_frame = json.loads(path.read_text(encoding="utf-8"))
    unrecorded_frame["streams"]["semantic"][0]["sequence"] = 6
    with pytest.raises(RecordingError, match="not aligned"):
        decode_recording(_resign(unrecorded_frame))

    divergent_tick = json.loads(path.read_text(encoding="utf-8"))
    divergent_tick["streams"]["semantic"][0]["tick_ms"] = 13
    with pytest.raises(RecordingError, match="tick diverges"):
        decode_recording(_resign(divergent_tick))


def test_recordings_without_semantic_capture_keep_the_legacy_stream_set(
    tmp_path: Path,
) -> None:
    path = tmp_path / "legacy.json"
    populated_recorder().finalize(path)

    document = json.loads(path.read_text(encoding="utf-8"))
    assert set(document["streams"]) == {
        "inputs",
        "providers",
        "capabilities",
        "clock",
        "display",
    }
    assert load_recording(path).semantic == ()
