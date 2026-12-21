"""Key-stable filtering, interaction, and virtualization for ListView
(AVUI-WID-021, AVUI-WID-029)."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
import json
from pathlib import Path
from typing import cast

import pytest

from writer_wait import drain_until

from avui.commands import CommandContext, CommandRegistry, CommandResult, CommandStatus
from avui.core import Lifecycle, Point, Rect, Size
from avui.data import EvictionPolicy, KeyedListModel
from avui.errors import ArgumentError
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.render import Attr, Canvas, Painter
from avui.runtime import (
    Event,
    EventEmitter,
    RuntimeQueue,
    Scheduler,
    VirtualClock,
)
from avui.widget import (
    ItemRendererRegistry,
    PresentationState,
    PropertyError,
    WidgetConfig,
    WidgetRegistry,
    WidgetTree,
    WidgetTreeConfig,
)
from avui.widgets._bounded_regex import BoundedRegex, RegexCompileError
from avui.widgets import (
    BASELINE_WIDGET_NAMES,
    MAX_LIST_FILTER_BYTES,
    MAX_RENDERED_ITEM_BYTES,
    ListFilterCase,
    ListFilterMode,
    ListSelectionMode,
    ListSortMode,
    ListView,
    register_baseline_widgets,
)
from avui.widgets import list_view as list_view_module


def records() -> list[dict[str, object]]:
    return [
        {"id": "a", "label": "apple"},
        {"id": "b", "label": "banana"},
        {"id": "c", "label": "cherry"},
        {"id": "d", "label": "date"},
    ]


def model(identifier: str = "items") -> KeyedListModel:
    output = KeyedListModel(identifier, "id")
    output.replace_all(records())
    return output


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

    def mount(self, view: ListView, width: int = 8, height: int = 3) -> ListView:
        self.tree.mount_root(view)
        view.measure(Size(width, height))
        view.arrange(Rect.from_xywh(0, 0, width, height))
        self.queue.drain()
        self.focus.push_scope(ScopeConfig("main", view))
        assert self.focus.focused is view
        return view

    def key(self, value: str) -> Event:
        return self.emitter.emit("input.key.pressed", {"key": value, "repeat": False})

    def text(self, value: str) -> Event:
        return self.emitter.emit("input.text", {"text": value})

    def mouse(self, event_type: str, y: int, delta_y: int = 0) -> Event:
        return self.emitter.emit(
            event_type,
            {
                "x": 0,
                "y": y,
                "button": "left",
                "delta_x": 0,
                "delta_y": delta_y,
                "capture": False,
            },
        )


def harness() -> Harness:
    clock = VirtualClock()
    queue = RuntimeQueue()
    scheduler = Scheduler(clock, queue)
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "list-view-test")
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


def test_shutdown_exhausts_timer_handlers_and_model_cleanup_after_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = harness()
    source = model()
    view = runtime.mount(ListView(WidgetConfig("list"), source))
    event = runtime.router.dispatch_input(runtime.text("b"))
    assert event.handled
    timer = view._typeahead_timer
    command_handlers = tuple(view._command_handlers)
    router_handlers = tuple(view._router_handlers)
    assert timer is not None
    cancel = runtime.scheduler.cancel
    remove_command = runtime.commands.remove_handler
    remove_router = runtime.router.remove_handler
    calls: list[str] = []

    def hostile_cancel(identifier: int) -> bool:
        calls.append(f"timer:{identifier}")
        cancel(identifier)
        raise RuntimeError(f"timer {identifier} cleanup failed")

    def hostile_command(identifier: int) -> bool:
        calls.append(f"command:{identifier}")
        remove_command(identifier)
        raise ValueError(f"command {identifier} cleanup failed")

    def hostile_router(identifier: int) -> bool:
        calls.append(f"router:{identifier}")
        remove_router(identifier)
        raise LookupError(f"router {identifier} cleanup failed")

    monkeypatch.setattr(runtime.scheduler, "cancel", hostile_cancel)
    monkeypatch.setattr(runtime.commands, "remove_handler", hostile_command)
    monkeypatch.setattr(runtime.router, "remove_handler", hostile_router)
    with pytest.raises(BaseExceptionGroup, match="widget shutdown cleanup failed"):
        runtime.tree.shutdown_unmount_all()

    assert calls == [
        f"timer:{timer}",
        *(f"command:{identifier}" for identifier in command_handlers),
        *(f"router:{identifier}" for identifier in router_handlers),
    ]
    assert timer not in runtime.scheduler._timers
    assert runtime.commands._handlers == []
    assert runtime.router._handlers == []
    assert view._typeahead_timer is None
    assert view._typeahead == ""
    assert view._command_handlers == []
    assert view._router_handlers == []
    assert view._scheduler is None
    assert view._renderers is None
    assert view._commands is None
    assert view._router is None
    assert view._model_subscription == 0
    assert source._observers == []
    assert view.lifecycle is Lifecycle.DISPOSED


def paint(view: ListView, width: int, height: int) -> tuple[list[str], Canvas]:
    view.measure(Size(width, height))
    view.arrange(Rect.from_xywh(0, 0, width, height))
    canvas = Canvas(Size(width, height))
    view.paint(Painter(canvas, canvas.bounds))
    rows = [
        "".join(canvas.cell(Point(x, y)).grapheme for x in range(width))
        for y in range(height)
    ]
    return (rows, canvas)


def test_bounded_regex_supports_the_filter_regular_language() -> None:
    assert BoundedRegex(r"^\w+\s\d{2,3}$").search("agent_7 042").matched
    assert not BoundedRegex(r"^[^a-c]+$").search("badge").matched
    assert BoundedRegex(r"\b(?:cat|dog)+\b").search("a dogcat here").matched
    unicode = BoundedRegex(r"^.(?<tail>clair|cole)$").search("éclair")
    assert unicode.matched and (unicode.start, unicode.end) == (0, 6)
    assert BoundedRegex(r"(a?)*").search("").matched


def test_bounded_regex_budget_aborts_without_backtracking_hang() -> None:
    result = BoundedRegex(r"(a|aa)*z").search("a" * 1000, budget=100)
    assert not result.matched and result.budget_exceeded


@pytest.mark.parametrize(
    "pattern",
    ("(unclosed", "a{999}", "*x", "(?i)flags", "[z-a]"),
)
def test_bounded_regex_rejects_malformed_or_unsupported_patterns(
    pattern: str,
) -> None:
    with pytest.raises(RegexCompileError):
        BoundedRegex(pattern)


def test_defaults_validation_owned_model_and_baseline_registration() -> None:
    view = ListView(WidgetConfig("list"))
    assert view.type_name == "ListView"
    assert view.style_role == "listbox"
    assert view.focusable
    assert view.owns_model and view.model.id == "list.model"
    assert view.model.declared_key == "id"
    assert view.selection_mode is ListSelectionMode.SINGLE
    assert view.sort_mode is ListSortMode.NONE
    assert view.filter_mode is ListFilterMode.SUBSTRING
    assert view.filter_case is ListFilterCase.SMART
    assert view.presentation_state is PresentationState.EMPTY
    assert {field.key for field in view.persistence_fields} == {
        "cursor_key",
        "selection_keys",
    }
    with pytest.raises(PropertyError, match="selection"):
        view.selection_mode_property.set("many")
    with pytest.raises(PropertyError, match="sort"):
        view.sort_property.set("random")
    with pytest.raises(PropertyError, match="item_renderer"):
        view.set_item_renderer("not_namespaced")
    view.set_filter("x" * (MAX_LIST_FILTER_BYTES + 20))
    assert len(view.filter.encode("utf-8")) == MAX_LIST_FILTER_BYTES
    counters = cast(
        dict[str, int], view.inspect()["list_view"]["resource_counters"]
    )
    assert counters["truncated_filter_inputs"] == 1

    registry = WidgetRegistry()
    result = register_baseline_widgets(registry)
    assert result.ok
    assert "list-view" in BASELINE_WIDGET_NAMES
    registration = registry.lookup("list-view")
    assert registration is not None and registration.focusable
    configured = registration.configured_factory
    assert configured is not None
    assert isinstance(configured(WidgetConfig("factory")), ListView)


def test_public_argument_failures_are_structured_and_addressed() -> None:
    with pytest.raises(ArgumentError) as invalid_config:
        ListView(object())  # type: ignore[arg-type]
    assert invalid_config.value.context["parameter"] == "config"

    with pytest.raises(ArgumentError) as invalid_model:
        ListView(WidgetConfig("list"), object())  # type: ignore[arg-type]
    assert invalid_model.value.context["parameter"] == "model"

    view = ListView(WidgetConfig("arguments"), model())
    invalid_calls = (
        (lambda: view.set_selection_mode("single"), "mode"),
        (lambda: view.set_sort_mode("asc"), "mode"),
        (lambda: view.set_filter_mode("regex"), "mode"),
        (lambda: view.set_filter_case("smart"), "mode"),
        (lambda: view.move_cursor(True), "delta"),
        (lambda: view.move_cursor_edge(1), "end"),
        (lambda: view.move_cursor_page(False), "pages"),
        (lambda: view.replace_selection("a"), "keys"),
        (lambda: view.click_row(False), "row"),
        (lambda: view.scroll_to(-1), "row"),
        (lambda: view.scroll_rows(None), "delta"),
        (lambda: view.type_ahead(1), "inserted"),
    )
    for invoke, parameter in invalid_calls:
        with pytest.raises(ArgumentError) as failure:
            invoke()
        assert failure.value.context["parameter"] == parameter
        assert failure.value.context["address"].endswith("/arguments")


def test_selection_consumption_and_index_projection_are_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class HostileSequence(Sequence[object]):
        def __len__(self) -> int:
            return 1

        def __getitem__(self, index: int) -> object:
            if index == 0:
                return "a"
            raise IndexError(index)

        def __iter__(self) -> Iterator[object]:
            raise AssertionError("unbounded iteration must not be used")

    view = ListView(WidgetConfig("bounded-selection"), model())
    assert view.replace_selection(HostileSequence()) is True

    source = model("bounded-index")
    monkeypatch.setattr(list_view_module, "MAX_LIST_INDEX_ROWS", 1)
    bounded = ListView(WidgetConfig("bounded-index"), source)
    assert bounded.visible_item_count == 0
    assert "ceiling" in bounded.filter_error
    inspected = cast(dict[str, object], bounded.inspect()["list_view"])
    counters = cast(dict[str, int], inspected["resource_counters"])
    assert counters["index_rejections"] == 1

    monkeypatch.setattr(list_view_module, "MAX_LIST_INDEX_ROWS", 100_000)
    monkeypatch.setattr(list_view_module, "MAX_LIST_INDEX_TEXT_BYTES", 5)
    projection = ListView(WidgetConfig("bounded-projection"), model())
    projection.set_sort_mode(ListSortMode.ASC)
    assert projection.visible_item_count == 0
    assert "projection" in projection.filter_error


def test_sanitized_renderer_results_and_failures_have_visible_accounting() -> None:
    runtime = harness()
    source = model("renderer-bounds")
    assert runtime.renderers.add(
        "app.large", lambda _record: "x" * (MAX_RENDERED_ITEM_BYTES + 10)
    )
    view = runtime.mount(ListView(WidgetConfig("renderer-bounds"), source))
    view.set_item_renderer("app.large")
    view.set_sort_mode(ListSortMode.ASC)
    inspected = cast(dict[str, object], view.inspect()["list_view"])
    counters = cast(dict[str, int], inspected["resource_counters"])
    assert counters["truncated_rendered_items"] >= source.size

    def fail(_record: dict[str, object]) -> str:
        raise RuntimeError("\x1b]52;c;secret\x07")

    assert runtime.renderers.add("app.fail", fail)
    view.set_item_renderer("app.fail")
    assert view.inspect()["list_view"]["renderer_failed"] is True
    assert "secret" not in view.filter_error
    assert "failed" in view.filter_error

    view.set_filter("a" * (MAX_LIST_FILTER_BYTES - 2) + "\x1b]secret\x07")
    assert "secret" not in view.filter


def test_empty_injected_model_is_retained_instead_of_replaced() -> None:
    source = KeyedListModel("empty-source", "key")
    view = ListView(WidgetConfig("injected"), source)

    assert view.model is source
    assert not view.owns_model
    assert view.model.declared_key == "key"

    assert source.upsert({"key": 0, "label": "zero"})
    assert view.cursor_key == 0


def test_natural_sort_filter_modes_and_bounded_regex_errors() -> None:
    source = KeyedListModel("files", "id")
    source.replace_all(
        [
            {"id": "2", "label": "éclair2"},
            {"id": "10", "label": "éclair10"},
            {"id": "1", "label": "éclair1"},
            {"id": "02", "label": "éclair02"},
        ]
    )
    view = ListView(WidgetConfig("natural"), source)
    view.set_sort_mode(ListSortMode.NATURAL)
    assert [source.at(index)["id"] for index in view.index_vector] == [
        "1",
        "2",
        "02",
        "10",
    ]
    assert source.keys == ("2", "10", "1", "02")

    view.set_filter_case(ListFilterCase.INSENSITIVE)
    view.set_filter("CLAIR10")
    assert view.visible_item_count == 1
    assert source.at(view.index_vector[0])["id"] == "10"
    view.set_filter_mode(ListFilterMode.FUZZY)
    view.set_filter("cl10")
    assert view.visible_item_count == 1
    view.set_filter_mode(ListFilterMode.REGEX)
    view.set_filter(r"^éclair(?:2|10)$")
    assert [source.at(index)["id"] for index in view.index_vector] == ["2", "10"]
    view.set_filter("[unterminated")
    assert "invalid filter" in view.filter_error
    assert view.presentation_state is PresentationState.ERROR

    slow = KeyedListModel("slow", "id")
    slow.replace_all([{"id": 1, "label": "a" * 20_000}])
    guarded = ListView(WidgetConfig("guarded"), slow)
    guarded.set_filter_mode(ListFilterMode.REGEX)
    guarded.set_filter(r"(a?){256}z")
    assert "budget" in guarded.filter_error
    assert guarded.presentation_state is PresentationState.ERROR


def test_cursor_selection_are_distinct_and_stable_across_view_changes() -> None:
    source = model()
    view = ListView(WidgetConfig("stable"), source)
    view.set_selection_mode(ListSelectionMode.MULTI)
    assert view.cursor_key == "a"
    assert view.move_cursor(1)
    assert view.cursor_key == "b"
    assert view.selection.empty
    assert view.toggle_selection()
    assert view.selection.contains("b")

    view.set_filter("zzz")
    assert view.visible_item_count == 0
    assert view.selection.contains("b")
    assert view.cursor_key is None and view.cursor_identity == "b"
    view.clear_filter()
    assert view.cursor_key == "b"
    assert view.selection.contains("b")
    view.set_sort_mode(ListSortMode.DESC)
    assert view.selection.contains("b")
    cursor_state = view.capture_persistence_field("cursor_key")
    selection_state = view.capture_persistence_field("selection_keys")
    restored = ListView(WidgetConfig("restored"), source)
    restored.set_selection_mode(ListSelectionMode.MULTI)
    restored.restore_persistence_field("cursor_key", cursor_state)
    restored.restore_persistence_field("selection_keys", selection_state)
    assert restored.cursor_identity == "b"
    assert restored.selection.contains("b")
    assert source.remove("a")
    assert view.selection.contains("b")
    assert source.remove("b")
    assert not view.selection.contains("b")


def test_canonical_cursor_commands_navigate_and_report_enablement() -> None:
    runtime = harness()
    source = model()
    view = runtime.mount(ListView(WidgetConfig("list"), source))
    context = CommandContext(target=view)

    assert (
        runtime.commands.invoke("list.cursor_next", {"count": 2}, context).status
        is CommandStatus.COMPLETED
    )
    assert view.cursor_key == "c"
    assert (
        runtime.commands.invoke("list.cursor_prev", {}, context).status
        is CommandStatus.COMPLETED
    )
    assert view.cursor_key == "b"
    assert (
        runtime.commands.invoke("list.cursor_end", {}, context).status
        is CommandStatus.COMPLETED
    )
    assert view.cursor_key == "d"
    assert (
        runtime.commands.invoke("list.cursor_home", {}, context).status
        is CommandStatus.COMPLETED
    )
    assert view.cursor_key == "a"
    assert (
        runtime.commands.invoke("list.cursor_next", {"count": -1}, context).status
        is CommandStatus.FAILED
    )

    source.replace_all([])
    assert not runtime.commands.is_enabled("list.cursor_next", context)
    assert not runtime.commands.is_enabled("list.cursor_move", context)


@pytest.mark.parametrize("stable_key", (0, False, ""))
def test_falsey_cursor_identity_survives_filtering(stable_key: object) -> None:
    source = KeyedListModel("falsey", "id")
    source.replace_all(
        [
            {"id": stable_key, "label": "target"},
            {"id": "other", "label": "visible"},
        ]
    )
    view = ListView(WidgetConfig("falsey-list"), source)

    assert view.cursor_key == stable_key
    assert type(view.cursor_key) is type(stable_key)
    view.set_filter("visible")
    assert view.cursor_key == "other"
    assert view.cursor_identity == stable_key
    assert type(view.cursor_identity) is type(stable_key)

    view.clear_filter()
    assert view.cursor_key == stable_key
    assert view.cursor_identity == stable_key
    assert type(view.cursor_key) is type(stable_key)


def test_keyboard_pointer_activation_commands_and_events_converge() -> None:
    runtime = harness()
    view = runtime.mount(ListView(WidgetConfig("list"), model()))
    runtime.router.dispatch_input(runtime.mouse("input.mouse.pressed", 1))
    assert view.cursor_key == "b"
    assert view.selection.contains("b")
    assert runtime.events[-1].type == "list.selection_changed"

    runtime.router.dispatch_input(runtime.key("Enter"))
    activated = runtime.events[-1]
    assert activated.type == "list.item_activated"
    assert isinstance(activated.payload, dict)
    assert activated.payload["key"] == "b"
    assert activated.payload["position"] == 2

    context = CommandContext(target=view)
    filtered = runtime.commands.invoke("list.filter", {"query": "an"}, context)
    assert filtered.status is CommandStatus.COMPLETED
    assert isinstance(filtered.value, dict) and filtered.value["matched"] == 1
    assert runtime.events[-1].type == "list.filter_changed"


def test_typeahead_wraps_resets_and_sanitizes_input() -> None:
    runtime = harness()
    view = runtime.mount(ListView(WidgetConfig("list"), model()))
    runtime.router.dispatch_input(runtime.text("c"))
    assert view.cursor_key == "c"
    detail = view.inspect()["list_view"]
    assert isinstance(detail, dict) and detail["typeahead"] == "c"
    runtime.clock.advance(1000)
    assert runtime.scheduler.run_due() == 1
    runtime.queue.drain()
    detail = view.inspect()["list_view"]
    assert isinstance(detail, dict) and detail["typeahead"] == ""
    runtime.router.dispatch_input(runtime.text("\x1b]52;c;secret\x07"))
    runtime.router.dispatch_input(runtime.text("b"))
    assert view.cursor_key == "b"


def test_rows_count_cursor_selection_and_filter_match_paint_exactly() -> None:
    source = KeyedListModel("paint", "id")
    source.replace_all(records()[:3])
    view = ListView(WidgetConfig("paint"), source)
    view.set_show_count(True)
    assert view.toggle_selection()
    rows, canvas = paint(view, 8, 3)
    assert rows == ["apple   ", "banana  ", "3/3     "]
    assert canvas.cell(Point(0, 0)).style.attrs & Attr.REVERSE
    assert canvas.cell(Point(0, 0)).style.attrs & Attr.UNDERLINE

    view.clear_selection()
    view.set_filter("an")
    rows, canvas = paint(view, 8, 2)
    assert rows[0] == "banana  "
    assert canvas.cell(Point(1, 0)).style.attrs & Attr.UNDERLINE


def test_count_footer_and_inspection_surface_model_loss() -> None:
    source = KeyedListModel("bounded", "id", 2, EvictionPolicy.DROP_OLDEST)
    source.replace_all([{"id": 1}, {"id": 2}, {"id": 3}])
    assert not source.upsert({"missing": True})
    view = ListView(WidgetConfig("bounded-list"), source)
    view.set_show_count(True)

    rows, _canvas = paint(view, 48, 3)
    assert "1 dropped" in rows[-1]
    assert "1 malformed" in rows[-1]
    counters = view.inspect()["list_view"]["model_counters"]
    assert counters == {
        "capacity": 2,
        "eviction": "drop-oldest",
        "dropped": 1,
        "ingested": 3,
        "summarized": 0,
        "malformed": 1,
        "key_collisions": 0,
    }


def test_large_model_paint_invokes_renderer_for_viewport_only() -> None:
    source = KeyedListModel(
        "large", "id", list_view_module.MAX_LIST_INDEX_ROWS + 1
    )
    source.replace_all(
        [{"id": index, "label": f"row-{index}"} for index in range(100_000)]
    )
    rendered = 0

    def renderer(record: dict[str, object]) -> str:
        nonlocal rendered
        rendered += 1
        return str(record["label"])

    runtime = harness()
    assert runtime.renderers.add("app.row", renderer)
    view = ListView(WidgetConfig("large"), source)
    view.set_item_renderer("app.row")
    runtime.mount(view, 12, 5)
    assert rendered == 0
    paint(view, 12, 5)
    assert rendered == 5
    assert view.visible_range.count == 5
    assert view.visible_range.overscan_count == 7


def test_registered_renderer_and_failures_are_visible_and_contained() -> None:
    runtime = harness()

    def upper(record: dict[str, object]) -> str:
        return str(record["label"]).upper()

    assert runtime.renderers.add("app.upper", upper)
    view = ListView(WidgetConfig("rendered"), model())
    view.set_item_renderer("app.upper")
    runtime.mount(view)
    assert paint(view, 8, 1)[0] == ["APPLE   "]
    accessibility = view.inspect()["accessibility"]
    assert isinstance(accessibility, dict)
    options = accessibility["options"]
    assert isinstance(options, list) and options[0]["label"] == "APPLE"

    view.set_item_renderer("app.missing")
    assert view.presentation_state is PresentationState.ERROR
    assert "not registered" in view.filter_error
    assert paint(view, 18, 1)[0] == ["(error) renderer '"]

    def bad_renderer(_record: dict[str, object]) -> str:
        return 7  # type: ignore[return-value]

    assert runtime.renderers.add("app.bad", bad_renderer)
    view.set_item_renderer("app.bad")
    view.set_sort_mode(ListSortMode.ASC)
    assert view.presentation_state is PresentationState.ERROR
    assert "return a string" in view.filter_error


def test_export_respects_filtered_sorted_view_and_handlers_detach(
    tmp_path: Path,
) -> None:
    runtime = harness()
    view = ListView(WidgetConfig("list"), model())
    view.set_filter("a")
    view.set_sort_mode(ListSortMode.DESC)
    runtime.mount(view)
    context = CommandContext(target=view)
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
    assert terminal and terminal[0].status is CommandStatus.COMPLETED
    exported = json.loads(destination.read_text())
    assert [record["label"] for record in exported] == [
        "date",
        "banana",
        "apple",
    ]
    audit = runtime.tree.operator_audit.records[-1]
    assert audit.event == "data.export"
    assert audit.target == view.address
    assert audit.status == "succeeded"

    detached = runtime.tree.unmount("list")
    runtime.queue.drain()
    assert detached is view
    assert runtime.tree.dispose(view)
    assert not runtime.commands.is_enabled("list.cursor_move", context)


def test_accessibility_uses_logical_positions_and_visible_fragments() -> None:
    runtime = harness()
    view = runtime.mount(ListView(WidgetConfig("list"), model()), 8, 2)
    view.move_cursor_edge(True)
    accessibility = view.inspect()["accessibility"]
    assert isinstance(accessibility, dict)
    assert accessibility["role"] == "listbox"
    assert accessibility["set_size"] == 4
    options = accessibility["options"]
    assert isinstance(options, list) and len(options) == 2
    assert options[0]["position_in_set"] == 3
    assert options[0]["set_size"] == 4
    assert options[1]["position_in_set"] == 4


def test_empty_loading_and_model_teardown_are_distinct() -> None:
    runtime = harness()
    source = model()
    view = runtime.mount(ListView(WidgetConfig("list"), source))
    view.set_presentation_state(PresentationState.LOADING)
    assert paint(view, 10, 1)[0] == ["loading…  "]
    source.clear()
    assert view.presentation_state is PresentationState.EMPTY
    assert paint(view, 10, 1)[0] == ["(empty)   "]
    assert view.selection.empty

    detached = runtime.tree.unmount("list")
    runtime.queue.drain()
    assert detached is view
    assert runtime.tree.dispose(view)
    version = view.inspect()["list_view"]
    assert isinstance(version, dict)
    source.upsert({"id": "later", "label": "not observed after disposal"})
    # Explicit disposal detaches the model observer; an unmounted widget may
    # otherwise be remounted and must continue observing its model.
    assert view.visible_item_count == 0


def test_preselection_preserves_rows_above_cursor_on_first_arrange() -> None:
    view = ListView(WidgetConfig("picker"), model())
    assert view.move_cursor(1)
    view.arrange(Rect(Point(4, 2), Size(50, 12)))
    assert view.visible_range.first == 0 and view.cursor_key == "b"
    view.arrange(Rect(Point(4, 2), Size(50, 1)))
    assert view.visible_range.first == 1 and view.cursor_key == "b"
