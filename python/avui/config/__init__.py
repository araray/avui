"""Declarative AVUI configuration loading and validation.

The package import stays narrow (AVUI-PY-002): schema, normalization,
validation, composition, migration, and registry-metadata machinery is
imported eagerly, while the runtime-wiring graphs that bind the concrete
widget catalog, terminal backends, control adapters, and persistence
runtime are exposed through module-level :func:`__getattr__` and load
only on first use. Built-in registration still happens exclusively
through the explicit bootstrap of ``avui._bootstrap`` — nothing here
mutates a global registry at import time.

The lazy names are the same compatibility surface as before:
``from avui.config import RuntimeWidgetForest`` and
``avui.config.runtime_host`` keep working unchanged.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

from .composition import CompositionOptions, interpolate_app, load_composed_app
from .construction import (
    ConstructionPlan,
    ConstructionPlanOptions,
    ConstructionResult,
    build_app_construction_plan,
    load_fully_validated_app,
)
from .inspection import INSPECTION_SCHEMA, build_app_inspection
from .model_runtime import (
    ModelConstructionError,
    RuntimeModelGraph,
    instantiate_model_graph,
)
from .migration import (
    ConfigMigrationError,
    LegacyDialect,
    MIGRATION_REPORT_SCHEMA,
    MigrationAction,
    MigrationConfidence,
    MigrationReport,
    MigrationResult,
    TARGET_SCHEMA,
    detect_legacy_dialect,
    migrate_legacy_document,
)
from .provider_runtime import (
    ProviderConstructionError,
    RuntimeProviderGraph,
    RuntimeProviderServices,
    application_channel_services,
    core_provider_registry,
    instantiate_provider_graph,
)
from .normalize import normalize_app_document
from .source import (
    APP_SCHEMA,
    Diagnostic,
    Severity,
    SourceDocument,
    SourceLimits,
    SourceLocation,
    SourceResult,
    load_data_source,
    load_app_source,
    parse_data_source,
    parse_app_source,
)
from .security import (
    SecurityClassification,
    SecurityValidationOptions,
    TrustStance,
    classify_app_security,
    load_security_validated_app,
    validate_app_security,
)
from .structure import (
    StructuralValidationOptions,
    load_structurally_validated_app,
    validate_app_structure,
    validate_schema_fragment,
)
from .transform_runtime import (
    RuntimeTransformGraph,
    TransformConstructionError,
    instantiate_transform_graph,
)
from .validation import (
    DeclarativeCatalog,
    RegistryValidationOptions,
    SemanticValidationOptions,
    core_declarative_catalog,
    declarative_catalog,
    load_resolved_app,
    load_semantically_validated_app,
    validate_app_references,
    validate_app_registry,
    validate_app_semantics,
)

if TYPE_CHECKING:
    from .binding_runtime import (
        BindingConstructionError,
        RuntimeBindingGraph,
        instantiate_binding_graph,
    )
    from .command_runtime import (
        CommandConstructionError,
        RuntimeCommandGraph,
        RuntimeCommandServices,
        instantiate_command_graph,
    )
    from .layout_explanation import (
        LayoutContentError,
        LayoutExplanationError,
        LayoutSelectorError,
        build_layout_explanation,
        layout_explanation_text,
    )
    from .persistence_runtime import (
        AgentSessionRestore,
        ResolvedPersistenceField,
        RuntimePersistenceDeclarations,
        RuntimePersistenceError,
        RuntimeRestoreState,
        prepare_agent_session_restore,
        prepare_runtime_restore,
        resolve_persistence_declarations,
    )
    from .plain_render import (
        PlainRenderError,
        compile_initial_theme,
        render_plain_frame,
        selected_theme_path,
    )
    from .runtime_host import (
        DeclarativeRuntimeHost,
        RuntimeHostConfig,
        RuntimeHostError,
        make_terminal_backend,
    )
    from .theme_runtime import (
        THEME_RELOAD_EXECUTOR_CODE,
        THEME_RELOAD_QUEUE_CODE,
        THEME_STRUCTURE_CODE,
        ThemeFileWatcher,
        ThemeFileWatcherConfig,
        ThemeFileWatcherCounters,
        ThemeLoadOptions,
        ThemeLoadResult,
        compile_theme_document,
        format_theme_diagnostic,
        load_theme_file,
    )
    from .widget_runtime import (
        RuntimeConstructionError,
        RuntimeView,
        RuntimeWidgetForest,
        core_widget_registry,
        instantiate_widget_forest,
    )

# Runtime-wiring exports (AVUI-PY-002): resolved on first attribute access
# through module-level __getattr__, never at package import time.
_LAZY_EXPORTS: dict[str, str] = {
    "BindingConstructionError": "binding_runtime",
    "RuntimeBindingGraph": "binding_runtime",
    "instantiate_binding_graph": "binding_runtime",
    "CommandConstructionError": "command_runtime",
    "RuntimeCommandGraph": "command_runtime",
    "RuntimeCommandServices": "command_runtime",
    "instantiate_command_graph": "command_runtime",
    "LayoutContentError": "layout_explanation",
    "LayoutExplanationError": "layout_explanation",
    "LayoutSelectorError": "layout_explanation",
    "build_layout_explanation": "layout_explanation",
    "layout_explanation_text": "layout_explanation",
    "AgentSessionRestore": "persistence_runtime",
    "ResolvedPersistenceField": "persistence_runtime",
    "RuntimePersistenceDeclarations": "persistence_runtime",
    "RuntimePersistenceError": "persistence_runtime",
    "RuntimeRestoreState": "persistence_runtime",
    "prepare_agent_session_restore": "persistence_runtime",
    "prepare_runtime_restore": "persistence_runtime",
    "resolve_persistence_declarations": "persistence_runtime",
    "PlainRenderError": "plain_render",
    "compile_initial_theme": "plain_render",
    "render_plain_frame": "plain_render",
    "selected_theme_path": "plain_render",
    "DeclarativeRuntimeHost": "runtime_host",
    "RuntimeHostConfig": "runtime_host",
    "RuntimeHostError": "runtime_host",
    "make_terminal_backend": "runtime_host",
    "THEME_RELOAD_EXECUTOR_CODE": "theme_runtime",
    "THEME_RELOAD_QUEUE_CODE": "theme_runtime",
    "THEME_STRUCTURE_CODE": "theme_runtime",
    "ThemeFileWatcher": "theme_runtime",
    "ThemeFileWatcherConfig": "theme_runtime",
    "ThemeFileWatcherCounters": "theme_runtime",
    "ThemeLoadOptions": "theme_runtime",
    "ThemeLoadResult": "theme_runtime",
    "compile_theme_document": "theme_runtime",
    "format_theme_diagnostic": "theme_runtime",
    "load_theme_file": "theme_runtime",
    "RuntimeConstructionError": "widget_runtime",
    "RuntimeView": "widget_runtime",
    "RuntimeWidgetForest": "widget_runtime",
    "core_widget_registry": "widget_runtime",
    "instantiate_widget_forest": "widget_runtime",
}

_LAZY_MODULES = frozenset(_LAZY_EXPORTS.values())


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is not None:
        module = importlib.import_module(f".{target}", __name__)
        return getattr(module, name)
    if name in _LAZY_MODULES:
        return importlib.import_module(f".{name}", __name__)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted({*globals(), *_LAZY_EXPORTS, *_LAZY_MODULES})


__all__ = [
    "APP_SCHEMA",
    "AgentSessionRestore",
    "BindingConstructionError",
    "CommandConstructionError",
    "CompositionOptions",
    "ConfigMigrationError",
    "ConstructionPlan",
    "ConstructionPlanOptions",
    "ConstructionResult",
    "DeclarativeCatalog",
    "DeclarativeRuntimeHost",
    "Diagnostic",
    "INSPECTION_SCHEMA",
    "LayoutContentError",
    "LayoutExplanationError",
    "LayoutSelectorError",
    "LegacyDialect",
    "MIGRATION_REPORT_SCHEMA",
    "ModelConstructionError",
    "MigrationAction",
    "MigrationConfidence",
    "MigrationReport",
    "MigrationResult",
    "PlainRenderError",
    "ProviderConstructionError",
    "ResolvedPersistenceField",
    "RuntimePersistenceDeclarations",
    "RuntimePersistenceError",
    "RuntimeRestoreState",
    "RuntimeProviderGraph",
    "RuntimeProviderServices",
    "RuntimeTransformGraph",
    "RuntimeModelGraph",
    "RuntimeConstructionError",
    "RuntimeHostConfig",
    "RuntimeHostError",
    "RuntimeBindingGraph",
    "RuntimeCommandGraph",
    "RuntimeCommandServices",
    "RuntimeView",
    "RuntimeWidgetForest",
    "Severity",
    "SourceDocument",
    "SourceLimits",
    "SourceLocation",
    "SourceResult",
    "RegistryValidationOptions",
    "SecurityClassification",
    "SecurityValidationOptions",
    "SemanticValidationOptions",
    "StructuralValidationOptions",
    "TrustStance",
    "TransformConstructionError",
    "THEME_RELOAD_EXECUTOR_CODE",
    "THEME_RELOAD_QUEUE_CODE",
    "THEME_STRUCTURE_CODE",
    "TARGET_SCHEMA",
    "ThemeFileWatcher",
    "ThemeFileWatcherConfig",
    "ThemeFileWatcherCounters",
    "ThemeLoadOptions",
    "ThemeLoadResult",
    "build_app_construction_plan",
    "prepare_runtime_restore",
    "prepare_agent_session_restore",
    "build_app_inspection",
    "build_layout_explanation",
    "application_channel_services",
    "classify_app_security",
    "compile_initial_theme",
    "compile_theme_document",
    "detect_legacy_dialect",
    "format_theme_diagnostic",
    "load_app_source",
    "load_data_source",
    "load_composed_app",
    "load_fully_validated_app",
    "load_theme_file",
    "layout_explanation_text",
    "instantiate_model_graph",
    "instantiate_binding_graph",
    "instantiate_command_graph",
    "instantiate_provider_graph",
    "instantiate_transform_graph",
    "load_resolved_app",
    "load_semantically_validated_app",
    "load_security_validated_app",
    "load_structurally_validated_app",
    "normalize_app_document",
    "make_terminal_backend",
    "migrate_legacy_document",
    "parse_app_source",
    "parse_data_source",
    "render_plain_frame",
    "resolve_persistence_declarations",
    "selected_theme_path",
    "interpolate_app",
    "validate_app_structure",
    "validate_app_references",
    "validate_app_registry",
    "validate_app_semantics",
    "validate_app_security",
    "validate_schema_fragment",
    "core_declarative_catalog",
    "core_provider_registry",
    "core_widget_registry",
    "declarative_catalog",
    "instantiate_widget_forest",
]
