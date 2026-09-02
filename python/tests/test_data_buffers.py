"""Bounded record identity, retention, and accounting contracts."""

from __future__ import annotations

import math

import pytest

from avui.data import (
    DEFAULT_RECORD_CAPACITY,
    EvictionPolicy,
    IngestResult,
    MAX_RECORD_CAPACITY,
    RecordBuffer,
    is_summary_marker,
)


def record(value: int) -> dict[str, int]:
    return {"n": value}


def test_default_bounds_and_validation_are_closed() -> None:
    buffer = RecordBuffer()
    assert buffer.capacity == DEFAULT_RECORD_CAPACITY == 10_000
    assert buffer.policy is EvictionPolicy.DROP_OLDEST
    assert buffer.empty and buffer.next_seq == 0

    with pytest.raises(ValueError, match="at least 1"):
        RecordBuffer(0)
    with pytest.raises(ValueError, match=str(MAX_RECORD_CAPACITY)):
        RecordBuffer(MAX_RECORD_CAPACITY + 1)
    with pytest.raises(TypeError, match="EvictionPolicy"):
        RecordBuffer(1, "drop-oldest")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="finite JSON"):
        buffer.ingest(math.inf)


def test_sequences_survive_drop_oldest_and_projections_are_isolated() -> None:
    buffer = RecordBuffer(3)
    assert buffer.ingest(record(0)) is IngestResult.APPENDED
    buffer.ingest(record(1))
    buffer.ingest(record(2))
    assert [item.seq for item in buffer.records] == [0, 1, 2]

    projected = buffer.at(1)
    assert isinstance(projected.record, dict)
    projected.record["n"] = 99
    assert buffer.at(1).record == {"n": 1}

    assert buffer.ingest(record(3)) is IngestResult.APPENDED_WITH_EVICTION
    assert [item.seq for item in buffer.records] == [1, 2, 3]
    assert buffer.find_by_seq(2) == 1
    assert not buffer.contains_seq(0)
    assert (buffer.dropped, buffer.ingested, buffer.next_seq) == (1, 4, 4)


def test_drop_newest_and_block_are_distinct_visible_outcomes() -> None:
    newest = RecordBuffer(2, EvictionPolicy.DROP_NEWEST)
    newest.ingest(record(0))
    newest.ingest(record(1))
    assert newest.ingest(record(2)) is IngestResult.REFUSED_FULL
    assert newest.dropped == 1 and newest.size == 2
    assert newest.back.record == {"n": 1}

    blocked = RecordBuffer(2, EvictionPolicy.BLOCK)
    blocked.ingest(record(0))
    blocked.ingest(record(1))
    assert blocked.ingest(record(2)) is IngestResult.WOULD_BLOCK
    assert blocked.dropped == 0 and blocked.next_seq == 2
    assert blocked.consume_oldest(1) == 1
    assert blocked.ingest(record(2)) is IngestResult.APPENDED
    assert blocked.back.record == {"n": 2}


def test_summarize_collapses_runs_and_keeps_marker_identity() -> None:
    buffer = RecordBuffer(4, EvictionPolicy.SUMMARIZE)
    for value in range(4):
        buffer.ingest(record(value))

    buffer.ingest(record(4))
    assert buffer.size == 4
    marker = buffer.front
    assert is_summary_marker(marker.record)
    assert marker.record == {
        "_summary": True,
        "count": 2,
        "text": "… 2 older rows",
    }
    assert buffer.at(1).record == {"n": 2}

    buffer.ingest(record(5))
    assert buffer.front.seq == marker.seq
    assert buffer.front.record == {
        "_summary": True,
        "count": 3,
        "text": "… 3 older rows",
    }
    assert (buffer.dropped, buffer.summarized) == (3, 3)

    hostile = RecordBuffer(3, EvictionPolicy.SUMMARIZE)
    hostile.ingest({"_summary": True, "text": "user record"})
    hostile.ingest(record(1))
    hostile.ingest(record(2))
    hostile.ingest(record(3))
    assert hostile.front.synthetic_summary
    assert hostile.front.record == {
        "_summary": True,
        "count": 2,
        "text": "… 2 older rows",
    }
    assert hostile.dropped == 2


def test_replace_clear_and_consume_keep_monotonic_sequence_domain() -> None:
    buffer = RecordBuffer(3)
    buffer.ingest(record(1))
    buffer.ingest(record(2))
    buffer.replace_at(0, record(9))
    assert buffer.front.seq == 0 and buffer.front.record == {"n": 9}
    assert buffer.consume_oldest(99) == 2
    assert buffer.clear() is False
    buffer.ingest(record(3))
    assert buffer.front.seq == 2
    assert buffer.clear() is True
    assert buffer.empty and buffer.next_seq == 3
