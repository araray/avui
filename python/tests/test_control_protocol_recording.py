"""Protocol recording/replay tests (AVUI-CTL-025, AVUI-SER-025/026).

The shared corpus (tests/recording/protocol_corpus.json) drives parity:
every scenario document is reproduced byte-for-byte, replayed to its stated
report, and every mutation is rejected or detected. A second suite records a
live C1-seam session and replays it headlessly through a fresh seam — the
ordinary adapter paths — with approvals resolved from the recording and S3
operations stubbed.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

import pytest

from avui.persistence import ApplicationRecorder, RecordingError, load_recording
from avui.control import (
    AdapterDescriptor,
    AdapterHost,
    AdapterSessionApi,
    ApprovalRegistry,
    ApprovalRisk,
    ApprovalScope,
    ApprovalVerdict,
    AuditLog,
    CapabilityGrant,
    CapabilityPolicyDecision,
    CapabilityPolicyEngine,
    CapabilityPolicyRequest,
    ClientIdentity,
    CommandInvocationAdmission,
    CommandInvocationResult,
    CommandInvocationStart,
    ControlDispatcher,
    ControlEnvelope,
    ControlErrorCode,
    ControlOutcome,
    GrantId,
    InspectionReport,
    ObjectState,
    SessionAdapter,
    SessionRegistry,
    WatchSnapshot,
)
from avui.control.approval import (
    ApprovalOrigin,
    ApprovalOriginKind,
    ApprovalRecord,
    ApprovalRequest,
    ApprovalState,
    ApprovalVia,
)
from avui.control.dispatcher import StructuredControlError
from avui.control.recording import (
    LoadedProtocolRecording,
    ProtocolRecorder,
    ProtocolRecordingError,
    ReplayHooks,
    decode_protocol_recording,
    replay_protocol,
    replay_protocol_file,
)
from avui.runtime import Event, EventEmitter, RuntimeQueue, Scheduler, VirtualClock

CORPUS_PATH = (
    Path(__file__).resolve().parents[2] / "tests" / "recording" / "protocol_corpus.json"
)


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, allow_nan=False, ensure_ascii=False, separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def _envelope(document: Mapping[str, object]) -> ControlEnvelope:
    return ControlEnvelope.from_json(document)


def _outcome(document: Mapping[str, object]) -> ControlOutcome:
    if "result" in document:
        return ControlOutcome(
            str(document["id"]), str(document["traceId"]),
            result=document["result"],
        )
    error = document["error"]
    assert isinstance(error, Mapping)
    return ControlOutcome(
        str(document["id"]),
        str(document["traceId"]),
        error=StructuredControlError(
            ControlErrorCode(error["code"]),
            str(error["category"]),
            bool(error["retryable"]),
            str(error["message"]),
        ),
    )


def _approval_record(step: Mapping[str, object]) -> ApprovalRecord:
    req = step["request"]
    rec = step["record"]
    assert isinstance(req, Mapping) and isinstance(rec, Mapping)
    origin = req["origin"]
    assert isinstance(origin, Mapping)
    request = ApprovalRequest(
        identifier=str(req["identifier"]),
        capability=str(req["capability"]),
        operation=str(req["operation"]),
        target=str(req["target"]),
        arguments=dict(req["arguments"]),
        origin=ApprovalOrigin(
            ApprovalOriginKind(origin["kind"]),
            str(origin["name"]),
            str(origin.get("version", "")),
            str(origin.get("transport", "")),
            str(origin.get("adapter", "host")),
            str(origin.get("origin", "local")),
        ),
        risk=ApprovalRisk(str(req["risk"])),
        trace_id=str(req["traceId"]),
        consequences=str(req["consequences"]),
        data_leaving=bool(req.get("dataLeaving", False)),
        session_id=str(req.get("sessionId", "")),
        capability_resource=str(req.get("capabilityResource", "")),
    )
    return ApprovalRecord(
        request=request,
        address=f"avui://app/demo/approval/{request.identifier}",
        state=ApprovalState(str(rec["state"])),
        created_ms=int(rec.get("createdMs", 0)),
        updated_ms=int(rec.get("updatedMs", 0)),
        verdict=ApprovalVerdict(str(rec["verdict"])) if rec.get("verdict") else None,
        scope=ApprovalScope(str(rec["scope"])) if rec.get("scope") else None,
        via=ApprovalVia(str(rec["via"])) if rec.get("via") else None,
    )


def _record_scenario(scenario: Mapping[str, object]) -> ProtocolRecorder:
    header = scenario["header"]
    assert isinstance(header, Mapping)
    identity = header["clientIdentity"]
    assert isinstance(identity, Mapping)
    recorder = ProtocolRecorder(
        application=str(header["application"]),
        adapter=SessionAdapter(str(header["adapter"])),
        session_id=str(header["sessionId"]),
        client_identity=ClientIdentity(
            str(identity["name"]),
            str(identity["version"]),
            str(identity["transport"]),
            str(identity["origin"]),
        ),
        negotiated_versions=tuple(header["negotiatedVersions"]),
        max_bytes=int(scenario.get("maxBytes", 64 * 1024 * 1024)),
    )
    for step in scenario["steps"]:
        assert isinstance(step, Mapping)
        kind = step["capture"]
        captured = (
            _envelope(step["envelope"]) if kind == "request" else None
        )
        if kind == "request":
            ok = recorder.capture_request(captured, protocol=step.get("protocol"))
        elif kind == "result":
            ok = recorder.capture_result(
                _outcome(step["outcome"]), protocol=step.get("protocol")
            )
        elif kind == "approval":
            ok = recorder.capture_approval(_approval_record(step))
        elif kind == "ahpSnapshot":
            ok = recorder.capture_ahp_snapshot(step["snapshot"])
        elif kind == "ahpAction":
            ok = recorder.capture_ahp_action(str(step["channel"]), step["action"])
        elif kind == "ahpReconciliation":
            ok = recorder.capture_ahp_reconciliation(
                str(step["channel"]),
                int(step["channelSequence"]),
                str(step["outcome"]),
                str(step["traceId"]),
            )
        else:  # pragma: no cover - corpus guard
            raise AssertionError(f"unknown capture kind {kind!r}")
        assert ok is step["captured"], f"{scenario['name']}:{kind} capture drift"
    return recorder


class _SyntheticHooks:
    """Recording-driven replay environment: mirrors what a faithful live
    adapter path would have done, including consent parking and approval
    resolution, without any runtime."""

    def __init__(self, recording: LoadedProtocolRecording) -> None:
        self._results = {
            str(entry.payload["id"]): entry.payload
            for entry in recording.envelopes
            if entry.direction == "result"
        }
        self._approvals = [
            entry for entry in recording.approvals if entry.state == "DECIDED"
        ]
        self._used_approvals: set[str] = set()
        self._parked: tuple[str, object] | None = None
        self.decisions: list[tuple[str, str, str | None]] = []
        self.submitted: list[str] = []

    def _matching_approval(self, envelope: ControlEnvelope):
        for entry in self._approvals:
            if (
                entry.operation == envelope.method
                and entry.target == envelope.target
                and entry.approval_id not in self._used_approvals
            ):
                return entry
        return None

    def _deliver(self, envelope: ControlEnvelope, completion) -> None:
        recorded = self._results.get(envelope.id)
        if recorded is None:
            # Truncated tail: the request was captured but its result was not.
            completion(
                ControlOutcome(envelope.id, envelope.trace_id, result={})
            )
            return
        completion(_outcome(recorded))

    def submit(self, envelope: ControlEnvelope, completion) -> bool:
        self.submitted.append(envelope.id)
        approval = self._matching_approval(envelope)
        if approval is not None:
            self._used_approvals.add(approval.approval_id)
            self._parked = (envelope.id, completion)
            completion(
                ControlOutcome(
                    envelope.id,
                    envelope.trace_id,
                    error=StructuredControlError(
                        ControlErrorCode.CONSENT_REQUIRED,
                        "capability",
                        True,
                        "operator consent is required",
                    ),
                )
            )
            return True
        self._deliver(envelope, completion)
        return True

    def pending_approvals(self) -> tuple[str, ...]:
        return ("apr-live-1",) if self._parked is not None else ()

    def decide_approval(
        self, identifier: str, verdict: ApprovalVerdict, scope: ApprovalScope | None
    ) -> None:
        assert self._parked is not None
        request_id, completion = self._parked
        self._parked = None
        self.decisions.append((identifier, verdict.value, None if scope is None else scope.value))
        if verdict is ApprovalVerdict.ALLOW:
            recorded = self._results[request_id]
            completion(_outcome(recorded))
        else:
            completion(
                ControlOutcome(
                    request_id,
                    "trc-" + request_id,
                    error=StructuredControlError(
                        ControlErrorCode.CONSENT_DENIED,
                        "capability",
                        False,
                        "operator denied the request",
                    ),
                )
            )

    def hooks(self) -> ReplayHooks:
        return ReplayHooks(
            submit=self.submit,
            drain=lambda: None,
            pending_approvals=self.pending_approvals,
            decide_approval=self.decide_approval,
            cancel=lambda token: None,
        )


def _counter_reducer(state, action):
    """The corpus reducer: `increment` adds payload.by to state.count."""

    assert action["kind"] == "increment"
    return {"count": int(state["count"]) + int(action["payload"]["by"])}


@pytest.fixture(scope="module")
def corpus() -> dict[str, object]:
    return json.loads(CORPUS_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def scenarios(corpus) -> dict[str, dict[str, object]]:
    return {scenario["name"]: scenario for scenario in corpus["scenarios"]}


def test_corpus_scenarios_reproduce_byte_for_byte(corpus):
    for scenario in corpus["scenarios"]:
        recorder = _record_scenario(scenario)
        assert _canonical(recorder.document()) == _canonical(scenario["document"]), (
            f"scenario {scenario['name']} document drifted"
        )
        assert recorder.truncated is scenario["truncated"]


def _embed(recorder, path: Path):
    app = ApplicationRecorder(
        application_id=recorder.header.application.removeprefix("avui://app/"),
        application_version="1.0", configuration={},
    )
    assert app.capture_protocol(recorder)
    with pytest.raises(RecordingError, match="duplicate protocol"):
        app.capture_protocol(recorder)
    app.finalize(path)
    with pytest.raises(RecordingError, match="finalization"):
        app.capture_protocol(recorder)
    return load_recording(path).protocol[recorder.header.session_id]


def test_protocol_envelopes_round_trip_through_application(corpus, tmp_path):
    for index, scenario in enumerate(corpus["scenarios"]):
        session = _record_scenario(scenario)
        embedded = _embed(session, tmp_path / f"recording-{index}.json")
        assert embedded == decode_protocol_recording(session.to_bytes())


def test_inner_session_digest_and_key_are_checked_independently(corpus, tmp_path):
    session = _record_scenario(corpus["scenarios"][0])
    path = tmp_path / "mutated.json"
    _embed(session, path)
    original = path.read_bytes()
    for mutation in ("header", "key"):
        document = json.loads(original)
        section = document["protocol"]
        key = session.header.session_id
        if mutation == "header":
            section[key]["header"]["sessionId"] = "changed"
        else:
            section["wrong-id"] = section.pop(key)
        unsigned = {k: v for k, v in document.items() if k != "integrity"}
        document["integrity"]["digest"] = "sha256:" + sha256(_canonical(unsigned)).hexdigest()
        path.write_bytes(_canonical(document) + b"\n")
        with pytest.raises(RecordingError, match="protocol"):
            load_recording(path)


def test_corpus_scenarios_decode_and_replay(corpus, tmp_path):
    for scenario in corpus["scenarios"]:
        payload = _canonical(scenario["document"]) + b"\n"
        recording = _embed(_record_scenario(scenario), tmp_path / "corpus.json")
        assert recording == decode_protocol_recording(payload)
        synthetic = _SyntheticHooks(recording)
        hooks = synthetic.hooks()
        if any(e.kind == "action" for e in recording.ahp):
            hooks = ReplayHooks(
                submit=hooks.submit,
                drain=hooks.drain,
                pending_approvals=hooks.pending_approvals,
                decide_approval=hooks.decide_approval,
                cancel=hooks.cancel,
                ahp_reducer=_counter_reducer,
            )
        report = replay_protocol(recording, hooks)
        expected = scenario["replay"]
        assert report.outcome == expected["outcome"], report.divergences
        for field, key in (
            ("requests_replayed", "requestsReplayed"),
            ("stubs_verified", "stubsVerified"),
            ("approvals_resolved", "approvalsResolved"),
            ("cancellations", "cancellations"),
            ("ahp_actions", "ahpActions"),
            ("ahp_snapshots_verified", "ahpSnapshotsVerified"),
        ):
            if key in expected:
                assert getattr(report, field) == expected[key], (
                    f"{scenario['name']}:{field}"
                )
        assert (report.ahp_state_digest is not None) is expected.get(
            "ahpStateDigestPresent", False
        )
        assert report.truncated is scenario["truncated"]


def _apply_mutation(document: dict, mutation: Mapping[str, object]) -> bytes:
    mutated = deepcopy(document)
    op = mutation["op"]
    if "swapEnvelopeEntries" in op:
        first, second = op["swapEnvelopeEntries"]
        entries = mutated["streams"]["envelopes"]
        entries[first], entries[second] = entries[second], entries[first]
    elif "setPath" in op:
        path = op["setPath"]
        node = mutated
        for part in path[:-1]:
            node = node[part]
        node[path[-1]] = op["value"]
    elif "deletePath" in op:
        path = op["deletePath"]
        node = mutated
        for part in path[:-1]:
            node = node[part]
        del node[path[-1]]
    else:  # pragma: no cover - corpus guard
        raise AssertionError("unknown mutation op")
    if mutation["recomputeIntegrity"]:
        selected = deepcopy(mutated)
        selected.pop("integrity", None)
        mutated["integrity"]["digest"] = (
            f"sha256:{sha256(_canonical(selected)).hexdigest()}"
        )
    return _canonical(mutated) + b"\n"


def test_corpus_mutations_are_rejected_or_detected(corpus, scenarios):
    for mutation in corpus["mutations"]:
        scenario = scenarios[mutation["scenario"]]
        payload = _apply_mutation(scenario["document"], mutation)
        if mutation["expect"] == "invalid":
            with pytest.raises(ProtocolRecordingError):
                decode_protocol_recording(payload)
        else:
            recording = decode_protocol_recording(payload)
            pristine = decode_protocol_recording(
                _canonical(scenario["document"]) + b"\n"
            )
            report = replay_protocol(
                recording, _SyntheticHooks(pristine).hooks()
            )
            assert report.outcome == "diverged", mutation["name"]


def test_corpus_secrets_never_stored(scenarios):
    scenario = scenarios["secrets-redaction"]
    text = json.dumps(scenario["document"], ensure_ascii=False)
    for secret in scenario["secretsAbsent"]:
        assert secret not in text
    assert scenario["document"]["redaction"]["applied"] is True
    recording = decode_protocol_recording(_canonical(scenario["document"]) + b"\n")
    assert recording.redaction_applied is True
    assert recording.envelopes[0].redaction_fields
    assert recording.approvals[0].redaction_fields == ("arguments.passphrase",)


def test_truncated_recording_replays_its_verified_prefix(scenarios):
    scenario = scenarios["truncation-size-limit"]
    assert scenario["truncated"] is True
    recording = decode_protocol_recording(_canonical(scenario["document"]) + b"\n")
    assert recording.truncated is True
    assert len(recording.envelopes) == sum(
        1 for step in scenario["steps"] if step["captured"]
    )
    report = replay_protocol(recording, _SyntheticHooks(recording).hooks())
    assert report.outcome == "verified", report.divergences
    assert report.truncated is True
    assert report.to_json()["truncated"] is True


def test_malformed_artifacts_fail_closed(tmp_path):
    artifact = tmp_path / "broken.json"
    artifact.write_bytes(b"{not json")
    report = replay_protocol_file(artifact, _noop_hooks())
    assert report.outcome == "invalid-recording"
    assert report.reason
    with pytest.raises(ProtocolRecordingError):
        decode_protocol_recording(b"[]")
    with pytest.raises(ProtocolRecordingError):
        decode_protocol_recording(b'{"$schema": "avui.protocol-record/v1"}')


def _noop_hooks() -> ReplayHooks:
    return ReplayHooks(
        submit=lambda envelope, completion: False,
        drain=lambda: None,
        pending_approvals=lambda: (),
        decide_approval=lambda *args: None,
    )


# ---
# End-to-end: record a live C1-seam session, replay it through a fresh seam.
# ---


class _RecordingResolver:
    """Deterministic resolver; counts destructive executions to prove stubs."""

    def __init__(self) -> None:
        self.commands_executed = 0

    def inspect(self, canonical_target: str) -> InspectionReport:
        return InspectionReport("app", "demo", "demo application", ())

    def list(self, canonical_scope: str) -> tuple[str, ...]:
        return (f"{canonical_scope}/view/main",)

    def get(self, canonical_target: str) -> ObjectState:
        return ObjectState("widget", "status", canonical_target, {"value": "ok"})

    def watch_snapshot(self, canonical_target: str) -> WatchSnapshot:
        return WatchSnapshot("widget", "status", canonical_target, {"value": "ok"})

    def command_invocation_admission(
        self, canonical_target: str, arguments: dict[str, object]
    ) -> CommandInvocationAdmission:
        return CommandInvocationAdmission("command.invoke", canonical_target, arguments)

    def property_set(self, canonical_target, property_name, value):
        return None

    def focus_set(self, canonical_target):
        return None

    def provider_refresh(self, canonical_target, run_id):
        return None

    def binding_update(self, canonical_target):
        return None

    def scroll_to(self, canonical_target, row, column, anchor):
        return None

    def selection_apply(self, canonical_target, ranges):
        return None

    def input_inject(self, canonical_target, events, trace_id):
        return None

    def command_invoke(self, canonical_target, arguments, trace_id, admission, completion):
        self.commands_executed += 1
        return CommandInvocationStart(
            "corr-1", CommandInvocationResult("completed", "corr-1")
        )

    def command_cancel(self, correlation_id, reason):
        return True

    def model_export(self, canonical_target, request, correlation_id, completion):
        return None

    def model_export_cancel(self, correlation_id, reason):
        return True

    def snapshot_capture(self, canonical_target, correlation_id, completion):
        return None

    def snapshot_restore(self, canonical_target, snapshot_address, correlation_id, completion):
        return None

    def snapshot_cancel(self, correlation_id, reason):
        return True

    def lifecycle_control(self, canonical_target, action, reason, trace_id):
        return None


def _consent_policy(request: CapabilityPolicyRequest) -> CapabilityPolicyDecision:
    if (
        request.operation in {"property.set", "command.invoke"}
        and request.authorization.value == "granted"
    ):
        risk = (
            ApprovalRisk.HIGH
            if request.operation == "command.invoke"
            else ApprovalRisk.MODERATE
        )
        return CapabilityPolicyDecision.consent(
            risk, f"The {request.operation} operation changes application state."
        )
    if request.authorization.value == "granted":
        return CapabilityPolicyDecision.granted()
    return CapabilityPolicyDecision.denied(request.authorization.value)


class _SeamHarness:
    def __init__(self) -> None:
        self.queue = RuntimeQueue()
        self.clock = VirtualClock()
        self.scheduler = Scheduler(self.clock, self.queue)
        self.sequence = 0

        def next_sequence() -> int:
            self.sequence += 1
            return self.sequence

        self.emitter = EventEmitter(next_sequence, self.clock, "protocol-recording-test")
        self.events: list[Event] = []
        self.audit = AuditLog()
        self.approvals = ApprovalRegistry(
            "avui://app/demo", self.scheduler, self.emitter, self.events.append,
            audit=self.audit,
        )
        self.sessions = SessionRegistry(
            "avui://app/demo", self.scheduler, self.emitter, self.events.append,
            approvals=self.approvals, audit=self.audit,
        )
        self.resolver = _RecordingResolver()
        self.policy = CapabilityPolicyEngine(_consent_policy)
        self.dispatcher = ControlDispatcher(
            self.queue, self.scheduler, self.resolver, sessions=self.sessions,
            approvals=self.approvals, audit=self.audit, policy=self.policy,
        )
        self.host = AdapterHost(
            "avui://app/demo", self.queue, self.scheduler, self.sessions,
            self.approvals, self.dispatcher, audit=self.audit,
        )

    def start_adapter(self) -> AdapterSessionApi:
        holder: dict[str, AdapterSessionApi] = {}

        class _Fake:
            def descriptor(self) -> AdapterDescriptor:
                return AdapterDescriptor("fake-mcp", "1.0", SessionAdapter.MCP, "same-user")

            def start(self, api: AdapterSessionApi) -> None:
                holder["api"] = api

            def stop(self) -> None:
                pass

        self.host.register_adapter(_Fake())
        self.host.set_enabled("fake-mcp", True, "author")
        self.host.start("fake-mcp")
        return holder["api"]


def _open_session(api: AdapterSessionApi) -> str:
    api.connect(
        "ses-1", ClientIdentity("orchestrator-cli", "0.4", "stdio", "same-user"),
        "trc-connect",
    )
    api.authenticate("ses-1", "trc-auth")
    return api.activate(
        "ses-1",
        ("2026-07-28",),
        (
            CapabilityGrant(GrantId.TREE_READ, "*"),
            CapabilityGrant(GrantId.STATE_READ, "*"),
            CapabilityGrant(GrantId.PROPERTY_WRITE, "*"),
            CapabilityGrant(GrantId.COMMAND_INVOKE, "*"),
        ),
        "trc-active",
    ).token.value


def _live_envelope(
    identifier: str, method: str, target: str, arguments=None, token=None, cancel=None
) -> ControlEnvelope:
    document: dict[str, object] = {
        "envelope": "avui.control/v1",
        "id": identifier,
        "method": method,
        "target": target,
        "arguments": arguments or {},
        "traceId": f"trc-{identifier}",
        "sessionId": "ses-1",
    }
    if token is not None:
        document["capabilityToken"] = token
    if cancel is not None:
        document["cancellationToken"] = cancel
    return ControlEnvelope.from_json(document)


def _record_live_session(tmp_path: Path, *, embedded: bool = False) -> tuple[LoadedProtocolRecording, int]:
    harness = _SeamHarness()
    api = harness.start_adapter()
    token = _open_session(api)
    recorder = ProtocolRecorder(
        application="avui://app/demo",
        adapter=SessionAdapter.MCP,
        session_id="ses-1",
        client_identity=ClientIdentity("orchestrator-cli", "0.4", "stdio", "same-user"),
        negotiated_versions=("2026-07-28",),
    )

    def drive(envelope: ControlEnvelope, *, cancel: bool = False) -> None:
        recorder.capture_request(envelope)
        outcomes: list[ControlOutcome] = []
        assert api.submit(envelope, outcomes.append)
        harness.queue.drain()
        guard = 0
        while (
            outcomes[-1].error is not None
            and outcomes[-1].error.code is ControlErrorCode.CONSENT_REQUIRED
            and guard < 4
        ):
            pending = harness.approvals.pending_identifiers
            assert pending
            harness.approvals.present(pending[0])
            harness.approvals.decide_operator(pending[0], ApprovalVerdict.ALLOW)
            harness.queue.drain()
            guard += 1
        if cancel:
            assert envelope.cancellation_token is not None
            assert harness.dispatcher.cancel(envelope.cancellation_token)
            harness.queue.drain()
        recorder.capture_result(outcomes[-1])

    drive(_live_envelope("req-inspect", "inspect", "avui://app/demo"))
    drive(
        _live_envelope(
            "req-set", "property.set", "avui://app/demo/view/main/widget/status",
            {"property": "label", "value": "done"}, token=token,
        )
    )
    drive(
        _live_envelope(
            "req-command", "command.invoke", "avui://app/demo/command/files.write",
            {"argv": ["write"]}, token=token,
        )
    )
    drive(
        _live_envelope(
            "req-watch", "watch", "avui://app/demo/view/main/widget/status",
            token=token, cancel="cancel-watch-1",
        ),
        cancel=True,
    )
    for record in harness.approvals.identifiers:
        found = harness.approvals.find(record)
        assert found is not None and found.terminal
        recorder.capture_approval(found)
    loaded = (
        _embed(recorder, tmp_path / "session.record.json")
        if embedded else recorder.finalize(tmp_path / "session.protocol.json")
    )
    assert harness.resolver.commands_executed == 1
    return loaded, harness.resolver.commands_executed


def _fresh_replay_hooks(harness: _SeamHarness, api: AdapterSessionApi, token: str):
    def prepare(envelope: ControlEnvelope) -> ControlEnvelope:
        document = envelope.to_json()
        document["capabilityToken"] = token
        document["sessionId"] = "ses-1"
        return ControlEnvelope.from_json(document)

    def decide(identifier: str, verdict: ApprovalVerdict, scope: ApprovalScope | None) -> None:
        harness.approvals.present(identifier)
        harness.approvals.decide_operator(identifier, verdict, scope)

    return ReplayHooks(
        submit=api.submit,
        drain=harness.queue.drain,
        pending_approvals=lambda: harness.approvals.pending_identifiers,
        decide_approval=decide,
        prepare=prepare,
        cancel=lambda cancellation: harness.dispatcher.cancel(cancellation),
    )


@pytest.mark.parametrize("embedded", [False, True])
def test_live_session_replays_through_fresh_seam(tmp_path, embedded):
    recording, _ = _record_live_session(tmp_path, embedded=embedded)
    harness = _SeamHarness()
    api = harness.start_adapter()
    token = _open_session(api)
    report = replay_protocol(
        recording, _fresh_replay_hooks(harness, api, token)
    )
    assert report.outcome == "verified", report.divergences
    assert report.requests_replayed == 3
    assert report.stubs_verified == 1
    assert report.approvals_resolved == 1
    assert report.cancellations == 1
    # The destructive command was a verified stub: nothing re-executed.
    assert harness.resolver.commands_executed == 0
    assert report.to_json()["liveDestructiveOptIn"] is False


def test_live_destructive_opt_in_is_explicit_and_recorded(tmp_path):
    recording, _ = _record_live_session(tmp_path)
    harness = _SeamHarness()
    api = harness.start_adapter()
    token = _open_session(api)
    report = replay_protocol(
        recording,
        _fresh_replay_hooks(harness, api, token),
        allow_live_destructive=True,
    )
    assert report.outcome == "verified", report.divergences
    assert report.stubs_verified == 0
    assert harness.resolver.commands_executed == 1
    assert report.to_json()["liveDestructiveOptIn"] is True
