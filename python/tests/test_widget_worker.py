"""Qualified-name custom-widget worker tests (AVUI-WID-034)."""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
import multiprocessing
from threading import Event, get_ident
import time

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
    _wait_for_provider_depth(queue, 1)
    assert not completions
    assert queue.drain() == 1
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
    _wait_for_provider_depth(queue, 2)
    assert queue.drain() == 2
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
    scope.cancel()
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
