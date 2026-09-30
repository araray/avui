"""Durable snapshot storage, locking, and coalescing (SER-009…013/027)."""

from __future__ import annotations

import errno
import os
from pathlib import Path
import stat

import pytest

from avui.persistence import (
    LoadSource,
    MultiInstancePolicy,
    SnapshotEnvelope,
    SnapshotSaveCoalescer,
    SnapshotSection,
    SnapshotStorageConfig,
    SnapshotStore,
    StorageDiagnosticCode,
    StorageFaultStep,
    StoragePlatform,
    WriteResult,
    WriteStatus,
    decode_snapshot,
    resolve_snapshot_paths,
)


def _snapshot(identifier: str, *, payload: str = "value") -> SnapshotEnvelope:
    return SnapshotEnvelope(
        identifier,
        "demo",
        1,
        "1.0.0",
        {"state": SnapshotSection("avui.state/v1", 1, {"value": payload})},
    )


def test_platform_paths_and_explicit_override_are_exact(tmp_path: Path) -> None:
    # Platform rows driven with rooted literals from this run's real
    # absolute root: drive-less POSIX spellings are not absolute under
    # Windows path semantics.
    state = str(tmp_path / "state")
    home = str(tmp_path / "home")
    xdg = resolve_snapshot_paths(
        "demo",
        platform=StoragePlatform.XDG,
        environment={"XDG_STATE_HOME": state},
        home=home,
    )
    assert xdg.directory == Path(state) / "avui" / "demo"
    assert xdg.primary == Path(state) / "avui" / "demo" / "demo.snapshot.json"
    assert xdg.backup.name == "demo.snapshot.json.bak"
    assert xdg.lock.name == "demo.lock"

    fallback = resolve_snapshot_paths(
        "demo", platform=StoragePlatform.XDG, environment={}, home=home
    )
    assert fallback.directory == Path(home) / ".local" / "state" / "avui" / "demo"
    macos_home = str(tmp_path / "macos")
    macos = resolve_snapshot_paths(
        "demo", platform=StoragePlatform.MACOS, environment={}, home=macos_home
    )
    assert (
        macos.directory
        == Path(macos_home) / "Library" / "Application Support" / "avui" / "demo"
    )
    local = str(tmp_path / "LocalAppData")
    windows = resolve_snapshot_paths(
        "demo",
        platform=StoragePlatform.WINDOWS,
        environment={"LOCALAPPDATA": local},
        home="unused-relative-home",
    )
    assert windows.directory == Path(local) / "avui" / "demo"
    xdg_without_home = resolve_snapshot_paths(
        "demo",
        platform=StoragePlatform.XDG,
        environment={"XDG_STATE_HOME": state},
        home="unused-relative-home",
    )
    assert xdg_without_home.directory == Path(state) / "avui" / "demo"

    explicit = resolve_snapshot_paths("demo", state_path=tmp_path / "custom.json")
    assert explicit.primary == tmp_path / "custom.json"
    assert explicit.backup == tmp_path / "custom.json.bak"
    assert explicit.lock == tmp_path / "demo.lock"
    with pytest.raises(ValueError):
        resolve_snapshot_paths("../escape", state_path=tmp_path / "state.json")
    with pytest.raises(ValueError):
        resolve_snapshot_paths(
            "demo",
            platform=StoragePlatform.XDG,
            environment={"XDG_STATE_HOME": "relative"},
            home="/home/user",
        )
    with pytest.raises(ValueError):
        resolve_snapshot_paths(
            "demo", platform=StoragePlatform.XDG, environment={}, home="relative"
        )


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission assertion")
def test_atomic_write_backup_fallback_and_permissions(tmp_path: Path) -> None:
    config = SnapshotStorageConfig("demo", "instance-a", tmp_path / "state.json")
    with SnapshotStore(config) as store:
        assert store.active and store.shared
        assert store.write(_snapshot("one")).written
        first_bytes = store.paths.primary.read_bytes()
        assert not store.paths.backup.exists()
        assert store.write(_snapshot("two")).written
        second_bytes = store.paths.primary.read_bytes()
        assert second_bytes != first_bytes
        assert store.paths.backup.read_bytes() == first_bytes

        loaded = store.load()
        assert loaded.source is LoadSource.PRIMARY
        assert loaded.snapshot is not None
        assert loaded.snapshot.snapshot_id == "two"

        store.paths.primary.write_bytes(b"corrupt")
        fallback = store.load()
        assert fallback.source is LoadSource.BACKUP
        assert fallback.snapshot is not None
        assert fallback.snapshot.snapshot_id == "one"
        assert [item.code for item in fallback.diagnostics] == [
            StorageDiagnosticCode.PRIMARY_INVALID,
            StorageDiagnosticCode.BACKUP_FALLBACK,
        ]

        store.paths.backup.write_bytes(b"also-corrupt")
        failed = store.load()
        assert failed.source is LoadSource.NONE
        assert failed.snapshot is None
        assert [item.code for item in failed.diagnostics] == [
            StorageDiagnosticCode.PRIMARY_INVALID,
            StorageDiagnosticCode.BACKUP_INVALID,
        ]

        assert stat.S_IMODE(store.paths.directory.stat().st_mode) == 0o700
        assert stat.S_IMODE(store.paths.primary.stat().st_mode) == 0o600
        assert stat.S_IMODE(store.paths.backup.stat().st_mode) == 0o600
        assert stat.S_IMODE(store.paths.lock.stat().st_mode) == 0o600
        assert store.paths.lock.read_text(encoding="utf-8") == "instance-a\n"


def test_oversize_refusal_leaves_primary_and_backup_untouched(tmp_path: Path) -> None:
    config = SnapshotStorageConfig(
        "demo", "instance-a", tmp_path / "state.json", max_size_bytes=1024
    )
    with SnapshotStore(config) as store:
        assert store.write(_snapshot("one")).written
        assert store.write(_snapshot("two")).written
        primary = store.paths.primary.read_bytes()
        backup = store.paths.backup.read_bytes()
        result = store.write(_snapshot("huge", payload="x" * 4096))
        assert result.status is WriteStatus.OVERSIZE
        assert result.serialized_size > 1024
        assert result.diagnostics[0].code is StorageDiagnosticCode.OVERSIZE
        assert store.paths.primary.read_bytes() == primary
        assert store.paths.backup.read_bytes() == backup


def test_failure_injection_never_exposes_a_partial_snapshot(tmp_path: Path) -> None:
    selected: list[StorageFaultStep | None] = [None]

    def fault(step: StorageFaultStep) -> None:
        if step is selected[0]:
            raise OSError(errno.EIO, f"injected {step.value}")

    config = SnapshotStorageConfig(
        "demo", "instance-a", tmp_path / "state.json", fault_injector=fault
    )
    with SnapshotStore(config) as store:
        assert store.write(_snapshot("one")).written
        assert store.write(_snapshot("two")).written
        primary_two = store.paths.primary.read_bytes()
        backup_one = store.paths.backup.read_bytes()

        selected[0] = StorageFaultStep.BEFORE_BACKUP_REPLACE
        assert store.write(_snapshot("three")).status is WriteStatus.FAILED
        assert store.paths.primary.read_bytes() == primary_two
        assert store.paths.backup.read_bytes() == backup_one

        selected[0] = StorageFaultStep.BEFORE_PRIMARY_REPLACE
        assert store.write(_snapshot("three")).status is WriteStatus.FAILED
        assert store.paths.primary.read_bytes() == primary_two
        assert (
            decode_snapshot(
                store.paths.backup.read_bytes(), expected_app="demo"
            ).snapshot_id
            == "two"
        )
        assert not tuple(tmp_path.glob(".*.tmp-*"))


@pytest.mark.skipif(os.name != "posix", reason="POSIX advisory lock assertion")
def test_lock_contention_disables_or_uses_unique_per_instance_file(
    tmp_path: Path,
) -> None:
    state_path = tmp_path / "state.json"
    first = SnapshotStore(SnapshotStorageConfig("demo", "first", state_path))
    disabled = SnapshotStore(SnapshotStorageConfig("demo", "second", state_path))
    isolated = SnapshotStore(
        SnapshotStorageConfig(
            "demo",
            "third",
            state_path,
            multi_instance=MultiInstancePolicy.PER_INSTANCE,
        )
    )
    duplicate = SnapshotStore(
        SnapshotStorageConfig(
            "demo",
            "third",
            state_path,
            multi_instance=MultiInstancePolicy.PER_INSTANCE,
        )
    )
    try:
        assert first.active and first.shared
        assert not disabled.active
        assert disabled.write(_snapshot("disabled")).status is WriteStatus.DISABLED
        assert disabled.load().source is LoadSource.NONE
        assert isolated.active and not isolated.shared
        assert isolated.paths.primary.name == "state.third.json"
        assert isolated.write(_snapshot("third")).written
        assert not duplicate.active
        assert [item.code for item in duplicate.diagnostics][-1] is (
            StorageDiagnosticCode.PERSISTENCE_DISABLED
        )
    finally:
        duplicate.close()
        isolated.close()
        disabled.close()
        first.close()


def test_save_coalescer_uses_latest_state_and_flushes_clean_exit() -> None:
    written: list[str] = []

    def save(snapshot: SnapshotEnvelope) -> WriteResult:
        written.append(snapshot.snapshot_id)
        return WriteResult(WriteStatus.WRITTEN)

    coalescer = SnapshotSaveCoalescer(save)
    coalescer.notify(_snapshot("one"), now_ms=0)
    assert coalescer.due_ms == 5000
    coalescer.notify(_snapshot("two"), now_ms=1000)
    assert coalescer.due_ms == 5000
    assert coalescer.poll(now_ms=4999) is None
    result = coalescer.poll(now_ms=5000)
    assert result is not None and result.written
    assert written == ["two"]
    assert coalescer.attempts == 1

    coalescer.notify(_snapshot("three"), now_ms=5100)
    result = coalescer.flush_clean_exit(now_ms=5101)
    assert result is not None and result.written
    assert written == ["two", "three"]
    assert not coalescer.pending

    with pytest.raises(ValueError):
        SnapshotSaveCoalescer(save, interval_ms=999)
    with pytest.raises(ValueError):
        coalescer.poll(now_ms=5000)
