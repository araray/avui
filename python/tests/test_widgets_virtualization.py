"""Visible windows and stable-key virtualization state
(AVUI-WID-029, AVUI-WID-030, AVUI-WID-031).

Bounded ranges, anchors, selection bounds (AVUI-LAY-020) and
O(visible-rows) iteration over a 100k domain (AVUI-PERF-002)."""

from __future__ import annotations

import pytest

from avui.data import ModelError, StableKey
from avui.widgets import (
    MAX_ROW_COUNT,
    KeyedScrollAnchor,
    SelectionSet,
    VisibleRange,
    compute_visible_range,
    visible_rows,
)


def test_visible_range_clamps_and_overscans_deterministically() -> None:
    assert compute_visible_range(100, 10, 5, 2) == VisibleRange(10, 5, 8, 9)
    assert compute_visible_range(100, -20, 5, 2) == VisibleRange(0, 5, 0, 7)
    assert compute_visible_range(100, 98, 10, 2) == VisibleRange(98, 2, 96, 4)
    assert compute_visible_range(0, 4, 8, 2) == VisibleRange()
    assert compute_visible_range(20, 4, 0, 2) == VisibleRange()


def test_visible_row_iteration_is_bounded_to_overscan_window() -> None:
    window = compute_visible_range(100_000, 50_000, 20, 3)
    visited = visible_rows(window, 100_000)
    assert len(visited) == 26
    assert visited[0] == 49_997
    assert visited[-1] == 50_022
    assert tuple(visible_rows(VisibleRange(9, 1, 8, 8), 10)) == (8, 9)


def test_virtualization_rejects_invalid_or_out_of_domain_geometry() -> None:
    with pytest.raises(ValueError, match="32-bit"):
        compute_visible_range(MAX_ROW_COUNT + 1, 0, 1)
    with pytest.raises(ValueError, match="at least 0"):
        compute_visible_range(-1, 0, 1)
    with pytest.raises(TypeError, match="integer"):
        compute_visible_range(2, True, 1)
    with pytest.raises(ValueError, match="32-bit"):
        VisibleRange(MAX_ROW_COUNT, 2)


def test_stable_anchor_survives_insertion_sort_and_eviction() -> None:
    rows = ["a", "b", "c"]

    def key_at(row: int) -> str:
        return rows[row]

    def find_key(key: StableKey) -> int | None:
        if not isinstance(key, str):
            return None
        try:
            return rows.index(key)
        except ValueError:
            return None

    anchor = KeyedScrollAnchor()
    anchor.scroll_to(1, len(rows), key_at)
    assert (anchor.row, anchor.key) == (1, "b")

    rows.insert(0, "x")
    anchor.reanchor(len(rows), key_at, find_key)
    assert (anchor.row, anchor.key) == (2, "b")

    rows.sort(reverse=True)
    anchor.reanchor(len(rows), key_at, find_key)
    assert (anchor.row, anchor.key) == (2, "b")

    rows.remove("b")
    anchor.reanchor(len(rows), key_at, find_key)
    assert (anchor.row, anchor.key) == (2, "a")

    rows.clear()
    anchor.reanchor(0, key_at, find_key)
    assert (anchor.row, anchor.key) == (0, None)


def test_anchor_clamps_scrolls_and_validates_key_resolution() -> None:
    rows = [1, 2, 3]
    anchor = KeyedScrollAnchor()
    anchor.scroll_to(99, len(rows), rows.__getitem__)
    assert anchor.row == 2
    assert anchor.scroll_by(-99, len(rows), rows.__getitem__) == 0
    with pytest.raises(ValueError, match="outside"):
        anchor.reanchor(len(rows), rows.__getitem__, lambda _key: len(rows))

    def missing_key(_row: int) -> StableKey:
        return None  # type: ignore[return-value]

    with pytest.raises(ModelError, match="non-null"):
        anchor.scroll_to(0, 1, missing_key)


def test_selection_set_is_key_stable_deterministic_and_bounded() -> None:
    selected = SelectionSet()
    assert selected.select("b")
    assert selected.select("a")
    assert not selected.select("a")
    assert selected.select(1)
    assert selected.select(True)
    assert selected.keys == (True, 1, "a", "b")
    assert not selected.toggle("a")
    assert selected.toggle("c")
    assert selected.prune(lambda key: key in {"b", "c"}) == 2
    assert list(selected.keys) == ["b", "c"]

    selected.clear()
    for index in range(selected.MAX_SELECTIONS):
        assert selected.select(index)
    assert not selected.select(selected.MAX_SELECTIONS)
    assert selected.size == selected.MAX_SELECTIONS
    assert not selected.empty
    with pytest.raises(ModelError, match="non-null"):
        selected.select(None)
