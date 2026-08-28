"""Resolved, off-terminal declarative inspection reports (AVUI-CLI-002/007)."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any, Iterable, Mapping

from .construction import ConstructionResult
from .security import TrustStance, classify_app_security
from .source import SourceDocument, child_path, index_path
from .validation import DeclarativeCatalog, core_declarative_catalog

INSPECTION_SCHEMA = "avui.inspect/v1"
_REDACTED = "[REDACTED]"
_SENSITIVE_KEY_MARKERS = (
    "password",
    "passwd",
    "token",
    "secret",
    "credential",
    "api_key",
    "api-key",
    "authorization",
)


def _mapping(value: Any) -> dict[str, Any] | None:
    return value if isinstance(value, dict) else None


def _looks_sensitive(key: str) -> bool:
    lowered = key.lower()
    return any(marker in lowered for marker in _SENSITIVE_KEY_MARKERS)


def _redact(value: Any, key: str = "") -> Any:
    if key and _looks_sensitive(key):
        if isinstance(value, str) and value.startswith("${secret:"):
            return value
        return _REDACTED
    if isinstance(value, dict):
        return {name: _redact(value[name], name) for name in sorted(value)}
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return deepcopy(value)


def _declarations(root: dict[str, Any] | None, section: str) -> dict[str, Any]:
    value = _mapping(root.get(section)) if root is not None else None
    return value if value is not None else {}


def _theme_names(root: dict[str, Any] | None) -> frozenset[str]:
    values = root.get("themes") if root is not None else None
    if not isinstance(values, list):
        return frozenset()
    return frozenset(
        name
        for item in values
        if isinstance(item, dict)
        for name in [item.get("name")]
        if isinstance(name, str) and name
    )


def _walk_widget(value: Any, object_path: str) -> Iterable[tuple[dict[str, Any], str]]:
    widget = _mapping(value)
    if widget is None:
        return
    yield widget, object_path
    children = widget.get("children")
    if isinstance(children, list):
        base = child_path(object_path, "children")
        for index, child in enumerate(children):
            yield from _walk_widget(child, index_path(base, index))
    slots = _mapping(widget.get("slots"))
    if slots is not None:
        for name in sorted(slots):
            yield from _walk_widget(
                slots[name], child_path(child_path(object_path, "slots"), name)
            )


def _widgets(root: dict[str, Any] | None) -> list[tuple[dict[str, Any], str]]:
    result: list[tuple[dict[str, Any], str]] = []
    views = _mapping(root.get("views")) if root is not None else None
    if views is None:
        return result
    for view_name in sorted(views):
        view = _mapping(views[view_name])
        if view is None:
            continue
        view_path = child_path("/views", view_name)
        children = view.get("children")
        if isinstance(children, list):
            base = child_path(view_path, "children")
            for index, child in enumerate(children):
                result.extend(_walk_widget(child, index_path(base, index)))
        slots = _mapping(view.get("slots"))
        if slots is not None:
            for name in sorted(slots):
                result.extend(
                    _walk_widget(
                        slots[name], child_path(child_path(view_path, "slots"), name)
                    )
                )
    return result


def _longest_symbol(body: str, names: frozenset[str]) -> str | None:
    matches = [
        name
        for name in names
        if body == name
        or (len(body) > len(name) and body.startswith(name) and body[len(name)] in "./")
    ]
    return max(matches, key=len) if matches else None


def _source_fields(document: SourceDocument, object_path: str) -> dict[str, Any]:
    return {
        "source": document.location_for(object_path).to_json(),
        "import_chain": [
            location.to_json() for location in document.import_chain_for(object_path)
        ],
    }


def _reference(
    document: SourceDocument,
    object_path: str,
    spelling: str,
    allowed: frozenset[str],
    symbols: Mapping[str, frozenset[str]],
    declared: Mapping[str, frozenset[str]],
    bare_namespace: str | None = None,
) -> dict[str, Any]:
    namespace: str | None = bare_namespace
    body = spelling
    if bare_namespace is None and ":" in spelling:
        namespace, body = spelling.split(":", 1)
    names = symbols.get(namespace, frozenset()) if namespace in allowed else frozenset()
    target = _longest_symbol(body, names) if namespace in allowed else None
    property_path = ""
    if target is not None:
        property_path = body[len(target) :]
        if property_path.startswith((".", "/")):
            property_path = property_path[1:]
    origin: str | None = None
    if target is not None and namespace is not None:
        origin = (
            "document" if target in declared.get(namespace, frozenset()) else "registry"
        )
    return {
        "object_path": object_path,
        "spelling": spelling,
        "namespace": namespace,
        "target": target,
        "property_path": property_path,
        "origin": origin,
        "resolved": target is not None,
        **_source_fields(document, object_path),
    }


def _reference_report(
    document: SourceDocument, catalog: DeclarativeCatalog
) -> list[dict[str, Any]]:
    root = _mapping(document.value)
    declared = {
        "provider": frozenset(_declarations(root, "providers")),
        "model": frozenset(_declarations(root, "models")),
        "transform": frozenset(_declarations(root, "transforms")),
        "command": frozenset(_declarations(root, "commands")),
        "widget": frozenset(
            widget_id
            for widget, _ in _widgets(root)
            for widget_id in [widget.get("id")]
            if isinstance(widget_id, str) and widget_id
        ),
        "theme": _theme_names(root),
    }
    symbols = {
        **declared,
        "transform": declared["transform"] | catalog.transform_types,
        "command": declared["command"] | catalog.command_names,
    }
    references: list[dict[str, Any]] = []

    def add(
        value: Any,
        object_path: str,
        allowed: frozenset[str],
        bare_namespace: str | None = None,
    ) -> None:
        if isinstance(value, str) and value:
            references.append(
                _reference(
                    document,
                    object_path,
                    value,
                    allowed,
                    symbols,
                    declared,
                    bare_namespace,
                )
            )

    providers = _declarations(root, "providers")
    for name in sorted(providers):
        provider = _mapping(providers[name])
        sources = provider.get("sources") if provider is not None else None
        if isinstance(sources, list):
            base = child_path(child_path("/providers", name), "sources")
            for index, value in enumerate(sources):
                add(value, index_path(base, index), frozenset({"provider"}))

    models = _declarations(root, "models")
    for name in sorted(models):
        model = _mapping(models[name])
        if model is not None and "host" in model:
            add(
                model["host"],
                child_path(child_path("/models", name), "host"),
                frozenset({"model"}),
            )

    bindings = root.get("bindings") if root is not None else None
    if isinstance(bindings, list):
        for index, value in enumerate(bindings):
            binding = _mapping(value)
            if binding is None:
                continue
            binding_path = index_path("/bindings", index)
            for field_name in ("source", "target"):
                if field_name in binding:
                    add(
                        binding[field_name],
                        child_path(binding_path, field_name),
                        frozenset({"model", "provider", "widget"}),
                    )
            transforms = binding.get("transform")
            if isinstance(transforms, list):
                transform_path = child_path(binding_path, "transform")
                for transform_index, transform in enumerate(transforms):
                    if isinstance(transform, str) and transform in symbols["transform"]:
                        add(
                            transform,
                            index_path(transform_path, transform_index),
                            frozenset({"transform"}),
                            "transform",
                        )

    commands = _declarations(root, "commands")
    for name in sorted(commands):
        command = _mapping(commands[name])
        if command is not None and "command" in command:
            add(
                command["command"],
                child_path(child_path("/commands", name), "command"),
                frozenset({"command"}),
            )

    keymaps = root.get("keymaps") if root is not None else None
    if isinstance(keymaps, list):
        for index, value in enumerate(keymaps):
            keymap = _mapping(value)
            if keymap is not None and "command" in keymap:
                add(
                    keymap["command"],
                    child_path(index_path("/keymaps", index), "command"),
                    frozenset({"command"}),
                )

    views = _mapping(root.get("views")) if root is not None else None
    if views is not None:
        for name in sorted(views):
            view = _mapping(views[name])
            if view is not None and "focus" in view:
                add(
                    view["focus"],
                    child_path(child_path("/views", name), "focus"),
                    frozenset({"widget"}),
                    "widget",
                )

    for widget, object_path in _widgets(root):
        for field_name, namespace in (
            ("model", "model"),
            ("command", "command"),
            ("theme", "theme"),
        ):
            if field_name in widget:
                add(
                    widget[field_name],
                    child_path(object_path, field_name),
                    frozenset({namespace}),
                )
    return sorted(references, key=lambda item: item["object_path"])


def _node(
    document: SourceDocument, name: str, value: Any, object_path: str
) -> dict[str, Any]:
    type_name = value.get("type") if isinstance(value, dict) else None
    return {
        "id": name,
        "type": type_name if isinstance(type_name, str) else None,
        "object_path": object_path,
        **_source_fields(document, object_path),
    }


def _graph_report(document: SourceDocument) -> dict[str, Any]:
    root = _mapping(document.value)
    providers = _declarations(root, "providers")
    provider_edges: list[dict[str, Any]] = []
    for name in sorted(providers):
        provider = _mapping(providers[name])
        sources = provider.get("sources") if provider is not None else None
        if not isinstance(sources, list):
            continue
        base = child_path(child_path("/providers", name), "sources")
        for index, spelling in enumerate(sources):
            if isinstance(spelling, str) and spelling.startswith("provider:"):
                body = spelling[len("provider:") :]
                target = _longest_symbol(body, frozenset(providers))
                if target is not None:
                    object_path = index_path(base, index)
                    provider_edges.append(
                        {
                            "from": target,
                            "to": name,
                            "object_path": object_path,
                            **_source_fields(document, object_path),
                        }
                    )

    models = _declarations(root, "models")
    model_edges: list[dict[str, Any]] = []
    for name in sorted(models):
        model = _mapping(models[name])
        host = model.get("host") if model is not None else None
        if isinstance(host, str) and host.startswith("model:"):
            target = _longest_symbol(host[len("model:") :], frozenset(models))
            if target is not None:
                object_path = child_path(child_path("/models", name), "host")
                model_edges.append(
                    {
                        "from": target,
                        "to": name,
                        "object_path": object_path,
                        **_source_fields(document, object_path),
                    }
                )

    binding_edges: list[dict[str, Any]] = []
    bindings = root.get("bindings") if root is not None else None
    if isinstance(bindings, list):
        for index, value in enumerate(bindings):
            binding = _mapping(value)
            if binding is None:
                continue
            object_path = index_path("/bindings", index)
            binding_id = binding.get("id")
            source = binding.get("source")
            target = binding.get("target")
            direction = binding.get("direction", "one-way")
            transforms = binding.get("transform", [])
            binding_edges.append(
                {
                    "id": binding_id if isinstance(binding_id, str) else f"@{index}",
                    "source": source if isinstance(source, str) else None,
                    "target": target if isinstance(target, str) else None,
                    "direction": direction if isinstance(direction, str) else None,
                    "transforms": deepcopy(transforms)
                    if isinstance(transforms, list)
                    else [],
                    "object_path": object_path,
                    **_source_fields(document, object_path),
                }
            )

    return {
        "providers": {
            "nodes": [
                _node(document, name, providers[name], child_path("/providers", name))
                for name in sorted(providers)
            ],
            "edges": provider_edges,
        },
        "models": {
            "nodes": [
                _node(document, name, models[name], child_path("/models", name))
                for name in sorted(models)
            ],
            "edges": model_edges,
        },
        "bindings": {"edges": binding_edges},
    }


def _section_report(document: SourceDocument) -> list[dict[str, Any]]:
    root = _mapping(document.value)
    if root is None:
        return []
    result: list[dict[str, Any]] = []
    for name in sorted(root):
        value = root[name]
        object_path = child_path("", name)
        kind = (
            "mapping"
            if isinstance(value, dict)
            else "sequence"
            if isinstance(value, list)
            else "scalar"
        )
        size = len(value) if isinstance(value, (dict, list)) else 1
        result.append(
            {
                "name": name,
                "kind": kind,
                "size": size,
                "object_path": object_path,
                **_source_fields(document, object_path),
            }
        )
    return result


def _provenance_report(document: SourceDocument) -> list[dict[str, Any]]:
    return [
        {
            "object_path": object_path,
            "location": document.provenance[object_path].to_json(),
            "import_chain": [
                location.to_json()
                for location in document.import_chain_for(object_path)
            ],
            "secret_reference": object_path in document.secret_paths,
        }
        for object_path in sorted(document.provenance)
    ]


def build_app_inspection(
    result: ConstructionResult,
    config: str | Path,
    trust: TrustStance = TrustStance.INSPECT_ONLY,
    catalog: DeclarativeCatalog | None = None,
) -> dict[str, Any]:
    """Build a deterministic, redacted report without invoking declarations."""

    document = result.source.document
    classification = (
        classify_app_security(document).to_json()
        if document is not None
        else {
            "executable_artifact": False,
            "requested_capabilities": [],
            "required_capabilities": [],
        }
    )
    profile: str | None = None
    plan: dict[str, Any] | None = None
    if result.plan is not None:
        plan = result.plan.to_json()
        application = _mapping(plan.get("application"))
        value = application.get("profile") if application is not None else None
        profile = value if isinstance(value, str) else None
    if document is None:
        return {
            "schema": INSPECTION_SCHEMA,
            "ok": False,
            "environment_error": result.source.environment_error,
            "config": str(config),
            "profile": profile,
            "trust": trust.value,
            "classification": classification,
            "sections": [],
            "document": None,
            "references": [],
            "provenance": [],
            "graphs": {
                "providers": {"nodes": [], "edges": []},
                "models": {"nodes": [], "edges": []},
                "bindings": {"edges": []},
            },
            "control": {},
            "construction_plan": None,
            "diagnostics": [item.to_json() for item in result.source.diagnostics],
        }
    resolved = _redact(document.value)
    root = _mapping(resolved)
    control = deepcopy(root.get("control")) if root is not None else {}
    return {
        "schema": INSPECTION_SCHEMA,
        "ok": result.ok,
        "environment_error": result.source.environment_error,
        "config": str(config),
        "profile": profile,
        "trust": trust.value,
        "classification": classification,
        "sections": _section_report(document),
        "document": resolved,
        "references": _reference_report(
            document, catalog or core_declarative_catalog()
        ),
        "provenance": _provenance_report(document),
        "graphs": _graph_report(document),
        "control": control if isinstance(control, dict) else {},
        "construction_plan": _redact(plan) if plan is not None else None,
        "diagnostics": [item.to_json() for item in result.source.diagnostics],
    }
