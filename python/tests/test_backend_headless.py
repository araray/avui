"""Python headless backend conformance (AVUI-BCK-004/006/008/013).

Headless first-tier conformance (AVUI-PY-016) and the full inspection
surface: cell matrix, trailing-space-aware plain text, styled runs, and
the canonical serialized display-list snapshot (AVUI-PY-020).
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from avui.backend import (
    BackendError,
    BackendErrorKind,
    CapabilityProfile,
    HeadlessBackend,
    HeadlessConfig,
    InputCapabilities,
    InputModes,
    KeyboardProtocol,
    MouseMode,
    OutputCapabilities,
    TrailingSpacePolicy,
)
from avui.core import Point, Rect, Size
from avui.render import Cell, Color, Cursor, CursorShape, Style
from avui.runtime import Event, VirtualClock


def text_cells(text: str) -> tuple[Cell, ...]:
    return tuple(Cell(grapheme=character) for character in text)


def test_capability_profile_is_canonical_and_round_trips() -> None:
    profile = CapabilityProfile()
    restored = CapabilityProfile.deserialize(profile.serialize())
    assert restored == profile
    assert restored.serialize() == profile.serialize()
    assert '"$schema":"avui.caps/v1"' in profile.serialize()


def test_lifecycle_and_transaction_discipline() -> None:
    backend = HeadlessBackend(HeadlessConfig(Size(10, 3)))
    profile = backend.initialize()
    assert profile.backend.name == "headless"
    assert backend.size == Size(10, 3)

    with pytest.raises(BackendError):
        backend.write_run(Point(), Style(), text_cells("x"))
    backend.begin_transaction()
    with pytest.raises(BackendError):
        backend.begin_transaction()
    assert backend.commit()

    backend.shutdown()
    backend.shutdown()
    assert backend.shutdown_called
    with pytest.raises(BackendError):
        backend.begin_transaction()

    backend.push_event(Event("input.text", payload={"text": "stale"}))
    backend.request_shutdown()
    assert backend.initialize().size == Size(10, 3)
    assert backend.initialized and not backend.shutdown_called
    assert backend.poll_event() is None
    assert not backend.take_shutdown_request()
    backend.begin_transaction()
    assert backend.commit()
    backend.shutdown()


def test_commit_inspection_cursor_title_and_trailing_spaces() -> None:
    backend = HeadlessBackend(HeadlessConfig(Size(10, 3)))
    backend.initialize()
    red = Style(fg=Color.named(1))
    backend.begin_transaction()
    backend.write_run(Point(1, 1), red, text_cells("hi"))
    backend.clear_region(Rect.from_xywh(5, 2, 2, 1), Style())
    backend.set_cursor(Cursor(Point(2, 1), CursorShape.BAR))
    backend.set_title("Demo")
    assert backend.commit()

    assert backend.committed_canvas.cell(Point(1, 1)).grapheme == "h"
    assert backend.plain_text() == "\n hi\n"
    preserved = backend.plain_text(TrailingSpacePolicy.PRESERVE)
    assert len(preserved) == 10 + 1 + 10 + 1 + 10
    assert len(backend.styled_runs()) == 1
    assert backend.snapshot().serialize() == backend.snapshot().serialize()
    assert backend.snapshot().title == "Demo"
    assert len(backend.recorded_frames) == 1
    assert backend.recorded_frames[0].seq == 1
    assert backend.recorded_frames[0].cursor == Cursor(Point(2, 1), CursorShape.BAR)


def test_scripted_events_shutdown_resize_and_virtual_clock() -> None:
    backend = HeadlessBackend(HeadlessConfig(Size(10, 3)))
    backend.initialize()
    clock = VirtualClock(10)
    event = Event("input.text", seq=1, ts_ms=clock.now_ms, payload={"text": "a"})
    backend.push_event(event)
    event.payload["text"] = "mutated after enqueue"
    assert backend.wait_for_event(0)
    assert backend.pending_events == 1
    queued = backend.poll_event()
    assert queued is not None
    assert queued.payload == {"text": "a"}
    assert backend.poll_event() is None

    assert clock.advance(7) == 17
    backend.request_shutdown()
    assert backend.wait_for_event(5)
    assert backend.take_shutdown_request()
    assert not backend.take_shutdown_request()

    backend.resize(Size(40, 12))
    assert backend.size == Size(40, 12)
    assert backend.capabilities.size == Size(40, 12)
    assert backend.committed_canvas.size == Size(40, 12)


def test_recoverable_and_fatal_commit_failures_do_not_advance_frame() -> None:
    backend = HeadlessBackend(HeadlessConfig(Size(4, 1)))
    backend.initialize()
    backend.begin_transaction()
    backend.write_run(Point(), Style(), text_cells("a"))
    assert backend.commit()

    backend.fail_next_commits(2)
    for _ in range(2):
        backend.begin_transaction()
        backend.write_run(Point(), Style(), text_cells("b"))
        assert not backend.commit()
        assert backend.committed_canvas.cell(Point()).grapheme == "a"
    backend.begin_transaction()
    backend.write_run(Point(), Style(), text_cells("b"))
    assert backend.commit()
    assert backend.committed_canvas.cell(Point()).grapheme == "b"
    assert backend.commits_attempted == 4
    assert backend.commits_succeeded == 2

    backend.fail_next_commit_fatal()
    backend.begin_transaction()
    with pytest.raises(BackendError) as caught:
        backend.commit()
    assert caught.value.kind is BackendErrorKind.FATAL
    assert caught.value.operation == "commit"


def test_input_mode_negotiation_and_title_gating() -> None:
    input_caps = InputCapabilities(
        mouse=MouseMode.SGR_1006,
        focus_events=True,
        bracketed_paste=True,
        keyboard_protocol=KeyboardProtocol.KITTY,
    )
    profile = replace(
        CapabilityProfile(),
        input=input_caps,
        output=OutputCapabilities(title=False),
    )
    backend = HeadlessBackend(profile=profile)
    backend.initialize()
    requested = InputModes(True, True, MouseMode.X10, True)
    assert backend.set_input_modes(requested) == InputModes(
        True, True, MouseMode.SGR_1006, True
    )
    backend.set_title("ignored")
    assert backend.current_title is None
    assert backend.titles_dropped == 1


def test_recorded_frame_history_is_bounded() -> None:
    backend = HeadlessBackend(HeadlessConfig(Size(4, 1), max_recorded_frames=2))
    backend.initialize()
    for index in range(4):
        backend.begin_transaction()
        backend.write_run(Point(), Style(), text_cells(str(index)))
        assert backend.commit()
    assert len(backend.recorded_frames) == 2
    assert backend.recorded_frames_dropped == 2
    assert backend.recorded_frames[-1].seq == 4


def test_committed_canvas_inspection_cannot_mutate_backend_state() -> None:
    backend = HeadlessBackend(HeadlessConfig(Size(2, 1)))
    backend.initialize()
    inspected = backend.committed_canvas
    inspected.set_cell(Point(), Cell(grapheme="x"))
    assert backend.committed_canvas.cell(Point()) == Cell.blank()


def test_scripted_input_revalidates_mutated_payloads() -> None:
    backend = HeadlessBackend()
    backend.initialize()
    event = Event("timer.fired", payload=[])
    event.payload.append(object())
    with pytest.raises(ValueError):
        backend.push_event(event)
    assert backend.pending_events == 0
