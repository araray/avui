"""Focused structured-error boundary tests for harness/golden/headless/clock.

Covers B00-P6: malformed golden/frame/event data, clock regression,
transaction misuse, harness diagnostic construction, large bounded diffs,
and process-fatal propagation through harness waits.
"""

from __future__ import annotations

from dataclasses import replace
import json

import pytest

from avui import ArgumentError
from avui.backend import (
    BackendError,
    BackendErrorKind,
    HeadlessBackend,
    HeadlessConfig,
)
from avui.core import Point, Size
from avui.render import Cell, DisplayListError, Style
from avui.runtime import Event, VirtualClock
from avui.testing import (
    HeadlessHarness,
    assert_display_list,
    assert_frame_sequence,
    assert_plain_text,
)
from avui.widgets import Label


def text_cells(text: str) -> tuple[Cell, ...]:
    return tuple(Cell(grapheme=character) for character in text)


def committed_frame(content: str) -> HeadlessBackend:
    backend = HeadlessBackend(HeadlessConfig(Size(max(len(content), 4), 1)))
    backend.initialize()
    backend.begin_transaction()
    backend.write_run(Point(), Style(), text_cells(content))
    backend.commit()
    return backend


def test_virtual_clock_bounds_and_regression_raise_structured_errors() -> None:
    with pytest.raises(ArgumentError) as construction:
        VirtualClock(-1)  # type: ignore[arg-type]
    assert construction.value.code == "validation.failed"
    assert construction.value.context["parameter"] == "now_ms"
    assert construction.value.context["source"] == "avui.runtime.VirtualClock"
    assert isinstance(construction.value, ValueError)
    assert construction.value.retry_safe is True

    clock = VirtualClock(10)
    with pytest.raises(ArgumentError) as advance:
        clock.advance(-1)
    assert advance.value.context["parameter"] == "milliseconds"
    assert advance.value.context["source"] == "avui.runtime.VirtualClock.advance"
    assert isinstance(advance.value, ValueError)
    assert clock.now_ms == 10

    with pytest.raises(ArgumentError) as regression:
        clock.set(5)
    assert regression.value.context["parameter"] == "now_ms"
    assert regression.value.context["source"] == "avui.runtime.VirtualClock.set"
    assert isinstance(regression.value, ValueError)
    assert clock.now_ms == 10

    for bad in (True, 1.5, "10", None):
        with pytest.raises(ArgumentError) as typing:
            VirtualClock(bad)  # type: ignore[arg-type]
        assert isinstance(typing.value, TypeError)
    assert clock.advance(0) == 10


def test_headless_config_and_backend_arguments_are_structured() -> None:
    with pytest.raises(ArgumentError) as config:
        HeadlessConfig(max_recorded_frames=-1)
    assert config.value.context["parameter"] == "max_recorded_frames"
    assert config.value.context["source"] == "avui.backend.HeadlessConfig"
    assert isinstance(config.value, ValueError)

    backend = HeadlessBackend()
    backend.initialize()
    with pytest.raises(ArgumentError) as event:
        backend.push_event(object())  # type: ignore[arg-type]
    assert event.value.context["parameter"] == "event"
    assert event.value.context["source"] == ("avui.backend.HeadlessBackend.push_event")
    assert isinstance(event.value, TypeError)
    assert backend.pending_events == 0

    with pytest.raises(ArgumentError) as failures:
        backend.fail_next_commits(-1)
    assert failures.value.context["parameter"] == "count"
    assert failures.value.context["source"] == (
        "avui.backend.HeadlessBackend.fail_next_commits"
    )
    assert isinstance(failures.value, ValueError)


def test_transaction_misuse_keeps_structured_backend_failures() -> None:
    backend = HeadlessBackend(HeadlessConfig(Size(4, 1)))
    backend.initialize()

    with pytest.raises(BackendError) as commit:
        backend.commit()
    assert commit.value.code == "io.backend_operation_failed"
    assert commit.value.context["operation"] == "commit"
    assert commit.value.context["kind"] == "fatal"

    with pytest.raises(BackendError) as wait:
        backend.wait_for_event(-1)
    assert wait.value.kind is BackendErrorKind.FATAL
    assert wait.value.context["operation"] == "wait_for_event"

    backend.begin_transaction()
    with pytest.raises(BackendError) as nested:
        backend.begin_transaction()
    assert nested.value.code == "io.backend_operation_failed"
    assert nested.value.context["operation"] == "begin_transaction"
    backend.commit()
    assert backend.commits_succeeded == 1


def test_golden_assertions_reject_malformed_values_structurally() -> None:
    frame = committed_frame("ok")
    snapshot = frame.snapshot()
    serialized = snapshot.serialize()

    assert_display_list(snapshot, serialized)
    with pytest.raises(ArgumentError) as actual:
        assert_display_list(object(), serialized)  # type: ignore[arg-type]
    assert actual.value.context["parameter"] == "actual"
    assert actual.value.context["source"] == "avui.testing.golden"
    assert isinstance(actual.value, TypeError)

    with pytest.raises(ArgumentError) as flag:
        assert_display_list(snapshot, serialized, ignore_sequence="yes")  # type: ignore[arg-type]
    assert flag.value.context["parameter"] == "ignore_sequence"
    assert isinstance(flag.value, TypeError)
    record = json.loads(flag.value.serialize())
    assert record["schema"] == "avui.error/v1"
    assert record["code"] == "validation.failed"

    with pytest.raises(DisplayListError):
        assert_display_list(snapshot, "{not json")

    with pytest.raises(ArgumentError) as expected_text:
        assert_plain_text("a", b"bytes")  # type: ignore[arg-type]
    assert expected_text.value.context["parameter"] == "expected"
    with pytest.raises(ArgumentError) as actual_text:
        assert_plain_text(12, "a")  # type: ignore[arg-type]
    assert actual_text.value.context["parameter"] == "actual"

    with pytest.raises(ArgumentError) as frame_actual:
        assert_frame_sequence(("serialized",), ())
    assert frame_actual.value.context["parameter"] == "actual"
    with pytest.raises(ArgumentError) as frame_expected:
        assert_frame_sequence((), "serialized")
    assert frame_expected.value.context["parameter"] == "expected"


def test_harness_constructor_and_actions_are_structured() -> None:
    with pytest.raises(ArgumentError) as root:
        HeadlessHarness(object())  # type: ignore[arg-type]
    assert root.value.context["parameter"] == "root"
    assert root.value.context["source"] == "avui.testing.HeadlessHarness"
    assert root.value.code == "validation.failed"
    assert isinstance(root.value, TypeError)

    harness = HeadlessHarness(Label("bounds"))
    with pytest.raises(ArgumentError) as text:
        harness.inject_text(5)  # type: ignore[arg-type]
    assert text.value.context["parameter"] == "text"
    assert text.value.context["source"] == ("avui.testing.HeadlessHarness.inject_text")


@pytest.mark.asyncio
async def test_harness_wait_arguments_are_structured() -> None:
    harness = HeadlessHarness(Label("wait"))

    with pytest.raises(ArgumentError) as predicate:
        await harness.wait_until(object())  # type: ignore[arg-type]
    assert predicate.value.context["parameter"] == "predicate"
    assert predicate.value.context["source"] == (
        "avui.testing.HeadlessHarness.wait_until"
    )
    with pytest.raises(ArgumentError) as timeout:
        await harness.wait_until(lambda: True, timeout=0)
    assert timeout.value.context["parameter"] == "timeout"
    with pytest.raises(ArgumentError) as description:
        await harness.wait_until(lambda: True, description="")
    assert description.value.context["parameter"] == "description"
    with pytest.raises(ArgumentError) as advance:
        await harness.wait_until(lambda: True, advance_ms=-1)
    assert advance.value.context["parameter"] == "advance_ms"
    with pytest.raises(ArgumentError) as text:
        await harness.wait_for_text("")
    assert text.value.context["parameter"] == "text"
    with pytest.raises(ArgumentError) as timeout:
        await harness.stop(timeout=0)
    assert timeout.value.context["parameter"] == "timeout"
    assert timeout.value.context["source"] == "avui.testing.HeadlessHarness.stop"


@pytest.mark.asyncio
async def test_harness_frame_and_event_injection_stays_catch_compatible() -> None:
    harness = HeadlessHarness(Label("events"), size=Size(12, 2))
    async with harness:
        with pytest.raises(TypeError, match="requires an Event"):
            harness.inject(object())  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="advance must be non-negative"):
            await harness.wait_until(lambda: False, advance_ms=-1)
        harness.inject(Event("input.text", payload={"text": "ready"}))
        assert harness.backend.pending_events == 1
        await harness.wait_until(
            lambda: harness.backend.pending_events == 0,
            description="injected event drain",
        )


def test_large_golden_diffs_stay_bounded_and_canonical() -> None:
    backend = HeadlessBackend(HeadlessConfig(Size(60, 30), max_recorded_frames=2))
    backend.initialize()
    backend.begin_transaction()
    for row in range(30):
        backend.write_run(
            Point(0, row),
            Style(),
            text_cells(f"row-{row:02d} " + "x" * 40),
        )
    assert backend.commit()

    rendered = backend.plain_text()
    assert_plain_text(rendered, rendered)
    mismatched = "row-00 " + "y" * 40
    with pytest.raises(AssertionError) as difference:
        assert_plain_text(rendered, mismatched + rendered[len(mismatched) :])
    message = difference.value.args[0]
    assert "expected-plain-text" in message
    assert len(message) < 4 * len(rendered)

    snapshot = backend.snapshot()
    canonical = snapshot.serialize()
    assert_display_list(snapshot, canonical)
    with pytest.raises(AssertionError, match="expected-display-list"):
        assert_display_list(snapshot, replace(snapshot, title="different").serialize())


@pytest.mark.asyncio
async def test_fatal_conditions_propagate_through_harness_waits() -> None:
    harness = HeadlessHarness(Label("fatal"), size=Size(12, 2))

    def keyboard_interrupt() -> bool:
        raise KeyboardInterrupt

    def system_exit() -> bool:
        raise SystemExit(2)

    async with harness:
        with pytest.raises(KeyboardInterrupt):
            await harness.wait_until(keyboard_interrupt, timeout=1)
        with pytest.raises(SystemExit):
            await harness.wait_until(system_exit, timeout=1)
    assert harness.exit_code == 0
    assert not harness.running


@pytest.mark.asyncio
async def test_early_application_exit_is_reported_as_assertion() -> None:
    harness = HeadlessHarness(Label("early"), size=Size(12, 2))
    async with harness:
        harness.application.stop(7, reason="early exit")
        with pytest.raises(AssertionError, match="application stopped before"):
            await harness.wait_until(lambda: False, timeout=2)
    assert harness.exit_code == 7
