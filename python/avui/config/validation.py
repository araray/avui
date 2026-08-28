"""Inert declarative registry and reference validation (stages 6-7)."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Any, Iterable, Iterator, Mapping

from avui.config_schema import app_schema, profile_matrix
from avui.registry import (
    builtin_command_registrations,
    builtin_transform_registrations,
    core_provider_registrations,
    core_widget_registrations,
)

from .composition import CompositionOptions
from .source import (
    Diagnostic,
    Severity,
    SourceDocument,
    SourceResult,
    child_path,
    index_path,
)
from .structure import (
    StructuralValidationOptions,
    load_structurally_validated_app,
)
from .transform_syntax import validate_transform_syntax

_REGISTRY_TYPE = "AVC-REGISTRY-TYPE"
_REGISTRY_PROFILE = "AVC-REGISTRY-PROFILE"
_REGISTRY_PROFILE_DENIED = "AVC-REGISTRY-PROFILE-DENIED"
_REGISTRY_PLUGIN = "AVC-REGISTRY-PLUGIN"
_REGISTRY_TRANSFORM = "AVC-REGISTRY-TRANSFORM"
_REFERENCE_DANGLING = "AVC-REFERENCE-DANGLING"
_REFERENCE_DUPLICATE = "AVC-REFERENCE-DUPLICATE"
_REFERENCE_CHILDREN = "AVC-REFERENCE-CHILDREN"
_REFERENCE_SLOT = "AVC-REFERENCE-SLOT"
_DIAGNOSTIC_LIMIT = "AVC-DIAGNOSTIC-LIMIT"


@dataclass(frozen=True, slots=True)
class DeclarativeCatalog:
    """Immutable metadata snapshot; no factory or plugin code is invoked."""

    widget_types: frozenset[str] = frozenset()
    provider_types: frozenset[str] = frozenset()
    model_types: frozenset[str] = frozenset()
    parser_types: frozenset[str] = frozenset()
    transform_types: frozenset[str] = frozenset()
    command_names: frozenset[str] = frozenset()
    plugin_names: frozenset[str] = frozenset()
    child_container_types: frozenset[str] = frozenset()
    focusable_widget_types: frozenset[str] = frozenset()
    widget_slots: Mapping[str, frozenset[str]] = field(
        default_factory=lambda: MappingProxyType({})
    )
    widget_config_schemas: Mapping[str, Mapping[str, Any]] = field(
        default_factory=lambda: MappingProxyType({})
    )


def _schema_enum(definition: str, *field_path: str) -> frozenset[str]:
    definitions = app_schema().get("$defs", {})
    if not isinstance(definitions, dict):
        return frozenset()
    current: Any = definitions.get(definition, {})
    for field_name in field_path:
        if not isinstance(current, dict):
            return frozenset()
        properties = current.get("properties", {})
        if not isinstance(properties, dict):
            return frozenset()
        current = properties.get(field_name, {})
    if not isinstance(current, dict):
        return frozenset()
    values = current.get("enum", [])
    return frozenset(item for item in values if isinstance(item, str))


@lru_cache(maxsize=1)
def core_declarative_catalog() -> DeclarativeCatalog:
    """Snapshot the Python typed registries and exact generated artifacts."""

    widgets = core_widget_registrations()
    providers = core_provider_registrations()
    return DeclarativeCatalog(
        widget_types=frozenset(item.name for item in widgets),
        provider_types=frozenset(item.name for item in providers),
        model_types=_schema_enum("model", "type"),
        parser_types=_schema_enum("provider", "parser", "kind"),
        transform_types=frozenset(
            item.name for item in builtin_transform_registrations()
        ),
        command_names=frozenset(item.name for item in builtin_command_registrations()),
        child_container_types=frozenset(
            item.name for item in widgets if item.child_container
        ),
        focusable_widget_types=frozenset(
            item.name for item in widgets if item.focusable
        ),
        widget_slots=MappingProxyType(
            {item.name: item.slots for item in widgets if item.slots}
        ),
        widget_config_schemas=MappingProxyType(
            {
                item.name: item.config_schema
                for item in widgets
                if item.config_schema is not None
            }
        ),
    )


@dataclass(frozen=True, slots=True)
class RegistryValidationOptions:
    catalog: DeclarativeCatalog = field(default_factory=core_declarative_catalog)
    profile_override: str | None = None
    max_diagnostics: int = 256


class _DiagnosticSink:
    def __init__(self, document: SourceDocument, maximum: int) -> None:
        self.document = document
        self.maximum = maximum
        self.diagnostics: list[Diagnostic] = []
        self.limit_reported = False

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
        if not self.limit_reported:
            self.diagnostics.append(
                Diagnostic(
                    _DIAGNOSTIC_LIMIT,
                    Severity.ERROR,
                    "registry/reference diagnostics exceed the configured "
                    f"ceiling of {self.maximum}",
                    self.document.location_for(""),
                    "",
                    import_chain=self.document.import_chain_for(""),
                )
            )
            self.limit_reported = True


def _mapping(value: Any) -> dict[str, Any] | None:
    return value if isinstance(value, dict) else None


def _choices(values: Iterable[str]) -> str:
    return ", ".join(sorted(values))


def _walk_widget(value: Any, object_path: str) -> Iterator[tuple[dict[str, Any], str]]:
    widget = _mapping(value)
    if widget is None:
        return
    yield widget, object_path
    children = widget.get("children")
    if isinstance(children, list):
        children_path = child_path(object_path, "children")
        for index, child in enumerate(children):
            yield from _walk_widget(child, index_path(children_path, index))
    slots = widget.get("slots")
    if isinstance(slots, dict):
        slots_path = child_path(object_path, "slots")
        for name in sorted(slots):
            yield from _walk_widget(slots[name], child_path(slots_path, name))


def _widgets(document: Any) -> Iterator[tuple[dict[str, Any], str]]:
    root = _mapping(document)
    views = _mapping(root.get("views")) if root is not None else None
    if views is None:
        return
    for view_name in sorted(views):
        view = _mapping(views[view_name])
        if view is None:
            continue
        view_path = child_path("/views", view_name)
        children = view.get("children")
        if isinstance(children, list):
            for index, child in enumerate(children):
                yield from _walk_widget(
                    child, index_path(child_path(view_path, "children"), index)
                )
        slots = view.get("slots")
        if isinstance(slots, dict):
            for name in sorted(slots):
                yield from _walk_widget(
                    slots[name], child_path(child_path(view_path, "slots"), name)
                )


def _declaration_names(document: Any, section: str) -> frozenset[str]:
    root = _mapping(document)
    declarations = _mapping(root.get(section)) if root is not None else None
    return frozenset(declarations) if declarations is not None else frozenset()


def _active_profile(
    document: SourceDocument, options: RegistryValidationOptions
) -> tuple[str, dict[str, Any] | None]:
    name = options.profile_override or ""
    root = _mapping(document.value)
    application = _mapping(root.get("application")) if root is not None else None
    if options.profile_override is None and application is not None:
        declared = application.get("profile")
        if isinstance(declared, str):
            name = declared
    profiles = profile_matrix().get("profiles", {})
    profile = profiles.get(name) if isinstance(profiles, dict) else None
    return name, profile if isinstance(profile, dict) else None


def _profile_allow(profile: dict[str, Any] | None, section: str) -> frozenset[str]:
    declaration = _mapping(profile.get(section)) if profile is not None else None
    values = declaration.get("allow") if declaration is not None else None
    return (
        frozenset(item for item in values if isinstance(item, str))
        if isinstance(values, list)
        else frozenset()
    )


def _validate_registered_name(
    sink: _DiagnosticSink,
    catalog: frozenset[str],
    declaration: dict[str, Any],
    object_path: str,
    kind: str,
    field_name: str = "type",
) -> None:
    name = declaration.get(field_name)
    if not isinstance(name, str) or name in catalog:
        return
    sink.add(
        _REGISTRY_TYPE,
        f"unregistered {kind} type '{name}'",
        child_path(object_path, field_name),
        f"registered types: {_choices(catalog)}" if catalog else None,
    )


def _validate_transform(
    sink: _DiagnosticSink,
    catalog: DeclarativeCatalog,
    declarations: frozenset[str],
    value: Any,
    object_path: str,
) -> None:
    if not isinstance(value, str):
        return
    if value in catalog.transform_types or value in declarations:
        return
    syntax = validate_transform_syntax(value)
    if not syntax.ok:
        sink.add(
            _REGISTRY_TRANSFORM,
            f"transform '{value}' is neither registered nor a valid restricted "
            f"expression: {syntax.message}",
            object_path,
        )


def validate_app_registry(
    document: SourceDocument,
    options: RegistryValidationOptions | None = None,
) -> SourceResult:
    """Resolve stable type/profile/plugin names without constructing them."""

    settings = options or RegistryValidationOptions()
    sink = _DiagnosticSink(document, settings.max_diagnostics)
    profile_name, profile = _active_profile(document, settings)
    if profile is None:
        sink.add(
            _REGISTRY_PROFILE,
            f"unknown declarative profile '{profile_name}'",
            "/application/profile",
        )
    allowed_widgets = _profile_allow(profile, "widgets")
    allowed_providers = _profile_allow(profile, "providers")
    root = _mapping(document.value)

    providers = _mapping(root.get("providers")) if root is not None else None
    if providers is not None:
        for provider_name in sorted(providers):
            declaration = _mapping(providers[provider_name])
            if declaration is None:
                continue
            object_path = child_path("/providers", provider_name)
            _validate_registered_name(
                sink,
                settings.catalog.provider_types,
                declaration,
                object_path,
                "provider",
            )
            type_name = declaration.get("type")
            if isinstance(type_name, str):
                if type_name == "callable":
                    sink.add(
                        _REGISTRY_TYPE,
                        "provider type 'callable' is code-only and cannot be serialized",
                        child_path(object_path, "type"),
                    )
                elif (
                    profile is not None
                    and type_name in settings.catalog.provider_types
                    and type_name not in allowed_providers
                ):
                    sink.add(
                        _REGISTRY_PROFILE_DENIED,
                        f"provider type '{type_name}' is unavailable in profile "
                        f"'{profile_name}'",
                        child_path(object_path, "type"),
                    )
            parser = _mapping(declaration.get("parser"))
            if parser is not None:
                _validate_registered_name(
                    sink,
                    settings.catalog.parser_types,
                    parser,
                    child_path(object_path, "parser"),
                    "parser",
                    "kind",
                )

    models = _mapping(root.get("models")) if root is not None else None
    if models is not None:
        for model_name in sorted(models):
            declaration = _mapping(models[model_name])
            if declaration is not None:
                _validate_registered_name(
                    sink,
                    settings.catalog.model_types,
                    declaration,
                    child_path("/models", model_name),
                    "model",
                )

    for widget, object_path in _widgets(document.value):
        _validate_registered_name(
            sink, settings.catalog.widget_types, widget, object_path, "widget"
        )
        type_name = widget.get("type")
        if (
            profile is not None
            and isinstance(type_name, str)
            and type_name in settings.catalog.widget_types
            and type_name not in allowed_widgets
        ):
            sink.add(
                _REGISTRY_PROFILE_DENIED,
                f"widget type '{type_name}' is unavailable in profile '{profile_name}'",
                child_path(object_path, "type"),
            )

    declared_transforms = _declaration_names(document.value, "transforms")
    transforms = _mapping(root.get("transforms")) if root is not None else None
    if transforms is not None:
        for name in sorted(transforms):
            _validate_transform(
                sink,
                settings.catalog,
                declared_transforms,
                transforms[name],
                child_path("/transforms", name),
            )
    bindings = root.get("bindings") if root is not None else None
    if isinstance(bindings, list):
        for binding_index, binding_value in enumerate(bindings):
            binding = _mapping(binding_value)
            chain = binding.get("transform") if binding is not None else None
            if not isinstance(chain, list):
                continue
            chain_path = child_path(index_path("/bindings", binding_index), "transform")
            for index, transform in enumerate(chain):
                _validate_transform(
                    sink,
                    settings.catalog,
                    declared_transforms,
                    transform,
                    index_path(chain_path, index),
                )

    plugins = root.get("plugins") if root is not None else None
    if isinstance(plugins, list):
        for index, plugin_value in enumerate(plugins):
            plugin = _mapping(plugin_value)
            plugin_name = plugin.get("name") if plugin is not None else None
            if (
                isinstance(plugin_name, str)
                and plugin_name not in settings.catalog.plugin_names
            ):
                sink.add(
                    _REGISTRY_PLUGIN,
                    f"unregistered plugin metadata '{plugin_name}'",
                    child_path(index_path("/plugins", index), "name"),
                )
    return SourceResult(document, sink.diagnostics)


def _widget_names(document: SourceDocument, sink: _DiagnosticSink) -> frozenset[str]:
    names: set[str] = set()
    for widget, object_path in _widgets(document.value):
        name = widget.get("id")
        if not isinstance(name, str):
            continue
        if name in names:
            sink.add(
                _REFERENCE_DUPLICATE,
                f"duplicate widget id '{name}'",
                child_path(object_path, "id"),
            )
        names.add(name)
    return frozenset(names)


def _theme_names(document: SourceDocument, sink: _DiagnosticSink) -> frozenset[str]:
    names: set[str] = set()
    root = _mapping(document.value)
    themes = root.get("themes") if root is not None else None
    if not isinstance(themes, list):
        return frozenset()
    for index, theme_value in enumerate(themes):
        theme = _mapping(theme_value)
        name = theme.get("name") if theme is not None else None
        if not isinstance(name, str):
            continue
        if name in names:
            sink.add(
                _REFERENCE_DUPLICATE,
                f"duplicate theme name '{name}'",
                child_path(index_path("/themes", index), "name"),
            )
        names.add(name)
    return frozenset(names)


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


def _validate_reference(
    value: Any,
    object_path: str,
    allowed_prefixes: frozenset[str],
    symbols: Mapping[str, frozenset[str]],
    sink: _DiagnosticSink,
) -> None:
    if not isinstance(value, str):
        return
    for prefix in sorted(allowed_prefixes):
        marker = f"{prefix}:"
        if not value.startswith(marker):
            continue
        names = symbols.get(prefix)
        if names is None:
            return
        if _resolved_symbol(value[len(marker) :], names) is None:
            sink.add(
                _REFERENCE_DANGLING,
                f"dangling {prefix} reference '{value}'",
                object_path,
                f"available {prefix} names: {_choices(names)}" if names else None,
            )
        return
    sink.add(
        _REFERENCE_DANGLING,
        f"reference '{value}' has an invalid namespace for this field",
        object_path,
        f"allowed namespaces: {_choices(allowed_prefixes)}",
    )


def validate_app_references(
    document: SourceDocument,
    options: RegistryValidationOptions | None = None,
) -> SourceResult:
    """Resolve closed reference namespaces and widget-tree composition."""

    settings = options or RegistryValidationOptions()
    sink = _DiagnosticSink(document, settings.max_diagnostics)
    symbols: dict[str, frozenset[str]] = {
        "provider": _declaration_names(document.value, "providers"),
        "model": _declaration_names(document.value, "models"),
        "transform": _declaration_names(document.value, "transforms")
        | settings.catalog.transform_types,
        "command": _declaration_names(document.value, "commands")
        | settings.catalog.command_names,
        "widget": _widget_names(document, sink),
        "theme": _theme_names(document, sink),
    }
    root = _mapping(document.value)

    providers = _mapping(root.get("providers")) if root is not None else None
    if providers is not None:
        for name in sorted(providers):
            provider = _mapping(providers[name])
            sources = provider.get("sources") if provider is not None else None
            if not isinstance(sources, list):
                continue
            path = child_path(child_path("/providers", name), "sources")
            for index, source in enumerate(sources):
                _validate_reference(
                    source,
                    index_path(path, index),
                    frozenset({"provider"}),
                    symbols,
                    sink,
                )

    models = _mapping(root.get("models")) if root is not None else None
    if models is not None:
        for name in sorted(models):
            model = _mapping(models[name])
            if model is not None and "host" in model:
                _validate_reference(
                    model["host"],
                    child_path(child_path("/models", name), "host"),
                    frozenset({"model"}),
                    symbols,
                    sink,
                )

    bindings = root.get("bindings") if root is not None else None
    if isinstance(bindings, list):
        for index, binding_value in enumerate(bindings):
            binding = _mapping(binding_value)
            if binding is None:
                continue
            object_path = index_path("/bindings", index)
            for field_name in ("source", "target"):
                if field_name in binding:
                    _validate_reference(
                        binding[field_name],
                        child_path(object_path, field_name),
                        frozenset({"model", "provider", "widget"}),
                        symbols,
                        sink,
                    )

    commands = _mapping(root.get("commands")) if root is not None else None
    if commands is not None:
        for name in sorted(commands):
            command = _mapping(commands[name])
            if command is not None and "command" in command:
                _validate_reference(
                    command["command"],
                    child_path(child_path("/commands", name), "command"),
                    frozenset({"command"}),
                    symbols,
                    sink,
                )

    keymaps = root.get("keymaps") if root is not None else None
    if isinstance(keymaps, list):
        for index, keymap_value in enumerate(keymaps):
            keymap = _mapping(keymap_value)
            if keymap is not None and "command" in keymap:
                _validate_reference(
                    keymap["command"],
                    child_path(index_path("/keymaps", index), "command"),
                    frozenset({"command"}),
                    symbols,
                    sink,
                )

    views = _mapping(root.get("views")) if root is not None else None
    if views is not None:
        for name in sorted(views):
            view = _mapping(views[name])
            focus = view.get("focus") if view is not None else None
            if isinstance(focus, str) and focus not in symbols["widget"]:
                sink.add(
                    _REFERENCE_DANGLING,
                    f"view focus target '{focus}' does not name a widget",
                    child_path(child_path("/views", name), "focus"),
                )

    for widget, object_path in _widgets(document.value):
        type_name = widget.get("type")
        if not isinstance(type_name, str):
            continue
        for field_name, prefix in (
            ("model", "model"),
            ("command", "command"),
            ("theme", "theme"),
        ):
            if field_name in widget:
                _validate_reference(
                    widget[field_name],
                    child_path(object_path, field_name),
                    frozenset({prefix}),
                    symbols,
                    sink,
                )
        if (
            "children" in widget
            and type_name not in settings.catalog.child_container_types
        ):
            sink.add(
                _REFERENCE_CHILDREN,
                f"widget type '{type_name}' does not declare ordered children",
                child_path(object_path, "children"),
            )
        slots = _mapping(widget.get("slots"))
        if slots is None:
            continue
        declared_slots = settings.catalog.widget_slots.get(type_name)
        for slot_name in sorted(slots):
            if declared_slots is None or slot_name not in declared_slots:
                sink.add(
                    _REFERENCE_SLOT,
                    f"widget type '{type_name}' has no declared slot '{slot_name}'",
                    child_path(child_path(object_path, "slots"), slot_name),
                )
    return SourceResult(document, sink.diagnostics)


def load_resolved_app(
    root_path: str | Path,
    composition_options: CompositionOptions | None = None,
    structural_options: StructuralValidationOptions = StructuralValidationOptions(),
    registry_options: RegistryValidationOptions | None = None,
) -> SourceResult:
    """Run inert stages 1-7 and accumulate diagnostics in stage order."""

    result = load_structurally_validated_app(
        root_path, composition_options, structural_options
    )
    if result.document is None:
        return result
    registry = validate_app_registry(result.document, registry_options)
    result.document = registry.document
    result.diagnostics.extend(registry.diagnostics)
    assert result.document is not None
    references = validate_app_references(result.document, registry_options)
    result.document = references.document
    result.diagnostics.extend(references.diagnostics)
    return result
