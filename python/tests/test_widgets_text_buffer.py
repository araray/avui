from __future__ import annotations

from collections.abc import Collection, Iterator
from dataclasses import FrozenInstanceError

import pytest

from avui.errors import ArgumentError, LifecycleError
from avui.text import Utf8Decoder, grapheme_count
import avui.widgets.text_buffer as text_buffer_module
from avui.widgets import (
    TEXT_LINE_TRUNCATED,
    TextAlign,
    TextBuffer,
    TextBufferChange,
    TextBufferChangeKind,
    TextBufferConfig,
    TextBufferPoint,
    TextLine,
    TextWrap,
    TextWrapCache,
)


def test_incremental_utf8_nul_and_finish_have_exact_visible_accounting() -> None:
    buffer = TextBuffer()
    emoji = "🙂".encode()
    buffer.append_bytes(emoji[:2])
    assert buffer.empty
    assert buffer.replacement_codepoints == 0

    buffer.append_bytes(emoji[2:])
    assert buffer.plain_line(0) == "🙂"
    assert buffer.replacement_codepoints == 0

    buffer.append_bytes(b"\0\xe2\x82")
    assert buffer.plain_line(0) == "🙂�"
    assert buffer.nul_codepoints == 1
    assert buffer.replacement_codepoints == 1
    buffer.finish_stream()
    buffer.finish_stream()
    assert buffer.plain_line(0) == "🙂��"
    assert buffer.replacement_codepoints == 2

    buffer.append_bytes(b"\xc0\xaf")
    assert buffer.plain_line(0).endswith("����")
    assert buffer.replacement_codepoints == 4


def test_one_large_input_call_is_incrementally_decoded_in_bounded_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    feed_sizes: list[int] = []
    original_feed = Utf8Decoder.feed

    def tracked_feed(decoder: Utf8Decoder, data: bytes) -> str:
        feed_sizes.append(len(data))
        return original_feed(decoder, data)

    monkeypatch.setattr(Utf8Decoder, "feed", tracked_feed)
    source = b"a" * (64 * 1024 - 1) + "🙂".encode() + b"tail"
    buffer = TextBuffer(TextBufferConfig(max_line_bytes=128 * 1024))
    buffer.append_bytes(source)
    assert buffer.plain_line(0) == source.decode()
    assert len(feed_sizes) > 1
    assert max(feed_sizes) <= 64 * 1024

    feed_sizes.clear()
    buffer.set_text("🙂" * 10_000)
    assert buffer.plain_line(0) == "🙂" * 10_000
    assert len(feed_sizes) > 1
    assert max(feed_sizes) <= 4 * 4096


def test_cr_lf_and_chunk_split_crlf_create_exact_line_boundaries() -> None:
    buffer = TextBuffer()
    buffer.append_bytes("one\r")
    buffer.append_bytes("\ntwo\nthree\rfour")
    assert buffer.size == 4
    assert [buffer.plain_line(index) for index in range(buffer.size)] == [
        "one",
        "two",
        "three",
        "four",
    ]
    assert buffer.text == "one\ntwo\nthree\nfour"


def test_overlong_line_hard_truncates_once_at_a_grapheme_boundary() -> None:
    buffer = TextBuffer(TextBufferConfig(max_line_bytes=32))
    buffer.append_bytes("á" * 100)
    line = buffer.line(0)
    assert line.truncated
    assert len(line.bytes.encode()) <= 32
    assert line.bytes.endswith(TEXT_LINE_TRUNCATED)
    assert line.bytes.removesuffix(TEXT_LINE_TRUNCATED) == "á" * 4
    assert buffer.truncated_lines == 1

    revision = line.revision
    buffer.append_bytes("ignored")
    assert buffer.truncated_lines == 1
    assert buffer.line(0).revision == revision
    assert "ignored" not in buffer.plain_line(0)


def test_retention_and_explicit_consumption_preserve_stable_line_ids() -> None:
    buffer = TextBuffer(TextBufferConfig(max_lines=3))
    buffer.set_text("zero\none\ntwo")
    one = buffer.line(1).id
    two = buffer.line(2).id
    changes: list[TextBufferChange] = []
    buffer.add_observer(changes.append)

    buffer.append_bytes("\nthree")
    assert buffer.size == 3
    assert [buffer.line(index).id for index in range(2)] == [one, two]
    assert buffer.plain_line(2) == "three"
    assert buffer.dropped_lines == 1
    eviction = next(
        change
        for change in changes
        if change.kind is TextBufferChangeKind.LINES_EVICTED
    )
    assert eviction.line_id < one
    assert eviction.count == 1

    changes.clear()
    assert buffer.consume_front_lines(1) == 1
    assert buffer.line(0).id == two
    assert changes == [
        TextBufferChange(TextBufferChangeKind.LINES_EVICTED, one, 0, 1)
    ]
    assert buffer.consume_front_lines(99) == 1
    assert buffer.consume_front_lines(1) == 0
    assert buffer.size == 1


def test_observers_detach_and_notification_snapshots_are_stable() -> None:
    buffer = TextBuffer()
    kinds: list[TextBufferChangeKind] = []
    second_calls = 0
    second_id = 0

    def first(change: TextBufferChange) -> None:
        kinds.append(change.kind)
        if second_id:
            buffer.remove_observer(second_id)

    def second(_change: TextBufferChange) -> None:
        nonlocal second_calls
        second_calls += 1

    first_id = buffer.add_observer(first)
    second_id = buffer.add_observer(second)
    buffer.append_bytes("a\nb")
    assert kinds == [
        TextBufferChangeKind.LINE_MUTATED,
        TextBufferChangeKind.LINE_APPENDED,
        TextBufferChangeKind.LINE_MUTATED,
    ]
    assert second_calls == 1
    assert buffer.remove_observer(first_id)
    assert not buffer.remove_observer(first_id)
    assert buffer.observer_count == 0


# Covers AVUI-TXT-012: word wrap breaks at whitespace/cluster boundaries.
def test_wrap_none_char_and_word_are_grapheme_and_cell_safe() -> None:
    line = TextLine(7, 1, "ab🙂 cd")
    cache = TextWrapCache()

    cache.set_layout(TextWrap.NONE, 4)
    none = cache.rows(line, line.bytes)
    assert tuple(row.text for row in none) == (line.bytes,)
    assert (none[0].grapheme_start, none[0].grapheme_end) == (0, 6)

    cache.set_layout(TextWrap.CHAR, 4)
    chars = cache.rows(line, line.bytes)
    assert tuple(row.text for row in chars) == ("ab🙂", " cd")
    assert [(row.grapheme_start, row.grapheme_end) for row in chars] == [
        (0, 3),
        (3, 6),
    ]

    cache.set_layout(TextWrap.WORD, 4)
    words = cache.rows(line, line.bytes)
    assert tuple(row.text for row in words) == ("ab🙂", "cd")
    assert [(row.grapheme_start, row.grapheme_end) for row in words] == [
        (0, 3),
        (4, 6),
    ]


# Covers AVUI-TXT-010: wrap-cache keys, invalidation, capacity, counters.
def test_wrap_cache_hits_until_layout_or_line_revision_changes() -> None:
    line = TextLine(9, 1, "alpha beta")
    cache = TextWrapCache()
    cache.set_layout(TextWrap.WORD, 6)
    cache.rows(line, line.bytes)
    cache.rows(line, line.bytes)
    assert (cache.stats.misses, cache.stats.hits) == (1, 1)

    line = TextLine(line.id, line.revision + 1, "alpha beta!")
    cache.rows(line, line.bytes)
    assert cache.stats.misses == 2

    cache.set_layout(TextWrap.WORD, 7)
    cache.rows(line, line.bytes)
    assert cache.stats.misses == 3
    assert cache.stats.layout_invalidations == 2
    assert cache.entry_count == 1

    cache.invalidate_line(line.id)
    assert cache.stats.line_invalidations == 1
    cache.invalidate_line(line.id)
    assert cache.stats.line_invalidations == 1
    cache.rows(line, line.bytes)
    assert cache.stats.misses == 4
    other = TextLine(10, 1, "other")
    cache.rows(other, other.bytes)
    assert cache.retain_lines({other.id}) == 1
    assert cache.entry_count == 1
    assert cache.stats.line_invalidations == 2
    assert cache.retain_lines({other.id}) == 0
    cache.clear()
    assert cache.entry_count == 0
    assert cache.stats.layout_invalidations == 3
    cache.clear()
    assert cache.stats.layout_invalidations == 3


def test_wrap_cache_sanitizes_source_only_after_invalidation(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = []
    original = text_buffer_module.sanitize

    def count(value: str) -> str:
        seen.append(value)
        return original(value)

    monkeypatch.setattr(text_buffer_module, "sanitize", count)
    cache = TextWrapCache()
    cache.set_layout(TextWrap.CHAR, 4)
    line = TextLine(9, 1, "\x1b[31mhello\x1b[0m")
    rows = cache.rows(line)
    assert tuple(row.text for row in rows) == ("hell", "o")
    assert cache.rows(line) is rows and seen == [line.bytes]
    cache.set_layout(TextWrap.CHAR, 2)
    assert tuple(row.text for row in cache.rows(line)) == ("he", "ll", "o")
    assert seen == [line.bytes, line.bytes]
    assert cache.rows(TextLine(line.id, 2, "next"))[0].text == "ne"
    assert seen[-1] == "next"


def test_wrap_cache_capacity_evicts_visibly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(text_buffer_module, "_MAX_TEXT_WRAP_CACHE_ENTRIES", 2)
    cache = TextWrapCache()
    for line_id in (1, 2, 3):
        line = TextLine(line_id, 1, str(line_id))
        cache.rows(line, line.bytes)
    assert cache.entry_count == 2
    assert cache.stats.line_invalidations == 1


class _BrokenLineIds(Collection[int]):
    def __contains__(self, value: object) -> bool:
        return value == 1

    def __iter__(self) -> Iterator[int]:
        yield 1
        raise RuntimeError("hostile iteration")

    def __len__(self) -> int:
        return 2


def test_wrap_cache_contains_hostile_retention_iteration() -> None:
    cache = TextWrapCache()
    line = TextLine(1, 1, "one")
    cache.rows(line, line.bytes)
    with pytest.raises(ArgumentError) as failure:
        cache.retain_lines(_BrokenLineIds())
    assert failure.value.context["parameter"] == "line_ids"
    assert failure.value.context["source"] == (
        "avui.widgets.TextWrapCache.retain_lines"
    )
    assert cache.entry_count == 1


def test_wrap_zero_width_empty_and_wide_cluster_fallback_are_total() -> None:
    cache = TextWrapCache()
    empty = TextLine(1, 0, "")
    assert cache.rows(empty, "")[0].text == ""

    cache.set_layout(TextWrap.CHAR, -10)
    assert cache.content_width == 0
    wide = TextLine(2, 0, "🙂x")
    assert tuple(row.text for row in cache.rows(wide, wide.bytes)) == ("🙂x",)

    cache.set_layout(TextWrap.CHAR, 1)
    assert tuple(row.text for row in cache.rows(wide, wide.bytes)) == ("🙂", "x")


def test_ansi_sgr_is_retained_but_osc_and_non_sgr_are_never_plain_text() -> None:
    buffer = TextBuffer()
    buffer.set_text("safe\x1b[31m red\x1b[0m\x1b]52;c;secret\x07 end")
    assert buffer.plain_line(0) == "safe red end"
    assert buffer.line(0).bytes == "safe\x1b[31m red\x1b[0m end"


def test_escape_filter_is_incremental_across_chunks_and_embedded_lines() -> None:
    buffer = TextBuffer()
    buffer.append_bytes("safe\x1b]52;c;sec")
    buffer.append_bytes("ret\nnot text\x1b")
    buffer.append_bytes("\\ end\x1b[3")
    buffer.append_bytes("1m red\x1b[0m")
    buffer.finish_stream()
    assert buffer.size == 1
    assert buffer.plain_line(0) == "safe end red"
    assert buffer.line(0).bytes == "safe end\x1b[31m red\x1b[0m"


def test_oversized_incomplete_and_non_sgr_escapes_are_dropped_boundedly() -> None:
    buffer = TextBuffer()
    buffer.append_bytes("a\x1b[")
    buffer.append_bytes("1" * 200)
    buffer.append_bytes("mb\x1b[2Kc\x1b(Bd\x1b]unterminated")
    buffer.finish_stream()
    assert buffer.plain_line(0) == "abcd"
    assert buffer.line(0).bytes == "abcd"


def test_grapheme_replacement_preserves_every_unaffected_identity() -> None:
    buffer = TextBuffer()
    buffer.set_text("ábc\nsecond\nthird")
    first = buffer.line(0).id
    second = buffer.line(1)
    third = buffer.line(2)

    cursor = buffer.replace(
        TextBufferPoint(first, 1), TextBufferPoint(first, 2), "🙂"
    )
    assert buffer.text == "á🙂c\nsecond\nthird"
    assert cursor == TextBufferPoint(first, 2)
    assert buffer.line(1) == second
    assert buffer.line(2) == third


def test_line_lookup_is_current_during_every_replace_notification() -> None:
    buffer = TextBuffer()
    buffer.set_text("zero\none\ntwo\nthree\nfour")
    tail = buffer.line(4).id
    positions = []

    def look_up_tail(change: TextBufferChange) -> None:
        positions.append(buffer.find_line(tail))

    buffer.add_observer(look_up_tail)
    buffer.replace(
        TextBufferPoint(buffer.line(0).id, 0),
        TextBufferPoint(buffer.line(3).id, 1),
        "a\nb\nc",
    )
    assert positions == [3, 2, 1, 1, 2, 3]
    assert buffer.find_line(tail) == 3


def test_multiline_replacement_reports_stable_structural_changes() -> None:
    buffer = TextBuffer()
    buffer.set_text("zero\none\ntwo\nthree")
    zero = buffer.line(0).id
    one = buffer.line(1).id
    three = buffer.line(3).id
    changes: list[TextBufferChangeKind] = []
    buffer.add_observer(lambda change: changes.append(change.kind))

    cursor = buffer.replace(
        TextBufferPoint(one, 1), TextBufferPoint(three, 2), "A\nB"
    )
    assert buffer.text == "zero\noA\nBree"
    assert buffer.line(0).id == zero
    assert buffer.line(1).id == one
    assert buffer.line(2).id != three
    assert cursor == TextBufferPoint(buffer.line(2).id, 1)
    assert changes == [
        TextBufferChangeKind.LINE_ERASED,
        TextBufferChangeKind.LINE_ERASED,
        TextBufferChangeKind.LINE_MUTATED,
        TextBufferChangeKind.LINE_INSERTED,
    ]


def test_replacement_sanitizes_controls_and_respects_retention_and_bounds() -> None:
    buffer = TextBuffer(TextBufferConfig(max_lines=2, max_line_bytes=32))
    original = buffer.line(0).id
    cursor = buffer.replace(
        TextBufferPoint(original),
        TextBufferPoint(original),
        "first\nsecond\x1b]52;c;secret\x07\n" + "x" * 100,
    )
    assert buffer.size == 2
    assert buffer.plain_line(0) == "second"
    assert buffer.plain_line(1).endswith(TEXT_LINE_TRUNCATED)
    assert buffer.line(1).truncated
    assert "secret" not in buffer.text
    assert buffer.dropped_lines == 1
    assert cursor.line_id == buffer.line(1).id
    assert cursor.grapheme <= grapheme_count(buffer.plain_line(1))


def test_replacement_orders_clamps_noops_and_rejects_evicted_points() -> None:
    buffer = TextBuffer(TextBufferConfig(max_lines=2))
    buffer.set_text("one\ntwo")
    first = buffer.line(0).id
    second = buffer.line(1).id
    revision = buffer.revision
    assert buffer.replace(
        TextBufferPoint(second, 99), TextBufferPoint(second, 99), ""
    ) == TextBufferPoint(second, 3)
    assert buffer.revision == revision

    cursor = buffer.replace(
        TextBufferPoint(second, 1), TextBufferPoint(first, 1), "X"
    )
    assert buffer.text == "oXwo"
    assert cursor == TextBufferPoint(first, 2)
    with pytest.raises(ArgumentError, match="evicted line") as failure:
        buffer.replace(TextBufferPoint(second), TextBufferPoint(second), "x")
    assert failure.value.context == {
        "line_id": second,
        "parameter": "begin",
        "source": "avui.widgets.TextBuffer.replace",
    }


def test_public_records_enums_and_bounds_are_closed_and_immutable() -> None:
    assert TextWrap("none") is TextWrap.NONE
    assert TextAlign("right") is TextAlign.RIGHT
    with pytest.raises(ValueError):
        TextWrap("soft")
    with pytest.raises(ValueError):
        TextAlign("justify")
    with pytest.raises(ValueError, match="positive"):
        TextBufferConfig(max_lines=0)
    with pytest.raises(ValueError, match="truncation marker"):
        TextBufferConfig(max_line_bytes=1)
    with pytest.raises(ValueError):
        TextBufferConfig(max_lines=True)
    with pytest.raises(ValueError):
        TextBufferPoint(0, -1)

    line = TextLine(1, 2, "value")
    with pytest.raises(FrozenInstanceError):
        line.bytes = "changed"  # type: ignore[misc]
    with pytest.raises(TypeError, match="callable"):
        TextBuffer().add_observer(None)  # type: ignore[arg-type]


def test_structured_boundaries_reject_before_mutation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ArgumentError) as config_failure:
        TextBufferConfig(max_lines=text_buffer_module._MAX_TEXT_BUFFER_LINES + 1)
    assert config_failure.value.context["parameter"] == "max_lines"
    assert config_failure.value.context["source"] == (
        "avui.widgets.TextBufferConfig"
    )

    buffer = TextBuffer()
    buffer.set_text("retained")
    revision = buffer.revision
    with pytest.raises(ArgumentError) as input_failure:
        buffer.set_text(None)  # type: ignore[arg-type]
    assert input_failure.value.context["parameter"] == "value"
    assert buffer.text == "retained"
    assert buffer.revision == revision

    with pytest.raises(ArgumentError) as line_failure:
        buffer.line(-1)
    assert line_failure.value.context["parameter"] == "index"

    monkeypatch.setattr(text_buffer_module, "_MAX_TEXT_BUFFER_OBSERVERS", 1)
    buffer.add_observer(lambda _change: None)
    with pytest.raises(LifecycleError) as observer_failure:
        buffer.add_observer(lambda _change: None)
    assert observer_failure.value.code == "runtime.text_buffer_observer_capacity"
