"""AVUI-CMD-007 print-above seam.

Wrong-context emissions are no-ops with zero terminal writes and exactly one
structured ``avui.error/v1`` failure; the closed per-line and queue
bounds report over-budget and overflow losses; the UI writer drains
accepted lines live; foreign threads queue until the resume drain, which
runs before the terminal is reacquired; and the shared suspend/resume
golden transcripts restore exactly (spec file 14 V4/V6).

The failure corpus at ``tests/errors/avui_print_above_failures_v1.json``
is consumed byte-identically by ``cpp/tests/test_runtime_print_above.cpp``
(AVUI-TEST-035 cross-runtime parity posture).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import threading
from typing import Any

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Rect, Size
from avui.errors import AvuiError, validate_error_record
from avui.render import FramePipeline, Paintable, Painter
from avui.runtime import (
    Application,
    RuntimeSession,
    RuntimeSessionConfig,
    RuntimeSuspensionHooks,
    VirtualClock,
)
from avui.runtime.print_above import (
    MAX_PRINT_ABOVE_LINE_BYTES,
    MAX_PRINT_ABOVE_QUEUE,
    PRINT_ABOVE_OVER_BUDGET_CODE,
    PRINT_ABOVE_QUEUE_OVERFLOW_CODE,
    PRINT_ABOVE_WRONG_CONTEXT_CODE,
    PrintAboveLane,
)

_GOLDEN_DIR = (
    Path(__file__).resolve().parents[2] / "tests" / "golden" / "suspend-resume"
)
_CORPUS_PATH = (
    Path(__file__).resolve().parents[2] / "tests" / "errors"
    / "avui_print_above_failures_v1.json"
)


class TextRoot(Paintable):
    def __init__(self) -> None:
        self.text = "ready"
        self.rect = Rect()

    def measure(self, available: Size) -> Size:
        return available

    def arrange(self, final_rect: Rect) -> None:
        self.rect = final_rect

    def paint(self, painter: Painter) -> None:
        painter.write_text(self.rect.origin, self.text)


class Fixture:
    def __init__(self) -> None:
        self.clock = VirtualClock()
        self.application = Application("runtime", self.clock)
        self.backend = HeadlessBackend(
            HeadlessConfig(Size(20, 5), backend_version="test")
        )
        self.pipeline = FramePipeline(self.backend, self.clock)
        self.root = TextRoot()
        self.pipeline.mount("root", self.root)

    def session(self, config: RuntimeSessionConfig | None = None) -> RuntimeSession:
        return RuntimeSession(self.application, self.backend, self.pipeline, config)


def _corpus_record(name: str) -> dict[str, Any]:
    corpus = json.loads(_CORPUS_PATH.read_text(encoding="utf-8"))
    for entry in corpus["failures"]:
        if entry["name"] == name:
            record: dict[str, Any] = entry["record"]
            return record
    raise AssertionError(f"missing print-above corpus entry {name}")


def _line_record(line: str) -> str:
    return json.dumps(
        {"line": line, "record": "print_above"},
        sort_keys=True,
        separators=(",", ":"),
    )


def _frame_record(plain_text: str) -> str:
    return json.dumps(
        {"plain_text": plain_text, "height": 6, "record": "restored_frame",
         "width": 24},
        sort_keys=True,
        separators=(",", ":"),
    )


def _transcript(lines: list[str], plain_text: str) -> str:
    return "".join(_line_record(line) + "\n" for line in lines) + (
        _frame_record(plain_text) + "\n"
    )


def _expect_suspend_resume_golden(name: str, transcript: str) -> None:
    path = _GOLDEN_DIR / f"{name}.jsonl"
    if os.environ.get("AVUI_UPDATE_GOLDEN") == "1":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(transcript, encoding="utf-8")
        return
    assert path.exists(), (
        f"missing golden file {path} (regenerate with AVUI_UPDATE_GOLDEN=1)"
    )
    assert path.read_text(encoding="utf-8") == transcript, (
        f"suspend/resume transcript diverged from {path} "
        f"(regenerate with AVUI_UPDATE_GOLDEN=1)"
    )


def test_lane_applies_closed_line_byte_bound() -> None:
    written: list[str] = []
    failures: list[AvuiError] = []
    lane = PrintAboveLane(
        write_sink=written.append, failure_sink=failures.append
    )

    at_bound = "x" * MAX_PRINT_ABOVE_LINE_BYTES
    assert lane.emit(at_bound) is True
    assert lane.queued == 1
    assert failures == []

    one_over = "y" * (MAX_PRINT_ABOVE_LINE_BYTES + 1)
    assert lane.emit(one_over) is False
    assert lane.queued == 1
    assert len(failures) == 1
    assert failures[0].code == PRINT_ABOVE_OVER_BUDGET_CODE
    record = failures[0].to_error_record()
    validate_error_record(record)
    assert record == _corpus_record("over_budget")

    # UTF-8 lines are bounded by encoded bytes, not code points.
    two_byte_at_bound = "é" * 32768
    assert len(two_byte_at_bound.encode("utf-8")) == MAX_PRINT_ABOVE_LINE_BYTES
    assert lane.emit(two_byte_at_bound) is True
    two_bytes_over = "é" * 32769
    assert len(two_bytes_over.encode("utf-8")) == MAX_PRINT_ABOVE_LINE_BYTES + 2
    assert lane.emit(two_bytes_over) is False
    assert len(failures) == 2
    assert failures[1].code == PRINT_ABOVE_OVER_BUDGET_CODE
    validate_error_record(failures[1].to_error_record())

    assert lane.emitted == 2
    assert lane.overflow_dropped == 0
    assert lane.reported_failures == 2
    lane.drain()
    assert written == [at_bound, two_byte_at_bound]
    assert lane.drained == 2
    assert lane.sink_failures == 0


def test_lane_full_queue_drops_oldest_with_structured_report() -> None:
    written: list[str] = []
    failures: list[AvuiError] = []
    lane = PrintAboveLane(
        write_sink=written.append, failure_sink=failures.append
    )

    for index in range(MAX_PRINT_ABOVE_QUEUE + 1):
        assert lane.emit(f"line {index}") is True
    assert lane.queued == MAX_PRINT_ABOVE_QUEUE
    assert lane.overflow_dropped == 1
    assert len(failures) == 1
    assert failures[0].code == PRINT_ABOVE_QUEUE_OVERFLOW_CODE
    record = failures[0].to_error_record()
    validate_error_record(record)
    assert record == _corpus_record("queue_overflow")

    lane.drain()
    assert len(written) == MAX_PRINT_ABOVE_QUEUE
    assert written[0] == "line 1"  # the oldest line was dropped
    assert written[-1] == "line 1024"
    assert lane.emitted == MAX_PRINT_ABOVE_QUEUE + 1
    assert lane.drained == MAX_PRINT_ABOVE_QUEUE
    assert lane.sink_failures == 0


def test_wrong_context_outside_suspension_writes_nothing_and_fails_once() -> None:
    fixture = Fixture()
    written: list[str] = []
    failures: list[AvuiError] = []
    session = fixture.session(
        RuntimeSessionConfig(
            print_above_sink=written.append,
            print_above_failure_sink=failures.append,
        )
    )
    session.start()

    assert not session.suspension_in_progress
    assert session.print_above("orphan one") is False
    assert session.print_above("orphan two") is False
    assert written == []
    assert len(failures) == 2
    assert failures[0].code == PRINT_ABOVE_WRONG_CONTEXT_CODE
    record = failures[0].to_error_record()
    validate_error_record(record)
    assert record == _corpus_record("wrong_context")
    assert record["retrySafe"] is False
    assert session.print_above_lane.reported_failures == 2

    # The no-op left nothing queued: a full suspension cycle drains zero
    # lines and still performs zero terminal writes.
    session.suspend_for(lambda: None)
    assert written == []

    session.request_shutdown("done")
    session.run_cycle()
    session.close()


def test_over_budget_line_inside_suspension_fails_structured() -> None:
    fixture = Fixture()
    written: list[str] = []
    failures: list[AvuiError] = []
    session = fixture.session(
        RuntimeSessionConfig(
            print_above_sink=written.append,
            print_above_failure_sink=failures.append,
        )
    )
    session.start()

    def activity() -> None:
        one_over = "y" * (MAX_PRINT_ABOVE_LINE_BYTES + 1)
        assert session.print_above(one_over) is False
        assert written == []

    session.suspend_for(activity)
    assert len(failures) == 1
    record = failures[0].to_error_record()
    validate_error_record(record)
    assert record == _corpus_record("over_budget")
    assert written == []  # the resume drain had nothing to write

    session.request_shutdown("done")
    session.run_cycle()
    session.close()


def test_writer_lines_drain_live_during_suspension() -> None:
    fixture = Fixture()
    written: list[str] = []
    failures: list[AvuiError] = []
    session = fixture.session(
        RuntimeSessionConfig(
            print_above_sink=written.append,
            print_above_failure_sink=failures.append,
        )
    )
    session.start()

    def activity() -> None:
        assert session.print_above("live one") is True
        assert session.print_above("live two") is True
        # The writer thread's lines reach the sink immediately, without
        # waiting for the resume drain.
        assert written == ["live one", "live two"]
        fixture.backend.resize(Size(24, 6))
        fixture.root.text = "resumed"

    session.suspend_for(activity)
    assert fixture.backend.plain_text() == "resumed\n\n\n\n\n"
    assert failures == []
    _expect_suspend_resume_golden(
        "print_above_writer",
        _transcript(written, fixture.backend.plain_text()),
    )

    session.request_shutdown("done")
    session.run_cycle()
    session.close()


def test_foreign_thread_lines_queue_until_resume_drain() -> None:
    fixture = Fixture()
    written: list[str] = []
    failures: list[AvuiError] = []
    session = fixture.session(
        RuntimeSessionConfig(
            print_above_sink=written.append,
            print_above_failure_sink=failures.append,
        )
    )
    order: list[str] = []
    accepted: list[bool] = []
    session.set_suspension_hooks(
        RuntimeSuspensionHooks(
            pause=lambda: order.append("pause"),
            reacquired=lambda profile: order.append(
                f"reacquired:{len(written)}"
            ),
            resume=lambda: order.append("resume"),
        )
    )
    session.start()

    def emit_from_foreign_thread() -> None:
        accepted.append(session.print_above("queued one"))
        accepted.append(session.print_above("queued two"))
        accepted.append(session.print_above("queued three"))

    def activity() -> None:
        worker = threading.Thread(target=emit_from_foreign_thread)
        worker.start()
        worker.join()
        assert accepted == [True, True, True]
        assert session.print_above_lane.queued == 3
        # Foreign-thread lines stay queued: no terminal writes yet.
        assert written == []
        fixture.backend.resize(Size(24, 6))
        fixture.root.text = "resumed"

    session.suspend_for(activity)
    assert order == ["pause", "reacquired:3", "resume"]
    assert written == ["queued one", "queued two", "queued three"]
    assert failures == []
    assert fixture.backend.plain_text() == "resumed\n\n\n\n\n"
    _expect_suspend_resume_golden(
        "print_above_queued_resume",
        _transcript(written, fixture.backend.plain_text()),
    )

    session.request_shutdown("done")
    session.run_cycle()
    session.close()
