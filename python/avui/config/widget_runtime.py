"""Live Python widget-forest construction from inert stage-10 plans."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
import math
from typing import Any, NoReturn, cast

from avui.core import Point, Size
from avui.errors import ConfigurationError
from avui.data import (
    JsonValue,
    KeyedListModel,
    Model,
    ModelRegistry,
    ScalarModel,
    StreamModel,
    TableModel,
    TreeModel,
)
from avui.layout import MAX_CELLS_VALUE, Axis, DockEdge, Length, LengthKind, length_from_json
from avui.style import CompiledTheme, Theme, compile_theme
from avui.tags import Provenance, Tag, TagAssignment, TypeRegistry
from avui.widget import Widget, WidgetConfig, WidgetRegistry
from avui.widgets import (
    CommandPalette,
    Dialog,
    Dock,
    ListView,
    MarkdownView,
    Menu,
    Overlay,
    ProgressBar,
    ScrollView,
    Select,
    Stack,
    Table,
    TableColumnSpec,
    TableConditionalStyle,
    TableNulls,
    TablePredicateOp,
    TableSortDescriptor,
    TableSortDirection,
    TextArea,
    TextHighlightRule,
    TextView,
    TreeView,
)
from avui.widgets.builtins import (
    agent_profile_widget_registrations,
    baseline_widget_registrations,
    canvas_widget_registrations,
    choice_surface_widget_registrations,
    dialog_widget_registrations,
    flex_grid_widget_registrations,
    form_control_widget_registrations,
    frame_widget_registrations,
    markdown_widget_registrations,
    split_widget_registrations,
    status_surface_widget_registrations,
    tabs_widget_registrations,
    tree_widget_registrations,
)

from .construction import ConstructionPlan


class RuntimeConstructionError(ConfigurationError):
    """A validated widget declaration that cannot form a live widget."""

    def __init__(self, widget_id: str, object_path: str, detail: str) -> None:
        message = "config.runtime-construction"
        if widget_id:
            message += f": widget {widget_id!r}"
        if object_path:
            message += f" at {object_path}"
        super().__init__(f"{message}: {detail}")
        self.widget_id = widget_id
        self.object_path = object_path


@dataclass(slots=True)
class RuntimeView:
    id: str
    focus_entry: str | None = None
    roots: list[Widget] = field(default_factory=list)


class RuntimeWidgetForest:
    """Own the constructed views and their detached widget subtrees."""

    def __init__(self) -> None:
        self.views: list[RuntimeView] = []
        self._widgets: dict[str, Widget] = {}
        self._widget_views: dict[str, str] = {}
        self._widget_order: list[Widget] = []
        self._closed = False

    def find(self, identifier: str) -> Widget | None:
        return self._widgets.get(identifier)

    def find_view(self, identifier: str) -> RuntimeView | None:
        return next((view for view in self.views if view.id == identifier), None)

    @property
    def widget_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._widgets))

    @property
    def closed(self) -> bool:
        return self._closed

    def _adopt(self, identifier: str, view_id: str, widget: Widget) -> None:
        self._widgets[identifier] = widget
        self._widget_views[identifier] = view_id
        self._widget_order.append(widget)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        preorder: list[Widget] = []
        seen: set[int] = set()

        def collect(widget: Widget) -> None:
            identity = id(widget)
            if identity in seen:
                return
            seen.add(identity)
            preorder.append(widget)
            for child in widget.children:
                collect(child)

        for widget in self._widget_order:
            collect(widget)
        errors: list[BaseException] = []
        for widget in reversed(preorder):
            try:
                widget._dispose_inert()
            except BaseException as error:
                errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("widget forest close failed", errors)


_REGISTRATION_GROUPS = (
    baseline_widget_registrations,
    form_control_widget_registrations,
    tree_widget_registrations,
    markdown_widget_registrations,
    choice_surface_widget_registrations,
    dialog_widget_registrations,
    status_surface_widget_registrations,
    canvas_widget_registrations,
    flex_grid_widget_registrations,
    frame_widget_registrations,
    tabs_widget_registrations,
    split_widget_registrations,
    agent_profile_widget_registrations,
)


def core_widget_registry() -> WidgetRegistry:
    """Return an isolated registry containing every built-in widget."""

    registry = WidgetRegistry()
    for registrations in _REGISTRATION_GROUPS:
        for registration in registrations():
            result = registry.add(registration)
            if not result.ok:
                raise RuntimeError(result.diagnostic)
    return registry


def _fail(widget_id: str, object_path: str, detail: str) -> NoReturn:
    raise RuntimeConstructionError(widget_id, object_path, detail)


def _required_string(
    value: Mapping[str, Any], member: str, widget_id: str, object_path: str
) -> str:
    selected = value.get(member)
    if not isinstance(selected, str):
        _fail(widget_id, f"{object_path}/{member}", "expected a string")
    return selected


def _required_bool(
    value: Mapping[str, Any], member: str, widget_id: str, object_path: str
) -> bool:
    selected = value.get(member)
    if type(selected) is not bool:
        _fail(widget_id, f"{object_path}/{member}", "expected a boolean")
    return selected


def _required_int(
    value: Mapping[str, Any], member: str, widget_id: str, object_path: str
) -> int:
    selected = value.get(member)
    if type(selected) is not int or not -(2**31) <= selected < 2**31:
        _fail(widget_id, f"{object_path}/{member}", "expected a signed 32-bit integer")
    return selected


def _array(
    value: object, widget_id: str, object_path: str, description: str
) -> list[Any]:
    if not isinstance(value, list):
        _fail(widget_id, object_path, f"{description} must be an array")
    return value


def _object(
    value: object, widget_id: str, object_path: str, description: str
) -> dict[str, Any]:
    if not isinstance(value, dict):
        _fail(widget_id, object_path, f"{description} must be an object")
    return value


def _source_location(value: object) -> str:
    if not isinstance(value, dict):
        return ""
    file = value.get("file")
    if not isinstance(file, str) or not file:
        return ""
    line = value.get("line")
    column = value.get("column")
    if type(line) is not int or line < 0:
        return file
    if type(column) is int and column >= 0:
        return f"{file}:{line}:{column}"
    return f"{file}:{line}"


def _config_tags(
    config: Mapping[str, Any], widget_id: str, object_path: str
) -> tuple[TagAssignment, ...]:
    result: list[TagAssignment] = []
    for member in ("tags", "classes"):
        if member not in config:
            continue
        values = _array(
            config[member], widget_id, f"{object_path}/{member}", member
        )
        for index, value in enumerate(values):
            path = f"{object_path}/{member}/{index}"
            if not isinstance(value, str):
                _fail(widget_id, path, "expected a tag string")
            try:
                assignment = TagAssignment(Tag.parse(value, path), Provenance.CONFIG)
            except (TypeError, ValueError) as error:
                _fail(widget_id, path, str(error))
            if assignment not in result:
                result.append(assignment)
    return tuple(result)


def _config_length(value: object, widget_id: str, object_path: str) -> Length:
    try:
        if type(value) is int:
            return Length.cells(value)
        return length_from_json(cast(JsonValue, value))
    except (TypeError, ValueError) as error:
        _fail(widget_id, object_path, str(error))


def _referenced_model(
    config: Mapping[str, Any],
    member: str,
    models: ModelRegistry | None,
    widget_id: str,
    object_path: str,
) -> Model:
    if models is None:
        _fail(
            widget_id,
            f"{object_path}/{member}",
            "requires a constructed application model graph",
        )
    reference = _required_string(config, member, widget_id, object_path)
    if not reference.startswith("model:"):
        _fail(widget_id, f"{object_path}/{member}", "expected a model: reference")
    model = models.lookup(reference[6:])
    if model is None:
        _fail(
            widget_id,
            f"{object_path}/{member}",
            "reference does not name a constructed whole model",
        )
    return model


def _create_widget(
    type_name: str,
    registry: WidgetRegistry,
    widget_config: WidgetConfig,
    config: Mapping[str, Any],
    models: ModelRegistry | None,
    widget_id: str,
    object_path: str,
) -> tuple[Widget, bool]:
    registration = registry.lookup(type_name)
    if registration is None:
        _fail(widget_id, object_path, f"widget type {type_name!r} is not registered")
    injected = False

    def require_core(expected: str, detail: str) -> None:
        if registration.origin != "core" or registration.type_name != expected:
            _fail(widget_id, object_path, detail)

    try:
        if type_name == "progress-bar" and "model" in config:
            require_core(
                "ProgressBar",
                "overridden progress-bar factory exposes no model-binding adapter",
            )
            if not isinstance(
                _referenced_model(config, "model", models, widget_id, object_path),
                ScalarModel,
            ):
                _fail(
                    widget_id,
                    f"{object_path}/model",
                    "progress-bar requires a scalar model",
                )
            injected = True
        elif type_name == "text-view" and "model" in config:
            require_core(
                "TextView",
                "overridden text-view factory exposes no model-binding adapter",
            )
            model = _referenced_model(
                config, "model", models, widget_id, object_path
            )
            if not isinstance(model, StreamModel):
                _fail(
                    widget_id,
                    f"{object_path}/model",
                    "text-view requires a stream model",
                )
            return TextView(widget_config), True
        elif type_name == "markdown-view" and "source" in config:
            require_core(
                "MarkdownView",
                "overridden markdown-view factory exposes no model-binding adapter",
            )
            model = _referenced_model(
                config, "source", models, widget_id, object_path
            )
            if not isinstance(model, StreamModel):
                _fail(
                    widget_id,
                    f"{object_path}/source",
                    "markdown-view requires a stream model",
                )
            return MarkdownView(widget_config), True
        elif type_name == "list-view" and (
            "model" in config or "items" in config
        ):
            require_core(
                "ListView",
                "overridden list-view factory exposes no model-injection adapter",
            )
            if (
                "model" in config
                and "items" in config
                and config["model"] != config["items"]
            ):
                _fail(widget_id, object_path, "list-view model and items references disagree")
            member = "model" if "model" in config else "items"
            model = _referenced_model(config, member, models, widget_id, object_path)
            if not isinstance(model, KeyedListModel):
                _fail(
                    widget_id,
                    f"{object_path}/{member}",
                    "list-view requires a keyed-list model",
                )
            if "row_key" in config:
                key = _required_string(config, "row_key", widget_id, object_path)
                if key != model.declared_key:
                    _fail(
                        widget_id,
                        f"{object_path}/row_key",
                        f"does not match the referenced model key {model.declared_key!r}",
                    )
            return ListView(widget_config, model), True
        elif type_name == "table" and "model" in config:
            require_core(
                "Table", "overridden table factory exposes no model-injection adapter"
            )
            model = _referenced_model(config, "model", models, widget_id, object_path)
            if not isinstance(model, TableModel):
                _fail(widget_id, f"{object_path}/model", "table requires a table model")
            if "row_key" in config:
                key = _required_string(config, "row_key", widget_id, object_path)
                if key != model.declared_key:
                    _fail(
                        widget_id,
                        f"{object_path}/row_key",
                        f"does not match the referenced model key {model.declared_key!r}",
                    )
            return Table(widget_config, model), True
        elif type_name == "tree-view" and "nodes" in config:
            require_core(
                "TreeView",
                "overridden tree-view factory exposes no model-injection adapter",
            )
            model = _referenced_model(config, "nodes", models, widget_id, object_path)
            if not isinstance(model, TreeModel):
                _fail(
                    widget_id,
                    f"{object_path}/nodes",
                    "tree-view requires a tree model",
                )
            if "node_key" in config:
                key = _required_string(config, "node_key", widget_id, object_path)
                if key != model.node_key_field:
                    _fail(
                        widget_id,
                        f"{object_path}/node_key",
                        f"does not match the referenced model key {model.node_key_field!r}",
                    )
            return TreeView(widget_config, model), True
        elif type_name == "tree-view" and "node_key" in config:
            require_core(
                "TreeView", "overridden tree-view factory exposes no node-key adapter"
            )
            key = _required_string(config, "node_key", widget_id, object_path)
            return TreeView(widget_config, key), True
        elif type_name in {"select", "menu", "command-palette"} and "items" in config:
            expected = {
                "select": "Select",
                "menu": "Menu",
                "command-palette": "CommandPalette",
            }[type_name]
            require_core(
                expected,
                f"overridden {type_name} factory exposes no keyed-list injection adapter",
            )
            model = _referenced_model(config, "items", models, widget_id, object_path)
            if not isinstance(model, KeyedListModel):
                _fail(
                    widget_id,
                    f"{object_path}/items",
                    f"{type_name} requires a keyed-list items model",
                )
            choices = {"select": Select, "menu": Menu, "command-palette": CommandPalette}
            return choices[type_name](widget_config, model), True

        widget = registry.create(type_name, widget_config)
    except RuntimeConstructionError:
        raise
    except (TypeError, ValueError, RuntimeError) as error:
        _fail(
            widget_id,
            object_path,
            f"registered factory for {type_name!r} failed: {error}",
        )
    if widget is None:
        _fail(widget_id, object_path, f"widget type {type_name!r} is not registered")
    return widget, injected


def _highlight_rules(
    value: object, widget_id: str, object_path: str
) -> list[TextHighlightRule]:
    rules: list[TextHighlightRule] = []
    for index, raw in enumerate(
        _array(value, widget_id, object_path, "highlight")
    ):
        path = f"{object_path}/{index}"
        item = _object(raw, widget_id, path, "highlight rule")
        unknown = set(item) - {"case_sensitive", "name", "needle"}
        if unknown:
            member = min(unknown)
            _fail(widget_id, f"{path}/{member}", "unknown highlight-rule member")
        rules.append(
            TextHighlightRule(
                _required_string(item, "name", widget_id, path),
                _required_string(item, "needle", widget_id, path),
                (
                    _required_bool(item, "case_sensitive", widget_id, path)
                    if "case_sensitive" in item
                    else True
                ),
            )
        )
    return rules


def _table_column(
    value: object, widget_id: str, object_path: str
) -> TableColumnSpec:
    item = _object(value, widget_id, object_path, "table column")
    allowed = {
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
    unknown = set(item) - allowed
    if unknown:
        member = min(unknown)
        _fail(widget_id, f"{object_path}/{member}", "unknown table-column member")
    return TableColumnSpec(
        key=_required_string(item, "key", widget_id, object_path),
        header=(
            _required_string(item, "header", widget_id, object_path)
            if "header" in item
            else ""
        ),
        type=(
            _required_string(item, "type", widget_id, object_path)
            if "type" in item
            else "any"
        ),
        width=(
            _config_length(item["width"], widget_id, f"{object_path}/width")
            if "width" in item
            else Length.auto()
        ),
        min_width=(
            _required_int(item, "min_width", widget_id, object_path)
            if "min_width" in item
            else 1
        ),
        max_width=(
            _required_int(item, "max_width", widget_id, object_path)
            if "max_width" in item
            else 4096
        ),
        hidden=(
            _required_bool(item, "hidden", widget_id, object_path)
            if "hidden" in item
            else False
        ),
        sortable=(
            _required_bool(item, "sortable", widget_id, object_path)
            if "sortable" in item
            else True
        ),
        filterable=(
            _required_bool(item, "filterable", widget_id, object_path)
            if "filterable" in item
            else True
        ),
        missing_text=(
            _required_string(item, "missing_text", widget_id, object_path)
            if "missing_text" in item
            else "\N{EM DASH}"
        ),
        cell_renderer=(
            _required_string(item, "cell_renderer", widget_id, object_path)
            if "cell_renderer" in item
            else ""
        ),
    )


def _table_sort(
    value: object, widget_id: str, object_path: str
) -> list[TableSortDescriptor]:
    result: list[TableSortDescriptor] = []
    for index, raw in enumerate(_array(value, widget_id, object_path, "table sort")):
        path = f"{object_path}/{index}"
        item = _object(raw, widget_id, path, "table sort descriptor")
        unknown = set(item) - {"column", "direction", "nulls"}
        if unknown:
            member = min(unknown)
            _fail(widget_id, f"{path}/{member}", "unknown table-sort member")
        direction = item.get("direction", "asc")
        nulls = item.get("nulls", "last")
        try:
            result.append(
                TableSortDescriptor(
                    _required_string(item, "column", widget_id, path),
                    TableSortDirection(direction),
                    TableNulls(nulls),
                )
            )
        except (TypeError, ValueError) as error:
            _fail(widget_id, path, str(error))
    return result


def _apply_container_config(
    widget: Widget,
    config: Mapping[str, Any],
    widget_id: str,
    object_path: str,
    consumed: set[str],
) -> None:
    if isinstance(widget, Stack):
        try:
            widget.set_axis(
                Axis(_required_string(config, "axis", widget_id, object_path))
            )
            widget.set_gap(_required_int(config, "gap", widget_id, object_path))
            widget.set_cross_fill(
                _required_bool(config, "cross_fill", widget_id, object_path)
            )
            tracks = _array(
                config.get("tracks"), widget_id, f"{object_path}/tracks", "tracks"
            )
            widget.set_tracks(
                [
                    _config_length(item, widget_id, f"{object_path}/tracks/{index}")
                    for index, item in enumerate(tracks)
                ]
            )
        except RuntimeConstructionError:
            raise
        except (TypeError, ValueError) as error:
            _fail(widget_id, object_path, str(error))
        consumed.update({"axis", "gap", "cross_fill", "tracks"})
    elif isinstance(widget, Dock):
        try:
            edges = _array(
                config.get("edges"), widget_id, f"{object_path}/edges", "edges"
            )
            widget.set_edges([DockEdge(item) for item in edges])
            extents = _array(
                config.get("extents"),
                widget_id,
                f"{object_path}/extents",
                "extents",
            )
            widget.set_extents(
                [
                    _config_length(item, widget_id, f"{object_path}/extents/{index}")
                    for index, item in enumerate(extents)
                ]
            )
        except RuntimeConstructionError:
            raise
        except (TypeError, ValueError) as error:
            _fail(widget_id, object_path, str(error))
        consumed.update({"edges", "extents"})
    elif isinstance(widget, Overlay):
        placements = _array(
            config.get("placements"),
            widget_id,
            f"{object_path}/placements",
            "placements",
        )
        for index, raw in enumerate(placements):
            path = f"{object_path}/placements/{index}"
            item = _object(raw, widget_id, path, "overlay placement")
            try:
                widget.set_placement(
                    index,
                    Point(
                        _required_int(item, "x", widget_id, path),
                        _required_int(item, "y", widget_id, path),
                    ),
                    Size(
                        _required_int(item, "width", widget_id, path),
                        _required_int(item, "height", widget_id, path),
                    ),
                )
            except RuntimeConstructionError:
                raise
            except (TypeError, ValueError) as error:
                _fail(widget_id, path, str(error))
        consumed.add("placements")
    elif isinstance(widget, ScrollView):
        try:
            widget.set_scroll_axes(
                _required_bool(config, "scroll_x", widget_id, object_path),
                _required_bool(config, "scroll_y", widget_id, object_path),
            )
            widget.scroll_to(
                _required_int(config, "offset_x", widget_id, object_path),
                _required_int(config, "offset_y", widget_id, object_path),
            )
        except RuntimeConstructionError:
            raise
        except (TypeError, ValueError) as error:
            _fail(widget_id, object_path, str(error))
        consumed.update({"scroll_x", "scroll_y", "offset_x", "offset_y"})


def _apply_special_config(
    widget: Widget,
    config: Mapping[str, Any],
    type_name: str,
    widget_id: str,
    object_path: str,
    injected: bool,
    consumed: set[str],
) -> None:
    _apply_container_config(widget, config, widget_id, object_path, consumed)
    if isinstance(widget, (TextArea, TextView)) and not isinstance(
        widget, MarkdownView
    ):
        try:
            widget.set_highlights(
                _highlight_rules(
                    config.get("highlight"),
                    widget_id,
                    f"{object_path}/highlight",
                )
            )
        except RuntimeConstructionError:
            raise
        except (TypeError, ValueError, RuntimeError) as error:
            _fail(widget_id, f"{object_path}/highlight", str(error))
        consumed.add("highlight")
    if isinstance(widget, Table):
        columns = _array(
            config.get("columns"), widget_id, f"{object_path}/columns", "columns"
        )
        if columns:
            try:
                widget.set_columns(
                    [
                        _table_column(
                            column, widget_id, f"{object_path}/columns/{index}"
                        )
                        for index, column in enumerate(columns)
                    ]
                )
            except RuntimeConstructionError:
                raise
            except (TypeError, ValueError, RuntimeError) as error:
                _fail(widget_id, f"{object_path}/columns", str(error))
        path = f"{object_path}/renderers"
        renderers = _object(config.get("renderers"), widget_id, path, "renderers")
        if renderers:
            specs = {column.key: column for column in widget.columns}
            for key, name in renderers.items():
                if key not in specs or not isinstance(name, str) or not name:
                    _fail(
                        widget_id,
                        f"{path}/{key}",
                        "expected an existing column and nonempty renderer name",
                    )
                if specs[key].cell_renderer and specs[key].cell_renderer != name:
                    _fail(
                        widget_id,
                        f"{path}/{key}",
                        "renderer conflicts with column cell_renderer",
                    )
                specs[key] = replace(specs[key], cell_renderer=name)
            try:
                widget.set_columns(list(specs.values()))
            except (TypeError, ValueError, RuntimeError) as error:
                _fail(widget_id, path, str(error))
        sorting = _array(
            config.get("sort"), widget_id, f"{object_path}/sort", "table sort"
        )
        if sorting and not widget.set_sort(
            _table_sort(sorting, widget_id, f"{object_path}/sort"), False
        ):
            _fail(widget_id, f"{object_path}/sort", "table rejected the sort descriptors")
        if "filter" in config:
            filters = _object(
                config["filter"], widget_id, f"{object_path}/filter", "filter"
            )
            for column, pattern in filters.items():
                if not isinstance(pattern, str):
                    _fail(
                        widget_id,
                        f"{object_path}/filter/{column}",
                        "column filter must be a string",
                    )
                if not widget.set_column_filter(column, pattern):
                    _fail(
                        widget_id,
                        f"{object_path}/filter/{column}",
                        "table rejected the column filter",
                    )
            consumed.add("filter")
        consumed.update({"columns", "sort"})
        consumed.add("renderers")
        consumed.add("conditional_styles")
    if isinstance(widget, Menu):
        separators = _array(
            config.get("separators"),
            widget_id,
            f"{object_path}/separators",
            "separators",
        )
        if not widget.set_separators(cast(Sequence[Any], separators)):
            _fail(widget_id, f"{object_path}/separators", "menu rejected separators")
        if not widget.set_submenus(config.get("submenus")):
            _fail(widget_id, f"{object_path}/submenus", "menu rejected submenus")
        consumed.update({"separators", "submenus"})
    if isinstance(widget, Dialog) and isinstance(config.get("body"), dict):
        consumed.add("body")

    def reject_reference(member: str) -> None:
        if member in config:
            _fail(
                widget_id,
                f"{object_path}/{member}",
                "requires the application model/buffer graph constructor",
            )

    if type_name == "text-area":
        reject_reference("buffer")
    elif type_name == "text-view":
        reject_reference("buffer")
        if injected and "model" in config:
            consumed.add("model")
        else:
            reject_reference("model")
    elif type_name == "markdown-view":
        if injected and "source" in config:
            consumed.add("source")
        else:
            reject_reference("source")
    elif type_name == "progress-bar":
        if injected and "model" in config:
            consumed.add("model")
        else:
            reject_reference("model")
    elif type_name == "list-view":
        if injected:
            consumed.update(set(config) & {"model", "items", "row_key"})
        else:
            for member in ("model", "items", "row_key"):
                reject_reference(member)
    elif type_name == "table":
        if injected:
            consumed.update(set(config) & {"model", "row_key"})
        else:
            for member in ("model", "row_key"):
                reject_reference(member)
    elif type_name == "tree-view":
        if injected:
            consumed.update(set(config) & {"nodes", "node_key"})
        else:
            for member in ("nodes", "node_key"):
                reject_reference(member)
    elif type_name in {"select", "menu", "command-palette"}:
        if injected and "items" in config:
            consumed.add("items")
        else:
            reject_reference("items")


def _apply_progress_properties(
    widget: Widget,
    config: Mapping[str, Any],
    widget_id: str,
    object_path: str,
    consumed: set[str],
) -> None:
    if "min" not in config or "max" not in config:
        return
    minimum = widget.properties.find("min")
    maximum = widget.properties.find("max")
    if (
        minimum is None
        or maximum is None
        or widget.properties.find("value") is None
        or widget.properties.find("clamp_policy") is None
    ):
        _fail(
            widget_id,
            object_path,
            "progress-bar factory does not expose the required live properties",
        )
    desired_min = config["min"]
    desired_max = config["max"]
    current_min = minimum.value_json()
    current_max = maximum.value_json()
    if (
        type(desired_min) not in {int, float}
        or type(desired_max) not in {int, float}
        or type(current_min) not in {int, float}
        or type(current_max) not in {int, float}
        or not math.isfinite(float(desired_min))
        or not math.isfinite(float(desired_max))
    ):
        _fail(widget_id, object_path, "progress bounds must be finite numbers")
    desired_min_number = cast(int | float, desired_min)
    desired_max_number = cast(int | float, desired_max)
    current_min_number = cast(int | float, current_min)
    current_max_number = cast(int | float, current_max)
    order = (
        ("max", "min")
        if float(desired_min_number) > float(current_max_number)
        else ("min", "max")
        if float(desired_max_number) < float(current_min_number)
        else ("min", "max")
    )
    for name in (*order, "value", "clamp_policy"):
        try:
            widget.properties.assign_config(name, cast(JsonValue, config[name]))
        except (TypeError, ValueError, RuntimeError) as error:
            _fail(widget_id, f"{object_path}/{name}", str(error))
        consumed.add(name)


def _constraint_sizes(
    config: Mapping[str, Any], widget_id: str, path: str
) -> tuple[Size, Size]:
    limits = _object(config.get("constraints", {}), widget_id, path, "constraints")
    allowed = {"width", "height", "min_width", "min_height", "max_width", "max_height"}
    unknown = set(limits) - allowed
    if unknown:
        _fail(widget_id, f"{path}/{min(unknown)}", "unknown widget constraint")

    def cells(key: str, fallback: int) -> int:
        if key not in limits:
            return fallback
        value = limits[key]
        if type(value) is int and 0 <= value <= MAX_CELLS_VALUE:
            return value
        try:
            length = length_from_json(value)
            if length.kind is LengthKind.CELLS:
                return length.value
        except (ValueError, TypeError, RuntimeError):
            pass
        _fail(widget_id, f"{path}/{key}", "expected nonnegative cells or cells(n)")

    def bounds(axis: str) -> tuple[int, int]:
        lower = cells("min_" + axis, 0)
        upper = cells("max_" + axis, MAX_CELLS_VALUE)
        if axis in limits:
            fixed = cells(axis, 0)
            lower, upper = max(lower, fixed), min(upper, fixed)
        if lower > upper:
            _fail(widget_id, f"{path}/{axis}", "conflicting widget constraints")
        return lower, upper

    left, right = bounds("width")
    top, bottom = bounds("height")
    return Size(left, top), Size(right, bottom)


def _inline_appearance(
    widget: Widget,
    config: Mapping[str, Any],
    widget_id: str,
    path: str,
    declarations: Mapping[str, Any],
    types: TypeRegistry,
    themes: dict[str, CompiledTheme],
) -> None:
    def compile_inline(name: str, data: dict[str, Any], member: str) -> CompiledTheme:
        try:
            result = compile_theme(Theme.from_json({
                **data, "name": name, "schema": Theme.SCHEMA,
                "version": data.get("version", "1.0.0"),
            }), types)
        except (ValueError, TypeError, RuntimeError) as exc:
            _fail(widget_id, f"{path}/{member}", str(exc))
        if result.theme is None:
            _fail(widget_id, f"{path}/{member}", "; ".join(d.message for d in result.diagnostics))
        return result.theme

    if "theme" in config:
        ref = _required_string(config, "theme", widget_id, path)
        name = ref.removeprefix("theme:")
        if name not in themes:
            candidate = next((
                t for t in declarations.get("themes", [])
                if isinstance(t, dict) and t.get("name") == name
            ), None)
            if candidate is None or "path" in candidate:
                _fail(widget_id, f"{path}/theme", "expected a declared inline theme")
            data = dict(_object(candidate.get("styles", {}), widget_id, f"{path}/theme", "styles"))
            for key in ("version", "tokens"):
                if key in candidate:
                    data[key] = candidate[key]
            themes[name] = compile_inline(name, data, "theme")
        widget.set_theme_scope(themes[name])
    if "style" in config:
        patch = _object(config["style"], widget_id, f"{path}/style", "style")
        if set(patch) - {"fg", "bg", "attrs"}:
            _fail(widget_id, f"{path}/style", "expected fg, bg or attrs")
        if patch:
            widget.set_instance_style(
                compile_inline("instance", {"defaults": patch}, "style").defaults
            )
    if isinstance(widget, Table) and "conditional_styles" in config:
        base = f"{path}/conditional_styles"
        items = _array(config["conditional_styles"], widget_id, base, "conditional styles")
        if len(items) > 256:
            _fail(widget_id, base, "maximum is 256 rules")
        columns = {column.key for column in widget.columns}
        rules = []
        for index, item in enumerate(items):
            at = f"{base}/{index}"
            rule = _object(item, widget_id, at, "conditional style")
            unknown = set(rule) - {"column", "op", "value", "style"}
            if unknown:
                _fail(widget_id, f"{at}/{min(unknown)}", "unknown conditional style member")
            column = _required_string(rule, "column", widget_id, at)
            if column not in columns:
                _fail(widget_id, f"{at}/column", "unknown table column")
            try:
                op = TablePredicateOp(_required_string(rule, "op", widget_id, at))
            except ValueError:
                _fail(widget_id, f"{at}/op", "unknown table predicate")
            if op is not TablePredicateOp.IS_NULL and "value" not in rule:
                _fail(widget_id, f"{at}/value", "predicate requires a value")
            value = rule.get("value")
            if op is TablePredicateOp.CONTAINS and not isinstance(value, str):
                _fail(widget_id, f"{at}/value", "contains requires a string")
            if op is TablePredicateOp.IS_NULL and value is not None:
                _fail(widget_id, f"{at}/value", "isnull takes no value")
            patch = _object(rule.get("style"), widget_id, f"{at}/style", "style")
            if not patch or set(patch) - {"fg", "bg", "attrs"}:
                _fail(widget_id, f"{at}/style", "expected fg, bg or attrs")
            style = compile_inline(
                "cell", {"defaults": patch}, f"conditional_styles/{index}/style"
            ).defaults
            rules.append(TableConditionalStyle(column, op, value, style))
        widget.set_conditional_styles(rules)


def _apply_widget_config(
    widget: Widget,
    config: Mapping[str, Any],
    type_name: str,
    widget_id: str,
    object_path: str,
    injected: bool,
) -> None:
    consumed = {"children", "classes", "id", "slots", "tags", "type"}
    consumed.update({"constraints", "style", "theme"})
    _apply_special_config(
        widget, config, type_name, widget_id, object_path, injected, consumed
    )
    if isinstance(widget, ProgressBar):
        _apply_progress_properties(widget, config, widget_id, object_path, consumed)
    for name, value in config.items():
        if name in consumed or name.startswith("x-"):
            continue
        if widget.properties.find(name) is None:
            _fail(
                widget_id,
                f"{object_path}/{name}",
                "registered widget factory exposes no live config adapter",
            )
        try:
            widget.properties.assign_config(name, cast(JsonValue, value))
        except (TypeError, ValueError, RuntimeError) as error:
            _fail(widget_id, f"{object_path}/{name}", str(error))


def instantiate_widget_forest(
    plan: ConstructionPlan,
    registry: WidgetRegistry | None = None,
    models: ModelRegistry | None = None,
    builder_persistence: Mapping[str, Mapping[str, JsonValue]] | None = None,
) -> RuntimeWidgetForest:
    """Construct all planned widget subtrees without acquiring a terminal."""

    if not isinstance(plan, ConstructionPlan):
        raise TypeError("widget forest construction requires a ConstructionPlan")
    value = plan.value
    if not isinstance(value, dict):
        _fail("", "", "construction plan must be an object")
    raw_views = _array(value.get("views"), "", "/views", "construction plan views")
    raw_widgets = _array(
        value.get("widgets"), "", "/widgets", "construction plan widgets"
    )
    selected_registry = registry or core_widget_registry()
    result = RuntimeWidgetForest()
    try:
        _populate_widget_forest(
            result,
            raw_views,
            raw_widgets,
            value.get("declarations", {}),
            selected_registry,
            models,
            builder_persistence,
        )
    except BaseException as error:
        try:
            result.close()
        except BaseException as cleanup_error:
            raise BaseExceptionGroup(
                "widget forest construction and cleanup failed",
                [error, cleanup_error],
            )
        raise
    return result


def _populate_widget_forest(
    result: RuntimeWidgetForest,
    raw_views: list[Any],
    raw_widgets: list[Any],
    declarations: Mapping[str, Any],
    selected_registry: WidgetRegistry,
    models: ModelRegistry | None,
    builder_persistence: Mapping[str, Mapping[str, JsonValue]] | None,
) -> None:
    types = TypeRegistry()
    for name in selected_registry.names:
        registered = selected_registry.lookup(name)
        if registered is not None:
            types.register_type(registered.type_name)
    themes: dict[str, CompiledTheme] = {}
    views_by_id: dict[str, RuntimeView] = {}
    expected_roots: dict[str, list[str]] = {}
    for index, raw in enumerate(raw_views):
        path = f"/views/{index}"
        planned = _object(raw, "", path, "planned view")
        identifier = _required_string(planned, "id", "", path)
        focus = planned.get("focus_entry")
        if focus is not None and not isinstance(focus, str):
            _fail("", f"{path}/focus_entry", "expected a string or null")
        roots = _array(
            planned.get("roots"), "", f"{path}/roots", "planned view roots"
        )
        root_ids: list[str] = []
        for root_index, root in enumerate(roots):
            if not isinstance(root, str):
                _fail("", f"{path}/roots/{root_index}", "planned root id must be a string")
            root_ids.append(root)
        if identifier in views_by_id:
            _fail("", path, f"duplicate planned view id {identifier!r}")
        view = RuntimeView(identifier, focus)
        result.views.append(view)
        views_by_id[identifier] = view
        expected_roots[identifier] = root_ids

    for index, raw in enumerate(raw_widgets):
        plan_path = f"/widgets/{index}"
        planned = _object(raw, "", plan_path, "planned widget")
        identifier = _required_string(planned, "id", "", plan_path)
        type_name = _required_string(planned, "type", identifier, plan_path)
        view_id = _required_string(planned, "view", identifier, plan_path)
        object_path = planned.get("object_path", plan_path)
        if not isinstance(object_path, str):
            object_path = plan_path
        current_view = views_by_id.get(view_id)
        if current_view is None:
            _fail(identifier, object_path, f"references unknown planned view {view_id!r}")
        if identifier in result._widgets:
            _fail(identifier, object_path, "duplicate widget id in construction plan")
        registration = selected_registry.lookup(type_name)
        if registration is None:
            _fail(identifier, object_path, f"widget type {type_name!r} is not registered")
        if registration.configured_factory is None:
            _fail(
                identifier,
                object_path,
                f"widget type {type_name!r} has no config-aware declarative factory",
            )
        config = _object(
            planned.get("config"),
            identifier,
            f"{object_path}/config",
            "planned widget config",
        )
        focusable = planned.get("focusable", False)
        if type(focusable) is not bool:
            _fail(identifier, plan_path, "planned focusable must be a boolean")
        min_size, max_size = _constraint_sizes(config, identifier, f"{object_path}/constraints")
        widget_config = WidgetConfig(
            min_size=min_size,
            max_size=max_size,
            id=identifier,
            id_provenance=Provenance.CONFIG,
            type_name=registration.type_name,
            focusable=focusable,
            tags=_config_tags(config, identifier, object_path),
            source_location=_source_location(planned.get("source")),
        )
        widget, injected = _create_widget(
            type_name,
            selected_registry,
            widget_config,
            config,
            models,
            identifier,
            object_path,
        )
        result._adopt(identifier, view_id, widget)
        if widget.identifier != identifier:
            _fail(
                identifier,
                object_path,
                "registered factory did not preserve the validated widget id",
            )
        if widget.type_name != registration.type_name:
            _fail(
                identifier,
                object_path,
                f"registered factory produced type spelling {widget.type_name!r} "
                f"instead of {registration.type_name!r}",
            )
        _apply_widget_config(
            widget, config, type_name, identifier, object_path, injected
        )
        # Rules refer to the final column set, including explicit overrides.
        _inline_appearance(widget, config, identifier, object_path, declarations, types, themes)
        if builder_persistence is not None:
            restored = builder_persistence.get(identifier)
            if restored is not None:
                if not isinstance(restored, Mapping):
                    _fail(
                        identifier,
                        object_path,
                        "builder persistence values must be an object",
                    )
                try:
                    for key, value in restored.items():
                        widget.restore_persistence_field(key, value)
                except (TypeError, ValueError, RuntimeError) as error:
                    _fail(identifier, object_path, str(error))

        parent = planned.get("parent")
        relation = planned.get("relation", "")
        if not isinstance(relation, str):
            _fail(identifier, object_path, "planned relation must be a string")
        if parent is None:
            if relation.startswith("root-slot:"):
                _fail(
                    identifier,
                    object_path,
                    "named view-slot attachment requires a registered slot adapter; "
                    "plain Widget roots cannot represent it",
                )
            expected = f"root:{len(current_view.roots)}"
            if relation != expected:
                _fail(identifier, object_path, f"planned root relation must be {expected!r}")
            current_view.roots.append(widget)
        else:
            if not isinstance(parent, str):
                _fail(identifier, object_path, "planned parent must be a string or null")
            parent_widget = result.find(parent)
            if parent_widget is None:
                _fail(
                    identifier,
                    object_path,
                    f"parent {parent!r} must precede its child in the construction plan",
                )
            if result._widget_views[parent] != view_id:
                _fail(identifier, object_path, f"parent {parent!r} belongs to a different view")
            if relation == "slot:body":
                if not isinstance(parent_widget, Dialog):
                    _fail(identifier, object_path, "dialog body relation requires a Dialog parent")
                try:
                    parent_widget.set_body_widget(widget)
                except (TypeError, ValueError, RuntimeError) as error:
                    _fail(
                        identifier,
                        object_path,
                        f"cannot attach dialog body to parent {parent!r}: {error}",
                    )
            else:
                if relation.startswith("slot:"):
                    _fail(
                        identifier,
                        object_path,
                        "named-slot attachment requires a registered slot adapter; "
                        "plain Widget children cannot represent it",
                    )
                expected = f"child:{len(parent_widget.children)}"
                if relation != expected:
                    _fail(
                        identifier,
                        object_path,
                        f"planned child relation must be {expected!r}",
                    )
                try:
                    parent_widget.add_child(widget)
                except (TypeError, ValueError, RuntimeError) as error:
                    _fail(
                        identifier,
                        object_path,
                        f"cannot attach to parent {parent!r}: {error}",
                    )
    for view in result.views:
        actual_roots = [root.identifier for root in view.roots]
        if actual_roots != expected_roots[view.id]:
            _fail(
                "",
                "/views",
                f"constructed roots for view {view.id!r} do not match its planned roots",
            )
        if view.focus_entry is not None:
            target_view = result._widget_views.get(view.focus_entry)
            if target_view is None:
                _fail(
                    "",
                    "/views",
                    f"focus entry {view.focus_entry!r} does not name a constructed widget",
                )
            if target_view != view.id:
                _fail(
                    "",
                    "/views",
                    f"focus entry {view.focus_entry!r} belongs to a different view",
                )


__all__ = [
    "RuntimeConstructionError",
    "RuntimeView",
    "RuntimeWidgetForest",
    "core_widget_registry",
    "instantiate_widget_forest",
]
