"""Foreign-thread UI adapters from recovered AVUI-PY-014 (AVUI-STA-004)."""

from __future__ import annotations

import asyncio
import gc
from threading import Thread, get_ident
import weakref

import pytest

from avui import Application, LifecycleError
from avui.backend import HeadlessBackend
from avui.core import Lifecycle
from avui.runtime import (
    AppState,
    Application as RuntimeApplication,
    Lane,
    Message,
    PostResult,
    WriterContextError,
    lane_capacity,
)
from avui.widgets import Label, Stack


async def _start_application() -> tuple[Application, Label, asyncio.Task[int]]:
    app = Application(id="thread-bridge", backend=HeadlessBackend())
    target = Label("initial", id="target")
    app.set_root(Stack(target, id="root"))
    running = asyncio.create_task(app.run_until_stopped())
    while app.state is AppState.CREATED:
        await asyncio.sleep(0)
    assert app.state is AppState.RUNNING
    return app, target, running


async def _stop_application(app: Application, running: asyncio.Task[int]) -> None:
    app.stop(reason="thread bridge test complete")
    assert await asyncio.wait_for(running, timeout=2) == 0


def test_adapters_require_a_running_application_and_validate_targets() -> None:
    app = Application(id="inactive-thread-bridge")
    with pytest.raises(LifecycleError) as post_failure:
        app.post_to_ui(lambda: None)
    assert post_failure.value.code == "runtime.foreign_thread_adapter_not_running"
    with pytest.raises(LifecycleError) as call_failure:
        app.call_in_loop(lambda: 1)
    assert call_failure.value.code == "runtime.foreign_thread_adapter_not_running"
    with pytest.raises(TypeError, match="Widget"):
        app.post_to_ui(
            lambda _target: None,
            target=object(),  # type: ignore[call-overload]
        )


@pytest.mark.asyncio
async def test_foreign_thread_mutation_fails_but_adapters_run_on_writer() -> None:
    app, target, running = await _start_application()
    writer_thread = get_ident()
    direct_errors: list[BaseException] = []
    post_results: list[PostResult] = []
    result_futures: list[asyncio.Future[tuple[int, str]]] = []

    def inject() -> None:
        try:
            target.set_text("illegal")
        except BaseException as error:
            direct_errors.append(error)
        post_results.append(
            app.post_to_ui(
                lambda widget: widget.set_text("posted"),
                target=target,
            )
        )
        result_futures.append(
            app.call_in_loop(
                lambda widget: (get_ident(), widget.text),
                target=target,
            )
        )

    worker = Thread(target=inject)
    worker.start()
    worker.join()
    assert len(direct_errors) == 1
    assert isinstance(direct_errors[0], WriterContextError)
    assert direct_errors[0].code == "runtime.writer_context_violation"
    assert post_results == [PostResult.ACCEPTED]
    assert len(result_futures) == 1
    assert await asyncio.wait_for(result_futures[0], timeout=1) == (
        writer_thread,
        "posted",
    )
    assert target.text == "posted"
    await _stop_application(app, running)


@pytest.mark.asyncio
async def test_widget_target_is_dropped_after_disposal_before_delivery() -> None:
    app, target, running = await _start_application()
    invoked = False

    def dispose_target() -> None:
        tree = target.tree
        assert tree is not None
        detached = tree.unmount(target.id)
        assert detached is target
        assert tree.dispose(target)

    def mutate(_widget: Label) -> str:
        nonlocal invoked
        invoked = True
        return "should not run"

    assert app.post_to_ui(dispose_target) is PostResult.ACCEPTED
    pending = app.call_in_loop(mutate, target=target)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(pending, timeout=1)
    assert target.lifecycle is Lifecycle.DISPOSED
    assert not invoked
    await _stop_application(app, running)


@pytest.mark.asyncio
async def test_bound_widget_callback_is_weak_and_queue_overflow_is_explicit() -> None:
    runtime = RuntimeApplication("weak-thread-target")
    loop = asyncio.get_running_loop()
    runtime.writer_context.bind(loop)

    class Target:
        def invoke(self) -> None:
            raise AssertionError("collected target callback ran")

    target = Target()
    target_ref = weakref.ref(target)
    assert (
        runtime.foreign_threads.post_to_ui(
            target.invoke,
            target=target,
            target_ready=lambda _candidate: True,
        )
        is PostResult.ACCEPTED
    )
    del target
    gc.collect()
    assert target_ref() is None
    assert runtime.queue.drain() == 1

    for _ in range(lane_capacity(Lane.INTERNAL)):
        assert (
            runtime.queue.post(Message(Lane.INTERNAL, lambda: None))
            is PostResult.ACCEPTED
        )
    assert runtime.foreign_threads.post_to_ui(lambda: None) is PostResult.REJECTED
    rejected = runtime.foreign_threads.call_in_loop(lambda: 42)
    with pytest.raises(LifecycleError) as failure:
        await rejected
    assert failure.value.code == "runtime.ui_post_rejected"
    runtime.foreign_threads.close()
    runtime.writer_context.unbind()


@pytest.mark.asyncio
async def test_pending_call_is_cancelled_when_shutdown_discards_queue() -> None:
    runtime = RuntimeApplication("closing-thread-bridge")
    loop = asyncio.get_running_loop()
    runtime.writer_context.bind(loop)
    pending = runtime.foreign_threads.call_in_loop(lambda: "never")
    assert runtime.foreign_threads.pending == 1
    runtime.foreign_threads.close()
    assert pending.cancelled()
    assert runtime.foreign_threads.pending == 0
    assert runtime.queue.drain() == 1
    runtime.writer_context.unbind()
