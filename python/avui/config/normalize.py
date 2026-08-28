"""Canonical declarative document normalization (AVUI-CFG-029)."""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping

from avui.config_schema import app_schema

from .construction import ConstructionResult


def _resolve_schema(
    schema: Mapping[str, Any], root_schema: Mapping[str, Any]
) -> Mapping[str, Any]:
    reference = schema.get("$ref")
    if not isinstance(reference, str) or not reference.startswith("#/$defs/"):
        return schema
    name = reference.removeprefix("#/$defs/")
    definitions = root_schema.get("$defs")
    resolved = definitions.get(name) if isinstance(definitions, dict) else None
    return resolved if isinstance(resolved, dict) else schema


def _materialize_schema_defaults(
    value: Any,
    schema: Mapping[str, Any],
    root_schema: Mapping[str, Any],
) -> Any:
    rule = _resolve_schema(schema, root_schema)
    result = deepcopy(value)
    if isinstance(result, dict):
        properties = rule.get("properties")
        if not isinstance(properties, dict):
            return result
        for name in sorted(properties):
            property_rule = properties[name]
            if not isinstance(property_rule, dict):
                continue
            if name not in result:
                if "default" in property_rule:
                    result[name] = deepcopy(property_rule["default"])
            else:
                result[name] = _materialize_schema_defaults(
                    result[name], property_rule, root_schema
                )
    elif isinstance(result, list):
        items = rule.get("items")
        if isinstance(items, dict):
            result = [
                _materialize_schema_defaults(item, items, root_schema)
                for item in result
            ]
    return result


def _set_pointer(root: Any, object_path: str, value: Any) -> None:
    if not object_path:
        raise ValueError("the normalized root cannot be replaced by a widget")
    current = root
    segments = object_path.removeprefix("/").split("/")
    for raw in segments[:-1]:
        segment = raw.replace("~1", "/").replace("~0", "~")
        current = (
            current[int(segment)] if isinstance(current, list) else current[segment]
        )
    raw = segments[-1]
    segment = raw.replace("~1", "/").replace("~0", "~")
    if isinstance(current, list):
        current[int(segment)] = deepcopy(value)
    else:
        current[segment] = deepcopy(value)


def normalize_app_document(result: ConstructionResult) -> dict[str, Any]:
    """Return the canonical expanded/defaulted model from a successful plan."""

    if result.plan is None or result.source.document is None or result.has_errors:
        raise ValueError(
            "normalization requires a parseable, error-free construction plan"
        )
    source = result.source.document.value
    if not isinstance(source, dict):
        raise ValueError("normalization requires an application object")
    normalized = deepcopy(source)
    plan = result.plan.value
    application = plan.get("application")
    settings = plan.get("effective_settings")
    if isinstance(application, dict):
        normalized["application"] = deepcopy(application)
    if isinstance(settings, dict):
        normalized["settings"] = deepcopy(settings)
    widgets = plan.get("widgets")
    if isinstance(widgets, list):
        for widget in widgets:
            if not isinstance(widget, dict):
                continue
            object_path = widget.get("object_path")
            config = widget.get("config")
            if isinstance(object_path, str) and isinstance(config, dict):
                _set_pointer(normalized, object_path, config)
    schema = app_schema()
    materialized = _materialize_schema_defaults(normalized, schema, schema)
    if not isinstance(materialized, dict):
        raise ValueError("normalized application must remain an object")
    return materialized
