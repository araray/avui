"""AHP client adapter core (AVUI-AHP-004…012/014): the application connects
to an external AHP host, renders remote channels as provider-backed
projections, and sends user actions as write-ahead optimistic entries.

Authority tiers stay explicit (AVUI-AHP-006): UI-local state lives in a
separate map and is never synchronized; application-authoritative state is
never written by this adapter — reducer outputs reach the application only
as frame inputs posted through the runtime queue (AVUI-AHP-007);
external-host-authoritative channel state is owned by the host and only
reconciled here. One C1 session per external host peer, through the same
adapter-host seam as every other adapter.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any

from avui.control.adapter_host import AdapterDescriptor, AdapterSessionApi
from avui.control.dispatcher import StructuredControlError
from avui.control.envelope import ControlErrorCode
from avui.control.session import CapabilityGrant, ClientIdentity, SessionAdapter
from avui.runtime import Lane, Message, PostResult, RuntimeQueue

from .channel import (
    AcceptedAction,
    ChannelCatchUp,
    ChannelSnapshot,
)
from .host import AhpChannelDeclaration
from .reducer import (
    MAX_ACTION_PAYLOAD_BYTES,
    MAX_AHP_ACTION_AUDIT_RECORDS,
    MAX_CLIENT_ID_CHARS,
    ActionOrigin,
    ChannelAction,
    ChannelReducer,
    ReducerBounds,
    json_bytes,
    sanitize_identifier_component,
    validate_channel_uri,
)
from .version import (
    AHP_PROTOCOL_VERSION,
    AhpError,
    SemanticVersion,
    VersionRange,
    negotiate_version,
)


def _negotiation_error(message: str) -> StructuredControlError:
    return StructuredControlError(
        ControlErrorCode.UNSUPPORTED_VERSION, "protocol", False, message
    )


def _local_validation_error(message: str) -> StructuredControlError:
    return StructuredControlError(
        ControlErrorCode.VALIDATION_FAILED, "protocol", False, message
    )


@dataclass(frozen=True, slots=True)
class AhpClientOptions:
    supported: VersionRange = field(
        default_factory=lambda: VersionRange.pinned(SemanticVersion(0, 8, 0))
    )
    max_channels: int = 16
    reducer_bounds: ReducerBounds = field(default_factory=ReducerBounds)

    def __post_init__(self) -> None:
        if not isinstance(self.supported, VersionRange):
            raise TypeError("client supported range must be a VersionRange")
        if not isinstance(self.reducer_bounds, ReducerBounds):
            raise TypeError("client reducer bounds must be ReducerBounds")
        if type(self.max_channels) is not int or not 1 <= self.max_channels <= 256:
            raise AhpError("client channel bound must be within 1..256")


@dataclass(frozen=True, slots=True)
class AhpChannelExpectation:
    """What the client expects of a channel: its reducer (projection
    semantics shared with the host per AVUI-AHP-015) and the stability index
    the client was built against."""

    uri: str
    expected_stability_index: int
    reducer: ChannelReducer
    # Write-ahead ordinals are client-durable: a client resuming after a
    # restart continues its counter instead of reusing ordinals.
    first_ordinal: int = 1


@dataclass(frozen=True, slots=True)
class AhpHostHello:
    """What the external host declares at initialize."""

    supported: VersionRange = field(
        default_factory=lambda: VersionRange.pinned(SemanticVersion(0, 8, 0))
    )
    channels: tuple[AhpChannelDeclaration, ...] = ()


@dataclass(frozen=True, slots=True)
class AhpChannelStatus:
    uri: str
    attached: bool
    degraded: bool
    diagnostic: str

    def to_json(self) -> dict[str, object]:
        return {
            "uri": self.uri,
            "attached": self.attached,
            "degraded": self.degraded,
            "diagnostic": self.diagnostic,
        }


@dataclass(frozen=True, slots=True)
class AhpClientOpenResult:
    accepted: bool
    negotiated_version: SemanticVersion | None
    session_id: str
    channels: tuple[AhpChannelStatus, ...]
    error: StructuredControlError | None


@dataclass(frozen=True, slots=True)
class AhpRejectionRecord:
    """A stale rejection surfaced for the transcript (system block with the
    trace id, §11.5.3 step 7) and the audit tail."""

    channel: str
    origin: ActionOrigin
    error: StructuredControlError
    trace_id: str

    def to_json(self) -> dict[str, object]:
        return {
            "channel": self.channel,
            "origin": self.origin.to_json(),
            "error": self.error.to_json(),
            "traceId": self.trace_id,
        }


class StreamResult(IntEnum):
    APPLIED = 0
    DUPLICATE = 1
    GAP = 2
    UNKNOWN_CHANNEL = 3


@dataclass(slots=True)
class _RemoteChannel:
    uri: str
    reducer: ChannelReducer
    expected_stability_index: int
    authoritative: ChannelSnapshot
    pending: list[ChannelAction] = field(default_factory=list)
    provisional: dict[str, Any] = field(default_factory=dict)
    degraded: bool = False
    diagnostic: str = ""
    next_ordinal: int = 1


FrameObserver = Callable[[str, dict[str, Any]], None]


class AhpClientCore:
    """Transport-agnostic AHP client adapter (control.ControlAdapter
    protocol) with write-ahead optimistic actions and reconciliation."""

    def __init__(
        self,
        options: AhpClientOptions | None,
        queue: RuntimeQueue,
        *,
        endpoint_origin: str,
        own_client_id: str,
        name: str = "avui-ahp-client",
    ) -> None:
        if not isinstance(queue, RuntimeQueue):
            raise TypeError("AHP client requires a RuntimeQueue")
        self._options = options or AhpClientOptions()
        self._queue = queue
        self._descriptor = AdapterDescriptor(
            name, AHP_PROTOCOL_VERSION, SessionAdapter.AHP, endpoint_origin
        )
        if (
            not isinstance(own_client_id, str)
            or not own_client_id
            or len(own_client_id) > MAX_CLIENT_ID_CHARS
            or "\x00" in own_client_id
        ):
            raise AhpError("own client id must be bounded valid text")
        self._own_client_id = own_client_id
        self._api: AdapterSessionApi | None = None
        self._observer: FrameObserver | None = None
        self._channel_order: list[str] = []
        self._channels: dict[str, _RemoteChannel] = {}
        self._negotiated: SemanticVersion | None = None
        self._session_id = ""
        self._ui_local: dict[str, Any] = {}
        self._rejections: list[AhpRejectionRecord] = []
        self._dropped_frames = 0

    # control.ControlAdapter protocol
    def descriptor(self) -> AdapterDescriptor:
        return self._descriptor

    def start(self, api: AdapterSessionApi) -> None:
        self._api = api

    def stop(self) -> None:
        """Idempotent; the C1 host has torn the host session down already."""
        self._api = None
        self._negotiated = None
        self._session_id = ""

    @property
    def running(self) -> bool:
        return self._api is not None and self._api.running()

    def set_frame_observer(self, observer: FrameObserver | None) -> None:
        self._observer = observer

    @property
    def own_client_id(self) -> str:
        """Durable client id for action origins; the wire layer declares it
        as the initialize clientId so host-assigned origins match the
        client's write-ahead log across reconnects (AVUI-AHP-005/014)."""
        return self._own_client_id

    def attach_channel(self, expectation: AhpChannelExpectation) -> None:
        uri = validate_channel_uri(expectation.uri)
        if not callable(expectation.reducer):
            raise TypeError("client channel expectation requires a reducer")
        if type(expectation.first_ordinal) is not int or expectation.first_ordinal < 1:
            raise AhpError("first ordinal must be at least 1")
        if uri in self._channels:
            raise AhpError("channel is already attached")
        if len(self._channels) >= self._options.max_channels:
            raise AhpError("client channel bound is full")
        self._channels[uri] = _RemoteChannel(
            uri,
            expectation.reducer,
            expectation.expected_stability_index,
            ChannelSnapshot(uri, 0, {}),
            next_ordinal=expectation.first_ordinal,
        )
        self._channel_order.append(uri)

    def open_host_session(
        self,
        host_identity: ClientIdentity,
        hello: AhpHostHello,
        grants: tuple[CapabilityGrant, ...],
        trace_id: str,
    ) -> AhpClientOpenResult:
        """Session open: SemVer negotiation first (an empty intersection
        establishes no session), then C1 connect/authenticate, channel
        stability checks, and activation with the channel-scoped grants.
        Channels whose host stability index advanced past the expectation,
        or that the host does not serve, are attached degraded (read-only
        with a diagnostic) rather than operated on stale assumptions
        (AVUI-AHP-009/012)."""
        if self._api is None or not self._api.running():
            raise AhpError("AHP client adapter is not running")
        if not isinstance(hello, AhpHostHello):
            raise TypeError("host hello must be an AhpHostHello")
        version = negotiate_version(self._options.supported, hello.supported)
        if version is None:
            return AhpClientOpenResult(
                False,
                None,
                "",
                (),
                _negotiation_error("no mutually supported AHP protocol version"),
            )
        self._session_id = (
            f"ahp-host-{sanitize_identifier_component(host_identity.name)}"
        )
        self._api.connect(self._session_id, host_identity, trace_id)
        self._api.authenticate(self._session_id, trace_id)
        self._negotiated = version

        statuses = []
        for uri in self._channel_order:
            channel = self._channels[uri]
            declared = next((item for item in hello.channels if item.uri == uri), None)
            if declared is None:
                channel.degraded = True
                channel.diagnostic = "host does not serve this channel"
            elif declared.stability_index > channel.expected_stability_index:
                channel.degraded = True
                channel.diagnostic = (
                    "channel stability index advanced incompatibly: expected "
                    f"{channel.expected_stability_index}, host serves "
                    f"{declared.stability_index}"
                )
            elif declared.degraded:
                channel.degraded = True
                channel.diagnostic = "host marked the channel degraded"
            else:
                channel.degraded = False
                channel.diagnostic = ""
            statuses.append(
                AhpChannelStatus(
                    channel.uri, True, channel.degraded, channel.diagnostic
                )
            )
            self._post_frame(channel)
        self._api.activate(self._session_id, (str(version),), grants, trace_id)
        return AhpClientOpenResult(
            True, version, self._session_id, tuple(statuses), None
        )

    def _recompute_provisional(self, channel: _RemoteChannel) -> None:
        state: dict[str, Any] = dict(channel.authoritative.state)
        survivors: list[ChannelAction] = []
        for action in channel.pending:
            next_state = channel.reducer(state, action)
            if (
                not isinstance(next_state, dict)
                or json_bytes(next_state) > self._options.reducer_bounds.max_state_bytes
            ):
                # The provisional result is unrepresentable within bounds:
                # withdraw the optimistic entry rather than masquerade as
                # authority.
                self._record_rejection(
                    channel.uri,
                    action.origin,
                    _local_validation_error(
                        "provisional state byte bound exceeded; optimistic "
                        "action withdrawn"
                    ),
                    "",
                )
                continue
            state = next_state
            survivors.append(action)
        channel.pending = survivors
        channel.provisional = state

    def _post_frame(self, channel: _RemoteChannel) -> None:
        observer = self._observer
        if observer is None:
            return
        uri = channel.uri
        payload = self.frame_payload(uri)

        def deliver() -> None:
            observer(uri, payload)

        posted = self._queue.post(
            Message(Lane.PROVIDER, deliver, coalesce_key=f"ahp-frame-{uri}")
        )
        if posted == PostResult.REJECTED:
            self._dropped_frames += 1

    def apply_snapshot(self, snapshot: ChannelSnapshot) -> bool:
        channel = self._channels.get(snapshot.uri)
        if channel is None or snapshot.sequence < channel.authoritative.sequence:
            return False
        if json_bytes(snapshot.state) > self._options.reducer_bounds.max_state_bytes:
            channel.degraded = True
            channel.diagnostic = "snapshot exceeds the state byte bound"
            return False
        channel.authoritative = snapshot
        self._recompute_provisional(channel)
        self._post_frame(channel)
        return True

    def apply_authoritative_action(
        self, channel_uri: str, accepted: AcceptedAction
    ) -> StreamResult:
        channel = self._channels.get(channel_uri)
        if channel is None:
            return StreamResult.UNKNOWN_CHANNEL
        pending_hit = next(
            (
                index
                for index, pending in enumerate(channel.pending)
                if pending.origin == accepted.action.origin
            ),
            None,
        )
        if accepted.sequence <= channel.authoritative.sequence:
            # Duplicate delivery: still reconcile a matching pending entry.
            if pending_hit is not None:
                channel.pending.pop(pending_hit)
                self._recompute_provisional(channel)
                self._post_frame(channel)
            return StreamResult.DUPLICATE
        if accepted.sequence != channel.authoritative.sequence + 1:
            # Ordered-stream gap: the transport must request snapshot
            # catch-up.
            return StreamResult.GAP
        next_state = channel.reducer(channel.authoritative.state, accepted.action)
        if (
            not isinstance(next_state, dict)
            or json_bytes(next_state) > self._options.reducer_bounds.max_state_bytes
        ):
            channel.degraded = True
            channel.diagnostic = "authoritative stream exceeded the state byte bound"
            self._post_frame(channel)
            return StreamResult.UNKNOWN_CHANNEL
        channel.authoritative = ChannelSnapshot(
            channel.uri, accepted.sequence, next_state
        )
        if pending_hit is not None:
            # Origin reconciliation (client id plus ordinal): the provisional
            # entry is discarded when the authoritative stream delivers it.
            channel.pending.pop(pending_hit)
        self._recompute_provisional(channel)
        self._post_frame(channel)
        return StreamResult.APPLIED

    def apply_catch_up(
        self, catch_up: ChannelCatchUp
    ) -> tuple[ChannelAction, ...] | None:
        """Snapshot catch-up on reconnect: replaces the authoritative state,
        discards pending entries the host accepted, rebases the survivors
        onto the new head, and returns them for resubmission."""
        channel = self._channels.get(catch_up.snapshot.uri)
        if channel is None:
            return None
        previous = 0
        for accepted in catch_up.actions:
            if accepted.sequence > catch_up.snapshot.sequence or (
                previous != 0 and accepted.sequence <= previous
            ):
                raise AhpError("catch-up stream must be ordered within the snapshot")
            previous = accepted.sequence
        channel.authoritative = catch_up.snapshot
        accepted_origins = {accepted.action.origin for accepted in catch_up.actions}
        channel.pending = [
            pending
            for pending in channel.pending
            if pending.origin not in accepted_origins
        ]
        resubmit = tuple(
            ChannelAction(
                pending.origin,
                catch_up.snapshot.sequence,
                pending.kind,
                pending.payload,
            )
            for pending in channel.pending
        )
        channel.pending = list(resubmit)
        self._recompute_provisional(channel)
        self._post_frame(channel)
        return resubmit

    def propose_action(
        self, channel_uri: str, kind: str, payload: Mapping[str, Any]
    ) -> ChannelAction | None:
        """Write-ahead optimistic action (AVUI-AHP-005): reduces the
        provisional state at once, tags the origin triple, and returns the
        action for the transport to send. None when the channel is unknown,
        degraded (read-only), or the pending bound is full."""
        channel = self._channels.get(channel_uri)
        if channel is None or channel.degraded:
            return None
        if len(channel.pending) >= self._options.reducer_bounds.max_pending_actions:
            return None
        action = ChannelAction(
            ActionOrigin(self._own_client_id, channel.next_ordinal),
            channel.authoritative.sequence,
            kind,
            payload,
        )
        channel.next_ordinal += 1
        channel.pending.append(action)
        self._recompute_provisional(channel)
        self._post_frame(channel)
        return action

    def apply_rejection(
        self,
        channel_uri: str,
        origin: ActionOrigin,
        error: StructuredControlError,
        trace_id: str,
    ) -> bool:
        """Stale rejection from the host: rolls the provisional effect back
        by re-reducing the authoritative state plus the surviving pending
        queue, and records the rejection for surfacing (AVUI-AHP-011)."""
        channel = self._channels.get(channel_uri)
        if channel is None:
            return False
        hit = next(
            (
                index
                for index, pending in enumerate(channel.pending)
                if pending.origin == origin
            ),
            None,
        )
        if hit is None:
            return False
        channel.pending.pop(hit)
        self._recompute_provisional(channel)
        self._record_rejection(channel.uri, origin, error, trace_id)
        self._post_frame(channel)
        return True

    def _record_rejection(
        self,
        channel: str,
        origin: ActionOrigin,
        error: StructuredControlError,
        trace_id: str,
    ) -> None:
        if len(self._rejections) >= MAX_AHP_ACTION_AUDIT_RECORDS:
            self._rejections.pop(0)
        self._rejections.append(AhpRejectionRecord(channel, origin, error, trace_id))

    def last_accepted_sequences(self) -> dict[str, int]:
        """Reconnect: the transport presents these per-channel heads at
        initialize."""
        return {
            uri: channel.authoritative.sequence
            for uri, channel in self._channels.items()
        }

    def channel_state(self, uri: str) -> Mapping[str, Any] | None:
        channel = self._channels.get(uri)
        return None if channel is None else channel.provisional

    def frame_payload(self, uri: str) -> dict[str, Any]:
        """The provider-backed projection the application renders;
        provisional entries are visibly marked (AVUI-AHP-005)."""
        channel = self._channels.get(uri)
        if channel is None:
            raise AhpError("unknown AHP channel")
        return {
            "channel": channel.uri,
            "sequence": channel.authoritative.sequence,
            "state": channel.provisional,
            "provisional": [pending.origin.to_json() for pending in channel.pending],
            "degraded": channel.degraded,
            "diagnostic": channel.diagnostic,
        }

    def is_provisional(self, uri: str, ordinal: int) -> bool:
        channel = self._channels.get(uri)
        if channel is None:
            return False
        return any(
            pending.origin.client_id == self._own_client_id
            and pending.origin.ordinal == ordinal
            for pending in channel.pending
        )

    def provisional_origins(self, uri: str) -> tuple[ActionOrigin, ...]:
        channel = self._channels.get(uri)
        if channel is None:
            return ()
        return tuple(pending.origin for pending in channel.pending)

    def channel_head(self, uri: str) -> int:
        channel = self._channels.get(uri)
        return 0 if channel is None else channel.authoritative.sequence

    def set_ui_local(self, key: str, value: object) -> None:
        """UI-local tier (scroll offsets, composer drafts): owned by the
        terminal, never synchronized into channels."""
        if not isinstance(key, str) or not key or len(key) > 128 or "\x00" in key:
            raise AhpError("ui-local key must be bounded valid text")
        if json_bytes(value) > MAX_ACTION_PAYLOAD_BYTES:
            raise AhpError("ui-local value exceeds the byte bound")
        self._ui_local[key] = value

    @property
    def ui_local(self) -> Mapping[str, Any]:
        return self._ui_local

    @property
    def negotiated_version(self) -> SemanticVersion | None:
        return self._negotiated

    def channel_statuses(self) -> tuple[AhpChannelStatus, ...]:
        return tuple(
            AhpChannelStatus(channel.uri, True, channel.degraded, channel.diagnostic)
            for uri in self._channel_order
            for channel in (self._channels[uri],)
        )

    @property
    def rejections(self) -> tuple[AhpRejectionRecord, ...]:
        return tuple(self._rejections)

    @property
    def dropped_frames(self) -> int:
        return self._dropped_frames
