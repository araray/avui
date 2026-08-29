"""Per-binding queue modes, overflow, and exact accounting."""

from __future__ import annotations

import pytest

from avui.data import (
    BindingOverflow,
    BindingPush,
    BindingQueue,
    BindingQueueConfig,
    Sample,
    SampleQuality,
    UpdateMode,
)


def envelope(sequence: int) -> Sample:
    return Sample(
        {"seq": sequence},
        timestamp_ms=sequence * 10,
        wall_timestamp_ms=1000 + sequence,
        sequence=sequence,
        source_id="avui://app/test/provider/feed",
        quality=SampleQuality.DEGRADED,
        metadata={"origin": sequence},
    )


def test_latest_value_is_bounded_scalar_default() -> None:
    queue = BindingQueue()
    assert queue.config.depth == 64
    assert queue.config.overflow is BindingOverflow.COALESCE_LATEST
    assert queue.config.mode is UpdateMode.LATEST_VALUE
    assert queue.push(envelope(1)) is BindingPush.QUEUED
    assert queue.push(envelope(2)) is BindingPush.COALESCED
    assert queue.push(envelope(3)) is BindingPush.COALESCED
    selected = queue.pop()
    assert selected is not None and selected.sequence == 3
    assert queue.pop() is None
    assert queue.counters.coalesced == 2
    assert queue.counters.delivered == 1


def test_drop_oldest_retains_newest_depth_and_counts_every_loss() -> None:
    queue = BindingQueue(
        BindingQueueConfig(
            depth=3,
            mode=UpdateMode.EVERY_SAMPLE,
            overflow=BindingOverflow.DROP_OLDEST,
        )
    )
    results = [queue.push(envelope(index)) for index in range(5)]
    assert results[-2:] == [
        BindingPush.DROPPED_OLDEST,
        BindingPush.DROPPED_OLDEST,
    ]
    assert queue.size == 3
    assert queue.counters.dropped_oldest == 2
    selected = [queue.pop() for _ in range(3)]
    assert all(sample is not None for sample in selected)
    assert [sample.sequence for sample in selected if sample is not None] == [2, 3, 4]


def test_pause_upstream_refuses_without_mutating_pending_queue() -> None:
    queue = BindingQueue(
        BindingQueueConfig(
            depth=2,
            mode=UpdateMode.EVERY_SAMPLE,
            overflow=BindingOverflow.PAUSE_UPSTREAM,
        )
    )
    assert queue.push(envelope(0)) is BindingPush.QUEUED
    assert queue.push(envelope(1)) is BindingPush.QUEUED
    assert queue.push(envelope(2)) is BindingPush.PAUSE_REQUESTED
    assert queue.size == 2 and queue.counters.pause_requests == 1
    assert queue.pop() is not None
    assert queue.push(envelope(2)) is BindingPush.QUEUED


def test_sample_every_n_selects_one_based_nth_envelopes() -> None:
    queue = BindingQueue(
        BindingQueueConfig(
            mode=UpdateMode.SAMPLE_EVERY_N,
            sample_n=3,
            overflow=BindingOverflow.DROP_OLDEST,
        )
    )
    for index in range(7):
        queue.push(envelope(index))
    assert queue.size == 2
    assert queue.counters.skipped_samples == 5
    first = queue.pop()
    second = queue.pop()
    assert first is not None and first.sequence == 2
    assert second is not None and second.sequence == 5


def test_window_aggregates_values_and_preserves_first_envelope_facts() -> None:
    queue = BindingQueue(
        BindingQueueConfig(
            depth=10,
            mode=UpdateMode.WINDOW,
            window=4,
            overflow=BindingOverflow.DROP_OLDEST,
        )
    )
    for index in range(9):
        queue.push(envelope(index))
    first = queue.pop()
    second = queue.pop()
    third = queue.pop()
    assert first is not None and first.value == [
        {"seq": 0},
        {"seq": 1},
        {"seq": 2},
        {"seq": 3},
    ]
    assert first.sequence == 0 and first.timestamp_ms == 0
    assert first.wall_timestamp_ms == 1000
    assert first.quality is SampleQuality.DEGRADED
    assert first.metadata == {"origin": 0}
    assert second is not None and len(second.value) == 4
    assert third is not None and third.value == [{"seq": 8}]
    assert queue.pop() is None and queue.counters.delivered == 3


def test_flood_stays_bounded_with_exact_queue_accounting() -> None:
    queue = BindingQueue(
        BindingQueueConfig(
            mode=UpdateMode.EVERY_SAMPLE,
            overflow=BindingOverflow.DROP_OLDEST,
        )
    )
    delivered = 0
    flood = 100_000
    for index in range(flood):
        queue.push(envelope(index))
        if index % 97 == 0:
            while queue.pop() is not None:
                delivered += 1
    remaining = 0
    while queue.pop() is not None:
        remaining += 1
    assert queue.counters.pushed == flood
    assert queue.counters.dropped_oldest + delivered + remaining == flood
    assert queue.counters.dropped_oldest > 0


def test_configuration_and_push_types_are_closed() -> None:
    with pytest.raises(ValueError, match="depth"):
        BindingQueueConfig(depth=0)
    with pytest.raises(ValueError, match="sample_n"):
        BindingQueueConfig(sample_n=0)
    with pytest.raises(ValueError, match="window"):
        BindingQueueConfig(window=0)
    with pytest.raises(TypeError, match="Sample"):
        BindingQueue().push(object())  # type: ignore[arg-type]
