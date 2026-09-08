"""Per-session protocol recording and safe headless replay.

(AVUI-CTL-025, AVUI-SER-025/026; file 10 §11.8.2 capture set.)

This module owns the ``avui.protocol-record/v1`` document: the per-session
``protocol`` section that recording hosts embed into the application
recording envelope. It captures the ordered control-envelope stream (requests
and results), optional protocol activity metadata (MCP tool-call / pagination
annotations, AHP channel markers), approval requests and decisions, and AHP
snapshots, authoritative actions, and reconciliation outcomes.

Recording discipline mirrors Schema 11.2: every payload passes the shared
redaction pipeline *before* retention, each entry's ``payloadDigest`` commits
to the pre-redaction payload, the document carries a whole-artifact sha256
integrity digest, and capture is byte-bounded with an explicit truncation
marker. Replay reconstructs the session headlessly through the ordinary
neutral adapter paths (the caller wires the C1 seam's submit/drain/approval
entry points as :class:`ReplayHooks`), preserves ordering exactly, resolves
approvals from the recording instead of prompting, and replays S3-critical
operations as verified stubs unless the caller passes the explicit
``allow_live_destructive`` opt-in — which is recorded in the replay metadata
(AVUI-SER-026).

This module is deliberately neutral: it never imports the optional MCP/AHP
adapter packages. AHP state reconstruction folds recorded snapshot/action
documents through an injected reducer so a minimal install stays free of
adapter dependencies.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Final, NoReturn, cast

from avui.core import AddressError, canonicalize_address, parse_address
from avui.core.persistence import JsonValue, exact_json_value
from avui.data.redaction import RedactionPolicy, Redactor
from avui.errors import ProtocolError

from .approval import ApprovalRecord, ApprovalScope, ApprovalState, ApprovalVerdict
from .dispatcher import ControlOutcome
from .envelope import ControlEnvelope
from .operation_catalog import SideEffectLevel, operation_catalog
from .session import ClientIdentity, SessionAdapter

PROTOCOL_RECORD_SCHEMA: Final = "avui.protocol-record/v1"
PROTOCOL_REPLAY_SCHEMA: Final = "avui.protocol-replay/v1"
DEFAULT_MAX_RECORD_BYTES: Final = 64 * 1024 * 1024
MINIMUM_MAX_RECORD_BYTES: Final = 4 * 1024
ABSOLUTE_MAX_RECORD_BYTES: Final = 256 * 1024 * 1024

REPLAY_VERIFIED: Final = "verified"
REPLAY_DIVERGED: Final = "diverged"
REPLAY_INVALID: Final = "invalid-recording"

AHP_RECONCILIATION_OUTCOMES: Final = ("accepted", "duplicate", "stale", "rejected")
_DIGEST: Final = re.compile(r"^sha256:[0-9a-f]{64}$")
_STREAM_NAMES: Final = ("envelopes", "approvals", "ahp")
_MAX_TEXT: Final = 4_096


class ProtocolRecordingError(ProtocolError):
    """A protocol recording is malformed, corrupt, unsafe, or unreplayable."""

    default_code = "control.protocol_recording"


def _fail(message: str) -> NoReturn:
    raise ProtocolRecordingError(message)


def _canonical_bytes(value: object) -> bytes:
    try:
        return json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as error:
        raise ProtocolRecordingError(
            "protocol recording content must be exact finite JSON"
        ) from error


def _payload_digest(payload: object) -> str:
    return f"sha256:{sha256(_canonical_bytes(payload)).hexdigest()}"


def _text(value: object, name: str, *, empty: bool = False) -> str:
    if (
        not isinstance(value, str)
        or (not value and not empty)
        or "\x00" in value
        or len(value.encode("utf-8")) > _MAX_TEXT
    ):
        _fail(f"protocol recording {name} must be bounded text")
    return value


def _object(value: object, name: str) -> dict[str, object]:
    if type(value) is not dict or any(not isinstance(key, str) for key in value):
        _fail(f"protocol recording {name} must be an object")
    return cast(dict[str, object], value)


def _exact_keys(value: Mapping[str, object], expected: set[str], name: str) -> None:
    if set(value) != expected:
        _fail(f"protocol recording {name} has unknown or missing fields")


def _unsigned(value: object, name: str) -> int:
    if type(value) is not int or not 0 <= value <= 2**64 - 1:
        _fail(f"protocol recording {name} must be an unsigned integer")
    return value


def _digest_document(document: Mapping[str, object]) -> str:
    selected = dict(document)
    selected.pop("integrity", None)
    return _payload_digest(selected)


def _redacted_paths(raw: object, redacted: object, prefix: str = "") -> list[str]:
    """Paths whose values the redaction pipeline masked (Schema 11.2 fields)."""

    if isinstance(raw, dict) and isinstance(redacted, dict):
        paths: list[str] = []
        for key in raw:
            if key not in redacted:
                paths.append(f"{prefix}{key}")
                continue
            paths.extend(_redacted_paths(raw[key], redacted[key], f"{prefix}{key}."))
        return paths
    if isinstance(raw, list) and isinstance(redacted, list):
        paths = []
        for index, item in enumerate(raw):
            if index < len(redacted):
                paths.extend(_redacted_paths(item, redacted[index], f"{prefix}{index}."))
        return paths
    if raw != redacted:
        return [prefix[:-1] if prefix.endswith(".") else prefix]
    return []


def _validated_redaction(value: object) -> tuple[str, ...]:
    section = _object(value, "redaction")
    _exact_keys(section, {"applied", "fields"}, "redaction")
    applied = section["applied"]
    if type(applied) is not bool:
        _fail("protocol recording redaction applied flag must be boolean")
    fields = section["fields"]
    if (
        not isinstance(fields, list)
        or any(not isinstance(field, str) for field in fields)
        or len(fields) > 1_024
    ):
        _fail("protocol recording redaction fields must be a bounded text list")
    if applied != bool(fields):
        _fail("protocol recording redaction fields are inconsistent")
    return tuple(cast(list[str], fields))


def _validated_digest(value: object) -> str:
    digest = _text(value, "payloadDigest")
    if _DIGEST.fullmatch(digest) is None:
        _fail("protocol recording payloadDigest is invalid")
    return digest


@dataclass(frozen=True, slots=True)
class EnvelopeRecord:
    """One ordered envelope-stream entry: a request or its terminal result."""

    sequence: int
    direction: str  # "request" | "result"
    payload: dict[str, JsonValue]
    protocol: dict[str, JsonValue] | None
    redaction_fields: tuple[str, ...]
    payload_digest: str


@dataclass(frozen=True, slots=True)
class ApprovalRecordEntry:
    """One recorded approval request and its resolution."""

    sequence: int
    approval_id: str
    operation: str
    target: str
    risk: str
    state: str
    verdict: str | None
    scope: str | None
    via: str | None
    arguments: dict[str, JsonValue]
    redaction_fields: tuple[str, ...]
    payload_digest: str


@dataclass(frozen=True, slots=True)
class AhpRecordEntry:
    """One AHP capture: a channel snapshot, an authoritative action, or a
    reconciliation outcome (accepted/duplicate/stale/rejected)."""

    sequence: int
    kind: str  # "snapshot" | "action" | "reconciliation"
    channel: str
    channel_sequence: int
    state: dict[str, JsonValue] | None
    action: dict[str, JsonValue] | None
    outcome: str | None
    trace_id: str | None
    redaction_fields: tuple[str, ...]
    payload_digest: str


@dataclass(frozen=True, slots=True)
class ProtocolRecordHeader:
    application: str
    adapter: SessionAdapter
    session_id: str
    client_identity: ClientIdentity
    negotiated_versions: tuple[str, ...]

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "application": self.application,
            "adapter": self.adapter.value,
            "sessionId": self.session_id,
            "clientIdentity": cast(JsonValue, self.client_identity.to_json()),
            "negotiatedVersions": list(self.negotiated_versions),
        }


@dataclass(frozen=True, slots=True)
class LoadedProtocolRecording:
    header: ProtocolRecordHeader
    envelopes: tuple[EnvelopeRecord, ...]
    approvals: tuple[ApprovalRecordEntry, ...]
    ahp: tuple[AhpRecordEntry, ...]
    truncated: bool
    redaction_applied: bool
    size_limit: int
    size_bytes: int
    integrity_digest: str
    path: Path | None = None


def _normalize_payload(value: object, name: str) -> dict[str, JsonValue]:
    to_json = getattr(value, "to_json", None)
    if callable(to_json):
        value = to_json()
    selected = exact_json_value(value, context=f"protocol recording {name}")
    if not isinstance(selected, dict):
        raise ProtocolRecordingError(
            f"protocol recording {name} must capture an object payload"
        )
    return selected


class ProtocolRecorder:
    """Capture one adapter session's protocol traffic under one size bound.

    Capture order defines the recorded order: every entry across all three
    streams takes the next per-session sequence number, and ``payloadDigest``
    commits to the canonical pre-redaction payload of the entry.
    """

    def __init__(
        self,
        *,
        application: str,
        adapter: SessionAdapter,
        session_id: str,
        client_identity: ClientIdentity,
        negotiated_versions: tuple[str, ...] = (),
        max_bytes: int = DEFAULT_MAX_RECORD_BYTES,
        redaction_policy: RedactionPolicy | None = None,
    ) -> None:
        if not isinstance(adapter, SessionAdapter):
            raise TypeError("protocol recording adapter must be a SessionAdapter")
        if not isinstance(client_identity, ClientIdentity):
            raise TypeError("protocol recording identity must be a ClientIdentity")
        try:
            parsed = parse_address(application)
            if canonicalize_address(application) != application or parsed.chain:
                raise ProtocolRecordingError(
                    "protocol recording application must be a canonical app address"
                )
        except (AddressError, TypeError) as error:
            if isinstance(error, ProtocolRecordingError):
                raise
            raise ProtocolRecordingError(
                "protocol recording application must be a canonical app address"
            ) from error
        _text(session_id, "session id")
        if not isinstance(negotiated_versions, tuple) or any(
            not isinstance(version, str)
            or not version
            or "\x00" in version
            or len(version) > 128
            for version in negotiated_versions
        ):
            raise ProtocolRecordingError(
                "protocol recording negotiated versions must be bounded text"
            )
        if type(max_bytes) is not int or not (
            MINIMUM_MAX_RECORD_BYTES <= max_bytes <= ABSOLUTE_MAX_RECORD_BYTES
        ):
            raise ValueError("protocol recording max_bytes is outside supported bounds")
        if redaction_policy is not None and not isinstance(
            redaction_policy, RedactionPolicy
        ):
            raise TypeError("protocol recording redaction must be a RedactionPolicy")
        self._redactor = Redactor(redaction_policy)
        self._header = ProtocolRecordHeader(
            application, adapter, session_id, client_identity, negotiated_versions
        )
        self._streams: dict[str, list[dict[str, JsonValue]]] = {
            name: [] for name in _STREAM_NAMES
        }
        self._max_bytes = max_bytes
        self._truncated = False
        self._finalized = False
        self._redaction_applied = False
        self._next_sequence = 0
        self._size_bytes = len(_canonical_bytes(self._document())) + 1
        if self._size_bytes > self._max_bytes:
            raise ProtocolRecordingError(
                "protocol recording size bound cannot hold its metadata"
            )

    @property
    def header(self) -> ProtocolRecordHeader:
        return self._header

    @property
    def truncated(self) -> bool:
        return self._truncated

    @property
    def redaction_applied(self) -> bool:
        return self._redaction_applied

    @property
    def size_bytes(self) -> int:
        return self._size_bytes

    def _capture(
        self,
        stream: str,
        payload: dict[str, JsonValue],
        build: Callable[[dict[str, JsonValue]], dict[str, JsonValue]],
    ) -> bool:
        """Redact ``payload``, then store the entry ``build`` projects from it.

        The digest commits to the pre-redaction payload; the stored entry
        carries only redacted values plus structural fields.
        """

        if self._finalized:
            raise ProtocolRecordingError(
                "cannot capture after protocol recording finalization"
            )
        if self._truncated:
            return False
        digest = _payload_digest(payload)
        redacted = cast(dict[str, JsonValue], self._redactor.redact(dict(payload)))
        paths = tuple(sorted(_redacted_paths(payload, redacted)))
        if paths:
            self._redaction_applied = True
        self._next_sequence += 1
        entry: dict[str, JsonValue] = {
            "sequence": self._next_sequence,
            **build(redacted),
            "redaction": {"applied": bool(paths), "fields": list(paths)},
            "payloadDigest": digest,
        }
        entries = self._streams[stream]
        delta = len(_canonical_bytes(entry)) + (1 if entries else 0)
        if self._size_bytes + delta > self._max_bytes:
            self._truncated = True
            return False
        entries.append(entry)
        self._size_bytes += delta
        return True

    def capture_request(
        self, envelope: ControlEnvelope, protocol: Mapping[str, object] | None = None
    ) -> bool:
        """Record one adapter-translated request envelope (pre-dispatch)."""

        if not isinstance(envelope, ControlEnvelope):
            raise TypeError("protocol recording requests capture ControlEnvelope")
        payload: dict[str, JsonValue] = {"envelope": cast(JsonValue, envelope.to_json())}
        if protocol is not None:
            payload["protocol"] = _normalize_payload(protocol, "protocol metadata")

        def build(redacted: dict[str, JsonValue]) -> dict[str, JsonValue]:
            entry: dict[str, JsonValue] = {
                "direction": "request",
                "payload": redacted["envelope"],
            }
            if "protocol" in redacted:
                entry["protocol"] = redacted["protocol"]
            return entry

        return self._capture("envelopes", payload, build)

    def capture_result(
        self, outcome: ControlOutcome, protocol: Mapping[str, object] | None = None
    ) -> bool:
        """Record the terminal outcome of one recorded request envelope."""

        if not isinstance(outcome, ControlOutcome):
            raise TypeError("protocol recording results capture ControlOutcome")
        payload: dict[str, JsonValue] = {"outcome": cast(JsonValue, outcome.to_json())}
        if protocol is not None:
            payload["protocol"] = _normalize_payload(protocol, "protocol metadata")

        def build(redacted: dict[str, JsonValue]) -> dict[str, JsonValue]:
            entry: dict[str, JsonValue] = {
                "direction": "result",
                "payload": redacted["outcome"],
            }
            if "protocol" in redacted:
                entry["protocol"] = redacted["protocol"]
            return entry

        return self._capture("envelopes", payload, build)

    def capture_approval(self, record: ApprovalRecord) -> bool:
        """Record one terminal approval request and its resolution (§11.7.2)."""

        if not isinstance(record, ApprovalRecord):
            raise TypeError("protocol recording approvals capture ApprovalRecord")
        if not record.terminal:
            raise ProtocolRecordingError(
                "protocol recording approvals capture terminal records only"
            )
        request = record.request
        payload: dict[str, JsonValue] = {
            "approvalId": request.identifier,
            "operation": request.operation,
            "target": request.target,
            "risk": request.risk.value,
            "state": record.state.value,
            "verdict": None if record.verdict is None else record.verdict.value,
            "scope": None if record.scope is None else record.scope.value,
            "via": None if record.via is None else record.via.value,
            "arguments": cast(dict[str, JsonValue], dict(request.arguments)),
        }

        def build(redacted: dict[str, JsonValue]) -> dict[str, JsonValue]:
            return {
                "approvalId": redacted["approvalId"],
                "operation": redacted["operation"],
                "target": redacted["target"],
                "risk": redacted["risk"],
                "state": redacted["state"],
                "verdict": redacted["verdict"],
                "scope": redacted["scope"],
                "via": redacted["via"],
                "arguments": redacted["arguments"],
            }

        return self._capture("approvals", payload, build)

    def capture_ahp_snapshot(self, snapshot: object) -> bool:
        """Record one AHP channel snapshot (``ChannelSnapshot`` or its JSON)."""

        payload = _normalize_payload(snapshot, "AHP snapshot")
        if (
            not isinstance(payload.get("channel"), str)
            or type(payload.get("sequence")) is not int
            or not isinstance(payload.get("state"), dict)
        ):
            raise ProtocolRecordingError(
                "protocol recording AHP snapshot payload is incomplete"
            )

        def build(redacted: dict[str, JsonValue]) -> dict[str, JsonValue]:
            return {
                "kind": "snapshot",
                "channel": redacted["channel"],
                "channelSequence": redacted["sequence"],
                "state": redacted["state"],
                "action": None,
                "outcome": None,
                "traceId": None,
            }

        return self._capture("ahp", payload, build)

    def capture_ahp_action(self, channel: str, accepted: object) -> bool:
        """Record one authoritative AHP action (``AcceptedAction`` or JSON)."""

        _text(channel, "AHP channel")
        payload = _normalize_payload(accepted, "AHP action")
        action = payload.get("action")
        if (
            type(payload.get("sequence")) is not int
            or not isinstance(action, dict)
            or not isinstance(action.get("origin"), dict)
            or not isinstance(action.get("kind"), str)
            or not isinstance(action.get("payload"), dict)
        ):
            raise ProtocolRecordingError(
                "protocol recording AHP action payload is incomplete"
            )

        def build(redacted: dict[str, JsonValue]) -> dict[str, JsonValue]:
            return {
                "kind": "action",
                "channel": channel,
                "channelSequence": redacted["sequence"],
                "state": None,
                "action": redacted["action"],
                "outcome": None,
                "traceId": None,
            }

        return self._capture("ahp", payload, build)

    def capture_ahp_reconciliation(
        self,
        channel: str,
        channel_sequence: int,
        outcome: str,
        trace_id: str,
    ) -> bool:
        """Record one AHP reconciliation outcome for a client submission."""

        _text(channel, "AHP channel")
        if type(channel_sequence) is not int or channel_sequence < 0:
            raise ProtocolRecordingError(
                "protocol recording AHP channel sequence must be unsigned"
            )
        if outcome not in AHP_RECONCILIATION_OUTCOMES:
            raise ProtocolRecordingError(
                "protocol recording AHP reconciliation outcome is unknown"
            )
        _text(trace_id, "AHP trace id")
        payload: dict[str, JsonValue] = {
            "channel": channel,
            "channelSequence": channel_sequence,
            "outcome": outcome,
            "traceId": trace_id,
        }

        def build(redacted: dict[str, JsonValue]) -> dict[str, JsonValue]:
            return {
                "kind": "reconciliation",
                "channel": redacted["channel"],
                "channelSequence": redacted["channelSequence"],
                "state": None,
                "action": None,
                "outcome": redacted["outcome"],
                "traceId": redacted["traceId"],
            }

        return self._capture("ahp", payload, build)

    def _document(self, *, digest: str | None = None) -> dict[str, object]:
        return {
            "$schema": PROTOCOL_RECORD_SCHEMA,
            "header": self._header.to_json(),
            "streams": {
                name: list(entries) for name, entries in self._streams.items()
            },
            "redaction": {
                "applied": self._redaction_applied,
                "policy": "default-redact",
            },
            "truncation": {
                "truncated": self._truncated,
                "reason": "size-limit" if self._truncated else None,
                "sizeLimit": self._max_bytes,
            },
            "integrity": {
                "algorithm": "sha256",
                "digest": digest or f"sha256:{'0' * 64}",
            },
        }

    def document(self) -> dict[str, object]:
        """The canonical recording document, integrity digest included."""

        skeleton = self._document()
        return self._document(digest=_digest_document(skeleton))

    def to_bytes(self) -> bytes:
        return _canonical_bytes(self.document()) + b"\n"

    def finalize(self, path: Path) -> LoadedProtocolRecording:
        """Atomically persist the recording (0600) and reload it verified."""

        if not isinstance(path, Path):
            raise TypeError("protocol recording path must be a Path")
        if self._finalized:
            raise ProtocolRecordingError("protocol recording was already finalized")
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        encoded = self.to_bytes()
        temporary_name: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                "wb",
                dir=path.parent,
                prefix=f".{path.name}.",
                suffix=".tmp",
                delete=False,
            ) as stream:
                temporary_name = stream.name
                if os.name != "nt":
                    os.fchmod(stream.fileno(), 0o600)
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_name, path)
            temporary_name = None
            if os.name != "nt":
                path.chmod(0o600)
        except OSError as error:
            raise ProtocolRecordingError(
                f"cannot write protocol recording: {error}"
            ) from error
        finally:
            if temporary_name is not None:
                try:
                    Path(temporary_name).unlink()
                except OSError:
                    pass
        self._finalized = True
        return load_protocol_recording(path, max_bytes=self._max_bytes)


# ---
# Decoding and validation.
# ---


def _decode_header(value: object) -> ProtocolRecordHeader:
    header = _object(value, "header")
    _exact_keys(
        header,
        {"application", "adapter", "sessionId", "clientIdentity", "negotiatedVersions"},
        "header",
    )
    application = _text(header["application"], "application")
    try:
        parsed = parse_address(application)
        if canonicalize_address(application) != application or parsed.chain:
            _fail("protocol recording application must be a canonical app address")
    except (AddressError, TypeError, ValueError) as error:
        raise ProtocolRecordingError(
            "protocol recording application must be a canonical app address"
        ) from error
    adapter = _text(header["adapter"], "adapter")
    try:
        selected_adapter = SessionAdapter(adapter)
    except ValueError as error:
        raise ProtocolRecordingError(
            "protocol recording adapter is unknown"
        ) from error
    identity = _object(header["clientIdentity"], "clientIdentity")
    _exact_keys(identity, {"name", "version", "transport", "origin"}, "clientIdentity")
    client_identity = ClientIdentity(
        _text(identity["name"], "client name"),
        _text(identity["version"], "client version"),
        _text(identity["transport"], "client transport"),
        _text(identity["origin"], "client origin"),
    )
    versions = header["negotiatedVersions"]
    if (
        not isinstance(versions, list)
        or any(
            not isinstance(version, str) or not version or "\x00" in version
            for version in versions
        )
        or len(versions) > 64
    ):
        _fail("protocol recording negotiated versions must be a bounded text list")
    return ProtocolRecordHeader(
        application,
        selected_adapter,
        _text(header["sessionId"], "session id"),
        client_identity,
        tuple(cast(list[str], versions)),
    )


def _decode_envelope_entry(value: object) -> EnvelopeRecord:
    entry = _object(value, "envelope entry")
    if not set(entry) <= {"sequence", "direction", "payload", "protocol",
                          "redaction", "payloadDigest"}:
        _fail("protocol recording envelope entry has unknown fields")
    _exact_keys(
        {key: None for key in entry if key != "protocol"},
        {"sequence", "direction", "payload", "redaction", "payloadDigest"},
        "envelope entry",
    )
    sequence = _unsigned(entry["sequence"], "envelope sequence")
    direction = entry["direction"]
    if direction not in {"request", "result"}:
        _fail("protocol recording envelope direction is unknown")
    payload = _object(entry["payload"], "envelope payload")
    protocol = entry.get("protocol")
    if protocol is not None:
        protocol = _object(protocol, "protocol metadata")
    return EnvelopeRecord(
        sequence,
        direction,
        cast(dict[str, JsonValue], exact_json_value(payload, context="envelope")),
        cast(
            "dict[str, JsonValue] | None",
            exact_json_value(protocol, context="protocol metadata")
            if protocol is not None
            else None,
        ),
        _validated_redaction(entry["redaction"]),
        _validated_digest(entry["payloadDigest"]),
    )


def _decode_approval_entry(value: object) -> ApprovalRecordEntry:
    entry = _object(value, "approval entry")
    _exact_keys(
        entry,
        {"sequence", "approvalId", "operation", "target", "risk", "state",
         "verdict", "scope", "via", "arguments", "redaction", "payloadDigest"},
        "approval entry",
    )
    state = _text(entry["state"], "approval state")
    if state not in {item.value for item in ApprovalState}:
        _fail("protocol recording approval state is unknown")
    verdict = entry["verdict"]
    if verdict is not None and verdict not in {item.value for item in ApprovalVerdict}:
        _fail("protocol recording approval verdict is unknown")
    scope = entry["scope"]
    if scope is not None and scope not in {item.value for item in ApprovalScope}:
        _fail("protocol recording approval scope is unknown")
    via = entry["via"]
    if via is not None and via not in {"policy", "operator", "timeout-default", "withdrawn"}:
        _fail("protocol recording approval via is unknown")
    arguments = _object(entry["arguments"], "approval arguments")
    return ApprovalRecordEntry(
        _unsigned(entry["sequence"], "approval sequence"),
        _text(entry["approvalId"], "approval id"),
        _text(entry["operation"], "approval operation"),
        _text(entry["target"], "approval target"),
        _text(entry["risk"], "approval risk"),
        state,
        verdict,
        scope,
        via,
        cast(dict[str, JsonValue], exact_json_value(arguments, context="approval arguments")),
        _validated_redaction(entry["redaction"]),
        _validated_digest(entry["payloadDigest"]),
    )


def _decode_ahp_entry(value: object) -> AhpRecordEntry:
    entry = _object(value, "AHP entry")
    _exact_keys(
        entry,
        {"sequence", "kind", "channel", "channelSequence", "state", "action",
         "outcome", "traceId", "redaction", "payloadDigest"},
        "AHP entry",
    )
    kind = entry["kind"]
    if kind not in {"snapshot", "action", "reconciliation"}:
        _fail("protocol recording AHP kind is unknown")
    state = entry["state"]
    action = entry["action"]
    outcome = entry["outcome"]
    trace_id = entry["traceId"]
    if kind == "snapshot":
        if not isinstance(state, dict) or action is not None or outcome is not None:
            _fail("protocol recording AHP snapshot is inconsistent")
    elif kind == "action":
        if state is not None or not isinstance(action, dict) or outcome is not None:
            _fail("protocol recording AHP action is inconsistent")
    else:
        if (
            state is not None
            or action is not None
            or outcome not in AHP_RECONCILIATION_OUTCOMES
            or not isinstance(trace_id, str)
        ):
            _fail("protocol recording AHP reconciliation is inconsistent")
    return AhpRecordEntry(
        _unsigned(entry["sequence"], "AHP sequence"),
        kind,
        _text(entry["channel"], "AHP channel"),
        _unsigned(entry["channelSequence"], "AHP channel sequence"),
        cast(
            "dict[str, JsonValue] | None",
            exact_json_value(state, context="AHP state") if state is not None else None,
        ),
        cast(
            "dict[str, JsonValue] | None",
            exact_json_value(action, context="AHP action")
            if action is not None
            else None,
        ),
        outcome,
        cast("str | None", trace_id),
        _validated_redaction(entry["redaction"]),
        _validated_digest(entry["payloadDigest"]),
    )


def _ordered_unique(sequences: tuple[int, ...], name: str) -> None:
    if any(current <= previous for previous, current in zip(sequences, sequences[1:])):
        _fail(f"protocol recording {name} sequence is not strictly increasing")


def decode_protocol_recording(
    payload: bytes, *, path: Path | None = None
) -> LoadedProtocolRecording:
    """Decode and fully validate one ``avui.protocol-record/v1`` artifact."""

    if not isinstance(payload, bytes):
        raise TypeError("protocol recording payload must be bytes")
    if len(payload) > ABSOLUTE_MAX_RECORD_BYTES:
        _fail("protocol recording exceeds the absolute read bound")
    try:
        document_value = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ProtocolRecordingError(
            f"protocol recording is not valid JSON: {error}"
        ) from error
    document = _object(document_value, "envelope")
    _exact_keys(
        document,
        {"$schema", "header", "streams", "redaction", "truncation", "integrity"},
        "envelope",
    )
    if document["$schema"] != PROTOCOL_RECORD_SCHEMA:
        _fail(f"protocol recording schema must be {PROTOCOL_RECORD_SCHEMA!r}")
    integrity = _object(document["integrity"], "integrity")
    _exact_keys(integrity, {"algorithm", "digest"}, "integrity")
    if integrity["algorithm"] != "sha256":
        _fail("protocol recording integrity algorithm is unsupported")
    digest = _validated_digest(integrity["digest"])
    if digest != _digest_document(document):
        _fail("protocol recording integrity digest does not match its content")

    header = _decode_header(document["header"])

    redaction = _object(document["redaction"], "redaction policy")
    _exact_keys(redaction, {"applied", "policy"}, "redaction policy")
    if type(redaction["applied"]) is not bool:
        _fail("protocol recording redaction applied flag must be boolean")
    if redaction["policy"] != "default-redact":
        _fail("protocol recording redaction policy is unsupported")

    truncation = _object(document["truncation"], "truncation")
    _exact_keys(truncation, {"truncated", "reason", "sizeLimit"}, "truncation")
    truncated = truncation["truncated"]
    if type(truncated) is not bool:
        _fail("protocol recording truncated flag must be boolean")
    if truncation["reason"] != ("size-limit" if truncated else None):
        _fail("protocol recording truncation reason is inconsistent")
    size_limit = _unsigned(truncation["sizeLimit"], "size limit")
    if not MINIMUM_MAX_RECORD_BYTES <= size_limit <= ABSOLUTE_MAX_RECORD_BYTES:
        _fail("protocol recording size limit is outside supported bounds")
    if len(payload) > size_limit:
        _fail("protocol recording exceeds its declared size limit")

    streams = _object(document["streams"], "streams")
    _exact_keys(streams, set(_STREAM_NAMES), "streams")
    for name in _STREAM_NAMES:
        if not isinstance(streams[name], list):
            _fail(f"protocol recording stream {name!r} must be an array")

    envelopes = tuple(
        _decode_envelope_entry(item)
        for item in cast(list[object], streams["envelopes"])
    )
    approvals = tuple(
        _decode_approval_entry(item)
        for item in cast(list[object], streams["approvals"])
    )
    ahp = tuple(
        _decode_ahp_entry(item) for item in cast(list[object], streams["ahp"])
    )
    for name, entries in (
        ("envelopes", envelopes),
        ("approvals", approvals),
        ("ahp", ahp),
    ):
        _ordered_unique(tuple(entry.sequence for entry in entries), name)
    combined: tuple[EnvelopeRecord | ApprovalRecordEntry | AhpRecordEntry, ...] = (
        *envelopes,
        *approvals,
        *ahp,
    )
    all_sequences = [entry.sequence for entry in combined]
    if len(set(all_sequences)) != len(all_sequences):
        _fail("protocol recording sequences must be unique across streams")

    return LoadedProtocolRecording(
        header,
        envelopes,
        approvals,
        ahp,
        truncated,
        redaction["applied"],
        size_limit,
        len(payload),
        digest,
        path,
    )


def load_protocol_recording(
    path: Path, *, max_bytes: int = ABSOLUTE_MAX_RECORD_BYTES
) -> LoadedProtocolRecording:
    if not isinstance(path, Path):
        raise TypeError("protocol recording path must be a Path")
    if type(max_bytes) is not int or not (
        MINIMUM_MAX_RECORD_BYTES <= max_bytes <= ABSOLUTE_MAX_RECORD_BYTES
    ):
        raise ValueError("protocol recording read bound is invalid")
    try:
        size = path.stat().st_size
        if size > max_bytes:
            raise ProtocolRecordingError(
                "protocol recording exceeds the configured read bound"
            )
        payload = path.read_bytes()
    except OSError as error:
        raise ProtocolRecordingError(
            f"cannot read protocol recording: {error}"
        ) from error
    return decode_protocol_recording(payload, path=path)


# ---
# Safe headless replay (AVUI-CTL-025, AVUI-SER-026).
# ---


@dataclass(frozen=True, slots=True)
class ReplayHooks:
    """The ordinary neutral adapter paths a replay drives.

    ``submit``/``drain`` are the C1 seam's per-request submission and the
    application queue drain; ``pending_approvals``/``decide_approval``/
    ``withdraw_approval`` are the approval registry's ordinary entry points —
    replay resolves recorded decisions through them instead of prompting.
    ``prepare`` lets the host substitute replay-session credentials (recorded
    capability tokens are redacted secrets). ``cancel`` replays a recorded
    cancellation by cancellation token. ``ahp_reducer`` folds AHP action
    documents for deterministic state reconstruction.
    """

    submit: Callable[[ControlEnvelope, Callable[[ControlOutcome], None]], bool]
    drain: Callable[[], None]
    pending_approvals: Callable[[], tuple[str, ...]]
    decide_approval: Callable[[str, ApprovalVerdict, ApprovalScope | None], None]
    withdraw_approval: Callable[[str], None] | None = None
    prepare: Callable[[ControlEnvelope], ControlEnvelope] | None = None
    cancel: Callable[[str], None] | None = None
    ahp_reducer: Callable[[Mapping[str, object], Mapping[str, object]], dict[str, object]] | None = None


@dataclass(frozen=True, slots=True)
class ProtocolReplayReport:
    outcome: str  # REPLAY_VERIFIED | REPLAY_DIVERGED | REPLAY_INVALID
    session_id: str
    adapter: str
    requests_replayed: int
    stubs_verified: int
    approvals_resolved: int
    cancellations: int
    ahp_actions: int
    ahp_snapshots_verified: int
    ahp_state_digest: str | None
    truncated: bool
    live_destructive: bool
    divergences: tuple[str, ...]
    reason: str | None = None

    @property
    def ok(self) -> bool:
        return self.outcome == REPLAY_VERIFIED

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "$schema": PROTOCOL_REPLAY_SCHEMA,
            "outcome": self.outcome,
            "sessionId": self.session_id,
            "adapter": self.adapter,
            "requestsReplayed": self.requests_replayed,
            "stubsVerified": self.stubs_verified,
            "approvalsResolved": self.approvals_resolved,
            "cancellations": self.cancellations,
            "ahpActions": self.ahp_actions,
            "ahpSnapshotsVerified": self.ahp_snapshots_verified,
            "ahpStateDigest": self.ahp_state_digest,
            "truncated": self.truncated,
            # AVUI-SER-026: the destructive opt-in is recorded in metadata.
            "liveDestructiveOptIn": self.live_destructive,
            "externalEffects": self.live_destructive,
            "divergences": list(self.divergences),
            "reason": self.reason,
        }


def _invalid_report(reason: str, *, live_destructive: bool) -> ProtocolReplayReport:
    return ProtocolReplayReport(
        REPLAY_INVALID,
        "",
        "",
        0,
        0,
        0,
        0,
        0,
        0,
        None,
        False,
        live_destructive,
        (),
        reason,
    )


def _recorded_error_code(payload: Mapping[str, object]) -> str | None:
    error = payload.get("error")
    if not isinstance(error, dict):
        return None
    code = error.get("code")
    return code if isinstance(code, str) else None


class _ReplayDriver:
    def __init__(
        self,
        recording: LoadedProtocolRecording,
        hooks: ReplayHooks,
        live_destructive: bool,
    ) -> None:
        self.recording = recording
        self.hooks = hooks
        self.live_destructive = live_destructive
        self.divergences: list[str] = []
        self.requests_replayed = 0
        self.stubs_verified = 0
        self.approvals_resolved = 0
        self.cancellations = 0
        self.ahp_actions = 0
        self.ahp_snapshots_verified = 0
        self.ahp_state_digest: str | None = None
        self._approval_cursor = 0

    def diverge(self, reason: str) -> None:
        if len(self.divergences) < 64:
            self.divergences.append(reason)

    def _next_recorded_approval(
        self, operation: str, target: str
    ) -> ApprovalRecordEntry | None:
        approvals = self.recording.approvals
        index = self._approval_cursor
        while index < len(approvals):
            candidate = approvals[index]
            if candidate.operation == operation and candidate.target == target:
                self._approval_cursor = index + 1
                return candidate
            index += 1
        return None

    def _resolve_consent(self, envelope: ControlEnvelope) -> None:
        recorded = self._next_recorded_approval(envelope.method, envelope.target)
        if recorded is None:
            self.diverge(
                f"consent for {envelope.method} on {envelope.target} has no "
                "recorded approval"
            )
            return
        pending = self.hooks.pending_approvals()
        if not pending:
            self.diverge("consent was required but no approval is pending")
            return
        approval_id = pending[0]
        self.approvals_resolved += 1
        if recorded.state == ApprovalState.DECIDED.value and recorded.verdict:
            verdict = ApprovalVerdict(recorded.verdict)
            scope = ApprovalScope(recorded.scope) if recorded.scope else None
            self.hooks.decide_approval(approval_id, verdict, scope)
        elif self.hooks.withdraw_approval is not None:
            self.hooks.withdraw_approval(approval_id)
        else:
            self.diverge("recorded approval was not decided and cannot be withdrawn")

    def _replay_request(
        self, entry: EnvelopeRecord
    ) -> ControlOutcome | str | None:
        """Replay one request; returns the live outcome, "stub", or None."""

        try:
            recorded_envelope = ControlEnvelope.from_json(entry.payload)
        except Exception as error:
            self.diverge(f"recorded request {entry.sequence} is undecodable: {error}")
            return None
        envelope = (
            self.hooks.prepare(recorded_envelope)
            if self.hooks.prepare is not None
            else recorded_envelope
        )
        descriptor = operation_catalog().descriptor(envelope.method)
        if descriptor.side_effect is SideEffectLevel.CRITICAL and not self.live_destructive:
            return "stub"
        self.requests_replayed += 1
        outcomes: list[ControlOutcome] = []
        if not self.hooks.submit(envelope, outcomes.append):
            self.diverge(
                f"replayed request {envelope.id} hit dispatcher backpressure"
            )
            return None
        self.hooks.drain()
        # Consent parking delivers an intermediate consent.required outcome;
        # resolve from the recording (never a prompt) and drain to terminal.
        guard = 0
        while (
            outcomes
            and outcomes[-1].error is not None
            and outcomes[-1].error.code.value == "consent.required"
            and guard < 8
        ):
            self._resolve_consent(envelope)
            self.hooks.drain()
            guard += 1
        # A recorded cancellation is replayed by token, not re-timed.
        if (
            envelope.cancellation_token is not None
            and self.hooks.cancel is not None
            and self._recorded_result_is_cancelled(recorded_envelope.id)
        ):
            self.hooks.cancel(envelope.cancellation_token)
            self.cancellations += 1
            self.hooks.drain()
        if not outcomes:
            self.diverge(f"replayed request {envelope.id} produced no outcome")
            return None
        return outcomes[-1]

    def _recorded_result_is_cancelled(self, request_id: str) -> bool:
        for entry in self.recording.envelopes:
            if (
                entry.direction == "result"
                and entry.payload.get("id") == request_id
            ):
                return _recorded_error_code(entry.payload) == "operation.cancelled"
        return False

    def _verify_result(self, entry: EnvelopeRecord, live: ControlOutcome | str | None) -> None:
        recorded_result = entry.payload.get("result")
        recorded_error = _recorded_error_code(entry.payload)
        if recorded_result is None and recorded_error is None:
            self.diverge(f"recorded result {entry.sequence} has neither result nor error")
            return
        if live == "stub":
            # Verified stub: the recorded outcome must be structurally sound —
            # a result object or a closed-taxonomy error — and is asserted, not
            # re-executed (AVUI-SER-026).
            self.stubs_verified += 1
            return
        if live is None or isinstance(live, str):
            self.diverge(f"recorded result {entry.sequence} has no live counterpart")
            return
        if recorded_result is not None:
            if live.error is not None:
                self.diverge(
                    f"replayed request {entry.payload.get('id')} failed where the "
                    "recording succeeded"
                )
                return
            assert live.result is not None
            live_result = exact_json_value(
                dict(live.result), context="replay outcome result"
            )
            if _canonical_bytes(live_result) != _canonical_bytes(recorded_result):
                self.diverge(
                    f"replayed request {entry.payload.get('id')} result diverged"
                )
            return
        if live.error is None or live.error.code.value != recorded_error:
            self.diverge(
                f"replayed request {entry.payload.get('id')} error diverged from "
                f"recorded {recorded_error!r}"
            )

    def _reconstruct_ahp(self) -> None:
        """Fold recorded snapshots/actions through the injected reducer and
        verify every intermediate snapshot (deterministic reconstruction)."""

        entries = self.recording.ahp
        if not entries:
            return
        if self.hooks.ahp_reducer is None:
            self.diverge("AHP streams require an injected reducer for replay")
            return
        reducer = self.hooks.ahp_reducer
        state: dict[str, object] | None = None
        head = -1
        for entry in entries:
            if entry.kind == "snapshot":
                assert entry.state is not None
                if state is not None:
                    if entry.channel_sequence != head:
                        self.diverge(
                            f"AHP snapshot at head {entry.channel_sequence} does not "
                            f"match folded head {head}"
                        )
                        continue
                    if _canonical_bytes(entry.state) != _canonical_bytes(state):
                        self.diverge(
                            f"AHP snapshot at head {head} diverged from the "
                            "reconstructed state"
                        )
                        continue
                    self.ahp_snapshots_verified += 1
                state = dict(entry.state)
                head = entry.channel_sequence
            elif entry.kind == "action":
                assert entry.action is not None
                if state is None:
                    self.diverge("AHP action recorded before any snapshot")
                    continue
                if entry.channel_sequence != head + 1:
                    self.diverge(
                        f"AHP action sequence {entry.channel_sequence} does not "
                        f"follow head {head}"
                    )
                    continue
                try:
                    state = reducer(state, entry.action)
                except Exception as error:
                    self.diverge(f"AHP reducer rejected a recorded action: {error}")
                    continue
                head = entry.channel_sequence
                self.ahp_actions += 1
            # reconciliation entries are audit markers; reconstruction folds
            # only the authoritative snapshot/action stream.
        if state is not None:
            self.ahp_state_digest = _payload_digest(state)

    def run(self) -> ProtocolReplayReport:
        live_by_id: dict[str, ControlOutcome | str | None] = {}
        for entry in self.recording.envelopes:
            if entry.direction == "request":
                live_by_id[str(entry.payload.get("id", ""))] = self._replay_request(
                    entry
                )
            else:
                live = live_by_id.get(str(entry.payload.get("id", "")))
                self._verify_result(entry, live)
        self._reconstruct_ahp()
        return ProtocolReplayReport(
            REPLAY_VERIFIED if not self.divergences else REPLAY_DIVERGED,
            self.recording.header.session_id,
            self.recording.header.adapter.value,
            self.requests_replayed,
            self.stubs_verified,
            self.approvals_resolved,
            self.cancellations,
            self.ahp_actions,
            self.ahp_snapshots_verified,
            self.ahp_state_digest,
            self.recording.truncated,
            self.live_destructive,
            tuple(self.divergences),
        )


def replay_protocol(
    recording: LoadedProtocolRecording,
    hooks: ReplayHooks,
    *,
    allow_live_destructive: bool = False,
) -> ProtocolReplayReport:
    """Headlessly replay one recorded session through the neutral paths.

    Ordering is preserved exactly (entries are replayed in recorded sequence,
    never re-timed); approvals resolve from the recording; S3-critical
    operations replay as verified stubs unless ``allow_live_destructive`` is
    passed explicitly — the flag is recorded in the replay metadata.
    """

    if not isinstance(recording, LoadedProtocolRecording):
        raise TypeError("protocol replay requires a LoadedProtocolRecording")
    if not isinstance(hooks, ReplayHooks):
        raise TypeError("protocol replay requires ReplayHooks")
    if type(allow_live_destructive) is not bool:
        raise TypeError("protocol replay opt-in must be a boolean")
    return _ReplayDriver(recording, hooks, allow_live_destructive).run()


def replay_protocol_file(
    path: Path,
    hooks: ReplayHooks,
    *,
    allow_live_destructive: bool = False,
    max_bytes: int = ABSOLUTE_MAX_RECORD_BYTES,
) -> ProtocolReplayReport:
    """Load and replay one artifact; malformed artifacts report, not raise."""

    try:
        recording = load_protocol_recording(path, max_bytes=max_bytes)
    except ProtocolRecordingError as error:
        return _invalid_report(str(error), live_destructive=allow_live_destructive)
    return replay_protocol(
        recording, hooks, allow_live_destructive=allow_live_destructive
    )


__all__ = [
    "ABSOLUTE_MAX_RECORD_BYTES",
    "AHP_RECONCILIATION_OUTCOMES",
    "AhpRecordEntry",
    "ApprovalRecordEntry",
    "DEFAULT_MAX_RECORD_BYTES",
    "EnvelopeRecord",
    "LoadedProtocolRecording",
    "MINIMUM_MAX_RECORD_BYTES",
    "PROTOCOL_RECORD_SCHEMA",
    "PROTOCOL_REPLAY_SCHEMA",
    "ProtocolRecorder",
    "ProtocolRecordHeader",
    "ProtocolRecordingError",
    "ProtocolReplayReport",
    "REPLAY_DIVERGED",
    "REPLAY_INVALID",
    "REPLAY_VERIFIED",
    "ReplayHooks",
    "decode_protocol_recording",
    "load_protocol_recording",
    "replay_protocol",
    "replay_protocol_file",
]
