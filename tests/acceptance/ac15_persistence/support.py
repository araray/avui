"""Deterministic fixtures and the exact environment record for AC-15.

Every scenario in this pack runs against fixed inputs — a committed
declarative application with opt-in persistence fields, snapshots built
with fixed identifiers and timestamps, and an injectable storage clock —
so two runs of the same scenario emit byte-identical canonical result
records.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from framework.environment import capture_local_environment

from avui.persistence import (
    SnapshotEnvelope,
    SnapshotSection,
    SnapshotStore,
    SnapshotStorageConfig,
)

APP_ID = "com.example.ac15-host"
PACK_ROOT = Path(__file__).resolve().parent
FIXTURE_APP = PACK_ROOT / "fixtures" / "ac15_host_app.yaml"

# The batch base commit the pack was authored against; cited as the evidence
# commit of every result record (AVUI-TEST-032 records cite a commit).
EVIDENCE_COMMIT = "9a8b730"
EVIDENCE_MILESTONE = "M6"
TERMINAL_PROFILE = "TP-HEADLESS-80x24"
ARTIFACT_MAX_BYTES = 4_194_304

_MEMORY_MIB = 32_768

# Fixed identities/timestamps so every serialized artifact is reproducible.
SNAPSHOT_ID = "snap-ac15-0001"
CREATED_MS = 1_788_258_443_512
AUDIT_CLOCK_MS = 1_788_258_443_512


def acceptance_environment() -> dict[str, Any]:
    """One complete, locally truthful, run-stable environment record."""

    return capture_local_environment(
        hardware_class="swarm-b07-s8-acceptance-host",
        memory_mib=_MEMORY_MIB,
        terminal_profile=TERMINAL_PROFILE,
        limits={
            "artifact_max_bytes": ARTIFACT_MAX_BYTES,
            "artifact_max_files": 64,
            "step_timeout_ms": 30_000,
        },
    )


def widget_section(
    fields: dict[str, Any] | None = None,
    *,
    version: int = 1,
) -> SnapshotSection:
    """The declared `avui.widgets/v1` section with fixed baseline fields."""

    return SnapshotSection(
        "avui.widgets/v1",
        version,
        fields
        if fields is not None
        else {
            "rows-table": {
                "columns": {"name": 17},
                "selection_keys": ["beta"],
            },
            "old-table": {"columns": {"name": 99}},
        },
    )


def snapshot_envelope(
    sections: dict[str, SnapshotSection] | None = None,
    *,
    snapshot_id: str = SNAPSHOT_ID,
    created_ms: int = CREATED_MS,
) -> SnapshotEnvelope:
    """A fixed-identity snapshot envelope bound to the AC-15 app."""

    return SnapshotEnvelope(
        snapshot_id,
        APP_ID,
        created_ms,
        "1.0.0",
        sections if sections is not None else {"widgets": widget_section()},
    )


@dataclass(slots=True)
class Workspace:
    """One scenario's scratch directory plus its released stores."""

    root: Path
    state_path: Path
    stores: list[SnapshotStore] = field(default_factory=list)

    def open_store(self, **changes: Any) -> SnapshotStore:
        values: dict[str, Any] = {
            "app": APP_ID,
            "instance_id": "ac15-first",
            "state_path": self.state_path,
        }
        values.update(changes)
        store = SnapshotStore(SnapshotStorageConfig(**values))
        self.stores.append(store)
        return store

    def release(self) -> None:
        for store in self.stores:
            store.close()
        self.stores.clear()

    def audit_directory(self) -> Path:
        return self.root / "audit"


__all__ = [
    "APP_ID",
    "ARTIFACT_MAX_BYTES",
    "AUDIT_CLOCK_MS",
    "CREATED_MS",
    "EVIDENCE_COMMIT",
    "EVIDENCE_MILESTONE",
    "FIXTURE_APP",
    "PACK_ROOT",
    "SNAPSHOT_ID",
    "TERMINAL_PROFILE",
    "Workspace",
    "acceptance_environment",
    "snapshot_envelope",
    "widget_section",
]
