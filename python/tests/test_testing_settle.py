"""Focused tests for the harness settle primitive (AVUI-TEST-043).

Covers the mandated drain-then-commit-then-tick ordering, mid-settle post
absorption, the typed settle-timeout record with per-lane pending counts,
immediate return once the application task has finished, panic propagation
through settle, and settle argument validation.
"""

from __future__ import annotations

import asyncio

import pytest

from avui import ArgumentError, LifecycleError
from avui.errors import validate_error_record
from avui.runtime import AppState
from avui.runtime.queue import Lane, Message
from avui.testing import HeadlessHarness
from avui.widgets import Label


@pytest.mark.asyncio
async def test_settle_drains_then_commits_then_ticks_in_order() -> None:
    ran: list[str] = []
    label = Label("start")
    harness = HeadlessHarness(label)
    async with harness:
        harness.advance(40)
        entry_ms = harness.clock.now_ms
        entry_commits = harness.backend.commits_succeeded

        def tick_effect() -> None:
            ran.append("tick")
            label.set_text("ticked")

        def work() -> None:
            ran.append("work")
            label.set_text("drained")
            harness.application._runtime.scheduler.call_later(1, tick_effect)

        harness.application.call_in_loop(work)
        await harness.settle()

        assert ran == ["work"]
        assert harness.backend.commits_succeeded == entry_commits + 1
        assert "drained" in harness.plain_text
        assert harness.clock.now_ms == entry_ms + 1

        await harness.settle()
        assert ran == ["work", "tick"]
        assert "ticked" in harness.plain_text
        assert harness.backend.commits_succeeded == entry_commits + 2
        assert harness.clock.now_ms == entry_ms + 34


@pytest.mark.asyncio
async def test_settle_absorbs_mid_settle_posts() -> None:
    ran: list[str] = []
    label = Label("start")
    harness = HeadlessHarness(label)
    async with harness:
        harness.advance(40)
        entry_ms = harness.clock.now_ms
        entry_commits = harness.backend.commits_succeeded

        def step_two() -> None:
            ran.append("step")
            label.set_text("stepped")

        def work() -> None:
            ran.append("work")
            label.set_text("drained")
            harness.application._runtime.scheduler.call_later(0, step_two)

        harness.application.call_in_loop(work)
        await harness.settle()

        assert ran == ["work", "step"]
        assert "stepped" in harness.plain_text
        assert harness.backend.commits_succeeded == entry_commits + 2
        assert harness.clock.now_ms == entry_ms + 34


@pytest.mark.asyncio
async def test_settle_timeout_raises_typed_record_with_lane_counts() -> None:
    harness = HeadlessHarness(Label("suspended"))
    queue = harness.application._runtime.queue
    release = asyncio.Event()

    async def hold() -> None:
        await release.wait()

    async with harness:
        suspension: asyncio.Task[None] = asyncio.create_task(
            harness.application.suspend_for(hold)
        )
        await harness.wait_until(
            lambda: harness.application.state is AppState.SUSPENDED,
            description="runtime suspension active",
        )
        queue.post(Message(Lane.INTERNAL, lambda: None))
        with pytest.raises(LifecycleError, match="drain stage") as raised:
            await harness.settle(timeout=0.25)
        error = raised.value
        assert error.code == "testing.harness_settle_timeout"
        assert error.context["application_id"] == "test-app"
        assert error.context["stage"] == "drain"
        assert isinstance(error.context["elapsed_ms"], int)
        pending = error.context["pending"]
        assert isinstance(pending, dict)
        assert set(pending) == {
            "lifecycle",
            "input",
            "provider",
            "timer",
            "internal",
        }
        internal = pending["internal"]
        assert isinstance(internal, int)
        assert internal >= 1

        record = error.to_error_record()
        validate_error_record(record)
        assert record["code"] == "testing.harness_settle_timeout"

        release.set()
        await suspension
    assert harness.exit_code == 0


@pytest.mark.asyncio
async def test_settle_returns_immediately_after_application_finishes() -> None:
    harness = HeadlessHarness(Label("done"))
    await harness.start()
    await harness.stop()
    entry_ms = harness.clock.now_ms
    await harness.settle()
    assert harness.clock.now_ms == entry_ms
    assert harness.exit_code == 0
    assert not harness.running


@pytest.mark.asyncio
async def test_settle_propagates_application_panic_instead_of_timing_out() -> None:
    harness = HeadlessHarness(Label("boom"))
    queue = harness.application._runtime.queue

    def boom() -> None:
        raise RuntimeError("application panicked inside settle")

    await harness.start()
    queue.post(Message(Lane.INTERNAL, boom))
    with pytest.raises(RuntimeError, match="application panicked"):
        await harness.settle(timeout=1.0)
    assert not harness.running


@pytest.mark.asyncio
async def test_settle_validates_timeout_and_settles_quiet_app() -> None:
    harness = HeadlessHarness(Label("quiet"))
    async with harness:
        entry_commits = harness.backend.commits_succeeded
        entry_ms = harness.clock.now_ms
        await harness.settle()
        assert harness.backend.commits_succeeded == entry_commits
        assert harness.clock.now_ms == entry_ms + 1

        for bad in (0, -1, "x"):
            with pytest.raises(ArgumentError) as rejected:
                await harness.settle(timeout=bad)  # type: ignore[arg-type]
            assert rejected.value.context["parameter"] == "timeout"
            assert rejected.value.context["source"] == (
                "avui.testing.HeadlessHarness.settle"
            )


@pytest.mark.asyncio
async def test_settle_without_start_returns_silently() -> None:
    harness = HeadlessHarness(Label("fresh"))
    await harness.settle()
    assert harness.exit_code is None
    assert not harness.running
