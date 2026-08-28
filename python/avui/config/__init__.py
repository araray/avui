"""Declarative AVUI configuration loading and validation."""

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
    validate_app_structure,
    validate_schema_fragment,
)

__all__ = [
    "APP_SCHEMA",
    "Diagnostic",
    "Severity",
    "SourceDocument",
    "SourceLimits",
    "SourceLocation",
    "SourceResult",
    "StructuralValidationOptions",
    "load_app_source",
    "parse_app_source",
    "validate_app_structure",
    "validate_schema_fragment",
]
