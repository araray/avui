"""Live named-transform construction from stage-10 plans."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, NoReturn

from avui.errors import ConfigurationError
from avui.data import (
    TransformCompileError,
    TransformExpression,
    TransformRegistry,
    TransformResult,
    compile_transform_expression,
)

from .construction import ConstructionPlan


class TransformConstructionError(ConfigurationError):
    """A declarative transform cannot form a bounded live expression."""

    def __init__(self, transform_id: str, object_path: str, detail: str) -> None:
        message = "config.transform-construction"
        if transform_id:
            message += f": transform {transform_id!r}"
        if object_path:
            message += f" at {object_path}"
        super().__init__(f"{message}: {detail}")
        self.transform_id = transform_id
        self.object_path = object_path


class RuntimeTransformGraph:
    """Own the transform registry and deterministic declaration order."""

    def __init__(self) -> None:
        self.registry = TransformRegistry.with_builtins()
        self._transform_order: list[str] = []

    @property
    def transform_order(self) -> tuple[str, ...]:
        return tuple(self._transform_order)


def _fail(transform_id: str, object_path: str, detail: str) -> NoReturn:
    raise TransformConstructionError(transform_id, object_path, detail)


def instantiate_transform_graph(plan: ConstructionPlan) -> RuntimeTransformGraph:
    """Compile every declared transform into one isolated registry."""

    if not isinstance(plan, ConstructionPlan):
        raise TypeError("transform graph construction requires a ConstructionPlan")
    declarations = plan.value.get("declarations")
    if not isinstance(declarations, dict):
        _fail("", "/declarations", "plan declarations must be an object")
    transforms = declarations.get("transforms")
    if not isinstance(transforms, dict):
        _fail(
            "",
            "/declarations/transforms",
            "plan transform declarations must be an object",
        )
    graph = RuntimeTransformGraph()
    for identifier, source in transforms.items():
        path = f"/declarations/transforms/{identifier}"
        if not isinstance(identifier, str) or not identifier:
            _fail("", path, "transform id must be a non-empty string")
        if not isinstance(source, str) or not source:
            _fail(
                identifier,
                path,
                "transform declaration must be a non-empty expression string",
            )
        if graph.registry.contains(identifier):
            _fail(identifier, path, "declaration cannot shadow a built-in transform")
        try:
            expression = compile_transform_expression(source)

            def evaluate(
                value: Any,
                _args: Mapping[str, Any],
                *,
                compiled: TransformExpression = expression,
            ) -> TransformResult:
                return compiled.eval(value)

            graph.registry.add(
                identifier,
                evaluate,
                "declarative restricted expression",
            )
        except TransformCompileError as error:
            _fail(
                identifier,
                path,
                f"expression failed at code-point {error.position}: {error.message}",
            )
        except (TypeError, ValueError, RuntimeError) as error:
            _fail(identifier, path, str(error))
        graph._transform_order.append(identifier)
    return graph


__all__ = [
    "RuntimeTransformGraph",
    "TransformConstructionError",
    "instantiate_transform_graph",
]
