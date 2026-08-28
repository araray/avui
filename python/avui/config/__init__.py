"""Declarative AVUI configuration loading and validation."""

from .composition import CompositionOptions, interpolate_app, load_composed_app
from .source import (
    APP_SCHEMA,
    Diagnostic,
    Severity,
    SourceDocument,
    SourceLimits,
    SourceLocation,
    SourceResult,
    load_app_source,
    parse_app_source,
)
from .structure import (
    StructuralValidationOptions,
    load_structurally_validated_app,
    validate_app_structure,
    validate_schema_fragment,
)

__all__ = [
    "APP_SCHEMA",
    "CompositionOptions",
    "Diagnostic",
    "Severity",
    "SourceDocument",
    "SourceLimits",
    "SourceLocation",
    "SourceResult",
    "StructuralValidationOptions",
    "load_app_source",
    "load_composed_app",
    "load_structurally_validated_app",
    "parse_app_source",
    "interpolate_app",
    "validate_app_structure",
    "validate_schema_fragment",
]
