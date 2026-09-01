"""Schema 11.2 bounded audit record tests."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
import pytest

from avui.control import (
    AuditCapabilityCheck,
    AuditClientIdentity,
    AuditCorrelation,
    AuditEntry,
    AuditError,
    AuditLog,
    AuditRecord,
)
from avui.data import RedactionPolicy

ROOT = Path(__file__).resolve().parents[2]


def _timestamp() -> str:
    return "2026-09-01T10:14:03.512Z"


def _identity(name: str = "orchestrator-cli") -> AuditClientIdentity:
    return AuditClientIdentity(name, "0.4", "stdio", "same-user")


def _entry(index: int, *, session_id: str = "ses-1") -> AuditEntry:
    return AuditEntry(
        session_id,
        "mcp",
        _identity(),
        f"trace-{index}",
        "operation.invoke",
        "pending",
        {"arguments": {"value": index}},
        operation="get",
        target="avui://app/demo/model/items",
        correlation=AuditCorrelation(tool_call_id=f"tool-{index}"),
    )


def test_schema_record_redaction_digest_and_sequence_are_exact() -> None:
    published = (ROOT / "schemas/avui.audit.v1.schema.json").read_text(
        encoding="utf-8"
    )
    packaged = (ROOT / "python/avui/schemas/avui.audit.v1.schema.json").read_text(
        encoding="utf-8"
    )
    assert packaged == published
    schema = json.loads(published)
    Draft202012Validator.check_schema(schema)

    payload = {
        "arguments": {
            "password": "do-not-store",
            "text": "prefix exact-secret suffix",
        }
    }
    log = AuditLog(
        redaction_policy=RedactionPolicy(secret_values=("exact-secret",)),
        timestamp_factory=_timestamp,
    )
    first = log.append(
        AuditEntry(
            "ses-1",
            "mcp",
            _identity(),
            "trace-1",
            "capability.check",
            "granted",
            payload,
            operation="command.invoke",
            target="avui://app/demo/model/items",
            capability_check=AuditCapabilityCheck("provider.exec", "granted"),
            correlation=AuditCorrelation("block-1", "tool-1"),
        )
    )
    second = log.append(_entry(2))
    other = log.append(_entry(3, session_id="ses-2"))

    assert (first.sequence, second.sequence, other.sequence) == (1, 2, 1)
    document = first.to_json()
    Draft202012Validator(schema).validate(document)
    encoded = json.dumps(document, ensure_ascii=False, sort_keys=True)
    assert "do-not-store" not in encoded
    assert "exact-secret" not in encoded
    assert document["redaction"] == {
        "applied": True,
        "fields": ["arguments.password", "arguments.text"],
        "policy": "default-redact",
    }
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    assert document["payloadDigest"] == (
        "sha256:" + hashlib.sha256(canonical).hexdigest()
    )
    assert document["correlation"] == {
        "transcriptBlockId": "block-1",
        "toolCallId": "tool-1",
    }


def test_retention_is_bounded_and_never_evicts_silently() -> None:
    log = AuditLog(
        timestamp_factory=_timestamp,
        max_records=3,
        max_bytes=16_384,
    )
    for index in range(1, 5):
        log.append(_entry(index))
    assert log.count == 3
    assert log.retained_bytes <= 16_384
    records = log.records
    assert records[-1].event == "replay.marker"
    assert records[-1].status == "retention-evicted"
    assert [record.sequence for record in records if record.session_id == "ses-1"] == [
        3,
        4,
    ]
    assert log.tail(1) == (records[-1],)

    log.close()
    with pytest.raises(AuditError, match="closed"):
        log.append(_entry(5))


def test_audit_contract_rejects_unknown_events_and_unbounded_configuration() -> None:
    with pytest.raises(AuditError, match="event"):
        AuditEntry(
            "internal",
            "host",
            _identity("avui"),
            "trace",
            "audit.unknown",
            "failed",
        )
    with pytest.raises(AuditError, match="record bound"):
        AuditLog(max_records=1)
    with pytest.raises(AuditError, match="byte bound"):
        AuditLog(max_bytes=1024)
    with pytest.raises(AuditError, match="record bound"):
        AuditLog(max_records=10_001)
    with pytest.raises(AuditError, match="byte bound"):
        AuditLog(max_bytes=32 * 1024 * 1024 + 1)


def test_json_round_trip_and_recovered_state_continue_identity_and_sequence() -> None:
    first = AuditLog(timestamp_factory=_timestamp)
    original = first.append(_entry(1))
    decoded = AuditRecord.from_json(original.to_json())
    assert decoded == original

    batches: list[tuple[AuditRecord, ...]] = []
    recovered = AuditLog(
        timestamp_factory=_timestamp,
        initial_records=(decoded,),
        record_sink=batches.append,
    )
    next_record = recovered.append(_entry(2))
    assert (next_record.record_id, next_record.sequence) == ("aud_2", 2)
    assert batches == [(next_record,)]


def test_sink_receives_retention_record_and_marker_as_one_batch() -> None:
    batches: list[tuple[AuditRecord, ...]] = []
    log = AuditLog(
        timestamp_factory=_timestamp,
        max_records=3,
        max_bytes=16_384,
        record_sink=batches.append,
    )
    for index in range(1, 5):
        log.append(_entry(index))
    assert len(batches) == 4
    assert [record.event for record in batches[-1]] == [
        "operation.invoke",
        "replay.marker",
    ]


def test_failed_sink_does_not_evict_retained_records() -> None:
    fail_sink = False

    def sink(_records: tuple[AuditRecord, ...]) -> None:
        if fail_sink:
            raise RuntimeError("durable sink failed")

    log = AuditLog(
        timestamp_factory=_timestamp,
        max_records=3,
        max_bytes=16_384,
        record_sink=sink,
    )
    for index in range(1, 4):
        log.append(_entry(index))
    retained = log.records
    fail_sink = True
    with pytest.raises(RuntimeError, match="durable sink"):
        log.append(_entry(4))
    assert log.records == retained


def test_concurrent_producers_receive_one_ordered_sequence() -> None:
    log = AuditLog(timestamp_factory=_timestamp)
    entries = tuple(
        _entry(index, session_id="parallel")
        for index in range(8 * 32)
    )
    with ThreadPoolExecutor(max_workers=8) as executor:
        tuple(executor.map(log.append, entries))

    records = log.records
    assert len(records) == len(entries)
    assert sorted(record.sequence for record in records) == list(
        range(1, len(entries) + 1)
    )
