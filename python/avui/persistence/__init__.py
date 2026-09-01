"""Versioned, JSON-only AVUI persistence primitives."""

from .capture import (
    CaptureContext,
    CaptureError,
    CaptureErrorCode,
    PersistenceObject,
    RedactionResult,
    Redactor,
    capture_declared_fields,
    capture_snapshot_section,
)
from .migration import (
    MigrationDiagnostic,
    MigrationDiagnosticCode,
    MigrationError,
    MigrationErrorCode,
    MigrationResult,
    SectionMigrationRegistry,
    SectionMigrator,
    SectionValidator,
)
from .snapshot import (
    DEFAULT_MAX_SNAPSHOT_BYTES,
    SNAPSHOT_SCHEMA,
    SnapshotEnvelope,
    SnapshotError,
    SnapshotErrorCode,
    SnapshotSection,
    decode_snapshot,
    encode_snapshot,
)

__all__ = [
    "DEFAULT_MAX_SNAPSHOT_BYTES",
    "SNAPSHOT_SCHEMA",
    "CaptureContext",
    "CaptureError",
    "CaptureErrorCode",
    "MigrationDiagnostic",
    "MigrationDiagnosticCode",
    "MigrationError",
    "MigrationErrorCode",
    "MigrationResult",
    "PersistenceObject",
    "RedactionResult",
    "Redactor",
    "SnapshotEnvelope",
    "SnapshotError",
    "SnapshotErrorCode",
    "SnapshotSection",
    "SectionMigrationRegistry",
    "SectionMigrator",
    "SectionValidator",
    "capture_declared_fields",
    "capture_snapshot_section",
    "decode_snapshot",
    "encode_snapshot",
]
