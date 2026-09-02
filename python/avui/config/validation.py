"""Inert declarative registry and reference validation (stages 6-7)."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Iterable, Iterator, Mapping

from avui.config_schema import app_schema, lint_catalog, profile_matrix
from avui.registry import (
    ProviderRegistration as DeclarativeProviderRegistration,
    WidgetRegistration as DeclarativeWidgetRegistration,
    builtin_command_registrations,
    builtin_transform_registrations,
    core_provider_registrations,
    core_widget_registrations,
)

if TYPE_CHECKING:
    from avui.data.provider_registry import ProviderRegistry as RuntimeProviderRegistry
    from avui.widget.registry import WidgetRegistry as RuntimeWidgetRegistry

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
_SEMANTIC_DUPLICATE = "AVC-SEMANTIC-DUPLICATE"
_SEMANTIC_EXECUTION = "AVC-SEMANTIC-EXECUTION"
_SEMANTIC_BINDING = "AVC-SEMANTIC-BINDING"
_SEMANTIC_LINT = "AVC-SEMANTIC-LINT"
_SEMANTIC_TREE = "AVC-SEMANTIC-TREE"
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
    profile_independent_widget_types: frozenset[str] = frozenset()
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


def declarative_catalog(
    registrations: Iterable[DeclarativeWidgetRegistration] | RuntimeWidgetRegistry,
    provider_registrations: (
        Iterable[DeclarativeProviderRegistration] | RuntimeProviderRegistry | None
    ) = None,
) -> DeclarativeCatalog:
    """Snapshot exact inert/live widget and provider metadata without factories."""

    from avui.data.provider_registry import ProviderRegistry as RuntimeProviderRegistry
    from avui.widget.registry import WidgetRegistry as RuntimeWidgetRegistry

    core = core_declarative_catalog()
    if isinstance(registrations, RuntimeWidgetRegistry):
        runtime_widgets = []
        for name in registrations.names:
            registration = registrations.lookup(name)
            if registration is None:  # Registry names/lookup share one map.
                raise RuntimeError(
                    f"widget registry snapshot lost registration {name!r}"
                )
            runtime_widgets.append(
                DeclarativeWidgetRegistration(
                    registration.name,
                    child_container=registration.child_container,
                    focusable=registration.focusable,
                    slots=frozenset(registration.slots),
                    config_schema=registration.config_schema_document,
                )
            )
        widgets = tuple(runtime_widgets)
    else:
        widgets = tuple(registrations)
    if provider_registrations is None:
        provider_names = core.provider_types
    elif isinstance(provider_registrations, RuntimeProviderRegistry):
        provider_names = frozenset(provider_registrations.names)
    else:
        providers = tuple(provider_registrations)
        if not all(
            isinstance(item, DeclarativeProviderRegistration) for item in providers
        ):
            raise TypeError(
                "declarative provider snapshot requires ProviderRegistration metadata"
            )
        provider_names = frozenset(item.name for item in providers)
    names = frozenset(item.name for item in widgets)
    return DeclarativeCatalog(
        widget_types=names,
        provider_types=provider_names,
        model_types=core.model_types,
        parser_types=core.parser_types,
        transform_types=core.transform_types,
        command_names=core.command_names,
        plugin_names=core.plugin_names,
        child_container_types=frozenset(
            item.name for item in widgets if item.child_container
        ),
        focusable_widget_types=frozenset(
            item.name for item in widgets if item.focusable
        ),
        widget_slots=MappingProxyType(
            {item.name: item.slots for item in widgets if item.slots}
        ),
        profile_independent_widget_types=names - core.widget_types,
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
    allow_optional_plugin_declarations: bool = False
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
        severity: Severity = Severity.ERROR,
    ) -> None:
        if len(self.diagnostics) < self.maximum:
            self.diagnostics.append(
                Diagnostic(
                    code,
                    severity,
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
    body = widget.get("body")
    if widget.get("type") == "dialog" and isinstance(body, dict):
        yield from _walk_widget(body, child_path(object_path, "body"))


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
            and type_name not in settings.catalog.profile_independent_widget_types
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
                and not settings.allow_optional_plugin_declarations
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
    if not value:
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

    declared_settings = _mapping(root.get("settings")) if root is not None else None
    agent_model = (
        _mapping(declared_settings.get("agent_model"))
        if declared_settings is not None
        else None
    )
    if agent_model is not None and "provider" in agent_model:
        _validate_reference(
            agent_model["provider"],
            "/settings/agent_model/provider",
            frozenset({"provider"}),
            symbols,
            sink,
        )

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
        if type_name == "dialog":
            actions = widget.get("actions")
            if isinstance(actions, list):
                for index, action_value in enumerate(actions):
                    action = _mapping(action_value)
                    command = action.get("command") if action is not None else None
                    if isinstance(command, str) and command:
                        _validate_reference(
                            command,
                            child_path(
                                index_path(child_path(object_path, "actions"), index),
                                "command",
                            ),
                            frozenset({"command"}),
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


@dataclass(frozen=True, slots=True)
class SemanticValidationOptions:
    catalog: DeclarativeCatalog = field(default_factory=core_declarative_catalog)
    strict: bool = False
    max_diagnostics: int = 256


def _lint_suppressions(document: Any) -> frozenset[str]:
    root = _mapping(document)
    settings = _mapping(root.get("settings")) if root is not None else None
    lint = _mapping(settings.get("lint")) if settings is not None else None
    disabled = lint.get("disable") if lint is not None else None
    return (
        frozenset(item for item in disabled if isinstance(item, str))
        if isinstance(disabled, list)
        else frozenset()
    )


@lru_cache(maxsize=1)
def _lint_definitions() -> Mapping[str, Mapping[str, Any]]:
    definitions: dict[str, Mapping[str, Any]] = {}
    entries = lint_catalog().get("lints", [])
    if isinstance(entries, list):
        for entry in entries:
            if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                definitions[entry["id"]] = entry
    return MappingProxyType(definitions)


def _emit_lint(
    sink: _DiagnosticSink,
    suppressed: frozenset[str],
    strict: bool,
    lint_id: str,
    object_path: str,
    replacements: Mapping[str, str],
) -> None:
    if lint_id in suppressed:
        return
    definition = _lint_definitions().get(lint_id)
    if definition is None:
        return
    message = definition.get("message")
    remediation = definition.get("remediation")
    declared_severity = definition.get("severity")
    if not isinstance(message, str) or not isinstance(remediation, str):
        return
    for name, value in replacements.items():
        message = message.replace(f"{{{name}}}", value)
    severity = Severity.WARNING
    if declared_severity == "info":
        severity = Severity.INFO
    elif declared_severity == "error-leaning" and strict:
        severity = Severity.ERROR
    sink.add(lint_id, message, object_path, remediation, severity)


def _string_value(value: dict[str, Any] | None, key: str, fallback: str = "") -> str:
    candidate = value.get(key) if value is not None else None
    return candidate if isinstance(candidate, str) else fallback


def _bool_value(value: dict[str, Any] | None, key: str, fallback: bool = False) -> bool:
    candidate = value.get(key) if value is not None else None
    return candidate if isinstance(candidate, bool) else fallback


def _reference_symbol(value: Any, prefix: str, symbols: frozenset[str]) -> str | None:
    marker = f"{prefix}:"
    if not isinstance(value, str) or not value.startswith(marker):
        return None
    return _resolved_symbol(value[len(marker) :], symbols)


def _command_tokens_valid(command: str) -> tuple[bool, int, str]:
    """Validate C++ shlex_split's closed no-shell command-string surface."""

    position = 0
    while position < len(command):
        char = command[position]
        if char in " \t\n\r":
            position += 1
            continue
        if char == "\\":
            if position + 1 >= len(command):
                return False, position, "trailing backslash"
            position += 2
            continue
        if char == "'":
            close = command.find("'", position + 1)
            if close < 0:
                return False, position, "unterminated single quote"
            position = close + 1
            continue
        if char == '"':
            start = position
            position += 1
            closed = False
            while position < len(command):
                nested = command[position]
                if nested == '"':
                    position += 1
                    closed = True
                    break
                if (
                    nested == "\\"
                    and position + 1 < len(command)
                    and command[position + 1] in '$`"\\\n'
                ):
                    position += 2
                else:
                    position += 1
            if not closed:
                return False, start, "unterminated double quote"
            continue
        if char in "|&;<>()$`":
            return (
                False,
                position,
                f"shell metacharacter '{char}' is a syntax error in a cmd "
                "string (AVUI-DAT-012: no shell is ever invoked)",
            )
        position += 1
    return True, 0, ""


def _overlapping_keymap_scope(left: dict[str, Any], right: dict[str, Any]) -> bool:
    left_when = _string_value(left, "when")
    right_when = _string_value(right, "when")
    if not left_when or not right_when or left_when == right_when:
        return True
    dimensions = {
        "state:available": "availability",
        "state:unavailable": "availability",
        "state:enabled": "enablement",
        "state:disabled": "enablement",
        "state:visible": "visibility",
        "state:hidden": "visibility",
        "state:collapsed": "visibility",
    }
    left_dimension = dimensions.get(left_when, "")
    right_dimension = dimensions.get(right_when, "")
    return not left_dimension or left_dimension != right_dimension


def _tree_has_focusable(value: Any, catalog: DeclarativeCatalog) -> bool:
    return any(
        isinstance(widget.get("type"), str)
        and widget["type"] in catalog.focusable_widget_types
        for widget, _ in _walk_widget(value, "")
    )


def _command_has_handler(
    name: str,
    commands: dict[str, Any] | None,
    catalog: DeclarativeCatalog,
    visiting: set[str],
) -> bool:
    if name in catalog.command_names:
        return True
    if commands is None or name not in commands or name in visiting:
        return False
    command = _mapping(commands[name])
    if command is None:
        return False
    visiting.add(name)
    names = frozenset(commands) | catalog.command_names
    target = _reference_symbol(command.get("command"), "command", names)
    result = target is not None and _command_has_handler(
        target, commands, catalog, visiting
    )
    visiting.remove(name)
    return result


def _looks_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(
        marker in lowered
        for marker in (
            "password",
            "passwd",
            "token",
            "secret",
            "credential",
            "api_key",
            "api-key",
            "authorization",
        )
    )


def _lint_inline_secrets(
    value: Any,
    object_path: str,
    document: SourceDocument,
    sink: _DiagnosticSink,
    suppressed: frozenset[str],
    strict: bool,
) -> None:
    if isinstance(value, list):
        for index, child in enumerate(value):
            _lint_inline_secrets(
                child,
                index_path(object_path, index),
                document,
                sink,
                suppressed,
                strict,
            )
        return
    if not isinstance(value, dict):
        return
    for key in sorted(value):
        if key.startswith("x-"):
            continue
        member_path = child_path(object_path, key)
        child = value[key]
        if (
            _looks_sensitive_key(key)
            and isinstance(child, str)
            and member_path not in document.secret_paths
            and child
            and not child.startswith("${secret:")
        ):
            _emit_lint(
                sink,
                suppressed,
                strict,
                "AVL-SECRET-INLINE",
                member_path,
                {"path": member_path},
            )
        _lint_inline_secrets(child, member_path, document, sink, suppressed, strict)


def validate_app_semantics(
    document: SourceDocument,
    options: SemanticValidationOptions | None = None,
) -> SourceResult:
    """Apply generated lints and cross-node invariants without execution."""

    settings = options or SemanticValidationOptions()
    sink = _DiagnosticSink(document, settings.max_diagnostics)
    suppressed = _lint_suppressions(document.value)
    for lint_id in sorted(suppressed):
        if lint_id not in _lint_definitions():
            sink.add(
                _SEMANTIC_LINT,
                f"lint suppression '{lint_id}' is not present in avui.lints/v1",
                "/settings/lint/disable",
            )
    provider_names = _declaration_names(document.value, "providers")
    model_names = _declaration_names(document.value, "models")
    provider_bindings: dict[str, list[int]] = {}
    used_providers: set[str] = set()
    root = _mapping(document.value)
    providers = _mapping(root.get("providers")) if root is not None else None

    if providers is not None:
        for provider_name in sorted(providers):
            provider = _mapping(providers[provider_name])
            if provider is None:
                continue
            object_path = child_path("/providers", provider_name)
            type_name = _string_value(provider, "type")
            if type_name in {"command", "command-stream"}:
                shell = _bool_value(provider, "shell")
                has_argv = "argv" in provider
                has_cmd = "cmd" in provider
                has_command = "command" in provider
                forms = sum((has_argv, has_cmd, has_command))
                valid_form = (
                    not has_argv and forms == 1 and (has_cmd or has_command)
                    if shell
                    else not has_command and forms == 1 and (has_argv or has_cmd)
                )
                if not valid_form or (
                    has_argv
                    and isinstance(provider.get("argv"), list)
                    and not provider["argv"]
                ):
                    sink.add(
                        _SEMANTIC_EXECUTION,
                        "shell command provider requires exactly one cmd/command "
                        "string and no argv"
                        if shell
                        else "command provider requires exactly one non-empty argv "
                        "or cmd form",
                        object_path,
                    )
                cmd = provider.get("cmd")
                if not shell and isinstance(cmd, str):
                    valid, position, message = _command_tokens_valid(cmd)
                    if not valid:
                        sink.add(
                            _SEMANTIC_EXECUTION,
                            f"cmd tokenization failed at byte {position}: {message}",
                            child_path(object_path, "cmd"),
                        )
                if shell:
                    _emit_lint(
                        sink,
                        suppressed,
                        settings.strict,
                        "AVL-COMMAND-SHELL",
                        child_path(object_path, "shell"),
                        {"name": provider_name},
                    )
            if _string_value(provider, "overlap") == "parallel" and (
                "max_parallel" not in provider
            ):
                sink.add(
                    _SEMANTIC_EXECUTION,
                    "overlap: parallel requires max_parallel",
                    object_path,
                    "add a positive max_parallel bound",
                )
            if type_name == "combined":
                sources = provider.get("sources")
                if not isinstance(sources, list) or len(sources) < 2:
                    sink.add(
                        _SEMANTIC_EXECUTION,
                        "combined provider requires at least two sources",
                        child_path(object_path, "sources"),
                    )
                else:
                    for source in sources:
                        symbol = _reference_symbol(source, "provider", provider_names)
                        if symbol is not None:
                            used_providers.add(symbol)

    bindings = root.get("bindings") if root is not None else None
    models = _mapping(root.get("models")) if root is not None else None
    binding_ids: set[str] = set()
    if isinstance(bindings, list):
        for index, binding_value in enumerate(bindings):
            binding = _mapping(binding_value)
            if binding is None:
                continue
            object_path = index_path("/bindings", index)
            binding_id = binding.get("id")
            if isinstance(binding_id, str):
                if binding_id in binding_ids:
                    sink.add(
                        _SEMANTIC_DUPLICATE,
                        f"duplicate binding id '{binding_id}'",
                        child_path(object_path, "id"),
                    )
                binding_ids.add(binding_id)
            symbol = _reference_symbol(
                binding.get("source"), "provider", provider_names
            )
            if symbol is not None:
                used_providers.add(symbol)
                provider_bindings.setdefault(symbol, []).append(index)
            on_null = _string_value(binding, "on_null", "skip")
            on_error = _string_value(binding, "on_error", "keep-last-good")
            if (
                on_null == "fallback" or on_error == "assign-fallback"
            ) and "fallback" not in binding:
                sink.add(
                    _SEMANTIC_BINDING,
                    "fallback policy requires a fallback value",
                    object_path,
                    "add fallback or choose a different policy",
                )
            update = _mapping(binding.get("update"))
            if update is not None:
                mode = _string_value(update, "mode")
                if mode == "sample-every-N" and "n" not in update:
                    sink.add(
                        _SEMANTIC_BINDING,
                        "sample-every-N update mode requires n",
                        child_path(object_path, "update"),
                    )
                if mode == "window" and "window" not in update:
                    sink.add(
                        _SEMANTIC_BINDING,
                        "window update mode requires window",
                        child_path(object_path, "update"),
                    )
            if _string_value(binding, "merge", "replace") == "upsert":
                target = _reference_symbol(binding.get("target"), "model", model_names)
                model = (
                    _mapping(models.get(target))
                    if models is not None and target is not None
                    else None
                )
                key = model.get("key") if model is not None else None
                if not isinstance(key, str) or not key:
                    sink.add(
                        _SEMANTIC_BINDING,
                        "upsert binding target requires a model with a declared key",
                        child_path(object_path, "merge"),
                    )

    if providers is not None:
        for provider_name in sorted(providers):
            provider = _mapping(providers[provider_name])
            object_path = child_path("/providers", provider_name)
            if provider_name not in used_providers:
                _emit_lint(
                    sink,
                    suppressed,
                    settings.strict,
                    "AVL-PROVIDER-UNUSED",
                    object_path,
                    {"name": provider_name},
                )
                continue
            binding_has_stale = any(
                isinstance(bindings, list)
                and isinstance(bindings[index], dict)
                and "stale_after" in bindings[index]
                for index in provider_bindings.get(provider_name, [])
            )
            if (
                provider is not None
                and "stale_after" not in provider
                and not binding_has_stale
            ):
                _emit_lint(
                    sink,
                    suppressed,
                    settings.strict,
                    "AVL-PROVIDER-NO-STALE-POLICY",
                    object_path,
                    {"name": provider_name},
                )

    keymaps = root.get("keymaps") if root is not None else None
    if isinstance(keymaps, list):
        for right_index, right_value in enumerate(keymaps):
            right = _mapping(right_value)
            if right is None:
                continue
            chord = right.get("key")
            if not isinstance(chord, str):
                continue
            for left_value in keymaps[:right_index]:
                left = _mapping(left_value)
                if (
                    left is None
                    or _string_value(left, "key") != chord
                    or not _overlapping_keymap_scope(left, right)
                ):
                    continue
                _emit_lint(
                    sink,
                    suppressed,
                    settings.strict,
                    "AVL-HOTKEY-DUPLICATE",
                    child_path(index_path("/keymaps", right_index), "key"),
                    {
                        "chord": chord,
                        "a": _string_value(left, "command"),
                        "b": _string_value(right, "command"),
                    },
                )
                break

    commands = _mapping(root.get("commands")) if root is not None else None
    if commands is not None:
        for command_name in sorted(commands):
            if not _command_has_handler(
                command_name, commands, settings.catalog, set()
            ):
                _emit_lint(
                    sink,
                    suppressed,
                    settings.strict,
                    "AVL-COMMAND-NO-HANDLER",
                    child_path("/commands", command_name),
                    {"name": command_name},
                )

    views = _mapping(root.get("views")) if root is not None else None
    if views is not None:
        for view_name in sorted(views):
            view = _mapping(views[view_name])
            if view is None:
                continue
            object_path = child_path("/views", view_name)
            if "children" in view and "slots" in view:
                sink.add(
                    _SEMANTIC_TREE,
                    "view must compose its root by children or slots, not both",
                    object_path,
                )
            focusable = "focus" in view
            children = view.get("children")
            if isinstance(children, list):
                focusable = focusable or any(
                    _tree_has_focusable(child, settings.catalog) for child in children
                )
            slots = view.get("slots")
            if isinstance(slots, dict):
                focusable = focusable or any(
                    _tree_has_focusable(slots[name], settings.catalog)
                    for name in sorted(slots)
                )
            if not focusable:
                _emit_lint(
                    sink,
                    suppressed,
                    settings.strict,
                    "AVL-FOCUS-NONE",
                    object_path,
                    {"view": view_name},
                )

    if models is not None:
        for widget, object_path in _widgets(document.value):
            if _string_value(widget, "type") != "table" or "model" not in widget:
                continue
            symbol = _reference_symbol(widget["model"], "model", model_names)
            model = _mapping(models.get(symbol)) if symbol is not None else None
            if model is not None and "key" not in model:
                _emit_lint(
                    sink,
                    suppressed,
                    settings.strict,
                    "AVL-TABLE-NO-KEY",
                    child_path(object_path, "model"),
                    {"id": _string_value(widget, "id")},
                )

    for widget, object_path in _widgets(document.value):
        if _string_value(widget, "type") != "scroll-view":
            continue
        children = widget.get("children")
        if isinstance(children, list) and len(children) > 1:
            sink.add(
                _SEMANTIC_TREE,
                "scroll-view accepts at most one child",
                child_path(object_path, "children"),
            )

    _lint_inline_secrets(
        document.value, "", document, sink, suppressed, settings.strict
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


def load_semantically_validated_app(
    root_path: str | Path,
    composition_options: CompositionOptions | None = None,
    structural_options: StructuralValidationOptions = StructuralValidationOptions(),
    registry_options: RegistryValidationOptions | None = None,
    semantic_options: SemanticValidationOptions | None = None,
) -> SourceResult:
    """Run inert stages 1-8 and accumulate diagnostics in stage order."""

    result = load_resolved_app(
        root_path, composition_options, structural_options, registry_options
    )
    if result.document is None:
        return result
    semantic = validate_app_semantics(result.document, semantic_options)
    result.document = semantic.document
    result.diagnostics.extend(semantic.diagnostics)
    return result
