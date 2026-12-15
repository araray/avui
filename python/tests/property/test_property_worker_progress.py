"""Property tests for worker scalar progress and per-call deadlines.

Covers the AVUI-RUN-051/052 property portion: latest-value
coalescing holds for arbitrary report sequences, and the cooperative
per-call deadline fires exactly at its virtual-clock boundary for
arbitrary bounds. Seeds, bounds, and replay instructions: see
``_harness``.
"""

from __future__ import annotations

import time
from threading import Event

from _harness import (
    Integers,
    Lists,
    OneOf,
    SampledFrom,
    Tuples,
    for_all,
)

from avui.runtime import (
    MAX_WORKER_DEADLINE_MS,
    RuntimeQueue,
    Scheduler,
    VirtualClock,
    WidgetWorkerCompletion,
    WidgetWorkerErrorCode,
    WidgetWorkerFacility,
    WorkerProgressCounters,
    WorkerProgressRecord,
    WorkerState,
    current_worker,
    qualified_widget_worker_name,
)

_REPORTS: list[tuple[int, int | None]] = []
_REPORTED_DONE = Event()

_PROBE_STARTED = Event()
_PROBE_RELEASE = Event()
_PROBE_FINISHED = Event()


def _reset_probe_gates() -> None:
    _PROBE_STARTED.clear()
    _PROBE_RELEASE.clear()
    _PROBE_FINISHED.clear()


def _scripted_progress(_payload: object) -> object:
    """Report every scripted scalar pair, then finish."""

    context = current_worker()
    for completed, total in _REPORTS:
        context.progress(completed, total)
    _REPORTED_DONE.set()
    return {"reports": len(_REPORTS)}


def _deadline_probe_payload(_payload: object) -> object:
    """Park until the cooperative cancellation probe observes the deadline."""

    context = current_worker()
    _PROBE_STARTED.set()
    deadline = time.monotonic() + 5
    while not context.cancel_requested:
        if _PROBE_RELEASE.wait(0.005) or time.monotonic() >= deadline:
            break
    _PROBE_FINISHED.set()
    return {"value": 1}


def test_progress_reports_coalesce_to_latest_value() -> None:
    """One emitted record carries the last reported pair, whatever the script.

    For every generated report sequence the facility must end with
    exactly one emitted PROVIDER record whose scalar pair is the last
    one reported, one coalesced count per swallowed earlier report, and a
    clean completion. Reporting never raises inside the worker.
    """

    def check(pairs: list[tuple[int, int | None]]) -> None:
        clock = VirtualClock()
        queue = RuntimeQueue()
        scheduler = Scheduler(clock, queue)
        facility = WidgetWorkerFacility(
            queue,
            scheduler,
            max_workers=1,
            max_pending=2,
            completion_timeout_ms=25_000,
        )
        assert facility.registry.add(_scripted_progress, "test").ok
        records: list[WorkerProgressRecord] = []
        facility.add_progress_observer(records.append)
        completions: list[WidgetWorkerCompletion] = []
        _REPORTS[:] = pairs
        _REPORTED_DONE.clear()
        submission = facility.submit(
            qualified_widget_worker_name(_scripted_progress),
            None,
            completions.append,
        )
        assert submission.accepted
        assert _REPORTED_DONE.wait(5)

        deadline = time.monotonic() + 5
        while not completions and time.monotonic() < deadline:
            queue.drain()
        assert len(completions) == 1 and completions[0].ok
        assert completions[0].result == {"reports": len(pairs)}
        assert facility.progress_counters == WorkerProgressCounters(
            reported=len(pairs),
            emitted=1,
            coalesced=len(pairs) - 1,
            rejected=0,
            observer_failures=0,
        )
        assert len(records) == 1
        last_completed, last_total = pairs[-1]
        assert records[0].worker_id == submission.task_id
        assert records[0].completed == last_completed
        assert records[0].total == last_total
        facility.close()

    gen = Lists(
        Tuples(Integers(0, 4096), OneOf(Integers(1, 4096), SampledFrom((None,)))),
        1,
        9,
    )
    for_all(
        gen,
        check,
        label="worker progress/latest value coalescing",
        max_cases=96,
    )


def test_worker_deadline_fires_at_the_virtual_boundary() -> None:
    """The deadline fires exactly at its bound and never one tick early.

    For every generated bound the call stays RUNNING one virtual
    millisecond before expiry, the timer fires on the last tick, the
    awaiter receives the typed deadline error, the cooperative cancel is
    observable, and the late completion is discarded after release.
    """

    def check(deadline_ms: int) -> None:
        _reset_probe_gates()
        clock = VirtualClock()
        queue = RuntimeQueue()
        scheduler = Scheduler(clock, queue)
        facility = WidgetWorkerFacility(
            queue,
            scheduler,
            max_workers=1,
            max_pending=2,
        )
        assert facility.registry.add(_deadline_probe_payload, "test").ok
        completions: list[WidgetWorkerCompletion] = []
        submission = facility.submit(
            qualified_widget_worker_name(_deadline_probe_payload),
            None,
            completions.append,
            deadline_ms=deadline_ms,
        )
        assert submission.accepted
        assert _PROBE_STARTED.wait(5)

        clock.advance_ms(deadline_ms - 1)
        assert scheduler.run_due() == 0
        assert facility.snapshot(submission.task_id).state is WorkerState.RUNNING
        clock.advance_ms(1)
        assert scheduler.run_due() == 1
        queue.drain()
        queue.drain()
        assert len(completions) == 1
        assert completions[0].error is WidgetWorkerErrorCode.DEADLINE_EXCEEDED
        assert facility.cancel_requested(submission.task_id) is True
        assert facility.counters.timed_out == 1

        _PROBE_RELEASE.set()
        assert _PROBE_FINISHED.wait(5)
        queue.drain()
        assert len(completions) == 1, "late completion is discarded"
        assert facility.counters.late_discarded == 1
        facility.close()

    for_all(
        Integers(1, MAX_WORKER_DEADLINE_MS),
        check,
        label="worker progress/deadline boundary",
        max_cases=64,
    )
