"""Live binding-graph construction from stage-10 plans."""

from __future__ import annotations

from typing import Any, NoReturn

from avui.data import (
    BindingContext,
    BindingDeclaration,
    BindingEngine,
    BindingError,
    ModelRegistry,
    ProviderManager,
    TransformRegistry,
    WidgetBindingRegistry,
    make_property_adapter,
)
from avui.runtime import Application

from .construction import ConstructionPlan
from .widget_runtime import RuntimeWidgetForest


class BindingConstructionError(RuntimeError):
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

    @property
    def binding_order(self) -> tuple[str, ...]:
        return tuple(self._binding_order)

    def close(self) -> None:
        self.engine.close()


def _fail(binding_id: str, object_path: str, detail: str) -> NoReturn:
    raise BindingConstructionError(binding_id, object_path, detail)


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
            if "model" not in config or planned_widget.get("type") != "progress-bar":
                continue
            widget_id = planned_widget.get("id")
            source = config.get("model")
            if not isinstance(widget_id, str) or not widget_id or not isinstance(source, str):
                _fail("", plan_path, "model-bound widget plan is malformed")
            object_path = planned_widget.get("object_path", plan_path)
            if not isinstance(object_path, str):
                object_path = plan_path
            implicit_id = f"widget-model/{widget_id}"
            target = f"widget:{widget_id}.value"
            if implicit_id in by_id:
                _fail(
                    implicit_id,
                    f"{object_path}/model",
                    "implicit widget-model binding id conflicts with an explicit binding",
                )
            if target in explicit_targets:
                _fail(
                    implicit_id,
                    f"{object_path}/model",
                    "model shorthand and an explicit binding both write the widget value",
                )
            try:
                graph.engine.add(
                    BindingDeclaration(
                        id=implicit_id,
                        source=source,
                        target=target,
                        type="number",
                    )
                )
            except (BindingError, TypeError, ValueError, RuntimeError) as error:
                _fail(implicit_id, f"{object_path}/model", str(error))
            graph._binding_order.append(implicit_id)

        graph.engine.synchronize()
        return graph
    except BaseException:
        graph.close()
        raise


__all__ = [
    "BindingConstructionError",
    "RuntimeBindingGraph",
    "instantiate_binding_graph",
]
