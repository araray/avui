"""Async headless harness over the supported high-level Application API."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from types import TracebackType
from typing import TYPE_CHECKING

from avui import Application, LifecycleError
from avui.backend.headless import HeadlessBackend, HeadlessConfig
from avui.errors import ArgumentError
from avui.geometry import Size
from avui.input.keys import parse_key_chord
from avui.render.display_list import DisplayList
from avui.runtime.clock import VirtualClock
from avui.runtime.event import Event
from avui.runtime.queue import Lane, Message, PostResult
from avui.runtime.scheduler import NO_TIMER
from avui.widget.widget import Widget

from .clock import advance_to
from .events import EventTap, observe_events
from .golden import assert_display_list, assert_plain_text

if TYPE_CHECKING:  # pragma: no cover - typing only
    from avui.render.pipeline import FramePipeline

_SETTLE_TICK_MS = 1

_SETTLE_LANES: tuple[tuple[Lane, str], ...] = (
    (Lane.LIFECYCLE, "lifecycle"),
    (Lane.INPUT, "input"),
    (Lane.PROVIDER, "provider"),
    (Lane.TIMER, "timer"),
    (Lane.INTERNAL, "internal"),
)


class HeadlessHarness:
    """Own a deterministic code-constructed application for async tests."""

    def __init__(
        self,
        root: Widget,
        *,
        id: str = "test-app",
        title: str = "",
        size: Size = Size(80, 24),
        max_recorded_frames: int = 1024,
    ) -> None:
        if not isinstance(root, Widget):
            raise ArgumentError(
                "headless harness root must be a Widget",
                parameter="root",
                source="avui.testing.HeadlessHarness",
            )
        self._root_widget = root
        self.clock = VirtualClock()
        self.backend = HeadlessBackend(
            HeadlessConfig(size=size, max_recorded_frames=max_recorded_frames)
        )
        self.application = Application(
            id=id,
            title=title,
            backend=self.backend,
            clock=self.clock,
        )
        self.application.set_root(root)
        self._task: asyncio.Task[int] | None = None
        self._exit_code: int | None = None

    @property
    def running(self) -> bool:
        task = self._task
        return task is not None and not task.done()

    @property
    def exit_code(self) -> int | None:
        return self._exit_code

    @property
    def plain_text(self) -> str:
        return self.backend.plain_text()

    @property
    def snapshot(self) -> DisplayList:
        return self.backend.snapshot()

    @property
    def frames(self) -> tuple[DisplayList, ...]:
        return self.backend.recorded_frames

    def _wake(self) -> None:
        result = self.application._runtime.queue.post(
            Message(Lane.INTERNAL, lambda: None, "testing.harness.wake")
        )
        if result is PostResult.REJECTED:
            raise LifecycleError(
                "headless harness could not wake the runtime queue",
                code="runtime.harness_queue_rejected",
                retry_safe=True,
                context={"application_id": self.application.id, "lane": "internal"},
                remediation="Drain the bounded runtime queue and retry the harness operation.",
            )

    async def start(self, *, timeout: float = 2.0) -> None:
        """Start and wait until the first frame commits."""

        if self._task is not None:
            raise LifecycleError(
                "headless harness has already been started",
                code="runtime.harness_already_started",
                context={"application_id": self.application.id, "operation": "start"},
                remediation="Reuse the active harness or close it before creating another run.",
            )
        self._task = asyncio.create_task(
            self.application.run_until_stopped(),
            name=f"avui-headless:{self.application.id}",
        )
        try:
            await self.wait_until(
                lambda: self.backend.commits_succeeded > 0,
                timeout=timeout,
                description="first committed frame",
            )
        except BaseException:
            await self.stop(timeout=timeout)
            raise

    async def wait_until(
        self,
        predicate: Callable[[], bool],
        *,
        timeout: float = 1.0,
        description: str = "condition",
        advance_ms: int = 1,
    ) -> None:
        """Pump the runtime until a deterministic observable condition holds."""

        if not callable(predicate):
            raise ArgumentError(
                "headless wait predicate must be callable",
                parameter="predicate",
                source="avui.testing.HeadlessHarness.wait_until",
            )
        if type(timeout) not in {int, float} or timeout <= 0:
            raise ArgumentError(
                "headless wait timeout must be positive seconds",
                parameter="timeout",
                source="avui.testing.HeadlessHarness.wait_until",
            )
        if not isinstance(description, str) or not description:
            raise ArgumentError(
                "headless wait description must be non-empty text",
                parameter="description",
                source="avui.testing.HeadlessHarness.wait_until",
            )
        if type(advance_ms) is not int or advance_ms < 0:
            raise ArgumentError(
                "headless wait advance must be non-negative milliseconds",
                parameter="advance_ms",
                source="avui.testing.HeadlessHarness.wait_until",
            )
        try:
            async with asyncio.timeout(float(timeout)):
                while not predicate():
                    task = self._task
                    if task is not None and task.done():
                        self._exit_code = await task
                        raise AssertionError(
                            f"application stopped before {description}"
                        )
                    await asyncio.sleep(0.001)
                    task = self._task
                    if task is not None and task.done():
                        continue
                    if advance_ms:
                        self.clock.advance(advance_ms)
                    self._wake()
        except TimeoutError as error:
            raise AssertionError(
                f"timed out after {float(timeout):g}s waiting for {description}"
            ) from error

    def advance_to(self, target: int) -> int:
        """Advance the virtual clock to ``target`` (monotonic-only)."""

        return advance_to(self.clock, target, wake=self._wake)

    def observe_events(self, capacity: int = 4096) -> EventTap:
        """Open a scoped observation tap at the writer's observation point."""

        return observe_events(self, capacity)

    async def wait_for_text(self, text: str, *, timeout: float = 1.0) -> None:
        if not isinstance(text, str) or not text:
            raise ArgumentError(
                "headless expected text must be non-empty",
                parameter="text",
                source="avui.testing.HeadlessHarness.wait_for_text",
            )
        await self.wait_until(
            lambda: text in self.backend.plain_text(),
            timeout=timeout,
            description=f"text {text!r}",
        )

    async def settle(self, *, timeout: float = 2.0) -> None:
        """Drain every queue lane, await one frame commit, then tick the clock.

        Returns immediately when no live application task remains; a panic in
        that task propagates, never a settle timeout record.
        """
        if type(timeout) not in {int, float} or timeout <= 0:
            raise ArgumentError(
                "headless settle timeout must be positive seconds",
                parameter="timeout",
                source="avui.testing.HeadlessHarness.settle",
            )
        task = self._task
        if task is None:
            return
        if task.done():
            self._exit_code = await task
            return
        start_ms = self.clock.now_ms
        stage: list[str] = ["drain"]
        try:
            async with asyncio.timeout(float(timeout)):
                await self._settle_drain_then_commit(stage)
                if not await self._settle_task_finished():
                    self.clock.advance(_SETTLE_TICK_MS)
                    try:
                        self._wake()
                    except LifecycleError:
                        # A dying application closes its queue before its
                        # task completes; the rejected wake must not
                        # mask the task's own outcome, so give the loop
                        # a few hops to finish the task first.
                        for _ in range(4):
                            if await self._settle_task_finished():
                                return
                            await asyncio.sleep(0)
                        raise
        except TimeoutError as error:
            pending = self._pending_lane_counts()
            stuck = (
                ", ".join(
                    f"{name}={count}" for name, count in pending.items() if count
                )
                or "no pending lane work"
            )
            raise LifecycleError(
                f"headless harness settle timed out at the {stage[0]} stage "
                f"with pending runtime work ({stuck})",
                code="testing.harness_settle_timeout",
                context={
                    "application_id": self.application.id,
                    "elapsed_ms": self.clock.now_ms - start_ms,
                    "pending": pending,
                    "stage": stage[0],
                },
                remediation=(
                    "Inspect the pending lane counts; the lane that never "
                    "drains names the producer that is stuck."
                ),
            ) from error

    def _pending_lane_counts(self) -> dict[str, int]:
        queue = self.application._runtime.queue
        return {name: queue.depth(lane) for lane, name in _SETTLE_LANES}

    def _settle_pipeline(self) -> FramePipeline | None:
        tree = self._root_widget.tree
        return None if tree is None else tree.pipeline

    async def _settle_task_finished(self) -> bool:
        task = self._task
        if task is None:
            return True
        if not task.done():
            return False
        self._exit_code = await task
        return True

    def _settle_quiescent(self) -> bool:
        if any(self._pending_lane_counts().values()):
            return False
        if self.backend.pending_events:
            return False
        deadline = self.application._runtime.scheduler.next_deadline_ms
        return deadline == NO_TIMER or deadline > self.clock.now_ms

    async def _settle_drain_then_commit(self, stage: list[str]) -> None:
        while True:
            stage[0] = "drain"
            while not self._settle_quiescent():
                if await self._settle_task_finished():
                    return
                self._wake()
                await asyncio.sleep(0.001)
            stage[0] = "frame"
            pipeline = self._settle_pipeline()
            if pipeline is not None and pipeline.work_pending:
                if await self._settle_task_finished():
                    return
                await self._settle_await_commit()
            if await self._settle_task_finished():
                return
            pipeline = self._settle_pipeline()
            if self._settle_quiescent() and not (
                pipeline is not None and pipeline.work_pending
            ):
                return

    async def _settle_await_commit(self) -> None:
        backend = self.backend
        last_seen = backend.commits_succeeded
        while backend.commits_succeeded <= last_seen:
            pipeline = self._settle_pipeline()
            if pipeline is None or not pipeline.work_pending:
                return
            deadline = pipeline.next_frame_deadline_ms
            now = self.clock.now_ms
            if deadline > now:
                self.clock.advance(deadline - now)
            self._wake()
            await asyncio.sleep(0.001)

    def inject(self, event: Event) -> None:
        """Inject one normalized backend event and wake the writer loop."""

        if not isinstance(event, Event):
            raise ArgumentError(
                "headless injection requires an Event",
                parameter="event",
                source="avui.testing.HeadlessHarness.inject",
            )
        self.backend.push_event(event)
        self._wake()

    def inject_key(self, chord: str) -> None:
        parsed = parse_key_chord(chord)
        self.inject(
            Event(
                "input.key.pressed",
                payload={"key": parsed.base},
                modifiers=parsed.modifiers,
            )
        )

    def inject_text(self, text: str) -> None:
        if not isinstance(text, str):
            raise ArgumentError(
                "injected text must be text",
                parameter="text",
                source="avui.testing.HeadlessHarness.inject_text",
            )
        self.inject(Event("input.text", payload={"text": text}))

    def advance(self, milliseconds: int) -> int:
        """Advance virtual time and wake scheduler processing."""

        now = self.clock.advance(milliseconds)
        self._wake()
        return now

    def assert_text(self, expected: str) -> None:
        assert_plain_text(self.backend, expected)

    def assert_display(
        self,
        expected: DisplayList | str,
        *,
        ignore_sequence: bool = False,
    ) -> None:
        assert_display_list(
            self.backend.snapshot(),
            expected,
            ignore_sequence=ignore_sequence,
        )

    async def stop(
        self,
        exit_code: int = 0,
        *,
        timeout: float = 2.0,
    ) -> int:
        """Request clean shutdown and await complete owner teardown."""

        if type(timeout) not in {int, float} or timeout <= 0:
            raise ArgumentError(
                "headless stop timeout must be positive seconds",
                parameter="timeout",
                source="avui.testing.HeadlessHarness.stop",
            )
        task = self._task
        if task is None:
            self.application.stop(exit_code, reason="headless harness stopped")
            async with self.application:
                pass
            self._exit_code = exit_code
            return exit_code
        if not task.done():
            self.application.stop(exit_code, reason="headless harness stopped")
        try:
            async with asyncio.timeout(float(timeout)):
                self._exit_code = await task
        except TimeoutError as error:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise AssertionError("headless application did not stop in time") from error
        return self._exit_code

    async def __aenter__(self) -> HeadlessHarness:
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        del exc_type, exc_value, traceback
        await self.stop()


__all__ = ["HeadlessHarness"]
