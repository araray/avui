"""Asyncio-native runtime coordination tests (AVUI-PY-011).

Scoped TaskGroups cancel downward without crossing parents, loop timers are
scope-owned, and the single-writer identity is asserted on its loop.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import threading

import pytest

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Size, Visibility
from avui.render import FramePipeline
from avui.runtime import (
    Application,
    Message,
    Lane,
    ScopeKind,
    WriterContextError,
)
from avui.runtime.session import RuntimeSession
from avui.widget import (
    InvalidationClass,
    Property,
    PropertyDeclaration,
    Widget,
    WidgetConfig,
    WidgetTree,
    WidgetTreeConfig,
)


def _thread_error(callback: Callable[[], None]) -> BaseException:
    errors: list[BaseException] = []

    def run() -> None:
        try:
            callback()
        except BaseException as error:
            errors.append(error)

    worker = threading.Thread(target=run)
    worker.start()
    worker.join()
    assert len(errors) == 1
    return errors[0]


def test_scope_task_groups_cancel_downward_without_cancelling_parent() -> None:
    async def scenario() -> None:
        application = Application("task-groups")
        loop = asyncio.get_running_loop()
        application.writer_context.bind(loop)
        coordinator = application.async_runtime
        await coordinator.start(loop)

        view = application.root_scope.create_child(ScopeKind.VIEW, "main")
        provider = view.create_child(ScopeKind.PROVIDER, "samples")
        provider_cancelled = asyncio.Event()
        view_cancelled = asyncio.Event()

        async def wait_until_cancelled(signal: asyncio.Event) -> None:
            try:
                await asyncio.Event().wait()
            finally:
                signal.set()

        view_task = await coordinator.create_task(
            view,
            wait_until_cancelled(view_cancelled),
            name="view-task",
        )
        provider_task = await coordinator.create_task(
            provider,
            wait_until_cancelled(provider_cancelled),
            name="provider-task",
        )
        assert coordinator.counters(view).active == 1
        assert coordinator.counters(provider).active == 1
        await asyncio.sleep(0)

        provider.cancel()
        await asyncio.wait_for(provider_cancelled.wait(), timeout=1)
        await asyncio.sleep(0)
        assert provider_task.cancelled()
        assert not view.cancel_requested
        assert not view_task.done()
        assert coordinator.counters(provider).cancelled == 1

        view.cancel()
        await asyncio.wait_for(view_cancelled.wait(), timeout=1)
        assert view_task.cancelled()
        assert not application.root_scope.cancel_requested

        await coordinator.shutdown(1000)
        application.writer_context.unbind()

    asyncio.run(scenario())


def test_scoped_task_failure_is_structured_and_does_not_cancel_parent() -> None:
    async def scenario() -> None:
        application = Application("task-failure")
        loop = asyncio.get_running_loop()
        application.writer_context.bind(loop)
        coordinator = application.async_runtime
        await coordinator.start(loop)
        command = application.root_scope.create_child(ScopeKind.COMMAND, "refresh")

        async def fail() -> None:
            raise ValueError("bad sample")

        failed = await coordinator.create_task(command, fail(), name="refresh-task")
        with pytest.raises(ValueError, match="bad sample"):
            await failed
        await asyncio.sleep(0)
        assert not command.cancel_requested
        assert not application.root_scope.cancel_requested
        assert coordinator.counters(command).failed == 1
        assert len(coordinator.failures) == 1
        failure = coordinator.failures[0]
        assert (failure.scope_kind, failure.scope_name, failure.task_name) == (
            "command",
            "refresh",
            "refresh-task",
        )
        assert (failure.exception_type, failure.message) == (
            "ValueError",
            "bad sample",
        )

        completed = await coordinator.create_task(
            application.root_scope,
            asyncio.sleep(0, result=42),
            name="root-still-live",
        )
        assert await completed == 42
        await coordinator.shutdown(1000)
        application.writer_context.unbind()

    asyncio.run(scenario())


def test_loop_timers_are_scope_owned() -> None:
    async def scenario() -> None:
        application = Application("scope-timer")
        loop = asyncio.get_running_loop()
        application.writer_context.bind(loop)
        coordinator = application.async_runtime
        await coordinator.start(loop)
        widget_scope = application.root_scope.create_child(ScopeKind.WIDGET, "clock")
        fired = False

        def fire() -> None:
            nonlocal fired
            fired = True

        timer = await coordinator.call_later(widget_scope, 60, fire)
        assert coordinator.counters(widget_scope).active_timers == 1
        widget_scope.cancel()
        await asyncio.sleep(0)
        assert timer.cancelled()
        assert coordinator.counters(widget_scope).active_timers == 0
        assert not fired
        await coordinator.shutdown(1000)
        application.writer_context.unbind()

    asyncio.run(scenario())


def test_explicit_loop_timer_cancellation_updates_scope_accounting() -> None:
    async def scenario() -> None:
        application = Application("cancel-scope-timer")
        loop = asyncio.get_running_loop()
        application.writer_context.bind(loop)
        coordinator = application.async_runtime
        await coordinator.start(loop)
        scope = application.root_scope.create_child(ScopeKind.PROVIDER, "poller")
        timer = await coordinator.call_later(scope, 60, lambda: None)
        assert coordinator.counters(scope).active_timers == 1

        coordinator.cancel_timer_nowait(scope, timer)
        assert timer.cancelled()
        assert coordinator.counters(scope).active_timers == 0

        coordinator.cancel_timer_nowait(scope, timer)
        assert coordinator.counters(scope).active_timers == 0
        await coordinator.shutdown(1000)
        application.writer_context.unbind()

    asyncio.run(scenario())


# Covers AVUI-RUN-008, AVUI-RUN-009, and AVUI-RUN-014: exactly one
# writer context owns the backend and mounted state, so foreign threads
# that drain the queue, open backend transactions, or mutate mounted
# widgets and properties directly are refused with a writer-context
# violation instead of corrupting shared state.
# AVUI-STA-004: mounted state mutates only on queue or scoped tasks.
def test_queue_backend_and_mounted_state_share_writer_identity() -> None:
    application = Application("writer-check")
    backend = HeadlessBackend(HeadlessConfig(Size(20, 4)))
    pipeline = FramePipeline(backend, application.clock)
    session = RuntimeSession(application, backend, pipeline)
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            writer_guard=application.writer_context.assert_current,
        )
    )
    widget = Widget(WidgetConfig("guarded"))
    property = Property(
        widget.properties,
        "count",
        PropertyDeclaration(
            int,
            0,
            invalidation=InvalidationClass.PAINT,
        ),
    )
    tree.mount_root(widget)
    session.start()

    queue_error = _thread_error(lambda: application.queue.drain())
    backend_error = _thread_error(backend.begin_transaction)
    widget_error = _thread_error(
        lambda: widget.set_visibility(Visibility.HIDDEN)
    )
    property_error = _thread_error(lambda: property.set(1))
    for error in (queue_error, backend_error, widget_error, property_error):
        assert isinstance(error, WriterContextError)
        assert error.code == "runtime.writer_context_violation"
    assert widget.visibility is Visibility.VISIBLE
    assert property.get() == 0

    tree.shutdown_unmount_all()
    session.request_shutdown("test complete")
    session.run_cycle()
    session.close()
    tree.close()


def test_async_session_drains_worker_posts_on_the_loop_writer() -> None:
    application = Application("loop-drain")
    backend = HeadlessBackend(HeadlessConfig(Size(20, 4)))
    pipeline = FramePipeline(backend, application.clock)
    session = RuntimeSession(application, backend, pipeline)
    observed_threads: list[int] = []

    async def scenario() -> None:
        loop_thread = threading.get_ident()
        running = asyncio.create_task(session.run_async())
        while not application.async_runtime.started:
            await asyncio.sleep(0)

        def deliver() -> None:
            observed_threads.append(threading.get_ident())
            session.request_shutdown("worker delivered")

        worker = threading.Thread(
            target=lambda: application.queue.post(Message(Lane.PROVIDER, deliver))
        )
        worker.start()
        worker.join()
        await asyncio.wait_for(running, timeout=1)
        assert observed_threads == [loop_thread]

    asyncio.run(scenario())
    session.close()
