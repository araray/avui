"""Durable Schema 14.2 audit segment tests."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from avui.control import (
    AuditClientIdentity,
    AuditCorrelation,
    AuditEntry,
    AuditLog,
    AuditRecord,
)
from avui.persistence import (
    AUDIT_LOG_SCHEMA,
    AuditSegmentStore,
    AuditStorageConfig,
    AuditStorageError,
)


def _timestamp() -> str:
    return "2026-09-01T10:14:03.512Z"


def _entry(index: int) -> AuditEntry:
    return AuditEntry(
        "ses-1",
        "mcp",
        AuditClientIdentity("orchestrator", "1", "stdio", "same-user"),
        f"trace-{index}",
        "operation.invoke",
        "pending",
        {"arguments": {"value": index}},
        operation="get",
        target="avui://app/demo/model/items",
        correlation=AuditCorrelation(tool_call_id=f"tool-{index}"),
    )


def _config(directory: Path, **changes: object) -> AuditStorageConfig:
    values: dict[str, object] = {
        "app": "demo",
        "state_directory": directory,
        "max_records": 10,
        "max_bytes": 16_384,
        "max_segment_records": 2,
        "max_segment_bytes": 8_192,
        "clock": lambda: 1_788_258_443_512,
    }
    values.update(changes)
    return AuditStorageConfig(**values)  # type: ignore[arg-type]


def test_append_only_segments_recover_and_continue_chains(tmp_path: Path) -> None:
    config = _config(tmp_path)
    with AuditSegmentStore(config) as store:
        log = AuditLog(
            timestamp_factory=_timestamp,
            record_sink=store.append,
            max_records=10,
            max_bytes=16_384,
        )
        expected = tuple(log.append(_entry(index)) for index in range(1, 4))

    paths = sorted((tmp_path / "audit").glob("seg_*.jsonl"))
    assert len(paths) == 2
    lines = [json.loads(line) for path in paths for line in path.read_text().splitlines()]
    assert lines[0]["segment"] == {
        "app": "demo",
        "closed_ms": None,
        "opened_ms": 1_788_258_443_512,
        "prevSegmentDigest": None,
        "schema": AUDIT_LOG_SCHEMA,
        "segmentId": "seg_00000000000000000001",
    }
    assert "segmentClose" in lines[-1]
    if os.name == "posix":
        assert (tmp_path / "audit").stat().st_mode & 0o777 == 0o700
        assert all(path.stat().st_mode & 0o777 == 0o600 for path in paths)

    with AuditSegmentStore(config) as recovered:
        assert recovered.records == expected
        log = AuditLog(
            timestamp_factory=_timestamp,
            initial_records=recovered.records,
            record_sink=recovered.append,
            max_records=10,
            max_bytes=16_384,
        )
        next_record = log.append(_entry(4))
        assert (next_record.record_id, next_record.sequence) == ("aud_4", 4)

    with AuditSegmentStore(config) as final:
        assert [record.record_id for record in final.records] == [
            "aud_1",
            "aud_2",
            "aud_3",
            "aud_4",
        ]


def test_retention_marker_precedes_whole_segment_retirement(tmp_path: Path) -> None:
    config = _config(tmp_path, max_records=3)
    with AuditSegmentStore(config) as store:
        log = AuditLog(
            timestamp_factory=_timestamp,
            record_sink=store.append,
            max_records=3,
            max_bytes=16_384,
        )
        for index in range(1, 5):
            log.append(_entry(index))
        assert [record.event for record in store.records] == [
            "operation.invoke",
            "operation.invoke",
            "replay.marker",
        ]
        assert [record.record_id for record in store.records] == [
            "aud_3",
            "aud_4",
            "aud_5",
        ]

    with AuditSegmentStore(config) as recovered:
        assert recovered.count == 3
        assert recovered.records[-1].status == "retention-evicted"


def test_recovery_rejects_tampering_and_concurrent_writer(tmp_path: Path) -> None:
    config = _config(tmp_path)
    store = AuditSegmentStore(config)
    with pytest.raises(AuditStorageError, match="owned"):
        AuditSegmentStore(config)
    log = AuditLog(
        timestamp_factory=_timestamp,
        record_sink=store.append,
        max_records=10,
        max_bytes=16_384,
    )
    log.append(_entry(1))
    store.close()

    path = next((tmp_path / "audit").glob("seg_*.jsonl"))
    payload = path.read_text(encoding="utf-8")
    path.write_text(payload.replace('"trace-1"', '"trace-x"'), encoding="utf-8")
    with pytest.raises(AuditStorageError, match="digest mismatch"):
        AuditSegmentStore(config)


def test_store_requires_a_non_empty_record_tuple(tmp_path: Path) -> None:
    with AuditSegmentStore(_config(tmp_path)) as store:
        with pytest.raises(TypeError, match="non-empty"):
            store.append(())
        with pytest.raises(TypeError, match="record tuple"):
            store.append((object(),))  # type: ignore[arg-type]

    with pytest.raises(AuditStorageError, match="closed"):
        store.append((AuditRecord.from_json(AuditLog(timestamp_factory=_timestamp).append(_entry(1)).to_json()),))
