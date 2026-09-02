"""Application-owned runtime state and ordered lifecycle (AVUI-RUN-025..031)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum
import inspect
from threading import Lock

from avui.errors import LifecycleError as StructuredLifecycleError

from .asyncio_runtime import AsyncRuntimeCoordinator, WriterContext
from .clock import Clock, SystemClock
from .queue import DRAIN_CYCLE_BUDGET, RuntimeQueue
from .scheduler import Scheduler
from .scope import Scope, ScopeCleanupError, ScopeKind
from .thread_bridge import ForeignThreadBridge
from .view import ViewRegistry
from .widget_worker import WidgetWorkerFacility

SHUTDOWN_GRACE_MS = 3000


class AppState(str, Enum):
    CREATED = "CREATED"
    VALIDATING = "VALIDATING"
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    SUSPENDED = "SUSPENDED"
    STOPPING = "STOPPING"
    FAILED = "FAILED"
    TERMINATED = "TERMINATED"


_LEGAL_TRANSITIONS: dict[AppState, frozenset[AppState]] = {
    AppState.CREATED: frozenset(
        {AppState.VALIDATING, AppState.FAILED, AppState.TERMINATED}
    ),
    AppState.VALIDATING: frozenset(
        {AppState.STARTING, AppState.FAILED, AppState.TERMINATED}
    ),
    AppState.STARTING: frozenset(
        {AppState.RUNNING, AppState.STOPPING, AppState.FAILED}
    ),
    AppState.RUNNING: frozenset(
        {AppState.SUSPENDED, AppState.STOPPING, AppState.FAILED}
    ),
    AppState.SUSPENDED: frozenset(
        {AppState.RUNNING, AppState.STOPPING, AppState.FAILED}
    ),
    AppState.STOPPING: frozenset({AppState.FAILED, AppState.TERMINATED}),
    AppState.FAILED: frozenset({AppState.STOPPING, AppState.TERMINATED}),
    AppState.TERMINATED: frozenset(),
}

STARTUP_STEPS = (
    "validate_config",
    "resolve_registrations",
    "construct_graph",
    "install_restoration_hooks",
    "acquire_backend",
    "resolve_theme",
    "mount_tree",
    "init_providers_bindings",
    "establish_initial_focus",
    "commit_first_frame",
    "enter_event_loop",
)

SHUTDOWN_STEPS = (
    "record_shutdown_reason",
    "reject_new_work",
    "dispatch_shutdown_events",
    "cancel_providers_workers",
    "unmount_tree",
    "flush_diagnostics",
    "restore_terminal",
    "mark_terminated",
    "apply_exit_policy",
)


class LifecycleError(StructuredLifecycleError):
    """An invalid lifecycle operation with safe application context."""

    def __init__(
        self,
        current_state: AppState,
        operation: str,
        app_id: str,
    ) -> None:
        super().__init__(
            f"avui lifecycle error: app {app_id!r} in state "
            f"{current_state.value} cannot perform {operation!r}",
            code="runtime.invalid_lifecycle_operation",
            context={
                "application_id": app_id,
                "current_state": current_state.value,
                "operation": operation,
            },
        )
        self.current_state = current_state
        self.operation = operation
        self.app_id = app_id


@dataclass(frozen=True, slots=True)
class LifecycleNotification:
    from_state: AppState
    to_state: AppState
    reason: str
    sequence: int


LifecycleObserver = Callable[[LifecycleNotification], None]
StepHook = Callable[["Application"], None]
AsyncStepHook = Callable[["Application"], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class _StepHookEntry:
    identifier: int
    callback: StepHook


@dataclass(frozen=True, slots=True)
class _AsyncStepHookEntry:
    identifier: int
    callback: AsyncStepHook


class Application:
    """Own the shared sequence domain, queue, scope, scheduler, and FSM."""

    def __init__(self, app_id: str, clock: Clock | None = None) -> None:
        if not isinstance(app_id, str):
            raise TypeError("application id must be a string")
        if not app_id:
            raise ValueError("application id must not be empty")
        self._app_id = app_id
        self._state = AppState.CREATED
        self._clock = clock if clock is not None else SystemClock()
        self._sequence = 0
        self._sequence_lock = Lock()
        self._writer_context = WriterContext(app_id)
        self._queue = RuntimeQueue(self.next_sequence)
        self._queue.set_writer_guard(self._writer_context.assert_current)
        self._root_scope = Scope(ScopeKind.APPLICATION, app_id)
        self._async_runtime = AsyncRuntimeCoordinator(
            self._root_scope,
            self._writer_context,
        )
        self._foreign_threads = ForeignThreadBridge(
            self._queue,
            self._writer_context,
        )
        self._scheduler = Scheduler(self._clock, self._queue, self._root_scope)
        self._widget_workers = WidgetWorkerFacility(
            self._queue,
            self._scheduler,
        )
        self._views = ViewRegistry(
            app_id,
            self._scheduler,
            self._clock,
            self.next_sequence,
            self._root_scope,
        )
        self._observers: list[tuple[int, LifecycleObserver]] = []
        self._next_lifecycle_observer_id = 1
        self._step_hooks: dict[str, list[_StepHookEntry]] = {}
        self._async_step_hooks: dict[str, list[_AsyncStepHookEntry]] = {}
        self._next_step_hook_id = 0
        self._runtime_session_bound = False
        self._runtime_owner_lock = Lock()
        self._selection_manager_bound = False
        self._selection_owner_lock = Lock()
        self._first_frame_committed = False
        self._executed_steps: list[str] = []
        self._shutdown_reason = ""
        self._shutdown_reason_recorded = False
        self._cleanup_errors: list[str] = []

    @property
    def app_id(self) -> str:
        return self._app_id

    @property
    def state(self) -> AppState:
        return self._state

    @property
    def clock(self) -> Clock:
        return self._clock

    @property
    def queue(self) -> RuntimeQueue:
        return self._queue

    @property
    def writer_context(self) -> WriterContext:
        return self._writer_context

    @property
    def async_runtime(self) -> AsyncRuntimeCoordinator:
        return self._async_runtime

    @property
    def foreign_threads(self) -> ForeignThreadBridge:
        return self._foreign_threads

    @property
    def widget_workers(self) -> WidgetWorkerFacility:
        return self._widget_workers

    @property
    def root_scope(self) -> Scope:
        return self._root_scope

    @property
    def scheduler(self) -> Scheduler:
        return self._scheduler

    @property
    def views(self) -> ViewRegistry:
        return self._views

    def next_sequence(self) -> int:
        with self._sequence_lock:
            self._sequence += 1
            return self._sequence

    def can_transition(self, target: AppState) -> bool:
        if not isinstance(target, AppState):
            raise TypeError("lifecycle target must be an AppState")
        return target in _LEGAL_TRANSITIONS[self._state]

    def transition(self, target: AppState, reason: str) -> None:
        if not isinstance(target, AppState):
            raise TypeError("lifecycle target must be an AppState")
        if not isinstance(reason, str):
            raise TypeError("lifecycle reason must be a string")
        if (
            self._state is AppState.STARTING
            and target is AppState.RUNNING
            and not self._first_frame_committed
        ):
            raise LifecycleError(
                self._state,
                "enter RUNNING before first frame commit",
                self._app_id,
            )
        if not self.can_transition(target):
            raise LifecycleError(
                self._state,
                f"transition to {target.value}",
                self._app_id,
            )
        source = self._state
        self._state = target
        if target is AppState.SUSPENDED:
            self._queue.set_runtime_suspended(True)
        elif source is AppState.SUSPENDED:
            self._queue.set_runtime_suspended(False)
        notification = LifecycleNotification(
            source,
            target,
            reason,
            self.next_sequence(),
        )
        for _identifier, observer in tuple(self._observers):
            observer(notification)

    def add_lifecycle_observer(self, observer: LifecycleObserver) -> int:
        if not callable(observer):
            raise TypeError("lifecycle observer must be callable")
        identifier = self._next_lifecycle_observer_id
        self._next_lifecycle_observer_id += 1
        self._observers.append((identifier, observer))
        return identifier

    def remove_lifecycle_observer(self, identifier: int) -> bool:
        if type(identifier) is not int:
            raise TypeError("lifecycle observer id must be an integer")
        for index, (candidate, _observer) in enumerate(self._observers):
            if candidate == identifier:
                del self._observers[index]
                return True
        return False

    @staticmethod
    def startup_step_names() -> tuple[str, ...]:
        return STARTUP_STEPS

    @staticmethod
    def shutdown_step_names() -> tuple[str, ...]:
        return SHUTDOWN_STEPS

    def set_step_hook(self, step_name: str, hook: StepHook) -> int:
        if not isinstance(step_name, str) or not step_name:
            raise ValueError("step name must be a non-empty string")
        if not callable(hook):
            raise TypeError("step hook must be callable")
        self._next_step_hook_id += 1
        entry = _StepHookEntry(self._next_step_hook_id, hook)
        self._step_hooks.setdefault(step_name, []).append(entry)
        return entry.identifier

    def set_async_step_hook(self, step_name: str, hook: AsyncStepHook) -> int:
        if not isinstance(step_name, str) or not step_name:
            raise ValueError("step name must be a non-empty string")
        if not callable(hook):
            raise TypeError("async step hook must be callable")
        self._next_step_hook_id += 1
        entry = _AsyncStepHookEntry(self._next_step_hook_id, hook)
        self._async_step_hooks.setdefault(step_name, []).append(entry)
        return entry.identifier

    def remove_step_hook(self, identifier: int) -> bool:
        if type(identifier) is not int or identifier <= 0:
            return False
        for step_name, entries in tuple(self._step_hooks.items()):
            for index, entry in enumerate(entries):
                if entry.identifier != identifier:
                    continue
                del entries[index]
                if not entries:
                    del self._step_hooks[step_name]
                return True
        for step_name, async_entries in tuple(self._async_step_hooks.items()):
            for index, async_entry in enumerate(async_entries):
                if async_entry.identifier != identifier:
                    continue
                del async_entries[index]
                if not async_entries:
                    del self._async_step_hooks[step_name]
                return True
        return False

    @property
    def executed_steps(self) -> tuple[str, ...]:
        return tuple(self._executed_steps)

    @property
    def shutdown_reason(self) -> str:
        return self._shutdown_reason

    @property
    def cleanup_errors(self) -> tuple[str, ...]:
        return tuple(self._cleanup_errors)

    def _claim_runtime_session(self) -> bool:
        with self._runtime_owner_lock:
            if self._runtime_session_bound:
                return False
            self._runtime_session_bound = True
            return True

    def _release_runtime_session(self) -> None:
        with self._runtime_owner_lock:
            self._runtime_session_bound = False

    def _claim_selection_manager(self) -> bool:
        with self._selection_owner_lock:
            if self._selection_manager_bound:
                return False
            self._selection_manager_bound = True
            return True

    def _release_selection_manager(self) -> None:
        with self._selection_owner_lock:
            self._selection_manager_bound = False

    def confirm_first_frame_committed(self) -> None:
        if self._state is not AppState.STARTING:
            raise LifecycleError(
                self._state,
                "confirm first frame commit",
                self._app_id,
            )
        self._first_frame_committed = True

    def _run_step(self, name: str, action: StepHook | None = None) -> None:
        self._executed_steps.append(name)
        if action is not None:
            action(self)
        for entry in tuple(self._step_hooks.get(name, ())):
            entry.callback(self)

    def _execute_startup_steps(self) -> None:
        self.transition(AppState.VALIDATING, "startup")
        for name in STARTUP_STEPS[:3]:
            self._run_step(name)

        self.transition(AppState.STARTING, "validation complete")
        for name in STARTUP_STEPS[3:10]:
            self._run_step(name)

        self.transition(AppState.RUNNING, "first frame committed")
        self._run_step(STARTUP_STEPS[10])

    async def _run_step_async(
        self,
        name: str,
        action: StepHook | None = None,
    ) -> None:
        self._executed_steps.append(name)
        if action is not None:
            action(self)
        for entry in tuple(self._step_hooks.get(name, ())):
            entry.callback(self)
        for async_entry in tuple(self._async_step_hooks.get(name, ())):
            result = async_entry.callback(self)
            if not inspect.isawaitable(result):
                raise TypeError("async step hook must return an awaitable")
            await result

    async def _execute_startup_steps_async(self) -> None:
        self.transition(AppState.VALIDATING, "startup")
        for name in STARTUP_STEPS[:3]:
            await self._run_step_async(name)

        self.transition(AppState.STARTING, "validation complete")
        for name in STARTUP_STEPS[3:10]:
            await self._run_step_async(name)

        self.transition(AppState.RUNNING, "first frame committed")
        await self._run_step_async(STARTUP_STEPS[10])

    def run_startup(self) -> None:
        if self._state is not AppState.CREATED:
            raise LifecycleError(self._state, "startup", self._app_id)
        if self._async_step_hooks:
            raise StructuredLifecycleError(
                "synchronous startup cannot run registered async step hooks",
                code="runtime.async_startup_required",
                retry_safe=True,
                context={"application_id": self._app_id},
                remediation="Run the RuntimeSession through run_async().",
            )
        try:
            self._execute_startup_steps()
        except BaseException:
            if self.can_transition(AppState.FAILED):
                self.transition(AppState.FAILED, "startup failure")
            raise

    async def run_startup_async(self) -> None:
        if self._state is not AppState.CREATED:
            raise LifecycleError(self._state, "startup", self._app_id)
        try:
            await self._execute_startup_steps_async()
        except BaseException:
            if self.can_transition(AppState.FAILED):
                self.transition(AppState.FAILED, "startup failure")
            raise

    @property
    def requires_async_shutdown(self) -> bool:
        return any(name in self._async_step_hooks for name in SHUTDOWN_STEPS)

    def _default_shutdown_action(self, name: str) -> None:
        if name == "reject_new_work":
            self._queue.set_shutdown_admission(True)
            self._foreign_threads.close()
        elif name == "cancel_providers_workers":
            self._root_scope.cancel()
            self._widget_workers.close()
            self._queue.discard_non_lifecycle()
        elif name == "mark_terminated":
            self.transition(AppState.TERMINATED, self._shutdown_reason)

    def _teardown_views_and_root(self, context: str) -> None:
        try:
            self._views.terminate_all(self._shutdown_reason)
        except BaseException as error:
            self._cleanup_errors.append(f"{context} View termination failed: {error}")
        try:
            self._views.end_frame()
        except ScopeCleanupError as error:
            self._cleanup_errors.extend(
                f"{context} View removal failed: {nested}"
                for nested in error.errors
            )
        except BaseException as error:
            self._cleanup_errors.append(f"{context} View removal failed: {error}")
        try:
            self._root_scope.teardown(SHUTDOWN_GRACE_MS)
        except ScopeCleanupError as error:
            self._cleanup_errors.extend(
                f"{context} scope cleanup failed: {nested}"
                for nested in error.errors
            )
        except BaseException as error:
            self._cleanup_errors.append(f"{context} scope cleanup failed: {error}")

    def run_shutdown(self, reason: str) -> None:
        if not isinstance(reason, str):
            raise TypeError("shutdown reason must be a string")
        if self._state in {AppState.STOPPING, AppState.TERMINATED}:
            return
        if not self._shutdown_reason_recorded:
            self._shutdown_reason = reason
            self._shutdown_reason_recorded = True

        if self._state in {AppState.CREATED, AppState.VALIDATING}:
            try:
                self._run_step("record_shutdown_reason")
            except BaseException as error:
                self._cleanup_errors.append(
                    f"shutdown step 'record_shutdown_reason' failed: {error}"
                )
            self._queue.set_shutdown_admission(True)
            self._root_scope.cancel()
            self._widget_workers.close()
            self._queue.discard_non_lifecycle()
            self._teardown_views_and_root("early shutdown")
            try:
                self.transition(AppState.TERMINATED, self._shutdown_reason)
            except BaseException as error:
                if self._state is not AppState.TERMINATED:
                    raise
                self._cleanup_errors.append(f"termination observer failed: {error}")
            return

        try:
            self.transition(AppState.STOPPING, self._shutdown_reason)
        except BaseException as error:
            # State changes before observers run. A hostile observer must not
            # prevent cancellation, terminal restoration, or final marking.
            if self._state is not AppState.STOPPING:
                raise
            self._cleanup_errors.append(f"shutdown transition observer failed: {error}")
        for name in SHUTDOWN_STEPS:
            try:

                def action(_app: Application, selected: str = name) -> None:
                    self._default_shutdown_action(selected)

                self._run_step(name, action)
            except ScopeCleanupError as error:
                self._cleanup_errors.extend(
                    f"shutdown step {name!r} failed: {nested}"
                    for nested in error.errors
                )
            except BaseException as error:
                self._cleanup_errors.append(f"shutdown step {name!r} failed: {error}")
            if name == "unmount_tree":
                self._teardown_views_and_root("shutdown")

    async def run_shutdown_async(self, reason: str) -> None:
        if not isinstance(reason, str):
            raise TypeError("shutdown reason must be a string")
        if self._state in {AppState.STOPPING, AppState.TERMINATED}:
            return
        if not self._shutdown_reason_recorded:
            self._shutdown_reason = reason
            self._shutdown_reason_recorded = True

        if self._state in {AppState.CREATED, AppState.VALIDATING}:
            try:
                await self._run_step_async("record_shutdown_reason")
            except BaseException as error:
                self._cleanup_errors.append(
                    f"shutdown step 'record_shutdown_reason' failed: {error}"
                )
            self._queue.set_shutdown_admission(True)
            self._foreign_threads.close()
            self._root_scope.cancel()
            self._widget_workers.close()
            self._queue.discard_non_lifecycle()
            self._teardown_views_and_root("early shutdown")
            try:
                self.transition(AppState.TERMINATED, self._shutdown_reason)
            except BaseException as error:
                if self._state is not AppState.TERMINATED:
                    raise
                self._cleanup_errors.append(f"termination observer failed: {error}")
            return

        try:
            self.transition(AppState.STOPPING, self._shutdown_reason)
        except BaseException as error:
            if self._state is not AppState.STOPPING:
                raise
            self._cleanup_errors.append(f"shutdown transition observer failed: {error}")
        for name in SHUTDOWN_STEPS:
            try:

                def action(_app: Application, selected: str = name) -> None:
                    self._default_shutdown_action(selected)

                await self._run_step_async(name, action)
            except ScopeCleanupError as error:
                self._cleanup_errors.extend(
                    f"shutdown step {name!r} failed: {nested}"
                    for nested in error.errors
                )
            except BaseException as error:
                self._cleanup_errors.append(f"shutdown step {name!r} failed: {error}")
            if name == "unmount_tree":
                self._teardown_views_and_root("shutdown")

    def drain_once(self) -> int:
        self._writer_context.assert_current("drain application runtime queue")
        if self._state is not AppState.SUSPENDED:
            self._scheduler.run_due()
        return self._queue.drain(DRAIN_CYCLE_BUDGET)

    def drain(self, max_messages: int) -> int:
        if type(max_messages) is not int or max_messages < 0:
            raise ValueError("maximum message count must be non-negative")
        self._writer_context.assert_current("drain application runtime queue")
        total = 0
        while total < max_messages:
            if self._state is not AppState.SUSPENDED:
                self._scheduler.run_due()
            drained = self._queue.drain(min(DRAIN_CYCLE_BUDGET, max_messages - total))
            total += drained
            if drained == 0:
                break
        return total
