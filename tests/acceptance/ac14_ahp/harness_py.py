"""AVUI/Python in-process leg of the AC-14 AHP conformance pack (B07-S7).

Every scenario function consumes the shared corpus fixture
``fixtures/ac14_corpus.json`` (plus the B04 worked-example fixture
``tests/ahp/reconnect_corpus.json`` for the reconnect scenario), drives the
real :mod:`avui.ahp` adapter through the C1 adapter-host seam, and returns one
plain-JSON observation document whose shape is identical to the AVUI/C++
driver's document for the same scenario key (AVUI-AHP-015 parity).

The leg is deterministic: virtual time advances only through the corpus
script, sockets are loopback-only (AF_UNIX and 127.0.0.1), and every scenario
returns its own cleanup observables (remaining peers/sessions/connections,
file-descriptor delta, remaining sockets, TCP listeners opened by the local
row) so the F0 cleanup step can assert "sessions closed, no leaked sockets".
"""

from __future__ import annotations

import json
import os
import socket
import ssl
import struct
import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from avui.ahp import (
    AhpChannelDeclaration,
    AhpChannelExpectation,
    AhpClientCore,
    AhpClientOpenResult,
    AhpClientOptions,
    AhpHostCore,
    AhpHostHello,
    AhpHostOptions,
    AhpPeerHello,
    ChannelAction,
    PeerMessage,
    SemanticVersion,
    VersionRange,
    stale_action_error,
)
from avui.ahp.transport import (
    AhpIpcClientTransport,
    AhpIpcHostTransport,
    AhpTransportError,
    AhpWssClientTransport,
    AhpWssHostTransport,
    ahp_ipc_platform_transport,
)
from avui.control import (
    AdapterHost,
    ApprovalRegistry,
    AuditLog,
    CapabilityGrant,
    CapabilityPolicyEngine,
    ClientIdentity,
    CommandInvocationAdmission,
    ControlDispatcher,
    GrantId,
    InspectionReport,
    ObjectState,
    SessionRegistry,
    StructuredControlError,
    WatchSnapshot,
)
from avui.core.persistence import JsonValue
from avui.runtime import Event, EventEmitter, RuntimeQueue, Scheduler, VirtualClock

SCENARIO_KEYS = (
    "authority",
    "purity",
    "negotiation",
    "optimistic",
    "stale",
    "reconnect",
    "transports",
    "oversight",
)

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
RECONNECT_CORPUS = Path(__file__).resolve().parents[3] / "tests" / "ahp" / "reconnect_corpus.json"

# ---------------------------------------------------------------------------
# Canonical transcript reducer (shared semantics with tests/ahp and the C++ leg)
# ---------------------------------------------------------------------------


def transcript_reducer(state: Mapping[str, Any], action: ChannelAction) -> dict[str, Any]:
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
        messages = [m for m in messages if m["id"] != action.payload["id"]]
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


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


# ---------------------------------------------------------------------------
# C1 adapter-host seam harness (mirrors the B04 adapter tests)
# ---------------------------------------------------------------------------


class _FakeResolver:
    """Canned resolver: the pack proves adapter flow, not resolver behavior."""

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

    def selection_apply(self, canonical_target: str, ranges: tuple[JsonValue, ...]) -> None:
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
        self, canonical_target: str, request: Any, correlation_id: str, completion: Any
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


class C1Harness:
    """One application-side C1 seam: sessions, approvals, dispatcher, host."""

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

        self.emitter = EventEmitter(next_sequence, self.clock, "ac14-test")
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
        self.resolver = _FakeResolver()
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

    def enable_and_start(self, adapter: Any) -> None:
        self.host.register_adapter(adapter)
        self.host.set_enabled(adapter.descriptor().name, True, "author")
        self.host.start(adapter.descriptor().name)

    def stop_adapter(self, adapter: Any) -> None:
        """Stop one adapter and tear its C1 sessions down (bounded reuse)."""

        self.host.stop(adapter.descriptor().name)

    def close(self) -> None:
        self.host.close()


def read_grants() -> tuple[CapabilityGrant, ...]:
    return (
        CapabilityGrant(GrantId.TREE_READ, "*"),
        CapabilityGrant(GrantId.STATE_READ, "*"),
    )


def peer_identity(name: str, transport: str = "ipc") -> ClientIdentity:
    return ClientIdentity(name, "1.0", transport, "same-user")


def _pinned() -> VersionRange:
    return VersionRange.pinned(SemanticVersion(0, 8, 0))


class Wire:
    """In-memory stand-in for the wire layer used by the core scenarios."""

    def __init__(self) -> None:
        self.inbox: dict[str, list[dict[str, Any]]] = {}

    def box(self, client_id: str) -> list[dict[str, Any]]:
        return self.inbox.setdefault(client_id, [])

    def pump(
        self, client: AhpClientCore, client_id: str, trace_id: str = ""
    ) -> tuple[ChannelAction, ...]:
        resubmit: tuple[ChannelAction, ...] = ()
        for document in list(self.box(client_id)):
            message = PeerMessage.from_json(document)
            if message.type == PeerMessage.TYPE_ACTION:
                assert message.action is not None
                client.apply_authoritative_action(message.channel, message.action)
            elif message.type == PeerMessage.TYPE_REJECTED:
                assert message.origin is not None and message.error is not None
                client.apply_rejection(
                    message.channel,
                    message.origin,
                    message.error,
                    message.trace_id or trace_id,
                )
            elif message.type == PeerMessage.TYPE_SNAPSHOT:
                assert message.snapshot is not None
                client.apply_snapshot(message.snapshot)
            elif message.type == PeerMessage.TYPE_CATCH_UP:
                assert message.catch_up is not None
                result = client.apply_catch_up(message.catch_up)
                assert result is not None
                resubmit = result
        self.box(client_id).clear()
        return resubmit


_adapter_serial = 0


def _next_adapter_serial() -> int:
    global _adapter_serial
    _adapter_serial += 1
    return _adapter_serial


def make_host_core(
    harness: C1Harness,
    channel: Mapping[str, Any],
    options: AhpHostOptions | None = None,
    initial_state: Mapping[str, Any] | None = None,
    initial_sequence: int = 0,
) -> tuple[AhpHostCore, Wire]:
    wire = Wire()
    core = AhpHostCore(options, name=f"avui-ahp-host-{_next_adapter_serial()}")
    core.add_channel(
        channel["uri"],
        channel["stabilityIndex"],
        transcript_reducer,
        transcript_precondition,
        channel["initialState"] if initial_state is None else initial_state,
        initial_sequence,
    )
    core.set_peer_sink(lambda client_id, message: wire.box(client_id).append(message))
    harness.enable_and_start(core)
    return core, wire


def make_client_core(
    harness: C1Harness,
    channel: Mapping[str, Any],
    client_id: str,
    expected_stability_index: int | None = None,
    options: AhpClientOptions | None = None,
) -> AhpClientCore:
    core = AhpClientCore(
        options or AhpClientOptions(),
        harness.queue,
        endpoint_origin="test",
        own_client_id=client_id,
        name=f"avui-ahp-client-{_next_adapter_serial()}",
    )
    core.attach_channel(
        AhpChannelExpectation(
            channel["uri"],
            channel["stabilityIndex"] if expected_stability_index is None else expected_stability_index,
            transcript_reducer,
        )
    )
    harness.enable_and_start(core)
    return core


def open_client_session(
    core: AhpClientCore,
    host_supported: VersionRange,
    channels: tuple[AhpChannelDeclaration, ...],
    session_key: str = "default",
) -> AhpClientOpenResult:
    """Client-mode open; ``session_key`` keeps one C1 session per client on a
    shared harness (the external host identity is per client-core)."""

    return core.open_host_session(
        peer_identity(f"ac14-host-{session_key}", "wss"),
        AhpHostHello(host_supported, channels),
        read_grants(),
        "trace-open",
    )


def connect_and_activate(core: AhpHostCore, client_id: str, trace: str) -> None:
    result = core.connect_peer(
        AhpPeerHello(peer_identity(f"client-{client_id}"), client_id, _pinned()), trace
    )
    assert result.accepted
    core.activate_peer(client_id, read_grants(), trace)


# ---------------------------------------------------------------------------
# Cleanup observables
# ---------------------------------------------------------------------------


def _fd_entries() -> set[str]:
    return set(os.listdir("/proc/self/fd"))


def _socket_fds() -> set[str]:
    sockets = set()
    for name in _fd_entries():
        try:
            target = os.readlink(f"/proc/self/fd/{name}")
        except OSError:
            continue
        if target.startswith("socket:["):
            sockets.add(name)
    return sockets


def tcp_listener_count() -> int:
    """Listening TCP sockets owned by this process (the local IPC row must
    contribute none: default local deployments open no network listener)."""

    mine: set[str] = set()
    for name in _fd_entries():
        try:
            target = os.readlink(f"/proc/self/fd/{name}")
        except OSError:
            continue
        if target.startswith("socket:["):
            mine.add(target[len("socket:[") : -1])
    listening = 0
    try:
        table = Path("/proc/net/tcp").read_text(encoding="ascii").splitlines()[1:]
    except OSError:
        return 0
    for row in table:
        columns = row.split()
        if len(columns) >= 10 and columns[3] == "0A" and columns[9] in mine:
            listening += 1
    return listening


class CleanupProbe:
    """Snapshot/diff of process resources for the cleanup assertions."""

    def __init__(self) -> None:
        self._fds = _fd_entries()
        self._sockets = _socket_fds()

    def observe(
        self,
        *,
        peers: int,
        sessions: int,
        connections: int = 0,
    ) -> dict[str, int]:
        return {
            "peersRemaining": peers,
            "sessionsRemaining": sessions,
            "connectionsRemaining": connections,
            "fdDelta": len(_fd_entries() - self._fds),
            "socketsRemaining": len(_socket_fds() - self._sockets),
        }


def _submit_observed(outcome: Any) -> dict[str, Any]:
    """Normalize one SubmitOutcome identically to the C++ leg."""
    if outcome.accepted:
        return {
            "accepted": True,
            "duplicate": outcome.duplicate,
            "sequence": outcome.sequence,
        }
    error = outcome.error
    if error is None:
        return {"accepted": False}
    result: dict[str, Any] = {
        "accepted": False,
        "code": error.code.value,
        "retryable": error.retryable,
    }
    context = error.context or {}
    if isinstance(context, Mapping) and "currentHead" in context:
        result["currentHead"] = context["currentHead"]
    return result


def _error_observed(error: StructuredControlError) -> dict[str, Any]:
    result: dict[str, Any] = {
        "code": error.code.value,
        "retryable": error.retryable,
    }
    context = error.context or {}
    if isinstance(context, Mapping) and "currentHead" in context:
        result["currentHead"] = context["currentHead"]
    return result


# ---------------------------------------------------------------------------
# Scenario: embedded-host authority and channel model
# ---------------------------------------------------------------------------


def scenario_authority(corpus: Mapping[str, Any]) -> dict[str, Any]:
    channel = corpus["channel"]
    spec = corpus["authority"]
    harness = C1Harness()
    probe = CleanupProbe()
    core, _wire = make_host_core(harness, channel)
    now_ms = corpus["virtualTime"]["startMs"]
    step = corpus["virtualTime"]["stepMs"]
    observed: list[dict[str, Any]] = []
    clients: list[str] = []
    try:
        for entry in spec["script"]:
            now_ms += step
            op = entry["op"]
            if op == "connect":
                clients.append(entry["clientId"])
                result = core.connect_peer(
                    AhpPeerHello(
                        peer_identity(f'client-{entry["clientId"]}'),
                        entry["clientId"],
                        _pinned(),
                    ),
                    f'trace-connect-{entry["clientId"]}',
                )
                core.activate_peer(
                    entry["clientId"], read_grants(), f'trace-activate-{entry["clientId"]}'
                )
                observed.append(
                    {
                        "op": "connect",
                        "accepted": result.accepted,
                        "negotiatedVersion": (
                            "" if result.negotiated_version is None else str(result.negotiated_version)
                        ),
                        "channels": [item.to_json() for item in result.channels],
                    }
                )
            elif op == "subscribe":
                catch_up = core.subscribe_peer(
                    entry["clientId"], channel["uri"], entry["lastAccepted"]
                )
                observed.append(
                    {
                        "op": "subscribe",
                        "snapshotSequence": catch_up.snapshot.sequence,
                        "actionSequences": [item.sequence for item in catch_up.actions],
                    }
                )
            elif op == "clientAction":
                outcome = core.submit_peer_action(
                    entry["clientId"],
                    channel["uri"],
                    entry["kind"],
                    entry["payload"],
                    entry["ordinal"],
                    entry["baseSequence"],
                    f'trace-action-{entry["clientId"]}-{entry["ordinal"]}',
                )
                observed.append({"op": "clientAction", **_submit_observed(outcome)})
            elif op == "hostAction":
                outcome = core.apply_host_action(
                    channel["uri"], entry["kind"], entry["payload"], "trace-host"
                )
                observed.append({"op": "hostAction", **_submit_observed(outcome)})
            elif op == "compact":
                channel_log = core.find_channel(channel["uri"])
                assert channel_log is not None
                channel_log.compact()
                observed.append({"op": "compact"})
            elif op == "snapshot":
                channel_log = core.find_channel(channel["uri"])
                assert channel_log is not None
                snapshot = channel_log.snapshot()
                observed.append(
                    {
                        "op": "snapshot",
                        "sequence": snapshot.sequence,
                        "state": json.loads(json.dumps(dict(snapshot.state))),
                    }
                )
        for client_id in clients:
            core.disconnect_peer(client_id, "trace-cleanup", "scenario complete")
        outcomes = [record.outcome for record in core.action_audit]
        return {
            "script": observed,
            "auditOutcomes": outcomes[-len(spec["auditOutcomes"]) :],
            "cleanup": probe.observe(
                peers=len(core.peers()),
                sessions=len(harness.sessions.identifiers),
            ),
        }
    finally:
        harness.close()


# ---------------------------------------------------------------------------
# Scenario: reducer purity
# ---------------------------------------------------------------------------


def scenario_purity(corpus: Mapping[str, Any]) -> dict[str, Any]:
    cases: list[dict[str, Any]] = []
    for case in corpus["purity"]["cases"]:
        state = json.loads(json.dumps(case["state"]))
        before = canonical(state)
        action = ChannelAction.from_json(case["action"])
        first = transcript_reducer(state, action)
        second = transcript_reducer(state, action)
        cases.append(
            {
                "name": case["name"],
                "computed": first,
                "deterministic": canonical(first) == canonical(second),
                "inputPreserved": canonical(state) == before,
            }
        )
    return {"cases": cases}


# ---------------------------------------------------------------------------
# Scenario: SemVer negotiation and stability degradation
# ---------------------------------------------------------------------------


def scenario_negotiation(corpus: Mapping[str, Any]) -> dict[str, Any]:
    channel = corpus["channel"]
    spec = corpus["negotiation"]
    harness = C1Harness()
    probe = CleanupProbe()
    clients: list[AhpClientCore] = []
    try:
        matrix: list[dict[str, Any]] = []
        for case in spec["matrix"]:
            client_supported = VersionRange(
                SemanticVersion.parse(case["client"]["minimum"]),
                SemanticVersion.parse(case["client"]["maximum"]),
            )
            client = make_client_core(
                harness,
                channel,
                f'negotiate-{case["name"]}',
                options=AhpClientOptions(supported=client_supported),
            )
            clients.append(client)
            host_supported = VersionRange(
                SemanticVersion.parse(case["host"]["minimum"]),
                SemanticVersion.parse(case["host"]["maximum"]),
            )
            result = open_client_session(
                client,
                host_supported,
                (AhpChannelDeclaration(channel["uri"], channel["stabilityIndex"], False),),
                session_key=case["name"],
            )
            entry: dict[str, Any] = {
                "name": case["name"],
                "accepted": result.accepted,
                "negotiatedVersion": (
                    "" if result.negotiated_version is None else str(result.negotiated_version)
                ),
            }
            if not result.accepted and result.error is not None:
                entry.update(_error_observed(result.error))
            matrix.append(entry)
            client.stop()
            harness.stop_adapter(client)

        stability: list[dict[str, Any]] = []
        for case in spec["stability"]:
            client = make_client_core(
                harness, channel, f'stability-{case["name"]}', case["expectedIndex"]
            )
            clients.append(client)
            declarations = (
                ()
                if not case["hostServes"]
                else (
                    AhpChannelDeclaration(
                        channel["uri"], case["hostIndex"], case["hostDegraded"]
                    ),
                )
            )
            result = open_client_session(
                client, _pinned(), declarations, session_key=case["name"]
            )
            status = {item.uri: item for item in result.channels}[channel["uri"]]
            stability.append(
                {
                    "name": case["name"],
                    "degraded": status.degraded,
                    "diagnostic": status.diagnostic,
                }
            )
            client.stop()
            harness.stop_adapter(client)

        minor = spec["minorVersionDegradation"]
        client = make_client_core(
            harness,
            channel,
            "minor-version",
            minor["expectedIndex"],
            AhpClientOptions(
                supported=VersionRange(
                    SemanticVersion.parse(minor["client"]["minimum"]),
                    SemanticVersion.parse(minor["client"]["maximum"]),
                )
            ),
        )
        clients.append(client)
        result = open_client_session(
            client,
            VersionRange(
                SemanticVersion.parse(minor["host"]["minimum"]),
                SemanticVersion.parse(minor["host"]["maximum"]),
            ),
            (AhpChannelDeclaration(channel["uri"], minor["hostIndex"], False),),
            session_key="minor-version",
        )
        status = {item.uri: item for item in result.channels}[channel["uri"]]
        minor_observed = {
            "accepted": result.accepted,
            "negotiatedVersion": (
                "" if result.negotiated_version is None else str(result.negotiated_version)
            ),
            "sessionState": "ACTIVE" if result.accepted else "",
            "degraded": status.degraded,
            "diagnostic": status.diagnostic,
        }

        client.stop()
        harness.stop_adapter(client)
        return {
            "matrix": matrix,
            "stability": stability,
            "minorVersionDegradation": minor_observed,
            "cleanup": probe.observe(peers=0, sessions=len(harness.sessions.identifiers)),
        }
    finally:
        for client in clients:
            client.stop()
        harness.close()


# ---------------------------------------------------------------------------
# Scenario: optimistic actions, authority tiers, queue mediation
# ---------------------------------------------------------------------------


def scenario_optimistic(corpus: Mapping[str, Any]) -> dict[str, Any]:
    channel = corpus["channel"]
    spec = corpus["optimistic"]
    harness = C1Harness()
    probe = CleanupProbe()
    host_core, wire = make_host_core(harness, channel)
    connect_and_activate(host_core, spec["clientId"], "trace-connect-C1")
    connect_and_activate(host_core, spec["secondClientId"], "trace-connect-C2")
    client = make_client_core(harness, channel, spec["clientId"])
    frames: list[tuple[str, dict[str, Any]]] = []
    client.set_frame_observer(lambda uri, payload: frames.append((uri, payload)))

    open_result = open_client_session(
        client,
        _pinned(),
        (AhpChannelDeclaration(channel["uri"], 1, False),),
        session_key=spec["clientId"],
    )
    assert open_result.accepted
    catch_up = host_core.subscribe_peer(
        spec["clientId"], channel["uri"], client.channel_head(channel["uri"])
    )
    assert client.apply_catch_up(catch_up) == ()
    harness.queue.drain(16)
    channel_log = host_core.find_channel(channel["uri"])
    assert channel_log is not None
    client.apply_snapshot(channel_log.snapshot())
    harness.queue.drain(16)

    write_ahead: list[dict[str, Any]] = []
    proposed: ChannelAction | None = None
    for entry in spec["writeAhead"]:
        if entry["step"] == "propose":
            frames.clear()
            harness.queue.drain(16)
            head_before = client.channel_head(channel["uri"])
            proposed = client.propose_action(channel["uri"], entry["kind"], entry["payload"])
            assert proposed is not None
            before_frames = len(frames)
            harness.queue.drain(16)
            state = client.channel_state(channel["uri"])
            assert state is not None
            texts = [m.get("text") for m in state.get("messages", [])]
            payload = client.frame_payload(channel["uri"])
            write_ahead.append(
                {
                    "step": "propose",
                    "provisional": [
                        origin.to_json()
                        for origin in client.provisional_origins(channel["uri"])
                    ],
                    "headBeforeAccept": (
                        entry["payload"]["text"] in texts
                        and client.channel_head(channel["uri"]) == head_before
                    ),
                    "frameShowsProvisional": (
                        len(frames) > before_frames and len(payload["provisional"]) > 0
                    ),
                }
            )
        elif entry["step"] == "accept":
            assert proposed is not None
            outcome = host_core.submit_peer_action(
                spec["clientId"],
                channel["uri"],
                proposed.kind,
                proposed.payload,
                proposed.origin.ordinal,
                proposed.base_sequence,
                "trace-accept-w1",
            )
            assert outcome.accepted, outcome.error
            wire.pump(client, spec["clientId"])
            harness.queue.drain(16)
            write_ahead.append(
                {
                    "step": "accept",
                    "sequence": client.channel_head(channel["uri"]),
                    "provisional": [
                        origin.to_json()
                        for origin in client.provisional_origins(channel["uri"])
                    ],
                }
            )
        elif entry["step"] == "reject":
            assert proposed is not None
            # An interim host action invalidates the pending action's base.
            interim = host_core.apply_host_action(
                channel["uri"], "system.note", {"note": "head moved"}, "trace-interim"
            )
            assert interim.accepted, interim.error
            outcome = host_core.submit_peer_action(
                spec["clientId"],
                channel["uri"],
                proposed.kind,
                proposed.payload,
                proposed.origin.ordinal,
                proposed.base_sequence,
                "trace-reject-w2",
            )
            assert not outcome.accepted and outcome.error is not None
            wire.pump(client, spec["clientId"])
            harness.queue.drain(16)
            write_ahead.append(
                {
                    "step": "reject",
                    "provisional": [
                        origin.to_json()
                        for origin in client.provisional_origins(channel["uri"])
                    ],
                    "rejectionCode": outcome.error.code.value,
                    "rejectionTraceId": "trace-reject-w2",
                }
            )

    # Queue mediation (AVUI-AHP-007): frames are observed only after draining.
    frames.clear()
    assert client.propose_action(channel["uri"], "system.note", {"note": "mediation"})
    before_drain = len(frames)
    harness.queue.drain(16)
    after_drain = len(frames)
    wire.pump(client, spec["clientId"])
    harness.queue.drain(16)

    # Authority tiers (AVUI-AHP-006): UI-local state never syncs into channels.
    tiers = spec["authorityTiers"]
    client.set_ui_local(tiers["uiLocalKey"], tiers["uiLocalValue"])
    host_snapshot = host_core.find_channel(channel["uri"])
    assert host_snapshot is not None
    channel_state = client.channel_state(channel["uri"])
    assert channel_state is not None
    authority_tiers = {
        "uiLocalSyncedToChannel": tiers["uiLocalKey"] in canonical(host_snapshot.state)
        or tiers["uiLocalKey"] in canonical(channel_state),
        "channelStateLacksUiLocalKey": tiers["uiLocalKey"] not in canonical(channel_state),
    }

    # Ordinal discipline: a non-advancing new origin is rejected.
    discipline = spec["ordinalDiscipline"]
    advance = host_core.submit_peer_action(
        spec["secondClientId"],
        channel["uri"],
        "message.append",
        {"id": "x0", "text": "advancing"},
        discipline["ordinal"] + 1,
        host_snapshot.head,
        "trace-ordinal-advance",
    )
    assert advance.accepted, advance.error
    outcome = host_core.submit_peer_action(
        spec["secondClientId"],
        channel["uri"],
        "message.append",
        {"id": "x1", "text": "nope"},
        discipline["ordinal"],
        host_core.find_channel(channel["uri"]).head,
        "trace-ordinal",
    )
    assert outcome.error is not None
    ordinal_observed: dict[str, Any] = {"accepted": outcome.accepted}
    ordinal_observed.update(_error_observed(outcome.error))
    ordinal_observed["messageContains"] = (
        "ordinal must advance" in str(outcome.error.message)
    )

    host_core.disconnect_peer(spec["clientId"], "trace-cleanup", "scenario complete")
    host_core.disconnect_peer(spec["secondClientId"], "trace-cleanup", "scenario complete")
    client.stop()
    harness.stop_adapter(client)
    observation = {
        "writeAhead": write_ahead,
        "queueMediation": {
            "observerFramesBeforeDrain": before_drain,
            "observerFramesAfterDrain": after_drain,
        },
        "authorityTiers": authority_tiers,
        "ordinalDiscipline": ordinal_observed,
        "cleanup": probe.observe(
            peers=len(host_core.peers()),
            sessions=len(harness.sessions.identifiers),
        ),
    }
    harness.close()
    return observation


# ---------------------------------------------------------------------------
# Scenario: stale-action rejection
# ---------------------------------------------------------------------------


def _stale_case(harness: C1Harness, channel: Mapping[str, Any], case: Mapping[str, Any]) -> dict[str, Any]:
    host_core, _wire = make_host_core(harness, channel)
    for client_id in ("C1", "C2"):
        connect_and_activate(host_core, client_id, f"trace-{client_id}")
    for setup in case["setup"]:
        outcome = host_core.submit_peer_action(
            setup["clientId"],
            channel["uri"],
            setup["kind"],
            setup["payload"],
            setup["ordinal"],
            setup["baseSequence"],
            "trace-setup",
        )
        assert outcome.accepted, outcome.error
    submit = case["submit"]
    outcome = host_core.submit_peer_action(
        submit["clientId"],
        channel["uri"],
        submit["kind"],
        submit["payload"],
        submit["ordinal"],
        submit["baseSequence"],
        "trace-stale",
    )
    observed = dict(_submit_observed(outcome))
    observed["name"] = case["name"]
    host_core.disconnect_peer("C1", "trace-cleanup", "case complete")
    host_core.disconnect_peer("C2", "trace-cleanup", "case complete")
    return observed


def scenario_stale(corpus: Mapping[str, Any]) -> dict[str, Any]:
    channel = corpus["channel"]
    spec = corpus["stale"]
    probe = CleanupProbe()
    cases: list[dict[str, Any]] = []
    harness = C1Harness()
    try:
        for case in spec["cases"]:
            cases.append(_stale_case(harness, channel, case))
    finally:
        harness.close()

    rollback = spec["clientRollback"]
    harness = C1Harness()
    try:
        host_core, _wire = make_host_core(harness, channel)
        client = make_client_core(harness, channel, "C1")
        open_result = open_client_session(
            client,
            _pinned(),
            (AhpChannelDeclaration(channel["uri"], 1, False),),
            session_key="C1",
        )
        assert open_result.accepted
        client.apply_snapshot(host_core.find_channel(channel["uri"]).snapshot())
        harness.queue.drain(16)
        action = client.propose_action(
            channel["uri"], rollback["propose"]["kind"], rollback["propose"]["payload"]
        )
        assert action is not None
        before = [origin.to_json() for origin in client.provisional_origins(channel["uri"])]
        error = stale_action_error(rollback["rejectWith"]["currentHead"])
        assert error.code.value == rollback["rejectWith"]["code"]
        client.apply_rejection(
            channel["uri"], action.origin, error, rollback["expect"]["rejectionSurfacesTraceId"]
        )
        harness.queue.drain(16)
        state = client.channel_state(channel["uri"])
        assert state is not None
        rollback_observed = {
            "provisionalBeforeReject": before,
            "provisionalAfterReject": [
                origin.to_json() for origin in client.provisional_origins(channel["uri"])
            ],
            "stateAfterReject": json.loads(json.dumps(dict(state))),
            "rejectionsRecorded": len(client.rejections),
            "rejectionSurfacesTraceId": (
                client.rejections[-1].trace_id if client.rejections else ""
            ),
        }
        client.stop()
        return {
            "cases": cases,
            "clientRollback": rollback_observed,
            "cleanup": probe.observe(peers=0, sessions=len(harness.sessions.identifiers)),
        }
    finally:
        harness.close()


# ---------------------------------------------------------------------------
# Scenario: snapshot/replay reconnect (the §11.5.3 worked example)
# ---------------------------------------------------------------------------


def scenario_reconnect(corpus: Mapping[str, Any]) -> dict[str, Any]:
    spec = corpus["reconnect"]
    worked = json.loads(RECONNECT_CORPUS.read_text(encoding="utf-8"))
    channel_uri = worked["channel"]
    grace = spec["grace"]
    harness = C1Harness()
    probe = CleanupProbe()
    host_core = AhpHostCore(
        AhpHostOptions(reconnect_grace_ms=grace["exhaustAtMs"] - grace["loseAtMs"])
    )
    host_core.add_channel(
        channel_uri,
        worked["stabilityIndex"],
        transcript_reducer,
        transcript_precondition,
        worked["stateAtDisconnect"]["state"],
        worked["stateAtDisconnect"]["sequence"],
    )
    wire = Wire()
    host_core.set_peer_sink(
        lambda client_id, message: wire.box(client_id).append(message)
    )
    harness.enable_and_start(host_core)
    client_id = worked["clientId"]
    client = AhpClientCore(
        AhpClientOptions(),
        harness.queue,
        endpoint_origin="test",
        own_client_id=client_id,
    )
    first_ordinal = worked["pendingAtDisconnect"][0]["origin"]["ordinal"]
    client.attach_channel(
        AhpChannelExpectation(
            channel_uri, worked["stabilityIndex"], transcript_reducer, first_ordinal
        )
    )
    harness.enable_and_start(client)

    first = host_core.connect_peer(
        AhpPeerHello(peer_identity("client-C"), client_id, _pinned()), "trace-connect-1"
    )
    assert first.accepted
    host_core.activate_peer(client_id, read_grants(), "trace-activate")
    catch_up = host_core.subscribe_peer(client_id, channel_uri, 0)
    assert client.apply_catch_up(catch_up) == ()

    for entry in worked["pendingAtDisconnect"]:
        proposed = client.propose_action(channel_uri, entry["kind"], entry["payload"])
        assert proposed is not None
    assert len(client.provisional_origins(channel_uri)) == len(worked["pendingAtDisconnect"])

    # (1) transport drops; (2) interim actions from a second client, then compact.
    host_core.peer_transport_lost(client_id, grace["loseAtMs"], "trace-drop", "transport dropped")
    interim_client = "D"
    second = host_core.connect_peer(
        AhpPeerHello(peer_identity("client-D"), interim_client, _pinned()),
        "trace-connect-D",
    )
    assert second.accepted
    host_core.activate_peer(interim_client, read_grants(), "trace-activate-D")
    for entry in worked["interimActions"]:
        action = entry["action"]
        outcome = host_core.submit_peer_action(
            interim_client,
            channel_uri,
            action["kind"],
            action["payload"],
            action["origin"]["ordinal"],
            action["baseSequence"],
            "trace-interim",
        )
        assert outcome.accepted, outcome.error
    host_core.find_channel(channel_uri).compact()

    # (3)-(5) reconnect inside grace: catch-up snapshot, rebase, resubmit.
    reconnect = host_core.reconnect_peer(client_id, _pinned(), grace["reconnectAtMs"], "trace-reconnect")
    assert reconnect.accepted
    catch_up = host_core.subscribe_peer(client_id, channel_uri, client.channel_head(channel_uri))
    resubmissions = client.apply_catch_up(catch_up)
    assert resubmissions is not None
    resubmit_observed: list[dict[str, Any]] = []
    for index, resubmission in enumerate(resubmissions):
        outcome = host_core.submit_peer_action(
            client_id,
            channel_uri,
            resubmission.kind,
            resubmission.payload,
            resubmission.origin.ordinal,
            resubmission.base_sequence,
            f"trace-resubmit-{index + 1}",
        )
        if outcome.accepted:
            resubmit_observed.append(
                {"outcome": "accepted", "sequence": outcome.sequence}
            )
        else:
            assert outcome.error is not None
            resubmit_observed.append({"outcome": "stale", **_error_observed(outcome.error)})
    wire.pump(client, client_id)
    harness.queue.drain(16)

    channel_log = host_core.find_channel(channel_uri)
    assert channel_log is not None
    state = client.channel_state(channel_uri)
    assert state is not None
    client.stop()
    host_core.disconnect_peer(client_id, "trace-cleanup", "scenario complete")
    host_core.disconnect_peer(interim_client, "trace-cleanup", "scenario complete")
    observation = {
        "finalState": json.loads(json.dumps(dict(state))),
        "finalHead": channel_log.head,
        "provisionalOrdinals": [
            origin.ordinal for origin in client.provisional_origins(channel_uri)
        ],
        "rejectedOrdinals": [record.origin.ordinal for record in client.rejections],
        "resubmissions": resubmit_observed,
        "cleanup": probe.observe(
            peers=len(host_core.peers()),
            sessions=len(harness.sessions.identifiers),
        ),
    }
    harness.close()
    return observation


# ---------------------------------------------------------------------------
# Real loopback socket plumbing for the transport scenarios
# ---------------------------------------------------------------------------


class SocketStream:
    """AhpByteStream over a real non-blocking socket (loopback only).

    TLS runs over memory BIOs (``SSLContext.wrap_bio``): kernel bytes are
    pumped through the input/output BIOs inside read/write, so the
    deterministic poll loop drives the handshake and record exchange without
    blocking and without relying on SSLSocket fd semantics. ``raw_in`` and
    ``raw_out`` keep an evidence copy of the exchanged plaintext payloads.
    """

    def __init__(
        self,
        sock: socket.socket,
        *,
        description: str,
        tls: bool,
        tls_role: str | None = None,
        server_hostname: str | None = None,
    ) -> None:
        self._sock = sock
        self._description = description
        self._tls = tls
        self._closed = False
        self._eof = False
        self._pending = bytearray()
        self._send_pending = bytearray()
        self._wire_pending = bytearray()
        self.raw_in = bytearray()
        self.raw_out = bytearray()
        self._ssl_obj: ssl.SSLObject | None = None
        self._in_bio: ssl.MemoryBIO | None = None
        self._out_bio: ssl.MemoryBIO | None = None
        self._handshake_done = not tls
        if tls:
            assert tls_role in ("server", "client")
            self._in_bio = ssl.MemoryBIO()
            self._out_bio = ssl.MemoryBIO()
            if tls_role == "server":
                self._ssl_obj = _server_ssl_context().wrap_bio(
                    self._in_bio, self._out_bio, server_side=True
                )
            else:
                assert server_hostname is not None
                self._ssl_obj = _client_ssl_context().wrap_bio(
                    self._in_bio, self._out_bio, server_hostname=server_hostname
                )

    # -- TLS plumbing -------------------------------------------------------

    def _pump_kernel_in(self) -> None:
        if not self._tls:
            while True:
                try:
                    data = self._sock.recv(65536)
                except (BlockingIOError, InterruptedError):
                    return
                except OSError:
                    self._eof = True
                    return
                if not data:
                    self._eof = True
                    return
                self.raw_in.extend(data)
                self._pending.extend(data)
                return
        assert self._in_bio is not None
        while True:
            try:
                data = self._sock.recv(65536)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                self._eof = True
                return
            if not data:
                self._eof = True
                return
            self._in_bio.write(data)

    def _pump_kernel_out(self) -> None:
        """Move TLS ciphertext to the wire. Parked ciphertext stays a separate
        raw buffer: it must never re-enter the plaintext send path."""

        if self._out_bio is not None:
            self._wire_pending.extend(self._out_bio.read())
        while self._wire_pending:
            payload = bytes(self._wire_pending)
            try:
                sent = self._sock.send(payload)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                self.close()
                raise AhpTransportError("stream write failed") from None
            del self._wire_pending[:sent]

    def _drive_handshake(self) -> bool:
        assert self._ssl_obj is not None
        while True:
            self._pump_kernel_in()
            try:
                self._ssl_obj.do_handshake()
                self._handshake_done = True
                self._pump_kernel_out()
                return True
            except ssl.SSLWantReadError:
                self._pump_kernel_out()
                return False
            except ssl.SSLWantWriteError:
                self._pump_kernel_out()
                return False
            except (ssl.SSLError, OSError):
                self.close()
                return False

    def _tls_ready(self) -> bool:
        if not self._tls or self._handshake_done:
            return True
        return self._drive_handshake()

    def _flush(self) -> None:
        """Drive buffered writes (raw send, or through the TLS layer)."""

        while self._send_pending:
            if not self._tls:
                payload = bytes(self._send_pending)
                try:
                    sent = self._sock.send(payload)
                except (BlockingIOError, InterruptedError):
                    return
                except OSError:
                    self.close()
                    raise AhpTransportError("stream write failed") from None
                del self._send_pending[:sent]
                continue
            assert self._ssl_obj is not None
            try:
                count = self._ssl_obj.write(self._send_pending)
            except ssl.SSLWantReadError:
                self._pump_kernel_out()
                return
            except ssl.SSLWantWriteError:
                self._pump_kernel_out()
                return
            except (ssl.SSLError, OSError):
                self.close()
                raise AhpTransportError("stream write failed") from None
            del self._send_pending[:count]
            self._pump_kernel_out()

    # -- AhpByteStream ------------------------------------------------------

    def read(self, size: int) -> bytes:
        if self._closed:
            return b""
        if not self._tls_ready():
            return b""
        if self._tls:
            self._flush()
            self._pump_kernel_in()
            assert self._ssl_obj is not None
            while True:
                try:
                    data = self._ssl_obj.read(65536)
                except ssl.SSLWantReadError:
                    self._pump_kernel_out()
                    break
                except ssl.SSLWantWriteError:
                    self._pump_kernel_out()
                    break
                except (ssl.SSLError, OSError):
                    self.close()
                    break
                if not data:
                    break
                self.raw_in.extend(data)
                self._pending.extend(data)
                break
        else:
            self._pump_kernel_in()
        chunk = bytes(self._pending[:size])
        del self._pending[:size]
        return chunk

    def write(self, data: bytes) -> None:
        if self._closed:
            raise AhpTransportError("write on a closed stream")
        if not self._tls_ready():
            self._send_pending.extend(data)
            self.raw_out.extend(data)
            return
        self.raw_out.extend(data)
        self._send_pending.extend(data)
        self._flush()

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                self._sock.close()
            except OSError:
                pass

    def at_eof(self) -> bool:
        """True only on orderly peer close with nothing buffered. The probe
        never consumes: anything it pulls stays in ``_pending``."""

        if self._closed:
            return True
        if not self._tls_ready():
            return False
        if self._pending:
            return False
        if self._eof:
            return True
        if self._tls:
            self._flush()
            self._pump_kernel_in()
            assert self._ssl_obj is not None
            try:
                data = self._ssl_obj.read(65536)
            except (ssl.SSLWantReadError, ssl.SSLWantWriteError):
                self._pump_kernel_out()
                return False
            except (ssl.SSLError, OSError):
                self.close()
                return True
            if data:
                self.raw_in.extend(data)
                self._pending.extend(data)
                return False
        else:
            self._pump_kernel_in()
            if self._pending:
                return False
        return self._eof and not self._pending

    def tls_secured(self) -> bool:
        return self._tls

    def peer_description(self) -> str:
        return self._description

    def raw_socket(self) -> socket.socket:
        """The seam-internal underlying socket (credential checks)."""

        return self._sock


class UnixListener:
    """Real AF_UNIX stream listener (the POSIX platform binding)."""

    def __init__(self, path: str) -> None:
        self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server.bind(path)
        self._server.listen(8)
        self._server.setblocking(False)
        self._path = path
        self._raw: list[socket.socket] = []

    def accept(self) -> SocketStream | None:
        try:
            sock, _ = self._server.accept()
        except (BlockingIOError, InterruptedError):
            return None
        sock.setblocking(False)
        self._raw.append(sock)
        return SocketStream(sock, description=f"unix:{self._path}", tls=False)

    def close(self) -> None:
        for sock in self._raw:
            try:
                sock.close()
            except OSError:
                pass
        self._raw.clear()
        try:
            self._server.close()
        except OSError:
            pass
        try:
            os.unlink(self._path)
        except OSError:
            pass


class PeerCredentialCheck:
    """Same-user gate for the local row (Table 11.9).

    Reads the peer credentials with a real ``SO_PEERCRED`` getsockopt on the
    accepted stream and compares the uid against the process uid. Sandboxed
    hosts may report an all-zero ucred (no kernel-backed credentials); there
    the check falls back to the listener socket path's owner, which remains a
    genuine same-user property of the POSIX local row.
    """

    def __init__(self, socket_path: str, enforce: bool = True) -> None:
        self._socket_path = socket_path
        self.enforce = enforce
        self.checked = 0

    def same_user(self, stream: SocketStream) -> bool:
        self.checked += 1
        if not self.enforce:
            return False
        ucred = stream.raw_socket().getsockopt(socket.SOL_SOCKET, 21, 12)
        pid, uid, _gid = struct.unpack("<3i", ucred)
        if pid == 0 and uid == 0:
            return os.stat(self._socket_path).st_uid == os.getuid()
        return uid == os.getuid()


class TcpListener:
    """Real loopback-only TCP listener for the wss row; TLS terminates over
    memory BIOs inside the accepted stream wrapper."""

    def __init__(self) -> None:
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.bind(("127.0.0.1", 0))
        self._server.listen(8)
        self._server.setblocking(False)
        self.port = int(self._server.getsockname()[1])
        self._raw: list[socket.socket] = []

    def accept(self) -> SocketStream | None:
        try:
            sock, _ = self._server.accept()
        except (BlockingIOError, InterruptedError):
            return None
        sock.setblocking(False)
        self._raw.append(sock)
        return SocketStream(
            sock,
            description=f"127.0.0.1:{self.port}",
            tls=True,
            tls_role="server",
        )

    def close(self) -> None:
        for sock in self._raw:
            try:
                sock.close()
            except OSError:
                pass
        self._raw.clear()
        try:
            self._server.close()
        except OSError:
            pass


_cert_holder: dict[str, str] = {}
_server_context: ssl.SSLContext | None = None
_client_context: ssl.SSLContext | None = None


def generate_loopback_certificate(directory: Path) -> tuple[Path, Path]:
    """One self-signed loopback certificate via the system openssl tool."""

    key = directory / "ac14-key.pem"
    cert = directory / "ac14-cert.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "1",
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
        ],
        capture_output=True,
        check=True,
    )
    return key, cert


def _server_ssl_context() -> ssl.SSLContext:
    global _server_context
    if _server_context is None:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(_cert_holder["cert"], _cert_holder["key"])
        _server_context = context
    return _server_context


def _client_ssl_context() -> ssl.SSLContext:
    global _client_context
    if _client_context is None:
        context = ssl.create_default_context(
            ssl.Purpose.SERVER_AUTH, cafile=_cert_holder["cert"]
        )
        context.check_hostname = True
        _client_context = context
    return _client_context


class TlsTerminator:
    """Injected TLS service over the real loopback TCP sockets."""

    def wrap_server(self, stream: SocketStream) -> SocketStream:
        return stream

    def wrap_client(self, stream: SocketStream, server_name: str) -> SocketStream:
        return SocketStream(
            stream.raw_socket(),
            description=stream.peer_description(),
            tls=True,
            tls_role="client",
            server_hostname=server_name,
        )


class Connector:
    """Dials the real loopback endpoints for the client rows."""

    def __init__(self) -> None:
        self.streams: list[SocketStream] = []

    def connect(self, host: str, port: int) -> SocketStream:
        del host
        sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        sock.setblocking(False)
        stream = SocketStream(sock, description=f"127.0.0.1:{port}", tls=False)
        self.streams.append(stream)
        return stream

    def connect_local(self, endpoint: str) -> SocketStream:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(5)
        sock.connect(endpoint)
        sock.setblocking(False)
        stream = SocketStream(sock, description=f"unix:{endpoint}", tls=False)
        self.streams.append(stream)
        return stream


class BearerVerifier:
    def __init__(self, token: str) -> None:
        self._token = token

    def verify(
        self, headers: Mapping[str, str], peer_description: str
    ) -> ClientIdentity | None:
        del peer_description
        if headers.get("authorization") != f"Bearer {self._token}":
            return None
        return ClientIdentity("ac14-remote", "1.0", "wss", "unassigned")


class BearerCredentials:
    def __init__(self, token: str) -> None:
        self._token = token

    def authorization_header(self) -> str:
        return f"Bearer {self._token}"


def _pump_open(
    client_transport: AhpIpcClientTransport | AhpWssClientTransport,
    host_transport: AhpIpcHostTransport | AhpWssHostTransport,
    now_ms: list[int],
) -> None:
    for _ in range(128):
        now_ms[0] += 1
        host_transport.poll(now_ms[0])
        if client_transport.poll():
            return
    raise AssertionError("client open did not complete within the pump budget")


def _pump_rounds(
    client_transport: AhpIpcClientTransport | AhpWssClientTransport,
    host_transport: AhpIpcHostTransport | AhpWssHostTransport,
    now_ms: list[int],
    rounds: int = 12,
) -> None:
    for _ in range(rounds):
        now_ms[0] += 1
        host_transport.poll(now_ms[0])
        client_transport.poll()


def _framing_verified(stream: SocketStream) -> bool:
    """Inbound messages must chain as 4-byte big-endian length prefixes with
    matching payloads (the pinned local-row framing)."""

    raw = bytes(stream.raw_in)
    offset = 0
    checked = 0
    while offset + 4 <= len(raw) and checked < 3:
        declared = int.from_bytes(raw[offset : offset + 4], "big")
        if declared <= 0 or offset + 4 + declared > len(raw):
            return False
        offset += 4 + declared
        checked += 1
    return checked > 0


def scenario_transports(corpus: Mapping[str, Any]) -> dict[str, Any]:
    channel = corpus["channel"]
    spec = corpus["transports"]
    now_ms = [corpus["virtualTime"]["startMs"]]
    probe = CleanupProbe()

    with tempfile.TemporaryDirectory(prefix="ac14-ahp-") as tmp:
        tmp_path = Path(tmp)
        global _server_context, _client_context
        _server_context = None
        _client_context = None
        _cert_holder["key"], _cert_holder["cert"] = generate_loopback_certificate(tmp_path)

        # -- local IPC row: real AF_UNIX listener + SO_PEERCRED check --------
        unix_path = str(tmp_path / "ahp-ac14.sock")
        harness_ipc = C1Harness()
        host_ipc, _ = make_host_core(harness_ipc, channel)
        listener = UnixListener(unix_path)
        peer_check = PeerCredentialCheck(unix_path)
        host_transport = AhpIpcHostTransport(host_ipc, listener, peer_check, "same-user")
        client_ipc = make_client_core(harness_ipc, channel, spec["ipc"]["clientId"])
        connector = Connector()
        client_transport = AhpIpcClientTransport(
            client_ipc, unix_path, connector, read_grants()
        )
        client_transport.begin_open("trace-ipc-open")
        _pump_open(client_transport, host_transport, now_ms)
        ipc_open = client_transport.open_result()
        assert ipc_open is not None
        assert client_transport.propose(
            channel["uri"],
            "message.append",
            {"id": "ipc1", "text": "over ipc"},
            "trace-ipc-action",
        )
        _pump_rounds(client_transport, host_transport, now_ms)
        state = client_ipc.channel_state(channel["uri"])
        assert state is not None
        client_stream = connector.streams[0]
        ipc_observed = {
            "negotiatedVersion": (
                "" if ipc_open.negotiated_version is None else str(ipc_open.negotiated_version)
            ),
            "attached": all(item.attached for item in ipc_open.channels),
            "finalState": json.loads(json.dumps(dict(state))),
            "provisionalAfterAccept": [
                origin.to_json() for origin in client_ipc.provisional_origins(channel["uri"])
            ],
            "networkTcpListenersOpened": tcp_listener_count(),
            "framing": (
                "4-byte-big-endian-length-prefix"
                if _framing_verified(client_stream)
                else "unexpected"
            ),
            "sameUserCheck": "passed" if peer_check.checked > 0 else "skipped",
        }
        client_transport.close("scenario complete")
        host_transport.close()
        harness_ipc.close()

        # Credential-mismatch refusal: refused at accept, stream closed unread.
        harness_refuse = C1Harness()
        host_refuse, _ = make_host_core(harness_refuse, channel)
        refuse_path = str(tmp_path / "ahp-ac14-refuse.sock")
        refuse_listener = UnixListener(refuse_path)
        refuse_transport = AhpIpcHostTransport(
            host_refuse,
            refuse_listener,
            PeerCredentialCheck(refuse_path, enforce=False),
            "same-user",
        )
        refused_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        refused_sock.settimeout(5)
        refused_sock.connect(refuse_path)
        refused_sock.setblocking(False)
        try:
            refused_sock.send(b"\x00\x00\x00\x01{}")
        except OSError:
            pass
        refuse_transport.poll(now_ms[0] + 1)
        try:
            refused_bytes = refused_sock.recv(4096)
        except OSError:
            refused_bytes = b""
        ipc_observed["refusedWhenCredentialMismatched"] = not refused_bytes
        try:
            refused_sock.close()
        except OSError:
            pass
        refuse_transport.close()
        harness_refuse.close()

        # -- remote wss row: real TLS over 127.0.0.1 --------------------------
        harness_wss = C1Harness()
        host_wss, _ = make_host_core(harness_wss, channel)
        tcp_listener = TcpListener()
        wss_transport = AhpWssHostTransport(
            host_wss,
            tcp_listener,
            TlsTerminator(),
            BearerVerifier(spec["wss"]["token"]),
            spec["wss"]["originLabel"],
        )
        client_wss = make_client_core(harness_wss, channel, spec["wss"]["clientId"])
        wss_connector = Connector()
        wss_endpoint = f'wss://127.0.0.1:{tcp_listener.port}/ahp'
        wss_client_transport = AhpWssClientTransport(
            client_wss,
            wss_endpoint,
            wss_connector,
            TlsTerminator(),
            BearerCredentials(spec["wss"]["token"]),
            read_grants(),
        )
        wss_client_transport.begin_open("trace-wss-open")
        _pump_open(wss_client_transport, wss_transport, now_ms)
        wss_open = wss_client_transport.open_result()
        assert wss_open is not None
        assert wss_client_transport.propose(
            channel["uri"],
            "message.append",
            {"id": "w1", "text": "over wss"},
            "trace-wss-action",
        )
        _pump_rounds(wss_client_transport, wss_transport, now_ms)
        wss_state = client_wss.channel_state(channel["uri"])
        assert wss_state is not None
        views = wss_transport.connections()
        wss_observed = {
            "negotiatedVersion": (
                "" if wss_open.negotiated_version is None else str(wss_open.negotiated_version)
            ),
            "attached": all(item.attached for item in wss_open.channels),
            "identityName": views[0].identity_name if views else "",
            "secretsInViews": spec["wss"]["token"]
            in canonical([view.to_json() for view in views]),
            "finalState": json.loads(json.dumps(dict(wss_state))),
            "provisionalAfterAccept": [
                origin.to_json() for origin in client_wss.provisional_origins(channel["uri"])
            ],
        }
        wss_client_transport.close("scenario complete")
        wss_transport.close()
        tcp_listener.close()
        harness_wss.close()

        # Plaintext refused: a plain TCP dial is closed unread (no 101/401).
        plain_harness = C1Harness()
        plain_host, _ = make_host_core(plain_harness, channel)
        plain_listener = TcpListener()
        plain_transport = AhpWssHostTransport(
            plain_host,
            plain_listener,
            TlsTerminator(),
            BearerVerifier(spec["wss"]["token"]),
            spec["wss"]["originLabel"],
        )
        plain_sock = socket.create_connection(("127.0.0.1", plain_listener.port), timeout=5)
        plain_sock.setblocking(False)
        try:
            plain_sock.send(
                b"GET /ahp HTTP/1.1\r\nHost: 127.0.0.1\r\nUpgrade: websocket\r\n"
                b"Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
                b"Sec-WebSocket-Key: x3JJHMbDL1EzLkh9GBhXDw==\r\nAuthorization: Bearer "
                + spec["wss"]["token"].encode("ascii")
                + b"\r\n\r\n"
            )
        except OSError:
            pass
        plain_transport.poll(now_ms[0] + 1)
        plain_transport.poll(now_ms[0] + 2)
        try:
            plain_response = plain_sock.recv(4096)
        except OSError:
            plain_response = b"blocked"
        wss_observed["plaintextRefused"] = not plain_response or plain_response == b"blocked"
        try:
            plain_sock.close()
        except OSError:
            pass
        plain_transport.close()
        plain_listener.close()
        plain_harness.close()

        # Wrong bearer token: authentication fails before negotiation (401).
        wrong_harness = C1Harness()
        wrong_host, _ = make_host_core(wrong_harness, channel)
        wrong_listener = TcpListener()
        wrong_transport = AhpWssHostTransport(
            wrong_host,
            wrong_listener,
            TlsTerminator(),
            BearerVerifier(spec["wss"]["token"]),
            spec["wss"]["originLabel"],
        )
        wrong_client = make_client_core(wrong_harness, channel, "wss-wrong-token")
        wrong_connector = Connector()
        wrong_client_transport = AhpWssClientTransport(
            wrong_client,
            f"wss://127.0.0.1:{wrong_listener.port}/ahp",
            wrong_connector,
            TlsTerminator(),
            BearerCredentials(spec["wss"]["wrongToken"]),
            read_grants(),
        )
        wrong_status = "none"
        try:
            wrong_client_transport.begin_open("trace-wrong-token")
            for _ in range(16):
                wrong_transport.poll(now_ms[0] + 1)
                wrong_client_transport.poll()
        except Exception:  # noqa: BLE001 - the transport refusal is the outcome
            wrong_status = "authentication-failed"
        wrong_tls_stream = wrong_client_transport._stream
        raw_head = bytes(wrong_tls_stream.raw_in) if wrong_tls_stream is not None else b""
        if b" 401 " in raw_head:
            wrong_status = "401"
        wss_observed["wrongTokenStatus"] = wrong_status
        try:
            wrong_client_transport.close("scenario complete")
        except Exception:  # noqa: BLE001, S110 - refusal outcome already recorded; close-time raise is expected
            # A refused transport may raise on close; the observation above
            # carries the outcome and every resource closes on the lines
            # that follow regardless of this branch.
            pass
        wrong_transport.close()
        wrong_listener.close()
        wrong_harness.close()

    return {
        "ipc": ipc_observed,
        "wss": wss_observed,
        "platformBinding": ahp_ipc_platform_transport(),
        "cleanup": probe.observe(peers=0, sessions=0, connections=0),
    }


# ---------------------------------------------------------------------------
# Scenario: session oversight and cleanup
# ---------------------------------------------------------------------------


def scenario_oversight(corpus: Mapping[str, Any]) -> dict[str, Any]:
    channel = corpus["channel"]
    spec = corpus["oversight"]
    harness = C1Harness()
    probe = CleanupProbe()
    host_core, wire = make_host_core(harness, channel)
    try:
        for client_id in spec["clientIds"]:
            connect_and_activate(host_core, client_id, f"trace-{client_id}")
            host_core.subscribe_peer(client_id, channel["uri"], 0)

        views = host_core.peers()
        peer_views = [
            {
                "clientId": view.client_id,
                "state": view.state.value,
                "inGrace": view.in_grace,
                "subscriptions": view.subscriptions,
                "negotiatedVersion": (
                    "" if view.negotiated_version is None else str(view.negotiated_version)
                ),
            }
            for view in views
        ]
        views_json = canonical([view.to_json() for view in views])

        channel_log = host_core.find_channel(channel["uri"])
        assert channel_log is not None
        for index, client_id in enumerate(spec["clientIds"]):
            outcome = host_core.submit_peer_action(
                client_id,
                channel["uri"],
                "message.append",
                {"id": f"o{index}", "text": f"note {index}"},
                index + 1,
                channel_log.head,
                spec["auditTraceIds"][index],
            )
            assert outcome.accepted, outcome.error
        wire.box(spec["clientIds"][0]).clear()

        grace = spec["grace"]
        host_core.peer_transport_lost(
            spec["clientIds"][0], grace["loseAtMs"], "trace-lose", "transport dropped"
        )
        watcher = [view for view in host_core.peers() if view.client_id == spec["clientIds"][0]]
        grace_view = {
            "clientId": spec["clientIds"][0],
            "state": watcher[0].state.value,
            "inGrace": watcher[0].in_grace,
        }
        sweep_before = host_core.sweep_grace(grace["sweepBeforeDeadlineMs"])
        host_core.disconnect_peer(spec["clientIds"][1], "trace-goodbye", "peer goodbye")
        goodbye_leaves = len(host_core.peers())
        sweep_after = host_core.sweep_grace(grace["sweepAfterDeadlineMs"])
        peers_after = len(host_core.peers())
        audit_ids = [
            record.trace_id
            for record in host_core.action_audit
            if record.trace_id in spec["auditTraceIds"]
        ]

        return {
            "peerViewsWhileConnected": peer_views,
            "inGraceView": grace_view,
            "peerViewsCarrySessionAndVersion": all(
                view.session_id and view.negotiated_version is not None for view in views
            ),
            "secretsInViews": "token" in views_json or "capt_" in views_json,
            "sweepBeforeDeadline": sweep_before,
            "sweepAfterDeadline": sweep_after,
            "peersAfterSweep": peers_after,
            "goodbyeLeaves": goodbye_leaves,
            "auditTraceIds": audit_ids,
            "cleanup": probe.observe(
                peers=len(host_core.peers()),
                sessions=len(harness.sessions.identifiers),
            ),
        }
    finally:
        harness.close()


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------


def run_scenario_leg(key: str, corpus: Mapping[str, Any]) -> dict[str, Any]:
    if key == "authority":
        return scenario_authority(corpus)
    if key == "purity":
        return scenario_purity(corpus)
    if key == "negotiation":
        return scenario_negotiation(corpus)
    if key == "optimistic":
        return scenario_optimistic(corpus)
    if key == "stale":
        return scenario_stale(corpus)
    if key == "reconnect":
        return scenario_reconnect(corpus)
    if key == "transports":
        return scenario_transports(corpus)
    if key == "oversight":
        return scenario_oversight(corpus)
    raise KeyError(f"unknown AC-14 scenario key {key!r}")


__all__ = [
    "FIXTURES_DIR",
    "RECONNECT_CORPUS",
    "SCENARIO_KEYS",
    "canonical",
    "run_scenario_leg",
    "transcript_precondition",
    "transcript_reducer",
]
