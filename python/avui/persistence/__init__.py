"""Versioned, JSON-only AVUI persistence primitives."""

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
    "SnapshotEnvelope",
    "SnapshotError",
    "SnapshotErrorCode",
    "SnapshotSection",
    "decode_snapshot",
    "encode_snapshot",
]
