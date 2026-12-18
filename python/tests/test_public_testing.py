"""Stable public typing and headless test-support surface.

The public test-support layer of AVUI-PY-030: HeadlessHarness drives
the real Application with a virtual clock, provider doubles, frame
history, and readable plain-text/display-list golden diffs.

Harness clock and filesystem arrive as injected fakes (AVUI-PLG-018).
"""

from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path
import subprocess
import sys
import threading

import pytest

from avui.data.providers import CallableProvider
from avui.geometry import Size
from avui.layout import Vertical
from avui.runtime import AppState, Event
from avui.testing import (
    HeadlessHarness,
    TestProvider as AvuiTestProvider,
    TestStep as AvuiTestStep,
    TestStepKind as AvuiTestStepKind,
    VirtualClock,
    assert_display_list,
    assert_frame_sequence,
    assert_plain_text,
)
from avui.widgets import Label, Table


PYTHON_ROOT = Path(__file__).resolve().parents[1]


def test_top_level_typing_protocols_are_backend_inert() -> None:
    script = """
import sys
from avui import (
    AsyncCloseable, BackendFactory, Clock, Closeable, EventHandler,
    JsonScalar, JsonValue, MaybeAwaitable,
)
import avui.typing
assert not any(
    name == "avui.backend" or name.startswith("avui.backend.")
    for name in sys.modules
)
"""
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(PYTHON_ROOT)
    completed = subprocess.run(
        [sys.executable, "-c", script],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    assert completed.returncode == 0, completed.stderr


def test_testing_facade_exposes_real_provider_doubles() -> None:
    clock = VirtualClock(5)
    assert clock.advance(7) == 12
    step = AvuiTestStep(
        kind=AvuiTestStepKind.EMIT_VALUE,
        value={"ready": True},
    )
    assert step.value == {"ready": True}
    assert AvuiTestProvider.__test__ is False


@pytest.mark.asyncio
async def test_headless_harness_runs_binding_injection_time_and_cleanup() -> None:
    table = Table(id="records")
    release_rows = threading.Event()

    def rows() -> list[dict[str, object]]:
        if not release_rows.wait(1):
            raise TimeoutError("test rows were not released")
        return [{"name": "alpha", "value": 12.5}]

    harness = HeadlessHarness(
        Vertical(Label("Metrics"), table),
        id="testing-facade",
        size=Size(32, 6),
    )
    harness.application.providers.add(
        "rows",
        CallableProvider(rows),
    )
    harness.application.bind(
        source="provider:rows.records",
        target="widget:records.rows",
    )

    async with harness:
        assert table.model.row_count == 0
        release_rows.set()
        await harness.wait_for_text("12.5")
        assert harness.running
        assert table.model.row_count == 1
        assert harness.snapshot == harness.backend.snapshot()
        assert harness.frames

        serialized = harness.snapshot.serialize()
        harness.assert_display(serialized)
        assert_display_list(harness.snapshot, serialized)
        assert_frame_sequence(harness.frames, harness.frames)

        harness.inject_text("ignored")
        harness.inject_key("Ctrl+X")
        await harness.wait_until(
            lambda: harness.backend.pending_events == 0,
            description="injected event drain",
        )
        before_advance = harness.clock.now_ms
        assert harness.advance(25) == before_advance + 25

    assert harness.exit_code == 0
    assert harness.application.state is AppState.TERMINATED


def test_golden_assertions_report_readable_differences() -> None:
    assert_plain_text("hello", "hello")
    with pytest.raises(AssertionError, match="expected-plain-text"):
        assert_plain_text("actual", "expected")

    harness = HeadlessHarness(Label("golden"), size=Size(12, 2))
    empty = harness.backend.snapshot()
    different = replace(empty, title="different")
    with pytest.raises(AssertionError, match="expected-display-list"):
        assert_display_list(empty, different)
    with pytest.raises(AssertionError, match="frame count differs"):
        assert_frame_sequence((empty,), ())


@pytest.mark.asyncio
async def test_inject_requires_normalized_event() -> None:
    harness = HeadlessHarness(Label("event"))
    with pytest.raises(ValueError, match="advance must be non-negative"):
        await harness.wait_until(lambda: False, advance_ms=-1)
    with pytest.raises(TypeError, match="requires an Event"):
        harness.inject(object())  # type: ignore[arg-type]
    event = Event("input.text", payload={"text": "ready"})
    harness.inject(event)
    assert harness.backend.pending_events == 1
    assert await harness.stop() == 0
