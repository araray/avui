"""Reconstructed application replay (AVUI-SER-023, ADR-0003)."""

from __future__ import annotations

from hashlib import sha256
import json
import time
from pathlib import Path
from typing import Callable

import pytest

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.config import (
    DeclarativeRuntimeHost,
    RuntimeHostConfig,
    load_fully_validated_app,
    normalize_app_document,
)
from avui.core import Size
from avui.persistence import (
    DEFAULT_MAX_RECORDING_BYTES,
    MINIMUM_MAX_RECORDING_BYTES,
    ApplicationRecorder,
    RecordingError,
    RecordingScrubber,
    decode_recording,
    load_recording,
    replay_recording,
    verify_recording,
)
from avui.persistence.recording import (
    OUTCOME_DIVERGED,
    OUTCOME_NO_FRAMES,
    OUTCOME_RECONSTRUCTION_UNAVAILABLE,
    OUTCOME_VERIFIED,
    OUTCOME_VERIFIED_STORED,
    ReplayConstruction,
    _application_default_clock,
)
from avui.render.display_list import RunOp
from avui.runtime import Event, VirtualClock


PROBE_APP = """\
schema: avui.app/v1
application:
  name: Replay Probe
  id: com.example.replay-probe
  profile: core
providers:
  feed:
    type: static
    value: alpha
    stale_after: 3600
bindings:
  - id: feed-status
    source: provider:feed
    target: widget:status.text
commands:
  quit:
    command: command:app.quit
views:
  main:
    focus: entry
    children:
      - type: stack
        id: root
        children:
          - type: label
            id: status
            text: Loading…
          - type: text-input
            id: entry
            placeholder: type here
"""


def _write_probe_app(tmp_path: Path, text: str = PROBE_APP) -> Path:
    path = tmp_path / "probe.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def _canonical(document: object) -> bytes:
    return json.dumps(
        document,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def _resign(
    path: Path,
    mutate: Callable[[dict[str, object]], None],
    *,
    rebind_document: bool = False,
    name: str = "mutated",
) -> Path:
    document = json.loads(path.read_text(encoding="utf-8"))
    mutate(document)
    if rebind_document:
        embedded = document["reconstruction"]["document"]
        document["header"]["configuration_digest"] = (
            "sha256:" + sha256(_canonical(embedded)).hexdigest()
        )
    envelope = dict(document)
    envelope.pop("integrity")
    document["integrity"]["digest"] = (
        "sha256:" + sha256(_canonical(envelope)).hexdigest()
    )
    target = path.with_name(f"{path.stem}-{name}.json")
    target.write_text(_canonical(document).decode("utf-8"), encoding="utf-8")
    return target


def _record_probe_session(
    app_path: Path,
    recording_path: Path,
    *,
    texts: tuple[str, ...] = ("x", "y"),
    max_bytes: int = DEFAULT_MAX_RECORDING_BYTES,
    wall_clock_observed: bool = False,
    wait_for: Callable[[], bool] | None = None,
) -> VirtualClock:
    loaded = load_fully_validated_app(app_path)
    assert loaded.ok and loaded.plan is not None
    assert loaded.source.document is not None
    recorder = ApplicationRecorder(
        application_id="com.example.replay-probe",
        application_version="1.0.0",
        configuration=normalize_app_document(loaded),
        max_bytes=max_bytes,
        wall_clock_observed=wall_clock_observed,
    )
    clock = VirtualClock()
    backend = HeadlessBackend(HeadlessConfig(Size(40, 8)))
    with _application_default_clock(clock):
        host = DeclarativeRuntimeHost(
            loaded.plan,
            loaded.source.document,
            app_path,
            RuntimeHostConfig(
                activate_providers=True,
                force_ascii=True,
                persistence_enabled=False,
                recording=recorder,
            ),
            backend,
        )
    import asyncio as _asyncio

    async def _drive() -> None:
        host.start()
        # Deterministic first-sample dispatch: the command provider's
        # initial tick is an asyncio task; give the loop iterations and
        # drain whatever it posts so a live-command marker cannot race
        # the synchronous close.
        for _ in range(8):
            await _asyncio.sleep(0)
            clock.advance(10)
            host.application.drain(4096)
        for text in texts:
            clock.advance(40)
            backend.push_event(
                Event(
                    "input.text",
                    ts_ms=clock.now_ms,
                    source="backend:headless",
                    payload={"text": text},
                )
            )
            host.session.run_cycle()
            await _asyncio.sleep(0)
        if wait_for is not None:
            # Subprocess-backed command providers spawn in real wall time;
            # pump the loop until the waited condition holds (bounded) so
            # closing the host cannot cancel a spawn that already started.
            deadline = time.monotonic() + 5.0
            while not wait_for() and time.monotonic() < deadline:
                # Pump the event loop only: advancing virtual time here
                # could fire additional scheduled samples and collide
                # provider sequences in the recording.
                for _ in range(4):
                    await _asyncio.sleep(0)
                host.application.drain(4096)
                await _asyncio.sleep(0.01)

    try:
        _asyncio.run(_drive())
    finally:
        host.close()
    recorder.finalize(recording_path)
    return clock


def _record_probe(
    tmp_path: Path,
    *,
    texts: tuple[str, ...] = ("x", "y"),
    max_bytes: int = DEFAULT_MAX_RECORDING_BYTES,
    wall_clock_observed: bool = False,
) -> Path:
    app_path = _write_probe_app(tmp_path)
    recording_path = tmp_path / "probe.avui-record.json"
    _record_probe_session(
        app_path,
        recording_path,
        texts=texts,
        max_bytes=max_bytes,
        wall_clock_observed=wall_clock_observed,
    )
    return recording_path


def test_declarative_recording_embeds_document_and_replays_exactly(
    tmp_path: Path,
) -> None:
    recording_path = _record_probe(tmp_path)
    recording = load_recording(recording_path)

    assert recording.reconstruction is not None
    assert recording.reconstruction.kind == "declarative"
    assert recording.reconstruction.schema == "avui.app/v1"
    assert recording.reconstruction.redacted is False
    assert recording.reconstruction.document is not None
    assert recording.metadata.reconstructable is True
    assert len(recording.display) == 3
    assert "must-not-leak" not in recording_path.read_text(encoding="utf-8")

    result = replay_recording(recording)
    assert result.ok is True
    assert result.outcome == OUTCOME_VERIFIED
    assert result.strategy == "reconstructed"
    assert result.mode == "verification"
    assert result.frames_verified == 3
    assert result.first_divergent_frame is None
    assert result.to_json()["live_sources_activated"] is False
    assert result.to_json()["network_accessed"] is False

    document = json.loads(recording_path.read_text(encoding="utf-8"))
    assert document["reconstruction"]["kind"] == "declarative"


def test_startup_only_capture_with_providers_replays_verified(
    tmp_path: Path,
) -> None:
    """Input-free capture (startup frame + provider samples) replay-verifies."""

    recording_path = _record_probe(tmp_path, texts=())
    recording = load_recording(recording_path)

    assert recording.reconstruction is not None
    assert recording.reconstruction.kind == "declarative"
    assert len(recording.display) == 1
    assert recording.inputs == ()
    assert len(recording.providers) >= 1

    result = replay_recording(recording)
    assert result.ok is True
    assert result.outcome == OUTCOME_VERIFIED
    assert result.frames_verified == 1


def test_recording_captures_semantic_trees_at_frame_boundaries(
    tmp_path: Path,
) -> None:
    recording_path = _record_probe(tmp_path)
    recording = load_recording(recording_path)

    assert recording.metadata.semantic_snapshots == len(recording.semantic) == 3
    assert [sequence for sequence, _tick, _tree in recording.semantic] == [
        frame.seq for frame in recording.display
    ]
    assert [tick for _sequence, tick, _tree in recording.semantic] == [
        tick for _sequence, tick in recording.clock
    ]
    for _sequence, _tick, tree in recording.semantic:
        assert tree["$schema"] == "avui.semantic/v1"

    result = replay_recording(recording)
    assert result.ok is True
    assert result.outcome == OUTCOME_VERIFIED
    assert result.frames_verified == 3


def test_altered_stored_semantic_tree_diverges_under_reconstruction(
    tmp_path: Path,
) -> None:
    recording_path = _record_probe(tmp_path)

    def alter(document: dict[str, object]) -> None:
        streams = document["streams"]
        assert isinstance(streams, dict)
        entries = streams["semantic"]
        assert isinstance(entries, list) and entries
        tree = entries[0]["tree"]
        assert isinstance(tree, dict)
        roots = tree["roots"]
        assert isinstance(roots, list) and roots
        roots[0]["name"] = "tampered semantic name"

    altered_path = _resign(recording_path, alter, name="altered-semantic")
    altered = load_recording(altered_path)

    assert verify_recording(altered).outcome == OUTCOME_VERIFIED_STORED
    result = replay_recording(altered)
    assert result.ok is False
    assert result.outcome == OUTCOME_DIVERGED
    assert result.reason is not None
    assert "semantic tree" in result.reason


def test_altered_stored_frame_passes_stored_verification_but_fails_reconstruction(
    tmp_path: Path,
) -> None:
    recording_path = _record_probe(tmp_path)

    def alter(document: dict[str, object]) -> None:
        streams = document["streams"]
        assert isinstance(streams, dict)
        frame = streams["display"][2]
        assert isinstance(frame, dict)
        ops = frame["ops"]
        assert isinstance(ops, list)
        replaced = False
        for op in ops:
            if isinstance(op, dict) and op.get("op") == "run":
                cells = op.get("cells")
                if isinstance(cells, list):
                    for cell in cells:
                        if isinstance(cell, dict) and cell.get("g") == "x":
                            cell["g"] = "z"
                            replaced = True
                            break
            if replaced:
                break
        assert replaced

    altered_path = _resign(recording_path, alter, name="altered-frame")
    altered = load_recording(altered_path)

    echo = verify_recording(altered)
    assert echo.ok is True
    assert echo.outcome == OUTCOME_VERIFIED_STORED

    result = replay_recording(altered)
    assert result.ok is False
    assert result.outcome == OUTCOME_DIVERGED
    assert result.first_divergent_frame is not None
    assert result.frames_verified == result.first_divergent_frame
    assert result.reason is not None
    assert len(result.reason) <= 512


def test_rebound_embedded_document_diverges_under_reconstruction(
    tmp_path: Path,
) -> None:
    recording_path = _record_probe(tmp_path)

    def alter(document: dict[str, object]) -> None:
        reconstruction = document["reconstruction"]
        assert isinstance(reconstruction, dict)
        embedded = reconstruction["document"]
        assert isinstance(embedded, dict)
        views = embedded["views"]
        assert isinstance(views, dict)
        main = views["main"]
        assert isinstance(main, dict)
        children = main["children"]
        assert isinstance(children, list)
        stack = children[0]
        assert isinstance(stack, dict)
        widgets = stack["children"]
        assert isinstance(widgets, list)
        entry = widgets[1]
        assert isinstance(entry, dict)
        assert entry["id"] == "entry"
        entry["placeholder"] = "tampered"

    altered_path = _resign(
        recording_path, alter, rebind_document=True, name="altered-doc"
    )
    altered = load_recording(altered_path)
    assert altered.metadata.reconstructable is True

    result = replay_recording(altered)
    assert result.ok is False
    assert result.outcome == OUTCOME_DIVERGED
    assert result.first_divergent_frame is not None

    echo = verify_recording(altered)
    assert echo.ok is True


def test_tampered_embedded_document_is_rejected_at_decode(tmp_path: Path) -> None:
    recording_path = _record_probe(tmp_path)

    def alter(document: dict[str, object]) -> None:
        reconstruction = document["reconstruction"]
        assert isinstance(reconstruction, dict)
        reconstruction["document"]["schema"] = "avui.app/v1-tampered"

    altered_path = _resign(recording_path, alter, name="unbound")
    with pytest.raises(RecordingError, match="does not bind"):
        decode_recording(altered_path.read_bytes())


def test_altered_provider_sample_diverges_at_first_affected_frame(
    tmp_path: Path,
) -> None:
    recording_path = _record_probe(tmp_path)

    def alter(document: dict[str, object]) -> None:
        streams = document["streams"]
        assert isinstance(streams, dict)
        sample = streams["providers"][0]
        assert isinstance(sample, dict)
        sample["value"] = "beta"

    altered_path = _resign(recording_path, alter, name="altered-sample")
    result = replay_recording(load_recording(altered_path))
    assert result.ok is False
    assert result.outcome == OUTCOME_DIVERGED
    assert result.first_divergent_frame == 0


def test_reordered_recorded_inputs_diverge_at_the_right_frame(
    tmp_path: Path,
) -> None:
    recording_path = _record_probe(tmp_path, texts=("x", "y"))

    def swap(document: dict[str, object]) -> None:
        streams = document["streams"]
        assert isinstance(streams, dict)
        inputs = streams["inputs"]
        assert isinstance(inputs, list) and len(inputs) == 2
        inputs[0]["payload"]["text"], inputs[1]["payload"]["text"] = (
            inputs[1]["payload"]["text"],
            inputs[0]["payload"]["text"],
        )

    swapped_path = _resign(recording_path, swap, name="swapped-inputs")
    result = replay_recording(load_recording(swapped_path))
    assert result.ok is False
    assert result.outcome == OUTCOME_DIVERGED
    assert result.first_divergent_frame == 1
    assert result.reason is not None and "ops" in result.reason


def test_input_timing_change_points_to_the_correct_frame(
    tmp_path: Path,
) -> None:
    recording_path = _record_probe(tmp_path, texts=("x", "y"))

    def delay(document: dict[str, object]) -> None:
        streams = document["streams"]
        assert isinstance(streams, dict)
        inputs = streams["inputs"]
        assert isinstance(inputs, list) and len(inputs) == 2
        inputs[0]["ts_ms"] = 200

    delayed_path = _resign(recording_path, delay, name="delayed-input")
    result = replay_recording(load_recording(delayed_path))
    assert result.ok is False
    assert result.outcome == OUTCOME_DIVERGED
    assert result.first_divergent_frame == 1


def test_truncated_recording_reports_its_final_valid_horizon(
    tmp_path: Path,
) -> None:
    recording_path = _record_probe(
        tmp_path,
        texts=("x" * 4000, "y" * 4000, "z" * 4000),
        max_bytes=MINIMUM_MAX_RECORDING_BYTES,
    )
    recording = load_recording(recording_path)
    assert recording.truncated is True
    horizon = len(recording.display)
    assert horizon < 4

    result = replay_recording(recording)
    assert result.ok is True
    assert result.truncated is True
    assert result.frames_verified == horizon
    assert result.outcome == OUTCOME_VERIFIED


def test_kind_none_recording_falls_back_to_stored_and_reconstruct_fails(
    tmp_path: Path,
) -> None:
    recorder = ApplicationRecorder(
        application_id="com.example.embedded",
        application_version="1.0.0",
        configuration={"schema": "avui.custom/v9", "application": {"id": "x"}},
    )
    path = tmp_path / "embedded.avui-record.json"
    recorder.finalize(path)
    recording = load_recording(path)
    assert recording.reconstruction is not None
    assert recording.reconstruction.kind == "none"

    stored = replay_recording(recording)
    assert stored.outcome == OUTCOME_NO_FRAMES
    assert stored.strategy == "stored"
    assert stored.ok is False  # no frames recorded
    assert stored.to_json()["frames_verified"] == 0

    rejected = replay_recording(recording, mode="reconstruct")
    assert rejected.ok is False
    assert rejected.outcome == OUTCOME_RECONSTRUCTION_UNAVAILABLE
    assert rejected.strategy == "reconstructed"

    stored_only = replay_recording(recording, mode="stored")
    assert stored_only.ok is False
    assert stored_only.outcome == OUTCOME_NO_FRAMES
    assert "no display frames" in (stored_only.reason or "")


def test_unsupported_reconstruction_schema_is_a_content_failure(
    tmp_path: Path,
) -> None:
    recording_path = _record_probe(tmp_path)

    def alter(document: dict[str, object]) -> None:
        reconstruction = document["reconstruction"]
        assert isinstance(reconstruction, dict)
        reconstruction["schema"] = "avui.app/v9"

    altered_path = _resign(recording_path, alter, rebind_document=False)
    recording = load_recording(altered_path)
    assert recording.reconstruction is not None
    assert recording.reconstruction.schema == "avui.app/v9"

    result = replay_recording(recording, mode="auto")
    # ADR-0003 §6: auto only reconstructs when the reader supports the
    # embedded schema; otherwise it falls back to stored-frame verification.
    assert result.ok is True
    assert result.outcome == OUTCOME_VERIFIED_STORED
    assert result.strategy == "stored"
    assert result.reconstructable is False

    forced = replay_recording(recording, mode="reconstruct")
    assert forced.ok is False
    assert forced.outcome == OUTCOME_RECONSTRUCTION_UNAVAILABLE
    assert forced.frames_verified == 0


def test_mode_stored_keeps_stored_frame_semantics(tmp_path: Path) -> None:
    recording_path = _record_probe(tmp_path)
    recording = load_recording(recording_path)

    result = replay_recording(recording, mode="stored")
    assert result.ok is True
    assert result.strategy == "stored"
    assert result.outcome == OUTCOME_VERIFIED_STORED
    assert result.reconstructable is True

    with pytest.raises(ValueError, match="mode"):
        replay_recording(recording, mode="scrub")


def test_replay_metadata_reports_determinism_and_redaction(
    tmp_path: Path,
) -> None:
    recording_path = _record_probe(tmp_path, wall_clock_observed=True)
    recording = load_recording(recording_path)
    assert recording.wall_clock_observed is True

    result = replay_recording(recording)
    assert result.determinism_wall_clock_observed is True
    assert result.to_json()["determinism_wall_clock_observed"] is True


def test_scrubber_renders_stored_frames_without_terminal(tmp_path: Path) -> None:
    recording_path = _record_probe(tmp_path)
    recording = load_recording(recording_path)

    with RecordingScrubber(recording) as scrubber:
        assert len(scrubber) == len(recording.display)
        final = scrubber.plain_text(len(recording.display) - 1)
        assert "alpha" in final
        assert "xy" in final
        frame = scrubber.frame(0)
        assert frame.seq == recording.display[0].seq
    assert len(scrubber) == len(recording.display)
    with pytest.raises(IndexError):
        scrubber.frame(len(recording.display))


def test_replay_teardown_leaves_no_live_owners(tmp_path: Path) -> None:
    recording_path = _record_probe(tmp_path)
    recording = load_recording(recording_path)
    captured: dict[str, object] = {}

    def factory(blueprint: object) -> object:
        from avui.persistence.recording import _build_declarative_replay_runtime

        runtime = _build_declarative_replay_runtime(blueprint)  # type: ignore[arg-type]
        captured["runtime"] = runtime
        return runtime

    result = replay_recording(
        recording, construction=ReplayConstruction(runtime_factory=factory)
    )
    assert result.ok is True

    from avui.runtime import AppState

    runtime = captured["runtime"]
    host = runtime._host  # type: ignore[attr-defined]
    assert host.backend.shutdown_called is True
    assert host.providers.manager.closed is True
    assert host.application.state is AppState.TERMINATED
    assert host.running is False


def test_command_provider_is_not_reexecuted_during_replay(
    tmp_path: Path,
) -> None:
    marker = tmp_path / "marker.txt"
    app_text = PROBE_APP.replace(
        "providers:\n",
        "providers:\n  sheller:\n    type: command\n"
        f"    argv: [touch, {marker}]\n    interval: 3600\n",
    )
    app_path = _write_probe_app(tmp_path, app_text)
    recording_path = tmp_path / "command.avui-record.json"
    _record_probe_session(
        app_path, recording_path, texts=(), wait_for=lambda: marker.exists()
    )
    assert marker.exists(), "recording must run live command providers"
    marker.unlink()

    result = replay_recording(load_recording(recording_path))
    assert not marker.exists(), "replay must never re-execute commands"
    assert result.to_json()["live_sources_activated"] is False
    if result.ok:
        assert result.strategy == "reconstructed"


def test_persistence_seed_flag_round_trips(tmp_path: Path) -> None:
    recorder = ApplicationRecorder(
        application_id="com.example.seeded",
        application_version="1.0.0",
        configuration={"schema": "avui.app/v1"},
        persistence_seed_applied=True,
    )
    path = tmp_path / "seeded.avui-record.json"
    recorder.finalize(path)
    recording = load_recording(path)
    assert recording.reconstruction is not None
    assert recording.reconstruction.persistence_seed_applied is True


def test_secret_document_is_redacted_before_embedding(tmp_path: Path) -> None:
    recorder = ApplicationRecorder(
        application_id="com.example.secrets",
        application_version="1.0.0",
        configuration={
            "schema": "avui.app/v1",
            "application": {"id": "com.example.secrets"},
            "settings": {"token": "must-not-survive"},
        },
    )
    path = tmp_path / "secret.avui-record.json"
    recorder.finalize(path)
    payload = path.read_text(encoding="utf-8")
    assert "must-not-survive" not in payload
    recording = load_recording(path)
    assert recording.reconstruction is not None
    assert recording.reconstruction.redacted is True
    assert recording.metadata.reconstruction_redacted is True
    assert "must-not-survive" not in json.dumps(
        recording.reconstruction.document
    )


def test_empty_reconstructed_recording_reports_no_frames(tmp_path: Path) -> None:
    app_path = _write_probe_app(tmp_path)
    recording_path = tmp_path / "empty.avui-record.json"
    _record_probe_session(app_path, recording_path, texts=())
    recording = load_recording(recording_path)
    assert len(recording.display) == 1  # startup frame still commits

    recorder = ApplicationRecorder(
        application_id="com.example.replay-probe",
        application_version="1.0.0",
        configuration=normalize_app_document(
            load_fully_validated_app(app_path)
        ),
    )
    empty_path = tmp_path / "empty.json"
    recorder.finalize(empty_path)
    result = replay_recording(load_recording(empty_path))
    assert result.ok is False
    assert result.outcome == OUTCOME_NO_FRAMES


def test_recorded_frame_ops_match_replayed_run_ops(tmp_path: Path) -> None:
    recording_path = _record_probe(tmp_path)
    recording = load_recording(recording_path)
    final = recording.display[-1]
    texts = [
        "".join(cell.grapheme for cell in op.cells)
        for op in final.ops
        if isinstance(op, RunOp)
    ]
    assert any("xy" in text for text in texts)
    assert any("alpha" in text for text in texts)
