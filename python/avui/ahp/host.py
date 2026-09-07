"""AHP embedded-host adapter core (AVUI-AHP-001/002/007…012/014): the
application embeds an AHP host that owns authoritative, immutable channel
state; clients never mutate channel state except by submitting actions.

The adapter consumes the C1 adapter-host seam: every peer relationship is
exactly one control session (connect → authenticate → activate, with
reconnect grace inside the adapter before the ordinary teardown path), and
application-authoritative state is projected into channels only through
per-request rechecked AdapterSessionApi submissions — never through a side
channel. Wire transports are owned by the transport layer (AVUI-AHP-013);
this core is transport-agnostic and speaks in PeerMessage documents
delivered through an injected sink.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from avui.control.adapter_host import AdapterDescriptor, AdapterSessionApi
from avui.control.dispatcher import ControlOutcome, StructuredControlError
from avui.control.envelope import ControlEnvelope, ControlErrorCode
from avui.control.session import (
    CapabilityGrant,
    ClientIdentity,
    SessionActivation,
    SessionAdapter,
    SessionState,
)

from .channel import (
    ChannelCatchUp,
    ChannelLog,
    PeerMessage,
)
from .reducer import (
    HOST_CLIENT_ID,
    MAX_AHP_ACTION_AUDIT_RECORDS,
    MAX_CLIENT_ID_CHARS,
    ActionOrigin,
    ChannelAction,
    ChannelPrecondition,
    ChannelReducer,
    ReducerBounds,
    json_plain,
    sanitize_identifier_component,
)
from .version import (
    AHP_PROTOCOL_VERSION,
    AhpError,
    SemanticVersion,
    VersionRange,
    negotiate_version,
)

_RECONNECT_GRACE_MS: Final = 30_000


def _negotiation_error(message: str) -> StructuredControlError:
    return StructuredControlError(
        ControlErrorCode.UNSUPPORTED_VERSION, "protocol", False, message
    )


def _protocol_error(message: str) -> StructuredControlError:
    return StructuredControlError(
        ControlErrorCode.VALIDATION_FAILED, "protocol", False, message
    )


def _session_error(message: str) -> StructuredControlError:
    return StructuredControlError(
        ControlErrorCode.SESSION_NOT_ACTIVE, "capability", True, message
    )


@dataclass(frozen=True, slots=True)
class AhpHostOptions:
    supported: VersionRange = field(
        default_factory=lambda: VersionRange.pinned(SemanticVersion(0, 8, 0))
    )
    max_channels: int = 16
    max_subscriptions_per_peer: int = 16
    reconnect_grace_ms: int = _RECONNECT_GRACE_MS
    reducer_bounds: ReducerBounds = field(default_factory=ReducerBounds)

    def __post_init__(self) -> None:
        if not isinstance(self.supported, VersionRange):
            raise TypeError("host supported range must be a VersionRange")
        if not isinstance(self.reducer_bounds, ReducerBounds):
            raise TypeError("host reducer bounds must be ReducerBounds")
        if type(self.max_channels) is not int or not 1 <= self.max_channels <= 256:
            raise AhpError("host channel bound must be within 1..256")
        if (
            type(self.max_subscriptions_per_peer) is not int
            or not 1 <= self.max_subscriptions_per_peer <= 64
        ):
            raise AhpError("host per-peer subscription bound must be within 1..64")
        if (
            type(self.reconnect_grace_ms) is not int
            or not 0 <= self.reconnect_grace_ms <= 600_000
        ):
            raise AhpError("reconnect grace must be within 0..600000 ms")


@dataclass(frozen=True, slots=True)
class AhpChannelDeclaration:
    """Channel declaration served during negotiation (AVUI-AHP-009)."""

    uri: str
    stability_index: int = 0
    degraded: bool = False

    def to_json(self) -> dict[str, object]:
        return {
            "uri": self.uri,
            "stabilityIndex": self.stability_index,
            "degraded": self.degraded,
        }


@dataclass(frozen=True, slots=True)
class AhpPeerHello:
    """One peer's initialize declaration."""

    identity: ClientIdentity
    client_id: str
    supported: VersionRange = field(
        default_factory=lambda: VersionRange.pinned(SemanticVersion(0, 8, 0))
    )


@dataclass(frozen=True, slots=True)
class AhpNegotiationResult:
    accepted: bool
    negotiated_version: SemanticVersion | None
    session_id: str
    channels: tuple[AhpChannelDeclaration, ...]
    error: StructuredControlError | None


@dataclass(frozen=True, slots=True)
class AhpActionAuditRecord:
    """Bounded action-audit record (acceptance, idempotent duplicate, or
    stale/degraded rejection) correlated by trace id; session-level
    lifecycle stays audited through the ordinary session FSM records of the
    C1 seam."""

    channel: str
    origin: ActionOrigin
    outcome: str  # "accepted" | "duplicate" | "stale" | "rejected"
    sequence: int
    trace_id: str

    def to_json(self) -> dict[str, object]:
        return {
            "channel": self.channel,
            "origin": self.origin.to_json(),
            "outcome": self.outcome,
            "sequence": self.sequence,
            "traceId": self.trace_id,
        }


@dataclass(frozen=True, slots=True)
class AhpPeerView:
    """Oversight projection of one connected peer."""

    client_id: str
    session_id: str
    state: SessionState
    negotiated_version: SemanticVersion | None
    in_grace: bool
    grace_deadline_ms: int
    subscriptions: int

    def to_json(self) -> dict[str, object]:
        return {
            "clientId": self.client_id,
            "sessionId": self.session_id,
            "state": self.state.value,
            "negotiatedVersion": (
                "" if self.negotiated_version is None else str(self.negotiated_version)
            ),
            "inGrace": self.in_grace,
            "graceDeadlineMs": self.grace_deadline_ms,
            "subscriptions": self.subscriptions,
        }


@dataclass(frozen=True, slots=True)
class SubmitOutcome:
    accepted: bool
    duplicate: bool
    sequence: int
    error: StructuredControlError | None


@dataclass(slots=True)
class _Peer:
    client_id: str
    session_id: str
    identity: ClientIdentity
    negotiated: SemanticVersion | None = None
    token: str | None = None
    in_grace: bool = False
    grace_deadline_ms: int = 0
    subscriptions: list[str] = field(default_factory=list)
    last_ordinal: dict[str, int] = field(default_factory=dict)


PeerSink = Callable[[str, dict[str, Any]], None]


class AhpHostCore:
    """Transport-agnostic embedded AHP host adapter (control.ControlAdapter
    protocol)."""

    def __init__(
        self,
        options: AhpHostOptions | None = None,
        *,
        origin: str = "same-user",
        name: str = "avui-ahp-host",
    ) -> None:
        self._options = options or AhpHostOptions()
        self._descriptor = AdapterDescriptor(
            name, AHP_PROTOCOL_VERSION, SessionAdapter.AHP, origin
        )
        self._api: AdapterSessionApi | None = None
        self._sink: PeerSink | None = None
        self._channel_order: list[str] = []
        self._channels: dict[str, ChannelLog] = {}
        self._peer_order: list[str] = []
        self._peers: dict[str, _Peer] = {}
        self._action_audit: list[AhpActionAuditRecord] = []
        self._host_ordinal = 0
        self._projection_sequence = 0
        self._next_session_epoch = 0

    # control.ControlAdapter protocol
    def descriptor(self) -> AdapterDescriptor:
        return self._descriptor

    def start(self, api: AdapterSessionApi) -> None:
        self._api = api

    def stop(self) -> None:
        """Idempotent. The C1 host has already torn the peer sessions down
        through the ordinary session cleanup path before invoking stop()."""
        self._api = None
        self._peers.clear()
        self._peer_order.clear()

    @property
    def running(self) -> bool:
        return self._api is not None and self._api.running()

    def add_channel(
        self,
        uri: str,
        stability_index: int,
        reducer: ChannelReducer,
        precondition: ChannelPrecondition | None = None,
        initial_state: Mapping[str, Any] | None = None,
        initial_sequence: int = 0,
    ) -> ChannelLog:
        if uri in self._channels:
            raise AhpError("channel is already registered")
        if len(self._channels) >= self._options.max_channels:
            raise AhpError("host channel bound is full")
        channel = ChannelLog(
            uri,
            stability_index,
            reducer,
            precondition,
            initial_state,
            self._options.reducer_bounds,
            initial_sequence,
        )
        self._channels[channel.uri] = channel
        self._channel_order.append(channel.uri)
        return channel

    def find_channel(self, uri: str) -> ChannelLog | None:
        return self._channels.get(uri)

    def _require_channel(self, uri: str) -> ChannelLog:
        channel = self._channels.get(uri)
        if channel is None:
            raise AhpError("unknown AHP channel")
        return channel

    def set_channel_degraded(
        self, uri: str, degraded: bool, diagnostic: str = ""
    ) -> None:
        channel = self._require_channel(uri)
        channel.set_degraded(degraded, diagnostic)
        self._broadcast(
            channel.uri,
            PeerMessage(
                PeerMessage.TYPE_CHANNEL_DEGRADED,
                channel.uri,
                degraded=degraded,
                diagnostic=channel.degradation_diagnostic,
            ).to_json(),
        )

    def set_peer_sink(self, sink: PeerSink | None) -> None:
        self._sink = sink

    def _require_active_peer(self, client_id: str) -> _Peer:
        if self._api is None or not self._api.running():
            raise AhpError("AHP host adapter is not running")
        peer = self._peers.get(client_id)
        if peer is None or peer.in_grace:
            raise AhpError("AHP peer is not connected")
        session = self._api.find_session(peer.session_id)
        if session is None or session.state is not SessionState.ACTIVE:
            raise AhpError("AHP peer session is not active")
        return peer

    def _record_action_audit(
        self,
        channel: str,
        origin: ActionOrigin,
        outcome: str,
        sequence: int,
        trace_id: str,
    ) -> None:
        if len(self._action_audit) >= MAX_AHP_ACTION_AUDIT_RECORDS:
            self._action_audit.pop(0)
        self._action_audit.append(
            AhpActionAuditRecord(channel, origin, outcome, sequence, trace_id)
        )

    def _deliver(self, client_id: str, message: dict[str, Any]) -> None:
        if self._sink is not None:
            self._sink(client_id, message)

    def _broadcast(self, channel_uri: str, message: dict[str, Any]) -> None:
        if self._sink is None:
            return
        for client_id in self._peer_order:
            peer = self._peers[client_id]
            if not peer.in_grace and channel_uri in peer.subscriptions:
                self._sink(client_id, message)

    def _negotiate(self, peer: _Peer, supported: VersionRange) -> AhpNegotiationResult:
        """Negotiation precedes session admission: the supported-range
        intersection is computed from the initialize hello, so an empty
        intersection establishes no session at all."""
        version = negotiate_version(supported, self._options.supported)
        if version is None:
            return AhpNegotiationResult(
                False,
                None,
                peer.session_id,
                (),
                _negotiation_error("no mutually supported AHP protocol version"),
            )
        peer.negotiated = version
        channels = tuple(
            AhpChannelDeclaration(
                self._channels[uri].uri,
                self._channels[uri].stability_index,
                self._channels[uri].degraded,
            )
            for uri in self._channel_order
        )
        return AhpNegotiationResult(True, version, peer.session_id, channels, None)

    def connect_peer(self, hello: AhpPeerHello, trace_id: str) -> AhpNegotiationResult:
        if self._api is None or not self._api.running():
            raise AhpError("AHP host adapter is not running")
        if not isinstance(hello, AhpPeerHello):
            raise TypeError("peer hello must be an AhpPeerHello")
        if not isinstance(hello.supported, VersionRange):
            raise TypeError("peer supported range must be a VersionRange")
        if (
            not isinstance(hello.client_id, str)
            or not hello.client_id
            or len(hello.client_id) > MAX_CLIENT_ID_CHARS
            or "\x00" in hello.client_id
            or hello.client_id == HOST_CLIENT_ID
        ):
            raise AhpError("peer client id must be bounded valid text")
        # One C1 session per peer: a fresh connection supersedes a live one.
        if hello.client_id in self._peers:
            self.disconnect_peer(hello.client_id, trace_id, "peer superseded")
        peer = _Peer(hello.client_id, "", hello.identity)
        result = self._negotiate(peer, hello.supported)
        if not result.accepted:
            return result
        self._next_session_epoch += 1
        peer.session_id = (
            f"ahp-peer-{sanitize_identifier_component(hello.client_id)}"
            f"-{self._next_session_epoch}"
        )
        self._api.connect(peer.session_id, hello.identity, trace_id)
        self._api.authenticate(peer.session_id, trace_id)
        self._peers[peer.client_id] = peer
        self._peer_order.append(peer.client_id)
        return AhpNegotiationResult(
            True, result.negotiated_version, peer.session_id, result.channels, None
        )

    def activate_peer(
        self,
        client_id: str,
        grants: tuple[CapabilityGrant, ...],
        trace_id: str,
    ) -> SessionActivation:
        peer = self._peers.get(client_id)
        if peer is None or self._api is None:
            raise AhpError("AHP peer is not connected")
        if peer.negotiated is None:
            raise AhpError("AHP peer has not negotiated a protocol version")
        activation = self._api.activate(
            peer.session_id, (str(peer.negotiated),), grants, trace_id
        )
        peer.token = activation.token.value
        return activation

    def peer_transport_lost(
        self, client_id: str, now_ms: int, trace_id: str, reason: str
    ) -> None:
        """Transport loss starts reconnect grace: the session FSM stays
        ACTIVE per the §11.5.3 policy while the peer is marked in-grace.
        sweep_grace disconnects peers whose grace has exhausted through the
        ordinary teardown path (AVUI-CTL-014 equivalence)."""
        peer = self._peers.get(client_id)
        if peer is None:
            return
        if self._options.reconnect_grace_ms == 0:
            self.disconnect_peer(client_id, trace_id, reason)
            return
        peer.in_grace = True
        peer.grace_deadline_ms = now_ms + self._options.reconnect_grace_ms

    def reconnect_peer(
        self, client_id: str, supported: VersionRange, now_ms: int, trace_id: str
    ) -> AhpNegotiationResult:
        """Reconnect inside grace: clears the grace mark and re-verifies the
        version intersection and channel set for the same C1 session."""
        if self._api is None or not self._api.running():
            raise AhpError("AHP host adapter is not running")
        peer = self._peers.get(client_id)
        if peer is None or not peer.in_grace:
            raise AhpError("AHP peer has no interrupted session to resume")
        if now_ms > peer.grace_deadline_ms:
            self.disconnect_peer(client_id, trace_id, "reconnect grace exhausted")
            return AhpNegotiationResult(
                False, None, "", (), _session_error("reconnect grace exhausted")
            )
        peer.in_grace = False
        peer.grace_deadline_ms = 0
        result = self._negotiate(peer, supported)
        if not result.accepted:
            # The resumed session is ACTIVE, so the ordinary teardown applies.
            self.disconnect_peer(
                client_id, trace_id, "AHP version renegotiation failed"
            )
            return result
        return AhpNegotiationResult(
            True, result.negotiated_version, peer.session_id, result.channels, None
        )

    def disconnect_peer(self, client_id: str, trace_id: str, reason: str) -> None:
        peer = self._peers.get(client_id)
        if peer is None or self._api is None:
            return
        if self._api.find_session(peer.session_id) is not None:
            self._api.disconnect(peer.session_id, trace_id, reason)
        self._peers.pop(peer.client_id, None)
        if peer.client_id in self._peer_order:
            self._peer_order.remove(peer.client_id)

    def sweep_grace(self, now_ms: int) -> int:
        """Disconnects grace-exhausted peers; returns how many."""
        exhausted = [
            client_id
            for client_id, peer in self._peers.items()
            if peer.in_grace and now_ms > peer.grace_deadline_ms
        ]
        for client_id in exhausted:
            self.disconnect_peer(
                client_id, f"trace-grace-sweep-{client_id}", "reconnect grace exhausted"
            )
        return len(exhausted)

    def subscribe_peer(
        self, client_id: str, channel_uri: str, last_accepted: int
    ) -> ChannelCatchUp:
        """Subscription is the channel-authorization unit: joining a channel
        delivers its snapshot, then the ordered action stream."""
        peer = self._require_active_peer(client_id)
        channel = self._require_channel(channel_uri)
        if channel.uri not in peer.subscriptions:
            if len(peer.subscriptions) >= self._options.max_subscriptions_per_peer:
                raise AhpError("peer subscription bound is full")
            peer.subscriptions.append(channel.uri)
        return channel.catch_up(last_accepted)

    def unsubscribe_peer(self, client_id: str, channel_uri: str) -> None:
        peer = self._peers.get(client_id)
        if peer is not None and channel_uri in peer.subscriptions:
            peer.subscriptions.remove(channel_uri)

    def submit_peer_action(
        self,
        client_id: str,
        channel_uri: str,
        kind: str,
        payload: Mapping[str, Any],
        ordinal: int,
        base_sequence: int,
        trace_id: str,
    ) -> SubmitOutcome:
        """Client action submission. The peer's session must be ACTIVE and
        not in grace; the ordinal must advance per (peer, channel) unless
        the origin is an idempotent resubmission. Acceptance is broadcast to
        subscribed peers as an ahp.action message; rejections go to the
        submitting peer as ahp.rejected carrying the structured error."""
        try:
            peer = self._require_active_peer(client_id)
            channel = self._require_channel(channel_uri)
        except AhpError as error:
            return SubmitOutcome(False, False, 0, _session_error(str(error)))
        try:
            action = ChannelAction(
                ActionOrigin(client_id, ordinal), base_sequence, kind, payload
            )
        except AhpError as error:
            return SubmitOutcome(False, False, 0, _protocol_error(str(error)))
        last_ordinal = peer.last_ordinal.get(channel.uri, 0)
        known_origin = channel.contains_origin(action.origin)
        if not known_origin and ordinal <= last_ordinal:
            self._record_action_audit(
                channel.uri, action.origin, "rejected", 0, trace_id
            )
            return SubmitOutcome(
                False, False, 0, _protocol_error("action ordinal must advance per peer")
            )
        applied = channel.apply(action)
        assert applied.action is not None
        if not applied.accepted:
            assert applied.error is not None
            self._record_action_audit(
                channel.uri,
                applied.action.action.origin,
                (
                    "stale"
                    if applied.error.code is ControlErrorCode.ACTION_STALE
                    else "rejected"
                ),
                channel.head,
                trace_id,
            )
            self._deliver(
                peer.client_id,
                PeerMessage(
                    PeerMessage.TYPE_REJECTED,
                    channel.uri,
                    trace_id,
                    origin=applied.action.action.origin,
                    error=applied.error,
                ).to_json(),
            )
            return SubmitOutcome(False, False, 0, applied.error)
        if not applied.duplicate:
            peer.last_ordinal[channel.uri] = ordinal
        self._record_action_audit(
            channel.uri,
            applied.action.action.origin,
            "duplicate" if applied.duplicate else "accepted",
            applied.action.sequence,
            trace_id,
        )
        message = PeerMessage(
            PeerMessage.TYPE_ACTION,
            channel.uri,
            trace_id,
            action=applied.action,
        ).to_json()
        if applied.duplicate:
            self._deliver(peer.client_id, message)
        else:
            self._broadcast(channel.uri, message)
        return SubmitOutcome(True, applied.duplicate, applied.action.sequence, None)

    def apply_host_action(
        self,
        channel_uri: str,
        kind: str,
        payload: Mapping[str, Any],
        trace_id: str,
    ) -> SubmitOutcome:
        """Host-originated (application) action on a channel it owns."""
        channel = self.find_channel(channel_uri)
        if channel is None:
            return SubmitOutcome(
                False, False, 0, _protocol_error("unknown AHP channel")
            )
        self._host_ordinal += 1
        applied = channel.apply(
            ChannelAction(
                ActionOrigin(HOST_CLIENT_ID, self._host_ordinal),
                channel.head,
                kind,
                payload,
            )
        )
        assert applied.action is not None
        if not applied.accepted:
            assert applied.error is not None
            self._record_action_audit(
                channel.uri,
                applied.action.action.origin,
                "rejected",
                channel.head,
                trace_id,
            )
            return SubmitOutcome(False, False, 0, applied.error)
        self._record_action_audit(
            channel.uri,
            applied.action.action.origin,
            "accepted",
            applied.action.sequence,
            trace_id,
        )
        self._broadcast(
            channel.uri,
            PeerMessage(
                PeerMessage.TYPE_ACTION, channel.uri, trace_id, action=applied.action
            ).to_json(),
        )
        return SubmitOutcome(True, False, applied.action.sequence, None)

    def project_get(
        self,
        client_id: str,
        channel_uri: str,
        target: str,
        trace_id: str,
        completion: Callable[[ControlOutcome], None],
    ) -> bool:
        """Application-authoritative → channel projection through the
        neutral seam: submits a bounded `get` envelope on behalf of the peer
        (its session, its grants, per-request rechecks) and folds the result
        into the channel as a host-origin `channel.state` action."""
        peer = self._peers.get(client_id)
        if self._api is None or peer is None or peer.token is None:
            completion(
                ControlOutcome(
                    id="ahp-projection-unadmitted",
                    trace_id=trace_id,
                    error=_session_error("AHP peer is not connected or not active"),
                )
            )
            return True
        self._projection_sequence += 1
        envelope = ControlEnvelope.from_json(
            {
                "envelope": "avui.control/v1",
                "id": f"ahp-projection-{self._projection_sequence}",
                "method": "get",
                "target": target,
                "arguments": {},
                "traceId": trace_id,
                "sessionId": peer.session_id,
                "capabilityToken": peer.token,
            }
        )

        def folded(outcome: ControlOutcome) -> None:
            if outcome.ok and outcome.result is not None:
                self.apply_host_action(
                    channel_uri,
                    "channel.state",
                    {"result": json_plain(outcome.result)},
                    trace_id,
                )
            completion(outcome)

        return self._api.submit(envelope, folded)

    def peers(self) -> tuple[AhpPeerView, ...]:
        views = []
        for client_id in self._peer_order:
            peer = self._peers[client_id]
            session = (
                None if self._api is None else self._api.find_session(peer.session_id)
            )
            views.append(
                AhpPeerView(
                    peer.client_id,
                    peer.session_id,
                    SessionState.DISCONNECTED if session is None else session.state,
                    peer.negotiated,
                    peer.in_grace,
                    peer.grace_deadline_ms,
                    len(peer.subscriptions),
                )
            )
        return tuple(views)

    @property
    def action_audit(self) -> tuple[AhpActionAuditRecord, ...]:
        return tuple(self._action_audit)

    def negotiated_version(self, client_id: str) -> SemanticVersion | None:
        peer = self._peers.get(client_id)
        return None if peer is None else peer.negotiated
