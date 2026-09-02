"""Live model construction from a validated inert application plan."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, NoReturn, cast

from avui.errors import ConfigurationError
from avui.data import (
    ColumnMeta,
    EvictionPolicy,
    IngestResult,
    KeySource,
    KeyedListModel,
    MergePolicy,
    Model,
    ModelRegistry,
    ObjectModel,
    ScalarModel,
    SelectionModel,
    StreamModel,
    TableModel,
    TreeModel,
    ValidationModel,
    json_type_matches,
)
from avui.layout import Length, length_from_json
from avui.runtime import Application

from .construction import ConstructionPlan

_MAX_INITIAL_RECORDS = 1_000_000


class ModelConstructionError(ConfigurationError):
    """A validated model declaration that cannot form a live model."""

    def __init__(self, model_id: str, object_path: str, detail: str) -> None:
        message = "config.model-construction"
        if model_id:
            message += f": model {model_id!r}"
        if object_path:
            message += f" at {object_path}"
        super().__init__(f"{message}: {detail}")
        self.model_id = model_id
        self.object_path = object_path


class RuntimeModelGraph:
    """Own the registry populated in the plan's dependency order."""

    def __init__(self, application: Application | str) -> None:
        self.registry = ModelRegistry(application)
        self._model_order: list[str] = []
        self._closed = False

    def find(self, identifier: str) -> Model | None:
        return self.registry.lookup(identifier)

    @property
    def model_order(self) -> tuple[str, ...]:
        return tuple(self._model_order)

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        errors: list[BaseException] = []
        for identifier in reversed(self._model_order):
            model = self.registry.lookup(identifier)
            if not isinstance(model, (SelectionModel, ValidationModel)):
                continue
            try:
                model.close()
            except BaseException as error:
                errors.append(error)
        try:
            self.registry.close()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("model graph close failed", errors)


def _fail(model_id: str, object_path: str, detail: str) -> NoReturn:
    raise ModelConstructionError(model_id, object_path, detail)


def _required_string(
    value: Mapping[str, Any], member: str, model_id: str, object_path: str
) -> str:
    selected = value.get(member)
    if not isinstance(selected, str) or not selected:
        _fail(model_id, f"{object_path}/{member}", "expected a non-empty string")
    return selected


def _reject_inapplicable(
    value: Mapping[str, Any],
    allowed: frozenset[str],
    model_id: str,
    object_path: str,
) -> None:
    for member in value:
        if member not in allowed and not member.startswith("x-"):
            _fail(
                model_id,
                f"{object_path}/{member}",
                "field is not applicable to this model type",
            )


def _initial_values(
    value: Mapping[str, Any], fallback: Any, model_id: str, object_path: str
) -> Any:
    selected = value.get("values", fallback)
    if isinstance(selected, list) and len(selected) > _MAX_INITIAL_RECORDS:
        _fail(
            model_id,
            f"{object_path}/values",
            f"initial record count exceeds {_MAX_INITIAL_RECORDS}",
        )
    return selected


def _scalar_default(type_name: str) -> Any:
    return {
        "string": "",
        "int": 0,
        "float": 0.0,
        "number": 0.0,
        "bool": False,
        "object": {},
        "array": [],
        "null": None,
        "any": None,
    }.get(type_name)


def _buffer_config(
    value: Mapping[str, Any], model_id: str, object_path: str
) -> tuple[int, EvictionPolicy]:
    selected = value.get("buffer")
    if selected is None:
        return 10_000, EvictionPolicy.DROP_OLDEST
    if not isinstance(selected, dict):
        _fail(model_id, f"{object_path}/buffer", "buffer must be an object")
    for member in selected:
        if member not in {"capacity", "eviction"} and not member.startswith("x-"):
            _fail(
                model_id,
                f"{object_path}/buffer/{member}",
                "unknown buffer field",
            )
    capacity = selected.get("capacity", 10_000)
    if type(capacity) is not int or not 1 <= capacity <= _MAX_INITIAL_RECORDS:
        _fail(
            model_id,
            f"{object_path}/buffer/capacity",
            f"capacity must be in [1,{_MAX_INITIAL_RECORDS}]",
        )
    spelling = selected.get("eviction", EvictionPolicy.DROP_OLDEST.value)
    try:
        eviction = EvictionPolicy(spelling)
    except (TypeError, ValueError):
        _fail(
            model_id,
            f"{object_path}/buffer/eviction",
            "unknown eviction policy",
        )
    return capacity, eviction


def _whole_model(
    graph: RuntimeModelGraph,
    value: Mapping[str, Any],
    model_id: str,
    object_path: str,
) -> Model:
    reference = _required_string(value, "host", model_id, object_path)
    if not reference.startswith("model:"):
        _fail(
            model_id,
            f"{object_path}/host",
            "host must be an already constructed whole-model reference",
        )
    name = reference[6:]
    if not name:
        _fail(
            model_id,
            f"{object_path}/host",
            "host must be an already constructed whole-model reference",
        )
    host = graph.find(name)
    if host is None:
        _fail(
            model_id,
            f"{object_path}/host",
            "host must be an already constructed whole-model reference",
        )
    return host


def _optional_bool(
    value: Mapping[str, Any],
    member: str,
    default: bool,
    model_id: str,
    object_path: str,
) -> bool:
    selected = value.get(member, default)
    if type(selected) is not bool:
        _fail(model_id, f"{object_path}/{member}", "expected a boolean")
    return selected


def _column_width(value: Any, model_id: str, object_path: str) -> str:
    try:
        length = Length.cells(value) if type(value) is int else length_from_json(value)
        return str(length)
    except (TypeError, ValueError) as error:
        _fail(model_id, object_path, str(error))


def _table_columns(
    value: Mapping[str, Any], model_id: str, object_path: str
) -> tuple[ColumnMeta, ...]:
    selected = value.get("columns")
    if not isinstance(selected, list) or not selected:
        _fail(
            model_id,
            f"{object_path}/columns",
            "table models require at least one column",
        )
    if len(selected) > 256:
        _fail(
            model_id,
            f"{object_path}/columns",
            "table models support at most 256 columns",
        )
    columns: list[ColumnMeta] = []
    names: set[str] = set()
    allowed = frozenset(
        {"filterable", "hidden", "key", "name", "sortable", "type", "width"}
    )
    for index, raw in enumerate(selected):
        path = f"{object_path}/columns/{index}"
        if not isinstance(raw, dict):
            _fail(model_id, path, "column must be an object")
        _reject_inapplicable(raw, allowed, model_id, path)
        name = _required_string(raw, "key", model_id, path)
        if name in names:
            _fail(model_id, f"{path}/key", "column keys must be unique")
        names.add(name)
        type_name = raw.get("type", "any")
        if not isinstance(type_name, str) or not json_type_matches(
            _scalar_default(type_name), type_name
        ):
            _fail(
                model_id,
                f"{path}/type",
                f"unknown model value type {type_name!r}",
            )
        header = raw.get("name", "")
        if not isinstance(header, str):
            _fail(model_id, f"{path}/name", "column name must be a string")
        width = (
            _column_width(raw["width"], model_id, f"{path}/width")
            if "width" in raw
            else ""
        )
        columns.append(
            ColumnMeta(
                name,
                type_name,
                width,
                _optional_bool(raw, "sortable", True, model_id, path),
                _optional_bool(raw, "filterable", True, model_id, path),
                header,
                _optional_bool(raw, "hidden", False, model_id, path),
            )
        )
    return tuple(columns)


def _make_scalar(
    value: Mapping[str, Any], model_id: str, object_path: str
) -> Model:
    _reject_inapplicable(
        value, frozenset({"type", "value", "value_type"}), model_id, object_path
    )
    type_name = value.get("value_type", "any")
    if not isinstance(type_name, str):
        _fail(model_id, f"{object_path}/value_type", "expected a string")
    initial = value.get("value", _scalar_default(type_name))
    return ScalarModel(model_id, type_name, initial)


def _make_object(
    value: Mapping[str, Any], model_id: str, object_path: str
) -> Model:
    _reject_inapplicable(
        value, frozenset({"type", "values"}), model_id, object_path
    )
    return ObjectModel(model_id, _initial_values(value, {}, model_id, object_path))


def _make_keyed_list(
    value: Mapping[str, Any], model_id: str, object_path: str
) -> Model:
    _reject_inapplicable(
        value, frozenset({"buffer", "key", "type", "values"}), model_id, object_path
    )
    key = _required_string(value, "key", model_id, object_path)
    capacity, eviction = _buffer_config(value, model_id, object_path)
    initial = _initial_values(value, [], model_id, object_path)
    if not isinstance(initial, list):
        _fail(model_id, f"{object_path}/values", "keyed-list values must be an array")
    if (
        eviction in {EvictionPolicy.BLOCK, EvictionPolicy.DROP_NEWEST}
        and len(initial) > capacity
    ):
        _fail(
            model_id,
            f"{object_path}/values",
            "initial values exceed a non-evicting buffer capacity",
        )
    model = KeyedListModel(model_id, key, capacity, eviction)
    outcome = model.apply_merge(initial, MergePolicy.REPLACE)
    if not outcome.ok or outcome.malformed:
        _fail(
            model_id,
            f"{object_path}/values",
            outcome.error or "initial records contain unusable keys",
        )
    return model


def _make_selection(
    graph: RuntimeModelGraph,
    value: Mapping[str, Any],
    model_id: str,
    object_path: str,
) -> Model:
    _reject_inapplicable(
        value, frozenset({"host", "keys", "type"}), model_id, object_path
    )
    host = _whole_model(graph, value, model_id, object_path)
    if not isinstance(host, KeySource):
        _fail(
            model_id,
            f"{object_path}/host",
            "selection host does not expose stable keys",
        )
    model = SelectionModel(model_id, host, cast(KeySource, host))
    keys = value.get("keys", [])
    if not isinstance(keys, list):
        model.close()
        _fail(model_id, f"{object_path}/keys", "selection keys must be an array")
    for index, key in enumerate(keys):
        if not model.select(key):
            model.close()
            _fail(
                model_id,
                f"{object_path}/keys/{index}",
                "initial selection key is absent, duplicate, or exceeds the selection bound",
            )
    return model


def _make_tree(
    value: Mapping[str, Any], model_id: str, object_path: str
) -> Model:
    _reject_inapplicable(
        value,
        frozenset({"node_key", "parent_key", "type", "values"}),
        model_id,
        object_path,
    )
    node_key = _required_string(value, "node_key", model_id, object_path)
    parent_key = value.get("parent_key", "parent")
    if not isinstance(parent_key, str) or not parent_key:
        _fail(model_id, f"{object_path}/parent_key", "expected a non-empty string")
    initial = _initial_values(value, [], model_id, object_path)
    if not isinstance(initial, list):
        _fail(model_id, f"{object_path}/values", "tree values must be an array")
    model = TreeModel(model_id, node_key)
    pending = list(enumerate(initial))
    while pending:
        remaining: list[tuple[int, Any]] = []
        progressed = False
        for index, node in pending:
            if not isinstance(node, dict):
                _fail(
                    model_id,
                    f"{object_path}/values/{index}",
                    "tree node must be an object",
                )
            parent = node.get(parent_key)
            if parent is not None and not model.contains(parent):
                remaining.append((index, node))
                continue
            model.add_node(node, parent)
            progressed = True
        if not progressed:
            index = remaining[0][0]
            _fail(
                model_id,
                f"{object_path}/values/{index}",
                "tree parent is missing or initial parentage is cyclic",
            )
        pending = remaining
    return model


def _make_table(
    value: Mapping[str, Any], model_id: str, object_path: str
) -> Model:
    _reject_inapplicable(
        value,
        frozenset({"buffer", "columns", "key", "type", "values"}),
        model_id,
        object_path,
    )
    key = _required_string(value, "key", model_id, object_path)
    capacity, eviction = _buffer_config(value, model_id, object_path)
    initial = _initial_values(value, [], model_id, object_path)
    if not isinstance(initial, list):
        _fail(model_id, f"{object_path}/values", "table values must be an array")
    if eviction in {EvictionPolicy.BLOCK, EvictionPolicy.DROP_NEWEST} and len(
        initial
    ) > capacity:
        _fail(
            model_id,
            f"{object_path}/values",
            "initial values exceed a non-evicting buffer capacity",
        )
    model = TableModel(
        model_id,
        key,
        _table_columns(value, model_id, object_path),
        capacity,
        eviction,
    )
    outcome = model.apply_merge(initial, MergePolicy.UPSERT)
    if not outcome.ok or outcome.malformed:
        _fail(
            model_id,
            f"{object_path}/values",
            outcome.error or "initial rows contain unusable keys",
        )
    return model


def _make_validation(
    graph: RuntimeModelGraph,
    value: Mapping[str, Any],
    model_id: str,
    object_path: str,
) -> Model:
    _reject_inapplicable(
        value, frozenset({"host", "type"}), model_id, object_path
    )
    host = _whole_model(graph, value, model_id, object_path)
    if not isinstance(host, ObjectModel):
        _fail(
            model_id,
            f"{object_path}/host",
            "validation host must be an object model",
        )
    return ValidationModel(model_id, host)


def _make_stream(
    value: Mapping[str, Any], model_id: str, object_path: str
) -> Model:
    _reject_inapplicable(
        value,
        frozenset({"buffer", "key", "type", "values"}),
        model_id,
        object_path,
    )
    key = value.get("key", "")
    if not isinstance(key, str):
        _fail(model_id, f"{object_path}/key", "expected a string")
    capacity, eviction = _buffer_config(value, model_id, object_path)
    initial = _initial_values(value, [], model_id, object_path)
    if not isinstance(initial, list):
        _fail(model_id, f"{object_path}/values", "stream values must be an array")
    if eviction in {EvictionPolicy.BLOCK, EvictionPolicy.DROP_NEWEST} and len(
        initial
    ) > capacity:
        _fail(
            model_id,
            f"{object_path}/values",
            "initial values exceed a non-evicting buffer capacity",
        )
    model = StreamModel(model_id, key, capacity, eviction)
    for index, record in enumerate(initial):
        result = model.append(record)
        if result in {IngestResult.REFUSED_FULL, IngestResult.WOULD_BLOCK}:
            _fail(
                model_id,
                f"{object_path}/values/{index}",
                "initial stream record was not retained",
            )
    return model


def _make_model(
    graph: RuntimeModelGraph,
    declaration: Any,
    model_id: str,
    object_path: str,
) -> Model:
    if not isinstance(declaration, dict):
        _fail(model_id, object_path, "model declaration must be an object")
    type_name = _required_string(declaration, "type", model_id, object_path)
    try:
        if type_name == "scalar":
            return _make_scalar(declaration, model_id, object_path)
        if type_name == "object":
            return _make_object(declaration, model_id, object_path)
        if type_name == "keyed-list":
            return _make_keyed_list(declaration, model_id, object_path)
        if type_name == "selection":
            return _make_selection(graph, declaration, model_id, object_path)
        if type_name == "tree":
            return _make_tree(declaration, model_id, object_path)
        if type_name == "table":
            return _make_table(declaration, model_id, object_path)
        if type_name == "validation":
            return _make_validation(graph, declaration, model_id, object_path)
        if type_name == "stream":
            return _make_stream(declaration, model_id, object_path)
        _fail(
            model_id,
            f"{object_path}/type",
            f"unknown model type {type_name!r}",
        )
    except ModelConstructionError:
        raise
    except (TypeError, ValueError, RuntimeError) as error:
        _fail(model_id, object_path, str(error))


def instantiate_model_graph(
    plan: ConstructionPlan, application: Application | str
) -> RuntimeModelGraph:
    """Construct all declared models without starting providers or a backend."""

    if not isinstance(plan, ConstructionPlan):
        raise TypeError("model graph construction requires a ConstructionPlan")
    value = plan.value
    declarations = value.get("declarations")
    if not isinstance(declarations, dict):
        _fail("", "/declarations", "plan declarations must be an object")
    models = declarations.get("models")
    if not isinstance(models, dict):
        _fail(
            "",
            "/declarations/models",
            "plan model declarations must be an object",
        )
    order = value.get("model_order")
    if not isinstance(order, list):
        _fail("", "/model_order", "plan model order must be an array")

    graph = RuntimeModelGraph(application)
    try:
        _populate_model_graph(graph, models, order)
    except BaseException as construction_error:
        try:
            graph.close()
        except BaseException as cleanup_error:
            raise BaseExceptionGroup(
                "model graph construction cleanup failed",
                [construction_error, cleanup_error],
            ) from None
        raise
    return graph


def _populate_model_graph(
    graph: RuntimeModelGraph,
    models: dict[str, Any],
    order: list[Any],
) -> None:
    constructed: set[str] = set()
    for index, identifier in enumerate(order):
        if not isinstance(identifier, str):
            _fail(
                "", f"/model_order/{index}", "model order entry must be a string"
            )
        path = f"/declarations/models/{identifier}"
        if identifier not in models:
            _fail(identifier, path, "model order names no declaration")
        if identifier in constructed:
            _fail(
                identifier,
                f"/model_order/{index}",
                "duplicate model order entry",
            )
        model = _make_model(graph, models[identifier], identifier, path)
        try:
            graph.registry.add(model)
        except (TypeError, ValueError, RuntimeError) as error:
            if isinstance(model, (SelectionModel, ValidationModel)):
                model.close()
            _fail(identifier, path, str(error))
        constructed.add(identifier)
        graph._model_order.append(identifier)
    for identifier in models:
        if identifier not in constructed:
            _fail(
                identifier,
                f"/declarations/models/{identifier}",
                "model declaration is absent from model_order",
            )


__all__ = [
    "ModelConstructionError",
    "RuntimeModelGraph",
    "instantiate_model_graph",
]
