"""Bounded runtime queue parity and thread-safe wake behavior.

Bounded lanes with drop-oldest overload and coalescing (AVUI-PERF-007).

Bounded lanes with a closed-set overflow policy (AVUI-REL-016).
"""

from __future__ import annotations

import threading

from avui.runtime import (
    DRAIN_CYCLE_BUDGET,
    Lane,
    Message,
    PostResult,
    QueueOverflowDiagnostic,
    RuntimeQueue,
    lane_capacity,
)


def message(
    lane: Lane,
    tag: str,
    log: list[str],
    key: str = "",
    *,
    replace: bool = False,
) -> Message:
    return Message(
        lane,
        lambda: log.append(tag),
        coalesce_key=key,
        replace_on_coalesce=replace,
    )


def test_strict_lane_priority_and_fifo_order() -> None:
    queue = RuntimeQueue()
    log: list[str] = []
    for lane, tag in (
        (Lane.INTERNAL, "internal"),
        (Lane.TIMER, "timer"),
        (Lane.PROVIDER, "provider"),
        (Lane.INPUT, "input-a"),
        (Lane.INPUT, "input-b"),
        (Lane.LIFECYCLE, "lifecycle"),
    ):
        assert queue.post(message(lane, tag, log)) is PostResult.ACCEPTED
    assert queue.drain() == 6
    assert log == [
        "lifecycle",
        "input-a",
        "input-b",
        "provider",
        "timer",
        "internal",
    ]


def test_coalescing_and_latest_value_replacement() -> None:
    queue = RuntimeQueue()
    log: list[str] = []
    assert (
        queue.post(message(Lane.INPUT, "old", log, "resize:root", replace=True))
        is PostResult.ACCEPTED
    )
    assert (
        queue.post(message(Lane.INPUT, "latest", log, "resize:root", replace=True))
        is PostResult.COALESCED
    )
    assert (
        queue.post(message(Lane.INPUT, "other", log, "resize:other"))
        is PostResult.ACCEPTED
    )
    assert queue.drain() == 2
    assert log == ["latest", "other"]
    assert queue.counters(Lane.INPUT).coalesced == 1


def test_input_backpressure_and_provider_drop_oldest() -> None:
    queue = RuntimeQueue()
    log: list[str] = []
    for _ in range(lane_capacity(Lane.INPUT)):
        assert queue.post(message(Lane.INPUT, "input", log)) is PostResult.ACCEPTED
    assert queue.post(message(Lane.INPUT, "overflow", log)) is PostResult.REJECTED

    provider_capacity = lane_capacity(Lane.PROVIDER)
    for index in range(provider_capacity):
        assert (
            queue.post(message(Lane.PROVIDER, str(index), log, f"key:{index}"))
            is PostResult.ACCEPTED
        )
    assert (
        queue.post(message(Lane.PROVIDER, "new", log, "key:new")) is PostResult.ACCEPTED
    )
    assert queue.counters(Lane.PROVIDER).dropped == 1
    assert queue.depth(Lane.PROVIDER) == provider_capacity

    queue.discard_non_lifecycle()
    assert queue.total_depth == 0


def test_lifecycle_overflow_collapses_and_emergency_slot_is_reserved() -> None:
    queue = RuntimeQueue()
    log: list[str] = []
    diagnostics: list[QueueOverflowDiagnostic] = []

    def observe(diagnostic: QueueOverflowDiagnostic) -> None:
        assert queue.counters(Lane.LIFECYCLE).overflow_collapsed == 2
        diagnostics.append(diagnostic)

    observer = queue.add_overflow_observer(observe)
    capacity = lane_capacity(Lane.LIFECYCLE)
    for index in range(capacity):
        assert (
            queue.post(message(Lane.LIFECYCLE, str(index), log)) is PostResult.ACCEPTED
        )
    assert (
        queue.post(message(Lane.LIFECYCLE, "collapsed", log, "suspend"))
        is PostResult.OVERFLOW_COLLAPSED
    )
    assert (
        queue.post(message(Lane.LIFECYCLE, "collapsed-again", log, "suspend"))
        is PostResult.OVERFLOW_COLLAPSED
    )
    assert not diagnostics
    emergency = message(Lane.LIFECYCLE, "restore", log)
    emergency.emergency = True
    assert queue.post(emergency) is PostResult.ACCEPTED
    assert queue.drain() == capacity + 1
    assert log[-1] == "restore"
    assert queue.counters(Lane.LIFECYCLE).overflow_collapsed == 2
    assert diagnostics == [
        QueueOverflowDiagnostic(Lane.LIFECYCLE, "suspend", 2)
    ]
    assert queue.remove_overflow_observer(observer)


def test_fairness_caps_and_total_cycle_budget() -> None:
    queue = RuntimeQueue()
    log: list[str] = []
    for _ in range(64):
        queue.post(message(Lane.INPUT, "i", log))
    for _ in range(128):
        queue.post(message(Lane.PROVIDER, "p", log))
    for _ in range(32):
        queue.post(message(Lane.TIMER, "t", log))
    for _ in range(64):
        queue.post(message(Lane.INTERNAL, "n", log))
    assert queue.drain() == DRAIN_CYCLE_BUDGET
    assert queue.total_depth == 32
    assert log.count("i") == 64
    assert log.count("p") == 128
    assert log.count("t") == 32


def test_shutdown_admission_preempts_and_rejects_lower_lanes() -> None:
    queue = RuntimeQueue()
    log: list[str] = []
    assert queue.post(message(Lane.INPUT, "stale", log)) is PostResult.ACCEPTED

    def stop() -> None:
        log.append("stop")
        queue.set_shutdown_admission(True)

    assert queue.post(Message(Lane.LIFECYCLE, stop)) is PostResult.ACCEPTED
    assert queue.drain() == 1
    assert log == ["stop"]
    assert queue.post(message(Lane.INTERNAL, "late", log)) is PostResult.REJECTED
    assert queue.discard_non_lifecycle() == 1


def test_external_sequence_domain_and_coalesced_posts_do_not_consume_it() -> None:
    sequence = 100

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    queue = RuntimeQueue(next_sequence)
    log: list[str] = []
    first = message(Lane.INTERNAL, "first", log)
    assert queue.post(first) is PostResult.ACCEPTED
    assert first.sequence == 101
    keyed = message(Lane.INTERNAL, "a", log, "same")
    assert queue.post(keyed) is PostResult.ACCEPTED
    assert queue.post(message(Lane.INTERNAL, "b", log, "same")) is PostResult.COALESCED
    assert sequence == 102


# Covers AVUI-RUN-034: posts from concurrent worker contexts are all
# accepted and wake the owner; sequence numbers order acceptance and
# preemption follows the lane policy (see the tests above).
def test_worker_posts_are_safe_and_wake_the_owner() -> None:
    queue = RuntimeQueue()
    log: list[int] = []
    wake_count = 0
    wake_lock = threading.Lock()

    def wake() -> None:
        nonlocal wake_count
        with wake_lock:
            wake_count += 1

    queue.set_waker(wake)

    def post_range(start: int) -> None:
        for value in range(start, start + 50):

            def append_value(item: int = value) -> None:
                log.append(item)

            assert (
                queue.post(Message(Lane.PROVIDER, append_value)) is PostResult.ACCEPTED
            )

    workers = [
        threading.Thread(target=post_range, args=(start,))
        for start in (0, 50, 100, 150)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    while queue.total_depth:
        queue.drain()
    assert sorted(log) == list(range(200))
    assert wake_count == 200
