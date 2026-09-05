"""Eviction-under-scroll marker parity (AVUI-DAT-026, DS:CMP-022).

The shared corpus at tests/data/eviction_under_scroll.json drives the same
headless scenario against the native ListView/Table golden test, so canvas
rows and marker state stay byte-stable across runtimes.
"""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from typing import Any

import pytest

from avui.core import Point, Rect, Size
from avui.data import (
    ColumnMeta,
    EvictionPolicy,
    KeyedListModel,
    MergePolicy,
    ModelError,
    TableModel,
)
from avui.errors import ArgumentError
from avui.render import Canvas, Painter
from avui.widget import WidgetConfig
from avui.widgets import ListSelectionMode, ListSortMode, ListView
from avui.widgets.table import Table
from avui.widgets.virtualization import EVICTION_MARKER_TEXT, EvictionMarker

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_PATH = ROOT / "tests" / "data" / "eviction_under_scroll.json"


def _load_fixture() -> dict[str, Any]:
    document = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    assert document["fixture"] == "avui.eviction-under-scroll.v1"
    assert document["marker_text"] == EVICTION_MARKER_TEXT
    return document


FIXTURE = _load_fixture()


def canvas_rows(view: ListView | Table, width: int, height: int) -> list[str]:
    view.measure(Size(width, height))
    view.arrange(Rect.from_xywh(0, 0, width, height))
    canvas = Canvas(Size(width, height))
    view.paint(Painter(canvas, canvas.bounds))
    rows = [
        "".join(canvas.cell(Point(x, y)).grapheme for x in range(width))
        for y in range(height)
    ]
    return [row.rstrip(" ") for row in rows]


def build_scenario(
    scenario: dict[str, Any],
) -> tuple[ListView | Table, KeyedListModel | TableModel]:
    eviction = EvictionPolicy(scenario["eviction"])
    if scenario["kind"] == "list":
        model: KeyedListModel | TableModel = KeyedListModel(
            "eviction-fixture",
            scenario["key_field"],
            buffer_capacity=scenario["capacity"],
            eviction=eviction,
        )
        model.replace_all(deepcopy(scenario["records"]))
        view: ListView | Table = ListView(WidgetConfig("eviction-fixture"), model)
        if scenario.get("show_count"):
            assert isinstance(view, ListView)
            view.set_show_count(True)
        if scenario.get("selection_mode"):
            assert isinstance(view, ListView)
            view.set_selection_mode(ListSelectionMode(scenario["selection_mode"]))
        return view, model
    columns = [
        ColumnMeta(
            name=column["name"],
            type=column["type"],
            width_policy=column["width_policy"],
            sortable=column["sortable"],
            filterable=column["filterable"],
        )
        for column in scenario["columns"]
    ]
    model = TableModel(
        "eviction-fixture",
        scenario["key_field"],
        columns,
        buffer_capacity=scenario["capacity"],
        eviction=eviction,
    )
    outcome = model.apply_merge(deepcopy(scenario["records"]), MergePolicy.REPLACE)
    assert outcome.ok, outcome.error
    view = Table(WidgetConfig("eviction-fixture"), model)
    view.header_property.set(bool(scenario.get("header", False)))  # type: ignore[union-attr]
    return view, model


def run_action(
    view: ListView | Table,
    model: KeyedListModel | TableModel,
    action: dict[str, Any],
) -> None:
    if "scroll_to" in action:
        view.scroll_to(action["scroll_to"])
        return
    if "cursor_to" in action:
        target = action["cursor_to"]
        if isinstance(view, ListView):
            view.move_cursor(target - view.cursor_row)
        else:
            view.move_cursor(0, target - view.cursor_row)
        return
    if "merge" in action:
        if isinstance(model, KeyedListModel):
            outcome = model.apply_merge(deepcopy(action["merge"]), MergePolicy.UPSERT)
        else:
            outcome = model.apply_merge(deepcopy(action["merge"]), MergePolicy.APPEND)
        assert outcome.ok, outcome.error
        return
    if "replace" in action:
        if isinstance(model, KeyedListModel):
            model.replace_all(deepcopy(action["replace"]))
        else:
            outcome = model.apply_merge(
                deepcopy(action["replace"]), MergePolicy.REPLACE
            )
            assert outcome.ok, outcome.error
        return
    if "clear" in action:
        if isinstance(model, KeyedListModel):
            model.clear()
        else:
            outcome = model.apply_merge([], MergePolicy.REPLACE)
            assert outcome.ok, outcome.error
        return
    if "select" in action:
        assert isinstance(view, ListView)
        assert view.replace_selection(list(action["select"]))
        return
    if "filter" in action:
        view.set_filter(action["filter"])
        return
    if "clear_filter" in action:
        view.clear_filter()
        return
    if "sort" in action:
        assert isinstance(view, ListView)
        view.set_sort_mode(ListSortMode(action["sort"]))
        return
    raise AssertionError(f"unsupported fixture action: {action!r}")


def marker_state(view: ListView | Table) -> dict[str, Any]:
    inspected = view.inspect()
    section = inspected["list_view"] if isinstance(view, ListView) else inspected["table"]
    marker = section["eviction_marker"]
    state: dict[str, Any] = {
        "marker_active": marker["active"],
        "marker_anchor": marker["anchor_key"],
        "marker_events": marker["events"],
        "marker_under_scroll": marker["under_scroll"],
        "dropped": section["model_counters"]["dropped"],
        "scroll_row": section["scroll_row"],
    }
    if isinstance(view, ListView):
        state["selected_keys"] = list(view.selection.keys)
    return state


@pytest.mark.parametrize(
    "scenario", FIXTURE["scenarios"], ids=lambda scenario: scenario["name"]
)
def test_eviction_under_scroll_golden_corpus(scenario: dict[str, Any]) -> None:
    view, model = build_scenario(scenario)
    width = scenario["width"]
    height = scenario["height"]
    for step in scenario["steps"]:
        for action in step["actions"]:
            if "width" in action or "height" in action:
                width = action.get("width", width)
                height = action.get("height", height)
                continue
            run_action(view, model, action)
        assert canvas_rows(view, width, height) == step["expect_rows"], (
            f"{scenario['name']}/{step['name']}: canvas rows diverged"
        )
        actual = marker_state(view)
        for name, value in step.get("expect_state", {}).items():
            assert actual[name] == value, (
                f"{scenario['name']}/{step['name']}: {name} "
                f"expected {value!r}, got {actual[name]!r}"
            )


def test_eviction_marker_state_machine_is_bounded_and_validated() -> None:
    marker = EvictionMarker()
    assert not marker.active
    assert marker.events == 0 and marker.under_scroll == 0

    marker.observe_update(
        evicted_anchor="a", dropped_delta=3, at_tail=False, model_empty=False
    )
    assert marker.active and marker.anchor_key == "a"
    assert (marker.events, marker.under_scroll) == (1, 3)

    marker.observe_update(
        evicted_anchor=None, dropped_delta=2, at_tail=False, model_empty=False
    )
    assert marker.active and (marker.events, marker.under_scroll) == (1, 5)

    marker.observe_update(
        evicted_anchor=None, dropped_delta=0, at_tail=False, model_empty=False
    )
    assert (marker.events, marker.under_scroll) == (1, 5)

    marker.observe_scroll(at_tail=True)
    assert not marker.active and marker.anchor_key is None
    assert (marker.events, marker.under_scroll) == (1, 5)

    marker.observe_update(
        evicted_anchor="b", dropped_delta=4, at_tail=True, model_empty=False
    )
    assert not marker.active and (marker.events, marker.under_scroll) == (1, 5)

    marker.observe_update(
        evicted_anchor="c", dropped_delta=1, at_tail=False, model_empty=False
    )
    assert marker.active and marker.events == 2
    marker.observe_update(
        evicted_anchor=None, dropped_delta=0, at_tail=False, model_empty=True
    )
    assert not marker.active and marker.anchor_key is None
    assert (marker.events, marker.under_scroll) == (2, 6)

    with pytest.raises(ArgumentError):
        marker.observe_update(
            evicted_anchor=None, dropped_delta=-1, at_tail=False, model_empty=False
        )
    with pytest.raises(ArgumentError):
        marker.observe_update(
            evicted_anchor=None, dropped_delta=1, at_tail="yes", model_empty=False
        )
    with pytest.raises(ArgumentError):
        marker.observe_scroll(at_tail=None)  # type: ignore[arg-type]
    with pytest.raises(ModelError, match="non-null"):
        marker.observe_update(
            evicted_anchor={"seq": ["bad"]},
            dropped_delta=1,
            at_tail=False,
            model_empty=False,
        )


def test_eviction_marker_accepts_surrogate_identity_and_saturates() -> None:
    marker = EvictionMarker()
    marker.observe_update(
        evicted_anchor={"$seq": 7}, dropped_delta=1, at_tail=False, model_empty=False
    )
    assert marker.active and marker.anchor_key == {"$seq": 7}
    stored = marker.anchor_key
    assert isinstance(stored, dict)
    stored["$seq"] = 99
    assert marker.anchor_key == {"$seq": 7}

    saturated = EvictionMarker()
    saturated._events = (1 << 64) - 1
    saturated._under_scroll = (1 << 64) - 1
    saturated.observe_update(
        evicted_anchor="x", dropped_delta=10, at_tail=False, model_empty=False
    )
    assert saturated.events == (1 << 64) - 1
    assert saturated.under_scroll == (1 << 64) - 1
