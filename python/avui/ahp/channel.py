"""AHP channel model: the host-side authoritative log (snapshot at a declared
sequence plus an ordered action stream with monotonic host-assigned sequence
numbers, AVUI-AHP-002), snapshot catch-up, stale-action rejection carrying
the current head (AVUI-AHP-011), compaction with bounded origin retention
for idempotent resubmission, and read-only degradation (AVUI-AHP-009/012).
Also the transport-neutral peer message documents the adapter exchanges with
its peers; wire framing is owned by the transport layer (AVUI-AHP-013), not
by this core.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from avui.control.dispatcher import StructuredControlError
from avui.control.envelope import ControlErrorCode

from .reducer import (
    MAX_DIAGNOSTIC_CHARS,
    ActionOrigin,
    ChannelAction,
    ChannelPrecondition,
    ChannelReducer,
    ReducerBounds,
    _bounded_int,
    _bounded_text,
    json_bytes,
    validate_channel_uri,
)
from .version import AhpError


@dataclass(frozen=True, slots=True)
class ChannelSnapshot:
    """Snapshot of channel state at a declared sequence number."""

    uri: str
    sequence: int
    state: Mapping[str, Any]

    def __post_init__(self) -> None:
        validate_channel_uri(self.uri)
        _bounded_int(self.sequence, "snapshot sequence")
        if not isinstance(self.state, Mapping):
            raise AhpError("channel snapshot state must be an object")

    def to_json(self) -> dict[str, object]:
        return {
            "channel": self.uri,
            "sequence": self.sequence,
            "state": dict(self.state),
        }

    @classmethod
    def from_json(cls, document: Mapping[str, Any]) -> ChannelSnapshot:
        if not isinstance(document, Mapping):
            raise AhpError("channel snapshot must be an object")
        state = document.get("state")
        if not isinstance(state, Mapping):
            raise AhpError("channel snapshot state must be an object")
        return cls(
            _bounded_text(document.get("channel"), "channel", 512),
            _bounded_int(document.get("sequence"), "sequence"),
            state,
        )


@dataclass(frozen=True, slots=True)
class AcceptedAction:
    """One action the host accepted into the authoritative stream."""

    sequence: int
    action: ChannelAction

    def __post_init__(self) -> None:
        _bounded_int(self.sequence, "accepted sequence")
        if not isinstance(self.action, ChannelAction):
            raise TypeError("accepted action must be a ChannelAction")

    def to_json(self) -> dict[str, object]:
        return {"sequence": self.sequence, "action": self.action.to_json()}

    @classmethod
    def from_json(cls, document: Mapping[str, Any]) -> AcceptedAction:
        if not isinstance(document, Mapping):
            raise AhpError("accepted action must be an object")
        action = document.get("action")
        if not isinstance(action, Mapping):
            raise AhpError("accepted action is missing its action")
        return cls(
            _bounded_int(document.get("sequence"), "sequence"),
            ChannelAction.from_json(action),
        )


@dataclass(frozen=True, slots=True)
class ChannelCatchUp:
    """Snapshot catch-up offered on join/reconnect: the snapshot at the
    current head (mandatory once the log has compacted) plus the retained
    ordered actions after the client's last accepted sequence, so the client
    can reconcile its pending origins against authoritative history."""

    snapshot: ChannelSnapshot
    actions: tuple[AcceptedAction, ...]

    def to_json(self) -> dict[str, object]:
        return {
            "snapshot": self.snapshot.to_json(),
            "actions": [action.to_json() for action in self.actions],
        }

    @classmethod
    def from_json(cls, document: Mapping[str, Any]) -> ChannelCatchUp:
        if not isinstance(document, Mapping):
            raise AhpError("channel catch-up must be an object")
        snapshot = document.get("snapshot")
        actions = document.get("actions")
        if not isinstance(snapshot, Mapping) or not isinstance(actions, list):
            raise AhpError(
                "channel catch-up must carry a snapshot and an action stream"
            )
        if len(actions) > 100_000:
            raise AhpError("channel catch-up stream exceeds the bound")
        return cls(
            ChannelSnapshot.from_json(snapshot),
            tuple(AcceptedAction.from_json(entry) for entry in actions),
        )


def stale_action_error(current_head: int) -> StructuredControlError:
    """Structured stale-action rejection (AVUI-AHP-011): the §11.3.2
    `action.stale` code, retryable after the client rebases onto the current
    head carried in the error context."""
    return StructuredControlError(
        ControlErrorCode.ACTION_STALE,
        "protocol",
        True,
        "action base sequence or preconditions were invalidated by accepted "
        "actions; rebase onto the current head and resubmit",
        {"currentHead": current_head},
    )


def _rejected_error(message: str) -> StructuredControlError:
    return StructuredControlError(
        ControlErrorCode.VALIDATION_FAILED, "protocol", False, message
    )


@dataclass(frozen=True, slots=True)
class ApplyOutcome:
    accepted: bool
    duplicate: bool
    action: AcceptedAction | None
    error: StructuredControlError | None


class ChannelLog:
    """The host-side authoritative channel log. Mutation happens only on the
    application writer thread through the owning adapter; the log itself is
    the synchronization authority for its channel (AVUI-AHP-001/007)."""

    def __init__(
        self,
        uri: str,
        stability_index: int,
        reducer: ChannelReducer,
        precondition: ChannelPrecondition | None = None,
        initial_state: Mapping[str, Any] | None = None,
        bounds: ReducerBounds | None = None,
        initial_sequence: int = 0,
    ) -> None:
        self._uri = validate_channel_uri(uri)
        if type(stability_index) is not int or stability_index < 0:
            raise AhpError("stability index must be a non-negative integer")
        if not callable(reducer):
            raise TypeError("channel log requires a reducer")
        if precondition is not None and not callable(precondition):
            raise TypeError("channel precondition must be callable or None")
        self._stability_index = stability_index
        self._reducer = reducer
        self._precondition = precondition
        self._bounds = bounds or ReducerBounds()
        state = dict(initial_state or {})
        if json_bytes(state) > self._bounds.max_state_bytes:
            raise AhpError("channel initial state exceeds the state byte bound")
        _bounded_int(initial_sequence, "initial sequence")
        self._state: dict[str, Any] = state
        self._head = initial_sequence
        self._log: list[AcceptedAction] = []
        self._compacted_origins: deque[ActionOrigin] = deque()
        self._degraded = False
        self._degradation_diagnostic = ""

    @property
    def uri(self) -> str:
        return self._uri

    @property
    def stability_index(self) -> int:
        return self._stability_index

    @property
    def head(self) -> int:
        return self._head

    @property
    def state(self) -> Mapping[str, Any]:
        return self._state

    @property
    def degraded(self) -> bool:
        return self._degraded

    @property
    def degradation_diagnostic(self) -> str:
        return self._degradation_diagnostic

    def set_degraded(self, degraded: bool, diagnostic: str = "") -> None:
        if type(degraded) is not bool:
            raise TypeError("degradation flag must be a boolean")
        _bounded_text(
            diagnostic, "degradation diagnostic", MAX_DIAGNOSTIC_CHARS, empty=True
        )
        self._degraded = degraded
        self._degradation_diagnostic = diagnostic if degraded else ""

    def snapshot(self) -> ChannelSnapshot:
        return ChannelSnapshot(self._uri, self._head, dict(self._state))

    def contains_origin(self, origin: ActionOrigin) -> bool:
        return (
            any(accepted.action.origin == origin for accepted in self._log)
            or origin in self._compacted_origins
        )

    def apply(self, action: ChannelAction) -> ApplyOutcome:
        """Host authority: rejects when the channel is degraded, when
        base_sequence != head (stale, carries the current head), or when the
        host-side precondition fails against the authoritative state;
        otherwise reduces, assigns the next sequence, and appends. An origin
        already present in the retained log or the bounded compacted-origin
        set is an idempotent duplicate: the original sequence is reported
        without re-applying. A reducer result exceeding the state byte bound
        is rejected without mutating the log."""
        if not isinstance(action, ChannelAction):
            raise TypeError("channel log apply requires a ChannelAction")
        if self.contains_origin(action.origin):
            for accepted in self._log:
                if accepted.action.origin == action.origin:
                    return ApplyOutcome(True, True, accepted, None)
            # Compacted: the exact sequence is no longer retained; report
            # the current head so the client can confirm it is at or past it.
            return ApplyOutcome(True, True, AcceptedAction(self._head, action), None)
        if self._degraded:
            return ApplyOutcome(
                False,
                False,
                AcceptedAction(self._head, action),
                _rejected_error(
                    f"channel is degraded read-only: {self._degradation_diagnostic}"
                ),
            )
        if action.base_sequence != self._head or (
            self._precondition is not None
            and not self._precondition(self._state, action)
        ):
            return ApplyOutcome(
                False,
                False,
                AcceptedAction(self._head, action),
                stale_action_error(self._head),
            )
        next_state = self._reducer(self._state, action)
        if not isinstance(next_state, dict):
            return ApplyOutcome(
                False,
                False,
                AcceptedAction(self._head, action),
                _rejected_error("channel reducer must produce an object"),
            )
        if json_bytes(next_state) > self._bounds.max_state_bytes:
            return ApplyOutcome(
                False,
                False,
                AcceptedAction(self._head, action),
                _rejected_error("channel state byte bound exceeded"),
            )
        self._state = next_state
        self._head += 1
        accepted = AcceptedAction(self._head, action)
        if len(self._log) >= self._bounds.max_log_actions:
            self.compact()
        self._log.append(accepted)
        return ApplyOutcome(True, False, accepted, None)

    def catch_up(self, last_accepted: int) -> ChannelCatchUp:
        _bounded_int(last_accepted, "last accepted sequence")
        return ChannelCatchUp(
            self.snapshot(),
            tuple(
                accepted for accepted in self._log if accepted.sequence > last_accepted
            ),
        )

    def compact(self) -> None:
        """The current state becomes the snapshot base and the action log is
        dropped; origins are retained in a bounded set so resubmitted actions
        stay idempotent. Catch-up after compaction is snapshot-first."""
        self._compacted_origins.extend(accepted.action.origin for accepted in self._log)
        self._log.clear()
        while len(self._compacted_origins) > self._bounds.max_compacted_origins:
            self._compacted_origins.popleft()


@dataclass(frozen=True, slots=True)
class PeerMessage:
    """Transport-neutral peer message document exchanged between AHP peers.
    The JSON shapes are shared verbatim with AVUI/C++ (AVUI-AHP-015)."""

    type: str
    channel: str
    trace_id: str = ""
    snapshot: ChannelSnapshot | None = None
    action: AcceptedAction | None = None
    origin: ActionOrigin | None = None
    error: StructuredControlError | None = None
    catch_up: ChannelCatchUp | None = None
    degraded: bool = False
    diagnostic: str = ""

    TYPE_SNAPSHOT = "ahp.snapshot"
    TYPE_ACTION = "ahp.action"
    TYPE_REJECTED = "ahp.rejected"
    TYPE_CATCH_UP = "ahp.catchup"
    TYPE_CHANNEL_DEGRADED = "ahp.channel-degraded"

    def to_json(self) -> dict[str, object]:
        document: dict[str, object] = {"type": self.type, "channel": self.channel}
        if self.trace_id:
            document["traceId"] = self.trace_id
        if self.snapshot is not None:
            document["snapshot"] = self.snapshot.to_json()
        if self.action is not None:
            document["sequence"] = self.action.sequence
            document["action"] = self.action.action.to_json()
        if self.origin is not None:
            document["origin"] = self.origin.to_json()
        if self.error is not None:
            document["error"] = self.error.to_json()
        if self.catch_up is not None:
            document["catchUp"] = self.catch_up.to_json()
        if self.type == self.TYPE_CHANNEL_DEGRADED:
            document["degraded"] = self.degraded
            document["diagnostic"] = self.diagnostic
        return document

    @classmethod
    def from_json(cls, document: Mapping[str, Any]) -> PeerMessage:
        """Strict bounded parse; unknown types or malformed documents raise
        AhpError."""
        if not isinstance(document, Mapping):
            raise AhpError("peer message must be an object")
        message_type = _bounded_text(document.get("type"), "type", 64)
        channel = _bounded_text(document.get("channel"), "channel", 512)
        trace = document.get("traceId", "")
        _bounded_text(trace, "traceId", 128, empty=True)
        if message_type == cls.TYPE_SNAPSHOT:
            snapshot = document.get("snapshot")
            if not isinstance(snapshot, Mapping):
                raise AhpError("snapshot message is missing its snapshot")
            return cls(
                message_type,
                channel,
                trace,
                snapshot=ChannelSnapshot.from_json(snapshot),
            )
        if message_type == cls.TYPE_ACTION:
            action = document.get("action")
            if not isinstance(action, Mapping):
                raise AhpError("action message is missing its action")
            return cls(
                message_type,
                channel,
                trace,
                action=AcceptedAction(
                    _bounded_int(document.get("sequence"), "sequence"),
                    ChannelAction.from_json(action),
                ),
            )
        if message_type == cls.TYPE_REJECTED:
            origin = document.get("origin")
            error = document.get("error")
            if not isinstance(origin, Mapping) or not isinstance(error, Mapping):
                raise AhpError("rejected message must carry origin and error")
            return cls(
                message_type,
                channel,
                trace,
                origin=ActionOrigin.from_json(origin),
                error=_error_from_json(error),
            )
        if message_type == cls.TYPE_CATCH_UP:
            catch_up = document.get("catchUp")
            if not isinstance(catch_up, Mapping):
                raise AhpError("catch-up message is missing its catch-up")
            return cls(
                message_type,
                channel,
                trace,
                catch_up=ChannelCatchUp.from_json(catch_up),
            )
        if message_type == cls.TYPE_CHANNEL_DEGRADED:
            degraded = document.get("degraded")
            if type(degraded) is not bool:
                raise AhpError("degraded flag must be a boolean")
            diagnostic = document.get("diagnostic", "")
            _bounded_text(diagnostic, "diagnostic", MAX_DIAGNOSTIC_CHARS, empty=True)
            return cls(
                message_type, channel, trace, degraded=degraded, diagnostic=diagnostic
            )
        raise AhpError("unknown AHP peer message type")


def _error_from_json(document: Mapping[str, Any]) -> StructuredControlError:
    try:
        code = ControlErrorCode(document.get("code"))
    except ValueError as error:
        raise AhpError("unknown control error code in peer message") from error
    retryable = document.get("retryable")
    if type(retryable) is not bool:
        raise AhpError("control error retryable must be a boolean")
    context = document.get("context")
    if context is not None and (
        not isinstance(context, Mapping) or json_bytes(context) > 4096
    ):
        raise AhpError("control error context must be a bounded object")
    return StructuredControlError(
        code,
        _bounded_text(document.get("category"), "category", 64),
        retryable,
        _bounded_text(document.get("message"), "message", 1024),
        context,
    )
