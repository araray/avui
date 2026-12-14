"""Deterministic off-terminal construction planning (Table 8.8 stage 10)."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping

from avui.config_schema import profile_matrix

from .composition import CompositionOptions
from .security import SecurityValidationOptions, load_security_validated_app
from .source import (
    Diagnostic,
    Severity,
    SourceDocument,
    SourceResult,
    child_path,
    index_path,
)
from .structure import StructuralValidationOptions, validate_schema_fragment
from .validation import (
    DeclarativeCatalog,
    RegistryValidationOptions,
    SemanticValidationOptions,
    _declaration_names,
    core_declarative_catalog,
)

_WIDGET_SCHEMA = "AVC-PLAN-WIDGET-SCHEMA"
_WIDGET_CONFIG = "AVC-PLAN-WIDGET-CONFIG"
_FOCUS = "AVC-PLAN-FOCUS"
_PROVIDER_CYCLE = "AVC-PLAN-PROVIDER-CYCLE"
_MODEL_CYCLE = "AVC-PLAN-MODEL-CYCLE"
_BINDING = "AVC-PLAN-BINDING"
_BINDING_CYCLE = "AVC-PLAN-BINDING-CYCLE"
_DIAGNOSTIC_LIMIT = "AVC-DIAGNOSTIC-LIMIT"


@dataclass(frozen=True, slots=True)
class ConstructionPlanOptions:
    catalog: DeclarativeCatalog = field(default_factory=core_declarative_catalog)
    profile_override: str | None = None
    strict_unknown_keys: bool = False
    max_diagnostics: int = 256


@dataclass(frozen=True, slots=True)
class ConstructionPlan:
    """JSON-compatible plan containing no factories, handles, or secrets."""

    value: dict[str, Any]

    def to_json(self) -> dict[str, Any]:
        return deepcopy(self.value)


@dataclass(slots=True)
class ConstructionResult:
    source: SourceResult
    plan: ConstructionPlan | None = None

    @property
    def has_errors(self) -> bool:
        return self.source.has_errors

    @property
    def ok(self) -> bool:
        return self.plan is not None and self.source.ok


class _ConstructionSink:
    def __init__(self, document: SourceDocument, maximum: int) -> None:
        self.document = document
        self.maximum = maximum
        self.diagnostics: list[Diagnostic] = []
        self.limit_reported = False

    @property
    def remaining(self) -> int:
        return max(0, self.maximum - len(self.diagnostics))

    def add(
        self,
        code: str,
        message: str,
        object_path: str,
        suggestion: str | None = None,
    ) -> None:
        if len(self.diagnostics) < self.maximum:
            self.diagnostics.append(
                Diagnostic(
                    code,
                    Severity.ERROR,
                    message,
                    self.document.location_for(object_path),
                    object_path,
                    suggestion,
                    self.document.import_chain_for(object_path),
                )
            )
            return
        self._report_limit()

    def append(self, diagnostics: list[Diagnostic]) -> None:
        for diagnostic in diagnostics:
            if len(self.diagnostics) >= self.maximum:
                self._report_limit()
                return
            self.diagnostics.append(diagnostic)

    def _report_limit(self) -> None:
        if self.limit_reported:
            return
        self.diagnostics.append(
            Diagnostic(
                _DIAGNOSTIC_LIMIT,
                Severity.ERROR,
                "construction-plan diagnostics exceed the configured "
                f"ceiling of {self.maximum}",
                self.document.location_for(""),
                "",
                import_chain=self.document.import_chain_for(""),
            )
        )
        self.limit_reported = True


def _mapping(value: Any) -> dict[str, Any] | None:
    return value if isinstance(value, dict) else None


def _string_value(value: dict[str, Any] | None, key: str, fallback: str = "") -> str:
    candidate = value.get(key) if value is not None else None
    return candidate if isinstance(candidate, str) else fallback


def _bool_value(value: dict[str, Any] | None, key: str, fallback: bool = False) -> bool:
    candidate = value.get(key) if value is not None else None
    return candidate if isinstance(candidate, bool) else fallback


def _declaration_names(document: Any, section: str) -> frozenset[str]:
    root = _mapping(document)
    declarations = _mapping(root.get(section)) if root is not None else None
    return frozenset(declarations) if declarations is not None else frozenset()


def _resolved_symbol(body: str, symbols: frozenset[str]) -> str | None:
    matches = [
        symbol
        for symbol in symbols
        if body == symbol
        or (
            len(body) > len(symbol)
            and body.startswith(symbol)
            and body[len(symbol)] in "./"
        )
    ]
    return max(matches, key=len) if matches else None


@dataclass(frozen=True, slots=True)
class _ResolvedReference:
    prefix: str
    id: str
    property_path: str
    node: str


def _resolve_reference(
    value: Any, symbols: Mapping[str, frozenset[str]]
) -> _ResolvedReference | None:
    if not isinstance(value, str) or ":" not in value:
        return None
    prefix, body = value.split(":", 1)
    names = symbols.get(prefix)
    if names is None:
        return None
    symbol = _resolved_symbol(body, names)
    if symbol is None:
        return None
    property_path = body[len(symbol) :]
    if property_path.startswith((".", "/")):
        property_path = property_path[1:]
    return _ResolvedReference(prefix, symbol, property_path, value)


def _materialize_defaults(value: Any, schema: Mapping[str, Any]) -> Any:
    result = deepcopy(value)
    if isinstance(result, dict):
        properties = schema.get("properties")
        if not isinstance(properties, dict):
            return result
        for name in sorted(properties):
            rule = properties[name]
            if not isinstance(rule, dict):
                continue
            if name not in result:
                if "default" in rule:
                    result[name] = deepcopy(rule["default"])
            else:
                result[name] = _materialize_defaults(result[name], rule)
    elif isinstance(result, list):
        items = schema.get("items")
        if isinstance(items, dict):
            result = [_materialize_defaults(item, items) for item in result]
    return result


def _source_json(document: SourceDocument, object_path: str) -> dict[str, Any]:
    source: dict[str, Any] = document.location_for(object_path).to_json()
    source["import_chain"] = [
        location.to_json() for location in document.import_chain_for(object_path)
    ]
    return source


@dataclass(frozen=True, slots=True)
class _GraphDependency:
    target: str
    path: str


def _topological_order(
    dependencies: Mapping[str, list[_GraphDependency]],
    sink: _ConstructionSink,
    code: str,
    kind: str,
) -> list[str]:
    color: dict[str, int] = {}
    stack: list[str] = []
    order: list[str] = []
    reported: set[str] = set()

    def visit(node: str) -> None:
        if color.get(node) in {1, 2}:
            return
        color[node] = 1
        stack.append(node)
        for dependency in dependencies.get(node, []):
            if color.get(dependency.target) == 1:
                beginning = stack.index(dependency.target)
                cycle = " -> ".join([*stack[beginning:], dependency.target])
                if cycle not in reported:
                    reported.add(cycle)
                    sink.add(
                        code,
                        f"{kind} dependency cycle: {cycle}",
                        dependency.path,
                    )
                continue
            visit(dependency.target)
        stack.pop()
        color[node] = 2
        order.append(node)

    for node in sorted(dependencies):
        visit(node)
    return order


def _provider_dependencies(
    document: SourceDocument,
) -> dict[str, list[_GraphDependency]]:
    graph: dict[str, list[_GraphDependency]] = {}
    names = _declaration_names(document.value, "providers")
    root = _mapping(document.value)
    providers = _mapping(root.get("providers")) if root is not None else None
    if providers is None:
        return graph
    for name in sorted(providers):
        graph[name] = []
        provider = _mapping(providers[name])
        sources = provider.get("sources") if provider is not None else None
        if not isinstance(sources, list):
            continue
        base = child_path(child_path("/providers", name), "sources")
        for index, spelling in enumerate(sources):
            if not isinstance(spelling, str) or not spelling.startswith("provider:"):
                continue
            target = _resolved_symbol(spelling[len("provider:") :], names)
            if target is not None:
                graph[name].append(_GraphDependency(target, index_path(base, index)))
    return graph


def _model_dependencies(document: SourceDocument) -> dict[str, list[_GraphDependency]]:
    graph: dict[str, list[_GraphDependency]] = {}
    names = _declaration_names(document.value, "models")
    root = _mapping(document.value)
    models = _mapping(root.get("models")) if root is not None else None
    if models is None:
        return graph
    for name in sorted(models):
        graph[name] = []
        model = _mapping(models[name])
        host = model.get("host") if model is not None else None
        if not isinstance(host, str) or not host.startswith("model:"):
            continue
        target = _resolved_symbol(host[len("model:") :], names)
        if target is not None:
            graph[name].append(
                _GraphDependency(
                    target, child_path(child_path("/models", name), "host")
                )
            )
    return graph


@dataclass(slots=True)
class _PlannedWidget:
    id: str
    type: str
    view: str
    path: str
    focusable: bool
    config: dict[str, Any]


def _widget_property_rule(
    widget: _PlannedWidget, property_name: str, catalog: DeclarativeCatalog
) -> Mapping[str, Any] | None:
    schema = catalog.widget_config_schemas.get(widget.type)
    properties = schema.get("properties") if schema is not None else None
    if not isinstance(properties, dict):
        return None
    rule = properties.get(property_name)
    return rule if isinstance(rule, dict) else None


def _binding_access(rule: Mapping[str, Any] | None) -> str:
    access = rule.get("x-avui-binding") if rule is not None else None
    return access if isinstance(access, str) else ""


def _readable(access: str) -> bool:
    return access in {"read", "read-write"}


def _writable(access: str) -> bool:
    return access in {"write", "read-write"}


def _validate_widget_endpoint(
    sink: _ConstructionSink,
    reference: _ResolvedReference,
    object_path: str,
    require_read: bool,
    require_write: bool,
    widgets: Mapping[str, _PlannedWidget],
    catalog: DeclarativeCatalog,
) -> None:
    widget = widgets.get(reference.id)
    if widget is None:
        return
    property_name = reference.property_path
    if not property_name:
        sink.add(
            _BINDING,
            f"widget binding endpoint '{reference.node}' requires a property path",
            object_path,
        )
        return
    rule = _widget_property_rule(widget, property_name, catalog)
    if rule is None:
        sink.add(
            _BINDING,
            f"widget '{reference.id}' of type '{widget.type}' has no declared "
            f"property '{property_name}'",
            object_path,
        )
        return
    access = _binding_access(rule)
    if require_read and not _readable(access):
        sink.add(
            _BINDING,
            f"widget property '{reference.id}.{property_name}' is not a readable "
            "binding source",
            object_path,
        )
    if require_write and not _writable(access):
        sink.add(
            _BINDING,
            f"widget property '{reference.id}.{property_name}' is not a writable "
            "binding target",
            object_path,
        )


@dataclass(frozen=True, slots=True)
class _BindingEdge:
    target: str
    binding_id: str
    path: str


def _validate_binding_cycles(
    sink: _ConstructionSink, edges: Mapping[str, list[_BindingEdge]]
) -> None:
    color: dict[str, int] = {}
    stack: list[str] = []
    edge_stack: list[str] = []
    reported: set[str] = set()

    def visit(node: str) -> None:
        color[node] = 1
        stack.append(node)
        for edge in edges.get(node, []):
            if color.get(edge.target) == 1:
                offset = stack.index(edge.target)
                ids = [edge.binding_id]
                cycle_nodes: list[str] = []
                for index in range(offset, len(stack)):
                    cycle_nodes.append(stack[index])
                    if index > offset and index - 1 < len(edge_stack):
                        ids.append(edge_stack[index - 1])
                cycle = " -> ".join([*cycle_nodes, edge.target])
                single_binding = all(item == ids[0] for item in ids)
                if not single_binding and cycle not in reported:
                    reported.add(cycle)
                    sink.add(
                        _BINDING_CYCLE,
                        f"binding dependency cycle: {cycle}",
                        edge.path,
                    )
                continue
            if color.get(edge.target, 0) == 0:
                edge_stack.append(edge.binding_id)
                visit(edge.target)
                edge_stack.pop()
        stack.pop()
        color[node] = 2

    for node in sorted(edges):
        if color.get(node, 0) == 0:
            visit(node)


def _validate_bindings(
    sink: _ConstructionSink,
    document: SourceDocument,
    widgets: Mapping[str, _PlannedWidget],
    catalog: DeclarativeCatalog,
) -> list[str]:
    order: list[str] = []
    symbols = {
        "provider": _declaration_names(document.value, "providers"),
        "model": _declaration_names(document.value, "models"),
        "widget": frozenset(widgets),
    }
    edges: dict[str, list[_BindingEdge]] = {}
    root = _mapping(document.value)
    bindings = root.get("bindings") if root is not None else None
    if not isinstance(bindings, list):
        return order
    for index, binding_value in enumerate(bindings):
        binding = _mapping(binding_value)
        if binding is None:
            continue
        base = index_path("/bindings", index)
        binding_id = _string_value(binding, "id")
        if binding_id:
            order.append(binding_id)
        if "source" not in binding or "target" not in binding:
            continue
        source = _resolve_reference(binding["source"], symbols)
        target = _resolve_reference(binding["target"], symbols)
        if source is None or target is None:
            continue
        source_path = child_path(base, "source")
        target_path = child_path(base, "target")
        direction = _string_value(binding, "direction", "one-way")
        if source.prefix == "widget" and direction != "one-way-to-source":
            _validate_widget_endpoint(
                sink, source, source_path, True, False, widgets, catalog
            )
        if target.prefix == "provider":
            sink.add(
                _BINDING,
                f"provider '{target.id}' is not a writable binding target",
                target_path,
            )
        elif target.prefix == "widget":
            _validate_widget_endpoint(
                sink, target, target_path, False, True, widgets, catalog
            )
        if direction != "one-way":
            if source.prefix == "provider":
                sink.add(
                    _BINDING,
                    "to-source binding direction requires a writable source, but "
                    f"provider '{source.id}' is read-only",
                    source_path,
                )
            elif source.prefix == "widget":
                _validate_widget_endpoint(
                    sink, source, source_path, False, True, widgets, catalog
                )
            if target.prefix == "widget":
                _validate_widget_endpoint(
                    sink, target, target_path, True, False, widgets, catalog
                )
        edges.setdefault(source.node, []).append(
            _BindingEdge(target.node, binding_id, base)
        )
        if direction != "one-way":
            edges.setdefault(target.node, []).append(
                _BindingEdge(source.node, binding_id, base)
            )
    _validate_binding_cycles(sink, edges)
    return order


def _effective_profile(
    document: SourceDocument, options: ConstructionPlanOptions
) -> str:
    if options.profile_override is not None:
        return options.profile_override
    root = _mapping(document.value)
    application = _mapping(root.get("application")) if root is not None else None
    return _string_value(application, "profile")


def _effective_settings(document: SourceDocument, profile_name: str) -> dict[str, Any]:
    settings: dict[str, Any] = {}
    profiles = profile_matrix().get("profiles", {})
    profile = profiles.get(profile_name) if isinstance(profiles, dict) else None
    defaults = profile.get("defaults") if isinstance(profile, dict) else None
    if isinstance(defaults, dict):
        settings = deepcopy(defaults)
    root = _mapping(document.value)
    declared = _mapping(root.get("settings")) if root is not None else None
    if declared is not None:
        for name in sorted(declared):
            settings[name] = deepcopy(declared[name])
    return settings


def _construction_declarations(document: SourceDocument) -> dict[str, Any]:
    root = _mapping(document.value)
    declarations: dict[str, Any] = {}
    for name, fallback in (
        ("providers", {}),
        ("models", {}),
        ("transforms", {}),
        ("bindings", []),
        ("commands", {}),
        ("keymaps", []),
        ("themes", []),
        ("persistence", {}),
        ("control", {}),
        ("plugins", []),
    ):
        declarations[name] = (
            deepcopy(root[name]) if root is not None and name in root else fallback
        )
    declarations["extensions"] = (
        {name: deepcopy(root[name]) for name in sorted(root) if name.startswith("x-")}
        if root is not None
        else {}
    )
    return declarations


def _validate_progress_config(
    sink: _ConstructionSink, widget: _PlannedWidget, transform_names: frozenset[str]
) -> None:
    if widget.type != "progress-bar":
        return
    fields = widget.config.get("detail_fields")
    if isinstance(fields, list):
        for index, name in enumerate(fields):
            if isinstance(name, str) and name not in transform_names:
                sink.add(
                    _WIDGET_CONFIG,
                    f"progress-bar detail_fields names an unregistered "
                    f"transform '{name}'",
                    index_path(child_path(widget.path, "detail_fields"), index),
                )
    minimum = widget.config.get("min")
    maximum = widget.config.get("max")
    value = widget.config.get("value")
    if (
        isinstance(minimum, bool)
        or not isinstance(minimum, (int, float))
        or isinstance(maximum, bool)
        or not isinstance(maximum, (int, float))
    ):
        return
    if minimum > maximum:
        sink.add(
            _WIDGET_CONFIG,
            "progress-bar min must not exceed max",
            widget.path,
        )
        return
    if (
        _string_value(widget.config, "clamp_policy") == "error"
        and not isinstance(value, bool)
        and isinstance(value, (int, float))
        and (value < minimum or value > maximum)
    ):
        sink.add(
            _WIDGET_CONFIG,
            "progress-bar value is outside [min,max] under clamp_policy: error",
            child_path(widget.path, "value"),
        )


def _validate_container_vectors(
    sink: _ConstructionSink, widget: _PlannedWidget
) -> None:
    children = widget.config.get("children")
    child_count = len(children) if isinstance(children, list) else 0
    for name in (
        "tracks",
        "items",
        "edges",
        "extents",
        "placements",
        "weights",
        "minima",
    ):
        values = widget.config.get(name)
        if isinstance(values, list) and len(values) > child_count:
            sink.add(
                _WIDGET_CONFIG,
                f"container field '{name}' has {len(values)} entries for only "
                f"{child_count} children",
                child_path(widget.path, name),
            )


def _validate_tabs_config(sink: _ConstructionSink, widget: _PlannedWidget) -> None:
    if widget.type != "tabs":
        return
    children = widget.config.get("children")
    active = widget.config.get("active_index")
    if (
        not isinstance(children, list)
        or isinstance(active, bool)
        or not isinstance(active, int)
    ):
        return
    if active >= 0 and active >= len(children):
        sink.add(
            _WIDGET_CONFIG,
            "tabs active_index must select one of its children",
            child_path(widget.path, "active_index"),
        )


def build_app_construction_plan(
    document: SourceDocument,
    options: ConstructionPlanOptions | None = None,
) -> ConstructionResult:
    """Materialize and validate a complete inert stage-10 build plan."""

    settings = options or ConstructionPlanOptions()
    sink = _ConstructionSink(document, settings.max_diagnostics)
    widgets_by_id: dict[str, _PlannedWidget] = {}
    widgets_by_view: dict[str, list[str]] = {}
    pending_focus: list[tuple[str, str, str]] = []
    widget_plan: list[dict[str, Any]] = []
    view_plan: list[dict[str, Any]] = []
    transform_names = (
        _declaration_names(document.value, "transforms")
        | settings.catalog.transform_types
    )

    def plan_widget(
        value: Any,
        object_path: str,
        view_name: str,
        parent: str | None,
        relation: str,
    ) -> None:
        widget = _mapping(value)
        if widget is None:
            return
        widget_id = _string_value(widget, "id")
        type_name = _string_value(widget, "type")
        config: Any = deepcopy(widget)
        schema = settings.catalog.widget_config_schemas.get(type_name)
        if type_name and type_name in settings.catalog.widget_types and schema is None:
            sink.add(
                _WIDGET_SCHEMA,
                f"registered widget type '{type_name}' has no config-schema document",
                child_path(object_path, "type"),
            )
        elif schema is not None:
            if sink.remaining > 0:
                sink.append(
                    validate_schema_fragment(
                        document,
                        widget,
                        dict(schema),
                        object_path,
                        StructuralValidationOptions(
                            strict_unknown_keys=settings.strict_unknown_keys,
                            max_diagnostics=sink.remaining,
                        ),
                    )
                )
            config = _materialize_defaults(widget, schema)
        if not isinstance(config, dict):
            config = deepcopy(widget)
        focusable = type_name in settings.catalog.focusable_widget_types
        if type_name == "label" and _bool_value(config, "selectable"):
            focusable = True
        if widget_id:
            planned = _PlannedWidget(
                widget_id,
                type_name,
                view_name,
                object_path,
                focusable,
                config,
            )
            widgets_by_id.setdefault(widget_id, planned)
            widgets_by_view.setdefault(view_name, []).append(widget_id)
            _validate_progress_config(sink, planned, transform_names)
            _validate_container_vectors(sink, planned)
            _validate_tabs_config(sink, planned)
        widget_plan.append(
            {
                "id": widget_id,
                "type": type_name,
                "view": view_name,
                "parent": parent,
                "relation": relation,
                "focusable": focusable,
                "config": config,
                "object_path": object_path,
                "source": _source_json(document, object_path),
            }
        )
        children = widget.get("children")
        if isinstance(children, list):
            base = child_path(object_path, "children")
            for index, child in enumerate(children):
                plan_widget(
                    child,
                    index_path(base, index),
                    view_name,
                    widget_id or parent,
                    f"child:{index}",
                )
        slots = widget.get("slots")
        if isinstance(slots, dict):
            for name in sorted(slots):
                plan_widget(
                    slots[name],
                    child_path(child_path(object_path, "slots"), name),
                    view_name,
                    widget_id or parent,
                    f"slot:{name}",
                )
        body = widget.get("body")
        if type_name == "dialog" and isinstance(body, dict):
            plan_widget(
                body,
                child_path(object_path, "body"),
                view_name,
                widget_id or parent,
                "slot:body",
            )

    root = _mapping(document.value)
    views = _mapping(root.get("views")) if root is not None else None
    if views is not None:
        for view_name in sorted(views):
            view = _mapping(views[view_name])
            if view is None:
                continue
            view_path = child_path("/views", view_name)
            roots: list[str] = []
            children = view.get("children")
            if isinstance(children, list):
                base = child_path(view_path, "children")
                for index, child in enumerate(children):
                    child_widget = _mapping(child)
                    widget_id = _string_value(child_widget, "id")
                    if widget_id:
                        roots.append(widget_id)
                    plan_widget(
                        child,
                        index_path(base, index),
                        view_name,
                        None,
                        f"root:{index}",
                    )
            slots = view.get("slots")
            if isinstance(slots, dict):
                for name in sorted(slots):
                    slot_widget = _mapping(slots[name])
                    widget_id = _string_value(slot_widget, "id")
                    if widget_id:
                        roots.append(widget_id)
                    plan_widget(
                        slots[name],
                        child_path(child_path(view_path, "slots"), name),
                        view_name,
                        None,
                        f"root-slot:{name}",
                    )
            declared_focus = view.get("focus")
            focus_entry: str | None = None
            if isinstance(declared_focus, str):
                focus_entry = declared_focus
                pending_focus.append(
                    (view_name, declared_focus, child_path(view_path, "focus"))
                )
            else:
                for widget_id in widgets_by_view.get(view_name, []):
                    candidate = widgets_by_id.get(widget_id)
                    if candidate is not None and candidate.focusable:
                        focus_entry = widget_id
                        break
            view_plan.append(
                {"id": view_name, "roots": roots, "focus_entry": focus_entry}
            )

    for view_name, target_id, object_path in pending_focus:
        target = widgets_by_id.get(target_id)
        if target is None:
            continue
        if target.view != view_name:
            sink.add(
                _FOCUS,
                f"view focus target '{target_id}' belongs to view '{target.view}'",
                object_path,
            )
        elif not target.focusable:
            sink.add(
                _FOCUS,
                f"view focus target '{target_id}' is not focusable",
                object_path,
            )

    provider_order = _topological_order(
        _provider_dependencies(document), sink, _PROVIDER_CYCLE, "provider"
    )
    model_order = _topological_order(
        _model_dependencies(document), sink, _MODEL_CYCLE, "model"
    )
    binding_order = _validate_bindings(sink, document, widgets_by_id, settings.catalog)
    command_order = sorted(_declaration_names(document.value, "commands"))
    theme_order: list[str] = []
    themes = root.get("themes") if root is not None else None
    if isinstance(themes, list):
        for theme_value in themes:
            name = _string_value(_mapping(theme_value), "name")
            if name:
                theme_order.append(name)

    profile = _effective_profile(document, settings)
    application = (
        deepcopy(root["application"])
        if root is not None and isinstance(root.get("application"), dict)
        else {}
    )
    application["profile"] = profile
    plan = ConstructionPlan(
        {
            "application": application,
            "effective_settings": _effective_settings(document, profile),
            "declarations": _construction_declarations(document),
            "provider_order": provider_order,
            "model_order": model_order,
            "views": view_plan,
            "widgets": widget_plan,
            "binding_order": binding_order,
            "command_order": command_order,
            "theme_order": theme_order,
        }
    )
    if root is not None and "persistence" in root:
        plan.value["persistence"] = deepcopy(root["persistence"])
    return ConstructionResult(SourceResult(document, sink.diagnostics), plan)


def load_fully_validated_app(
    root_path: str | Path,
    composition_options: CompositionOptions | None = None,
    structural_options: StructuralValidationOptions = StructuralValidationOptions(),
    registry_options: RegistryValidationOptions | None = None,
    semantic_options: SemanticValidationOptions | None = None,
    security_options: SecurityValidationOptions | None = None,
    construction_options: ConstructionPlanOptions | None = None,
) -> ConstructionResult:
    """Run all ten inert declarative loading and validation stages."""

    registry = registry_options or RegistryValidationOptions()
    semantic = semantic_options or SemanticValidationOptions()
    security = security_options or SecurityValidationOptions()
    construction = construction_options or ConstructionPlanOptions()
    semantic = replace(semantic, catalog=registry.catalog)
    construction = replace(construction, catalog=registry.catalog)

    profile_override = (
        construction.profile_override
        if construction.profile_override is not None
        else security.profile_override
        if security.profile_override is not None
        else registry.profile_override
    )
    if profile_override is not None:
        registry = replace(registry, profile_override=profile_override)
        security = replace(security, profile_override=profile_override)
        construction = replace(construction, profile_override=profile_override)

    source = load_security_validated_app(
        root_path,
        composition_options,
        structural_options,
        registry,
        semantic,
        security,
    )
    if source.document is None:
        return ConstructionResult(source)
    result = build_app_construction_plan(source.document, construction)
    source.document = result.source.document
    source.diagnostics.extend(result.source.diagnostics)
    result.source = source
    return result
