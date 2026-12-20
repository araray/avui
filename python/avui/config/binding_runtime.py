"""Live binding-graph construction from stage-10 plans."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from copy import deepcopy
from dataclasses import dataclass
import json
from typing import Any, NoReturn

from avui.core import Point, Size
from avui.errors import ConfigurationError
from avui.data import (
    BindingContext,
    BindingDeclaration,
    BindingEngine,
    BindingError,
    ColumnMeta,
    JsonValue,
    ModelRegistry,
    PropertyAdapter,
    ProviderManager,
    TransformRegistry,
    WidgetBindingRegistry,
    make_property_adapter,
)
from avui.layout import (
    Axis,
    DockEdge,
    Length,
    OverlayPlacement,
    UnitError,
    length_from_json,
    length_to_json,
    parse_length,
)
from avui.runtime import Application
from avui.widget import PropertyAssignStatus, Widget
from avui.widgets import (
    Dock,
    MarkdownView,
    Overlay,
    ScrollView,
    Stack,
    Table,
    TableColumnSpec,
    TableNulls,
    TableSortDescriptor,
    TableSortDirection,
    TextView,
)

from .construction import ConstructionPlan
from .widget_runtime import RuntimeWidgetForest


class BindingConstructionError(ConfigurationError):
    """A declarative binding cannot form a live resolved endpoint."""

    def __init__(self, binding_id: str, object_path: str, detail: str) -> None:
        message = "config.binding-construction"
        if binding_id:
            message += f": binding {binding_id!r}"
        if object_path:
            message += f" at {object_path}"
        super().__init__(f"{message}: {detail}")
        self.binding_id = binding_id
        self.object_path = object_path


class RuntimeBindingGraph:
    """Own widget adapters and the application binding engine."""

    def __init__(
        self,
        application: Application,
        models: ModelRegistry,
        providers: ProviderManager | None,
        transforms: TransformRegistry,
    ) -> None:
        self.widgets = WidgetBindingRegistry()
        self.engine = BindingEngine(
            application,
            BindingContext(providers=providers, models=models, widgets=self.widgets),
            transforms,
        )
        self._binding_order: list[str] = []
        self._closed = False

    @property
    def binding_order(self) -> tuple[str, ...]:
        return tuple(self._binding_order)

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.widgets = WidgetBindingRegistry()
        self.engine.close()


def _fail(binding_id: str, object_path: str, detail: str) -> NoReturn:
    raise BindingConstructionError(binding_id, object_path, detail)


@dataclass(frozen=True, slots=True)
class _StreamTextRecord:
    sequence: int
    text: str
    lines: int


class _StreamTextProjection:
    """Incrementally project a bounded StreamModel snapshot into TextView."""

    def __init__(self, view: TextView) -> None:
        self._view = view
        self._records: list[_StreamTextRecord] = []
        self._observed_revision = 0
        self._observed_dropped_lines = 0
        self._incremental_safe = True
        self._initialized = False

    @staticmethod
    def _render_record(record: JsonValue) -> str:
        rendered = (
            record
            if isinstance(record, str)
            else json.dumps(
                record,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
        return rendered if rendered.endswith("\n") else rendered + "\n"

    @classmethod
    def _decode(cls, value: JsonValue) -> list[_StreamTextRecord]:
        raw_records = value.get("records") if type(value) is dict else None
        if type(raw_records) is not list:
            raise BindingError(
                "text-view.model: expected a stream-model projection"
            )
        records: list[_StreamTextRecord] = []
        for index, raw in enumerate(raw_records):
            prefix = f"text-view.model.records/{index}"
            if type(raw) is not dict or "seq" not in raw or "record" not in raw:
                raise BindingError(f"{prefix}: expected {{seq, record}}")
            sequence = raw["seq"]
            if (
                type(sequence) is not int
                or sequence < 0
                or sequence > 2**64 - 1
            ):
                raise BindingError(f"{prefix}: seq must be a non-negative uint64")
            text = cls._render_record(raw["record"])
            records.append(_StreamTextRecord(sequence, text, text.count("\n")))
        return records

    def _append(self, records: list[_StreamTextRecord]) -> None:
        for record in records:
            self._view.append_bytes(record.text)

    def _rebuild(self, records: list[_StreamTextRecord]) -> None:
        dropped_before = self._view.buffer.dropped_lines
        self._view.set_text("")
        self._append(records)
        self._incremental_safe = (
            self._view.buffer.dropped_lines == dropped_before
        )

    def _observe_buffer(self) -> None:
        self._observed_revision = self._view.buffer.revision
        self._observed_dropped_lines = self._view.buffer.dropped_lines

    def assign(self, value: JsonValue) -> PropertyAssignStatus:
        before_revision = self._view.buffer.revision
        current = self._decode(value)
        if self._initialized and (
            not self._incremental_safe
            or self._view.buffer.revision != self._observed_revision
            or self._view.buffer.dropped_lines != self._observed_dropped_lines
        ):
            self._rebuild(current)
            self._records = current
            self._observe_buffer()
            return self._status(before_revision)
        if not self._initialized:
            self._rebuild(current)
            self._initialized = True
            self._records = current
            self._observe_buffer()
            return self._status(before_revision)
        if not current:
            if self._records:
                self._rebuild(current)
            self._records = []
            self._observe_buffer()
            return self._status(before_revision)
        if not self._records:
            dropped_before = self._view.buffer.dropped_lines
            self._append(current)
            self._incremental_safe = (
                self._view.buffer.dropped_lines == dropped_before
            )
            self._records = current
            self._observe_buffer()
            return self._status(before_revision)

        retained = next(
            (
                index
                for index, record in enumerate(self._records)
                if record.sequence == current[0].sequence
            ),
            None,
        )
        # Markdown blocks and anchors need not correspond to raw line counts.
        if retained is None or (retained and isinstance(self._view, MarkdownView)):
            self._rebuild(current)
            self._records = current
            self._observe_buffer()
            return self._status(before_revision)
        old_remaining = len(self._records) - retained
        if len(current) < old_remaining or any(
            before.sequence != after.sequence or before.text != after.text
            for before, after in zip(
                self._records[retained:], current[:old_remaining]
            )
        ):
            self._rebuild(current)
            self._records = current
            self._observe_buffer()
            return self._status(before_revision)

        removed_lines = sum(record.lines for record in self._records[:retained])
        dropped_before = self._view.buffer.dropped_lines
        actually_removed = self._view.buffer.consume_front_lines(removed_lines)
        if actually_removed != removed_lines:
            self._rebuild(current)
            self._records = current
            self._observe_buffer()
            return self._status(before_revision)
        self._append(current[old_remaining:])
        self._incremental_safe = (
            self._view.buffer.dropped_lines == dropped_before + actually_removed
        )
        self._records = current
        self._observe_buffer()
        return self._status(before_revision)

    def _status(self, before_revision: int) -> PropertyAssignStatus:
        return (
            PropertyAssignStatus.UNCHANGED
            if self._view.buffer.revision == before_revision
            else PropertyAssignStatus.CHANGED
        )


class _MarkdownStreamProjection(_StreamTextProjection):
    """Incrementally project a bounded StreamModel snapshot into MarkdownView."""

    def __init__(self, view: MarkdownView) -> None:
        super().__init__(view)
        self._markdown_view = view

    @staticmethod
    def _render_record(record: JsonValue) -> str:
        if isinstance(record, dict) and isinstance(record.get("text"), str):
            record = record["text"]
        return _StreamTextProjection._render_record(record)

    def _append(self, records: list[_StreamTextRecord]) -> None:
        for record in records:
            self._markdown_view.append_markdown(text=record.text)

    def _rebuild(self, records: list[_StreamTextRecord]) -> None:
        dropped_before = self._markdown_view.buffer.dropped_lines
        self._markdown_view.set_markdown(text="")
        self._append(records)
        self._incremental_safe = (
            self._markdown_view.buffer.dropped_lines == dropped_before
        )


def _stream_text_adapter(view: TextView) -> PropertyAdapter:
    projection = _StreamTextProjection(view)
    return PropertyAdapter("object", projection.assign, lambda: None)


def _markdown_stream_adapter(view: MarkdownView) -> PropertyAdapter:
    projection = _MarkdownStreamProjection(view)
    return PropertyAdapter("object", projection.assign, lambda: None)


def _write_adapter(
    type_name: str,
    current: Callable[[], JsonValue],
    assign: Callable[[JsonValue], object],
) -> PropertyAdapter:
    """Adapt a validated widget setter to the binding status contract."""

    def assign_value(value: JsonValue) -> PropertyAssignStatus:
        before = deepcopy(current())
        assign(value)
        return (
            PropertyAssignStatus.UNCHANGED
            if current() == before
            else PropertyAssignStatus.CHANGED
        )

    return PropertyAdapter(type_name, assign_value, current)


def _binding_array(value: JsonValue, name: str) -> list[JsonValue]:
    if type(value) is not list:
        raise BindingError(f"{name}: expected an array")
    return value


def _binding_object(value: JsonValue, name: str) -> dict[str, JsonValue]:
    if type(value) is not dict:
        raise BindingError(f"{name}: expected an object")
    return value


def _binding_string(value: JsonValue, name: str) -> str:
    if not isinstance(value, str):
        raise BindingError(f"{name}: expected a string")
    return value


def _binding_bool(value: JsonValue, name: str) -> bool:
    if type(value) is not bool:
        raise BindingError(f"{name}: expected a boolean")
    return value


def _binding_int32(value: JsonValue, name: str) -> int:
    if type(value) is not int:
        raise BindingError(f"{name}: expected an integer")
    if not -(2**31) <= value <= 2**31 - 1:
        raise BindingError(f"{name}: integer is outside the signed 32-bit range")
    return value


def _binding_lengths(value: JsonValue, name: str) -> list[Length]:
    result: list[Length] = []
    for index, item in enumerate(_binding_array(value, name)):
        try:
            result.append(length_from_json(item))
        except (TypeError, ValueError, UnitError) as error:
            raise BindingError(f"{name}/{index}: {error}") from error
    return result


def _lengths_json(values: tuple[Length, ...]) -> list[JsonValue]:
    return [length_to_json(value) for value in values]


_TABLE_COLUMN_MEMBERS = frozenset(
    {
        "cell_renderer",
        "filterable",
        "header",
        "hidden",
        "key",
        "max_width",
        "min_width",
        "missing_text",
        "sortable",
        "type",
        "width",
    }
)


def _binding_table_column(value: JsonValue, index: int) -> TableColumnSpec:
    prefix = f"table.columns/{index}"
    item = _binding_object(value, prefix)
    unknown = set(item) - _TABLE_COLUMN_MEMBERS
    if unknown:
        member = min(unknown)
        raise BindingError(f"{prefix}: unknown member {member!r}")
    if "key" not in item:
        raise BindingError(f"{prefix}: key is required")
    try:
        width = (
            length_from_json(item["width"])
            if "width" in item
            else Length.auto()
        )
        return TableColumnSpec(
            key=_binding_string(item["key"], f"{prefix}.key"),
            header=(
                _binding_string(item["header"], f"{prefix}.header")
                if "header" in item
                else ""
            ),
            type=(
                _binding_string(item["type"], f"{prefix}.type")
                if "type" in item
                else "any"
            ),
            width=width,
            min_width=(
                _binding_int32(item["min_width"], f"{prefix}.min_width")
                if "min_width" in item
                else 1
            ),
            max_width=(
                _binding_int32(item["max_width"], f"{prefix}.max_width")
                if "max_width" in item
                else 4096
            ),
            hidden=(
                _binding_bool(item["hidden"], f"{prefix}.hidden")
                if "hidden" in item
                else False
            ),
            sortable=(
                _binding_bool(item["sortable"], f"{prefix}.sortable")
                if "sortable" in item
                else True
            ),
            filterable=(
                _binding_bool(item["filterable"], f"{prefix}.filterable")
                if "filterable" in item
                else True
            ),
            missing_text=(
                _binding_string(item["missing_text"], f"{prefix}.missing_text")
                if "missing_text" in item
                else "\N{EM DASH}"
            ),
            cell_renderer=(
                _binding_string(
                    item["cell_renderer"], f"{prefix}.cell_renderer"
                )
                if "cell_renderer" in item
                else ""
            ),
        )
    except (TypeError, ValueError, UnitError) as error:
        raise BindingError(f"{prefix}: {error}") from error


def _binding_table_columns(value: JsonValue, table: Table) -> list[TableColumnSpec]:
    raw = _binding_array(value, "table.columns")
    if raw:
        return [_binding_table_column(item, index) for index, item in enumerate(raw)]
    lazy_model = table.lazy_model
    model_columns: Sequence[ColumnMeta] = (
        lazy_model.columns if lazy_model is not None else table.model.columns
    )
    columns: list[TableColumnSpec] = []
    for meta in model_columns:
        try:
            width = parse_length(meta.width_policy)
        except UnitError:
            width = Length.auto()
        columns.append(
            TableColumnSpec(
                key=meta.name,
                header=meta.header or meta.name,
                type=meta.type,
                width=width,
                hidden=meta.hidden,
                sortable=meta.sortable,
                filterable=meta.filterable,
            )
        )
    return columns


def _table_columns_json(table: Table) -> list[JsonValue]:
    return [
        {
            "key": column.key,
            "header": column.header,
            "type": column.type,
            "width": length_to_json(column.width),
            "min_width": column.min_width,
            "max_width": column.max_width,
            "hidden": column.hidden,
            "sortable": column.sortable,
            "filterable": column.filterable,
            "missing_text": column.missing_text,
            "cell_renderer": column.cell_renderer,
        }
        for column in table.columns
    ]


def _binding_table_sort(value: JsonValue) -> list[TableSortDescriptor]:
    result: list[TableSortDescriptor] = []
    for index, raw in enumerate(_binding_array(value, "table.sort")):
        prefix = f"table.sort/{index}"
        item = _binding_object(raw, prefix)
        unknown = set(item) - {"column", "direction", "nulls"}
        if unknown:
            member = min(unknown)
            raise BindingError(f"{prefix}: unknown member {member!r}")
        if "column" not in item:
            raise BindingError(f"{prefix}: column is required")
        try:
            result.append(
                TableSortDescriptor(
                    _binding_string(item["column"], f"{prefix}.column"),
                    TableSortDirection(
                        _binding_string(
                            item.get("direction", "asc"),
                            f"{prefix}.direction",
                        )
                    ),
                    TableNulls(
                        _binding_string(
                            item.get("nulls", "last"),
                            f"{prefix}.nulls",
                        )
                    ),
                )
            )
        except (TypeError, ValueError) as error:
            raise BindingError(f"{prefix}: {error}") from error
    return result


def _table_sort_json(table: Table) -> list[JsonValue]:
    return [
        {
            "column": descriptor.column,
            "direction": descriptor.direction.value,
            "nulls": descriptor.nulls.value,
        }
        for descriptor in table.sorting
    ]


def _table_filter_adapter(table: Table) -> PropertyAdapter:
    def current() -> JsonValue:
        value = table.binding_filter_value
        if isinstance(value, str):
            return value
        output: dict[str, JsonValue] = {}
        for key, candidate in value.items():
            output[key] = candidate
        return output

    def assign(value: JsonValue) -> PropertyAssignStatus:
        before = current()
        ok, error = table.assign_binding_filter(value)
        if not ok:
            raise BindingError(error or "table.filter: table rejected the filter")
        return (
            PropertyAssignStatus.UNCHANGED
            if current() == before
            else PropertyAssignStatus.CHANGED
        )

    return PropertyAdapter(
        "any",
        assign,
        current,
        table.add_binding_filter_observer,
        table.remove_binding_filter_observer,
    )


def _expose_builtin_write_adapters(
    registry: WidgetBindingRegistry, identifier: str, widget: Widget
) -> None:
    """Expose schema-declared writable fields not backed by Property objects."""

    if isinstance(widget, Stack):
        registry.expose(
            identifier,
            "axis",
            _write_adapter(
                "string",
                lambda: widget.axis.value,
                lambda value: widget.set_axis(
                    Axis(_binding_string(value, "stack.axis"))
                ),
            ),
        )
        registry.expose(
            identifier,
            "gap",
            _write_adapter(
                "int",
                lambda: widget.gap,
                lambda value: widget.set_gap(_binding_int32(value, "stack.gap")),
            ),
        )
        registry.expose(
            identifier,
            "cross_fill",
            _write_adapter(
                "bool",
                lambda: widget.cross_fill,
                lambda value: widget.set_cross_fill(
                    _binding_bool(value, "stack.cross_fill")
                ),
            ),
        )
        registry.expose(
            identifier,
            "tracks",
            _write_adapter(
                "array",
                lambda: _lengths_json(widget.tracks),
                lambda value: widget.set_tracks(
                    _binding_lengths(value, "stack.tracks")
                ),
            ),
        )
    elif isinstance(widget, Dock):
        registry.expose(
            identifier,
            "edges",
            _write_adapter(
                "array",
                lambda: [edge.value for edge in widget.edges],
                lambda value: widget.set_edges(
                    [
                        DockEdge(_binding_string(item, f"dock.edges/{index}"))
                        for index, item in enumerate(
                            _binding_array(value, "dock.edges")
                        )
                    ]
                ),
            ),
        )
        registry.expose(
            identifier,
            "extents",
            _write_adapter(
                "array",
                lambda: _lengths_json(widget.extents),
                lambda value: widget.set_extents(
                    _binding_lengths(value, "dock.extents")
                ),
            ),
        )
    elif isinstance(widget, Overlay):
        registry.expose(
            identifier,
            "placements",
            _write_adapter(
                "array",
                lambda: [
                    {
                        "x": placement.origin.x,
                        "y": placement.origin.y,
                        "width": placement.size.width,
                        "height": placement.size.height,
                    }
                    for placement in widget.placements
                ],
                lambda value: widget.set_placements(
                    [
                        _binding_overlay_placement(item, index)
                        for index, item in enumerate(
                            _binding_array(value, "overlay.placements")
                        )
                    ]
                ),
            ),
        )
    elif isinstance(widget, ScrollView):
        registry.expose(
            identifier,
            "scroll_x",
            _write_adapter(
                "bool",
                lambda: widget.scroll_x,
                lambda value: widget.set_scroll_axes(
                    _binding_bool(value, "scroll-view.scroll_x"), widget.scroll_y
                ),
            ),
        )
        registry.expose(
            identifier,
            "scroll_y",
            _write_adapter(
                "bool",
                lambda: widget.scroll_y,
                lambda value: widget.set_scroll_axes(
                    widget.scroll_x, _binding_bool(value, "scroll-view.scroll_y")
                ),
            ),
        )
        registry.expose(
            identifier,
            "offset_x",
            _write_adapter(
                "int",
                lambda: widget.requested_offset_x,
                lambda value: _assign_scroll_offset(
                    widget, _binding_int32(value, "scroll-view.offset_x"), None
                ),
            ),
        )
        registry.expose(
            identifier,
            "offset_y",
            _write_adapter(
                "int",
                lambda: widget.requested_offset_y,
                lambda value: _assign_scroll_offset(
                    widget, None, _binding_int32(value, "scroll-view.offset_y")
                ),
            ),
        )

    if isinstance(widget, Table):
        registry.expose(
            identifier,
            "columns",
            _write_adapter(
                "array",
                lambda: _table_columns_json(widget),
                lambda value: widget.set_columns(
                    _binding_table_columns(value, widget)
                ),
            ),
        )
        registry.expose(
            identifier,
            "sort",
            _write_adapter(
                "array",
                lambda: _table_sort_json(widget),
                lambda value: _assign_table_sort(widget, value),
            ),
        )
        registry.expose(identifier, "filter", _table_filter_adapter(widget))


def _binding_overlay_placement(value: JsonValue, index: int) -> OverlayPlacement:
    prefix = f"overlay.placements/{index}"
    item = _binding_object(value, prefix)
    unknown = set(item) - {"height", "width", "x", "y"}
    if unknown:
        member = min(unknown)
        raise BindingError(f"{prefix}: unknown member {member!r}")
    missing = [name for name in ("x", "y", "width", "height") if name not in item]
    if missing:
        raise BindingError(f"{prefix}.{missing[0]}: required")
    width = _binding_int32(item["width"], f"{prefix}.width")
    height = _binding_int32(item["height"], f"{prefix}.height")
    if width < 0 or height < 0:
        raise BindingError(f"{prefix}: width and height must be non-negative")
    return OverlayPlacement(
        Point(
            _binding_int32(item["x"], f"{prefix}.x"),
            _binding_int32(item["y"], f"{prefix}.y"),
        ),
        Size(width, height),
    )


def _assign_scroll_offset(
    widget: ScrollView, x: int | None, y: int | None
) -> None:
    selected_x = widget.requested_offset_x if x is None else x
    selected_y = widget.requested_offset_y if y is None else y
    if selected_x < 0 or selected_y < 0:
        raise BindingError("scroll-view offsets must be non-negative integers")
    widget.scroll_to(selected_x, selected_y)


def _assign_table_sort(table: Table, value: JsonValue) -> None:
    if not table.set_sort(_binding_table_sort(value), announce=False):
        raise BindingError("table.sort: table rejected descriptors")


def _expose_widget_properties(
    graph: RuntimeBindingGraph, forest: RuntimeWidgetForest
) -> None:
    for identifier in forest.widget_ids:
        widget = forest.find(identifier)
        if widget is None:
            _fail("", "/widgets", f"forest lookup lost widget {identifier!r}")
        try:
            graph.widgets.register_widget(identifier, widget)
            for property_name in widget.properties.property_names:
                property = widget.properties.find(property_name)
                if property is not None and property.config_eligible:
                    graph.widgets.expose(
                        identifier,
                        property_name,
                        make_property_adapter(property),
                    )
            _expose_builtin_write_adapters(graph.widgets, identifier, widget)
            if isinstance(widget, MarkdownView):
                graph.widgets.expose(
                    identifier,
                    "__model_stream",
                    _markdown_stream_adapter(widget),
                )
            elif isinstance(widget, TextView):
                graph.widgets.expose(
                    identifier,
                    "__model_stream",
                    _stream_text_adapter(widget),
                )
        except (TypeError, ValueError, RuntimeError) as error:
            _fail("", "/widgets", str(error))


def _binding_declarations(
    value: object,
) -> tuple[dict[str, tuple[dict[str, Any], int]], list[dict[str, Any]]]:
    if not isinstance(value, list):
        _fail(
            "",
            "/declarations/bindings",
            "plan binding declarations must be an array",
        )
    by_id: dict[str, tuple[dict[str, Any], int]] = {}
    declarations: list[dict[str, Any]] = []
    for index, declaration in enumerate(value):
        path = f"/declarations/bindings/{index}"
        if not isinstance(declaration, dict):
            _fail("", path, "binding declaration must be an object")
        identifier = declaration.get("id")
        if not isinstance(identifier, str) or not identifier:
            _fail("", f"{path}/id", "binding id must be a non-empty string")
        if identifier in by_id:
            _fail(identifier, path, "duplicate binding declaration id")
        by_id[identifier] = (declaration, index)
        declarations.append(declaration)
    return by_id, declarations


def instantiate_binding_graph(
    plan: ConstructionPlan,
    application: Application,
    models: ModelRegistry,
    forest: RuntimeWidgetForest,
    providers: ProviderManager | None = None,
    transforms: TransformRegistry | None = None,
) -> RuntimeBindingGraph:
    """Resolve, subscribe, and initially synchronize every planned binding."""

    if not isinstance(plan, ConstructionPlan):
        raise TypeError("binding graph construction requires a ConstructionPlan")
    if not isinstance(application, Application):
        raise TypeError("binding graph construction requires an Application")
    if not isinstance(models, ModelRegistry):
        raise TypeError("binding graph construction requires a ModelRegistry")
    if not isinstance(forest, RuntimeWidgetForest):
        raise TypeError("binding graph construction requires a RuntimeWidgetForest")
    if providers is not None and not isinstance(providers, ProviderManager):
        raise TypeError("binding graph provider manager has the wrong type")
    selected_transforms = transforms or TransformRegistry.with_builtins()
    if not isinstance(selected_transforms, TransformRegistry):
        raise TypeError("binding graph transform registry has the wrong type")
    declarations = plan.value.get("declarations")
    if not isinstance(declarations, dict):
        _fail("", "/declarations", "plan declarations must be an object")
    by_id, binding_values = _binding_declarations(declarations.get("bindings"))
    order = plan.value.get("binding_order")
    if not isinstance(order, list):
        _fail("", "/binding_order", "plan binding order must be an array")
    widgets = plan.value.get("widgets")
    if not isinstance(widgets, list):
        _fail("", "/widgets", "plan widgets must be an array")

    graph = RuntimeBindingGraph(
        application, models, providers, selected_transforms
    )
    try:
        _expose_widget_properties(graph, forest)
        constructed: set[str] = set()
        for index, identifier in enumerate(order):
            order_path = f"/binding_order/{index}"
            if not isinstance(identifier, str):
                _fail("", order_path, "binding order entry must be a string")
            planned = by_id.get(identifier)
            if planned is None:
                _fail(identifier, order_path, "binding order names no declaration")
            if identifier in constructed:
                _fail(identifier, order_path, "duplicate binding order entry")
            constructed.add(identifier)
            declaration, declaration_index = planned
            path = f"/declarations/bindings/{declaration_index}"
            try:
                graph.engine.add(BindingDeclaration.from_json(declaration))
            except (BindingError, TypeError, ValueError, RuntimeError) as error:
                _fail(identifier, path, str(error))
            graph._binding_order.append(identifier)
        if len(constructed) != len(by_id):
            missing = min(set(by_id) - constructed)
            _declaration, declaration_index = by_id[missing]
            _fail(
                missing,
                f"/declarations/bindings/{declaration_index}",
                "binding declaration is absent from binding_order",
            )

        explicit_targets = {
            declaration.get("target")
            for declaration in binding_values
            if isinstance(declaration.get("target"), str)
        }
        for index, planned_widget in enumerate(widgets):
            plan_path = f"/widgets/{index}"
            if not isinstance(planned_widget, dict) or not isinstance(
                planned_widget.get("config"), dict
            ):
                _fail("", plan_path, "planned widget/config must be objects")
            config = planned_widget["config"]
            member = "model" if "model" in config else "source"
            if member not in config:
                continue
            widget_id = planned_widget.get("id")
            type_name = planned_widget.get("type")
            source = config.get(member)
            if (
                not isinstance(widget_id, str)
                or not widget_id
                or not isinstance(type_name, str)
                or not isinstance(source, str)
            ):
                _fail("", plan_path, "model-bound widget plan is malformed")
            if type_name not in {"progress-bar", "text-view", "markdown-view"}:
                continue
            if member == "source" and type_name != "markdown-view":
                continue
            object_path = planned_widget.get("object_path", plan_path)
            if not isinstance(object_path, str):
                object_path = plan_path
            implicit_id = f"widget-model/{widget_id}"
            target_property = (
                "value" if type_name == "progress-bar" else "__model_stream"
            )
            target = f"widget:{widget_id}.{target_property}"
            if implicit_id in by_id:
                _fail(
                    implicit_id,
                    f"{object_path}/{member}",
                    "implicit widget-model binding id conflicts with an explicit binding",
                )
            if target in explicit_targets:
                _fail(
                    implicit_id,
                    f"{object_path}/{member}",
                    "model shorthand and an explicit binding both write the widget value",
                )
            try:
                graph.engine.add(
                    BindingDeclaration(
                        id=implicit_id,
                        source=source,
                        target=target,
                        type="number" if type_name == "progress-bar" else "object",
                    )
                )
            except (BindingError, TypeError, ValueError, RuntimeError) as error:
                _fail(implicit_id, f"{object_path}/{member}", str(error))
            graph._binding_order.append(implicit_id)

        graph.engine.synchronize()
        return graph
    except BaseException as error:
        try:
            graph.close()
        except BaseException as cleanup_error:
            raise BaseExceptionGroup(
                "binding graph construction and cleanup failed",
                [error, cleanup_error],
            )
        raise


__all__ = [
    "BindingConstructionError",
    "RuntimeBindingGraph",
    "instantiate_binding_graph",
]
