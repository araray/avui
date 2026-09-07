"""Deterministic generator for the shared time-travel corpus (AVUI-OBS-015/016).

Every artifact is canonical UTF-8 JSON (sorted keys, no insignificant
whitespace, trailing newline). Both runtimes consume the same files: the
``inputs.v1.json`` document fully determines the capture, scrub, and save
behavior, and the ``expected/`` documents freeze the canonical outputs, so
regenerating with either runtime implementation must be a byte-level no-op.

Regenerate from the repository root:

    PYTHONPATH=python python3 tests/timetravel/generate_corpus.py
"""

from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

from avui.core import Point, Size  # noqa: E402
from avui.data import Sample  # noqa: E402
from avui.data.redaction import RedactionPolicy  # noqa: E402
from avui.observability.time_travel import (  # noqa: E402
    TimeTravelBuffer,
)
from avui.persistence.recording import ApplicationRecorder  # noqa: E402
from avui.render import Cell, Cursor, DisplayList, RunOp, Style  # noqa: E402
from avui.runtime import Event  # noqa: E402

APPLICATION = {"id": "com.example.avui-hello", "version": "1.0.0"}
IMPLEMENTATION = {"name": "avui-cpp", "version": "0.0.0"}
BOUND_ARGUMENTS = {
    "eventCapacity": "event_capacity",
    "providerDeltaCapacity": "provider_delta_capacity",
    "frameCapacity": "frame_capacity",
    "maxAgeMs": "max_age_ms",
}


def canonical(value: object) -> str:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def event(seq: int, ts_ms: int, payload: object, trace_id: str) -> dict[str, object]:
    return Event(
        type="input.key.pressed" if "text" not in payload else "input.paste",
        seq=seq,
        ts_ms=ts_ms,
        source="backend:headless",
        payload=payload,
        trace_id=trace_id,
    ).to_json()


def sample(sequence: int, timestamp_ms: int, value: object, metadata: object) -> dict:
    return Sample(
        value=value,
        timestamp_ms=timestamp_ms,
        sequence=sequence,
        source_id="avui://app/hello/provider/price",
        metadata=metadata,
    ).to_json()


def frame_json(seq: int, title: str, text: str) -> dict[str, object]:
    style = Style()
    cells = tuple(
        Cell(grapheme=character, width=1, style=style) for character in text
    )
    return DisplayList(
        seq=seq,
        epoch=0,
        size=Size(8, 3),
        ops=(RunOp(at=Point(0, 0), style=style, cells=cells),),
        cursor=Cursor(at=Point(len(text), 0)),
        title=title,
    ).to_json()


def captures_scripted() -> list[dict[str, object]]:
    return [
        {"event": event(1, 0, {"key": "a"}, "tt-trace-1")},
        {"event": event(2, 10, {"text": "hi"}, "tt-trace-1")},
        {"sample": sample(1, 0, {"price": 42}, {})},
        {"frame": {"tickMs": 20, "frame": frame_json(1, "TT scripted", "Hello")}},
        {"event": event(3, 40, {"key": "b"}, "tt-trace-2")},
        {"frame": {"tickMs": 60, "frame": frame_json(2, "TT scripted", "Frames")}},
        {"sample": sample(2, 50, {"price": 43}, {})},
        {"event": event(4, 80, {"key": "c"}, "tt-trace-2")},
        {"frame": {"tickMs": 100, "frame": frame_json(3, "TT scripted", "Bye!")}},
    ]


def captures_redacted() -> list[dict[str, object]]:
    return [
        {"event": event(1, 0, {"password": "hunter2"}, "tt-trace-redacted")},
        {"sample": sample(1, 0, {"price": 1}, {"token": "tok-123"})},
        {"frame": {"tickMs": 0, "frame": frame_json(1, "session tok-123", "S")}},
    ]


def captures_flood() -> list[dict[str, object]]:
    captures: list[dict[str, object]] = [
        {"event": event(seq, seq * 5, {"key": f"k{seq}"}, f"tt-trace-{seq}")}
        for seq in range(1, 21)
    ]
    captures.extend(
        {"sample": sample(seq, seq * 10, {"price": seq}, {})} for seq in range(1, 6)
    )
    captures.extend(
        {"frame": {"tickMs": (seq - 1) * 50, "frame": frame_json(seq, "TT flood", f"F{seq}")}}
        for seq in range(1, 11)
    )
    return captures


SCRIPTS = {
    "scripted": [
        {"action": "scrub_oldest"},
        {"action": "scrub_forward", "count": 2},
        {"action": "scrub_backward", "count": 1},
        {"action": "scrub_to_index", "index": 2},
        {"action": "scrub_to_seq", "seq": 3},
        {"action": "scrub_newest"},
    ],
    "redacted": [{"action": "scrub_oldest"}],
    "flood": [
        {"action": "scrub_oldest"},
        {"action": "scrub_forward", "count": 1},
        {"action": "scrub_to_index", "index": 3},
        {"action": "scrub_to_seq", "seq": 9},
    ],
    "empty": [],
}
EVIDENCE_COUNTS = {"scripted": 2, "redacted": 1, "flood": 3, "empty": 0}
BOUNDS = {
    "scripted": {},
    "redacted": {},
    "flood": {
        "eventCapacity": 8,
        "providerDeltaCapacity": 2,
        "frameCapacity": 4,
        "maxAgeMs": None,
    },
    "empty": {},
}
POLICIES: dict[str, object] = {
    "scripted": None,
    "redacted": {
        "extraKeys": [],
        "secretValues": ["tok-123"],
        "mask": "***REDACTED***",
    },
    "flood": None,
    "empty": None,
}
PROVENANCE = {
    "scripted": (
        "defaults-bounded capture of four events, two provider deltas, and"
        " three frames; scripted cursor over the full retained range; save"
        " at the full horizon; correlation trace ids ride both the event"
        " stream and the causative event windows"
    ),
    "redacted": (
        "secret-injection scenario: a secret-classified event payload key, a"
        " provider metadata token, and an explicit frame-title secret value"
        " are redacted before entry; the scrub state advertises"
        " redactionApplied and the saved envelope contains only masks"
    ),
    "flood": (
        "downward-configured bounds (8 events, 2 provider deltas, 4 frames)"
        " flooded with 20/5/10 captures; visible eviction accounting; save"
        " at the evicted horizon"
    ),
    "empty": (
        "finalization at the zero horizon: an empty buffer saves a valid"
        " avui.record/v1 envelope with empty streams"
    ),
}


def run_scenario(name: str) -> tuple[dict[str, object], dict[str, object], bytes]:
    arguments = {
        BOUND_ARGUMENTS[key]: value
        for key, value in BOUNDS[name].items()
        if value is not None
    }
    buffer = TimeTravelBuffer(**arguments, redaction_policy=_policy(name))
    inputs: dict[str, object] = {
        "$schema": "avui.time-travel-inputs/v1",
        "scenario": name,
        "bounds": BOUNDS[name],
        "redactionPolicy": POLICIES[name],
        "captures": CAPTURES[name],
        "script": SCRIPTS[name],
        "evidenceCount": EVIDENCE_COUNTS[name],
        "recorder": {
            "application": APPLICATION,
            "implementation": IMPLEMENTATION,
            "configuration": None,
            "maxBytes": 262144,
        },
    }
    for capture in CAPTURES[name]:
        if "event" in capture:
            buffer.capture_event(Event.from_json(capture["event"]))
        elif "sample" in capture:
            buffer.capture_provider_delta(Sample.from_json(capture["sample"]))
        else:
            encoded = capture["frame"]
            buffer.capture_frame(encoded["tickMs"], DisplayList.from_json(encoded["frame"]))

    states = [buffer.scrub_state()]
    for step in SCRIPTS[name]:
        _apply_step(buffer, step)
        states.append(buffer.scrub_state())
    evidence = {
        "$schema": "avui.time-travel-evidence/v1",
        "scenario": name,
        "count": EVIDENCE_COUNTS[name],
        "evidence": [
            entry.to_json() for entry in buffer.evidence_window(EVIDENCE_COUNTS[name])
        ],
    }
    recorder = ApplicationRecorder(
        application_id=APPLICATION["id"],
        application_version=APPLICATION["version"],
        configuration=None,
        max_bytes=262144,
        redaction_policy=_policy(name),
        implementation_name=IMPLEMENTATION["name"],
        implementation_version=IMPLEMENTATION["version"],
    )
    scratch = ROOT / "build-O4-scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    metadata = buffer.save(scratch / f"tt-{name}.json", recorder)
    # The metadata documents of the two recording codecs are closed per
    # runtime (the Python metadata carries the reconstruction fields; the
    # native one does not), so the corpus freezes only the runtime-neutral
    # closed field subset and the byte-identical recording bytes.
    metadata_json = metadata.to_json()
    metadata_fields = {
        key: value
        for key, value in metadata_json.items()
        if key
        not in {"path", "reconstructable", "reconstruction_redacted", "$schema"}
    }
    recording_bytes = (scratch / f"tt-{name}.json").read_bytes()
    expected: dict[str, object] = {
        "scrubStates": {"$schema": "avui.scrub-state-corpus/v1", "scenario": name, "states": states},
        "evidence": evidence,
        "recordingMetadataFields": metadata_fields,
    }
    return inputs, expected, recording_bytes


def _policy(name: str) -> RedactionPolicy | None:
    raw = POLICIES[name]
    if raw is None:
        return None
    return RedactionPolicy(
        extra_keys=tuple(raw["extraKeys"]),
        secret_values=tuple(raw["secretValues"]),
        mask=raw["mask"],
    )


def _apply_step(buffer: TimeTravelBuffer, step: dict[str, object]) -> None:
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
    else:
        raise AssertionError(f"unknown script action {action!r}")


CAPTURES = {
    "scripted": captures_scripted(),
    "redacted": captures_redacted(),
    "flood": captures_flood(),
    "empty": [],
}


def main() -> None:
    out = ROOT / "tests" / "timetravel"
    scenarios_dir = out / "scenarios"
    scenarios_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for name in ("scripted", "redacted", "flood", "empty"):
        directory = scenarios_dir / name
        (directory / "expected").mkdir(parents=True, exist_ok=True)
        inputs, expected, recording_bytes = run_scenario(name)
        (directory / "inputs.v1.json").write_text(canonical(inputs) + "\n", "utf-8")
        (directory / "expected" / "scrub-states.v1.json").write_text(
            canonical(expected["scrubStates"]) + "\n", "utf-8"
        )
        (directory / "expected" / "evidence.v1.json").write_text(
            canonical(expected["evidence"]) + "\n", "utf-8"
        )
        (directory / "expected" / "recording.v1.json").write_bytes(recording_bytes)
        (directory / "expected" / "recording-fields.v1.json").write_text(
            canonical(expected["recordingMetadataFields"]) + "\n", "utf-8"
        )
        rows.append(
            {
                "id": name,
                "inputs": f"scenarios/{name}/inputs.v1.json",
                "expectedScrubStates": f"scenarios/{name}/expected/scrub-states.v1.json",
                "expectedEvidence": f"scenarios/{name}/expected/evidence.v1.json",
                "expectedRecording": f"scenarios/{name}/expected/recording.v1.json",
                "expectedRecordingFields": f"scenarios/{name}/expected/recording-fields.v1.json",
                "requirementIds": ["AVUI-OBS-015", "AVUI-OBS-016"],
                "provenance": PROVENANCE[name],
            }
        )
    manifest = {
        "$schema": "avui.time-travel-corpus/v1",
        "title": "AVUI shared time-travel buffer corpus (AVUI-OBS-015/016)",
        "description": (
            "Implementation-neutral deterministic corpus for the bounded"
            " time-travel debug buffer (spec file 13 section 14.4.3). Each"
            " scenario inputs document fully determines a capture/scrub/save"
            " run: the capture list is applied in order, the scrub script"
            " steps in order with one scrub-state snapshot per step (the"
            " initial state is states[0]), evidence_window(evidenceCount) is"
            " taken at the final cursor, and the retained history is saved"
            " through the ordinary avui.record/v1 recorder declared in"
            " inputs.recorder (reconstruction kind none). Realizations must"
            " reproduce every expected document byte-identically and must"
            " decode and stored-frame-verify each saved recording. The two"
            " recording codecs own closed per-runtime metadata documents, so"
            " the corpus freezes only their runtime-neutral closed field"
            " subset (expected/recording-fields.v1.json, compared"
            " field-by-field with the `path` member excluded). Generated"
            " only by the documented generator in this directory."
        ),
        "scrubStateSchema": "avui.scrub-state/v1",
        "recordingSchema": "avui.record/v1",
        "scenarios": rows,
    }
    (out / "manifest.json").write_text(canonical(manifest) + "\n", "utf-8")
    print("corpus written to", out)


if __name__ == "__main__":
    main()
