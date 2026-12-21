"""Column, filtering, interaction, and virtualization parity for Table
(AVUI-WID-018, AVUI-WID-019, AVUI-WID-021, AVUI-WID-029), plus the
built-in lazy row provider (AVUI-WID-028, AVUI-WID-030, AVUI-DAT-031).

Intrinsic column widths via shared text_width (AVUI-TXT-013) and
viewport-only paint over a 100k model (AVUI-PERF-002)."""

from __future__ import annotations

from dataclasses import dataclass, replace
import json
from pathlib import Path
import threading
import time
from typing import cast

import pytest

from writer_wait import drain_until

from avui.commands import CommandContext, CommandRegistry, CommandResult, CommandStatus
from avui.control import AuditLog
from avui.core import Point, Rect, Size
from avui.data import ColumnMeta, MergePolicy, ModelError, TableModel, TransformExecutor
from avui.errors import ArgumentError
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.layout import Length
from avui.persistence import ExportService
from avui.render import Attr, Canvas, Painter, Style
from avui.runtime import (
    Event,
    EventEmitter,
    Lane,
    Message,
    RuntimeQueue,
    Scheduler,
    ThreadExecutor,
    VirtualClock,
    lane_capacity,
)
from avui.widget import (
    ItemRendererRegistry,
    PresentationState,
    PropertyError,
    WidgetConfig,
    WidgetError,
    WidgetRegistry,
    WidgetTree,
    WidgetTreeConfig,
)
from avui.widgets import (
    BASELINE_WIDGET_NAMES,
    DEFAULT_AUTO_SAMPLE_BOUND,
    MAX_TABLE_FILTER_BYTES,
    Table,
    TableCellKey,
    TableConditionalStyle,
    TableExtraCellPolicy,
    TableFilterMode,
    TableNulls,
    TablePredicateOp,
    TableSelectionMode,
    TableSortDescriptor,
    TableSortDirection,
    register_baseline_widgets,
)
from avui.widgets.table import LazyTableModel
from avui.widgets.virtualization import MAX_ROW_COUNT


def standard_columns() -> tuple[ColumnMeta, ...]:
    return (
        ColumnMeta("id", "string", "fixed(3)"),
        ColumnMeta("name", "string", "fixed(8)"),
        ColumnMeta("score", "int", "fixed(5)"),
    )


def row(identifier: object, name: str, score: object) -> dict[str, object]:
    return {"id": identifier, "name": name, "score": score}


def table_model(identifier: str = "rows", capacity: int = 100_000) -> TableModel:
    model = TableModel(identifier, "id", standard_columns(), buffer_capacity=capacity)
    outcome = model.apply_merge(
        [
            row("a", "apple", 2),
            row("b", "banana", None),
            row("c", "cherry", 1),
            row("d", "date", 1),
        ],
        MergePolicy.REPLACE,
    )
    assert outcome.ok
    return model


@dataclass(slots=True)
class Harness:
    tree: WidgetTree
    queue: RuntimeQueue
    clock: VirtualClock
    scheduler: Scheduler
    emitter: EventEmitter
    commands: CommandRegistry
    focus: FocusManager
    router: EventRouter
    renderers: ItemRendererRegistry
    events: list[Event]
    diagnostics: list[str]

    def mount(self, table: Table, width: int = 16, height: int = 4) -> Table:
        self.tree.mount_root(table)
        table.measure(Size(width, height))
        table.arrange(Rect.from_xywh(0, 0, width, height))
        self.queue.drain()
        self.focus.push_scope(ScopeConfig("main", table))
        assert self.focus.focused is table
        return table

    def key(self, value: str) -> Event:
        return self.emitter.emit("input.key.pressed", {"key": value, "repeat": False})

    def mouse(
        self,
        event_type: str,
        x: int,
        y: int,
        dx: int = 0,
        dy: int = 0,
    ) -> Event:
        return self.emitter.emit(
            event_type,
            {
                "x": x,
                "y": y,
                "button": "left",
                "delta_x": dx,
                "delta_y": dy,
                "capture": False,
            },
        )


def harness(
    export_service: ExportService | None = None,
    operator_audit: AuditLog | None = None,
) -> Harness:
    clock = VirtualClock()
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "table-test")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    renderers = ItemRendererRegistry()
    events: list[Event] = []
    diagnostics: list[str] = []
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            command_registry=commands,
            focus_manager=focus,
            router=router,
            item_renderer_registry=renderers,
            export_service=export_service,
            operator_audit=operator_audit,
            event_sink=events.append,
            diagnostic_sink=diagnostics.append,
        )
    )
    return Harness(
        tree,
        queue,
        clock,
        scheduler,
        emitter,
        commands,
        focus,
        router,
        renderers,
        events,
        diagnostics,
    )


def paint(table: Table, width: int, height: int) -> tuple[list[str], Canvas]:
    table.measure(Size(width, height))
    table.arrange(Rect.from_xywh(0, 0, width, height))
    canvas = Canvas(Size(width, height))
    table.paint(Painter(canvas, canvas.bounds))
    return (
        [
            "".join(canvas.cell(Point(x, y)).grapheme for x in range(width))
            for y in range(height)
        ],
        canvas,
    )


def test_defaults_validation_owned_model_and_registration() -> None:
    table = Table(WidgetConfig("table"))
    assert table.type_name == "Table"
    assert table.style_role == "table"
    assert table.focusable
    assert table.owns_model and table.model.id == "table.model"
    assert table.model.declared_key == "id"
    assert table.selection_mode is TableSelectionMode.ROW
    assert table.filter_mode is TableFilterMode.SUBSTRING
    assert table.presentation_state is PresentationState.EMPTY
    assert {field.key for field in table.persistence_fields} == {
        "columns",
        "column_order",
        "sort",
        "selection_keys",
    }
    columns_field = next(
        field for field in table.persistence_fields if field.key == "columns"
    )
    assert columns_field.type == "column-widths"
    assert columns_field.default == "auto"
    with pytest.raises(PropertyError, match="selection"):
        table.selection_mode_property.set("many")
    with pytest.raises(PropertyError, match="filter_mode"):
        table.filter_mode_property.set("fuzzy")
    with pytest.raises(PropertyError, match="pin_columns"):
        table.pin_columns_property.set(-1)
    with pytest.raises(PropertyError, match="row_renderer"):
        table.row_renderer_property.set("unnamespaced")
    table.set_filter("x" * (MAX_TABLE_FILTER_BYTES + 20))
    assert len(table.filter.encode()) == MAX_TABLE_FILTER_BYTES

    registry = WidgetRegistry()
    result = register_baseline_widgets(registry)
    assert result.ok and "table" in BASELINE_WIDGET_NAMES
    registration = registry.lookup("table")
    assert registration is not None and registration.focusable
    factory = registration.configured_factory
    assert factory is not None
    assert isinstance(factory(WidgetConfig("factory")), Table)


def test_counts_footer_and_inspection_surface_model_loss() -> None:
    source = TableModel(
        "bounded",
        "id",
        standard_columns(),
        buffer_capacity=2,
    )
    outcome = source.apply_merge(
        [row("a", "alpha", 1), row("b", "beta", 2), row("c", "gamma", 3), {}],
        MergePolicy.UPSERT,
    )
    assert outcome.malformed == 1 and source.buffer.dropped == 1
    table = Table(WidgetConfig("bounded-table"), source)
    table.show_counts_property.set(True)

    rows, _canvas = paint(table, 48, 4)
    assert "1 dropped" in rows[-1]
    assert "1 malformed" in rows[-1]
    counters = table.inspect()["table"]["model_counters"]
    assert counters["capacity"] == 2
    assert counters["dropped"] == 1
    assert counters["malformed"] == 1


def test_persistence_adapters_round_trip_compound_table_state() -> None:
    model = TableModel(
        "table-model",
        "id",
        [
            ColumnMeta("id", "string", "fixed(3)"),
            ColumnMeta("name", "string", "fixed(8)"),
            ColumnMeta("score", "int", "fixed(5)"),
        ],
    )
    assert model.apply_merge(
        [
            {"id": "a", "name": "alpha", "score": 1},
            {"id": "b", "name": "beta", "score": 2},
        ],
        MergePolicy.REPLACE,
    ).ok
    table = Table(WidgetConfig("table"), model)

    assert table.resize_column("name", 17)
    assert table.capture_persistence_field("columns") == {"name": 17}
    table.restore_persistence_field("columns", "auto")
    assert table.capture_persistence_field("columns") == "auto"

    table.restore_persistence_field("column_order", ["score", "id"])
    assert [column.key for column in table.columns] == ["score", "id", "name"]

    table.restore_persistence_field(
        "sort",
        [{"column": "score", "direction": "desc", "nulls": "last"}],
    )
    assert table.sorting == (
        TableSortDescriptor("score", TableSortDirection.DESC, TableNulls.LAST),
    )

    table.restore_persistence_field("selection_keys", ["b", "missing"])
    assert table.capture_persistence_field("selection_keys") == ["b"]


def test_empty_injected_model_is_retained() -> None:
    source = TableModel("empty", "key", (ColumnMeta("key", "int", "fixed(4)"),))
    table = Table(WidgetConfig("injected"), source)
    assert table.model is source and not table.owns_model
    outcome = source.apply_merge([{"key": 0}], MergePolicy.APPEND)
    assert outcome.ok and table.cursor_key == 0


def test_header_rows_cursor_selection_and_grid_are_exact() -> None:
    model = TableModel(
        "golden",
        "id",
        (
            ColumnMeta("id", "string", "fixed(3)"),
            ColumnMeta("name", "string", "fixed(5)"),
        ),
    )
    assert model.apply_merge(
        [{"id": "a", "name": "apple"}, {"id": "b", "name": "pear"}],
        MergePolicy.REPLACE,
    ).ok
    table = Table(WidgetConfig("golden"), model)
    assert table.toggle_selection()
    rows, canvas = paint(table, 8, 3)
    assert rows == ["id name ", "a  apple", "b  pear "]
    assert canvas.cell(Point(0, 0)).style.attrs & Attr.BOLD
    assert canvas.cell(Point(0, 1)).style.attrs & Attr.REVERSE
    assert canvas.cell(Point(0, 1)).style.attrs & Attr.UNDERLINE

    table.grid_property.set(True)
    assert paint(table, 9, 3)[0][0] == "id \N{BOX DRAWINGS LIGHT VERTICAL}name "


def test_multikey_sort_null_policy_and_selection_use_stable_keys() -> None:
    source = table_model()
    runtime = harness()
    table = runtime.mount(Table(WidgetConfig("table"), source))
    table.set_selection_mode(TableSelectionMode.MULTI_ROW)
    table.move_cursor(0, 1)
    assert table.toggle_selection() and table.row_selection == ("b",)
    assert table.set_sort(
        (
            TableSortDescriptor("score", nulls=TableNulls.LAST),
            TableSortDescriptor("name", TableSortDirection.DESC),
        )
    )
    assert table.sorting_active
    assert drain_until(runtime.queue, lambda: not table.sorting_active)
    assert not table.sorting_active
    assert [
        cast(dict[str, object], source._record_ref(index))["id"]
        for index in table.index_vector
    ] == [
        "d",
        "c",
        "a",
        "b",
    ]
    assert table.row_selection == ("b",)
    assert runtime.events[-1].type == "table.sort_changed"


def test_sorting_runs_off_writer_and_completes_asynchronously() -> None:
    source = table_model()
    runtime = harness()
    executor = TransformExecutor(max_workers=1, max_pending=2)
    worker_entered = threading.Event()
    release_worker = threading.Event()

    def block_worker() -> None:
        worker_entered.set()
        release_worker.wait(timeout=2.0)

    assert executor.submit(block_worker)
    assert worker_entered.wait(timeout=2.0)
    try:
        table = Table(WidgetConfig("table"), source)
        table.set_sort_executor(executor)
        runtime.mount(table)
        assert table.set_sort((TableSortDescriptor("name", TableSortDirection.DESC),))
        assert table.sorting_active

        writer_message_ran = False

        def mark_writer_message() -> None:
            nonlocal writer_message_ran
            writer_message_ran = True

        runtime.queue.post(Message(Lane.INTERNAL, mark_writer_message))
        runtime.queue.drain()
        assert writer_message_ran
        assert table.sorting_active

        release_worker.set()
        assert drain_until(runtime.queue, lambda: not table.sorting_active)
        assert [
            cast(dict[str, object], source._record_ref(index))["id"]
            for index in table.index_vector
        ] == ["d", "c", "b", "a"]
    finally:
        release_worker.set()
        executor.shutdown()


def test_sort_worker_saturation_never_falls_back_to_writer() -> None:
    source = table_model()
    runtime = harness()
    executor = TransformExecutor(max_workers=1, max_pending=1)
    worker_entered = threading.Event()
    release_worker = threading.Event()

    def block_worker() -> None:
        worker_entered.set()
        release_worker.wait(timeout=2.0)

    assert executor.submit(block_worker)
    assert worker_entered.wait(timeout=2.0)
    try:
        table = Table(WidgetConfig("table"), source)
        table.set_sort_executor(executor)
        runtime.mount(table)
        before = table.index_vector
        assert not table.set_sort(
            (TableSortDescriptor("name", TableSortDirection.DESC),)
        )
        assert table.index_vector == before
        assert not table.sorting_active
        assert table.sorting == ()
        assert "busy" in table.sort_error
        rejected = runtime.commands.invoke(
            "table.sort",
            {"column": "name", "direction": "desc"},
            CommandContext(target=table),
        )
        assert rejected.status is CommandStatus.FAILED
        assert "busy" in rejected.error
    finally:
        release_worker.set()
        executor.shutdown()


def test_sort_timeout_fails_pending_command_and_discards_late_completion() -> None:
    source = table_model()
    runtime = harness()
    executor = TransformExecutor(max_workers=1, max_pending=2)
    worker_entered = threading.Event()
    release_worker = threading.Event()

    def block_worker() -> None:
        worker_entered.set()
        release_worker.wait(timeout=2.0)

    assert executor.submit(block_worker)
    assert worker_entered.wait(timeout=2.0)
    try:
        table = Table(WidgetConfig("table"), source)
        table.set_sort_executor(executor)
        table.set_sort_timeout_ms(25)
        runtime.mount(table)
        before = table.index_vector
        sorting = runtime.commands.invoke(
            "table.sort",
            {"column": "name", "direction": "desc"},
            CommandContext(target=table),
        )
        assert sorting.status is CommandStatus.PENDING
        assert runtime.commands.pending_count == 1
        assert table.sorting_active

        runtime.clock.advance_ms(25)
        runtime.scheduler.run_due()
        runtime.queue.drain()
        assert not table.sorting_active
        assert runtime.commands.pending_count == 0
        assert table.sorting == ()
        assert "timed out" in table.sort_error
        assert table.sort_counters.submitted == 1
        assert table.sort_counters.timed_out == 1
        assert table.sort_counters.late_discarded == 1

        release_worker.set()
        assert drain_until(runtime.queue, lambda: executor.counters.completed == 2)
        runtime.queue.drain()
        assert table.index_vector == before
        assert table.sort_counters.completed == 0
    finally:
        release_worker.set()
        executor.shutdown()


def test_rejected_sort_completion_recovers_at_deadline() -> None:
    source = table_model()
    runtime = harness()
    executor = TransformExecutor(max_workers=1, max_pending=2)
    worker_entered = threading.Event()
    release_worker = threading.Event()

    def block_worker() -> None:
        worker_entered.set()
        release_worker.wait(timeout=2.0)

    assert executor.submit(block_worker)
    assert worker_entered.wait(timeout=2.0)
    try:
        table = Table(WidgetConfig("table"), source)
        table.set_sort_executor(executor)
        table.set_sort_timeout_ms(25)
        runtime.mount(table)
        assert table.set_sort((TableSortDescriptor("name", TableSortDirection.DESC),))
        runtime.queue.set_shutdown_admission(True)
        release_worker.set()
        deadline = time.monotonic() + 2
        while table.sort_counters.queue_rejected != 1 and time.monotonic() < deadline:
            time.sleep(0.001)
        assert table.sort_counters.queue_rejected == 1
        assert table.sorting_active

        runtime.queue.set_shutdown_admission(False)
        runtime.clock.advance_ms(25)
        runtime.scheduler.run_due()
        runtime.queue.drain()
        assert not table.sorting_active
        assert table.sort_counters.timed_out == 1
        assert "timed out" in table.sort_error
    finally:
        runtime.queue.set_shutdown_admission(False)
        release_worker.set()
        executor.shutdown()


def test_global_column_filters_negation_and_regex_errors_stay_inline() -> None:
    source = table_model()
    runtime = harness()
    table = runtime.mount(Table(WidgetConfig("table"), source))
    assert table.set_column_filter("name", "a")
    assert table.visible_row_count == 3
    table.set_filter("1")
    assert table.visible_row_count == 1
    matched = cast(dict[str, object], source._record_ref(table.index_vector[0]))
    assert matched["id"] == "d"

    table.set_filter("")
    table.set_filter_mode(TableFilterMode.REGEX)
    assert table.set_column_filter("name", "!^b")
    assert table.visible_row_count == 3
    assert runtime.events[-1].type == "table.filter_changed"
    assert not table.set_column_filter("name", "[unterminated")
    assert table.filter_error
    assert table.presentation_state is PresentationState.ERROR
    assert "(error)" in paint(table, 20, 1)[0][0]


def test_binding_filter_shapes_are_atomic_observable_and_validated() -> None:
    table = Table(WidgetConfig("binding"), table_model())
    observations = 0

    def observe() -> None:
        nonlocal observations
        observations += 1

    observer = table.add_binding_filter_observer(observe)
    assert table.assign_binding_filter({"name": "a"}) == (True, "")
    first_value: object = table.binding_filter_value
    assert first_value == {"name": "a"}
    assert table.filter == "" and observations == 1
    assert table.assign_binding_filter("cherry") == (True, "")
    second_value: object = table.binding_filter_value
    assert second_value == "cherry"
    assert table.column_filters == {} and observations == 2
    assert table.assign_binding_filter({"unknown": "x"})[0] is False
    unchanged_value: object = table.binding_filter_value
    assert unchanged_value == "cherry"
    assert table.remove_binding_filter_observer(observer)


def test_binding_filter_observer_may_remove_itself_during_delivery() -> None:
    table = Table(WidgetConfig("binding"), table_model())
    calls = 0
    observer = 0

    def observe() -> None:
        nonlocal calls
        calls += 1
        assert table.remove_binding_filter_observer(observer)

    observer = table.add_binding_filter_observer(observe)
    assert table.assign_binding_filter("apple") == (True, "")
    assert table.assign_binding_filter("banana") == (True, "")
    assert calls == 1


def test_two_dimensional_keyboard_pointer_selection_and_activation_converge() -> None:
    source = table_model()
    runtime = harness()
    table = Table(WidgetConfig("table"), source)
    table.set_selection_mode(TableSelectionMode.CELL)
    runtime.mount(table, 20, 4)
    runtime.router.dispatch_input(runtime.key("Down"))
    runtime.router.dispatch_input(runtime.key("Right"))
    assert table.cursor_key == "b" and table.cursor_column == "name"
    runtime.router.dispatch_input(runtime.key("Space"))
    assert runtime.events[-1].type == "table.selection_changed"
    assert TableCellKey("b", "name") in table.cell_selection
    runtime.router.dispatch_input(runtime.key("Enter"))
    assert runtime.events[-1].type == "table.cell_activated"
    assert runtime.events[-1].payload["value"] == "banana"

    runtime.router.dispatch_input(runtime.mouse("input.mouse.pressed", 5, 0))
    assert table.sorting_active
    assert drain_until(runtime.queue, lambda: not table.sorting_active)
    assert runtime.events[-1].type == "table.sort_changed"
    runtime.router.dispatch_input(runtime.mouse("input.mouse.pressed", 12, 2))
    assert table.cursor_column == "score"

    old_name_width = table.resolved_widths["name"]
    runtime.router.dispatch_input(runtime.mouse("input.mouse.pressed", 11, 0))
    runtime.router.dispatch_input(runtime.mouse("input.mouse.moved", 13, 0))
    runtime.router.dispatch_input(runtime.mouse("input.mouse.released", 13, 0))
    assert table.resolved_widths["name"] == old_name_width + 2


def test_sampled_autowidth_is_sticky_until_visible_overflow_debounce() -> None:
    source = TableModel(
        "auto",
        "id",
        (
            ColumnMeta("id", "string", "fixed(3)"),
            ColumnMeta("name", "string", "auto"),
        ),
        buffer_capacity=10_000,
    )
    assert source.apply_merge(
        [{"id": str(index), "name": "row"} for index in range(2000)],
        MergePolicy.REPLACE,
    ).ok
    runtime = harness()
    table = runtime.mount(Table(WidgetConfig("auto"), source), 30, 3)
    paint(table, 30, 3)
    assert table.sampled_row_count == DEFAULT_AUTO_SAMPLE_BOUND
    before = table.resolved_widths["name"]

    assert source.apply_merge(
        [{"id": "z", "name": "a-very-long-new-value"}], MergePolicy.APPEND
    ).ok
    assert table.resolved_widths["name"] == before
    table.move_cursor_edge(True, True)
    assert table.inspect()["table"]["overflow_recompute_pending"]
    runtime.clock.advance_ms(120)
    assert runtime.scheduler.run_due() == 1
    runtime.queue.drain()
    assert table.resolved_widths["name"] > before
    assert table.sampled_row_count <= DEFAULT_AUTO_SAMPLE_BOUND


def test_widest_first_shrink_stops_at_minima_and_pinned_column_is_frozen() -> None:
    source = TableModel(
        "wide",
        "a",
        tuple(ColumnMeta(key, "string", "fixed(6)") for key in "abc"),
    )
    assert source.apply_merge([{"a": "A", "b": "B", "c": "C"}], MergePolicy.REPLACE).ok
    table = Table(WidgetConfig("wide"), source)
    table.set_columns([replace(column, min_width=4) for column in table.columns])
    table.pin_columns_property.set(1)
    paint(table, 10, 2)
    assert table.resolved_widths == {"a": 4, "b": 4, "c": 4}
    table.move_cursor_edge(False, True)
    assert table.horizontal_scroll > 0
    assert paint(table, 10, 2)[0][1][:4] == "A   "


def test_large_model_paints_cell_renderer_for_viewport_only() -> None:
    source = TableModel(
        "large",
        "id",
        (
            ColumnMeta("id", "int", "fixed(6)"),
            ColumnMeta("label", "string", "fixed(10)"),
        ),
        buffer_capacity=100_000,
    )
    assert source.apply_merge(
        [{"id": index, "label": f"row-{index}"} for index in range(100_000)],
        MergePolicy.REPLACE,
    ).ok
    runtime = harness()
    rendered = 0

    def render_cell(context: dict[str, object]) -> str:
        nonlocal rendered
        rendered += 1
        return str(context["value"])

    assert runtime.renderers.add("app.cell", render_cell)
    table = Table(WidgetConfig("large"), source)
    columns = list(table.columns)
    columns[1] = replace(columns[1], cell_renderer="app.cell")
    table.set_columns(columns)
    runtime.mount(table, 16, 6)
    rendered = 0
    paint(table, 16, 6)
    assert rendered == 5
    assert table.visible_range.count == 5
    assert table.visible_range.overscan_count == 7


def test_missing_extra_type_and_renderer_failures_are_cell_local() -> None:
    source = table_model()
    assert source.apply_merge(
        [{"id": "x", "score": "not-an-int", "extra": 1}],
        MergePolicy.REPLACE,
    ).ok
    table = Table(WidgetConfig("table"), source)
    table.extra_cells_property.set(TableExtraCellPolicy.SURFACE.value)
    table.set_conditional_styles(
        (
            TableConditionalStyle(
                "score",
                TablePredicateOp.EQUAL,
                "not-an-int",
                replace(Style(), attrs=Attr.BOLD),
            ),
        )
    )
    rows, _canvas = paint(table, 20, 2)
    assert "\N{EM DASH}" in rows[1]
    assert "!" in rows[1]
    assert "[+" in rows[1]
    assert table.presentation_state is PresentationState.NORMAL
    assert table.inspect()["accessibility"]["rows"][0]["cells"][2]["error"]


def test_malformed_rows_use_sequence_surrogates_without_collisions() -> None:
    source = TableModel(
        "malformed",
        "id",
        (ColumnMeta("id"), ColumnMeta("name", "string")),
    )
    assert source.apply_merge(
        [{"name": "first"}, ["not", "an", "object"], {"id": "ok"}],
        MergePolicy.REPLACE,
    ).ok
    table = Table(WidgetConfig("malformed"), source)
    assert table.cursor_key == {"$seq": 0}
    assert table.toggle_selection()
    table.move_cursor(0, 1)
    assert table.cursor_key == {"$seq": 1}
    assert table.row_selection == ({"$seq": 0},)


@pytest.mark.parametrize("stable_key", (0, False, ""))
def test_falsey_cursor_identity_survives_filtering(stable_key: object) -> None:
    source = TableModel(
        "falsey",
        "id",
        (ColumnMeta("id"), ColumnMeta("name", "string")),
    )
    assert source.apply_merge(
        [
            {"id": stable_key, "name": "target"},
            {"id": "other", "name": "visible"},
        ],
        MergePolicy.REPLACE,
    ).ok
    table = Table(WidgetConfig("falsey"), source)
    assert table.cursor_key == stable_key
    table.set_filter("visible")
    assert table.cursor_key == "other"
    assert table.cursor_identity == stable_key
    table.set_filter("")
    assert table.cursor_key == stable_key
    assert type(table.cursor_key) is type(stable_key)


def test_resize_autowidth_export_and_handlers_detach_cleanly(tmp_path: Path) -> None:
    source = table_model()
    runtime = harness()
    table = runtime.mount(Table(WidgetConfig("table"), source))
    assert table.resize_column("name", 4)
    assert table.resolved_widths["name"] == 4
    assert table.request_autowidth("name")
    assert table.resolved_widths["name"] >= 6
    table.set_filter("a")

    context = CommandContext(target=table)
    sorting = runtime.commands.invoke(
        "table.sort", {"column": "name", "direction": "desc"}, context
    )
    assert sorting.status is CommandStatus.PENDING
    assert runtime.commands.pending_count == 1
    assert drain_until(runtime.queue, lambda: runtime.commands.pending_count == 0)
    assert runtime.commands.pending_count == 0
    destination = tmp_path / "visible.json"
    result = runtime.commands.invoke(
        "model.export",
        {
            "format": "json",
            "destination": str(destination),
            "scope": "export-what-I-see",
        },
        context,
    )
    assert result.status is CommandStatus.PENDING
    terminal: list[CommandResult] = []
    assert runtime.commands.observe_pending(result.correlation_id, terminal.append)
    assert drain_until(runtime.queue, lambda: bool(terminal))
    assert terminal[0].status is CommandStatus.COMPLETED
    assert terminal[0].value["rowCount"] == 3
    assert [record["name"] for record in json.loads(destination.read_text())] == [
        "date",
        "banana",
        "apple",
    ]
    audit = runtime.tree.operator_audit.records[-1]
    assert audit.event == "data.export"
    assert audit.operation == "model.export"
    assert audit.target == table.address
    assert audit.status == "succeeded"

    original = destination.read_text()
    denied = runtime.commands.invoke(
        "model.export",
        {
            "format": "json",
            "destination": str(destination),
            "scope": "export-all",
        },
        context,
    )
    denied_terminal: list[CommandResult] = []
    assert denied.status is CommandStatus.PENDING
    assert runtime.commands.observe_pending(
        denied.correlation_id, denied_terminal.append
    )
    assert drain_until(runtime.queue, lambda: bool(denied_terminal))
    assert denied_terminal[0].status is CommandStatus.FAILED
    assert "force" in denied_terminal[0].error
    assert destination.read_text() == original
    assert runtime.tree.operator_audit.records[-1].status == "failed"

    forced = runtime.commands.invoke(
        "model.export",
        {
            "format": "json",
            "destination": str(destination),
            "scope": "export-all",
            "force": True,
        },
        context,
    )
    forced_terminal: list[CommandResult] = []
    assert forced.status is CommandStatus.PENDING
    assert runtime.commands.observe_pending(
        forced.correlation_id, forced_terminal.append
    )
    assert drain_until(runtime.queue, lambda: bool(forced_terminal))
    assert forced_terminal[0].status is CommandStatus.COMPLETED
    assert [record["name"] for record in json.loads(destination.read_text())] == [
        "apple",
        "banana",
        "cherry",
        "date",
    ]

    detached = runtime.tree.unmount("table")
    runtime.queue.drain()
    assert detached is table
    assert not runtime.commands.is_enabled("table.cursor_move", context)


def test_tree_close_cancels_pending_widget_export_before_services(
    tmp_path: Path,
) -> None:
    executor = ThreadExecutor(1, 8)
    blocker_started = threading.Event()
    release_blocker = threading.Event()

    def block_worker() -> None:
        blocker_started.set()
        release_blocker.wait(2.0)

    assert executor.try_submit(block_worker)
    assert blocker_started.wait(1.0)
    exports = ExportService(executor)
    audit = AuditLog()
    runtime = harness(exports, audit)
    table = runtime.mount(Table(WidgetConfig("table"), table_model()))
    destination = tmp_path / "cancelled.json"
    context = CommandContext(target=table)
    result = runtime.commands.invoke(
        "model.export",
        {
            "format": "json",
            "destination": str(destination),
            "scope": "export-all",
        },
        context,
    )
    terminal: list[CommandResult] = []
    assert result.status is CommandStatus.PENDING
    assert runtime.commands.observe_pending(result.correlation_id, terminal.append)
    assert table._export_controller.active_count == 1

    try:
        assert runtime.tree.close() == (table,)
        assert len(terminal) == 1
        assert terminal[0].status is CommandStatus.FAILED
        assert "unmounted" in terminal[0].error
        assert runtime.commands.pending_count == 0
        assert table._export_controller.active_count == 0
        assert audit.records[-1].event == "data.export"
        assert audit.records[-1].status == "failed"
        assert not destination.exists()
        assert runtime.tree.dispose(table)
    finally:
        release_blocker.set()
        executor.shutdown()
        exports.close()
        audit.close()

    assert not destination.exists()
    assert not tuple(tmp_path.glob(".cancelled.json.tmp-*"))


def test_widget_export_recovers_when_provider_completion_is_evicted(
    tmp_path: Path,
) -> None:
    runtime = harness()
    table = runtime.mount(Table(WidgetConfig("table"), table_model()))
    destination = tmp_path / "recovered.json"
    context = CommandContext(target=table)
    result = runtime.commands.invoke(
        "model.export",
        {
            "format": "json",
            "destination": str(destination),
            "scope": "export-all",
        },
        context,
    )
    terminal: list[CommandResult] = []
    assert result.status is CommandStatus.PENDING
    assert runtime.commands.observe_pending(result.correlation_id, terminal.append)

    # Do not drain here. The assertion needs the original completion
    # still in the provider lane so that the following flood evicts it.
    deadline = time.monotonic() + 15.0
    while runtime.queue.depth(Lane.PROVIDER) != 1 and time.monotonic() < deadline:
        time.sleep(0.001)
    assert runtime.queue.depth(Lane.PROVIDER) == 1
    for index in range(lane_capacity(Lane.PROVIDER)):
        runtime.queue.post(
            Message(
                Lane.PROVIDER,
                lambda: None,
                coalesce_key=f"export-recovery-filler:{index}",
            )
        )
    assert runtime.queue.counters(Lane.PROVIDER).dropped == 1

    runtime.clock.advance(50)
    assert runtime.scheduler.run_due() == 1
    runtime.queue.drain()
    assert len(terminal) == 1
    assert terminal[0].status is CommandStatus.COMPLETED
    assert runtime.commands.pending_count == 0
    assert runtime.tree.operator_audit.records[-1].status == "succeeded"
    assert destination.exists()

    runtime.tree.shutdown_unmount_all()


def test_accessibility_uses_logical_positions_and_sort_metadata() -> None:
    source = table_model()
    runtime = harness()
    table = runtime.mount(Table(WidgetConfig("table"), source), 16, 3)
    assert table.set_sort((TableSortDescriptor("name"),))
    assert drain_until(runtime.queue, lambda: not table.sorting_active)
    table.move_cursor_edge(True, True)
    inspected = table.inspect()
    accessibility = inspected["accessibility"]
    assert accessibility["role"] == "grid"
    assert accessibility["row_count"] == 4
    assert len(accessibility["rows"]) == 2
    assert accessibility["rows"][0]["position_in_set"] == 3
    assert accessibility["rows"][1]["position_in_set"] == 4
    assert accessibility["headers"][1]["sort"] == "ascending"


def test_empty_loading_and_all_hidden_column_states_remain_distinct() -> None:
    source = TableModel("empty", "id", (ColumnMeta("id", "string", "fixed(8)"),))
    table = Table(WidgetConfig("empty"), source)
    assert table.presentation_state is PresentationState.EMPTY
    assert paint(table, 10, 1)[0][0] == "(empty)   "
    table.set_presentation_state(PresentationState.LOADING)
    assert paint(table, 10, 1)[0][0] == "loading\N{HORIZONTAL ELLIPSIS}  "
    table.set_columns([replace(table.columns[0], hidden=True, width=Length.cells(8))])
    hidden_state: object = table.presentation_state
    assert hidden_state is PresentationState.ERROR


def lazy_key_text(row: int) -> str:
    return f"row-{row:07d}"


def parse_lazy_row_key(key: object) -> int | None:
    if not isinstance(key, str) or len(key) != 11 or not key.startswith("row-"):
        return None
    digits = key[4:]
    if not digits.isdigit():
        return None
    return int(digits)


def lazy_ledger(row_count: int, *, with_find_key: bool = True) -> LazyTableModel:
    def find_key(key: object) -> int | None:
        row = parse_lazy_row_key(key)
        if row is None or row >= row_count:
            return None
        return row

    return LazyTableModel(
        "lazy-ledger",
        "row",
        (
            ColumnMeta("row", "string", "fixed(12)"),
            ColumnMeta("label", "string", "fixed(10)"),
        ),
        row_count,
        lambda row: {"row": lazy_key_text(row), "label": f"entry {row}"},
        lazy_key_text,
        find_key if with_find_key else None,
    )


def test_lazy_table_million_row_crawl_jump_and_settle() -> None:
    model = lazy_ledger(1_000_000)
    table = Table(model=model, id="lazy-million")
    runtime = harness()
    runtime.mount(table, width=40, height=10)
    assert table.visible_row_count == 1_000_000
    assert table.scroll_row == 0
    assert table.lazy_model is model
    # Mounting a million-row provider materializes almost nothing.
    assert model.materialized_total < 100

    peak = 0
    beats = 0

    def render_frame() -> list[str]:
        nonlocal peak
        model.begin_frame()
        lines, _canvas = paint(table, 40, 10)
        frame = model.frame_materialized
        peak = max(peak, frame)
        assert frame <= table.visible_range.overscan_count
        assert frame < 100
        return lines

    assert table.scroll_rows(3)
    assert table.move_cursor(0, 3)
    beats += 1
    crawled = render_frame()
    assert table.scroll_row == 3
    assert "row-0000003" in crawled[1]

    # Jump: the cursor rides along (a stock Table keeps the cursor row
    # inside the viewport), landing on the jump row itself.
    assert table.move_cursor(0, 999_981 - 3)
    table.scroll_to(999_981)
    beats += 1
    jumped = render_frame()
    assert table.scroll_row == 999_981
    assert table.scroll_anchor == "row-0999981"
    assert "row-0999981" in jumped[1]

    # Settle: identical columns force a rebuild, which re-resolves the keyed
    # scroll anchor — stable identity, not a positional reset.
    table.set_columns(table.columns)
    beats += 1
    settled = render_frame()

    assert beats == 3
    assert table.scroll_row == 999_981
    assert table.scroll_anchor == "row-0999981"
    assert "row-0999981" in settled[1]
    assert 0 < model.materialized_total < 1_000
    assert 0 < peak <= table.visible_range.overscan_count


def test_lazy_table_model_contract_rejects_merges_sort_and_filters() -> None:
    columns = (ColumnMeta("id", "string", "fixed(20)"),)

    def row_at(row: int) -> dict[str, object]:
        return {"id": f"r{row}"}

    def key_at(row: int) -> str:
        return f"r{row}"

    with pytest.raises(ModelError, match="a declared row key is required"):
        LazyTableModel("lazy", "", columns, 8, row_at, key_at)
    with pytest.raises(ModelError, match="expected 1..256 columns"):
        LazyTableModel("lazy", "id", (), 8, row_at, key_at)
    with pytest.raises(ModelError, match="expected 1..256 columns"):
        LazyTableModel(
            "lazy",
            "c0",
            tuple(
                ColumnMeta(f"c{index}", "string", "fixed(4)")
                for index in range(257)
            ),
            8,
            row_at,
            key_at,
        )
    with pytest.raises(ModelError, match="duplicate column 'id'"):
        LazyTableModel("lazy", "id", (columns[0], columns[0]), 8, row_at, key_at)
    with pytest.raises(ModelError, match="no matching column declaration"):
        LazyTableModel("lazy", "key", columns, 8, row_at, key_at)
    with pytest.raises(ModelError, match="32-bit virtualization domain"):
        LazyTableModel("lazy", "id", columns, MAX_ROW_COUNT + 1, row_at, key_at)
    with pytest.raises(ArgumentError, match="non-negative integer"):
        LazyTableModel("lazy", "id", columns, -1, row_at, key_at)
    with pytest.raises(ModelError, match="row_at and key_at"):
        LazyTableModel("lazy", "id", columns, 8, None, key_at)
    with pytest.raises(ModelError, match="row_at and key_at"):
        LazyTableModel("lazy", "id", columns, 8, row_at, None)

    model = LazyTableModel("lazy", "id", columns, 8, row_at, key_at)
    assert model.id == "lazy"
    assert model.declared_key == "id"
    assert model.columns == columns
    assert model.row_count == 8
    assert model.malformed_count == 0
    assert model.key_collisions == 0
    with pytest.raises(IndexError):
        model.record_at(8)
    with pytest.raises(IndexError):
        model.key_at(8)

    junk = LazyTableModel("lazy-junk", "id", columns, 8, row_at, lambda row: None)
    with pytest.raises(ModelError, match="non-null finite JSON scalar"):
        junk.key_at(0)

    outcome = model.apply_merge([{"id": "x"}], MergePolicy.UPSERT)
    assert not outcome.ok
    assert outcome.error == "lazy table model does not accept merges"

    model.begin_frame()
    assert model.frame_materialized == 0
    assert model.record_at(0)["id"] == "r0"
    assert model.record_at(0)["id"] == "r0"
    assert model.record_at(2)["id"] == "r2"
    assert model.frame_materialized == 2
    assert model.materialized_total == 3
    model.begin_frame()
    assert model.frame_materialized == 0
    assert model.materialized_total == 3

    assert not model.has_find_key()
    assert model.find_key("r3") == 3
    assert model.find_key("missing") is None
    assert model.contains_key("r3")
    assert not model.contains_key("missing")

    def parse_indexed(key: object) -> int | None:
        if not isinstance(key, str) or not key.startswith("r"):
            return None
        digits = key[1:]
        if not digits.isdigit():
            return None
        return int(digits)

    indexed = LazyTableModel(
        "lazy-indexed", "id", columns, 8, row_at, key_at, parse_indexed
    )
    assert indexed.has_find_key()
    assert indexed.find_key("r7") == 7
    assert indexed.find_key("r9") == 9  # beyond the declared row count
    assert not indexed.contains_key("r9")

    described = model.to_json()
    assert described["key"] == "id"
    assert len(described["columns"]) == 1
    assert described["columns"][0]["name"] == "id"
    assert described["row_count"] == 8
    assert described["materialized"] == model.materialized_total

    table = Table(model=model, id="lazy-table")
    assert table.lazy_model is model
    with pytest.raises(WidgetError, match="backed by a lazy model"):
        table.model  # property access on a lazy-backed table raises

    runtime = harness()
    runtime.mount(table, width=20, height=4)
    assert table.visible_row_count == 8

    assert not table.set_sort((TableSortDescriptor("id"),))
    assert table.sort_error == "sorting is unavailable over a lazy row provider"
    assert table.sorting == ()
    lines, _canvas = paint(table, 20, 2)
    assert " SORT ERROR" in lines[0]

    with pytest.raises(WidgetError, match="sort restore was rejected"):
        table.restore_persistence_field(
            "sort",
            [{"column": "id", "direction": "asc", "nulls": "last"}],
        )

    table.set_filter("r")
    assert table.filter_error == "filtering is unavailable over a lazy row provider"
    assert not table.set_column_filter("id", "r")
    assert table.filter_error == "filtering is unavailable over a lazy row provider"
    assert table.presentation_state is PresentationState.ERROR
    lines, _canvas = paint(table, 20, 1)
    assert "(error)" in lines[0]

    table.restore_persistence_field("selection_keys", ["r3", "missing"])
    assert table.capture_persistence_field("selection_keys") == ["r3"]

    state = table.inspect()["table"]
    assert state["model"] == "lazy"
    assert state["row_key"] == "id"
    assert state["model_size"] == 8
    counters = state["model_counters"]
    assert counters["capacity"] is None
    assert counters["eviction"] == "none"
    assert counters["dropped"] == 0
    assert counters["ingested"] == 0
    assert counters["summarized"] == 0
    assert counters["malformed"] == 0
    assert counters["key_collisions"] == 0
    assert counters["materialized"] == model.materialized_total

    table.set_column_filter("id", "")
    table.set_filter("")
    assert table.filter_error == ""
    assert table.visible_row_count == 8
    with pytest.raises(ModelError, match="32-bit virtualization domain"):
        model.set_row_count(MAX_ROW_COUNT + 1)
    assert model.row_count == 8
    model.set_row_count(10)
    runtime.queue.drain()
    assert model.row_count == 10
    assert table.visible_row_count == 10


def test_preselected_row_keeps_earlier_rows_visible_until_arrange() -> None:
    source = TableModel("data", "id", (ColumnMeta("id"),))
    assert source.apply_merge([{"id": "a"}, {"id": "b"}], MergePolicy.REPLACE).ok
    table = Table(WidgetConfig("data"), source)
    assert table.move_cursor(0, 1)
    table.arrange(Rect(Point(), Size(42, 12)))
    assert table.visible_range.first == 0
    assert table.cursor_key == "b"
