"""Qualified-name custom-widget worker tests (AVUI-WID-034)."""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
import gc
import json
import multiprocessing
from pathlib import Path
from threading import Event, get_ident
import time
from typing import cast
import weakref

import pytest

from avui import CommandError
from avui.runtime import (
    Application,
    Lane,
    MAX_WORKER_CENSUS,
    MAX_WORKER_OBSERVERS,
    Message,
    RuntimeQueue,
    Scheduler,
    Scope,
    ScopeKind,
    VirtualClock,
    WidgetWorkerCompletion,
    WidgetWorkerErrorCode,
    WidgetWorkerFacility,
    WorkerLifecycleRecord,
    WorkerSnapshot,
    WorkerState,
    WORKER_EVENT_SCHEMA,
    WORKER_EXCEPTION_KINDS,
    canonical_worker_event,
    invoke_qualified_widget_worker,
    lane_capacity,
    qualified_widget_worker_name,
    worker_event_document,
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


def _wait_for_state(
    facility: WidgetWorkerFacility, task_id: int, state: WorkerState
) -> None:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        snapshot = facility.snapshot(task_id)
        assert snapshot is not None
        if snapshot.state is state:
            return
        time.sleep(0.001)
    snapshot = facility.snapshot(task_id)
    assert snapshot is not None
    assert snapshot.state is state


def test_snapshot_projects_full_lifecycle_and_rejects_unknown_ids() -> None:
    _reset_blocker()
    queue = RuntimeQueue()
    facility = WidgetWorkerFacility(
        queue,
        Scheduler(VirtualClock(), queue),
        max_workers=1,
        max_pending=4,
    )
    assert facility.registry.add(_blocking_payload, "test").ok
    completions: list[WidgetWorkerCompletion] = []
    submission = facility.submit(
        qualified_widget_worker_name(_blocking_payload),
        None,
        completions.append,
        name="blocker",
        group="snapshot-group",
    )
    assert submission.accepted
    snapshot = facility.snapshot(submission.task_id)
    assert isinstance(snapshot, WorkerSnapshot)
    assert (snapshot.id, snapshot.name, snapshot.group) == (
        submission.task_id,
        "blocker",
        "snapshot-group",
    )
    assert snapshot.state in {WorkerState.PENDING, WorkerState.RUNNING}
    assert facility.snapshot(0) is None
    assert facility.snapshot(-1) is None
    assert facility.snapshot("x") is None  # type: ignore[arg-type]
    assert facility.snapshot(1.5) is None  # type: ignore[arg-type]
    assert facility.snapshot(None) is None  # type: ignore[arg-type]

    assert _blocker_started.wait(5)
    _wait_for_state(facility, submission.task_id, WorkerState.RUNNING)
    _blocker_release.set()
    deadline = time.monotonic() + 5
    while facility.counters.delivered < 1 and time.monotonic() < deadline:
        time.sleep(0.001)
    queue.drain()
    snapshot = facility.snapshot(submission.task_id)
    assert snapshot is not None
    assert snapshot.state is WorkerState.COMPLETED
    assert facility.live_worker_count == 0
    facility.close()


def test_widget_lifecycle_records_reach_observers_in_order() -> None:
    queue = RuntimeQueue()
    facility = WidgetWorkerFacility(
        queue,
        Scheduler(VirtualClock(), queue),
        max_workers=1,
        max_pending=4,
    )
    assert facility.registry.add(_double_payload, "test").ok
    records: list[WorkerLifecycleRecord] = []
    facility.add_worker_observer(records.append)
    submission = facility.submit(
        qualified_widget_worker_name(_double_payload),
        {"value": 2},
        lambda _completion: None,
        name="doubler",
        group="math",
    )
    assert submission.accepted
    _wait_for_provider_depth(queue, 3)
    queue.drain()
    assert [(record.prior_state, record.new_state) for record in records] == [
        (None, WorkerState.PENDING),
        (WorkerState.PENDING, WorkerState.RUNNING),
        (WorkerState.RUNNING, WorkerState.COMPLETED),
    ]
    assert records[0].worker_id == submission.task_id
    assert records[0].name == "doubler"
    assert records[0].group == "math"
    assert records[0].scope_kind == ""
    assert records[0].scope_name == ""
    assert records[2].exception_kind == ""
    assert facility.event_counters.emitted == 3
    assert facility.event_counters.overflow == 0
    assert facility.event_counters.observer_failures == 0
    facility.close()


def test_widget_cancel_and_timeout_record_their_terminal_states() -> None:
    _reset_blocker()
    clock = VirtualClock()
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    facility = WidgetWorkerFacility(
        queue,
        scheduler,
        max_workers=1,
        max_pending=4,
        completion_timeout_ms=25,
    )
    assert facility.registry.add(_blocking_payload, "test").ok
    name = qualified_widget_worker_name(_blocking_payload)
    records: list[WorkerLifecycleRecord] = []
    facility.add_worker_observer(records.append)
    completions: list[WidgetWorkerCompletion] = []
    submission = facility.submit(name, None, completions.append, name="slowpoke")
    assert submission.accepted
    assert _blocker_started.wait(5)
    _wait_for_provider_depth(queue, 2)
    queue.drain()
    assert [(record.prior_state, record.new_state) for record in records] == [
        (None, WorkerState.PENDING),
        (WorkerState.PENDING, WorkerState.RUNNING),
    ]

    clock.advance_ms(25)
    assert scheduler.run_due() == 1
    queue.drain()
    # The timer callback posts its FAILED record to the provider lane
    # mid-drain, after that lane's pass: one more drain delivers it.
    queue.drain()
    assert [
        (record.prior_state, record.new_state, record.exception_kind)
        for record in records
    ] == [
        (None, WorkerState.PENDING, ""),
        (WorkerState.PENDING, WorkerState.RUNNING, ""),
        (WorkerState.RUNNING, WorkerState.FAILED, "timeout"),
    ]
    assert len(completions) == 1
    assert completions[0].error is WidgetWorkerErrorCode.COMPLETION_TIMEOUT
    assert facility.counters.timed_out == 1
    assert facility.counters.late_discarded == 1

    _blocker_release.set()
    facility.close()
    queue.drain()
    snapshot = facility.snapshot(submission.task_id)
    assert snapshot is not None
    assert snapshot.state is WorkerState.FAILED, "late result never rewrites"

    _reset_blocker()
    records.clear()
    facility2 = WidgetWorkerFacility(
        queue,
        Scheduler(VirtualClock(), queue),
        max_workers=1,
        max_pending=4,
    )
    assert facility2.registry.add(_blocking_payload, "test").ok
    facility2.add_worker_observer(records.append)
    submission = facility2.submit(name, None, lambda _c: None, name="stoppable")
    assert submission.accepted
    assert _blocker_started.wait(5)
    _wait_for_provider_depth(queue, 2)
    queue.drain()
    assert [(record.prior_state, record.new_state) for record in records] == [
        (None, WorkerState.PENDING),
        (WorkerState.PENDING, WorkerState.RUNNING),
    ]
    assert facility2.cancel(submission.task_id) is True
    assert not facility2.cancel(submission.task_id)
    queue.drain()
    assert [(record.prior_state, record.new_state) for record in records] == [
        (None, WorkerState.PENDING),
        (WorkerState.PENDING, WorkerState.RUNNING),
        (WorkerState.RUNNING, WorkerState.CANCELLED),
    ]
    _blocker_release.set()
    facility2.close()
    queue.drain()


def test_widget_group_exclusive_and_cancel_group_are_scope_filtered() -> None:
    _reset_blocker()
    queue = RuntimeQueue()
    facility = WidgetWorkerFacility(
        queue,
        Scheduler(VirtualClock(), queue),
        max_workers=2,
        max_pending=8,
    )
    assert facility.registry.add(_blocking_payload, "test").ok
    name = qualified_widget_worker_name(_blocking_payload)
    scope_a = Scope(ScopeKind.WIDGET, "tree-a")
    scope_b = Scope(ScopeKind.WIDGET, "tree-b")
    records: list[WorkerLifecycleRecord] = []
    facility.add_worker_observer(records.append)

    first = facility.submit(
        name, None, lambda _c: None,
        scope=scope_a, group="refresh", exclusive=True, name="first",
    )
    second = facility.submit(
        name, None, lambda _c: None,
        scope=scope_b, group="refresh", exclusive=True, name="second",
    )
    assert first.accepted and second.accepted
    assert _blocker_started.wait(5)
    _wait_for_state(facility, first.task_id, WorkerState.RUNNING)
    _wait_for_state(facility, second.task_id, WorkerState.RUNNING)

    third = facility.submit(
        name, None, lambda _c: None,
        scope=scope_b, group="refresh", exclusive=True, name="third",
    )
    assert third.accepted
    _wait_for_state(facility, second.task_id, WorkerState.CANCELLED)
    first_snapshot = facility.snapshot(first.task_id)
    assert first_snapshot is not None
    assert first_snapshot.state is WorkerState.RUNNING, "foreign scope is isolated"

    assert facility.cancel_group("refresh", scope=scope_b) == 1
    _wait_for_state(facility, third.task_id, WorkerState.CANCELLED)
    assert facility.cancel_group("refresh", scope=scope_a) == 1
    _wait_for_state(facility, first.task_id, WorkerState.CANCELLED)
    assert facility.cancel_group("refresh") == 0
    assert facility.cancel_group("") == 0

    queue.drain()
    assert records[0].prior_state is None
    assert records[0].new_state is WorkerState.PENDING
    assert records[0].scope_kind == "widget"
    assert records[0].scope_name == "tree-a"
    cancelled = [
        record
        for record in records
        if record.new_state is WorkerState.CANCELLED
    ]
    assert len(cancelled) == 3
    assert facility.live_worker_count == 0
    _blocker_release.set()
    facility.close()


def test_widget_census_caps_entries_but_counts_all_live_workers() -> None:
    _reset_blocker()
    queue = RuntimeQueue()
    facility = WidgetWorkerFacility(
        queue,
        Scheduler(VirtualClock(), queue),
        max_workers=1,
        max_pending=MAX_WORKER_CENSUS + 64,
    )
    assert facility.registry.add(_blocking_payload, "test").ok
    name = qualified_widget_worker_name(_blocking_payload)
    accepted = 0
    for index in range(MAX_WORKER_CENSUS + 1):
        submission = facility.submit(
            name,
            None,
            lambda _c: None,
            name=f"census-{index}",
            group="census",
        )
        if submission.accepted:
            accepted += 1
    assert accepted == MAX_WORKER_CENSUS + 1
    assert facility.live_worker_count == MAX_WORKER_CENSUS + 1
    census = facility.worker_census()
    assert len(census["entries"]) == MAX_WORKER_CENSUS
    assert [entry["id"] for entry in census["entries"]] == list(
        range(1, MAX_WORKER_CENSUS + 1)
    )
    assert census["entries"][0] == {
        "group": "census",
        "id": 1,
        "name": "census-0",
        "state": "running",
    }
    assert census["config"] == {
        "completionTimeoutMs": facility._completion_timeout_ms,
        "maxPending": MAX_WORKER_CENSUS + 64,
    }

    facility.close()
    assert facility.live_worker_count == 0
    assert facility.worker_census()["entries"] == []
    _blocker_release.set()


def test_widget_observer_capacity_and_input_types_are_bounded() -> None:
    queue = RuntimeQueue()
    facility = WidgetWorkerFacility(
        queue,
        Scheduler(VirtualClock(), queue),
        max_workers=1,
        max_pending=4,
    )
    assert facility.registry.add(_double_payload, "test").ok
    name = qualified_widget_worker_name(_double_payload)
    with pytest.raises(TypeError):
        facility.add_worker_observer("not-callable")  # type: ignore[arg-type]
    tokens = [
        facility.add_worker_observer(lambda _record: None)
        for _ in range(MAX_WORKER_OBSERVERS)
    ]
    with pytest.raises(CommandError) as exhausted:
        facility.add_worker_observer(lambda _record: None)
    assert exhausted.value.code == "runtime.worker_observer_capacity_exhausted"
    assert exhausted.value.retry_safe
    for token in tokens:
        assert facility.remove_worker_observer(token)
    assert not facility.remove_worker_observer(tokens[0])
    assert not facility.remove_worker_observer(0)
    assert not facility.remove_worker_observer("nope")  # type: ignore[arg-type]

    with pytest.raises(TypeError):
        facility.submit(name, None, lambda _c: None, group=1)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        facility.submit(name, None, lambda _c: None, exclusive=1)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        facility.submit(name, None, lambda _c: None, name=1)  # type: ignore[arg-type]

    default = facility.submit(name, {"value": 1}, lambda _c: None)
    assert default.accepted
    snapshot = facility.snapshot(default.task_id)
    assert snapshot is not None
    assert snapshot.name == name, "display name defaults to the qualified name"

    truncated = facility.submit(
        name,
        {"value": 2},
        lambda _c: None,
        name="n" * 400,
        group="g" * 80,
    )
    assert truncated.accepted
    snapshot = facility.snapshot(truncated.task_id)
    assert snapshot is not None
    assert snapshot.name == "n" * 253 + "…"
    assert snapshot.group == "g" * 61 + "…"
    facility.close()


WORKER_EVENTS_CORPUS_PATH = (
    Path(__file__).resolve().parents[2]
    / "tests"
    / "workers"
    / "avui_worker_events_v1.json"
)

_WORKER_FUNCTION_ROLES = {
    "blocking": _blocking_payload,
    "double": _double_payload,
    "throwing": _throwing_payload,
}


def worker_event_corpus() -> dict[str, object]:
    return cast(
        dict[str, object],
        json.loads(WORKER_EVENTS_CORPUS_PATH.read_text(encoding="utf-8")),
    )


def replay_worker_event_case(case: dict[str, object]) -> list[str]:
    """Drive one corpus case against a fresh facility (RUN-049 corpus)."""

    _reset_blocker()
    clock = VirtualClock()
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    config = cast("dict[str, object]", case.get("config", {}))
    facility = WidgetWorkerFacility(
        queue,
        scheduler,
        max_workers=int(config.get("maxWorkers", 1)),  # type: ignore[arg-type]
        max_pending=int(config.get("maxPending", 4)),  # type: ignore[arg-type]
        completion_timeout_ms=int(  # type: ignore[arg-type]
            config.get("completionTimeoutMs", 30000)
        ),
    )
    for role, function in _WORKER_FUNCTION_ROLES.items():
        assert facility.registry.add(function, f"corpus-{role}").ok
    collected: list[WorkerLifecycleRecord] = []
    facility.add_worker_observer(collected.append)

    for step in cast("list[dict[str, object]]", case["steps"]):
        op = str(step["op"])
        if op == "submit":
            role = str(step["function"])
            submission = facility.submit(
                qualified_widget_worker_name(_WORKER_FUNCTION_ROLES[role]),
                step.get("payload"),
                lambda _completion: None,
                name=str(step["name"]),
                group=str(step.get("group", "")),
                exclusive=bool(step.get("exclusive", False)),
            )
            assert submission.accepted, f"case {case['name']}: submit rejected"
        elif op == "waitForState":
            task_id = int(step["taskId"])  # type: ignore[arg-type]
            expected = str(step["state"])
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                queue.drain(256)
                snapshot = facility.snapshot(task_id)
                assert snapshot is not None
                if snapshot.state.value == expected:
                    break
                time.sleep(0.001)
            else:
                raise AssertionError(
                    f"case {case['name']}: task {task_id} never reached "
                    f"state {expected!r}"
                )
        elif op == "cancel":
            assert facility.cancel(int(step["taskId"]))  # type: ignore[arg-type]
        elif op == "drain":
            queue.drain(256)
            queue.drain(256)
        elif op == "advance":
            clock.advance_ms(int(step["ms"]))  # type: ignore[arg-type]
        elif op == "runDue":
            scheduler.run_due()
        elif op == "releaseBlocker":
            _blocker_release.set()
        else:  # pragma: no cover - corpus grammar is closed
            raise AssertionError(f"unknown worker-event step op {op!r}")

    facility.close()
    return [canonical_worker_event(record) for record in collected]


def test_worker_event_corpus_grammar_is_closed() -> None:
    corpus = worker_event_corpus()
    assert corpus["schema"] == WORKER_EVENT_SCHEMA
    assert corpus["states"] == sorted(state.value for state in WorkerState)
    assert corpus["exceptionKinds"] == sorted(WORKER_EXCEPTION_KINDS)
    probe = WorkerLifecycleRecord(
        worker_id=1,
        name="grammar",
        group="probe",
        scope_kind="",
        scope_name="",
        prior_state=None,
        new_state=WorkerState.PENDING,
        exception_kind="",
    )
    assert corpus["recordKeys"] == sorted(worker_event_document(probe))
    assert corpus["functionRoles"] == sorted(_WORKER_FUNCTION_ROLES)
    for case in cast("list[dict[str, object]]", corpus["cases"]):
        assert case["expectedRecords"] != [], (
            f"case {case['name']} has no frozen record stream"
        )


def test_worker_event_cases_replay_to_frozen_record_streams() -> None:
    for case in cast("list[dict[str, object]]", worker_event_corpus()["cases"]):
        replayed = replay_worker_event_case(case)
        expected = cast("list[str]", case["expectedRecords"])
        assert replayed == expected, f"case {case['name']} diverged"
