"""Bounded, redacted ``avui.audit/v1`` protocol audit records."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import re
from threading import RLock
from typing import Final, cast

from avui.core import canonicalize_address
from avui.core.persistence import JsonValue, exact_json_value
from avui.data.redaction import RedactionPolicy, Redactor
from avui.errors import ProtocolError

AUDIT_SCHEMA: Final = "avui.audit/v1"
DEFAULT_MAX_AUDIT_RECORDS: Final = 10_000
DEFAULT_MAX_AUDIT_BYTES: Final = 32 * 1024 * 1024
MIN_MAX_AUDIT_BYTES: Final = 4_096

_EVENTS: Final = frozenset(
    {
        "session.connecting",
        "session.authenticated",
        "session.active",
        "session.paused",
        "session.resumed",
        "session.quarantined",
        "session.disconnected",
        "session.rejected",
        "capability.check",
        "approval.requested",
        "approval.presented",
        "approval.decided",
        "approval.timed_out",
        "approval.withdrawn",
        "operation.invoke",
        "operation.result",
        "data.export",
        "input.inject",
        "snapshot.capture",
        "snapshot.restore",
        "lifecycle.control",
        "replay.marker",
        "config.reload",
    }
)
_ADAPTERS: Final = frozenset({"mcp", "ahp", "host"})
_CAPABILITY_RESULTS: Final = frozenset({"granted", "denied", "consent-required"})
_TIMESTAMP = re.compile(
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,9})?Z$"
)
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")


class AuditError(ProtocolError):
    """An audit declaration or bounded-retention operation is invalid."""


def _text(
    value: object,
    field: str,
    maximum: int,
    *,
    empty: bool = False,
) -> str:
    if not isinstance(value, str) or (not empty and not value):
        raise AuditError(f"audit {field} must be bounded text")
    try:
        encoded = value.encode("utf-8")
    except UnicodeError as error:
        raise AuditError(f"audit {field} must be valid Unicode") from error
    if b"\0" in encoded or len(encoded) > maximum:
        raise AuditError(f"audit {field} must be bounded text")
    return value


def _optional_text(value: object, field: str, maximum: int) -> str | None:
    if value is None:
        return None
    return _text(value, field, maximum)


def _exact_object(
    value: object,
    keys: frozenset[str],
    field: str,
) -> dict[str, object]:
    if not isinstance(value, dict) or frozenset(value) != keys:
        raise AuditError(f"audit {field} has an invalid object shape")
    return cast(dict[str, object], value)


def _default_timestamp() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _canonical_bytes(value: JsonValue) -> bytes:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def _digest(value: JsonValue) -> str:
    return "sha256:" + hashlib.sha256(_canonical_bytes(value)).hexdigest()


def _diff_paths(raw: JsonValue, redacted: JsonValue, path: str = "") -> list[str]:
    if raw == redacted:
        return []
    if (
        isinstance(raw, dict)
        and isinstance(redacted, dict)
        and raw.keys() == redacted.keys()
    ):
        output: list[str] = []
        for key in sorted(raw):
            child = f"{path}.{key}" if path else key
            output.extend(_diff_paths(raw[key], redacted[key], child))
        return output
    if (
        isinstance(raw, list)
        and isinstance(redacted, list)
        and len(raw) == len(redacted)
    ):
        output = []
        for index, item in enumerate(raw):
            child = f"{path}[{index}]" if path else f"[{index}]"
            output.extend(_diff_paths(item, redacted[index], child))
        return output
    return [path or "payload"]


@dataclass(frozen=True, slots=True)
class AuditClientIdentity:
    name: str
    version: str
    transport: str
    origin: str

    def __post_init__(self) -> None:
        _text(self.name, "client name", 256)
        _text(self.version, "client version", 128, empty=True)
        _text(self.transport, "client transport", 128)
        _text(self.origin, "client origin", 256)

    def to_json(self) -> dict[str, str]:
        return {
            "name": self.name,
            "version": self.version,
            "transport": self.transport,
            "origin": self.origin,
        }


INTERNAL_AUDIT_IDENTITY: Final = AuditClientIdentity(
    "avui",
    "",
    "internal",
    "local",
)


@dataclass(frozen=True, slots=True)
class AuditCorrelation:
    transcript_block_id: str | None = None
    tool_call_id: str | None = None

    def __post_init__(self) -> None:
        _optional_text(self.transcript_block_id, "transcript block id", 256)
        _optional_text(self.tool_call_id, "tool call id", 256)

    def to_json(self) -> dict[str, str | None]:
        return {
            "transcriptBlockId": self.transcript_block_id,
            "toolCallId": self.tool_call_id,
        }


@dataclass(frozen=True, slots=True)
class AuditCapabilityCheck:
    grant: str
    result: str

    def __post_init__(self) -> None:
        _text(self.grant, "capability grant", 256)
        if self.result not in _CAPABILITY_RESULTS:
            raise AuditError("audit capability result is unknown")

    def to_json(self) -> dict[str, str]:
        return {"grant": self.grant, "result": self.result}


@dataclass(frozen=True, slots=True)
class AuditEntry:
    session_id: str
    adapter: str
    client_identity: AuditClientIdentity
    trace_id: str
    event: str
    status: str
    payload: JsonValue = None
    operation: str | None = None
    target: str | None = None
    capability_check: AuditCapabilityCheck | None = None
    approval_ref: str | None = None
    error_code: str | None = None
    correlation: AuditCorrelation = AuditCorrelation()
    redacted_payload: JsonValue | None = None

    def __post_init__(self) -> None:
        _text(self.session_id, "session id", 256)
        if self.adapter not in _ADAPTERS:
            raise AuditError("audit adapter is unknown")
        if not isinstance(self.client_identity, AuditClientIdentity):
            raise TypeError("audit client identity has the wrong type")
        _text(self.trace_id, "trace id", 256)
        if self.event not in _EVENTS:
            raise AuditError("audit event is unknown")
        _text(self.status, "outcome status", 256)
        _optional_text(self.operation, "operation", 128)
        _optional_text(self.target, "target", 4_096)
        _optional_text(self.approval_ref, "approval reference", 4_096)
        _optional_text(self.error_code, "error code", 256)
        if self.capability_check is not None and not isinstance(
            self.capability_check, AuditCapabilityCheck
        ):
            raise TypeError("audit capability check has the wrong type")
        if not isinstance(self.correlation, AuditCorrelation):
            raise TypeError("audit correlation has the wrong type")
        for address, field in (
            (self.target, "target"),
            (self.approval_ref, "approval reference"),
        ):
            if address is not None and (
                not address.startswith("avui://app/")
                or canonicalize_address(address) != address
            ):
                raise AuditError(f"audit {field} must be a canonical address")
        payload = exact_json_value(self.payload, context="audit payload")
        object.__setattr__(self, "payload", deepcopy(payload))
        if self.redacted_payload is not None:
            redacted = exact_json_value(
                self.redacted_payload, context="audit redacted payload"
            )
            object.__setattr__(self, "redacted_payload", deepcopy(redacted))


@dataclass(frozen=True, slots=True)
class AuditRecord:
    record_id: str
    timestamp: str
    sequence: int
    session_id: str
    adapter: str
    client_identity: AuditClientIdentity
    trace_id: str
    correlation: AuditCorrelation
    event: str
    operation: str | None
    target: str | None
    capability_check: AuditCapabilityCheck | None
    approval_ref: str | None
    status: str
    error_code: str | None
    redaction_fields: tuple[str, ...]
    redaction_policy: str
    payload_digest: str

    def __post_init__(self) -> None:
        _text(self.record_id, "record id", 256)
        if not isinstance(self.timestamp, str) or not _TIMESTAMP.fullmatch(
            self.timestamp
        ):
            raise AuditError("audit timestamp must be an RFC3339 UTC value")
        if type(self.sequence) is not int or not 1 <= self.sequence <= 2**64 - 1:
            raise AuditError("audit sequence must be a positive uint64")
        _text(self.session_id, "session id", 256)
        if self.adapter not in _ADAPTERS:
            raise AuditError("audit adapter is unknown")
        if not isinstance(self.client_identity, AuditClientIdentity):
            raise TypeError("audit client identity has the wrong type")
        _text(self.trace_id, "trace id", 256)
        if not isinstance(self.correlation, AuditCorrelation):
            raise TypeError("audit correlation has the wrong type")
        if self.event not in _EVENTS:
            raise AuditError("audit event is unknown")
        _optional_text(self.operation, "operation", 128)
        _optional_text(self.target, "target", 4_096)
        _optional_text(self.approval_ref, "approval reference", 4_096)
        if self.capability_check is not None and not isinstance(
            self.capability_check, AuditCapabilityCheck
        ):
            raise TypeError("audit capability check has the wrong type")
        _text(self.status, "outcome status", 256)
        _optional_text(self.error_code, "error code", 256)
        if (
            not isinstance(self.redaction_fields, tuple)
            or len(self.redaction_fields) > 1_024
            or len(set(self.redaction_fields)) != len(self.redaction_fields)
        ):
            raise AuditError("audit redaction fields must be bounded and unique")
        for field in self.redaction_fields:
            _text(field, "redaction field", 4_096)
        _text(self.redaction_policy, "redaction policy", 256)
        if not isinstance(self.payload_digest, str) or not _DIGEST.fullmatch(
            self.payload_digest
        ):
            raise AuditError("audit payload digest must be a SHA-256 commitment")
        for address, field in (
            (self.target, "target"),
            (self.approval_ref, "approval reference"),
        ):
            if address is not None and (
                not address.startswith("avui://app/")
                or canonicalize_address(address) != address
            ):
                raise AuditError(f"audit {field} must be a canonical address")

    def to_json(self) -> dict[str, object]:
        return {
            "$schema": AUDIT_SCHEMA,
            "recordId": self.record_id,
            "timestamp": self.timestamp,
            "sequence": self.sequence,
            "sessionId": self.session_id,
            "adapter": self.adapter,
            "clientIdentity": self.client_identity.to_json(),
            "traceId": self.trace_id,
            "correlation": self.correlation.to_json(),
            "event": self.event,
            "operation": self.operation,
            "target": self.target,
            "capabilityCheck": (
                None
                if self.capability_check is None
                else self.capability_check.to_json()
            ),
            "approvalRef": self.approval_ref,
            "outcome": {"status": self.status, "errorCode": self.error_code},
            "redaction": {
                "applied": bool(self.redaction_fields),
                "fields": list(self.redaction_fields),
                "policy": self.redaction_policy,
            },
            "payloadDigest": self.payload_digest,
        }

    @classmethod
    def from_json(cls, value: object) -> AuditRecord:
        document = _exact_object(
            value,
            frozenset(
                {
                    "$schema",
                    "recordId",
                    "timestamp",
                    "sequence",
                    "sessionId",
                    "adapter",
                    "clientIdentity",
                    "traceId",
                    "correlation",
                    "event",
                    "operation",
                    "target",
                    "capabilityCheck",
                    "approvalRef",
                    "outcome",
                    "redaction",
                    "payloadDigest",
                }
            ),
            "record",
        )
        if document["$schema"] != AUDIT_SCHEMA:
            raise AuditError("audit record schema is unknown")
        identity = _exact_object(
            document["clientIdentity"],
            frozenset({"name", "version", "transport", "origin"}),
            "client identity",
        )
        correlation = _exact_object(
            document["correlation"],
            frozenset({"transcriptBlockId", "toolCallId"}),
            "correlation",
        )
        outcome = _exact_object(
            document["outcome"],
            frozenset({"status", "errorCode"}),
            "outcome",
        )
        redaction = _exact_object(
            document["redaction"],
            frozenset({"applied", "fields", "policy"}),
            "redaction",
        )
        capability_value = document["capabilityCheck"]
        capability: AuditCapabilityCheck | None
        if capability_value is None:
            capability = None
        else:
            selected_capability = _exact_object(
                capability_value,
                frozenset({"grant", "result"}),
                "capability check",
            )
            capability = AuditCapabilityCheck(
                _text(selected_capability["grant"], "capability grant", 256),
                _text(selected_capability["result"], "capability result", 32),
            )
        fields = redaction["fields"]
        if not isinstance(fields, list):
            raise AuditError("audit redaction fields must be an array")
        record = cls(
            _text(document["recordId"], "record id", 256),
            _text(document["timestamp"], "timestamp", 40),
            cast(int, document["sequence"]),
            _text(document["sessionId"], "session id", 256),
            _text(document["adapter"], "adapter", 16),
            AuditClientIdentity(
                _text(identity["name"], "client name", 256),
                _text(identity["version"], "client version", 128, empty=True),
                _text(identity["transport"], "client transport", 128),
                _text(identity["origin"], "client origin", 256),
            ),
            _text(document["traceId"], "trace id", 256),
            AuditCorrelation(
                _optional_text(
                    correlation["transcriptBlockId"],
                    "transcript block id",
                    256,
                ),
                _optional_text(correlation["toolCallId"], "tool call id", 256),
            ),
            _text(document["event"], "event", 64),
            _optional_text(document["operation"], "operation", 128),
            _optional_text(document["target"], "target", 4_096),
            capability,
            _optional_text(document["approvalRef"], "approval reference", 4_096),
            _text(outcome["status"], "outcome status", 256),
            _optional_text(outcome["errorCode"], "error code", 256),
            tuple(_text(field, "redaction field", 4_096) for field in fields),
            _text(redaction["policy"], "redaction policy", 256),
            _text(document["payloadDigest"], "payload digest", 71),
        )
        applied = redaction["applied"]
        if type(applied) is not bool or applied is not bool(record.redaction_fields):
            raise AuditError(
                "audit redaction applied flag does not match its field set"
            )
        return record


TimestampFactory = Callable[[], str]
AuditRecordSink = Callable[[tuple[AuditRecord, ...]], None]


class AuditLog:
    """Writer-owned bounded audit tail with explicit retention markers."""

    def __init__(
        self,
        *,
        redaction_policy: RedactionPolicy | None = None,
        timestamp_factory: TimestampFactory | None = None,
        initial_records: tuple[AuditRecord, ...] = (),
        record_sink: AuditRecordSink | None = None,
        max_records: int = DEFAULT_MAX_AUDIT_RECORDS,
        max_bytes: int = DEFAULT_MAX_AUDIT_BYTES,
    ) -> None:
        if (
            type(max_records) is not int
            or not 2 <= max_records <= DEFAULT_MAX_AUDIT_RECORDS
        ):
            raise AuditError("audit record bound is invalid")
        if (
            type(max_bytes) is not int
            or not MIN_MAX_AUDIT_BYTES <= max_bytes <= DEFAULT_MAX_AUDIT_BYTES
        ):
            raise AuditError("audit byte bound is invalid")
        selected_factory = timestamp_factory or _default_timestamp
        if not callable(selected_factory):
            raise TypeError("audit timestamp factory must be callable")
        if not isinstance(initial_records, tuple) or not all(
            isinstance(record, AuditRecord) for record in initial_records
        ):
            raise TypeError("audit initial records must be an AuditRecord tuple")
        if record_sink is not None and not callable(record_sink):
            raise TypeError("audit record sink must be callable")
        self._redactor = Redactor(redaction_policy)
        self._timestamp_factory = selected_factory
        self._record_sink = record_sink
        self._max_records = max_records
        self._max_bytes = max_bytes
        self._records: list[tuple[AuditRecord, int]] = []
        self._bytes = 0
        self._next_record = 0
        self._sequences: dict[str, int] = {}
        self._closed = False
        self._lock = RLock()
        record_ids: set[str] = set()
        for record in initial_records:
            if record.record_id in record_ids:
                raise AuditError("audit initial record ids must be unique")
            record_ids.add(record.record_id)
            previous = self._sequences.get(record.session_id, 0)
            if record.sequence <= previous:
                raise AuditError("audit initial per-session sequences must increase")
            self._sequences[record.session_id] = record.sequence
            suffix = record.record_id.removeprefix("aud_")
            if suffix != record.record_id and suffix.isascii() and suffix.isdigit():
                self._next_record = max(self._next_record, int(suffix))
            size = len(_canonical_bytes(cast(JsonValue, record.to_json())))
            if (
                len(self._records) + 1 > self._max_records
                or self._bytes + size > self._max_bytes
            ):
                raise AuditError(
                    "audit initial records exceed the configured retention bound"
                )
            self._records.append((record, size))
            self._bytes += size
        self._next_record = max(self._next_record, len(self._records))

    @property
    def count(self) -> int:
        with self._lock:
            return len(self._records)

    @property
    def retained_bytes(self) -> int:
        with self._lock:
            return self._bytes

    @property
    def records(self) -> tuple[AuditRecord, ...]:
        with self._lock:
            return tuple(record for record, _size in self._records)

    def tail(self, count: int = 100) -> tuple[AuditRecord, ...]:
        with self._lock:
            if type(count) is not int or not 0 <= count <= self._max_records:
                raise AuditError("audit tail count is invalid")
            if count == 0:
                return ()
            return tuple(record for record, _size in self._records[-count:])

    def _safe_text(self, value: str, path: str, fields: list[str]) -> str:
        output = self._redactor.redact_explicit_text(value)
        if output != value:
            fields.append(path)
        return output

    def _build(self, entry: AuditEntry) -> tuple[AuditRecord, int]:
        timestamp = self._timestamp_factory()
        if not isinstance(timestamp, str) or not _TIMESTAMP.fullmatch(timestamp):
            raise AuditError("audit timestamp factory returned a non-RFC3339 value")
        raw_payload = deepcopy(entry.payload)
        redacted_payload = self._redactor.redact(
            deepcopy(
                raw_payload
                if entry.redacted_payload is None
                else entry.redacted_payload
            )
        )
        fields = _diff_paths(raw_payload, redacted_payload)
        self._next_record += 1
        sequence = self._sequences.get(entry.session_id, 0) + 1
        self._sequences[entry.session_id] = sequence
        identity = AuditClientIdentity(
            self._safe_text(entry.client_identity.name, "clientIdentity.name", fields),
            self._safe_text(
                entry.client_identity.version,
                "clientIdentity.version",
                fields,
            ),
            self._safe_text(
                entry.client_identity.transport,
                "clientIdentity.transport",
                fields,
            ),
            self._safe_text(
                entry.client_identity.origin,
                "clientIdentity.origin",
                fields,
            ),
        )
        session_id = self._safe_text(entry.session_id, "sessionId", fields)
        trace_id = self._safe_text(entry.trace_id, "traceId", fields)
        transcript_block_id = (
            None
            if entry.correlation.transcript_block_id is None
            else self._safe_text(
                entry.correlation.transcript_block_id,
                "correlation.transcriptBlockId",
                fields,
            )
        )
        tool_call_id = (
            None
            if entry.correlation.tool_call_id is None
            else self._safe_text(
                entry.correlation.tool_call_id,
                "correlation.toolCallId",
                fields,
            )
        )
        operation = (
            None
            if entry.operation is None
            else self._safe_text(entry.operation, "operation", fields)
        )
        target = (
            None
            if entry.target is None
            else self._safe_text(entry.target, "target", fields)
        )
        approval_ref = (
            None
            if entry.approval_ref is None
            else self._safe_text(entry.approval_ref, "approvalRef", fields)
        )
        status = self._safe_text(entry.status, "outcome.status", fields)
        error_code = (
            None
            if entry.error_code is None
            else self._safe_text(entry.error_code, "outcome.errorCode", fields)
        )
        selected_fields = tuple(sorted(set(fields)))
        if len(selected_fields) > 1_024:
            selected_fields = ("payload",)
        record = AuditRecord(
            f"aud_{self._next_record}",
            timestamp,
            sequence,
            session_id,
            entry.adapter,
            identity,
            trace_id,
            AuditCorrelation(transcript_block_id, tool_call_id),
            entry.event,
            operation,
            target,
            entry.capability_check,
            approval_ref,
            status,
            error_code,
            selected_fields,
            "default-redact",
            _digest(raw_payload),
        )
        size = len(_canonical_bytes(cast(JsonValue, record.to_json())))
        if size > self._max_bytes:
            raise AuditError("audit record exceeds the byte bound")
        return record, size

    def append(self, entry: AuditEntry) -> AuditRecord:
        with self._lock:
            return self._append(entry)

    def _append(self, entry: AuditEntry) -> AuditRecord:
        if self._closed:
            raise AuditError("audit log is closed")
        if not isinstance(entry, AuditEntry):
            raise TypeError("audit append requires an AuditEntry")
        record, size = self._build(entry)
        overflow = (
            len(self._records) + 1 > self._max_records
            or self._bytes + size > self._max_bytes
        )
        marker: tuple[AuditRecord, int] | None = None
        eviction_count = 0
        retained_after_eviction = self._bytes
        if overflow:
            marker = self._build(
                AuditEntry(
                    "internal",
                    "host",
                    INTERNAL_AUDIT_IDENTITY,
                    f"audit-retention:{self._next_record}",
                    "replay.marker",
                    "retention-evicted",
                    {"retention": "evicted"},
                    operation="audit.retention",
                )
            )
            while eviction_count < len(self._records) and (
                len(self._records) - eviction_count + 2 > self._max_records
                or retained_after_eviction + size + marker[1] > self._max_bytes
            ):
                retained_after_eviction -= self._records[eviction_count][1]
                eviction_count += 1
            if (
                len(self._records) - eviction_count + 2 > self._max_records
                or retained_after_eviction + size + marker[1] > self._max_bytes
            ):
                raise AuditError("audit record and retention marker exceed the bound")
        if self._record_sink is not None:
            self._record_sink((record,) if marker is None else (record, marker[0]))
        if eviction_count:
            self._records[:eviction_count] = []
            self._bytes = retained_after_eviction
        self._records.append((record, size))
        self._bytes += size
        if marker is not None:
            self._records.append(marker)
            self._bytes += marker[1]
        return record

    def close(self) -> None:
        with self._lock:
            self._closed = True


__all__ = [
    "AUDIT_SCHEMA",
    "DEFAULT_MAX_AUDIT_BYTES",
    "DEFAULT_MAX_AUDIT_RECORDS",
    "INTERNAL_AUDIT_IDENTITY",
    "AuditCapabilityCheck",
    "AuditClientIdentity",
    "AuditCorrelation",
    "AuditEntry",
    "AuditError",
    "AuditLog",
    "AuditRecord",
]
