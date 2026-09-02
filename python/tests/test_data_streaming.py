from __future__ import annotations

import pytest

from avui import ArgumentError, LifecycleError
from avui.data import (
    EvictionPolicy,
    EventStreamAdapter,
    LatePolicy,
    LineStreamAdapter,
    RecordBuffer,
    StreamSequencer,
    StreamSequencerConfig,
    TokenStreamAdapter,
    is_gap_marker,
    make_gap_marker,
    streaming_buffer,
)


def test_line_adapter_decodes_split_utf8_and_strips_split_osc() -> None:
    adapter = LineStreamAdapter(RecordBuffer(8))
    euro = "€".encode()
    assert adapter.feed(b"first\npartial-" + euro[:2]) == 1
    assert adapter.feed(euro[2:] + b"\x1b]8;;https://bad") == 0
    assert adapter.feed(b"\x07safe\n") == 1
    adapter.finish()
    assert [item.record for item in adapter.buffer.records] == [
        {"line": "first"},
        {"line": "partial-€safe"},
    ]


def test_token_adapter_batches_by_time_byte_cap_and_explicit_due_flush() -> None:
    with pytest.raises(ValueError):
        TokenStreamAdapter(RecordBuffer(4), frame_ms=0)
    adapter = TokenStreamAdapter(RecordBuffer(4), frame_ms=33)
    adapter.feed("hel", 100)
    adapter.feed("lo", 110)
    assert not adapter.flush_due(132)
    assert adapter.flush_due(133)
    assert adapter.buffer.back.record == {"text": "hello"}
    adapter.feed("x" * TokenStreamAdapter.BATCH_BYTES, 200)
    assert adapter.batches == 2


def test_event_adapter_marks_gaps_and_counts_late_records() -> None:
    adapter = EventStreamAdapter(RecordBuffer(8), "seq")
    adapter.feed_event({"seq": 1, "text": "a"})
    adapter.feed_event({"seq": 4, "text": "d"})
    adapter.feed_event({"seq": 2, "text": "late"})
    records = [item.record for item in adapter.buffer.records]
    assert is_gap_marker(records[1])
    assert records[1] == {"_gap": True, "from": 2, "to": 3, "missing": 2}
    assert adapter.sequencer.gaps == 1
    assert adapter.sequencer.missing == 2
    assert adapter.sequencer.late == 1

    dropping = EventStreamAdapter(
        RecordBuffer(8),
        "seq",
        StreamSequencerConfig(
            policy=LatePolicy.DROP_LATE,
            gap_markers=False,
        ),
    )
    dropping.feed_event({"seq": 1})
    dropping.feed_event({"seq": 3})
    dropping.feed_event({"seq": 2})
    assert [item.record for item in dropping.buffer.records] == [
        {"seq": 1},
        {"seq": 3},
    ]
    assert dropping.sequencer.gaps == 1
    assert dropping.sequencer.late_dropped == 1


def test_reorder_window_is_bounded_and_drains_with_gap_marker() -> None:
    adapter = EventStreamAdapter(
        RecordBuffer(8),
        "seq",
        StreamSequencerConfig(
            policy=LatePolicy.REORDER_WINDOW,
            reorder_window=2,
        ),
    )
    adapter.feed_event({"seq": 10})
    adapter.feed_event({"seq": 12})
    adapter.feed_event({"seq": 13})
    records = [item.record for item in adapter.buffer.records]
    assert records[0] == {"seq": 10}
    assert is_gap_marker(records[1])
    assert records[2:] == [{"seq": 12}, {"seq": 13}]


def test_stream_sequence_domain_is_uint64_and_does_not_wrap() -> None:
    maximum = 2**64 - 1
    sequencer = StreamSequencer()
    assert sequencer.observe(maximum, {"seq": maximum}) == [{"seq": maximum}]
    assert sequencer.observe(0, {"seq": 0}) == [{"seq": 0}]
    assert sequencer.late == 1
    assert make_gap_marker(maximum, maximum)["missing"] == 1

    with pytest.raises(ArgumentError) as overflow:
        sequencer.observe(2**64, {"seq": 2**64})
    assert overflow.value.context == {
        "maximum": maximum,
        "minimum": 0,
        "parameter": "sequence",
        "source": "avui.data.StreamSequencer.observe",
    }
    with pytest.raises(ArgumentError) as full_domain:
        make_gap_marker(0, maximum)
    assert full_domain.value.context == {
        "maximum_missing": maximum,
        "parameter": "to_sequence",
        "source": "avui.data.make_gap_marker",
    }


def test_reorder_window_counts_duplicate_ahead_records_as_dropped() -> None:
    sequencer = StreamSequencer(
        StreamSequencerConfig(
            policy=LatePolicy.REORDER_WINDOW,
            reorder_window=4,
        )
    )
    assert sequencer.observe(1, {"seq": 1}) == [{"seq": 1}]
    assert sequencer.observe(3, {"seq": 3, "value": "first"}) == []
    assert sequencer.observe(3, {"seq": 3, "value": "duplicate"}) == []
    assert sequencer.late == 1
    assert sequencer.late_dropped == 1
    assert sequencer.observe(2, {"seq": 2}) == [
        {"seq": 2},
        {"seq": 3, "value": "first"},
    ]


def test_sequencer_records_are_owned_structurally_bounded_and_finish_is_final() -> None:
    sequencer = StreamSequencer(StreamSequencerConfig(max_record_bytes=64))
    original = {"nested": [1]}
    emitted = sequencer.observe(1, original)
    original["nested"].append(2)
    assert emitted == [{"nested": [1]}]

    cycle: dict[str, object] = {}
    cycle["self"] = cycle
    with pytest.raises(ArgumentError, match="cycles"):
        sequencer.observe(2, cycle)
    with pytest.raises(ArgumentError) as oversized:
        sequencer.observe(2, {"payload": "x" * 64})
    assert oversized.value.context["maximum_bytes"] == 64

    assert sequencer.finish() == []
    assert sequencer.finish() == []
    with pytest.raises(LifecycleError) as closed:
        sequencer.observe(2, {"seq": 2})
    assert closed.value.code == "runtime.streaming_adapter_closed"


def test_line_adapter_bounds_oversized_lines_and_recovers_at_newline() -> None:
    adapter = LineStreamAdapter(RecordBuffer(4))
    oversized = "€" * (LineStreamAdapter.MAX_RECORD_BYTES // 3 + 1)
    assert adapter.feed(oversized + "\nok\n") == 2
    records = [item.record for item in adapter.buffer.records]
    assert records[0]["_truncated"] is True
    assert len(records[0]["line"].encode("utf-8")) <= adapter.MAX_RECORD_BYTES
    assert records[1] == {"line": "ok"}
    assert adapter.malformed == 1
    assert adapter.truncated == 1

    adapter.finish()
    adapter.finish()
    with pytest.raises(LifecycleError):
        adapter.feed("after finish")


def test_token_adapter_enforces_real_byte_batches_and_sanitizes_controls() -> None:
    adapter = TokenStreamAdapter(RecordBuffer(16), frame_ms=60_000)
    text = "€" * 3_000
    adapter.feed(text, 0)
    adapter.finish(0)
    batches = [item.record["text"] for item in adapter.buffer.records]
    assert "".join(batches) == text
    assert all(len(batch.encode("utf-8")) <= adapter.BATCH_BYTES for batch in batches)

    sanitized = TokenStreamAdapter(RecordBuffer(4), frame_ms=60_000)
    sanitized.feed("safe\x1b]", 1)
    sanitized.feed("52;c;hidden", 2)
    sanitized.feed("\x07end", 3)
    sanitized.finish(3)
    assert sanitized.buffer.front.record == {"text": "safeend"}


def test_token_adapter_rejects_clock_regression_before_mutation() -> None:
    adapter = TokenStreamAdapter(RecordBuffer(4), frame_ms=33)
    adapter.feed("first", 10)
    with pytest.raises(ArgumentError) as regression:
        adapter.feed("lost", 9)
    assert regression.value.context == {
        "minimum": 10,
        "parameter": "now_ms",
        "source": "avui.data.TokenStreamAdapter.feed",
    }
    adapter.finish(10)
    assert adapter.buffer.front.record == {"text": "first"}


def test_event_adapter_counts_bounded_malformed_input_and_owns_records() -> None:
    adapter = EventStreamAdapter(
        RecordBuffer(4),
        sequencer_config=StreamSequencerConfig(max_record_bytes=64),
    )
    original = {"value": [1]}
    adapter.feed_event(original)
    original["value"].append(2)

    cycle: dict[str, object] = {}
    cycle["self"] = cycle
    adapter.feed_event(cycle)
    adapter.feed_event({"payload": "x" * 64})
    assert adapter.malformed == 2
    assert adapter.buffer.front.record == {"value": [1]}

    adapter.finish()
    adapter.finish()
    with pytest.raises(LifecycleError):
        adapter.feed_event({"value": 2})


def test_streaming_adapters_reject_non_backpressuring_block_buffers() -> None:
    blocked = RecordBuffer(1, EvictionPolicy.BLOCK)
    for factory in (
        LineStreamAdapter,
        TokenStreamAdapter,
        EventStreamAdapter,
    ):
        with pytest.raises(ArgumentError) as failure:
            factory(blocked)
        assert failure.value.context["policy"] == "block"
    with pytest.raises(ArgumentError) as capacity:
        streaming_buffer(0)
    assert capacity.value.context["parameter"] == "capacity"
