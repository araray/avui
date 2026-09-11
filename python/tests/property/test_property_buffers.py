"""Property tests for bounded record buffers: eviction, sequence, accounting.

Covers AVUI-TEST-003 / PY-030 property portion for buffer/eviction/sequence
domains. Seeds, bounds, and replay instructions: see ``_harness``.
"""

from __future__ import annotations

from _harness import (
    Integers,
    JsonValue,
    Lists,
    SampledFrom,
    Tuples,
    for_all,
)

from avui.data import (
    EvictionPolicy,
    IngestResult,
    RecordBuffer,
    is_summary_marker,
)

CAPACITY = Integers(1, 6)
POLICY = SampledFrom(
    (
        EvictionPolicy.DROP_OLDEST,
        EvictionPolicy.DROP_NEWEST,
        EvictionPolicy.BLOCK,
        EvictionPolicy.SUMMARIZE,
    )
)

_INGEST = 0
_CONSUME = 1
_CLEAR = 2

OPS = Lists(
    Tuples(
        SampledFrom((_INGEST, _CONSUME, _CLEAR)),
        Integers(0, 4),
        JsonValue(max_depth=1, max_size=2),
    ),
    0,
    24,
)


def test_buffer_invariants_under_random_operation_sequences() -> None:
    """Boundedness, sequence monotonicity, and accounting hold under load.

    The test keeps an explicit operational model of the expected counters
    and sequence layout and compares it against the buffer after every
    operation, covering all four eviction policies including SUMMARIZE
    markers and the capacity-1 SUMMARIZE fallback to drop-oldest.
    """

    def check(case: tuple[int, EvictionPolicy, list]) -> None:
        capacity, policy, ops = case
        buffer = RecordBuffer(capacity=capacity, policy=policy)
        ingested = 0
        appended = 0
        blocked = 0
        consumed = 0
        cleared = 0
        model_dropped = 0
        model_summarized = 0
        evictions = 0
        for kind, count, payload in ops:
            if kind == _INGEST:
                ingested += 1
                full = buffer.size == capacity
                summarizing = (
                    policy is EvictionPolicy.SUMMARIZE and full and capacity >= 2
                )
                front_is_marker = (
                    buffer.records[0].synthetic_summary if buffer.size else False
                )
                result = buffer.ingest(payload)
                if policy is EvictionPolicy.DROP_NEWEST and full:
                    assert result is IngestResult.REFUSED_FULL
                    model_dropped += 1
                elif policy is EvictionPolicy.BLOCK and full:
                    assert result is IngestResult.WOULD_BLOCK
                    blocked += 1
                else:
                    assert result in {
                        IngestResult.APPENDED,
                        IngestResult.APPENDED_WITH_EVICTION,
                    }
                    if full:
                        evictions += 1
                        if summarizing:
                            model_dropped += 2 if not front_is_marker else 1
                            model_summarized += 2 if not front_is_marker else 1
                        else:
                            model_dropped += 1
                    appended += 1
            elif kind == _CONSUME:
                consumed += buffer.consume_oldest(count)
            else:
                assert kind == _CLEAR
                cleared += buffer.size
                buffer.clear()

            assert buffer.size <= capacity
            assert buffer.ingested == ingested
            assert buffer.next_seq == appended
            assert buffer.dropped == model_dropped, (
                policy,
                capacity,
                model_dropped,
                buffer.dropped,
            )
            assert buffer.summarized == model_summarized
            assert buffer.size == appended - consumed - cleared - evictions
            records = buffer.records
            sequences = [record.seq for record in records]
            assert sequences == sorted(set(sequences)), sequences
            has_marker = any(record.synthetic_summary for record in records)
            if not has_marker:
                assert sequences == list(range(appended - len(records), appended))
            assert all(
                is_summary_marker(record.record) or not record.synthetic_summary
                for record in records
            )
            if has_marker:
                assert policy is EvictionPolicy.SUMMARIZE and capacity >= 2
            for record in records:
                found = buffer.find_by_seq(record.seq)
                assert found is not None and records[found].seq == record.seq
            assert not buffer.contains_seq(appended + 10_000)

    for_all(
        Tuples(CAPACITY, POLICY, OPS),
        check,
        label="buffers/invariants under load",
        max_cases=384,
    )

    for_all(
        Tuples(CAPACITY, POLICY, OPS),
        check,
        label="buffers/invariants under load",
        max_cases=384,
    )


def test_drop_newest_refusal_preserves_front() -> None:
    """A saturated DROP_NEWEST buffer refuses without touching existing data."""

    def check(case: tuple[int, list]) -> None:
        capacity, payloads = case
        buffer = RecordBuffer(capacity=capacity, policy=EvictionPolicy.DROP_NEWEST)
        for payload in payloads[:capacity]:
            assert buffer.ingest(payload) is IngestResult.APPENDED
        snapshot = buffer.records
        front_seq = buffer.front.seq if buffer.size else None
        refusals = 0
        for payload in payloads[capacity:]:
            assert buffer.ingest(payload) is IngestResult.REFUSED_FULL
            refusals += 1
            if front_seq is not None:
                assert buffer.front.seq == front_seq
            assert buffer.records == snapshot
            assert buffer.dropped == refusals

    for_all(
        Tuples(CAPACITY, Lists(JsonValue(max_depth=1, max_size=1), 0, 12)),
        check,
        label="buffers/drop-newest refusal",
    )


def test_find_by_seq_is_exact_membership() -> None:
    """Sequence lookup is exact for present, absent, and stale sequences."""

    def check(case: tuple[int, EvictionPolicy, list[int]]) -> None:
        capacity, policy, queries = case
        buffer = RecordBuffer(capacity=capacity, policy=policy)
        for index in range(capacity * 2):
            buffer.ingest({"index": index})
        sequences = {record.seq for record in buffer.records}
        for query in queries:
            found = buffer.find_by_seq(query)
            if query in sequences:
                assert found is not None
                assert buffer.at(found).seq == query
                assert buffer.contains_seq(query)
            else:
                assert found is None
                assert not buffer.contains_seq(query)

    for_all(
        Tuples(CAPACITY, POLICY, Lists(Integers(0, 24), 0, 8)),
        check,
        label="buffers/sequence lookup",
    )


def test_consume_oldest_is_bounded_by_size() -> None:
    """Consuming more than present removes everything and reports the count."""

    def check(case: tuple[int, EvictionPolicy, list, int]) -> None:
        capacity, policy, payloads, count = case
        buffer = RecordBuffer(capacity=capacity, policy=policy)
        for payload in payloads:
            buffer.ingest(payload)
        expected_removed = min(count, buffer.size)
        assert buffer.consume_oldest(count) == expected_removed
        assert buffer.size == len(payloads) - expected_removed if len(
            payloads
        ) <= capacity else buffer.size <= capacity

    gen = Tuples(
        CAPACITY, POLICY, Lists(JsonValue(max_depth=0), 0, 12), Integers(0, 16)
    )
    for_all(gen, check, label="buffers/consume bound")
