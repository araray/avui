"""Worker-backed snapshot control and cooperative cancellation."""

from __future__ import annotations

from pathlib import Path
from threading import Event

from avui.control import (
    SnapshotControlHooks,
    SnapshotControlService,
    SnapshotOperationResult,
    SnapshotRestoreResult,
)
from avui.persistence import (
    SnapshotEnvelope,
    SnapshotSection,
    SnapshotStorageConfig,
    SnapshotStore,
)
from avui.runtime import RuntimeQueue, ThreadExecutor


def _snapshot() -> SnapshotEnvelope:
    return SnapshotEnvelope(
        "snap-cancelled",
        "demo",
        1,
        "1.0.0",
        {"widgets": SnapshotSection("avui.widgets/v1", 1, {})},
    )


def test_queued_capture_can_be_cancelled_before_persistence_write(
    tmp_path: Path,
) -> None:
    store = SnapshotStore(
        SnapshotStorageConfig("demo", "snapshot-control-test", tmp_path / "state.json")
    )
    executor = ThreadExecutor(1, 4)
    held = Event()
    release = Event()

    def block() -> None:
        held.set()
        assert release.wait(5)

    assert executor.try_submit(block)
    assert held.wait(5)
    hooks = SnapshotControlHooks(
        capture=lambda _target: _snapshot(),
        address=lambda value: f"avui://app/demo/snapshot/{value.snapshot_id}",
        remember=lambda _snapshot, _target: None,
        resolve=lambda _target, _address: None,
        restore=lambda _target, address, _snapshot: SnapshotRestoreResult(address, 1),
    )
    service = SnapshotControlService(RuntimeQueue(), store, hooks, executor)
    completions: list[SnapshotOperationResult] = []
    start = service.capture("avui://app/demo", "capture-cancelled", completions.append)
    assert start.terminal is None
    assert service.cancel("capture-cancelled", "test cancellation")
    release.set()
    executor.shutdown()

    assert len(completions) == 1
    assert completions[0].status == "cancelled"
    assert completions[0].diagnostic == "test cancellation"
    assert not store.paths.primary.exists()
    assert not service.cancel("capture-cancelled")
    service.close()
    store.close()
