"""Deterministic fixtures and the exact environment record for AC-17.

Every scenario in this pack runs against fixed inputs — a committed
declarative probe application, fixed typed-input scripts with one
secret-shaped value, the shared protocol-recording corpus, fixed audit
clock values, and the cross-runtime telemetry fixture — so two runs of the
same scenario emit byte-identical canonical result records.
"""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
from typing import Any, Mapping

from framework.environment import capture_local_environment

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.config import (
    DeclarativeRuntimeHost,
    RuntimeHostConfig,
    load_fully_validated_app,
    normalize_app_document,
)
from avui.core import Size
from avui.data.redaction import RedactionPolicy
from avui.persistence import ApplicationRecorder
from avui.persistence.recording import _application_default_clock
from avui.runtime import Event, VirtualClock

APP_ID = "com.example.ac17-probe"
PACK_ROOT = Path(__file__).resolve().parent
FIXTURE_APP = PACK_ROOT / "fixtures" / "ac17_probe_app.yaml"
PROTOCOL_CORPUS = PACK_ROOT.parents[1] / "recording" / "protocol_corpus.json"
TELEMETRY_FIXTURE = PACK_ROOT.parents[1] / "telemetry" / "avui_tag_telemetry_v1.json"

# The batch base commit the pack was authored against; cited as the evidence
# commit of every result record (AVUI-TEST-032 records cite a commit).
EVIDENCE_COMMIT = "9a8b730"
EVIDENCE_MILESTONE = "M6"
TERMINAL_PROFILE = "TP-HEADLESS-80x24"
ARTIFACT_MAX_BYTES = 4_194_304

_MEMORY_MIB = 32_768

# One secret-shaped input value: it must never appear in any recording.
RECORD_SECRET = "sk-ac17-secret-7f3c"
# The typed-input scripts; every entry becomes one input event and frame.
# The clean script replays byte-exactly; the secret script exercises the
# redaction filter (SER-022).
INPUT_TEXTS = ("x", "y")
SECRET_TEXTS = ("x", RECORD_SECRET, "y")

AUDIT_CLOCK_MS = 1_788_258_443_512


def acceptance_environment() -> dict[str, Any]:
    """One complete, locally truthful, run-stable environment record."""

    return capture_local_environment(
        hardware_class="swarm-b07-s8-acceptance-host",
        memory_mib=_MEMORY_MIB,
        terminal_profile=TERMINAL_PROFILE,
        limits={
            "artifact_max_bytes": ARTIFACT_MAX_BYTES,
            "artifact_max_files": 64,
            "step_timeout_ms": 30_000,
        },
    )


def canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def record_probe_session(
    app_path: Path,
    recording_path: Path,
    *,
    texts: tuple[str, ...] = INPUT_TEXTS,
    max_bytes: int | None = None,
) -> None:
    """Record one deterministic declarative session through the real host."""

    loaded = load_fully_validated_app(app_path)
    if not loaded.ok or loaded.plan is None or loaded.source.document is None:
        raise AssertionError("probe application must fully validate")
    recorder_options: dict[str, Any] = {
        "application_id": APP_ID,
        "application_version": "1.0.0",
        "configuration": normalize_app_document(loaded),
        "redaction_policy": RedactionPolicy(secret_values=(RECORD_SECRET,)),
    }
    if max_bytes is not None:
        recorder_options["max_bytes"] = max_bytes
    recorder = ApplicationRecorder(**recorder_options)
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
    try:
        host.start()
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
    finally:
        host.close()
    recorder.finalize(recording_path)


def resign_recording(
    path: Path,
    mutate: Any,
    *,
    name: str = "mutated",
) -> Path:
    """Apply one mutation, optionally re-signing the envelope integrity."""

    document = json.loads(path.read_text(encoding="utf-8"))
    mutate(document)
    envelope = dict(document)
    envelope.pop("integrity", None)
    document["integrity"]["digest"] = (
        "sha256:" + sha256(canonical_json(envelope)).hexdigest()
    )
    target = path.with_name(f"{path.stem}-{name}.json")
    target.write_text(canonical_json(document).decode("utf-8"), encoding="utf-8")
    return target


def protocol_corpus() -> dict[str, Any]:
    return json.loads(PROTOCOL_CORPUS.read_text(encoding="utf-8"))


def telemetry_fixture() -> dict[str, Any]:
    return json.loads(TELEMETRY_FIXTURE.read_text(encoding="utf-8"))


__all__ = [
    "APP_ID",
    "ARTIFACT_MAX_BYTES",
    "AUDIT_CLOCK_MS",
    "EVIDENCE_COMMIT",
    "EVIDENCE_MILESTONE",
    "FIXTURE_APP",
    "INPUT_TEXTS",
    "PACK_ROOT",
    "PROTOCOL_CORPUS",
    "RECORD_SECRET",
    "TERMINAL_PROFILE",
    "TELEMETRY_FIXTURE",
    "acceptance_environment",
    "canonical_json",
    "protocol_corpus",
    "record_probe_session",
    "resign_recording",
    "telemetry_fixture",
]
