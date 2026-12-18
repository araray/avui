"""Headless/virtual-time and recording adapters (B02 ``avui.record/v1``).

These adapters wire the framework to the real AVUI/Python harness surface:
the async headless harness over a virtual clock, and application recording in
the shared recording envelope so acceptance evidence replays like any other
recording. Unlike the pure framework modules this one imports ``avui``; run
the framework with the package importable (``PYTHONPATH=$PWD/python``).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from avui.backend import CapabilityProfile
from avui.geometry import Size
from avui.persistence import ApplicationRecorder, load_recording, verify_recording
from avui.runtime.clock import VirtualClock
from avui.runtime.event import Event
from avui.testing.artifacts import visible_terminal_capabilities
from avui.testing.harness import HeadlessHarness
from avui.widget.widget import Widget

RECORDING_SCHEMA_ID = "avui.record/v1"

# Capabilities the local headless runtime provides out of the box.
LOCAL_CAPABILITIES = (
    frozenset({"display-list-golden", "headless", "virtual-time"})
    | visible_terminal_capabilities()
)

DEFAULT_PROFILE_SIZES: dict[str, tuple[int, int]] = {
    "TP-HEADLESS-80x24": (80, 24),
    "TP-HEADLESS-120x40": (120, 40),
    "TP-HEADLESS-200x60": (200, 60),
}


@dataclass
class HeadlessRun:
    """One deterministic headless scenario substrate."""

    clock: VirtualClock
    harness: HeadlessHarness

    def inject_key(self, chord: str) -> None:
        self.harness.inject_key(chord)

    def inject_event(self, event: Event) -> None:
        self.harness.inject(event)

    def advance(self, milliseconds: int) -> int:
        return self.clock.advance(milliseconds)


def create_headless_run(
    root: Widget,
    *,
    profile: str = "TP-HEADLESS-80x24",
    size: tuple[int, int] | None = None,
    max_recorded_frames: int = 256,
) -> HeadlessRun:
    """Create a virtual-time headless run sized for the terminal profile."""

    columns, rows = size or DEFAULT_PROFILE_SIZES.get(profile, (80, 24))
    harness = HeadlessHarness(
        root,
        size=Size(columns, rows),
        max_recorded_frames=max_recorded_frames,
    )
    return HeadlessRun(clock=harness.clock, harness=harness)


def start_recording(
    *,
    application_id: str,
    application_version: str = "0",
    configuration: dict[str, Any] | None = None,
    max_bytes: int | None = None,
) -> ApplicationRecorder:
    """Open a B02 recording envelope for the scenario run."""

    options: dict[str, Any] = {
        "application_id": application_id,
        "application_version": application_version,
        "configuration": configuration or {"schema": "avui.app/v1"},
    }
    if max_bytes is not None:
        options["max_bytes"] = max_bytes
    return ApplicationRecorder(**options)


def capture_frame(recorder: ApplicationRecorder, tick_ms: int, frame: Any) -> bool:
    """Capture one display frame into the recording envelope."""

    return recorder.capture_frame(tick_ms, frame)


def capture_input(recorder: ApplicationRecorder, event: Event) -> bool:
    """Capture one normalized input event into the recording envelope."""

    return recorder.capture_input(event)


def capture_capabilities(
    recorder: ApplicationRecorder,
    sequence: int,
    profile: CapabilityProfile | None = None,
) -> bool:
    """Capture a capability profile snapshot into the recording envelope."""

    return recorder.capture_capabilities(sequence, profile or CapabilityProfile())


def verify_recording_file(path: Path | str) -> dict[str, Any]:
    """Load and structurally verify a finalized recording; return evidence."""

    recording = load_recording(Path(path))
    result = verify_recording(recording)
    return {
        "schema": RECORDING_SCHEMA_ID,
        "verified": bool(result.ok),
        "reason": None if result.ok else result.reason,
        "frames": len(recording.display),
    }


__all__ = [
    "DEFAULT_PROFILE_SIZES",
    "HeadlessRun",
    "LOCAL_CAPABILITIES",
    "RECORDING_SCHEMA_ID",
    "capture_capabilities",
    "capture_frame",
    "capture_input",
    "create_headless_run",
    "start_recording",
    "verify_recording_file",
]
