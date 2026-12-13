"""Qualified-name custom-widget worker tests (AVUI-WID-034)."""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
import gc
import multiprocessing
from threading import Event, get_ident
import time
import weakref

import pytest

from avui.runtime import (
    Application,
    Lane,
    Message,
    RuntimeQueue,
    Scheduler,
    Scope,
    ScopeKind,
    VirtualClock,
    WidgetWorkerCompletion,
    WidgetWorkerErrorCode,
    WidgetWorkerFacility,
    invoke_qualified_widget_worker,
    lane_capacity,
    qualified_widget_worker_name,
)
from avui.widget import WidgetTree, WidgetTreeConfig


_blocker_started = Event()
_blocker_release = Event()


def _double_payload(payload: object) -> object:
    assert isinstance(payload, dict)
    value = payload["value"]
    assert isinstance(value, int)
    return {"value": value * 2}


def _throwing_payload(_payload: object) -> object:
    raise RuntimeError("private worker failure")


def _invalid_payload(_payload: object) -> object:
    return {1, 2, 3}


def _blocking_payload(payload: object) -> object:
    _blocker_started.set()
    if not _blocker_release.wait(5):
        raise RuntimeError("test blocker timed out")
    return payload


def _reset_blocker() -> None:
    _blocker_started.clear()
    _blocker_release.clear()


def _wait_for_provider_depth(queue: RuntimeQueue, depth: int) -> None:
    deadline = time.monotonic() + 5
    while queue.depth(Lane.PROVIDER) < depth and time.monotonic() < deadline:
        time.sleep(0.001)
    assert queue.depth(Lane.PROVIDER) >= depth


def test_registry_requires_importable_functions_and_both_origins() -> None:
    queue = RuntimeQueue()
    facility = WidgetWorkerFacility(queue, Scheduler(VirtualClock(), queue))
    name = qualified_widget_worker_name(_double_payload)
    assert name.endswith("test_widget_worker._double_payload")
    assert facility.registry.add(_double_payload, "first").ok
    duplicate = facility.registry.add(_double_payload, "second")
    assert not duplicate.ok
    assert "first" in duplicate.diagnostic
    assert "second" in duplicate.diagnostic
    replaced = facility.registry.add(
        _double_payload, "second", override_existing=True
    )
    assert replaced.ok
    assert "first" in replaced.diagnostic
    assert "second" in replaced.diagnostic

    offset = 1

    def closure(payload: object) -> object:
        assert isinstance(payload, int)
        return payload + offset

    rejected = facility.registry.add(closure, "test")
    assert not rejected.ok
    assert "closures" in rejected.diagnostic
    rejected_lambda = facility.registry.add(lambda value: value, "test")
    assert not rejected_lambda.ok
    assert "lambdas" in rejected_lambda.diagnostic
    assert facility.registry.names == (name,)
    facility.close()


def test_qualified_invocation_is_spawn_compatible_without_callable_payload() -> None:
    name = qualified_widget_worker_name(_double_payload)
    context = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(max_workers=1, mp_context=context) as executor:
        future = executor.submit(
            invoke_qualified_widget_worker,
            name,
            {"value": 20},
        )
        assert future.result(timeout=10) == {"value": 40}


def test_work_runs_off_writer_and_completion_returns_through_lane_two() -> None:
    queue = RuntimeQueue()
    facility = WidgetWorkerFacility(
        queue,
        Scheduler(VirtualClock(), queue),
        max_workers=1,
        max_pending=4,
    )
    assert facility.registry.add(_double_payload, "test").ok
    writer = get_ident()
    completions: list[WidgetWorkerCompletion] = []
    delivery_threads: list[int] = []

    def receive(completion: WidgetWorkerCompletion) -> None:
        delivery_threads.append(get_ident())
        completions.append(completion)

    submission = facility.submit(
        qualified_widget_worker_name(_double_payload),
        {"value": 21},
        receive,
    )
    assert submission.accepted
    # One tracked submission posts its pending and running lifecycle records
    # plus the completion delivery; the terminal record the delivery posts
    # mid-drain is drained in the same cycle: four provider-lane messages.
    _wait_for_provider_depth(queue, 3)
    assert not completions
    assert queue.drain() == 4
    assert delivery_threads == [writer]
    assert len(completions) == 1
    assert completions[0].ok
    assert completions[0].result == {"value": 42}
    assert facility.counters.submitted == 1
    assert facility.counters.delivered == 1
    assert facility.inspect()["registered_functions"] == (
        qualified_widget_worker_name(_double_payload),
    )
    facility.close()


def test_failures_are_typed_and_cancelled_scope_suppresses_delivery() -> None:
    queue = RuntimeQueue()
    facility = WidgetWorkerFacility(
        queue,
        Scheduler(VirtualClock(), queue),
        max_workers=1,
        max_pending=4,
    )
    assert facility.registry.add(_throwing_payload, "test").ok
    assert facility.registry.add(_invalid_payload, "test").ok
    assert facility.registry.add(_blocking_payload, "test").ok
    completions: list[WidgetWorkerCompletion] = []
    assert facility.submit(
        qualified_widget_worker_name(_throwing_payload),
        None,
        completions.append,
    ).accepted
    assert facility.submit(
        qualified_widget_worker_name(_invalid_payload),
        None,
        completions.append,
    ).accepted
    _wait_for_provider_depth(queue, 6)
    assert queue.drain() == 8
    assert [completion.error for completion in completions] == [
        WidgetWorkerErrorCode.FUNCTION_FAILURE,
        WidgetWorkerErrorCode.INVALID_RESULT,
    ]

    _reset_blocker()
    scope = Scope(ScopeKind.WIDGET, "custom")
    cancelled: list[WidgetWorkerCompletion] = []
    submission = facility.submit(
        qualified_widget_worker_name(_blocking_payload),
        {"value": 1},
        cancelled.append,
        scope=scope,
    )
    assert submission.accepted
    assert _blocker_started.wait(5)
    assert facility._state.scheduler is not None
    assert facility._state.scheduler.pending_count == 1
    scope.teardown()
    assert facility._state.scheduler.pending_count == 0
    _blocker_release.set()
    deadline = time.monotonic() + 5
    while facility.counters.completed < 3 and time.monotonic() < deadline:
        time.sleep(0.001)
    _wait_for_provider_depth(queue, 1)
    queue.drain()
    assert not cancelled
    assert facility.counters.function_failures == 1
    assert facility.counters.invalid_results == 1
    assert facility.counters.cancelled == 1
    facility.close()


def test_submission_is_bounded_and_application_owns_shutdown() -> None:
    _reset_blocker()
    queue = RuntimeQueue()
    facility = WidgetWorkerFacility(
        queue,
        Scheduler(VirtualClock(), queue),
        max_workers=1,
        max_pending=2,
    )
    assert facility.registry.add(_blocking_payload, "test").ok
    name = qualified_widget_worker_name(_blocking_payload)
    first = facility.submit(name, None, lambda _completion: None)
    assert first.accepted
    assert _blocker_started.wait(5)
    second = facility.submit(name, None, lambda _completion: None)
    assert second.accepted
    third = facility.submit(name, None, lambda _completion: None)
    assert not third.accepted
    assert third.error is WidgetWorkerErrorCode.SATURATED
    assert facility.cancel(first.task_id)
    assert facility.cancel(second.task_id)
    _blocker_release.set()
    facility.close()

    application = Application("widget-workers")
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            widget_workers=application.widget_workers,
        )
    )
    assert tree.widget_workers is application.widget_workers
    assert not application.widget_workers.closed
    application.run_shutdown("not started")
    assert application.widget_workers.closed


def test_invalid_json_and_unknown_names_fail_before_submission() -> None:
    queue = RuntimeQueue()
    facility = WidgetWorkerFacility(queue, Scheduler(VirtualClock(), queue))
    assert facility.registry.add(_double_payload, "test").ok
    name = qualified_widget_worker_name(_double_payload)
    invalid = facility.submit(name, {"bad": {1, 2}}, lambda _value: None)
    assert not invalid.accepted
    assert invalid.error is WidgetWorkerErrorCode.INVALID_PAYLOAD
    unknown = facility.submit(
        "missing.module.function", {}, lambda _value: None
    )
    assert not unknown.accepted
    assert unknown.error is WidgetWorkerErrorCode.UNKNOWN_FUNCTION
    facility.close()


def test_evicted_completion_delivers_typed_timeout_and_clears_task() -> None:
    clock = VirtualClock()
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    facility = WidgetWorkerFacility(
        queue,
        scheduler,
        max_workers=1,
        max_pending=2,
        completion_timeout_ms=25,
    )
    assert facility.registry.add(_double_payload, "test").ok
    completions: list[WidgetWorkerCompletion] = []
    submission = facility.submit(
        qualified_widget_worker_name(_double_payload),
        {"value": 21},
        completions.append,
    )
    assert submission.accepted
    _wait_for_provider_depth(queue, 1)

    for index in range(lane_capacity(Lane.PROVIDER)):
        queue.post(
            Message(
                Lane.PROVIDER,
                lambda: None,
                coalesce_key=f"evict-worker-completion:{index}",
            )
        )
    assert not completions

    clock.advance_ms(25)
    scheduler.run_due()
    queue.drain()
    assert len(completions) == 1
    assert not completions[0].ok
    assert completions[0].error is WidgetWorkerErrorCode.COMPLETION_TIMEOUT
    assert facility.counters.timed_out == 1
    assert facility.counters.late_discarded == 1
    assert facility.counters.delivered == 1
    assert facility.counters.outstanding == 0
    facility.close()


def test_close_exhausts_cleanup_and_releases_queued_callbacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = VirtualClock()
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    facility = WidgetWorkerFacility(
        queue,
        scheduler,
        max_workers=1,
        max_pending=4,
    )
    assert facility.registry.add(_double_payload, "test").ok
    name = qualified_widget_worker_name(_double_payload)

    class CallbackOwner:
        def __init__(self) -> None:
            self.completions: list[WidgetWorkerCompletion] = []

        def receive(self, completion: WidgetWorkerCompletion) -> None:
            self.completions.append(completion)

    first_owner = CallbackOwner()
    second_owner = CallbackOwner()
    first_ref = weakref.ref(first_owner)
    second_ref = weakref.ref(second_owner)
    assert facility.submit(name, {"value": 1}, first_owner.receive).accepted
    assert facility.submit(name, {"value": 2}, second_owner.receive).accepted
    _wait_for_provider_depth(queue, 2)

    state = facility._state
    with state.lock:
        deadlines = tuple(state.deadlines.values())
        assert len(state.callbacks) == 2
    assert len(deadlines) == 2
    executor = facility._executor
    assert executor is not None
    cancel = scheduler.cancel
    shutdown = executor.shutdown
    calls: list[str] = []

    def hostile_cancel(deadline: int) -> bool:
        calls.append(f"cancel:{deadline}")
        cancel(deadline)
        raise RuntimeError(f"timer {deadline} failed after cancellation")

    def hostile_shutdown() -> None:
        calls.append("executor")
        shutdown()
        raise OSError("executor shutdown failed after shutdown")

    monkeypatch.setattr(scheduler, "cancel", hostile_cancel)
    monkeypatch.setattr(executor, "shutdown", hostile_shutdown)

    with pytest.raises(
        BaseExceptionGroup, match="widget worker close failed"
    ) as caught:
        facility.close()

    assert len(caught.value.exceptions) == 3
    assert calls == [
        *(f"cancel:{deadline}" for deadline in deadlines),
        "executor",
    ]
    assert facility.closed
    with state.lock:
        assert not state.outstanding
        assert not state.deadlines
        assert not state.callbacks
        assert state.queue is None
        assert state.scheduler is None
    assert facility._executor is None
    assert scheduler.pending_count == 0

    facility.close()
    assert calls == [
        *(f"cancel:{deadline}" for deadline in deadlines),
        "executor",
    ]

    del first_owner, second_owner
    gc.collect()
    assert first_ref() is None
    assert second_ref() is None
    assert queue.drain() >= 2
    assert facility.counters.delivered == 0


def test_failed_timer_cancellation_cannot_retain_or_revive_callback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = VirtualClock()
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    facility = WidgetWorkerFacility(
        queue,
        scheduler,
        max_workers=1,
        max_pending=2,
        completion_timeout_ms=25,
    )
    assert facility.registry.add(_double_payload, "test").ok

    class CallbackOwner:
        def receive(self, _completion: WidgetWorkerCompletion) -> None:
            raise AssertionError("closed facility delivered a completion")

    owner = CallbackOwner()
    owner_ref = weakref.ref(owner)
    submission = facility.submit(
        qualified_widget_worker_name(_double_payload),
        {"value": 21},
        owner.receive,
    )
    assert submission.accepted
    _wait_for_provider_depth(queue, 1)
    with facility._state.lock:
        (deadline,) = facility._state.deadlines.values()

    def reject_cancel(selected: int) -> bool:
        assert selected == deadline
        raise RuntimeError("timer cancellation rejected")

    monkeypatch.setattr(scheduler, "cancel", reject_cancel)
    with pytest.raises(RuntimeError, match="timer cancellation rejected"):
        facility.close()

    assert facility.closed
    assert scheduler.pending_count == 1
    assert facility.counters.cancelled == 1
    del owner
    gc.collect()
    assert owner_ref() is None

    clock.advance_ms(25)
    assert scheduler.run_due() == 1
    assert queue.drain() >= 2
    assert scheduler.pending_count == 0
    assert facility.counters.timed_out == 0
    assert facility.counters.delivered == 0
    facility.close()


def test_timer_registration_failure_rolls_back_accepted_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queue = RuntimeQueue()
    scheduler = Scheduler(VirtualClock(), queue)
    facility = WidgetWorkerFacility(
        queue,
        scheduler,
        max_workers=1,
        max_pending=2,
    )
    assert facility.registry.add(_double_payload, "test").ok

    def reject_timer(
        _delay_ms: int,
        _callback: object,
        _scope: Scope | None = None,
    ) -> int:
        raise RuntimeError("timer registration rejected")

    monkeypatch.setattr(scheduler, "call_later", reject_timer)
    with pytest.raises(RuntimeError, match="timer registration rejected"):
        facility.submit(
            qualified_widget_worker_name(_double_payload),
            {"value": 21},
            lambda _completion: None,
        )

    with facility._state.lock:
        assert not facility._state.outstanding
        assert not facility._state.deadlines
        assert not facility._state.callbacks
    assert facility.counters.submitted == 1
    facility.close()
    queue.drain()
    assert facility.counters.delivered == 0
