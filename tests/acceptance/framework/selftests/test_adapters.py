"""Self-tests for the headless/virtual-time and recording adapters (B02).

These exercise the real AVUI harness surface: the async headless backend over
a virtual clock, and application recording in the shared ``avui.record/v1``
envelope, finalized and verified like any other recording.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

from avui.geometry import Point, Size
from avui.render import Canvas, Cell, Style, display_list_from_canvas
from avui.widgets import Label

from framework.adapters import (
    LOCAL_CAPABILITIES,
    create_headless_run,
    start_recording,
    verify_recording_file,
)
from framework.artifacts import BoundedArtifactDir
from framework.examples import example_environment
from framework.registry import ScenarioDefinition, ScenarioRegistry, Step
from framework.result import validate_result
from framework.runner import run_scenario


def frame(seq: int = 1):
    canvas = Canvas(Size(4, 1))
    canvas.set_cell(Point(0, 0), Cell(grapheme="A", style=Style()))
    return replace(display_list_from_canvas(canvas), seq=seq)


def test_headless_run_is_virtual_time_and_deterministic():
    async def exercise() -> str:
        run = create_headless_run(Label("hello"))
        async with run.harness:
            await run.harness.wait_for_text("hello")
            run.advance(250)
            await run.harness.wait_until(
                lambda: run.clock.now_ms >= 250,
                description="virtual clock advanced",
            )
            return run.harness.plain_text

    assert "hello" in asyncio.run(exercise())
    assert {"headless", "virtual-time", "display-list-golden"} <= LOCAL_CAPABILITIES
    assert "recording" not in LOCAL_CAPABILITIES  # provided only with a recorder


def test_recording_adapter_round_trips_the_b02_envelope(tmp_path):
    recorder = start_recording(
        application_id="com.example.acceptance",
        application_version="1",
        configuration={"schema": "avui.app/v1"},
    )
    assert recorder.capture_frame(10, frame(seq=1))
    assert recorder.capture_frame(20, frame(seq=2))
    path = tmp_path / "scenario.recording.json"
    metadata = recorder.finalize(path)
    assert metadata.frames == 2

    evidence = verify_recording_file(path)
    assert evidence["schema"] == "avui.record/v1"
    assert evidence["verified"] is True
    assert evidence["reason"] is None
    assert evidence["frames"] == 2


def test_scenario_run_records_and_verifies_a_b02_recording(tmp_path):
    artifacts = BoundedArtifactDir(tmp_path / "artifacts")
    recorder = start_recording(application_id="com.example.acceptance")

    def step(context) -> None:
        assert recorder.capture_frame(10, frame(seq=1))
        context.assert_equal("frames", 1, recorder.frames)

    registry = ScenarioRegistry()
    registry.register(
        ScenarioDefinition(
            id="AC-RECORD-1",
            title="recording adapter evidence",
            family="framework-demo",
            requirements=("AVUI-TEST-029",),
            profile="TP-HEADLESS-80x24",
            capabilities=("recording", "headless", "virtual-time"),
            steps=(Step(id="capture", run=step),),
        )
    )
    result = run_scenario(
        registry,
        "AC-RECORD-1",
        environment=example_environment(),
        current_milestone="M6",
        supported_capabilities=("headless", "virtual-time", "recording"),
        recorder=recorder,
        artifacts=artifacts,
        commit="367d75c",
    )
    assert result["status"] == "pass", result["failure"]
    assert validate_result(result) == []
    assert result["recording"]["schema"] == "avui.record/v1"
    assert result["recording"]["verified"] is True
    assert result["recording"]["artifact"] == "ac-record-1.recording.json"
    evidence = verify_recording_file(artifacts.root / "ac-record-1.recording.json")
    assert evidence["verified"] is True
    assert any(
        entry["name"] == "ac-record-1.recording.json" for entry in result["artifacts"]
    )
