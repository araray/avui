"""Executable asyncio-native runtime seam and restoration guarantees."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace
import sys
import threading

import pytest

from avui import LifecycleError as PublicLifecycleError
from avui.backend import BackendInfo, CapabilityProfile, HeadlessBackend, HeadlessConfig
from avui.core import Rect, Size
from avui.render import FramePipeline, Paintable, Painter
from avui.runtime import (
    AppState,
    Application,
    Event,
    EventPhase,
    Lane,
    LifecycleNotification,
    Message,
    PostResult,
    RuntimeSession,
    RuntimeSessionConfig,
    RuntimeSessionError,
    RuntimeSuspensionHooks,
    SuspendFramePolicy,
    VirtualClock,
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


class WaitFailBackend(HeadlessBackend):
    async def wait_for_event_async(self, timeout_ms: int) -> bool:
        del timeout_ms
        raise RuntimeError("wait failed")


class ResumeFailBackend(HeadlessBackend):
    def __init__(self, config: HeadlessConfig) -> None:
        super().__init__(config)
        self.initialize_calls = 0

    def initialize(self) -> CapabilityProfile:
        self.initialize_calls += 1
        if self.initialize_calls == 2:
            raise RuntimeError("resume failed")
        return super().initialize()


class TerminalHeadlessBackend(HeadlessBackend):
    """In-memory backend that advertises real terminal ownership."""

    def initialize(self) -> CapabilityProfile:
        return replace(
            super().initialize(),
            backend=BackendInfo("test-terminal", "1"),
        )


class Fixture:
    def __init__(self, backend: HeadlessBackend | None = None) -> None:
        self.clock = VirtualClock()
        self.application = Application("runtime", self.clock)
        self.backend = backend or HeadlessBackend(
            HeadlessConfig(Size(20, 5), backend_version="test")
        )
        self.pipeline = FramePipeline(self.backend, self.clock)
        self.root = TextRoot()
        self.pipeline.mount("root", self.root)

    def session(self, config: RuntimeSessionConfig | None = None) -> RuntimeSession:
        return RuntimeSession(
            self.application,
            self.backend,
            self.pipeline,
            config,
        )


def input_text(text: str) -> Event:
    return Event(
        "input.text",
        source="backend:headless",
        payload={"text": text},
    )


def resized(width: int) -> Event:
    return Event(
        "view.resized",
        source="backend:headless",
        payload={
            "old": {"width": width - 1, "height": 5},
            "new": {"width": width, "height": 5},
        },
        phase=EventPhase.DIRECT,
    )


def test_construction_is_inert_and_startup_commits_before_running() -> None:
    fixture = Fixture()
    committed_at_running = False

    def observe(note: LifecycleNotification) -> None:
        nonlocal committed_at_running
        if note.to_state is AppState.RUNNING:
            committed_at_running = fixture.backend.commits_succeeded == 1

    fixture.application.add_lifecycle_observer(observe)
    session = fixture.session()
    assert not fixture.backend.initialized
    session.start()
    assert fixture.application.state is AppState.RUNNING
    assert fixture.backend.initialized
    assert committed_at_running
    assert session.capabilities is not None
    assert session.capabilities.size == Size(20, 5)
    assert fixture.backend.plain_text() == "ready\n\n\n\n"
    assert session.request_shutdown("host request") is PostResult.ACCEPTED
    stopped = session.run_cycle()
    assert stopped.queue_messages == 1
    assert fixture.application.state is AppState.TERMINATED
    assert fixture.backend.shutdown_called
    session.close()


# Covers AVUI-PLG-027: stray writes are attributed and routed to diagnostics.
def test_terminal_active_stdio_is_sanitized_and_routed_to_diagnostics(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fixture = Fixture(
        TerminalHeadlessBackend(HeadlessConfig(Size(20, 5), backend_version="test"))
    )
    diagnostics: list[str] = []
    session = fixture.session(
        RuntimeSessionConfig(stdio_diagnostic_sink=diagnostics.append)
    )
    original_stdout = sys.stdout
    original_stderr = sys.stderr
    session.start()
    captured_stdout = sys.stdout

    print("hello stdout")
    sys.stderr.write("bad\x1b]52;c;hidden\x07\n")
    sys.stdout.buffer.write(b"binary output\n")

    assert session.stdio_capture_active
    assert session.stdio_diagnostics == (
        "stdio.stdout: hello stdout",
        "stdio.stderr: bad",
        "stdio.stdout: binary output",
    )
    assert diagnostics == list(session.stdio_diagnostics)
    assert session.stdio_writes >= 3
    assert session.stdio_diagnostics_dropped == 0
    assert capsys.readouterr().out == ""

    session.request_shutdown("done")
    session.run_cycle()
    session.close()
    assert sys.stdout is original_stdout
    assert sys.stderr is original_stderr
    assert not session.stdio_capture_active

    captured_stdout.write("after restore\n")
    assert capsys.readouterr().out == "after restore\n"


def test_managed_suspension_releases_and_then_reinstalls_stdio_capture(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fixture = Fixture(
        TerminalHeadlessBackend(HeadlessConfig(Size(20, 5), backend_version="test"))
    )
    session = fixture.session()
    session.start()

    session.suspend_for(lambda: print("external activity"))
    assert capsys.readouterr().out == "external activity\n"
    assert session.stdio_capture_active
    print("captured after resume")
    assert session.stdio_diagnostics == (
        "stdio.stdout: captured after resume",
    )

    session.request_shutdown("done")
    session.run_cycle()
    session.close()


# Covers AVUI-PLG-028: strict stdio escalates stray writes to errors.
def test_strict_stdio_turns_terminal_active_write_into_structured_failure() -> None:
    fixture = Fixture(
        TerminalHeadlessBackend(HeadlessConfig(Size(20, 5), backend_version="test"))
    )
    session = fixture.session(RuntimeSessionConfig(strict_stdio=True))
    original_stdout = sys.stdout
    session.start()

    with pytest.raises(PublicLifecycleError) as caught:
        print("forbidden")

    assert caught.value.code == "runtime.strict_stdio_write"
    assert caught.value.context == {"stream": "stdout"}
    assert "diagnostic sink" in caught.value.remediation
    assert session.stdio_diagnostics == ("stdio.stdout: forbidden",)
    session.close("strict stdio failure")
    assert sys.stdout is original_stdout


def test_headless_runtime_does_not_capture_standard_streams() -> None:
    fixture = Fixture()
    session = fixture.session(RuntimeSessionConfig(strict_stdio=True))
    original_stdout = sys.stdout
    session.start()
    assert sys.stdout is original_stdout
    assert not session.stdio_capture_active
    session.request_shutdown("done")
    session.run_cycle()
    session.close()


def test_successful_frame_applies_deferred_view_removal() -> None:
    fixture = Fixture()
    fixture.application.views.add("main")
    assert fixture.application.views.activate("main", "startup")
    session = fixture.session()
    session.start()

    fixture.application.views.terminate("main", "closed")
    assert fixture.application.views.contains("main")
    fixture.clock.advance(34)  # pass the default 30 fps frame gate
    cycle = session.run_cycle()
    assert cycle.frame_committed
    assert not fixture.application.views.contains("main")

    assert session.request_shutdown("done") is PostResult.ACCEPTED
    session.run_cycle()
    session.close()


def test_application_rejects_two_live_runtime_owners() -> None:
    fixture = Fixture()
    first = fixture.session()
    with pytest.raises(RuntimeSessionError):
        fixture.session()
    first.close()
    second = fixture.session()
    second.close()


def test_unstarted_close_removes_hooks_without_touching_backend() -> None:
    fixture = Fixture()
    fixture.session().close()
    fixture.application.set_step_hook(
        "commit_first_frame",
        lambda owner: owner.confirm_first_frame_committed(),
    )
    fixture.application.run_startup()
    assert not fixture.backend.initialized
    fixture.application.run_shutdown("lifecycle only")


def test_close_attempts_every_registration_cleanup_after_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = Fixture()
    previous_sequence_source = fixture.pipeline.sequence_source
    session = fixture.session()
    removed: list[int] = []
    releases = 0
    damage_clears = 0
    sequence_restores = 0
    remove_step_hook = fixture.application.remove_step_hook
    release_runtime_session = fixture.application._release_runtime_session
    replace_full_damage_sink = (
        fixture.application.views.replace_full_damage_sink_if
    )
    replace_sequence_source = fixture.pipeline.replace_sequence_source_if

    def hostile_remove(identifier: int) -> bool:
        removed.append(identifier)
        result = remove_step_hook(identifier)
        if len(removed) == 1:
            raise RuntimeError("hook cleanup failed")
        return result

    def hostile_release() -> None:
        nonlocal releases
        releases += 1
        release_runtime_session()
        raise ValueError("application claim cleanup failed")

    def hostile_damage_clear(expected: object, replacement: object) -> bool:
        nonlocal damage_clears
        result = replace_full_damage_sink(  # type: ignore[arg-type]
            expected,
            replacement,
        )
        if replacement is None:
            damage_clears += 1
            raise LookupError("damage sink cleanup failed")
        return result

    def hostile_sequence_restore(
        expected: Callable[[], int],
        replacement: Callable[[], int],
    ) -> bool:
        nonlocal sequence_restores
        sequence_restores += 1
        replace_sequence_source(expected, replacement)
        raise OSError("sequence source cleanup failed")

    monkeypatch.setattr(fixture.application, "remove_step_hook", hostile_remove)
    monkeypatch.setattr(
        fixture.application,
        "_release_runtime_session",
        hostile_release,
    )
    monkeypatch.setattr(
        fixture.application.views,
        "replace_full_damage_sink_if",
        hostile_damage_clear,
    )
    monkeypatch.setattr(
        fixture.pipeline,
        "replace_sequence_source_if",
        hostile_sequence_restore,
    )

    with pytest.raises(BaseExceptionGroup) as caught:
        session.close()

    assert [str(error) for error in caught.value.exceptions] == [
        "hook cleanup failed",
        "application claim cleanup failed",
        "damage sink cleanup failed",
        "sequence source cleanup failed",
    ]
    assert len(removed) == 3
    assert releases == 1
    assert damage_clears == 1
    assert sequence_restores == 1
    assert not fixture.application._step_hooks
    assert not fixture.application._runtime_session_bound
    assert fixture.application.views._full_damage_sink is None
    assert fixture.pipeline.sequence_source is previous_sequence_source
    assert session.closed

    session.close()
    assert len(removed) == 3
    assert releases == 1
    assert damage_clears == 1
    assert sequence_restores == 1


def test_close_restores_pipeline_and_view_callbacks_and_preserves_replacement() -> None:
    fixture = Fixture()
    previous_sequence = fixture.pipeline.sequence_source
    damage_calls: list[str] = []

    def previous_damage() -> None:
        damage_calls.append("previous")

    fixture.application.views.set_full_damage_sink(previous_damage)
    first = fixture.session()
    assert fixture.pipeline.sequence_source is first._pipeline_sequence_source
    assert fixture.application.views.full_damage_sink is first._view_full_damage_sink
    first.close()
    assert fixture.pipeline.sequence_source is previous_sequence
    assert fixture.application.views.full_damage_sink is previous_damage

    def replacement() -> int:
        return 99

    def replacement_damage() -> None:
        damage_calls.append("replacement")

    session = fixture.session()
    fixture.pipeline.set_sequence_source(replacement)
    fixture.application.views.set_full_damage_sink(replacement_damage)
    session.close()
    assert fixture.pipeline.sequence_source is replacement
    assert fixture.application.views.full_damage_sink is replacement_damage

    restored = fixture.session()
    assert fixture.pipeline.sequence_source is restored._pipeline_sequence_source
    assert (
        fixture.application.views.full_damage_sink
        is restored._view_full_damage_sink
    )
    restored.close()
    assert fixture.pipeline.sequence_source is replacement
    assert fixture.application.views.full_damage_sink is replacement_damage
    assert damage_calls == []


def test_construction_preserves_setup_error_before_exhaustive_cleanup_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = Fixture()
    registered = 0
    removed: list[int] = []
    previous_sequence_source = fixture.pipeline.sequence_source
    sequence_restores = 0
    set_step_hook = fixture.application.set_step_hook
    remove_step_hook = fixture.application.remove_step_hook
    replace_sequence_source = fixture.pipeline.replace_sequence_source_if

    def hostile_register(step_name: str, hook: object) -> int:
        nonlocal registered
        registered += 1
        if registered == 3:
            raise RuntimeError("hook registration failed")
        return set_step_hook(step_name, hook)  # type: ignore[arg-type]

    def hostile_remove(identifier: int) -> bool:
        removed.append(identifier)
        result = remove_step_hook(identifier)
        if len(removed) == 1:
            raise ValueError("construction hook cleanup failed")
        return result

    def hostile_sequence_restore(
        expected: Callable[[], int],
        replacement: Callable[[], int],
    ) -> bool:
        nonlocal sequence_restores
        sequence_restores += 1
        replace_sequence_source(expected, replacement)
        raise LookupError("construction sequence cleanup failed")

    monkeypatch.setattr(fixture.application, "set_step_hook", hostile_register)
    monkeypatch.setattr(fixture.application, "remove_step_hook", hostile_remove)
    monkeypatch.setattr(
        fixture.pipeline,
        "replace_sequence_source_if",
        hostile_sequence_restore,
    )

    with pytest.raises(BaseExceptionGroup) as caught:
        fixture.session()

    assert str(caught.value.exceptions[0]) == "hook registration failed"
    cleanup = caught.value.exceptions[1]
    assert isinstance(cleanup, BaseExceptionGroup)
    assert [str(error) for error in cleanup.exceptions] == [
        "construction hook cleanup failed",
        "construction sequence cleanup failed",
    ]
    assert registered == 3
    assert len(removed) == 2
    assert not fixture.application._step_hooks
    assert not fixture.application._runtime_session_bound
    assert fixture.application.views._full_damage_sink is None
    assert fixture.pipeline.sequence_source is previous_sequence_source
    assert sequence_restores == 1


def test_sync_run_routes_input_through_queue_and_honors_handler_stop() -> None:
    fixture = Fixture()
    session = fixture.session()
    delivered: list[Event] = []

    def handle(event: Event) -> None:
        delivered.append(event)
        fixture.root.text = event.payload["text"]
        fixture.pipeline.invalidate_all()
        session.request_shutdown("input handler quit")

    session.set_event_handler(handle)
    fixture.backend.push_event(input_text("done"))
    session.run()
    assert len(delivered) == 1
    assert delivered[0].seq > 0
    assert delivered[0].ts_ms == 0
    assert fixture.application.shutdown_reason == "input handler quit"
    assert fixture.application.state is AppState.TERMINATED
    assert fixture.backend.shutdown_called
    session.close()


def test_resize_coalescing_delivers_latest_payload() -> None:
    fixture = Fixture()
    session = fixture.session()
    widths: list[int] = []
    session.set_event_handler(
        lambda event: widths.append(event.payload["new"]["width"])
    )
    fixture.backend.push_event(resized(21))
    fixture.backend.push_event(resized(22))
    session.start()
    cycle = session.run_cycle()
    assert cycle.backend_events == 2
    assert widths == [22]
    assert fixture.application.queue.counters(Lane.INPUT).coalesced == 1
    session.request_shutdown("done")
    session.run_cycle()
    session.close()


def test_backend_end_of_input_is_preemptive_lane_zero_shutdown() -> None:
    fixture = Fixture()
    session = fixture.session()
    session.start()
    fixture.backend.request_shutdown()
    cycle = session.run_cycle()
    assert cycle.shutdown_requested
    assert cycle.queue_messages == 1
    assert fixture.application.shutdown_reason == "end of input"
    assert fixture.application.state is AppState.TERMINATED
    assert fixture.backend.shutdown_called
    session.close()


def test_failed_first_commit_restores_before_error_escapes() -> None:
    fixture = Fixture()
    fixture.backend.fail_next_commits(1)
    session = fixture.session()
    with pytest.raises(RuntimeSessionError):
        session.start()
    assert fixture.application.state is AppState.TERMINATED
    assert fixture.backend.shutdown_called
    assert fixture.backend.commits_succeeded == 0
    session.close()


def test_handler_and_fatal_frame_failures_restore_terminal() -> None:
    fixture = Fixture()
    session = fixture.session()

    def fail(_event: Event) -> None:
        raise RuntimeError("handler failed")

    session.set_event_handler(fail)
    fixture.backend.push_event(input_text("boom"))
    session.start()
    with pytest.raises(RuntimeError, match="handler failed"):
        session.run_cycle()
    assert fixture.application.state is AppState.TERMINATED
    assert fixture.backend.shutdown_called
    session.close()

    frame_fixture = Fixture()
    frame_session = frame_fixture.session()
    frame_session.start()
    frame_fixture.clock.advance(50)
    frame_fixture.pipeline.invalidate_all()
    frame_fixture.backend.fail_next_commit_fatal()
    with pytest.raises(RuntimeError):
        frame_session.run_cycle()
    assert frame_fixture.application.state is AppState.TERMINATED
    assert frame_fixture.backend.shutdown_called
    frame_session.close()


def test_only_starting_thread_may_drive_backend_and_frames() -> None:
    fixture = Fixture()
    session = fixture.session()
    session.start()
    errors: list[BaseException] = []

    def wrong_thread() -> None:
        try:
            session.run_cycle()
        except BaseException as error:
            errors.append(error)

    worker = threading.Thread(target=wrong_thread)
    worker.start()
    worker.join()
    assert len(errors) == 1
    assert isinstance(errors[0], RuntimeSessionError)
    assert fixture.application.state is AppState.RUNNING
    session.request_shutdown("done")
    session.run_cycle()
    session.close()


def test_backend_pump_bound_preserves_backpressure_across_cycles() -> None:
    fixture = Fixture()
    session = fixture.session(RuntimeSessionConfig(max_backend_events_per_cycle=3))
    delivered = 0

    def handle(_event: Event) -> None:
        nonlocal delivered
        delivered += 1

    session.set_event_handler(handle)
    for index in range(8):
        fixture.backend.push_event(input_text(str(index)))
    session.start()
    assert session.run_cycle().backend_events == 3
    assert delivered == 3
    assert session.run_cycle().backend_events == 3
    assert delivered == 6
    assert session.run_cycle().backend_events == 2
    assert delivered == 8
    session.request_shutdown("done")
    session.run_cycle()
    session.close()


def test_managed_suspension_releases_reacquires_and_repairs_in_order() -> None:
    fixture = Fixture()
    session = fixture.session()
    order: list[str] = []
    provider_deliveries: list[str] = []
    session.set_suspension_hooks(
        RuntimeSuspensionHooks(
            pause=lambda: order.append("pause"),
            reacquired=lambda profile: order.append(
                f"reacquired:{profile.size.width}x{profile.size.height}"
            ),
            resume=lambda: order.append("resume"),
        )
    )
    session.start()

    def activity() -> int:
        order.append("activity")
        assert fixture.application.state is AppState.SUSPENDED
        assert fixture.application.queue.runtime_suspended
        assert not fixture.backend.initialized
        assert (
            fixture.application.queue.post(
                Message(
                    Lane.PROVIDER,
                    lambda: provider_deliveries.append("delivered"),
                )
            )
            is PostResult.ACCEPTED
        )
        assert fixture.application.drain_once() == 0
        assert provider_deliveries == []
        fixture.backend.resize(Size(24, 6))
        fixture.root.text = "resumed"
        return 42

    assert session.suspend_for(activity) == 42
    assert order == ["pause", "activity", "reacquired:24x6", "resume"]
    assert fixture.application.state is AppState.RUNNING
    assert not fixture.application.queue.runtime_suspended
    assert session.backend_started and not session.suspension_in_progress
    assert session.capabilities is not None
    assert session.capabilities.size == Size(24, 6)
    assert fixture.pipeline.viewport == Size(24, 6)
    assert fixture.backend.plain_text().startswith("resumed")
    assert fixture.backend.commits_succeeded == 2
    assert session.run_cycle().queue_messages == 1
    assert provider_deliveries == ["delivered"]
    session.request_shutdown("done")
    session.run_cycle()
    session.close()


def test_suspension_hook_may_replace_itself_during_delivery() -> None:
    fixture = Fixture()
    session = fixture.session()
    calls = 0

    def pause() -> None:
        nonlocal calls
        calls += 1
        session.set_suspension_hooks(RuntimeSuspensionHooks())

    session.set_suspension_hooks(RuntimeSuspensionHooks(pause=pause))
    session.start()
    session.suspend_for(lambda: None)
    assert calls == 1
    session.request_shutdown("done")
    session.run_cycle()
    session.close()


def test_managed_suspension_clear_policy_repairs_after_activity_failure() -> None:
    fixture = Fixture()
    session = fixture.session(
        RuntimeSessionConfig(suspend_frame_policy=SuspendFramePolicy.CLEAR)
    )
    session.start()

    def activity() -> None:
        assert fixture.backend.plain_text() == "\n\n\n\n"
        with pytest.raises(RuntimeSessionError, match="already active"):
            session.suspend_for(lambda: None)
        raise RuntimeError("editor failed")

    with pytest.raises(RuntimeError, match="editor failed"):
        session.suspend_for(activity)
    assert fixture.application.state is AppState.RUNNING
    assert fixture.backend.plain_text().startswith("ready")
    assert fixture.backend.commits_succeeded == 3
    session.request_shutdown("done")
    session.run_cycle()
    session.close()


def test_async_managed_suspension_awaits_activity_and_repairs() -> None:
    fixture = Fixture()
    session = fixture.session()
    session.start()

    async def scenario() -> str:
        async def activity() -> str:
            assert fixture.application.state is AppState.SUSPENDED
            await asyncio.sleep(0)
            fixture.root.text = "async"
            return "finished"

        return await session.suspend_for_async(activity)

    assert asyncio.run(scenario()) == "finished"
    assert fixture.application.state is AppState.RUNNING
    assert fixture.backend.plain_text().startswith("async")
    session.request_shutdown("done")
    session.run_cycle()
    session.close()


def test_resume_failure_restores_and_terminates_before_escaping() -> None:
    backend = ResumeFailBackend(HeadlessConfig(Size(20, 5)))
    fixture = Fixture(backend)
    session = fixture.session()
    session.start()

    with pytest.raises(RuntimeError, match="resume failed"):
        session.suspend_for(lambda: None)
    assert fixture.application.state is AppState.TERMINATED
    assert backend.shutdown_called
    assert not session.backend_started
    assert not session.suspension_in_progress
    session.close()


def test_lifecycle_shutdown_during_suspension_does_not_reacquire() -> None:
    fixture = Fixture()
    session = fixture.session()
    session.start()

    def activity() -> None:
        assert session.request_shutdown("stop while suspended") is PostResult.ACCEPTED
        assert fixture.application.drain_once() == 1
        assert fixture.application.state is AppState.TERMINATED

    session.suspend_for(activity)
    assert fixture.application.state is AppState.TERMINATED
    assert fixture.backend.shutdown_called and not fixture.backend.initialized
    assert not session.backend_started
    assert not session.suspension_in_progress
    assert fixture.backend.commits_succeeded == 1
    session.close()


def test_async_run_is_woken_by_thread_safe_host_shutdown() -> None:
    fixture = Fixture()
    session = fixture.session()

    async def scenario() -> None:
        running = asyncio.create_task(session.run_async())
        while fixture.application.state is AppState.CREATED:
            await asyncio.sleep(0)
        worker = threading.Thread(
            target=lambda: session.request_shutdown("worker stop")
        )
        worker.start()
        worker.join()
        await asyncio.wait_for(running, timeout=1)

    asyncio.run(scenario())
    assert fixture.application.state is AppState.TERMINATED
    assert fixture.application.shutdown_reason == "worker stop"
    assert fixture.backend.shutdown_called
    session.close()


def test_async_cancellation_and_backend_wait_failure_both_restore() -> None:
    fixture = Fixture()
    session = fixture.session()

    async def cancel_scenario() -> None:
        running = asyncio.create_task(session.run_async())
        while fixture.application.state is AppState.CREATED:
            await asyncio.sleep(0)
        await asyncio.sleep(0)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running

    asyncio.run(cancel_scenario())
    assert fixture.application.state is AppState.TERMINATED
    assert fixture.application.shutdown_reason == "runtime task cancelled"
    assert fixture.backend.shutdown_called
    session.close()

    wait_fixture = Fixture(WaitFailBackend(HeadlessConfig(Size(20, 5))))
    wait_session = wait_fixture.session()
    with pytest.raises(RuntimeError, match="wait failed"):
        asyncio.run(wait_session.run_async())
    assert wait_fixture.application.state is AppState.TERMINATED
    assert wait_fixture.application.shutdown_reason == "backend wait failure"
    assert wait_fixture.backend.shutdown_called
    wait_session.close()


def test_sync_wrapper_refuses_an_already_running_event_loop() -> None:
    fixture = Fixture()
    session = fixture.session()

    async def scenario() -> None:
        with pytest.raises(RuntimeSessionError, match="await run_async"):
            session.run()

    asyncio.run(scenario())
    assert fixture.application.state is AppState.CREATED
    assert not fixture.backend.initialized
    session.close()
