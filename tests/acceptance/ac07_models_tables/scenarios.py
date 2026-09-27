"""AC-07 scenario definitions: model operations, selection, eviction, export.

Three F0 scenarios jointly realize catalog scenario AC-07 (Table 16.7,
AC-DATA family):

* ``AC-07-SELECTION`` — keyed list/table/tree fixtures under replace,
  upsert-merge, sort, and filter streams; cursor, selection, and scroll
  anchors survive by stable key (AVUI-DAT-031), including the hidden-cursor
  retention rule under filtering and pruning when a key truly disappears.
* ``AC-07-EVICTION`` — the exact ``↑ older data evicted`` marker lifecycle of
  AVUI-DAT-026: anchor-held viewport across evictions, clamp plus marker when
  the anchor itself is evicted, marker cleared on tail return, and a
  tail-following viewport that never raises the marker while ``dropped``
  stays counted (AVUI-DAT-025).
* ``AC-07-EXPORT`` — the real ``model.export`` command through a mounted
  widget tree: export-what-I-see versus export-all scope, declared-field
  projection with sensitive fields excluded, audited outcome, and the
  refusal to silently overwrite (AVUI-SER-028).

Everything is headless and deterministic: real models bound to real widgets,
painted through the real pipeline; the export worker is the real bounded
executor, and the scenario asserts its exact file bytes.
"""

from __future__ import annotations

import json
import time
from typing import Any

import avui
from avui.commands import CommandContext
from avui.data import MergePolicy, SelectionModel
from avui.widgets import ListSortMode
from avui.widgets.table import (
    TableNulls,
    TableSelectionMode,
    TableSortDescriptor,
    TableSortDirection,
)
from avui.widgets.virtualization import EVICTION_MARKER_TEXT
from framework.environment import capture_local_environment
from framework.registry import ScenarioDefinition, ScenarioRegistry, Step

from .fixtures import (
    command_harness,
    list_fixture,
    paint_rows,
    table_fixture,
    tree_fixture,
)

PROFILE = "TP-HEADLESS-80x24"
MILESTONE = "M7"
MEMORY_MIB = 64_248

EXPORT_ROWS = (
    {"id": "r00", "name": "node-14", "score": 1, "api_token": "secret-00"},
    {"id": "r01", "name": "node-22", "score": 2, "api_token": "secret-01"},
    {"id": "r02", "name": "node-31", "score": 3, "api_token": "secret-02"},
    {"id": "r03", "name": "node-43", "score": 4, "api_token": "secret-03"},
    {"id": "r04", "name": "node-55", "score": 5, "api_token": "secret-04"},
    {"id": "r05", "name": "node-66", "score": 6, "api_token": "secret-05"},
)


def ac07_environment() -> dict[str, Any]:
    return capture_local_environment(
        hardware_class="local-workstation",
        memory_mib=MEMORY_MIB,
        terminal_profile=PROFILE,
        limits={"step_timeout_ms": 120_000},
        dependencies=[{"name": "avui", "version": avui.__version__}],
    )


def build_selection_scenario() -> ScenarioDefinition:
    state: dict[str, Any] = {}

    def setup(context: Any) -> None:
        del context
        table_model, table = table_fixture("ac07-table", 30)
        state["table_model"] = table_model
        state["table"] = table
        table.set_selection_mode(TableSelectionMode.MULTI_ROW)
        paint_rows(table, 60, 8)
        for _ in range(20):
            table.move_cursor(0, 1)
        table.replace_row_selection(["r05", "r17"])
        list_model, list_view = list_fixture("ac07-list", 30)
        state["list_model"] = list_model
        state["list"] = list_view
        paint_rows(list_view, 40, 6)
        for _ in range(20):
            list_view.move_cursor(1)
        list_view.selection.select("k04")
        list_view.selection.select("k16")
        tree_model, tree_view = tree_fixture("ac07-tree")
        state["tree_model"] = tree_model
        state["tree"] = tree_view
        paint_rows(tree_view, 40, 12)
        tree_view.expand("r1")
        tree_view.move_cursor(1)
        tree_view.move_cursor(1)
        tree_view.selection.select("r2")
        keyed = list_model.__class__("ac07-keyed", "id")
        keyed.replace_all([{"id": key} for key in ("a", "b", "c", "d")])
        state["selection_model"] = SelectionModel("ac07-selection", keyed)
        state["keyed"] = keyed
        state["selection_model"].select("a")
        state["selection_model"].select("c")
        state["selection_model"].set_cursor("b")

    def table_streams(context: Any) -> None:
        model: Any = state["table_model"]
        table: Any = state["table"]
        context.assert_equal(
            "table-initial-anchors",
            {"anchor": "r14", "cursor": "r20", "selection": ["r05", "r17"]},
            {
                "anchor": table.scroll_anchor,
                "cursor": table.cursor_key,
                "selection": sorted(table.row_selection),
            },
        )
        model.apply_merge(
            [
                {
                    "id": f"r{index:02d}",
                    "name": f"upd-{index:02d}",
                    "score": (index * 3) % 7,
                    "api_token": f"s{index}",
                }
                for index in range(30)
            ],
            MergePolicy.REPLACE,
        )
        context.assert_equal(
            "table-selection-survives-replace",
            {"anchor": "r14", "cursor": "r20", "selection": ["r05", "r17"]},
            {
                "anchor": table.scroll_anchor,
                "cursor": table.cursor_key,
                "selection": sorted(table.row_selection),
            },
        )
        model.apply_merge(
            [
                {
                    "id": "r20",
                    "name": "upd-inplace",
                    "score": 9,
                    "api_token": "x",
                },
                {"id": "r30", "name": "new-row", "score": 1, "api_token": "y"},
            ],
            MergePolicy.UPSERT,
        )
        context.assert_equal(
            "table-selection-survives-upsert",
            {
                "anchor": "r14",
                "cursor": "r20",
                "rows": 31,
                "selection": ["r05", "r17"],
            },
            {
                "anchor": table.scroll_anchor,
                "cursor": table.cursor_key,
                "rows": model.row_count,
                "selection": sorted(table.row_selection),
            },
        )
        context.assert_equal(
            "table-upsert-updated-row-in-place",
            "upd-inplace",
            model.find_by_key("r20").record["name"],
        )
        table.set_sort(
            [TableSortDescriptor("name", TableSortDirection.DESC, TableNulls.LAST)]
        )
        context.assert_equal(
            "table-selection-survives-sort",
            {
                "cursor": "r20",
                "first_visible": "r20",
                "selection": ["r05", "r17"],
            },
            {
                "cursor": table.cursor_key,
                "first_visible": model.rows[table.index_vector[0]].record["id"],
                "selection": sorted(table.row_selection),
            },
        )
        table.set_filter("upd-0")
        context.assert_equal(
            "table-filter-hides-cursor-but-retains-identity",
            {"cursor_visible": "r09", "cursor_hidden": "r20", "visible": 10},
            {
                "cursor_visible": table.cursor_key,
                "cursor_hidden": table.cursor_identity,
                "visible": len(table.index_vector),
            },
        )
        table.set_filter("")
        context.assert_equal(
            "table-filter-cleared-restores-cursor",
            "r20",
            table.cursor_key,
        )
        model.apply_merge(
            [
                {
                    "id": f"r{index:02d}",
                    "name": f"n{index}",
                    "score": index,
                    "api_token": "t",
                }
                for index in range(31)
                if index not in (5, 17)
            ],
            MergePolicy.REPLACE,
        )
        context.assert_equal(
            "table-selection-prunes-only-vanished-keys",
            [],
            sorted(table.row_selection),
        )

    def list_streams(context: Any) -> None:
        model: Any = state["list_model"]
        view: Any = state["list"]
        context.assert_equal(
            "list-initial-anchors",
            {"anchor": "k15", "cursor": "k20", "selection": ["k04", "k16"]},
            {
                "anchor": view.scroll_anchor,
                "cursor": view.cursor_key,
                "selection": sorted(view.selection.keys),
            },
        )
        model.replace_all(
            [
                {"id": f"k{index:02d}", "label": f"upd-{index:02d}"}
                for index in range(30)
            ]
        )
        context.assert_equal(
            "list-selection-survives-replace",
            {"anchor": "k15", "cursor": "k20", "selection": ["k04", "k16"]},
            {
                "anchor": view.scroll_anchor,
                "cursor": view.cursor_key,
                "selection": sorted(view.selection.keys),
            },
        )
        model.upsert({"id": "k20", "label": "inplace"})
        context.assert_equal(
            "list-selection-survives-upsert",
            {"anchor": "k15", "cursor": "k20"},
            {"anchor": view.scroll_anchor, "cursor": view.cursor_key},
        )
        view.set_sort_mode(ListSortMode.DESC)
        context.assert_equal(
            "list-selection-survives-sort",
            {"cursor": "k20", "selection": ["k04", "k16"]},
            {"cursor": view.cursor_key, "selection": sorted(view.selection.keys)},
        )
        view.set_filter("upd-1")
        context.assert_equal(
            "list-filter-hides-cursor-but-retains-identity",
            {"cursor_visible": "k10", "cursor_hidden": "k20", "visible": 10},
            {
                "cursor_visible": view.cursor_key,
                "cursor_hidden": view.cursor_identity,
                "visible": len(view.index_vector),
            },
        )
        view.set_filter("")
        model.replace_all(
            [{"id": f"k{index:02d}", "label": f"x{index}"} for index in range(30)
             if index != 16]
        )
        context.assert_equal(
            "list-selection-prunes-vanished-key",
            ["k04"],
            sorted(view.selection.keys),
        )

    def tree_streams(context: Any) -> None:
        model: Any = state["tree_model"]
        view: Any = state["tree"]
        context.assert_equal(
            "tree-initial-anchors",
            {"anchor": "r1", "cursor": "c12", "selection": ["r2"]},
            {
                "anchor": view.scroll_anchor,
                "cursor": view.cursor_key,
                "selection": sorted(view.selection.keys),
            },
        )
        model.update_node("c12", {"id": "c12", "label": "updated"})
        model.add_children("r2", [{"id": "c24", "label": "new"}])
        context.assert_equal(
            "tree-anchors-survive-update-and-growth",
            {"anchor": "r1", "cursor": "c12", "selection": ["r2"]},
            {
                "anchor": view.scroll_anchor,
                "cursor": view.cursor_key,
                "selection": sorted(view.selection.keys),
            },
        )
        context.assert_equal(
            "tree-updated-node-visible",
            "updated",
            model.get("c12")["label"],
        )
        model.move_node("c13", "r2")
        context.assert_equal(
            "tree-anchors-survive-reparenting",
            {"cursor": "c12", "selection": ["r2"]},
            {"cursor": view.cursor_key, "selection": sorted(view.selection.keys)},
        )
        context.assert_equal(
            "tree-reparented-parent",
            "r2",
            model.parent_of("c13"),
        )
        model.remove_node("c12")
        context.assert_equal(
            "tree-cursor-relocates-when-node-removed",
            "r2",
            view.cursor_key,
        )

    def selection_model_streams(context: Any) -> None:
        selection: SelectionModel = state["selection_model"]
        keyed: Any = state["keyed"]
        context.assert_equal(
            "selection-model-initial",
            {"cursor": "b", "selected": ["a", "c"]},
            {"cursor": selection.cursor, "selected": sorted(selection.selected)},
        )
        keyed.replace_all(
            [{"id": "b", "n": 1}, {"id": "c", "n": 2}, {"id": "d", "n": 3}]
        )
        context.assert_equal(
            "selection-model-prunes-vanished-keys-only",
            {"cursor": "b", "selected": ["c"]},
            {"cursor": selection.cursor, "selected": sorted(selection.selected)},
        )
        keyed.sort_by(lambda left, right: left["id"] > right["id"])
        context.assert_equal(
            "selection-model-survives-sort",
            {"cursor": "b", "selected": ["c"], "order": ["d", "c", "b"]},
            {
                "cursor": selection.cursor,
                "selected": sorted(selection.selected),
                "order": list(keyed.keys),
            },
        )

    def cleanup(context: Any) -> None:
        del context
        selection: SelectionModel = state["selection_model"]
        selection.close()
        state.clear()

    return ScenarioDefinition(
        id="AC-07-SELECTION",
        title="Stable-key selection, cursor, and scroll anchors across model streams",
        family="AC-DATA",
        requirements=(
            "AVUI-DAT-024",
            "AVUI-DAT-030",
            "AVUI-DAT-031",
            "AVUI-TEST-029",
            "AVUI-TEST-032",
        ),
        profile=PROFILE,
        implementation="python",
        capabilities=("headless",),
        setup=setup,
        steps=(
            Step(id="table-streams", run=table_streams),
            Step(id="list-streams", run=list_streams),
            Step(id="tree-streams", run=tree_streams),
            Step(id="selection-model-streams", run=selection_model_streams),
        ),
        cleanup=cleanup,
        timeout_ms=60_000,
    )


def build_eviction_scenario() -> ScenarioDefinition:
    state: dict[str, Any] = {}

    def append_rows(model: Any, start: int, count: int) -> None:
        model.apply_merge(
            [
                {
                    "id": f"r{index:02d}",
                    "name": f"n{index}",
                    "score": index,
                    "api_token": "t",
                }
                for index in range(start, start + count)
            ],
            MergePolicy.APPEND,
        )

    def setup(context: Any) -> None:
        del context
        model, view = table_fixture("ac07-evict", 8, capacity=8)
        state["model"] = model
        state["view"] = view
        paint_rows(view, 60, 8)

    def scrolled_away_anchor(context: Any) -> None:
        model: Any = state["model"]
        view: Any = state["view"]
        view.scroll_rows(-2)
        context.assert_equal(
            "scrolled-away-viewport-anchors-oldest",
            {"anchor": "r00", "marker": False, "scroll_row": 0},
            {
                "anchor": view.scroll_anchor,
                "marker": view.inspect()["table"]["eviction_marker"]["active"],
                "scroll_row": view.scroll_row,
            },
        )
        append_rows(model, 8, 4)
        rows = paint_rows(view, 60, 8)
        marker_rows = [row for row in rows if EVICTION_MARKER_TEXT in row]
        context.assert_equal(
            "anchor-eviction-clamps-and-raises-exact-marker",
            {
                "anchor": "r04",
                "dropped": 4,
                "marker_rows": [EVICTION_MARKER_TEXT],
                "marker": True,
            },
            {
                "anchor": view.scroll_anchor,
                "dropped": model.buffer.dropped,
                "marker_rows": marker_rows,
                "marker": view.inspect()["table"]["eviction_marker"]["active"],
            },
        )
        context.assert_equal(
            "marker-pinned-above-data-rows",
            ["id  name", EVICTION_MARKER_TEXT],
            [row for row in rows if row.strip()][:2],
        )
        append_rows(model, 12, 8)
        rows = paint_rows(view, 60, 8)
        context.assert_equal(
            "deeper-eviction-reclamps-and-keeps-single-marker",
            {
                "anchor": "r12",
                "dropped": 12,
                "events": 2,
                "marker_rows": 1,
            },
            {
                "anchor": view.scroll_anchor,
                "dropped": model.buffer.dropped,
                "events": view.inspect()["table"]["eviction_marker"]["events"],
                "marker_rows": sum(
                    1 for row in rows if EVICTION_MARKER_TEXT in row
                ),
            },
        )
        view.move_cursor_edge(False, True)
        view.move_cursor_edge(True, True)
        rows = paint_rows(view, 60, 8)
        context.assert_equal(
            "tail-return-clears-marker",
            False,
            EVICTION_MARKER_TEXT in "\n".join(rows),
        )

    def tail_follow_never_marks(context: Any) -> None:
        model, view = table_fixture("ac07-evict-tail", 8, capacity=8)
        paint_rows(view, 60, 8)
        view.move_cursor_edge(False, True)
        view.move_cursor_edge(True, True)
        append_rows(model, 8, 8)
        rows = paint_rows(view, 60, 8)
        non_empty = [row for row in rows if row.strip()]
        context.assert_equal(
            "tail-follow-keeps-newest-visible-without-marker",
            {"dropped": 8, "marker": False, "newest": "r15 n15"},
            {
                "dropped": model.buffer.dropped,
                "marker": view.inspect()["table"]["eviction_marker"]["active"],
                "newest": non_empty[-1],
            },
        )

    def list_marker_parity(context: Any) -> None:
        model, view = list_fixture("ac07-evict-list", 8, capacity=8)
        paint_rows(view, 40, 4)
        view.scroll_to(0)
        paint_rows(view, 40, 4)
        model.apply_merge(
            [{"id": f"k{index:02d}", "label": f"n{index}"} for index in range(8, 12)],
            MergePolicy.UPSERT,
        )
        rows = paint_rows(view, 40, 4)
        context.assert_equal(
            "list-view-raises-identical-marker",
            {
                "anchor": "k04",
                "dropped": 4,
                "first_row": EVICTION_MARKER_TEXT,
                "marker": True,
            },
            {
                "anchor": view.scroll_anchor,
                "dropped": model.buffer.dropped,
                "first_row": next(row for row in rows if row.strip()),
                "marker": view.inspect()["list_view"]["eviction_marker"]["active"],
            },
        )

    def cleanup(context: Any) -> None:
        del context
        state.clear()

    return ScenarioDefinition(
        id="AC-07-EVICTION",
        title="Exact eviction marker, anchor clamping, and counted drops",
        family="AC-DATA",
        requirements=(
            "AVUI-DAT-025",
            "AVUI-DAT-026",
            "AVUI-TEST-029",
            "AVUI-TEST-032",
        ),
        profile=PROFILE,
        implementation="python",
        capabilities=("headless",),
        setup=setup,
        steps=(
            Step(id="scrolled-away-anchor", run=scrolled_away_anchor),
            Step(id="tail-follow-never-marks", run=tail_follow_never_marks),
            Step(id="list-marker-parity", run=list_marker_parity),
        ),
        cleanup=cleanup,
        timeout_ms=60_000,
    )


def build_export_scenario() -> ScenarioDefinition:
    state: dict[str, Any] = {}

    def setup(context: Any) -> None:
        events: list[Any] = []
        diagnostics: list[str] = []
        harness = command_harness(events=events, diagnostics=diagnostics)
        model, table = table_fixture("ac07-export", 6)
        model.apply_merge(list(EXPORT_ROWS), MergePolicy.REPLACE)
        harness.mount(table, 60, 8)
        # Sort before filtering: the visible projection is the sorted order
        # restricted to the filter matches.
        table.set_sort(
            [TableSortDescriptor("name", TableSortDirection.DESC, TableNulls.LAST)]
        )
        table.set_filter("1")
        paint_rows(table, 60, 8)
        # The mounted tree owns a scheduler: the sort settles through the
        # queue, so drain before the export reads the visible projection.
        harness.drain()
        state["harness"] = harness
        state["table"] = table
        state["events"] = events
        state["diagnostics"] = diagnostics

    def _await(context: Any, correlation: str) -> Any:
        terminal: list[Any] = []
        state["harness"].commands.observe_pending(correlation, terminal.append)
        deadline = time.monotonic() + 10.0
        while not terminal and time.monotonic() < deadline:
            state["harness"].drain()
            time.sleep(0.002)
        context.check_deadline()
        assert terminal, "export command never reached a terminal state"
        return terminal[0]

    def export_what_i_see(context: Any) -> None:
        table: Any = state["table"]
        artifacts: Any = context.adapters("artifacts")
        destination = artifacts.root / "export-what-i-see.json"
        result = state["harness"].commands.invoke(
            "model.export",
            {
                "format": "json",
                "destination": str(destination),
                "scope": "export-what-I-see",
            },
            CommandContext(target=table),
        )
        terminal = _await(context, result.correlation_id)
        context.assert_equal(
            "what-i-see-command-completes",
            {"format": "json", "rows": 3, "status": "completed"},
            {
                "format": terminal.value["format"],
                "rows": terminal.value["rowCount"],
                "status": terminal.status.value,
            },
        )
        payload = destination.read_text(encoding="utf-8")
        artifacts.record_file("export-what-i-see.json")
        # The filter "1" matches ids and names (r01, node-14, node-31) and
        # the DESC sort by name orders the projection; export-what-I-see
        # serializes exactly that visible projection.
        context.assert_equal(
            "what-i-see-is-filtered-sorted-visible-projection",
            '[{"id":"r02","name":"node-31"},{"id":"r01","name":"node-22"},'
            '{"id":"r00","name":"node-14"}]',
            payload.strip(),
        )
        context.assert_equal(
            "what-i-see-excludes-undeclared-fields",
            False,
            "api_token" in payload or "secret" in payload,
        )

    def export_all_scope(context: Any) -> None:
        table: Any = state["table"]
        artifacts: Any = context.adapters("artifacts")
        destination = artifacts.root / "export-all.json"
        result = state["harness"].commands.invoke(
            "model.export",
            {
                "format": "json",
                "destination": str(destination),
                "scope": "export-all",
                "force": True,
            },
            CommandContext(target=table),
        )
        terminal = _await(context, result.correlation_id)
        context.assert_equal(
            "export-all-command-completes",
            {"format": "json", "rows": 6, "status": "completed"},
            {
                "format": terminal.value["format"],
                "rows": terminal.value["rowCount"],
                "status": terminal.status.value,
            },
        )
        payload = destination.read_text(encoding="utf-8")
        artifacts.record_file("export-all.json")
        rows = json.loads(payload)
        # Export-all keeps every row and every model column except the
        # fields the declared redaction policy excludes: `api_token` is out
        # in both scopes, so exports carry declared opt-in fields only.
        context.assert_equal(
            "export-all-carries-every-row-with-declared-fields-only",
            {
                "count": 6,
                "fields": ["id", "name", "score"],
                "secrets_absent": True,
            },
            {
                "count": len(rows),
                "fields": sorted(rows[0]),
                "secrets_absent": "secret" not in payload,
            },
        )
        audit = state["harness"].operator_audit.records[-1].to_json()
        context.assert_equal(
            "export-is-audited",
            {
                "event": "data.export",
                "operation": "model.export",
                "status": "succeeded",
            },
            {
                "event": audit["event"],
                "operation": audit["operation"],
                "status": audit["outcome"]["status"],
            },
        )
        context.assert_equal(
            "export-audit-commits-payload-digest",
            True,
            isinstance(audit["payloadDigest"], str)
            and len(audit["payloadDigest"]) > 0,
        )

    def silent_overwrite_refused(context: Any) -> None:
        table: Any = state["table"]
        artifacts: Any = context.adapters("artifacts")
        destination = artifacts.root / "export-what-i-see.json"
        before = destination.read_text(encoding="utf-8")
        result = state["harness"].commands.invoke(
            "model.export",
            {
                "format": "json",
                "destination": str(destination),
                "scope": "export-all",
            },
            CommandContext(target=table),
        )
        terminal = _await(context, result.correlation_id)
        context.assert_equal(
            "overwrite-without-force-fails",
            "failed",
            terminal.status.value,
        )
        context.assert_equal(
            "refused-overwrite-leaves-file-untouched",
            before,
            destination.read_text(encoding="utf-8"),
        )
        context.assert_equal(
            "failed-export-is-audited",
            "failed",
            state["harness"].operator_audit.records[-1]
            .to_json()["outcome"]["status"],
        )

    def cleanup(context: Any) -> None:
        del context
        state["harness"].close()
        state.clear()

    return ScenarioDefinition(
        id="AC-07-EXPORT",
        title="Export scope, declared-field projection, audit, overwrite refusal",
        family="AC-DATA",
        requirements=(
            "AVUI-SER-028",
            "AVUI-TEST-029",
            "AVUI-TEST-032",
        ),
        profile=PROFILE,
        implementation="python",
        capabilities=("headless",),
        setup=setup,
        steps=(
            Step(id="export-what-i-see", run=export_what_i_see),
            Step(id="export-all-scope", run=export_all_scope),
            Step(id="silent-overwrite-refused", run=silent_overwrite_refused),
        ),
        cleanup=cleanup,
        timeout_ms=60_000,
    )


def build_registry() -> ScenarioRegistry:
    registry = ScenarioRegistry()
    registry.register(build_selection_scenario())
    registry.register(build_eviction_scenario())
    registry.register(build_export_scenario())
    return registry


def run_ac07_scenario(
    scenario_id: str,
    *,
    artifacts: Any = None,
    result_path: Any = None,
) -> dict[str, Any]:
    """Run one AC-07 scenario; the export scenario needs an artifact dir."""

    from framework.runner import StepClock, run_scenario

    return run_scenario(
        build_registry(),
        scenario_id,
        environment=ac07_environment(),
        current_milestone=MILESTONE,
        supported_capabilities=("headless", "virtual-time"),
        clock=StepClock(),
        adapters={"artifacts": artifacts} if artifacts is not None else None,
        artifacts=artifacts,
        result_path=result_path,
    )


__all__ = [
    "MILESTONE",
    "PROFILE",
    "ac07_environment",
    "build_eviction_scenario",
    "build_export_scenario",
    "build_registry",
    "build_selection_scenario",
    "run_ac07_scenario",
]
