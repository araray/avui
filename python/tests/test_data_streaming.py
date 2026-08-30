from __future__ import annotations

import pytest

from avui.data import (
    EventStreamAdapter,
    LatePolicy,
    LineStreamAdapter,
    RecordBuffer,
    StreamSequencerConfig,
    TokenStreamAdapter,
    is_gap_marker,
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
