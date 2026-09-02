"""Asyncio ownership and single-writer realization (AVUI-PY-011)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from contextvars import ContextVar
from dataclasses import dataclass, replace
from threading import Lock, get_ident
from typing import Any, TypeVar

from avui.errors import LifecycleError

from .scope import Scope

_T = TypeVar("_T")
_CURRENT_SCOPE: ContextVar[Scope | None] = ContextVar(
    "avui_current_runtime_scope",
    default=None,
)


async def _run_in_scope(
    scope: Scope,
    coroutine: Coroutine[Any, Any, _T],
) -> _T:
    token = _CURRENT_SCOPE.set(scope)
    try:
        return await coroutine
    finally:
        _CURRENT_SCOPE.reset(token)


class WriterContextError(LifecycleError):
    """A backend or mounted-state write escaped the application writer."""

    def __init__(
        self,
        application_id: str,
        operation: str,
        expected_thread: int,
        actual_thread: int,
        *,
        expected_loop: int | None,
        actual_loop: int | None,
    ) -> None:
        super().__init__(
            f"{operation} called outside the UI-writer context "
            f"(expected thread {expected_thread}, got {actual_thread})",
            code="runtime.writer_context_violation",
            context={
                "application_id": application_id,
                "operation": operation,
                "expected_thread": expected_thread,
                "actual_thread": actual_thread,
                "expected_loop": expected_loop,
                "actual_loop": actual_loop,
            },
            remediation=(
                "Post the mutation to the application runtime queue instead of "
                "mutating mounted state or backend output from a worker."
            ),
        )


class WriterContext:
    """Application-owned loop/thread identity shared by every write boundary."""

    def __init__(self, application_id: str) -> None:
        if not isinstance(application_id, str) or not application_id:
            raise ValueError("writer context application id must be non-empty")
        self._application_id = application_id
        self._thread_id: int | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = Lock()

    @property
    def bound(self) -> bool:
        with self._lock:
            return self._thread_id is not None

    @property
    def thread_id(self) -> int | None:
        with self._lock:
            return self._thread_id

    @property
    def loop(self) -> asyncio.AbstractEventLoop | None:
        with self._lock:
            return self._loop

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        if not isinstance(loop, asyncio.AbstractEventLoop):
            raise TypeError("writer context loop must be an event loop")
        thread_id = get_ident()
        with self._lock:
            if self._thread_id is not None and (
                self._thread_id != thread_id or self._loop not in {None, loop}
            ):
                raise LifecycleError(
                    "application writer context is already bound",
                    code="runtime.writer_context_already_bound",
                    context={
                        "application_id": self._application_id,
                        "expected_thread": self._thread_id,
                        "actual_thread": thread_id,
                    },
                )
            self._thread_id = thread_id
            self._loop = loop

    def bind_current_thread(self) -> None:
        thread_id = get_ident()
        with self._lock:
            if self._thread_id is not None and self._thread_id != thread_id:
                raise LifecycleError(
                    "application writer context is already bound",
                    code="runtime.writer_context_already_bound",
                    context={
                        "application_id": self._application_id,
                        "expected_thread": self._thread_id,
                        "actual_thread": thread_id,
                    },
                )
            self._thread_id = thread_id

    def assert_current(self, operation: str) -> None:
        if not isinstance(operation, str) or not operation:
            raise ValueError("writer operation must be non-empty text")
        with self._lock:
            expected_thread = self._thread_id
            expected_loop = self._loop
        if expected_thread is None:
            return
        actual_thread = get_ident()
        try:
            actual_loop = asyncio.get_running_loop()
        except RuntimeError:
            actual_loop = None
        if actual_thread == expected_thread and (
            expected_loop is None
            or actual_loop is None
            or actual_loop is expected_loop
        ):
            return
        raise WriterContextError(
            self._application_id,
            operation,
            expected_thread,
            actual_thread,
            expected_loop=id(expected_loop) if expected_loop is not None else None,
            actual_loop=id(actual_loop) if actual_loop is not None else None,
        )

    def unbind(self) -> None:
        self.assert_current("unbind application writer context")
        with self._lock:
            self._thread_id = None
            self._loop = None


@dataclass(frozen=True, slots=True)
class ScopedTaskCounters:
    active: int = 0
    completed: int = 0
    cancelled: int = 0
    failed: int = 0
    forced: int = 0
    active_timers: int = 0


@dataclass(frozen=True, slots=True)
class ScopedTaskFailure:
    scope_kind: str
    scope_name: str
    task_name: str
    exception_type: str
    message: str


class _ScopeTaskGroup:
    def __init__(
        self,
        scope: Scope,
        loop: asyncio.AbstractEventLoop,
        failure_sink: Callable[[ScopedTaskFailure], None],
    ) -> None:
        self.scope = scope
        self.loop = loop
        self.failure_sink = failure_sink
        self.ready = asyncio.Event()
        self.closing = asyncio.Event()
        self.closed = asyncio.Event()
        self.task_group: asyncio.TaskGroup | None = None
        self.manager_task: asyncio.Task[None] | None = None
        self.tasks: set[asyncio.Task[Any]] = set()
        self.timers: set[asyncio.TimerHandle] = set()
        self.counters = ScopedTaskCounters()
        self.cancel_callback = scope.on_cancel(self.request_cancel)

    async def run(self) -> None:
        try:
            async with asyncio.TaskGroup() as task_group:
                self.task_group = task_group
                self.ready.set()
                await self.closing.wait()
        except asyncio.CancelledError:
            # Parent-scope teardown cancels child group managers. The owned
            # TaskGroup performs its normal fan-in before this manager exits.
            pass
        except BaseExceptionGroup:
            # Individual task callbacks retain the structured failure record.
            # A failing child closes only this scope group, never its parent.
            pass
        finally:
            self.task_group = None
            self.ready.set()
            self.closed.set()

    def create_task(
        self,
        coroutine: Coroutine[Any, Any, _T],
        *,
        name: str,
    ) -> asyncio.Task[_T]:
        task_group = self.task_group
        if task_group is None or self.closed.is_set() or self.closing.is_set():
            coroutine.close()
            raise LifecycleError(
                "cannot create a task in a closing runtime scope",
                code="runtime.scope_task_rejected",
                context={
                    "scope_kind": self.scope.kind.value,
                    "scope_name": self.scope.name,
                    "task_name": name,
                },
            )
        task = task_group.create_task(
            _run_in_scope(self.scope, coroutine),
            name=name,
        )
        self.tasks.add(task)
        self.counters = replace(self.counters, active=self.counters.active + 1)
        task.add_done_callback(self._task_done)
        return task

    def create_internal_task(
        self,
        coroutine: Coroutine[Any, Any, None],
        *,
        name: str,
    ) -> asyncio.Task[None]:
        task_group = self.task_group
        if task_group is None or self.closed.is_set() or self.closing.is_set():
            coroutine.close()
            raise LifecycleError(
                "cannot attach a child scope to a closing runtime scope",
                code="runtime.child_scope_rejected",
                context={
                    "scope_kind": self.scope.kind.value,
                    "scope_name": self.scope.name,
                    "task_name": name,
                },
            )
        return task_group.create_task(coroutine, name=name)

    def _task_done(self, task: asyncio.Task[Any]) -> None:
        if task not in self.tasks:
            return
        self.tasks.remove(task)
        counters = replace(self.counters, active=max(0, self.counters.active - 1))
        if task.cancelled():
            self.counters = replace(
                counters,
                cancelled=counters.cancelled + 1,
            )
            return
        error = task.exception()
        if error is None:
            self.counters = replace(
                counters,
                completed=counters.completed + 1,
            )
            return
        self.counters = replace(counters, failed=counters.failed + 1)
        self.failure_sink(
            ScopedTaskFailure(
                self.scope.kind.value,
                self.scope.name,
                task.get_name(),
                type(error).__name__,
                str(error),
            )
        )

    def call_later(
        self,
        delay_seconds: float,
        callback: Callable[[], None],
    ) -> asyncio.TimerHandle:
        if self.closed.is_set() or self.closing.is_set():
            raise LifecycleError(
                "cannot create a timer in a closing runtime scope",
                code="runtime.scope_timer_rejected",
                context={
                    "scope_kind": self.scope.kind.value,
                    "scope_name": self.scope.name,
                },
            )
        selected: asyncio.TimerHandle | None = None

        def fire() -> None:
            assert selected is not None
            self.timers.discard(selected)
            self.counters = replace(
                self.counters,
                active_timers=max(0, self.counters.active_timers - 1),
            )
            if not self.scope.cancel_requested:
                callback()

        selected = self.loop.call_later(delay_seconds, fire)
        self.timers.add(selected)
        self.counters = replace(
            self.counters,
            active_timers=self.counters.active_timers + 1,
        )
        return selected

    def cancel_timer(self, timer: asyncio.TimerHandle) -> None:
        if timer in self.timers:
            self.timers.remove(timer)
            self.counters = replace(
                self.counters,
                active_timers=max(0, self.counters.active_timers - 1),
            )
        timer.cancel()

    def request_cancel(self) -> None:
        if self.loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self.loop:
            self._cancel_on_loop()
            return
        try:
            self.loop.call_soon_threadsafe(self._cancel_on_loop)
        except RuntimeError:
            # Event-loop closure can race a final worker-side cancellation.
            # The application shutdown path has already made the scope inert.
            return

    def _cancel_on_loop(self) -> None:
        if self.closed.is_set():
            return
        for timer in tuple(self.timers):
            timer.cancel()
        timer_count = len(self.timers)
        self.timers.clear()
        if timer_count:
            self.counters = replace(self.counters, active_timers=0)
        for task in tuple(self.tasks):
            task.cancel()
        self.closing.set()

    def force_cancel(self) -> int:
        forced = len(self.tasks)
        for task in tuple(self.tasks):
            task.cancel()
        manager = self.manager_task
        if manager is not None and not manager.done():
            manager.cancel()
        if forced:
            self.counters = replace(
                self.counters,
                forced=self.counters.forced + forced,
            )
        return forced


class AsyncRuntimeCoordinator:
    """One-loop coordinator with one real ``TaskGroup`` per runtime scope."""

    def __init__(self, root_scope: Scope, writer: WriterContext) -> None:
        if not isinstance(root_scope, Scope):
            raise TypeError("async runtime root must be a Scope")
        if not isinstance(writer, WriterContext):
            raise TypeError("async runtime writer must be a WriterContext")
        self._root_scope = root_scope
        self._writer = writer
        self._loop: asyncio.AbstractEventLoop | None = None
        self._groups: dict[Scope, _ScopeTaskGroup] = {}
        self._failures: list[ScopedTaskFailure] = []
        self._started = False
        self._closed = False
        self._forced_tasks = 0

    @property
    def started(self) -> bool:
        return self._started

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def failures(self) -> tuple[ScopedTaskFailure, ...]:
        return tuple(self._failures)

    @property
    def forced_tasks(self) -> int:
        return self._forced_tasks

    @property
    def current_scope(self) -> Scope | None:
        scope = _CURRENT_SCOPE.get()
        if scope is not None and self._contains_scope(scope):
            return scope
        if self._started and not self._root_scope.cancel_requested:
            return self._root_scope
        return None

    async def start(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        selected_loop = loop or asyncio.get_running_loop()
        self._writer.assert_current("start asyncio runtime coordinator")
        if self._closed:
            raise LifecycleError(
                "async runtime coordinator is closed",
                code="runtime.async_coordinator_closed",
            )
        if self._started:
            if self._loop is not selected_loop:
                raise LifecycleError(
                    "async runtime coordinator belongs to another event loop",
                    code="runtime.async_coordinator_loop_mismatch",
                )
            return
        self._loop = selected_loop
        self._started = True
        await self._ensure_group(self._root_scope)

    def _contains_scope(self, scope: Scope) -> bool:
        current: Scope | None = scope
        while current is not None:
            if current is self._root_scope:
                return True
            current = current.parent
        return False

    async def _ensure_group(self, scope: Scope) -> _ScopeTaskGroup:
        if not self._contains_scope(scope):
            raise LifecycleError(
                "scope does not belong to this application",
                code="runtime.foreign_scope",
                context={"scope_kind": scope.kind.value, "scope_name": scope.name},
            )
        if scope.cancel_requested or scope.torn_down:
            raise LifecycleError(
                "cannot attach a cancelled runtime scope",
                code="runtime.scope_task_rejected",
                context={"scope_kind": scope.kind.value, "scope_name": scope.name},
            )
        existing = self._groups.get(scope)
        if existing is not None:
            await existing.ready.wait()
            if existing.closed.is_set():
                raise LifecycleError(
                    "runtime scope task group is closed",
                    code="runtime.scope_task_rejected",
                    context={
                        "scope_kind": scope.kind.value,
                        "scope_name": scope.name,
                    },
                )
            return existing
        loop = self._loop
        if loop is None:
            raise LifecycleError(
                "async runtime coordinator has not started",
                code="runtime.async_coordinator_not_started",
            )
        parent_group: _ScopeTaskGroup | None = None
        if scope.parent is not None:
            parent_group = await self._ensure_group(scope.parent)
        group = _ScopeTaskGroup(scope, loop, self._failures.append)
        self._groups[scope] = group
        coroutine = group.run()
        if parent_group is None:
            manager = loop.create_task(
                coroutine,
                name=f"avui-scope:{scope.kind.value}:{scope.name}",
            )
        else:
            manager = parent_group.create_internal_task(
                coroutine,
                name=f"avui-scope:{scope.kind.value}:{scope.name}",
            )
        group.manager_task = manager
        await group.ready.wait()
        if group.closed.is_set():
            raise LifecycleError(
                "runtime scope task group failed to start",
                code="runtime.scope_task_rejected",
                context={"scope_kind": scope.kind.value, "scope_name": scope.name},
            )
        return group

    async def create_task(
        self,
        scope: Scope,
        coroutine: Coroutine[Any, Any, _T],
        *,
        name: str,
    ) -> asyncio.Task[_T]:
        if not isinstance(scope, Scope):
            coroutine.close()
            raise TypeError("async runtime task scope must be a Scope")
        if not isinstance(name, str) or not name:
            coroutine.close()
            raise ValueError("async runtime task name must be non-empty")
        self._writer.assert_current(f"create scoped task {name!r}")
        if not self._started or self._closed:
            coroutine.close()
            raise LifecycleError(
                "async runtime coordinator is not active",
                code="runtime.async_coordinator_not_started",
            )
        group = await self._ensure_group(scope)
        return group.create_task(coroutine, name=name)

    def create_task_nowait(
        self,
        scope: Scope,
        coroutine: Coroutine[Any, Any, _T],
        *,
        name: str,
    ) -> asyncio.Task[_T]:
        """Attach work to an already-active scope without another loop turn."""

        if not isinstance(scope, Scope):
            coroutine.close()
            raise TypeError("async runtime task scope must be a Scope")
        if not isinstance(name, str) or not name:
            coroutine.close()
            raise ValueError("async runtime task name must be non-empty")
        self._writer.assert_current(f"create scoped task {name!r}")
        if not self._started or self._closed:
            coroutine.close()
            raise LifecycleError(
                "async runtime coordinator is not active",
                code="runtime.async_coordinator_not_started",
            )
        group = self._groups.get(scope)
        if group is None:
            coroutine.close()
            raise LifecycleError(
                "runtime scope task group has not started",
                code="runtime.scope_task_rejected",
                context={
                    "scope_kind": scope.kind.value,
                    "scope_name": scope.name,
                    "task_name": name,
                },
            )
        return group.create_task(coroutine, name=name)

    async def call_later(
        self,
        scope: Scope,
        delay_seconds: float,
        callback: Callable[[], None],
    ) -> asyncio.TimerHandle:
        if not isinstance(scope, Scope):
            raise TypeError("async runtime timer scope must be a Scope")
        if type(delay_seconds) not in {int, float} or delay_seconds < 0:
            raise ValueError("async runtime timer delay must be non-negative")
        if not callable(callback):
            raise TypeError("async runtime timer callback must be callable")
        self._writer.assert_current("create scoped loop timer")
        group = await self._ensure_group(scope)
        return group.call_later(float(delay_seconds), callback)

    def call_later_nowait(
        self,
        scope: Scope,
        delay_seconds: float,
        callback: Callable[[], None],
    ) -> asyncio.TimerHandle:
        """Attach a timer to an already-active scope without awaiting setup."""

        if not isinstance(scope, Scope):
            raise TypeError("async runtime timer scope must be a Scope")
        if type(delay_seconds) not in {int, float} or delay_seconds < 0:
            raise ValueError("async runtime timer delay must be non-negative")
        if not callable(callback):
            raise TypeError("async runtime timer callback must be callable")
        self._writer.assert_current("create scoped loop timer")
        if not self._started or self._closed:
            raise LifecycleError(
                "async runtime coordinator is not active",
                code="runtime.async_coordinator_not_started",
            )
        group = self._groups.get(scope)
        if group is None:
            raise LifecycleError(
                "runtime scope task group has not started",
                code="runtime.scope_timer_rejected",
                context={
                    "scope_kind": scope.kind.value,
                    "scope_name": scope.name,
                },
            )
        return group.call_later(float(delay_seconds), callback)

    def cancel_timer_nowait(
        self,
        scope: Scope,
        timer: asyncio.TimerHandle,
    ) -> None:
        """Cancel and unaccount one timer in an already-active scope."""

        if not isinstance(scope, Scope):
            raise TypeError("async runtime timer scope must be a Scope")
        if not isinstance(timer, asyncio.TimerHandle):
            raise TypeError("async runtime timer must be an asyncio TimerHandle")
        self._writer.assert_current("cancel scoped loop timer")
        group = self._groups.get(scope)
        if group is None:
            timer.cancel()
            return
        group.cancel_timer(timer)

    def counters(self, scope: Scope) -> ScopedTaskCounters:
        if not isinstance(scope, Scope):
            raise TypeError("async runtime counters require a Scope")
        group = self._groups.get(scope)
        return ScopedTaskCounters() if group is None else group.counters

    async def wait_scope(self, scope: Scope, grace_ms: int) -> bool:
        """Wait for a cancelled scope's TaskGroup fan-in within one bound."""

        if not isinstance(scope, Scope):
            raise TypeError("async runtime scope wait requires a Scope")
        if type(grace_ms) is not int or grace_ms < 0:
            raise ValueError("async runtime scope wait grace must be non-negative")
        self._writer.assert_current("wait for runtime scope shutdown")
        group = self._groups.get(scope)
        if group is None:
            return True
        manager = group.manager_task
        if manager is None or manager.done():
            return True
        try:
            await asyncio.wait_for(
                asyncio.shield(manager),
                timeout=grace_ms / 1000,
            )
            return True
        except TimeoutError:
            self._forced_tasks += group.force_cancel()
            await asyncio.sleep(0)
            return False

    async def shutdown(self, grace_ms: int) -> None:
        if type(grace_ms) is not int or grace_ms < 0:
            raise ValueError("async runtime shutdown grace must be non-negative")
        if not self._started or self._closed:
            return
        self._writer.assert_current("shutdown asyncio runtime coordinator")
        self._root_scope.cancel()
        managers = tuple(
            group.manager_task
            for group in self._groups.values()
            if group.manager_task is not None and not group.manager_task.done()
        )
        if managers:
            _done, pending = await asyncio.wait(
                managers,
                timeout=grace_ms / 1000,
            )
            if pending:
                for group in self._groups.values():
                    if group.manager_task in pending:
                        self._forced_tasks += group.force_cancel()
                # Give forced cancellation one loop turn without allowing it
                # to delay terminal restoration or coordinator shutdown.
                await asyncio.sleep(0)
        for group in self._groups.values():
            group.scope.remove_cancel_callback(group.cancel_callback)
        self._groups.clear()
        self._closed = True


__all__ = [
    "AsyncRuntimeCoordinator",
    "ScopedTaskCounters",
    "ScopedTaskFailure",
    "WriterContext",
    "WriterContextError",
]
