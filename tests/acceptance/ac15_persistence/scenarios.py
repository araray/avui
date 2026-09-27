"""AC-15 scenario definitions over the B06 F0 runner (AVUI-TEST-029/032).

Five scenarios cover the Table 16.7 AC-15 row end to end:

- AC-15-TWO-PHASE-RESTORE — the real declarative runtime host restores a
  seeded snapshot: builder values available before tree construction,
  mounted values applied before the first interactive frame, the stale-ID
  policy counted and listed through inspection, only declared fields
  saved, and the sensitive field redacted on write
  (AVUI-SER-002/004/007/008).
- AC-15-CORRUPT-BACKUP-FALLBACK — corrupt, tampered, and YAML snapshots
  are rejected before any value is applied; a valid backup is used with a
  fallback diagnostic; failure of both degrades to first-run defaults
  (AVUI-SER-001/005/011).
- AC-15-ATOMIC-WRITE-CRASH-SAFETY — a fault injected at every storage
  write step leaves the previous primary and backup intact and loadable;
  an oversize serialization is refused with a diagnostic while the
  previous files stay untouched (AVUI-SER-010/027).
- AC-15-LOCK-PERMISSIONS-COALESCING — a second instance never writes the
  locked shared file (disable or per-instance policy), POSIX 0600/0700
  modes hold, and saves coalesce trailing-edge under the minimum interval
  with one guaranteed clean-exit write (AVUI-SER-012/013/027).
- AC-15-MIGRATION-CHAINS — per-section migration chains run in order and
  revalidate, newer unsupported sections are skipped with a diagnostic,
  a failed migration never destroys the last readable on-disk state, the
  restore plan splits builder/mounted phases, and the agent-session
  v2->v3 worked example migrates the viewport (AVUI-SER-006/008/019).
"""

from __future__ import annotations

import errno
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from framework.registry import ScenarioDefinition, ScenarioRegistry, Step

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.config import DeclarativeRuntimeHost, RuntimeHostConfig, load_fully_validated_app
from avui.config.persistence_runtime import prepare_agent_session_restore
from avui.core import PersistenceField, Sensitivity, Size
from avui.persistence import (
    LoadSource,
    MultiInstancePolicy,
    RedactionResult,
    RestoreField,
    RestoreObject,
    RestorePhase,
    SectionMigrationRegistry,
    SnapshotError,
    SnapshotSaveCoalescer,
    SnapshotSection,
    SnapshotStore,
    SnapshotStorageConfig,
    StorageDiagnosticCode,
    StorageFaultStep,
    WriteStatus,
    decode_snapshot,
    encode_snapshot,
    plan_restore,
)
from avui.persistence.snapshot import SnapshotErrorCode

from .support import (
    APP_ID,
    CREATED_MS,
    FIXTURE_APP,
    Workspace,
    snapshot_envelope,
    widget_section,
)

_FAMILY = "AC-PERSIST"
_PROFILE = "TP-HEADLESS-80x24"


class _Explode(Exception):
    """Deterministic injected failure for migration steps."""


def _fault_at(step: StorageFaultStep) -> Any:
    def injector(reached: StorageFaultStep) -> None:
        if reached is step:
            # An I/O-class fault the storage layer must contain: the write
            # fails and the previous primary/backup survive untouched.
            raise OSError(errno.EIO, f"crash at {step.value}")

    return injector


def _content_digest(payload: bytes) -> str:
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _diagnostic_codes(result: Any) -> list[str]:
    return [diagnostic.code.value for diagnostic in result.diagnostics]


def _backup_path(state_path: Path) -> Path:
    return state_path.with_name(state_path.name + ".bak")


# ---------------------------------------------------------------------------
# AC-15-TWO-PHASE-RESTORE
# ---------------------------------------------------------------------------


def _build_two_phase_restore(registry: ScenarioRegistry) -> None:
    state: dict[str, Any] = {}

    def setup(context: Any) -> None:
        scratch = TemporaryDirectory(prefix="ac15-two-phase-")
        state["scratch"] = scratch
        root = Path(scratch.name)
        config_path = root / "app.yaml"
        config_path.write_text(FIXTURE_APP.read_text(encoding="utf-8"), "utf-8")
        state_path = root / "state" / "ac15.snapshot.json"
        state_path.parent.mkdir(parents=True)
        state_path.write_bytes(encode_snapshot(snapshot_envelope()))
        loaded = load_fully_validated_app(config_path)
        if not loaded.ok or loaded.plan is None or loaded.source.document is None:
            raise AssertionError("fixture application must fully validate")
        state["config_path"] = config_path
        state["state_path"] = state_path
        state["loaded"] = loaded

    def phase_one(context: Any) -> None:
        host = DeclarativeRuntimeHost(
            state["loaded"].plan,
            state["loaded"].source.document,
            state["config_path"],
            RuntimeHostConfig(
                activate_providers=False,
                state_path=state["state_path"],
                persistence_instance_id="ac15-restore",
                persistence_redactor=lambda _context, _value: RedactionResult.keep(
                    ["redacted"]
                ),
            ),
            HeadlessBackend(HeadlessConfig(Size(60, 12))),
        )
        state["host"] = host
        context.assert_equal(
            "builder-value-seeded-before-start",
            {"name": 17},
            host.forest.find("rows-table").capture_persistence_field("columns"),
        )

    def phase_two(context: Any) -> None:
        host = state["host"]
        host.start()
        context.assert_equal(
            "first-frame-committed", 1, host.pipeline.frames_committed
        )
        context.assert_equal(
            "mounted-value-applied-before-first-frame",
            ["beta"],
            host.forest.find("rows-table").capture_persistence_field(
                "selection_keys"
            ),
        )
        restore = host.persistence_inspection()["restore"]
        context.assert_equal("stale-count", 1, restore["stale_count"])
        context.assert_equal("stale-ids", ["old-table"], restore["stale_ids"])
        context.assert_equal(
            "stale-diagnostic-names-id-and-section",
            [
                {
                    "code": "stale-id",
                    "section": "widgets",
                    "stable_id": "old-table",
                    "field": "",
                    "message": "stale snapshot id 'old-table' in section 'widgets'",
                }
            ],
            restore["diagnostics"],
        )

    def declared_fields_only(context: Any) -> None:
        host = state["host"]
        host.forest.find("rows-table").resize_column("name", 23)
        context.assert_equal(
            "coalescer-holds-clean-exit-write",
            True,
            host.persistence_coalescer is not None
            and host.persistence_coalescer.pending,
        )
        host.close()
        state["host"] = None
        saved = decode_snapshot(
            state["state_path"].read_bytes(), expected_app=APP_ID
        )
        fields = saved.sections["widgets"].fields
        context.assert_equal(
            "only-declared-fields-persisted",
            {"columns": {"name": 23}, "selection_keys": ["redacted"]},
            dict(fields["rows-table"]),
        )
        context.assert_equal(
            "stale-id-not-resurrected-by-save",
            ["rows-table"],
            sorted(fields),
        )

    def cleanup(context: Any) -> None:
        host = state.pop("host", None)
        if host is not None:
            host.close()
        scratch = state.pop("scratch", None)
        if scratch is not None:
            scratch.cleanup()
        state.clear()
        context.assert_equal("workspace-released", True, not state)

    registry.register(
        ScenarioDefinition(
            id="AC-15-TWO-PHASE-RESTORE",
            title="Two-phase snapshot restore before the first interactive frame",
            family=_FAMILY,
            requirements=(
                "AVUI-SER-002",
                "AVUI-SER-004",
                "AVUI-SER-007",
                "AVUI-SER-008",
                "AVUI-TEST-029",
            ),
            profile=_PROFILE,
            capabilities=("headless", "virtual-time"),
            setup=setup,
            steps=(
                Step(id="phase-one-builder", run=phase_one),
                Step(id="phase-two-mounted", run=phase_two),
                Step(id="declared-fields-only", run=declared_fields_only),
            ),
            cleanup=cleanup,
            timeout_ms=30_000,
        )
    )


# ---------------------------------------------------------------------------
# AC-15-CORRUPT-BACKUP-FALLBACK
# ---------------------------------------------------------------------------


def _build_corrupt_backup_fallback(registry: ScenarioRegistry) -> None:
    state: dict[str, Any] = {}

    def setup(context: Any) -> None:
        scratch = TemporaryDirectory(prefix="ac15-corrupt-")
        state["scratch"] = scratch
        root = Path(scratch.name)
        workspace = Workspace(root, root / "primary" / "ac15.snapshot.json")
        state["workspace"] = workspace
        with workspace.open_store() as store:
            store.write(snapshot_envelope())
            store.write(
                snapshot_envelope(
                    snapshot_id="snap-ac15-0002", created_ms=CREATED_MS + 1_000
                )
            )

    def corrupt_primary(context: Any) -> None:
        workspace: Workspace = state["workspace"]
        payload = workspace.state_path.read_bytes()
        workspace.state_path.write_bytes(payload[: len(payload) // 2])
        with workspace.open_store() as store:
            result = store.load()
        context.assert_equal(
            "truncated-primary-falls-back-to-backup",
            LoadSource.BACKUP.value,
            result.source.value,
        )
        context.assert_equal(
            "backup-fallback-diagnostics",
            ["primary-invalid", "backup-fallback"],
            _diagnostic_codes(result),
        )
        context.assert_equal(
            "backup-value-verified-before-apply",
            "snap-ac15-0001",
            result.snapshot.snapshot_id if result.snapshot else None,
        )

    def tampered_primary(context: Any) -> None:
        workspace: Workspace = state["workspace"]
        document = workspace.state_path.read_text(encoding="utf-8").replace(
            '"snapshot_id":"snap-ac15-0002"', '"snapshot_id":"snap-ac15-forged"'
        )
        workspace.state_path.write_text(document, encoding="utf-8")
        with workspace.open_store() as store:
            result = store.load()
        context.assert_equal(
            "tampered-digest-rejected-then-backup",
            LoadSource.BACKUP.value,
            result.source.value,
        )
        context.assert_equal(
            "no-partial-apply-of-tampered-file",
            "snap-ac15-0001",
            result.snapshot.snapshot_id if result.snapshot else None,
        )

    def both_invalid(context: Any) -> None:
        workspace: Workspace = state["workspace"]
        workspace.state_path.write_bytes(b"{ torn")
        _backup_path(workspace.state_path).write_bytes(b"not json at all")
        with workspace.open_store() as store:
            result = store.load()
        context.assert_equal(
            "total-failure-is-first-run-not-crash",
            LoadSource.NONE.value,
            result.source.value,
        )
        context.assert_equal(
            "both-invalid-diagnostics",
            ["primary-invalid", "backup-invalid"],
            _diagnostic_codes(result),
        )
        context.assert_equal(
            "no-snapshot-means-no-crash", None, result.snapshot
        )

    def yaml_rejected(context: Any) -> None:
        try:
            decode_snapshot(
                b"snapshot_id: not-json\napp: com.example.ac15-host\n",
                expected_app=APP_ID,
            )
        except SnapshotError as error:
            context.assert_equal(
                "yaml-snapshot-rejected",
                SnapshotErrorCode.MALFORMED_JSON.value,
                error.code.value,
            )
        else:
            context.assert_equal(
                "yaml-snapshot-rejected", "rejected", "accepted"
            )

    def cleanup(context: Any) -> None:
        workspace: Workspace | None = state.pop("workspace", None)
        if workspace is not None:
            workspace.release()
        scratch = state.pop("scratch", None)
        if scratch is not None:
            scratch.cleanup()
        state.clear()
        context.assert_equal("workspace-released", True, not state)

    registry.register(
        ScenarioDefinition(
            id="AC-15-CORRUPT-BACKUP-FALLBACK",
            title="Corrupt, tampered, and YAML snapshots fail over to backup or defaults",
            family=_FAMILY,
            requirements=("AVUI-SER-001", "AVUI-SER-005", "AVUI-SER-011"),
            profile=_PROFILE,
            capabilities=("headless", "virtual-time"),
            setup=setup,
            steps=(
                Step(id="corrupt-primary", run=corrupt_primary),
                Step(id="tampered-primary", run=tampered_primary),
                Step(id="both-invalid", run=both_invalid),
                Step(id="yaml-rejected", run=yaml_rejected),
            ),
            cleanup=cleanup,
            timeout_ms=30_000,
        )
    )


# ---------------------------------------------------------------------------
# AC-15-ATOMIC-WRITE-CRASH-SAFETY
# ---------------------------------------------------------------------------


def _build_atomic_write_crash_safety(registry: ScenarioRegistry) -> None:
    state: dict[str, Any] = {}

    def setup(context: Any) -> None:
        scratch = TemporaryDirectory(prefix="ac15-atomic-")
        state["scratch"] = scratch
        root = Path(scratch.name)
        workspace = Workspace(root, root / "state" / "ac15.snapshot.json")
        state["workspace"] = workspace
        with workspace.open_store() as store:
            store.write(snapshot_envelope())
            store.write(
                snapshot_envelope(
                    snapshot_id="snap-ac15-0002", created_ms=CREATED_MS + 1
                )
            )
        state["baseline"] = (
            _content_digest(workspace.state_path.read_bytes()),
            _content_digest(_backup_path(workspace.state_path).read_bytes()),
        )

    def _crash_at(context: Any, step: StorageFaultStep) -> None:
        workspace: Workspace = state["workspace"]
        primary_digest, backup_digest = state["baseline"]
        # A crash in the backup phase leaves the backup at the last-known-good;
        # a crash in the primary phase happens after the backup legitimately
        # advanced to the previous primary. Either way no reader ever sees a
        # hybrid file, and the last committed state stays loadable.
        expected_backup = (
            backup_digest
            if step
            in (StorageFaultStep.BACKUP_TEMP_SYNCED, StorageFaultStep.BEFORE_BACKUP_REPLACE)
            else primary_digest
        )
        with workspace.open_store(fault_injector=_fault_at(step)) as store:
            result = store.write(
                snapshot_envelope(
                    snapshot_id="snap-ac15-crashed", created_ms=CREATED_MS + 2
                )
            )
        context.assert_equal(
            f"crash-at-{step.value}-fails-the-write",
            WriteStatus.FAILED.value,
            result.status.value,
        )
        context.assert_equal(
            f"crash-at-{step.value}-preserves-primary",
            primary_digest,
            _content_digest(workspace.state_path.read_bytes()),
        )
        context.assert_equal(
            f"crash-at-{step.value}-backup-is-a-whole-known-good-file",
            expected_backup,
            _content_digest(_backup_path(workspace.state_path).read_bytes()),
        )
        with workspace.open_store() as store:
            recovered = store.load()
        context.assert_equal(
            f"crash-at-{step.value}-state-still-loadable",
            "snap-ac15-0002",
            recovered.snapshot.snapshot_id if recovered.snapshot else None,
        )

    def crash_during_backup_temp(context: Any) -> None:
        _crash_at(context, StorageFaultStep.BACKUP_TEMP_SYNCED)

    def crash_before_backup_replace(context: Any) -> None:
        _crash_at(context, StorageFaultStep.BEFORE_BACKUP_REPLACE)

    def crash_during_primary_temp(context: Any) -> None:
        _crash_at(context, StorageFaultStep.PRIMARY_TEMP_SYNCED)

    def crash_before_primary_replace(context: Any) -> None:
        _crash_at(context, StorageFaultStep.BEFORE_PRIMARY_REPLACE)

    def oversize_refused(context: Any) -> None:
        workspace: Workspace = state["workspace"]
        big_section = SnapshotSection(
            "avui.widgets/v1",
            1,
            {"rows-table": {"columns": "auto", "note": "x" * 2_048}},
        )
        primary_before = _content_digest(workspace.state_path.read_bytes())
        backup_before = _content_digest(_backup_path(workspace.state_path).read_bytes())
        with workspace.open_store(max_size_bytes=1_024) as store:
            result = store.write(
                snapshot_envelope({"widgets": big_section})
            )
        context.assert_equal(
            "oversize-refused", WriteStatus.OVERSIZE.value, result.status.value
        )
        context.assert_equal(
            "oversize-diagnostic-reported",
            ["oversize"],
            _diagnostic_codes(result),
        )
        context.assert_equal(
            "oversize-serialized-size-counted",
            True,
            result.serialized_size > 1_024,
        )
        context.assert_equal(
            "oversize-previous-primary-untouched",
            primary_before,
            _content_digest(workspace.state_path.read_bytes()),
        )
        context.assert_equal(
            "oversize-previous-backup-untouched",
            backup_before,
            _content_digest(_backup_path(workspace.state_path).read_bytes()),
        )

    def cleanup(context: Any) -> None:
        workspace: Workspace | None = state.pop("workspace", None)
        if workspace is not None:
            workspace.release()
        scratch = state.pop("scratch", None)
        if scratch is not None:
            scratch.cleanup()
        state.clear()
        context.assert_equal("workspace-released", True, not state)

    registry.register(
        ScenarioDefinition(
            id="AC-15-ATOMIC-WRITE-CRASH-SAFETY",
            title="Writes interrupted at any fault step keep the last good files",
            family=_FAMILY,
            requirements=("AVUI-SER-010", "AVUI-SER-027"),
            profile=_PROFILE,
            capabilities=("headless", "virtual-time"),
            setup=setup,
            steps=(
                Step(id="crash-backup-temp-synced", run=crash_during_backup_temp),
                Step(id="crash-before-backup-replace", run=crash_before_backup_replace),
                Step(id="crash-primary-temp-synced", run=crash_during_primary_temp),
                Step(
                    id="crash-before-primary-replace", run=crash_before_primary_replace
                ),
                Step(id="oversize-refused", run=oversize_refused),
            ),
            cleanup=cleanup,
            timeout_ms=30_000,
        )
    )


# ---------------------------------------------------------------------------
# AC-15-LOCK-PERMISSIONS-COALESCING
# ---------------------------------------------------------------------------


def _build_lock_permissions_coalescing(registry: ScenarioRegistry) -> None:
    state: dict[str, Any] = {}

    def setup(context: Any) -> None:
        scratch = TemporaryDirectory(prefix="ac15-lock-")
        state["scratch"] = scratch
        root = Path(scratch.name)
        workspace = Workspace(root, root / "shared" / "ac15.snapshot.json")
        state["workspace"] = workspace
        first = workspace.open_store(instance_id="ac15-first")
        context.assert_equal("first-instance-active", True, first.active)

    def second_instance_disable(context: Any) -> None:
        workspace: Workspace = state["workspace"]
        with workspace.open_store(
            instance_id="ac15-second",
            multi_instance=MultiInstancePolicy.DISABLE,
        ) as second:
            context.assert_equal("contended-second-not-active", False, second.active)
            result = second.write(snapshot_envelope())
            context.assert_equal(
                "contended-second-write-refused",
                WriteStatus.DISABLED.value,
                result.status.value,
            )
        context.assert_equal(
            "shared-primary-untouched-by-second-instance",
            False,
            workspace.state_path.exists(),
        )

    def second_instance_per_instance(context: Any) -> None:
        workspace: Workspace = state["workspace"]
        per_instance_path = workspace.state_path.with_name(
            "ac15.snapshot.ac15-second.json"
        )
        with workspace.open_store(
            instance_id="ac15-second",
            multi_instance=MultiInstancePolicy.PER_INSTANCE,
        ) as second:
            context.assert_equal("per-instance-store-active", True, second.active)
            result = second.write(
                snapshot_envelope(snapshot_id="snap-ac15-perinstance")
            )
            context.assert_equal(
                "per-instance-write-succeeds",
                WriteStatus.WRITTEN.value,
                result.status.value,
            )
            context.assert_equal(
                "per-instance-lock-is-distinct",
                "com.example.ac15-host.ac15-second.lock",
                second.paths.lock.name,
            )
        context.assert_equal(
            "per-instance-file-is-distinct", True, per_instance_path.exists()
        )
        loaded = decode_snapshot(
            per_instance_path.read_bytes(), expected_app=APP_ID
        )
        context.assert_equal(
            "per-instance-file-verified-loadable",
            "snap-ac15-perinstance",
            loaded.snapshot_id,
        )

    def posix_modes(context: Any) -> None:
        workspace: Workspace = state["workspace"]
        if os.name != "posix":
            context.assert_equal(
                "non-posix-declares-permission-gap",
                True,
                any(
                    diagnostic.code is StorageDiagnosticCode.PERMISSION_GAP
                    for diagnostic in workspace.stores[0].diagnostics
                ),
            )
            return
        workspace.stores[0].write(
            snapshot_envelope(snapshot_id="snap-ac15-modes")
        )
        workspace.stores[0].write(
            snapshot_envelope(snapshot_id="snap-ac15-modes-2")
        )
        context.assert_equal(
            "state-directory-mode-0700",
            0o700,
            workspace.state_path.parent.stat().st_mode & 0o777,
        )
        context.assert_equal(
            "snapshot-file-mode-0600",
            0o600,
            workspace.state_path.stat().st_mode & 0o777,
        )
        context.assert_equal(
            "backup-file-mode-0600",
            0o600,
            _backup_path(workspace.state_path).stat().st_mode & 0o777,
        )

    def coalescing(context: Any) -> None:
        writes: list[str] = []

        def write(snapshot: Any) -> None:
            writes.append(snapshot.snapshot_id)

        coalescer = SnapshotSaveCoalescer(write, interval_ms=5_000)
        coalescer.notify(
            snapshot_envelope(snapshot_id="snap-ac15-c1"), now_ms=0
        )
        coalescer.notify(
            snapshot_envelope(snapshot_id="snap-ac15-c2"), now_ms=1_500
        )
        now = context.advance(4_999)
        context.assert_equal(
            "inside-interval-writes-coalesce", None, coalescer.poll(now_ms=now)
        )
        context.assert_equal("no-write-before-interval", [], list(writes))
        now = context.advance(1)
        coalescer.poll(now_ms=now)
        context.assert_equal(
            "trailing-edge-writes-latest-only", ["snap-ac15-c2"], list(writes)
        )
        now = context.advance(1_000)
        coalescer.notify(
            snapshot_envelope(snapshot_id="snap-ac15-c3"), now_ms=now
        )
        context.assert_equal(
            "pending-write-survives-until-clean-exit", True, coalescer.pending
        )
        coalescer.flush_clean_exit(now_ms=now)
        context.assert_equal(
            "clean-exit-flush-is-guaranteed",
            ["snap-ac15-c2", "snap-ac15-c3"],
            list(writes),
        )
        context.assert_equal(
            "coalesced-two-writes-for-three-notifications", 2, coalescer.attempts
        )

    def cleanup(context: Any) -> None:
        workspace: Workspace | None = state.pop("workspace", None)
        if workspace is not None:
            workspace.release()
        scratch = state.pop("scratch", None)
        if scratch is not None:
            scratch.cleanup()
        state.clear()
        context.assert_equal("workspace-released", True, not state)

    registry.register(
        ScenarioDefinition(
            id="AC-15-LOCK-PERMISSIONS-COALESCING",
            title="Advisory locking, POSIX modes, and trailing-edge save coalescing",
            family=_FAMILY,
            requirements=("AVUI-SER-012", "AVUI-SER-013", "AVUI-SER-027"),
            profile=_PROFILE,
            capabilities=("headless", "virtual-time"),
            setup=setup,
            steps=(
                Step(id="second-instance-disable", run=second_instance_disable),
                Step(
                    id="second-instance-per-instance",
                    run=second_instance_per_instance,
                ),
                Step(id="posix-modes", run=posix_modes),
                Step(id="coalescing", run=coalescing),
            ),
            cleanup=cleanup,
            timeout_ms=30_000,
        )
    )


# ---------------------------------------------------------------------------
# AC-15-MIGRATION-CHAINS
# ---------------------------------------------------------------------------


def _demo_registry(fail_v2: bool = False) -> SectionMigrationRegistry:
    def step_one(fields: Any) -> dict[str, object]:
        return {**dict(fields), "count": 1}

    def step_two(fields: Any) -> dict[str, object]:
        if fail_v2:
            raise _Explode("migration step failed")
        return {**dict(fields), "note": "migrated"}

    migrations = SectionMigrationRegistry()
    migrations.register_section(
        "avui.demo/v1",
        minimum_version=1,
        current_version=3,
        validator=lambda fields: set(fields) <= {"greeting", "count", "note"},
    )
    migrations.register_migration("avui.demo/v1", 1, step_one)
    migrations.register_migration("avui.demo/v1", 2, step_two)
    return migrations


def _build_migration_chains(registry: ScenarioRegistry) -> None:
    state: dict[str, Any] = {}

    def setup(context: Any) -> None:
        scratch = TemporaryDirectory(prefix="ac15-migrate-")
        state["scratch"] = scratch
        state_path = Path(scratch.name) / "ac15.snapshot.json"
        state["state_path"] = state_path
        state_path.write_bytes(
            encode_snapshot(
                snapshot_envelope(
                    {
                        "demo": SnapshotSection(
                            "avui.demo/v1", 1, {"greeting": "hello"}
                        )
                    },
                )
            )
        )

    def chain_applies_in_order(context: Any) -> None:
        result = _demo_registry().migrate(
            "demo", SnapshotSection("avui.demo/v1", 1, {"greeting": "hello"})
        )
        context.assert_equal("chain-ready", True, result.ready)
        context.assert_equal(
            "chain-migrates-to-current-version",
            3,
            result.section.version if result.section else None,
        )
        context.assert_equal(
            "chain-applies-every-step-in-order",
            {"greeting": "hello", "count": 1, "note": "migrated"},
            dict(result.section.fields) if result.section else None,
        )

    def newer_section_skipped(context: Any) -> None:
        result = _demo_registry().migrate(
            "demo", SnapshotSection("avui.demo/v1", 4, {"greeting": "hello"})
        )
        context.assert_equal("newer-skipped", False, result.ready)
        context.assert_equal("newer-section-not-applied", None, result.section)
        diagnostic = result.diagnostics[0]
        context.assert_equal(
            "newer-diagnostic-names-section-version-range",
            ["unsupported-newer-version", "demo", "avui.demo/v1", 4, 1, 3],
            [
                diagnostic.code.value,
                diagnostic.section,
                diagnostic.schema,
                diagnostic.version,
                diagnostic.minimum_supported,
                diagnostic.current_supported,
            ],
        )

    def failed_migration_preserves_disk(context: Any) -> None:
        before = state["state_path"].read_bytes()
        loaded = decode_snapshot(before, expected_app=APP_ID)
        result = _demo_registry(fail_v2=True).migrate("demo", loaded.sections["demo"])
        context.assert_equal("failed-migration-skips-section", False, result.ready)
        context.assert_equal(
            "failed-migration-diagnostic",
            "migration-failed",
            result.diagnostics[0].code.value,
        )
        context.assert_equal(
            "failed-migration-preserves-on-disk-file",
            _content_digest(before),
            _content_digest(state["state_path"].read_bytes()),
        )
        recovered = decode_snapshot(
            state["state_path"].read_bytes(), expected_app=APP_ID
        )
        context.assert_equal(
            "on-disk-file-still-loadable-at-old-version",
            1,
            recovered.sections["demo"].version,
        )

    def agent_session_worked_example(context: Any) -> None:
        session_v2 = SnapshotSection(
            "avui.session/v1",
            2,
            {
                "session": {"id": "sess_old", "created_ms": 1, "last_active_ms": 2},
                "layout": {"active_view": "main", "splits": []},
            },
        )
        migrated = prepare_agent_session_restore(
            snapshot_envelope({"agent-session": session_v2})
        )
        context.assert_equal(
            "agent-session-migrated", True, migrated.section is not None
        )
        context.assert_equal(
            "agent-session-version-3",
            3,
            migrated.section.version if migrated.section else None,
        )
        context.assert_equal(
            "agent-session-viewport-added-when-absent",
            {"anchor_block": None, "following": True},
            dict(migrated.section.fields["viewport"]) if migrated.section else None,
        )
        context.assert_equal(
            "agent-session-no-diagnostics", (), migrated.migration_diagnostics
        )
        invalid = prepare_agent_session_restore(
            snapshot_envelope(
                {
                    "agent-session": SnapshotSection(
                        "avui.session/v1", 3, {"secrets": {"token": "forbidden"}}
                    )
                }
            )
        )
        context.assert_equal(
            "invalid-current-session-rejected",
            "validation-failed",
            invalid.migration_diagnostics[0].code.value
            if invalid.migration_diagnostics
            else None,
        )

    def restore_phases_split(context: Any) -> None:
        builder_field = RestoreField(
            PersistenceField("columns", "column-widths", "auto", Sensitivity.PUBLIC),
            RestorePhase.BUILDER,
        )
        mounted_field = RestoreField(
            PersistenceField(
                "selection_keys", "array", [], Sensitivity.INTERNAL
            ),
            RestorePhase.MOUNTED,
        )
        plan = plan_restore(
            "widgets",
            widget_section(),
            (RestoreObject("rows-table", (builder_field, mounted_field)),),
        )
        context.assert_equal(
            "builder-phase-map",
            {"rows-table": {"columns": {"name": 17}}},
            {key: dict(value) for key, value in plan.builder_values.items()},
        )
        context.assert_equal(
            "mounted-phase-map",
            {"rows-table": {"selection_keys": ["beta"]}},
            {key: dict(value) for key, value in plan.mounted_values.items()},
        )
        context.assert_equal("stale-entry-counted", 1, plan.stale_count)

    def cleanup(context: Any) -> None:
        scratch = state.pop("scratch", None)
        if scratch is not None:
            scratch.cleanup()
        state.clear()
        context.assert_equal("workspace-released", True, not state)

    registry.register(
        ScenarioDefinition(
            id="AC-15-MIGRATION-CHAINS",
            title="Per-section migration chains, failure preservation, and the session example",
            family=_FAMILY,
            requirements=("AVUI-SER-006", "AVUI-SER-008", "AVUI-SER-019"),
            profile=_PROFILE,
            capabilities=("headless", "virtual-time"),
            setup=setup,
            steps=(
                Step(id="chain-applies-in-order", run=chain_applies_in_order),
                Step(id="newer-section-skipped", run=newer_section_skipped),
                Step(
                    id="failed-migration-preserves-disk",
                    run=failed_migration_preserves_disk,
                ),
                Step(
                    id="agent-session-worked-example",
                    run=agent_session_worked_example,
                ),
                Step(id="restore-phases-split", run=restore_phases_split),
            ),
            cleanup=cleanup,
            timeout_ms=30_000,
        )
    )


def build_ac15_registry() -> ScenarioRegistry:
    """Register every AC-15 scenario once on a fresh registry."""

    registry = ScenarioRegistry()
    _build_two_phase_restore(registry)
    _build_corrupt_backup_fallback(registry)
    _build_atomic_write_crash_safety(registry)
    _build_lock_permissions_coalescing(registry)
    _build_migration_chains(registry)
    return registry


__all__ = ["build_ac15_registry"]
