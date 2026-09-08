"""AHP channel primitives: origins, actions, and the pure bounded reducer
contract (AVUI-AHP-002/003). Every channel state update flows through a pure
reducer `state' = reduce(state, action)`: no I/O, no wall-clock reads, no
hidden state; identical (state, action) inputs produce identical next state
in both runtimes.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from .version import AhpError

MAX_CHANNEL_URI_CHARS: Final = 512
MAX_CLIENT_ID_CHARS: Final = 64
MAX_ACTION_KIND_CHARS: Final = 64
MAX_ACTION_PAYLOAD_BYTES: Final = 64 * 1024
MAX_DIAGNOSTIC_CHARS: Final = 512

#: Host-originated actions use this reserved client id.
HOST_CLIENT_ID: Final = "host"

MAX_AHP_ACTION_AUDIT_RECORDS: Final = 512


def _bounded_text(
    value: object, field: str, maximum: int, *, empty: bool = False
) -> str:
    if (
        not isinstance(value, str)
        or (not empty and not value)
        or "\x00" in value
        or len(value) > maximum
    ):
        raise AhpError(f"{field} must be bounded valid text")
    return value


def _bounded_int(value: object, field: str) -> int:
    if type(value) is not int or value < 0:
        raise AhpError(f"{field} must be a non-negative integer")
    return value


def json_bytes(value: object) -> int:
    """Canonical serialized size used for all byte bounds."""
    return len(json.dumps(value, separators=(",", ":"), sort_keys=True).encode("utf-8"))


def json_plain(value: object) -> object:
    """Deep-converts frozen/adapter mappings and sequences into plain
    JSON-shaped dict/list values (reducer states and action payloads must be
    plain data)."""
    if isinstance(value, Mapping):
        return {str(key): json_plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_plain(item) for item in value]
    return value


def validate_channel_uri(uri: object) -> str:
    uri = _bounded_text(uri, "channel uri", MAX_CHANNEL_URI_CHARS)
    if not uri.startswith("ahp://") or len(uri) <= len("ahp://"):
        raise AhpError("channel uri must be a bounded ahp:// URI")
    return uri


def sanitize_identifier_component(label: str) -> str:
    """Maps a peer-supplied label onto a bounded session-identifier
    component: [A-Za-z0-9._-], everything else collapsed to '-', truncated."""
    out = "".join(
        c if (c.isascii() and (c.isalnum() or c in "._-")) else "-" for c in label[:48]
    )
    if not out:
        raise AhpError("identifier component must not be empty")
    return out


@dataclass(frozen=True, slots=True)
class ActionOrigin:
    """Write-ahead origin triple of AVUI-AHP-005 (client id plus per-client
    ordinal; the base sequence rides on ChannelAction)."""

    client_id: str
    ordinal: int

    def __post_init__(self) -> None:
        _bounded_text(self.client_id, "action origin client id", MAX_CLIENT_ID_CHARS)
        _bounded_int(self.ordinal, "action origin ordinal")

    def to_json(self) -> dict[str, object]:
        return {"clientId": self.client_id, "ordinal": self.ordinal}

    @classmethod
    def from_json(cls, document: Mapping[str, Any]) -> ActionOrigin:
        if not isinstance(document, Mapping):
            raise AhpError("action origin must be an object")
        return cls(
            _bounded_text(document.get("clientId"), "clientId", MAX_CLIENT_ID_CHARS),
            _bounded_int(document.get("ordinal"), "ordinal"),
        )


@dataclass(frozen=True, slots=True)
class ChannelAction:
    """One action submitted to a channel: client origin, the base sequence
    the action was computed against, a bounded kind, and a bounded payload."""

    origin: ActionOrigin
    base_sequence: int
    kind: str
    payload: Mapping[str, Any]

    def __post_init__(self) -> None:
        if not isinstance(self.origin, ActionOrigin):
            raise TypeError("action origin must be an ActionOrigin")
        _bounded_int(self.base_sequence, "action base sequence")
        _bounded_text(self.kind, "action kind", MAX_ACTION_KIND_CHARS)
        if not isinstance(self.payload, Mapping):
            raise AhpError("action payload must be an object")
        if json_bytes(self.payload) > MAX_ACTION_PAYLOAD_BYTES:
            raise AhpError("action payload exceeds the byte bound")

    def to_json(self) -> dict[str, object]:
        return {
            "origin": self.origin.to_json(),
            "baseSequence": self.base_sequence,
            "kind": self.kind,
            "payload": dict(self.payload),
        }

    @classmethod
    def from_json(cls, document: Mapping[str, Any]) -> ChannelAction:
        if not isinstance(document, Mapping):
            raise AhpError("channel action must be an object")
        origin = document.get("origin")
        if not isinstance(origin, Mapping):
            raise AhpError("channel action is missing its origin")
        payload = document.get("payload", {})
        if not isinstance(payload, Mapping):
            raise AhpError("channel action payload must be an object")
        return cls(
            ActionOrigin.from_json(origin),
            _bounded_int(document.get("baseSequence"), "baseSequence"),
            _bounded_text(document.get("kind"), "kind", MAX_ACTION_KIND_CHARS),
            payload,
        )


#: Pure reducer contract. Implementations must be deterministic and total:
#: unknown kinds are no-ops so reconnect replay is always defined. Input
#: state is an immutable mapping; the reducer returns the next state as a
#: fresh dict.
ChannelReducer = Callable[[Mapping[str, Any], ChannelAction], dict[str, Any]]

#: Host-side precondition checked against the authoritative state at the
#: moment of application (AVUI-AHP-011). False rejects the action as stale
#: even when its base sequence matches the head.
ChannelPrecondition = Callable[[Mapping[str, Any], ChannelAction], bool]


@dataclass(frozen=True, slots=True)
class ReducerBounds:
    """Resource bounds shared by host logs and client projections."""

    max_state_bytes: int = 256 * 1024
    max_log_actions: int = 4096
    max_compacted_origins: int = 1024
    max_pending_actions: int = 256

    def __post_init__(self) -> None:
        if (
            type(self.max_state_bytes) is not int
            or not 128 <= self.max_state_bytes <= 16 * 1024 * 1024
        ):
            raise AhpError("reducer state byte bound must stay within 128..16MiB")
        if (
            type(self.max_log_actions) is not int
            or not 1 <= self.max_log_actions <= 1_000_000
        ):
            raise AhpError("reducer log bound must be within 1..1e6")
        if (
            type(self.max_compacted_origins) is not int
            or not 1 <= self.max_compacted_origins <= 1_000_000
        ):
            raise AhpError("compacted origin bound must be within 1..1e6")
        if (
            type(self.max_pending_actions) is not int
            or not 1 <= self.max_pending_actions <= 100_000
        ):
            raise AhpError("pending action bound must be within 1..1e5")
