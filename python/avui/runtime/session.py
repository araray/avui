"""Async-native, backend-neutral single-writer runtime session."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from enum import Enum
import inspect
import threading
from types import TracebackType
from typing import TypeVar, cast
import weakref

from avui.backend.base import Backend, InputModes
from avui.backend.capabilities import CapabilityProfile, MouseMode
from avui.core import Point, Rect
from avui.errors import AvuiError, LifecycleError as StructuredLifecycleError
from avui.messages import translate
from avui.render.pipeline import FrameMetrics, FramePipeline
from avui.render.style import Style

from .application import SHUTDOWN_GRACE_MS, AppState, Application, LifecycleError
from .asyncio_runtime import WriterContextError
from .event import Event
from .print_above import PrintAboveLane, wrong_context_failure
from .queue import Lane, Message, PostResult, lane_batch_cap, lane_capacity
from .stdio import _TerminalStdioCapture


class RuntimeSessionError(StructuredLifecycleError):
    pass


class SuspendFramePolicy(str, Enum):
    COMMIT_PENDING = "commit-pending"
    CLEAR = "clear"


@dataclass(frozen=True, slots=True)
class RuntimeSuspensionHooks:
    pause: Callable[[], None] | None = None
    reacquired: Callable[[CapabilityProfile], None] | None = None
    resume: Callable[[], None] | None = None

    def __post_init__(self) -> None:
        for name in ("pause", "reacquired", "resume"):
            selected = getattr(self, name)
            if selected is not None and not callable(selected):
                raise TypeError(f"suspension {name} hook must be callable or None")


@dataclass(frozen=True, slots=True)
class RuntimeSessionConfig:
    max_backend_events_per_cycle: int = lane_batch_cap(Lane.INPUT)
    max_idle_wait_ms: int = 10
    input_modes: InputModes = InputModes(
        bracketed_paste=True,
        focus_events=True,
        mouse=MouseMode.SGR_1006,
        keyboard_enhancement=True,
    )
    suspend_frame_policy: SuspendFramePolicy = SuspendFramePolicy.COMMIT_PENDING
    capture_stdio: bool = True
    strict_stdio: bool = False
    stdio_diagnostic_sink: Callable[[str], None] | None = None
    print_above_sink: Callable[[str], None] | None = None
    print_above_failure_sink: Callable[[AvuiError], None] | None = None

    def __post_init__(self) -> None:
        if type(
            self.max_backend_events_per_cycle
        ) is not int or not 1 <= self.max_backend_events_per_cycle <= lane_capacity(
            Lane.INPUT
        ):
            raise ValueError(
                "max_backend_events_per_cycle must be within the input lane capacity"
            )
        if type(self.max_idle_wait_ms) is not int or self.max_idle_wait_ms < 0:
            raise ValueError("max_idle_wait_ms must be non-negative")
        if not isinstance(self.input_modes, InputModes):
            raise TypeError("input_modes must be an InputModes value")
        if not isinstance(self.suspend_frame_policy, SuspendFramePolicy):
            raise TypeError("suspend_frame_policy must be a SuspendFramePolicy")
        if type(self.capture_stdio) is not bool or type(self.strict_stdio) is not bool:
            raise TypeError("stdio capture settings must be booleans")
        if self.stdio_diagnostic_sink is not None and not callable(
            self.stdio_diagnostic_sink
        ):
            raise TypeError("stdio diagnostic sink must be callable or None")
        if self.print_above_sink is not None and not callable(self.print_above_sink):
            raise TypeError("print-above write sink must be callable or None")
        if self.print_above_failure_sink is not None and not callable(
            self.print_above_failure_sink
        ):
            raise TypeError("print-above failure sink must be callable or None")


@dataclass(frozen=True, slots=True)
class RuntimeCycle:
    backend_events: int = 0
    queue_messages: int = 0
    frame_attempted: bool = False
    frame_committed: bool = False
    shutdown_requested: bool = False

    @property
    def did_work(self) -> bool:
        return bool(
            self.backend_events
            or self.queue_messages
            or self.frame_attempted
            or self.shutdown_requested
        )


EventHandler = Callable[[Event], None]
_T = TypeVar("_T")


@dataclass(slots=True)
class _Suspension:
    activity: Callable[[], object]
    result: asyncio.Future[object]
    cancelled: bool = False


class RuntimeSession:
    """Join lifecycle, input, scheduling, rendering, and restoration."""

    def __init__(
        self,
        application: Application,
        backend: Backend,
        pipeline: FramePipeline,
        config: RuntimeSessionConfig | None = None,
    ) -> None:
        if not isinstance(application, Application):
            raise TypeError("application must be an Application")
        if not isinstance(backend, Backend):
            raise TypeError("backend must implement Backend")
        if not isinstance(pipeline, FramePipeline):
            raise TypeError("pipeline must be a FramePipeline")
        self._app = application
        self._backend = backend
        self._pipeline = pipeline
        self._config = config or RuntimeSessionConfig()
        self._event_handler: EventHandler | None = None
        self._frame_metrics_sink: Callable[[FrameMetrics], None] | None = None
        self._suspension_hooks = RuntimeSuspensionHooks()
        self._deferred_events: deque[Event] = deque()
        self._capabilities: CapabilityProfile | None = None
        self._effective_input_modes = InputModes()
        self._writer_thread: int | None = None
        self._writer_guard = self._app.writer_context.assert_current
        self._backend_previous_writer_guard = self._backend.writer_guard
        self._backend_touched = False
        self._backend_started = False
        self._suspension_in_progress = False
        self._terminal_released_for_suspension = False
        self._step_hooks: list[int] = []
        self._application_claimed = False
        self._pipeline_sequence_source: Callable[[], int] | None = None
        self._pipeline_previous_sequence_source: Callable[[], int] | None = None
        self._view_full_damage_sink: Callable[[], None] | None = None
        self._view_previous_full_damage_sink: Callable[[], None] | None = None
        self._closed = False
        self._async_wake: asyncio.Event | None = None
        self._scheduled_suspension: _Suspension | None = None
        self._pending_async_shutdown_reason: str | None = None
        self._stdio_capture: _TerminalStdioCapture | None = None
        self._stdio_diagnostic_sink = self._config.stdio_diagnostic_sink
        self._pending_stdio_failure: StructuredLifecycleError | None = None
        self._print_above = PrintAboveLane(
            write_sink=self._config.print_above_sink,
            failure_sink=self._config.print_above_failure_sink,
        )

        if not self._app._claim_runtime_session():
            raise RuntimeSessionError(translate("runtime.session.live_exists"))
        self._application_claimed = True

        try:
            self._backend.set_writer_guard(self._writer_guard)
            self._pipeline_previous_sequence_source = (
                self._pipeline.sequence_source
            )
            self._pipeline_sequence_source = self._app.next_sequence
            self._pipeline.set_sequence_source(self._pipeline_sequence_source)
            self._view_previous_full_damage_sink = (
                self._app.views.full_damage_sink
            )
            self._view_full_damage_sink = self._pipeline.invalidate_all
            self._app.views.set_full_damage_sink(self._view_full_damage_sink)
            self._step_hooks.append(
                self._app.set_step_hook("acquire_backend", self._acquire_backend)
            )
            self._step_hooks.append(
                self._app.set_step_hook("commit_first_frame", self._commit_first_frame)
            )
            self._step_hooks.append(
                self._app.set_step_hook("restore_terminal", self._restore_terminal)
            )
        except BaseException as error:
            self._closed = True
            try:
                self._release_hooks_and_owner()
            except BaseException as cleanup_error:
                raise BaseExceptionGroup(
                    "runtime session construction and cleanup failed",
                    [error, cleanup_error],
                ) from error
            raise

    @property
    def application(self) -> Application:
        return self._app

    @property
    def capabilities(self) -> CapabilityProfile | None:
        return self._capabilities

    @property
    def effective_input_modes(self) -> InputModes:
        return self._effective_input_modes

    @property
    def config(self) -> RuntimeSessionConfig:
        return self._config

    @property
    def backend_started(self) -> bool:
        return self._backend_started

    @property
    def suspension_in_progress(self) -> bool:
        return self._suspension_in_progress

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def stdio_capture_active(self) -> bool:
        capture = self._stdio_capture
        return capture is not None and capture.active

    @property
    def stdio_diagnostics(self) -> tuple[str, ...]:
        capture = self._stdio_capture
        return () if capture is None else capture.diagnostics

    @property
    def stdio_writes(self) -> int:
        capture = self._stdio_capture
        return 0 if capture is None else capture.writes

    @property
    def stdio_diagnostics_dropped(self) -> int:
        capture = self._stdio_capture
        return 0 if capture is None else capture.dropped

    def set_event_handler(self, handler: EventHandler | None) -> None:
        if handler is not None and not callable(handler):
            raise TypeError("event handler must be callable or None")
        self._event_handler = handler

    def set_frame_metrics_sink(
        self, sink: Callable[[FrameMetrics], None] | None
    ) -> None:
        """Attach the observability frame-stat consumer (AVUI-OBS-008).

        The sink runs on the UI writer after each attempted frame and must
        never mutate runtime or widget state.
        """

        if sink is not None and not callable(sink):
            raise TypeError("frame metrics sink must be callable or None")
        self._frame_metrics_sink = sink

    def _notify_frame_metrics(self, frame: FrameMetrics) -> None:
        sink = self._frame_metrics_sink
        if sink is not None:
            sink(frame)

    def set_suspension_hooks(self, hooks: RuntimeSuspensionHooks) -> None:
        if not isinstance(hooks, RuntimeSuspensionHooks):
            raise TypeError("suspension hooks must be RuntimeSuspensionHooks")
        self._suspension_hooks = hooks

    def set_stdio_diagnostic_sink(self, sink: Callable[[str], None] | None) -> None:
        if sink is not None and not callable(sink):
            raise TypeError("stdio diagnostic sink must be callable or None")
        if self._stdio_capture is not None:
            raise RuntimeSessionError(
                translate("runtime.stdio.sink_locked"),
                code="runtime.stdio_configuration_locked",
                context={"field": "stdio_diagnostic_sink"},
                remediation="Configure the diagnostic sink before starting the runtime.",
            )
        self._stdio_diagnostic_sink = sink

    def _schedule_stdio_failure(self, failure: StructuredLifecycleError) -> None:
        if self._pending_stdio_failure is None:
            self._pending_stdio_failure = StructuredLifecycleError(
                str(failure),
                code=failure.code,
                category=failure.category,
                retry_safe=failure.retry_safe,
                context=failure.context,
                remediation=failure.remediation,
            )
        selected = weakref.ref(self)

        def fail_on_writer() -> None:
            session = selected()
            if session is not None:
                session._raise_pending_stdio_failure()

        self._app.queue.post(
            Message(
                Lane.LIFECYCLE,
                fail_on_writer,
                coalesce_key="runtime-strict-stdio",
                emergency=True,
            )
        )

    def _raise_pending_stdio_failure(self) -> None:
        failure, self._pending_stdio_failure = self._pending_stdio_failure, None
        if failure is not None:
            raise failure

    def _activate_stdio_capture(self) -> None:
        if not (self._config.capture_stdio or self._config.strict_stdio):
            return
        capabilities = self._capabilities
        if capabilities is None or capabilities.backend.name == "headless":
            return
        capture = self._stdio_capture
        if capture is None:
            capture = _TerminalStdioCapture(
                strict=self._config.strict_stdio,
                diagnostic_sink=self._stdio_diagnostic_sink,
                violation_sink=self._schedule_stdio_failure,
            )
            self._stdio_capture = capture
        capture.activate()

    def _release_stdio_capture(self) -> None:
        capture = self._stdio_capture
        if capture is not None:
            capture.release()

    def _acquire_backend(self, _application: Application) -> None:
        self._backend_touched = True
        self._capabilities = self._backend.initialize()
        self._backend_started = True
        self._activate_stdio_capture()
        self._effective_input_modes = self._backend.set_input_modes(
            self._config.input_modes
        )

    def request_full_repaint(self) -> None:
        """Invalidate the viewport and wake the active application loop."""
        self._assert_writer("request_full_repaint")
        self._pipeline.invalidate_all()
        if self._async_wake is not None:
            self._async_wake.set()

    @property
    def print_above_lane(self) -> PrintAboveLane:
        return self._print_above

    def print_above(self, text: str) -> bool:
        """Emit one bounded line above the live region (AVUI-CMD-007).

        Valid only inside a managed suspension: the UI writer's lines reach
        the released terminal immediately; other threads' lines stay queued
        until the resume drain. Outside a suspension this is a no-op that
        performs zero terminal writes and delivers exactly one structured
        failure.
        """

        if not isinstance(text, str):
            raise TypeError("print_above text must be a string")
        if not self._suspension_in_progress:
            self._print_above.report_failure(wrong_context_failure())
            return False
        if not self._print_above.emit(text):
            return False
        if (
            self._writer_thread is not None
            and threading.get_ident() == self._writer_thread
        ):
            self._print_above.drain()
        return True

    def _commit_first_frame(self, application: Application) -> None:
        self._pipeline.invalidate_all()
        first = self._pipeline.render_frame()
        if first is None or not first.commit_succeeded:
            raise RuntimeSessionError("first frame did not commit")
        self._notify_frame_metrics(first)
        application.views.end_frame()
        application.confirm_first_frame_committed()

    def _restore_terminal(self, _application: Application) -> None:
        try:
            if self._backend_touched:
                self._backend.shutdown()
                self._backend_started = False
        finally:
            self._release_stdio_capture()

    def _release_hooks_and_owner(self) -> None:
        errors: list[BaseException] = []
        identifiers = tuple(self._step_hooks)
        self._step_hooks.clear()
        for identifier in identifiers:
            try:
                self._app.remove_step_hook(identifier)
            except BaseException as error:
                errors.append(error)
        if self._application_claimed:
            self._application_claimed = False
            try:
                self._app._release_runtime_session()
            except BaseException as error:
                errors.append(error)
        damage_sink, self._view_full_damage_sink = (
            self._view_full_damage_sink,
            None,
        )
        previous_damage_sink, self._view_previous_full_damage_sink = (
            self._view_previous_full_damage_sink,
            None,
        )
        if damage_sink is not None:
            try:
                self._app.views.replace_full_damage_sink_if(
                    damage_sink,
                    previous_damage_sink,
                )
            except BaseException as error:
                errors.append(error)
        sequence_source, self._pipeline_sequence_source = (
            self._pipeline_sequence_source,
            None,
        )
        previous_sequence_source, self._pipeline_previous_sequence_source = (
            self._pipeline_previous_sequence_source,
            None,
        )
        if sequence_source is not None and previous_sequence_source is not None:
            try:
                self._pipeline.replace_sequence_source_if(
                    sequence_source,
                    previous_sequence_source,
                )
            except BaseException as error:
                errors.append(error)
        try:
            self._backend.replace_writer_guard_if(
                self._writer_guard,
                self._backend_previous_writer_guard,
            )
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("runtime session cleanup failed", errors)

    def _assert_writer(self, operation: str) -> None:
        if self._writer_thread is None:
            raise RuntimeSessionError(
                translate("runtime.session.writer_context", operation=operation)
            )
        try:
            self._app.writer_context.assert_current(operation)
        except WriterContextError as error:
            raise RuntimeSessionError(
                str(error),
                code=error.code,
                context=error.context,
                remediation=error.remediation,
            ) from error

    def start(self) -> None:
        if self._closed:
            raise RuntimeSessionError(translate("runtime.session.closed_start"))
        if self._writer_thread is not None:
            raise RuntimeSessionError(translate("runtime.session.start_once"))
        self._app.writer_context.bind_current_thread()
        self._writer_thread = self._app.writer_context.thread_id
        try:
            self._app.run_startup()
        except BaseException:
            self._fail_and_shutdown("startup failure")
            raise

    async def start_async(self) -> None:
        if self._closed:
            raise RuntimeSessionError(translate("runtime.session.closed_start"))
        if self._writer_thread is not None:
            raise RuntimeSessionError(translate("runtime.session.start_once"))
        self._app.writer_context.bind_current_thread()
        self._writer_thread = self._app.writer_context.thread_id
        try:
            await self._app.run_startup_async()
        except BaseException:
            await self._fail_and_shutdown_async("startup failure")
            raise

    def _prepare_suspend_frame(self) -> None:
        if self._config.suspend_frame_policy is SuspendFramePolicy.CLEAR:
            self._backend.begin_transaction()
            self._backend.clear_region(
                Rect(Point(), self._backend.size),
                Style(),
            )
            self._backend.hide_cursor()
            if not self._backend.commit():
                raise RuntimeSessionError("suspend clear did not commit")
            return
        frame = self._pipeline.render_frame_now()
        if frame is not None and not frame.commit_succeeded:
            raise RuntimeSessionError("pending suspend frame did not commit")
        if frame is not None:
            self._notify_frame_metrics(frame)

    def _resume_from_suspension(self) -> None:
        # Queued print-above lines reach the released terminal before the
        # backend re-enters the alternate screen (AVUI-CMD-007).
        self._print_above.drain()
        self._backend_touched = True
        self._capabilities = self._backend.initialize()
        self._backend_started = True
        self._activate_stdio_capture()
        self._effective_input_modes = self._backend.set_input_modes(
            self._config.input_modes
        )
        self._terminal_released_for_suspension = False

        reacquired = self._suspension_hooks.reacquired
        if reacquired is not None:
            reacquired(self._capabilities)
        resume = self._suspension_hooks.resume
        if resume is not None:
            resume()

        self._pipeline.request_full_repair()
        repaired = self._pipeline.render_frame_now()
        if repaired is None or not repaired.commit_succeeded:
            raise RuntimeSessionError("resume full repair did not commit")
        self._notify_frame_metrics(repaired)
        self._app.views.end_frame()
        self._app.transition(AppState.RUNNING, "managed suspension resumed")

    def _start_managed_suspension(self) -> None:
        self._assert_writer("suspend_for")
        if self._suspension_in_progress:
            raise RuntimeSessionError("managed suspension is already active")
        if self._app.state is not AppState.RUNNING:
            raise LifecycleError(
                self._app.state,
                "managed suspension",
                self._app.app_id,
            )
        self._suspension_in_progress = True
        self._prepare_suspend_frame()
        self._terminal_released_for_suspension = True
        try:
            self._backend.shutdown()
            self._backend_started = False
        finally:
            self._release_stdio_capture()
        self._app.transition(AppState.SUSPENDED, "managed suspension")
        pause = self._suspension_hooks.pause
        if pause is not None:
            pause()

    def _finish_managed_suspension(self) -> None:
        try:
            if self._app.state is AppState.TERMINATED:
                self._terminal_released_for_suspension = False
                self._backend_started = False
                return
            if (
                self._terminal_released_for_suspension
                or self._app.state is AppState.SUSPENDED
            ):
                self._resume_from_suspension()
        except BaseException:
            self._fail_and_shutdown("managed suspension resume failure")
            raise
        finally:
            self._suspension_in_progress = False

    def suspend_for(self, external_activity: Callable[[], _T]) -> _T:
        if not callable(external_activity):
            raise TypeError("managed suspension activity must be callable")
        try:
            self._start_managed_suspension()
        except BaseException:
            if (
                self._terminal_released_for_suspension
                or self._app.state is AppState.SUSPENDED
            ):
                self._finish_managed_suspension()
            else:
                self._suspension_in_progress = False
            raise
        try:
            result = external_activity()
            if inspect.isawaitable(result):
                close = getattr(result, "close", None)
                if callable(close):
                    close()
                raise RuntimeSessionError(
                    "suspend_for activity returned an awaitable; use suspend_for_async"
                )
            return result
        finally:
            self._finish_managed_suspension()

    async def suspend_for_async(
        self,
        external_activity: Callable[[], Awaitable[_T] | _T],
    ) -> _T:
        if not callable(external_activity):
            raise TypeError("managed suspension activity must be callable")
        if (wake := self._async_wake) is not None:
            # Let the run loop finish its pending backend read before release.
            self._assert_writer("suspend_for")
            if self._scheduled_suspension is not None or self._suspension_in_progress:
                raise RuntimeSessionError("managed suspension is already active")
            if self._app.state is not AppState.RUNNING:
                raise LifecycleError(
                    self._app.state, "managed suspension", self._app.app_id
                )
            request = _Suspension(
                external_activity, asyncio.get_running_loop().create_future()
            )
            self._scheduled_suspension = request
            wake.set()
            try:
                return cast(_T, await asyncio.shield(request.result))
            except asyncio.CancelledError:
                request.cancelled = True
                if self._scheduled_suspension is request:
                    self._scheduled_suspension = None
                    request.result.cancel()
                wake.set()
                await asyncio.gather(
                    asyncio.shield(request.result), return_exceptions=True
                )
                raise
        try:
            self._start_managed_suspension()
        except BaseException:
            if (
                self._terminal_released_for_suspension
                or self._app.state is AppState.SUSPENDED
            ):
                self._finish_managed_suspension()
            else:
                self._suspension_in_progress = False
            raise
        try:
            selected = external_activity()
            if inspect.isawaitable(selected):
                return await cast(Awaitable[_T], selected)
            return selected
        finally:
            self._finish_managed_suspension()

    async def _drive_suspension(
        self, request: _Suspension, wake: asyncio.Event
    ) -> None:
        async def run_activity() -> object:
            value = request.activity()
            return await value if inspect.isawaitable(value) else value

        activity = None
        try:
            self._start_managed_suspension()
            activity = asyncio.create_task(
                run_activity(), name="avui-terminal-activity"
            )
            activity.add_done_callback(lambda _: wake.set())
            while True:
                wake.clear()
                # A suspended queue drains only lifecycle work.
                self._app.drain_once()
                # Foreign-thread print-above emissions flush live while the
                # writer idles in this loop (AVUI-CMD-007).
                self._print_above.drain()
                if (
                    self._pending_async_shutdown_reason
                    or activity.done()
                    or request.cancelled
                ):
                    break
                await wake.wait()
        finally:
            try:
                if activity is not None and not activity.done():
                    activity.cancel()
                    await asyncio.gather(activity, return_exceptions=True)
                if reason := self._pending_async_shutdown_reason:
                    self._pending_async_shutdown_reason = None
                    await self._app.run_shutdown_async(reason)
            finally:
                self._finish_managed_suspension()

        assert activity is not None
        if activity.cancelled():
            request.result.cancel()
        elif error := activity.exception():
            request.result.set_exception(error)
        else:
            request.result.set_result(activity.result())

    def request_shutdown(self, reason: str) -> PostResult:
        if not isinstance(reason, str):
            raise TypeError("shutdown reason must be a string")

        def shutdown() -> None:
            if self._app.requires_async_shutdown or (
                self._async_wake is not None and self._suspension_in_progress
            ):
                if self._pending_async_shutdown_reason is None:
                    self._pending_async_shutdown_reason = reason
                return
            self._app.run_shutdown(reason)

        return self._app.queue.post(
            Message(
                Lane.LIFECYCLE,
                shutdown,
                coalesce_key="application-shutdown",
                emergency=True,
            )
        )

    def _post_event(self, event: Event) -> Event | None:
        stamped = replace(
            event,
            seq=self._app.next_sequence(),
            ts_ms=self._app.clock.now_ms,
        )
        handler = self._event_handler

        def dispatch(selected: Event = stamped) -> None:
            if handler is not None:
                handler(selected)

        resize = stamped.type == "view.resized"
        result = self._app.queue.post(
            Message(
                Lane.INPUT,
                dispatch,
                coalesce_key=(
                    f"resize:{stamped.target or 'application'}" if resize else ""
                ),
                replace_on_coalesce=resize,
            )
        )
        return stamped if result is PostResult.REJECTED else None

    def _pump_backend_events(self) -> int:
        accepted = 0
        while (
            accepted < self._config.max_backend_events_per_cycle
            and self._app.queue.depth(Lane.INPUT) < lane_capacity(Lane.INPUT)
        ):
            event: Event | None
            if self._deferred_events:
                event = self._deferred_events.popleft()
            else:
                event = self._backend.poll_event()
            if event is None:
                break
            rejected = self._post_event(event)
            if rejected is not None:
                self._deferred_events.appendleft(rejected)
                break
            accepted += 1
        return accepted

    def _run_cycle_impl(self) -> RuntimeCycle:
        backend_events = self._pump_backend_events()
        shutdown_requested = self._backend.take_shutdown_request()
        if shutdown_requested:
            self.request_shutdown("end of input")

        queue_messages = self._app.drain_once()
        if (
            self._app.state is not AppState.RUNNING
            or self._pending_async_shutdown_reason is not None
        ):
            return RuntimeCycle(
                backend_events=backend_events,
                queue_messages=queue_messages,
                shutdown_requested=shutdown_requested,
            )

        frame_attempted = False
        frame_committed = False
        if self._pipeline.work_pending:
            frame = self._pipeline.render_frame()
            if frame is not None:
                frame_attempted = True
                frame_committed = frame.commit_succeeded
                self._notify_frame_metrics(frame)
                if frame_committed:
                    self._app.views.end_frame()
        return RuntimeCycle(
            backend_events,
            queue_messages,
            frame_attempted,
            frame_committed,
            shutdown_requested,
        )

    def run_cycle(self) -> RuntimeCycle:
        self._assert_writer("run_cycle")
        if self._app.state is not AppState.RUNNING:
            raise LifecycleError(self._app.state, "run cycle", self._app.app_id)
        try:
            return self._run_cycle_impl()
        except BaseException:
            self._fail_and_shutdown("runtime failure")
            raise

    def _next_wait_ms(self) -> int:
        wait_ms = self._config.max_idle_wait_ms
        now_ms = self._app.clock.now_ms
        for deadline in (
            self._app.scheduler.next_deadline_ms,
            self._pipeline.next_frame_deadline_ms,
        ):
            if deadline >= 0:
                wait_ms = min(wait_ms, max(deadline - now_ms, 0))
        return wait_ms

    async def _wait_for_work(self) -> None:
        wake = self._async_wake
        if wake is None:
            raise RuntimeSessionError("async runtime wake channel is not installed")
        wake.clear()
        if self._app.queue.total_depth or self._scheduled_suspension is not None:
            return
        backend_waiter = await self._app.async_runtime.create_task(
            self._app.root_scope,
            self._backend.wait_for_event_async(self._next_wait_ms()),
            name="avui-backend-wait",
        )
        queue_waiter = await self._app.async_runtime.create_task(
            self._app.root_scope,
            wake.wait(),
            name="avui-queue-wait",
        )
        _done, pending = await asyncio.wait(
            {backend_waiter, queue_waiter},
            return_when=asyncio.FIRST_COMPLETED,
        )
        try:
            # A TaskGroup failure cancels its sibling. Inspect the backend
            # waiter first so that the originating I/O failure is never
            # masked by the queue waiter's derived CancelledError.
            for task in (backend_waiter, queue_waiter):
                if task.done():
                    task.result()
        finally:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

    async def run_async(self) -> None:
        loop = asyncio.get_running_loop()
        self._app.writer_context.bind(loop)
        await self._app.async_runtime.start(loop)
        self._async_wake = asyncio.Event()
        wake = self._async_wake

        def notify() -> None:
            loop.call_soon_threadsafe(wake.set)

        self._app.queue.set_waker(notify)
        try:
            await self.start_async()
            while self._app.state is AppState.RUNNING:
                self._assert_writer("run_cycle")
                try:
                    cycle = self._run_cycle_impl()
                except BaseException:
                    await self._fail_and_shutdown_async("runtime failure")
                    raise
                shutdown_reason = self._pending_async_shutdown_reason
                if shutdown_reason is not None:
                    self._pending_async_shutdown_reason = None
                    await self._app.run_shutdown_async(shutdown_reason)
                    continue
                if self._app.state is not AppState.RUNNING:
                    break
                if (suspension := self._scheduled_suspension) is not None:
                    self._scheduled_suspension = None
                    try:
                        await self._drive_suspension(suspension, wake)
                    except asyncio.CancelledError:
                        suspension.result.cancel()
                        raise
                    except Exception as error:
                        suspension.result.set_exception(error)
                        await self._fail_and_shutdown_async(
                            "managed suspension failure"
                        )
                        raise
                    continue
                if not cycle.did_work:
                    try:
                        await self._wait_for_work()
                    except Exception:
                        await self._fail_and_shutdown_async("backend wait failure")
                        raise
        except asyncio.CancelledError:
            await self._fail_and_shutdown_async("runtime task cancelled")
            raise
        finally:
            if (suspension := self._scheduled_suspension) is not None:
                self._scheduled_suspension = None
                suspension.result.cancel()
            self._app.queue.set_waker(None)
            self._async_wake = None
            await self._app.async_runtime.shutdown(SHUTDOWN_GRACE_MS)

    def run(self) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(self.run_async())
            return
        raise RuntimeSessionError(
            "run() cannot be used while an event loop is running; await run_async()"
        )

    def _fail_and_shutdown(self, reason: str) -> None:
        try:
            if self._app.state not in {
                AppState.FAILED,
                AppState.STOPPING,
                AppState.TERMINATED,
            } and self._app.can_transition(AppState.FAILED):
                self._app.transition(AppState.FAILED, reason)
        except BaseException:
            pass
        try:
            if self._app.state is not AppState.TERMINATED:
                self._app.run_shutdown(reason)
        except BaseException:
            try:
                if self._backend_touched:
                    try:
                        self._backend.shutdown()
                        self._backend_started = False
                    finally:
                        self._release_stdio_capture()
            except BaseException:
                pass

    async def _fail_and_shutdown_async(self, reason: str) -> None:
        try:
            if self._app.state not in {
                AppState.FAILED,
                AppState.STOPPING,
                AppState.TERMINATED,
            } and self._app.can_transition(AppState.FAILED):
                self._app.transition(AppState.FAILED, reason)
        except BaseException:
            pass
        try:
            if self._app.state is not AppState.TERMINATED:
                await self._app.run_shutdown_async(reason)
        except BaseException:
            try:
                if self._backend_touched:
                    try:
                        self._backend.shutdown()
                        self._backend_started = False
                    finally:
                        self._release_stdio_capture()
            except BaseException:
                pass
            try:
                if (
                    self._app.state is not AppState.TERMINATED
                    and self._app.can_transition(AppState.TERMINATED)
                ):
                    self._app.transition(AppState.TERMINATED, reason)
            except BaseException:
                pass

    def close(self, reason: str = "runtime session closed") -> None:
        if self._closed:
            return
        if self._writer_thread is not None:
            self._assert_writer("close")
        self._closed = True
        errors: list[BaseException] = []
        if self._writer_thread is not None:
            if self._app.state is not AppState.TERMINATED:
                try:
                    self._fail_and_shutdown(reason)
                except BaseException as error:
                    errors.append(error)
        if self._async_wake is not None:
            try:
                self._async_wake.set()
            except BaseException as error:
                errors.append(error)
        try:
            self._release_stdio_capture()
        except BaseException as error:
            errors.append(error)
        try:
            self._release_hooks_and_owner()
        except BaseException as error:
            errors.append(error)
        try:
            if self._app.writer_context.bound:
                self._app.writer_context.unbind()
        except BaseException as error:
            errors.append(error)
        self._event_handler = None
        self._frame_metrics_sink = None
        self._suspension_hooks = RuntimeSuspensionHooks()
        self._pending_stdio_failure = None
        self._deferred_events.clear()
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("runtime session close failed", errors)

    def __enter__(self) -> RuntimeSession:
        if self._closed:
            raise RuntimeSessionError("cannot enter a closed runtime session")
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        del exc_type, exc_value, traceback
        self.close()

    async def __aenter__(self) -> RuntimeSession:
        return self.__enter__()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.__exit__(exc_type, exc_value, traceback)

    def __del__(self) -> None:
        try:
            if not getattr(self, "_closed", True):
                if (
                    getattr(self, "_writer_thread", None) is not None
                    and getattr(self, "_app", None) is not None
                    and self._app.state is not AppState.TERMINATED
                ):
                    self._fail_and_shutdown("runtime session destroyed")
                self._release_stdio_capture()
                self._release_hooks_and_owner()
                self._closed = True
        except BaseException:
            pass
