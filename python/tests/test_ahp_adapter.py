"""AHP adapter-core tests through the C1 adapter-host seam: enablement
gating, one control session per peer, SemVer negotiation, reconnect grace
and exhaustion, the §11.5.3 reconnect corpus end to end, multi-client
ordering, channel degradation, authority-tier separation, and projection of
application-authoritative state through the neutral dispatcher
(AVUI-AHP-001…012/014). Shares the exact corpus of tests/ahp with the
AVUI/C++ suite (AVUI-AHP-015).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from avui.ahp import (
    AcceptedAction,
    AhpChannelDeclaration,
    AhpChannelExpectation,
    AhpClientCore,
    AhpError,
    AhpHostCore,
    AhpHostHello,
    AhpHostOptions,
    AhpNegotiationResult,
    AhpPeerHello,
    ChannelAction,
    ChannelSnapshot,
    PeerMessage,
    SemanticVersion,
    StreamResult,
    VersionRange,
)
from avui.control import (
    AdapterHost,
    AdapterHostError,
    ApprovalRegistry,
    AuditLog,
    CapabilityGrant,
    CapabilityPolicyEngine,
    ClientIdentity,
    CommandInvocationAdmission,
    ControlAdapter,
    ControlDispatcher,
    ControlErrorCode,
    ControlOutcome,
    GrantId,
    InspectionReport,
    ObjectState,
    SessionAdapter,
    SessionRegistry,
    SessionState,
    WatchSnapshot,
)
from avui.core.persistence import JsonValue
from avui.runtime import Event, EventEmitter, RuntimeQueue, Scheduler, VirtualClock

CORPUS_DIR = Path(__file__).resolve().parents[2] / "tests" / "ahp"
CHANNEL = "ahp://session/s1/channel/transcript"


def load_corpus(name: str) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(
        (CORPUS_DIR / name).read_text(encoding="utf-8")
    )
    return document


def transcript_reducer(
    state: Mapping[str, Any], action: ChannelAction
) -> dict[str, Any]:
    """Canonical transcript reducer, identical to the C++ side."""
    messages = [dict(message) for message in state.get("messages", [])]
    system = [dict(note) for note in state.get("system", [])]
    if action.kind == "message.append":
        messages.append(
            {
                "id": action.payload["id"],
                "text": action.payload["text"],
                "origin": action.origin.to_json(),
            }
        )
    elif action.kind == "message.retract":
        messages = [
            message for message in messages if message["id"] != action.payload["id"]
        ]
    elif action.kind == "system.note":
        system.append(dict(action.payload))
    return {"messages": messages, "system": system}


def transcript_precondition(state: Mapping[str, Any], action: ChannelAction) -> bool:
    if action.kind != "message.retract":
        return True
    for message in state.get("messages", []):
        if message["id"] == action.payload["id"]:
            return not message.get("pinned", False)
    return False


class FakeResolver:
    """Canned resolver: the AHP tests prove adapter flow through the neutral
    dispatcher, not resolver behavior."""

    def inspect(self, canonical_target: str) -> InspectionReport:
        return InspectionReport(
            "app", "demo", "fake inspection", (f"{canonical_target}/view/main",)
        )

    def list(self, canonical_scope: str) -> tuple[str, ...]:
        return (f"{canonical_scope}/view/main",)

    def get(self, canonical_target: str) -> ObjectState:
        return ObjectState("widget", "status", canonical_target, {"value": "ok"})

    def watch_snapshot(self, canonical_target: str) -> WatchSnapshot:
        return WatchSnapshot("widget", "status", canonical_target, {"value": "ok"})

    def command_invocation_admission(
        self, canonical_target: str, arguments: dict[str, JsonValue]
    ) -> CommandInvocationAdmission:
        return CommandInvocationAdmission("command.invoke", canonical_target, arguments)

    def property_set(
        self, canonical_target: str, property_name: str, value: JsonValue
    ) -> None:
        return None

    def focus_set(self, canonical_target: str) -> None:
        return None

    def provider_refresh(self, canonical_target: str, run_id: str) -> None:
        return None

    def binding_update(self, canonical_target: str) -> None:
        return None

    def scroll_to(
        self,
        canonical_target: str,
        row: int | None,
        column: int,
        anchor: JsonValue | None,
    ) -> None:
        return None

    def selection_apply(
        self, canonical_target: str, ranges: tuple[JsonValue, ...]
    ) -> None:
        return None

    def input_inject(
        self,
        canonical_target: str,
        events: tuple[dict[str, JsonValue], ...],
        trace_id: str,
    ) -> None:
        return None

    def command_invoke(
        self,
        canonical_target: str,
        arguments: dict[str, JsonValue],
        trace_id: str,
        admission: CommandInvocationAdmission,
        completion: Any,
    ) -> None:
        return None

    def command_cancel(self, correlation_id: str, reason: str) -> bool:
        return True

    def model_export(
        self,
        canonical_target: str,
        request: Any,
        correlation_id: str,
        completion: Any,
    ) -> None:
        return None

    def model_export_cancel(self, correlation_id: str, reason: str) -> bool:
        return True

    def snapshot_capture(
        self, canonical_target: str, correlation_id: str, completion: Any
    ) -> None:
        return None

    def snapshot_restore(
        self,
        canonical_target: str,
        snapshot_address: str,
        correlation_id: str,
        completion: Any,
    ) -> None:
        return None

    def snapshot_cancel(self, correlation_id: str, reason: str) -> bool:
        return True

    def lifecycle_control(
        self, canonical_target: str, action: str, reason: str, trace_id: str
    ) -> None:
        return None


class Harness:
    def __init__(self) -> None:
        self.queue = RuntimeQueue()
        self.clock = VirtualClock()
        self.scheduler = Scheduler(self.clock, self.queue)
        self.sequence = 0
        self.events: list[Event] = []
        self.next_token = 0

        def next_sequence() -> int:
            self.sequence += 1
            return self.sequence

        def token_factory() -> str:
            self.next_token += 1
            return f"capt_deterministic_token_{self.next_token:04d}"

        self.emitter = EventEmitter(next_sequence, self.clock, "ahp-test")
        self.audit = AuditLog()
        self.approvals = ApprovalRegistry(
            "avui://app/demo",
            self.scheduler,
            self.emitter,
            self.events.append,
            audit=self.audit,
        )
        self.sessions = SessionRegistry(
            "avui://app/demo",
            self.scheduler,
            self.emitter,
            self.events.append,
            approvals=self.approvals,
            token_factory=token_factory,
            audit=self.audit,
        )
        self.resolver = FakeResolver()
        self.policy = CapabilityPolicyEngine(None)
        self.dispatcher = ControlDispatcher(
            self.queue,
            self.scheduler,
            self.resolver,
            sessions=self.sessions,
            approvals=self.approvals,
            audit=self.audit,
            policy=self.policy,
        )
        self.host = AdapterHost(
            "avui://app/demo",
            self.queue,
            self.scheduler,
            self.sessions,
            self.approvals,
            self.dispatcher,
            audit=self.audit,
        )

    def enable_and_start(self, adapter: ControlAdapter) -> None:
        self.host.register_adapter(adapter)
        self.host.set_enabled(adapter.descriptor().name, True, "author")
        self.host.start(adapter.descriptor().name)


def peer_identity(name: str) -> ClientIdentity:
    return ClientIdentity(name, "1.0", "ipc", "same-user")


def read_grants() -> tuple[CapabilityGrant, ...]:
    return (
        CapabilityGrant(GrantId.TREE_READ, "*"),
        CapabilityGrant(GrantId.STATE_READ, "*"),
    )


class Wire:
    """In-memory stand-in for the AT wire layer: host peer-sink documents
    are parked per client and pumped into the client core as parsed
    PeerMessages."""

    def __init__(self) -> None:
        self.inbox: dict[str, list[dict[str, Any]]] = {}

    def box(self, client_id: str) -> list[dict[str, Any]]:
        return self.inbox.setdefault(client_id, [])

    def pump(self, client: AhpClientCore, client_id: str) -> tuple[ChannelAction, ...]:
        resubmit: tuple[ChannelAction, ...] = ()
        box = self.box(client_id)
        for document in box:
            message = PeerMessage.from_json(document)
            if message.type == PeerMessage.TYPE_ACTION:
                assert message.action is not None
                client.apply_authoritative_action(message.channel, message.action)
            elif message.type == PeerMessage.TYPE_REJECTED:
                assert message.origin is not None and message.error is not None
                client.apply_rejection(
                    message.channel, message.origin, message.error, message.trace_id
                )
            elif message.type == PeerMessage.TYPE_SNAPSHOT:
                assert message.snapshot is not None
                client.apply_snapshot(message.snapshot)
            elif message.type == PeerMessage.TYPE_CATCH_UP:
                assert message.catch_up is not None
                result = client.apply_catch_up(message.catch_up)
                assert result is not None
                resubmit = result
        box.clear()
        return resubmit


def make_host(
    harness: Harness, options: AhpHostOptions | None = None
) -> tuple[AhpHostCore, Wire]:
    wire = Wire()
    core = AhpHostCore(options)
    core.add_channel(
        CHANNEL,
        1,
        transcript_reducer,
        transcript_precondition,
        {"messages": [], "system": []},
    )
    core.set_peer_sink(lambda client_id, message: wire.box(client_id).append(message))
    harness.enable_and_start(core)
    return core, wire


def connect_and_activate(
    core: AhpHostCore, client_id: str, trace_seed: str
) -> AhpNegotiationResult:
    negotiation = core.connect_peer(
        AhpPeerHello(
            peer_identity(f"client-{client_id}"),
            client_id,
            VersionRange.pinned(SemanticVersion(0, 8, 0)),
        ),
        f"trace-connect-{trace_seed}",
    )
    assert negotiation.accepted, negotiation.error.message if negotiation.error else ""
    core.activate_peer(client_id, read_grants(), f"trace-activate-{trace_seed}")
    return negotiation


class TestHostAdapter:
    def test_disabled_by_default_and_start_requires_enablement(self) -> None:
        harness = Harness()
        core = AhpHostCore()
        harness.host.register_adapter(core)
        assert core.descriptor().session_adapter is SessionAdapter.AHP
        assert core.descriptor().version == "0.8.0"
        assert not harness.host.is_enabled(core.descriptor().name)
        with pytest.raises(AdapterHostError):
            harness.host.start(core.descriptor().name)
        with pytest.raises(AhpError):
            connect_and_activate(core, "C", "x")
        harness.host.set_enabled(core.descriptor().name, True, "author")
        harness.host.start(core.descriptor().name)
        assert harness.host.is_running(core.descriptor().name)
        assert core.running

    def test_negotiation_failure_establishes_no_session(self) -> None:
        # Covers AVUI-AHP-008: initialize-time SemVer negotiation
        # failure establishes no session.
        harness = Harness()
        core, _wire = make_host(harness)
        result = core.connect_peer(
            AhpPeerHello(
                peer_identity("client-E"),
                "E",
                VersionRange.pinned(SemanticVersion(0, 9, 0)),
            ),
            "trace-neg-fail",
        )
        assert not result.accepted
        assert result.error is not None
        assert result.error.code is ControlErrorCode.UNSUPPORTED_VERSION
        # Negotiation precedes session admission: no session, no peer, no
        # authority was ever established for the incompatible client.
        assert result.session_id == ""
        assert core.peers() == ()
        assert harness.host.snapshot(core.descriptor().name).sessions == ()

    def test_one_session_per_peer_and_supersede(self) -> None:
        # Covers AVUI-AHP-014: one §11.2.2 agent session per peer, and
        # the superseded session is torn down through the ordinary path.
        harness = Harness()
        core, _wire = make_host(harness)
        first = connect_and_activate(core, "C", "1")
        second = connect_and_activate(core, "C", "2")
        assert first.session_id != second.session_id
        # The superseded session is torn down through the ordinary path
        # (disconnected sessions leave the registry); exactly one live
        # session remains for the peer.
        assert harness.sessions.find(first.session_id) is None
        second_session = harness.sessions.find(second.session_id)
        assert second_session is not None
        assert second_session.state is SessionState.ACTIVE
        peers = core.peers()
        assert len(peers) == 1
        assert peers[0].session_id == second.session_id
        assert peers[0].state is SessionState.ACTIVE
        assert core.negotiated_version("C") == SemanticVersion(0, 8, 0)

    def test_session_gating_around_grace(self) -> None:
        # Covers AVUI-AHP-014: reconnect handling within the grace
        # policy, and exhaustion sweeps to full session teardown.
        harness = Harness()
        core, _wire = make_host(harness)
        negotiation = connect_and_activate(core, "C", "g")
        core.subscribe_peer("C", CHANNEL, 0)

        core.peer_transport_lost("C", 1_000, "trace-drop", "ipc closed")
        peers = core.peers()
        assert len(peers) == 1 and peers[0].in_grace
        assert peers[0].state is SessionState.ACTIVE
        during_grace = core.submit_peer_action(
            "C",
            CHANNEL,
            "message.append",
            {"id": "c1", "text": "x"},
            1,
            0,
            "trace-during-grace",
        )
        assert not during_grace.accepted
        assert during_grace.error is not None
        assert during_grace.error.code is ControlErrorCode.SESSION_NOT_ACTIVE
        with pytest.raises(AhpError):
            core.subscribe_peer("C", CHANNEL, 0)

        # Grace exhaustion disconnects through the ordinary session
        # teardown; disconnected sessions leave the registry.
        assert core.sweep_grace(1_050) == 0
        assert core.sweep_grace(31_001) == 1
        assert core.peers() == ()
        assert harness.sessions.find(negotiation.session_id) is None
        with pytest.raises(AhpError):
            core.reconnect_peer(
                "C",
                VersionRange.pinned(SemanticVersion(0, 8, 0)),
                31_002,
                "trace-late",
            )

    def test_multi_client_ordering_and_convergence(self) -> None:
        # Covers AVUI-AHP-011: the stale rejection carries the current
        # head so the client can roll back its provisional effect.
        harness = Harness()
        core, wire = make_host(harness)
        connect_and_activate(core, "C", "c")
        connect_and_activate(core, "D", "d")
        core.subscribe_peer("C", CHANNEL, 0)
        core.subscribe_peer("D", CHANNEL, 0)

        c1 = core.submit_peer_action(
            "C",
            CHANNEL,
            "message.append",
            {"id": "c1", "text": "first"},
            1,
            0,
            "trace-c1",
        )
        assert c1.accepted and c1.sequence == 1
        d1 = core.submit_peer_action(
            "D",
            CHANNEL,
            "message.append",
            {"id": "d1", "text": "second"},
            1,
            0,
            "trace-d1",
        )
        assert not d1.accepted
        assert d1.error is not None
        assert d1.error.code is ControlErrorCode.ACTION_STALE
        assert d1.error.context == {"currentHead": 1}
        d1_rebased = core.submit_peer_action(
            "D",
            CHANNEL,
            "message.append",
            {"id": "d1", "text": "second"},
            1,
            1,
            "trace-d1r",
        )
        assert d1_rebased.accepted and d1_rebased.sequence == 2

        # Both subscribed peers saw the same ordered action stream; D
        # additionally received the stale rejection for its first attempt.
        def actions_of(box: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return [
                document
                for document in box
                if document["type"] == PeerMessage.TYPE_ACTION
            ]

        assert len(wire.box("D")) == 3
        assert wire.box("D")[1]["type"] == PeerMessage.TYPE_REJECTED
        assert len(actions_of(wire.box("C"))) == 2
        assert actions_of(wire.box("C")) == actions_of(wire.box("D"))

        # An ordinal that regressed below the peer's watermark without
        # naming a known origin is a replay attempt: rejected.
        replay = core.submit_peer_action(
            "C",
            CHANNEL,
            "message.append",
            {"id": "cX", "text": "replay"},
            0,
            2,
            "trace-replay",
        )
        assert not replay.accepted
        assert replay.error is not None
        assert replay.error.code is ControlErrorCode.VALIDATION_FAILED

    def test_degraded_channel_rejects_actions_but_serves_snapshots(self) -> None:
        # Covers AVUI-AHP-009: the degraded channel is read-only with
        # a diagnostic, while snapshots still serve.
        harness = Harness()
        core, wire = make_host(harness)
        connect_and_activate(core, "C", "c")
        core.subscribe_peer("C", CHANNEL, 0)
        wire.box("C").clear()

        core.set_channel_degraded(CHANNEL, True, "stability index advanced")
        outcome = core.submit_peer_action(
            "C",
            CHANNEL,
            "message.append",
            {"id": "c1", "text": "x"},
            1,
            0,
            "trace-degraded",
        )
        assert not outcome.accepted
        assert outcome.error is not None
        assert outcome.error.code is ControlErrorCode.VALIDATION_FAILED
        box = wire.box("C")
        assert [document["type"] for document in box] == [
            PeerMessage.TYPE_CHANNEL_DEGRADED,
            PeerMessage.TYPE_REJECTED,
        ]
        catch_up = core.subscribe_peer("C", CHANNEL, 0)
        assert catch_up.snapshot.uri == CHANNEL

    def test_projection_flows_through_the_neutral_seam(self) -> None:
        harness = Harness()
        core, _wire = make_host(harness)
        connect_and_activate(core, "C", "c")

        outcomes: list[ControlOutcome] = []
        assert core.project_get(
            "C",
            CHANNEL,
            "avui://app/demo/view/main/widget/status",
            "trace-project",
            outcomes.append,
        )
        harness.queue.drain()
        assert len(outcomes) == 1
        assert outcomes[0].ok, outcomes[0].to_json()
        assert harness.dispatcher.counters.accepted == 1
        # The result was folded into the channel as a host-origin action.
        channel = core.find_channel(CHANNEL)
        assert channel is not None and channel.head == 1
        catch_up = channel.catch_up(0)
        assert len(catch_up.actions) == 1
        assert catch_up.actions[0].action.kind == "channel.state"
        assert catch_up.actions[0].action.origin.client_id == "host"

        # A peer-less projection fails closed through the seam error path.
        rejected: list[ControlOutcome] = []
        assert core.project_get(
            "ghost",
            CHANNEL,
            "avui://app/demo/view/main/widget/status",
            "trace-ghost",
            rejected.append,
        )
        assert len(rejected) == 1
        assert not rejected[0].ok
        assert rejected[0].error is not None
        assert rejected[0].error.code is ControlErrorCode.SESSION_NOT_ACTIVE


def make_client(harness: Harness, own_client_id: str = "C") -> AhpClientCore:
    client = AhpClientCore(
        None, harness.queue, endpoint_origin="local-ipc", own_client_id=own_client_id
    )
    harness.enable_and_start(client)
    return client


class TestClientAdapter:
    def test_stability_mismatch_degrades_read_only(self) -> None:
        # Covers AVUI-AHP-009 and AVUI-AHP-012: the stability check
        # degrades the affected channel read-only with a diagnostic
        # instead of failing the session.
        harness = Harness()
        client = make_client(harness)
        client.attach_channel(AhpChannelExpectation(CHANNEL, 1, transcript_reducer))
        hello = AhpHostHello(
            VersionRange.pinned(SemanticVersion(0, 8, 0)),
            (AhpChannelDeclaration(CHANNEL, 2, False),),
        )
        opened = client.open_host_session(
            peer_identity("embedded-host"), hello, read_grants(), "trace-open"
        )
        assert opened.accepted
        assert len(opened.channels) == 1
        assert opened.channels[0].degraded
        assert "stability index" in opened.channels[0].diagnostic
        # Read-only: snapshots and the stream still land; writes refused.
        assert (
            client.propose_action(CHANNEL, "message.append", {"id": "c1", "text": "x"})
            is None
        )
        assert client.apply_snapshot(
            ChannelSnapshot(CHANNEL, 4, {"messages": [], "system": []})
        )
        assert client.channel_head(CHANNEL) == 4
        session = harness.sessions.find(opened.session_id)
        assert session is not None and session.state is SessionState.ACTIVE
        assert client.negotiated_version == SemanticVersion(0, 8, 0)

    def test_version_mismatch_establishes_no_session(self) -> None:
        # Covers AVUI-AHP-008: client-side negotiation failure
        # establishes no session.
        harness = Harness()
        client = make_client(harness)
        hello = AhpHostHello(VersionRange.pinned(SemanticVersion(0, 7, 0)))
        opened = client.open_host_session(
            peer_identity("embedded-host"), hello, read_grants(), "trace-open-bad"
        )
        assert not opened.accepted
        assert opened.error is not None
        assert opened.error.code is ControlErrorCode.UNSUPPORTED_VERSION
        assert opened.session_id == ""
        assert harness.host.snapshot(client.descriptor().name).sessions == ()

    def test_tiers_stay_separate_and_provisional_is_marked(self) -> None:
        # Covers AVUI-AHP-004 (external channels render through the
        # provider-backed frame projection; user actions go to the
        # host), AVUI-AHP-005 (write-ahead optimism visibly marked
        # provisional), AVUI-AHP-006 (authority tiers stay separate),
        # and AVUI-AHP-007 (frames reach the canvas only as frame
        # inputs through the runtime queue).
        harness = Harness()
        client = make_client(harness)
        client.attach_channel(AhpChannelExpectation(CHANNEL, 1, transcript_reducer))
        hello = AhpHostHello(channels=(AhpChannelDeclaration(CHANNEL, 1, False),))
        opened = client.open_host_session(
            peer_identity("embedded-host"), hello, read_grants(), "trace-open"
        )
        assert opened.accepted
        assert client.apply_snapshot(
            ChannelSnapshot(CHANNEL, 7, {"messages": [], "system": []})
        )

        # UI-local state is owned by the terminal and never synchronized.
        client.set_ui_local("scroll.offset", {"lines": 12})
        assert client.ui_local["scroll.offset"] == {"lines": 12}

        # Write-ahead optimism: the provisional view shows the action, the
        # authoritative head does not move, nothing crosses tiers silently.
        proposed = client.propose_action(
            CHANNEL, "message.append", {"id": "c9", "text": "hi"}
        )
        assert proposed is not None
        assert proposed.base_sequence == 7
        assert client.is_provisional(CHANNEL, 1)
        assert client.channel_head(CHANNEL) == 7
        frame = client.frame_payload(CHANNEL)
        assert len(frame["state"]["messages"]) == 1
        assert len(frame["provisional"]) == 1
        assert frame["sequence"] == 7
        assert "scroll.offset" not in frame

        # Frames reach the application only by draining the runtime queue.
        frames: list[dict[str, Any]] = []
        client.set_frame_observer(lambda _uri, payload: frames.append(payload))
        assert proposed is not None
        client.apply_authoritative_action(CHANNEL, AcceptedAction(8, proposed))
        assert frames == []
        harness.queue.drain()
        assert frames
        assert frames[-1]["sequence"] == 8
        assert frames[-1]["provisional"] == []
        assert not client.is_provisional(CHANNEL, 1)
        assert client.ui_local["scroll.offset"] == {"lines": 12}

    def test_gap_and_duplicate_stream_handling(self) -> None:
        harness = Harness()
        client = make_client(harness)
        client.attach_channel(AhpChannelExpectation(CHANNEL, 1, transcript_reducer))
        hello = AhpHostHello(channels=(AhpChannelDeclaration(CHANNEL, 1, False),))
        opened = client.open_host_session(
            peer_identity("embedded-host"), hello, read_grants(), "trace-open"
        )
        assert opened.accepted

        remote = ChannelAction.from_json(
            {
                "origin": {"clientId": "D", "ordinal": 1},
                "baseSequence": 0,
                "kind": "message.append",
                "payload": {"id": "d1", "text": "hi"},
            }
        )
        # A gap is surfaced, not applied.
        assert (
            client.apply_authoritative_action(CHANNEL, AcceptedAction(3, remote))
            is StreamResult.GAP
        )
        assert client.channel_head(CHANNEL) == 0
        assert (
            client.apply_authoritative_action(CHANNEL, AcceptedAction(1, remote))
            is StreamResult.APPLIED
        )
        assert (
            client.apply_authoritative_action(CHANNEL, AcceptedAction(1, remote))
            is StreamResult.DUPLICATE
        )
        assert (
            client.apply_authoritative_action(
                "ahp://session/s1/channel/ghost", AcceptedAction(1, remote)
            )
            is StreamResult.UNKNOWN_CHANNEL
        )
        assert client.channel_head(CHANNEL) == 1


def test_reconnect_worked_example_corpus() -> None:
    """The §11.5.3 worked example, end to end through both adapter cores and
    the C1 seam, driven by the shared corpus."""
    # Covers AVUI-AHP-010 (reconnect snapshot catch-up and ordered
    # replay from the last accepted sequence), AVUI-AHP-005 (origin
    # carry, rebase, resubmission, rollback), and AVUI-AHP-011 (stale
    # rejection with the current head, provisional discarded).
    corpus = load_corpus("reconnect_corpus.json")
    channel_uri = corpus["channel"]
    harness = Harness()

    wire = Wire()
    host = AhpHostCore(AhpHostOptions(reconnect_grace_ms=30_000))
    # The host already sits at the disconnect-time head (snapshot at a
    # declared sequence, AVUI-AHP-002).
    host.add_channel(
        channel_uri,
        corpus["stabilityIndex"],
        transcript_reducer,
        transcript_precondition,
        corpus["stateAtDisconnect"]["state"],
        corpus["stateAtDisconnect"]["sequence"],
    )
    host.set_peer_sink(lambda client_id, message: wire.box(client_id).append(message))
    harness.enable_and_start(host)

    client = make_client(harness, corpus["clientId"])
    client.attach_channel(
        AhpChannelExpectation(
            channel_uri,
            corpus["stabilityIndex"],
            transcript_reducer,
            # C's ordinal counter is durable: ordinals 1–8 predate the corpus.
            first_ordinal=9,
        )
    )

    # C connects, activates with channel-scoped grants, subscribes at 128.
    negotiation = host.connect_peer(
        AhpPeerHello(
            peer_identity("client-C"),
            corpus["clientId"],
            VersionRange.pinned(SemanticVersion(0, 8, 0)),
        ),
        "trace-c-connect",
    )
    assert negotiation.accepted
    host.activate_peer(
        "C", (CapabilityGrant(GrantId.TREE_READ, channel_uri),), "trace-c-activate"
    )
    opened = client.open_host_session(
        peer_identity("embedded-host"),
        AhpHostHello(channels=negotiation.channels),
        (CapabilityGrant(GrantId.TREE_READ, channel_uri),),
        "trace-c-open",
    )
    assert opened.accepted
    joined = host.subscribe_peer("C", channel_uri, 0)
    assert joined.snapshot.sequence == 128
    assert client.apply_snapshot(joined.snapshot)
    assert client.channel_head(channel_uri) == 128

    # (1) The transport drops; C buffers two write-ahead optimistic entries
    # based on 128, rendered provisional.
    buffered: list[ChannelAction] = []
    for pending in corpus["pendingAtDisconnect"]:
        proposed = client.propose_action(
            channel_uri, pending["kind"], pending["payload"]
        )
        assert proposed is not None
        assert proposed.base_sequence == 128
        buffered.append(proposed)
    assert buffered[0].origin.to_json() == {"clientId": "C", "ordinal": 9}
    assert buffered[1].origin.to_json() == {"clientId": "C", "ordinal": 10}
    assert client.is_provisional(channel_uri, 9)
    assert client.is_provisional(channel_uri, 10)
    host.peer_transport_lost("C", 10_000, "trace-drop", "port closed")
    assert host.peers()[0].state is SessionState.ACTIVE

    # (2) While C is away, D's actions are accepted as 129–131.
    connect_and_activate(host, "D", "d")
    host.subscribe_peer("D", channel_uri, 0)
    for interim in corpus["interimActions"]:
        interim_action = interim["action"]
        outcome = host.submit_peer_action(
            "D",
            channel_uri,
            interim_action["kind"],
            interim_action["payload"],
            interim_action["origin"]["ordinal"],
            interim_action["baseSequence"],
            "trace-interim",
        )
        assert outcome.accepted, outcome.error
        assert outcome.sequence == interim["sequence"]
    # The host has compacted its log: catch-up must be snapshot-first.
    channel_log = host.find_channel(channel_uri)
    assert channel_log is not None
    channel_log.compact()

    # (3) C reconnects inside grace: same C1 session, versions agree.
    renegotiated = host.reconnect_peer(
        "C", VersionRange.pinned(SemanticVersion(0, 8, 0)), 12_000, "trace-reconnect"
    )
    assert renegotiated.accepted
    assert renegotiated.session_id == negotiation.session_id
    assert renegotiated.negotiated_version == SemanticVersion(0, 8, 0)

    # (4) Snapshot catch-up at 131; (5) pending entries absent from the
    # authoritative history are rebased onto 131 and resubmitted.
    catch_up = host.subscribe_peer("C", channel_uri, 128)
    assert catch_up.snapshot.sequence == corpus["snapshot"]["sequence"]
    assert dict(catch_up.snapshot.state) == corpus["snapshot"]["state"]
    resubmit = client.apply_catch_up(catch_up)
    assert resubmit is not None and len(resubmit) == 2
    for action in resubmit:
        assert action.base_sequence == 131

    # (6) C#9 is accepted as 132; the stream delivery discards the
    # provisional entry. C#10 is rejected stale with the current head.
    accepted = host.submit_peer_action(
        "C",
        channel_uri,
        resubmit[0].kind,
        resubmit[0].payload,
        resubmit[0].origin.ordinal,
        resubmit[0].base_sequence,
        "trace-resubmit-9",
    )
    assert accepted.accepted
    assert accepted.sequence == corpus["resubmissions"][0]["expect"]["sequence"]
    wire.pump(client, "C")
    assert not client.is_provisional(channel_uri, 9)
    assert client.channel_head(channel_uri) == 132

    stale = host.submit_peer_action(
        "C",
        channel_uri,
        resubmit[1].kind,
        resubmit[1].payload,
        resubmit[1].origin.ordinal,
        resubmit[1].base_sequence,
        "trace-resubmit-10",
    )
    assert not stale.accepted
    assert stale.error is not None
    assert stale.error.code is ControlErrorCode.ACTION_STALE
    assert stale.error.retryable
    assert stale.error.context == {
        "currentHead": corpus["resubmissions"][1]["expect"]["currentHead"]
    }
    wire.pump(client, "C")

    # (7) Rollback and observable outcomes: exactly the corpus final state
    # on both sides, no provisional entries, the rejection recorded with the
    # resubmission trace id.
    client_state = client.channel_state(channel_uri)
    assert client_state is not None
    assert json.loads(json.dumps(client_state)) == corpus["final"]["state"]
    assert dict(channel_log.state) == corpus["final"]["state"]
    assert channel_log.head == corpus["final"]["head"]
    assert client.provisional_origins(channel_uri) == ()
    assert len(client.rejections) == 1
    assert client.rejections[0].origin.ordinal == 10
    assert client.rejections[0].trace_id == "trace-resubmit-10"
    assert client.rejections[0].error.code is ControlErrorCode.ACTION_STALE

    outcomes = {
        (record.outcome, record.origin.client_id): record
        for record in host.action_audit
    }
    saw_accept = outcomes.get(("accepted", "C"))
    assert saw_accept is not None
    assert saw_accept.sequence == 132
    assert saw_accept.trace_id == "trace-resubmit-9"
    saw_stale = [record for record in host.action_audit if record.outcome == "stale"]
    assert len(saw_stale) == 1
    assert saw_stale[0].trace_id == "trace-resubmit-10"
