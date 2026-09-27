"""AC-17 scenario definitions over the B06 F0 runner (AVUI-TEST-029/032).

Six scenarios cover the Table 16.7 AC-17 row:

- AC-17-APP-RECORD-REPLAY — a real declarative session is recorded through
  the ordinary runtime host; the envelope carries the five streams, the
  embedded reconstruction document is bound by the configuration digest,
  verification replay reconstructs the application and reproduces every
  display list and semantic tree, and the secret-shaped input never
  reaches the file (AVUI-SER-021/022/023/029).
- AC-17-REPLAY-MODES-TAMPER — stored-frame verification is reported as
  such and never as a full verification; a tampered stored frame diverges
  at the named frame under reconstruction; an unsigned edit is rejected
  whole-file; an over-budget recording truncates cleanly and replays its
  verified prefix; metadata is machine-readable (AVUI-SER-023/024).
- AC-17-PROTOCOL-RECORD-REPLAY — every scenario of the shared protocol
  corpus is reproduced byte-for-byte through the recorder, replayed with
  ordering preserved, approvals resolved from the recording, destructive
  operations verified as stubs, mutations rejected or detected, and
  secrets absent (AVUI-SER-025/026).
- AC-17-TIME-TRAVEL-SCRUB — the bounded ring captures events, deltas, and
  frames with visible eviction accounting; scrubbing is sequence-addressed
  and clamped to the retained horizon; the evidence window names its
  causative events; redaction runs before entry; saving produces a valid
  avui.record/v1 envelope (AVUI-OBS-015/016).
- AC-17-AUDIT-CHAIN-ROTATION — operator actions land in the digest-chained
  append-only segment store; redaction runs before write with payload
  digests committed; retention bounds rotate segments with an eviction
  record; tampering is detected at recovery (AVUI-OBS-018/019/020).
- AC-17-TAG-TELEMETRY-SERIES — the shared telemetry fixture replays
  byte-identically; the four tag-scoped series fold into the metrics
  pipeline; the normative 32-query ceiling holds (AVUI-OBS-017/026).
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from avui.control import (
    ApprovalScope,
    ClientIdentity,
    ControlEnvelope,
    ControlErrorCode,
    ControlOutcome,
    ProtocolRecorder,
    SessionAdapter,
)
from avui.control.approval import (
    ApprovalOrigin,
    ApprovalOriginKind,
    ApprovalRequest,
    ApprovalState,
    ApprovalVerdict,
    ApprovalVia,
)
from avui.control.approval import (
    ApprovalRecord as CorpusApprovalRecord,
)
from avui.control.audit import (
    AuditClientIdentity,
    AuditCorrelation,
    AuditEntry,
    AuditLog,
)
from avui.control.dispatcher import StructuredControlError
from avui.control.recording import (
    LoadedProtocolRecording,
    ProtocolRecordingError,
    ReplayHooks,
    decode_protocol_recording,
    replay_protocol,
)
from avui.data.redaction import REDACTION_MASK, RedactionPolicy
from avui.data.sample import Sample
from avui.geometry import Point, Size
from avui.observability import (
    MAX_TELEMETRY_QUERIES,
    MetricRegistry,
    TagTelemetryEngine,
)
from avui.observability.audit_producers import LocalAuditProducers
from avui.observability.time_travel import TimeTravelBuffer
from avui.persistence import (
    ApplicationRecorder,
    AuditSegmentStore,
    AuditStorageConfig,
    AuditStorageError,
    RecordingError,
    load_recording,
    replay_recording,
    verify_recording,
)
from avui.persistence.recording import OUTCOME_DIVERGED, OUTCOME_VERIFIED_STORED
from avui.render import Cell, Cursor, DisplayList, RunOp, Style
from avui.runtime import Event, VirtualClock
from avui.tags import Provenance, Tag, TagAssignment, TagIndex
from framework.registry import ScenarioDefinition, ScenarioRegistry, Step

from .support import (
    APP_ID,
    AUDIT_CLOCK_MS,
    FIXTURE_APP,
    INPUT_TEXTS,
    RECORD_SECRET,
    SECRET_TEXTS,
    canonical_json,
    protocol_corpus,
    record_probe_session,
    resign_recording,
    telemetry_fixture,
)

_FAMILY = "AC-OBS"
_PROFILE = "TP-HEADLESS-80x24"


# ---------------------------------------------------------------------------
# AC-17-APP-RECORD-REPLAY
# ---------------------------------------------------------------------------


def _build_app_record_replay(registry: ScenarioRegistry) -> None:
    state: dict[str, Any] = {}

    def setup(context: Any) -> None:
        scratch = TemporaryDirectory(prefix="ac17-app-")
        state["scratch"] = scratch
        root = Path(scratch.name)
        app_path = root / "probe.yaml"
        app_path.write_text(FIXTURE_APP.read_text(encoding="utf-8"), "utf-8")
        recording_path = root / "probe.avui-record.json"
        record_probe_session(app_path, recording_path)
        state["recording_path"] = recording_path
        state["app_path"] = app_path

    def envelope_streams(context: Any) -> None:
        recording = load_recording(state["recording_path"])
        state["recording"] = recording
        context.assert_equal(
            "header-carries-implementation-and-application",
            ["avui-python", APP_ID, "1.0.0"],
            [
                recording.header["implementation"]["name"],
                recording.header["application"]["id"],
                recording.header["application"]["version"],
            ],
        )
        context.assert_equal(
            "five-streams-captured",
            {"capabilities": 1, "clock": 3, "display": 3, "input": 2, "provider": 1},
            {
                "capabilities": len(recording.capabilities),
                "clock": len(recording.clock),
                "display": len(recording.display),
                "input": len(recording.inputs),
                "provider": len(recording.providers),
            },
        )
        context.assert_equal(
            "recorded-inputs-match-script",
            [text if text != RECORD_SECRET else REDACTION_MASK for text in INPUT_TEXTS],
            [entry.payload["text"] for entry in recording.inputs],
        )

    def reconstruction_binding(context: Any) -> None:
        recording = state["recording"]
        reconstruction = recording.reconstruction
        context.assert_equal(
            "reconstruction-is-declarative",
            ["declarative", "avui.app/v1", False, False],
            [
                reconstruction.kind,
                reconstruction.schema,
                reconstruction.redacted,
                reconstruction.persistence_seed_applied,
            ]
            if reconstruction is not None
            else None,
        )
        document = reconstruction.document if reconstruction else None
        context.assert_equal(
            "configuration-digest-binds-embedded-document",
            recording.header["configuration_digest"],
            None
            if document is None
            else "sha256:"
            + hashlib.sha256(canonical_json(document)).hexdigest(),
        )

    def replay_is_exact(context: Any) -> None:
        result = replay_recording(state["recording"])
        context.assert_equal("replay-verified", True, result.ok)
        context.assert_equal(
            "replay-strategy-reconstructed", "reconstructed", result.strategy
        )
        context.assert_equal(
            "replay-reproduces-every-frame",
            len(state["recording"].display),
            result.frames_verified,
        )
        context.assert_equal(
            "replay-reports-no-live-sources",
            [False, False],
            [
                result.to_json()["live_sources_activated"],
                result.to_json()["network_accessed"],
            ],
        )

    def secrets_absent(context: Any) -> None:
        secret_path = state["recording_path"].with_name("secret.avui-record.json")
        record_probe_session(state["app_path"], secret_path, texts=SECRET_TEXTS)
        state["secret_path"] = secret_path
        text = secret_path.read_text(encoding="utf-8")
        context.assert_equal("secret-value-never-stored", False, RECORD_SECRET in text)
        secret_recording = load_recording(secret_path)
        context.assert_equal(
            "redaction-marked-in-envelope", True, secret_recording.redaction_applied
        )
        context.assert_equal(
            "redacted-input-stored-as-mask",
            [REDACTION_MASK],
            [
                entry.payload["text"]
                for entry in secret_recording.inputs
                if entry.payload["text"] == REDACTION_MASK
            ],
        )
        result = replay_recording(secret_recording)
        context.assert_equal(
            "redacted-session-replay-names-first-divergent-frame",
            2,
            result.first_divergent_frame,
        )
        context.assert_equal(
            "redacted-session-divergence-is-reported-not-hidden",
            [False, True, "diverged"],
            [result.ok, result.redacted, result.outcome],
        )

    def semantic_stream(context: Any) -> None:
        recording = state["recording"]
        context.assert_equal(
            "semantic-trees-captured-per-frame",
            [frame.seq for frame in recording.display],
            [sequence for sequence, _tick, _tree in recording.semantic],
        )

    def cleanup(context: Any) -> None:
        state.pop("recording", None)
        scratch = state.pop("scratch", None)
        if scratch is not None:
            scratch.cleanup()
        state.clear()
        context.assert_equal("workspace-released", True, not state)

    registry.register(
        ScenarioDefinition(
            id="AC-17-APP-RECORD-REPLAY",
            title="Deterministic declarative recording with self-contained replay",
            family=_FAMILY,
            requirements=(
                "AVUI-SER-021",
                "AVUI-SER-022",
                "AVUI-SER-023",
                "AVUI-SER-029",
                "AVUI-TEST-029",
            ),
            profile=_PROFILE,
            capabilities=("headless", "virtual-time"),
            setup=setup,
            steps=(
                Step(id="envelope-streams", run=envelope_streams),
                Step(id="reconstruction-binding", run=reconstruction_binding),
                Step(id="replay-is-exact", run=replay_is_exact),
                Step(id="secrets-absent", run=secrets_absent),
                Step(id="semantic-stream", run=semantic_stream),
            ),
            cleanup=cleanup,
            timeout_ms=30_000,
        )
    )


# ---------------------------------------------------------------------------
# AC-17-REPLAY-MODES-TAMPER
# ---------------------------------------------------------------------------


def _build_replay_modes_tamper(registry: ScenarioRegistry) -> None:
    state: dict[str, Any] = {}

    def setup(context: Any) -> None:
        scratch = TemporaryDirectory(prefix="ac17-modes-")
        state["scratch"] = scratch
        root = Path(scratch.name)
        app_path = root / "probe.yaml"
        app_path.write_text(FIXTURE_APP.read_text(encoding="utf-8"), "utf-8")
        state["app_path"] = app_path
        recording_path = root / "probe.avui-record.json"
        record_probe_session(app_path, recording_path)
        state["recording_path"] = recording_path

    def stored_mode_is_honest(context: Any) -> None:
        recording = load_recording(state["recording_path"])
        stored = replay_recording(recording, mode="stored")
        context.assert_equal(
            "stored-mode-reported-as-stored",
            OUTCOME_VERIFIED_STORED,
            stored.outcome,
        )
        context.assert_equal(
            "stored-mode-strategy-field",
            ["stored", "verification"],
            [stored.strategy, stored.mode],
        )
        context.assert_equal("stored-mode-still-verified", True, stored.ok)

    def tampered_frame_diverges(context: Any) -> None:
        def alter(document: dict[str, object]) -> None:
            streams = document["streams"]
            frame = streams["display"][2]
            for op in frame["ops"]:
                if isinstance(op, dict) and op.get("op") == "run":
                    for cell in op.get("cells", []):
                        if isinstance(cell, dict) and cell.get("g") == "x":
                            cell["g"] = "z"
                            return
            raise AssertionError("probe frame 2 must contain the typed glyph")

        altered_path = resign_recording(
            state["recording_path"], alter, name="altered-frame"
        )
        altered = load_recording(altered_path)
        echo = verify_recording(altered)
        context.assert_equal("stored-frames-still-verify-after-edit", True, echo.ok)
        result = replay_recording(altered)
        context.assert_equal("tampered-reconstruction-diverges", False, result.ok)
        context.assert_equal("tampered-outcome-diverged", OUTCOME_DIVERGED, result.outcome)
        context.assert_equal(
            "tampered-first-divergent-frame-named", 2, result.first_divergent_frame
        )

    def unsigned_edit_rejected(context: Any) -> None:
        document = json.loads(state["recording_path"].read_text(encoding="utf-8"))
        document["truncation"] = {"truncated": False, "reason": "forged"}
        tampered = state["recording_path"].with_name("unsigned.json")
        tampered.write_bytes(canonical_json(document))
        try:
            load_recording(tampered)
        except RecordingError:
            context.assert_equal("unsigned-edit-rejected-whole-file", True, True)
        else:
            context.assert_equal(
                "unsigned-edit-rejected-whole-file", "rejected", "accepted"
            )

    def truncation_clean_prefix(context: Any) -> None:
        truncated_path = state["recording_path"].with_name("small.avui-record.json")
        record_probe_session(
            state["app_path"],
            truncated_path,
            texts=("x" * 4000, "y" * 4000, "z" * 4000),
            max_bytes=16 * 1024,
        )
        recording = load_recording(truncated_path)
        context.assert_equal("recording-truncated-cleanly", True, recording.truncated)
        context.assert_equal(
            "truncated-horizon-below-full-run", True, len(recording.display) < 4
        )
        result = replay_recording(recording)
        context.assert_equal("truncated-prefix-replays-verified", True, result.ok)
        context.assert_equal(
            "truncated-frames-verified-equal-horizon",
            len(recording.display),
            result.frames_verified,
        )
        metadata = result.to_json()
        context.assert_equal(
            "metadata-machine-readable",
            ["verification", "reconstructed", True],
            [metadata["mode"], metadata["strategy"], metadata["truncated"]],
        )

    def cleanup(context: Any) -> None:
        scratch = state.pop("scratch", None)
        if scratch is not None:
            scratch.cleanup()
        state.clear()
        context.assert_equal("workspace-released", True, not state)

    registry.register(
        ScenarioDefinition(
            id="AC-17-REPLAY-MODES-TAMPER",
            title="Stored-frame honesty, tamper divergence, whole-file rejection, truncation",
            family=_FAMILY,
            requirements=("AVUI-SER-023", "AVUI-SER-024"),
            profile=_PROFILE,
            capabilities=("headless", "virtual-time"),
            setup=setup,
            steps=(
                Step(id="stored-mode-is-honest", run=stored_mode_is_honest),
                Step(id="tampered-frame-diverges", run=tampered_frame_diverges),
                Step(id="unsigned-edit-rejected", run=unsigned_edit_rejected),
                Step(id="truncation-clean-prefix", run=truncation_clean_prefix),
            ),
            cleanup=cleanup,
            timeout_ms=30_000,
        )
    )


# ---------------------------------------------------------------------------
# AC-17-PROTOCOL-RECORD-REPLAY
# ---------------------------------------------------------------------------


def _structured_error(error: Mapping[str, object]) -> StructuredControlError:
    return StructuredControlError(
        ControlErrorCode(error["code"]),
        str(error["category"]),
        bool(error["retryable"]),
        str(error["message"]),
    )


def _outcome(document: Mapping[str, object]) -> ControlOutcome:
    if "result" in document:
        return ControlOutcome(
            str(document["id"]), str(document["traceId"]), result=document["result"]
        )
    error = document["error"]
    assert isinstance(error, Mapping)
    return ControlOutcome(
        str(document["id"]), str(document["traceId"]), error=_structured_error(error)
    )


def _corpus_approval(step: Mapping[str, object]) -> CorpusApprovalRecord:
    from avui.control import ApprovalRisk

    request = step["request"]
    record = step["record"]
    assert isinstance(request, Mapping) and isinstance(record, Mapping)
    origin = request["origin"]
    assert isinstance(origin, Mapping)
    return CorpusApprovalRecord(
        request=ApprovalRequest(
            identifier=str(request["identifier"]),
            capability=str(request["capability"]),
            operation=str(request["operation"]),
            target=str(request["target"]),
            arguments=dict(request["arguments"]),
            origin=ApprovalOrigin(
                ApprovalOriginKind(origin["kind"]),
                str(origin["name"]),
                str(origin.get("version", "")),
                str(origin.get("transport", "")),
                str(origin.get("adapter", "host")),
                str(origin.get("origin", "local")),
            ),
            risk=ApprovalRisk(str(request["risk"])),
            trace_id=str(request["traceId"]),
            consequences=str(request["consequences"]),
            data_leaving=bool(request.get("dataLeaving", False)),
            session_id=str(request.get("sessionId", "")),
            capability_resource=str(request.get("capabilityResource", "")),
        ),
        address=f"avui://app/demo/approval/{request['identifier']}",
        state=ApprovalState(str(record["state"])),
        created_ms=int(record.get("createdMs", 0)),
        updated_ms=int(record.get("updatedMs", 0)),
        verdict=ApprovalVerdict(str(record["verdict"])) if record.get("verdict") else None,
        scope=ApprovalScope(str(record["scope"])) if record.get("scope") else None,
        via=ApprovalVia(str(record["via"])) if record.get("via") else None,
    )


def _record_corpus_scenario(scenario: Mapping[str, object]) -> ProtocolRecorder:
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
        if kind == "request":
            captured = recorder.capture_request(
                ControlEnvelope.from_json(step["envelope"]),
                protocol=step.get("protocol"),
            )
        elif kind == "result":
            captured = recorder.capture_result(
                _outcome(step["outcome"]), protocol=step.get("protocol")
            )
        elif kind == "approval":
            captured = recorder.capture_approval(_corpus_approval(step))
        elif kind == "ahpSnapshot":
            captured = recorder.capture_ahp_snapshot(step["snapshot"])
        elif kind == "ahpAction":
            captured = recorder.capture_ahp_action(str(step["channel"]), step["action"])
        elif kind == "ahpReconciliation":
            captured = recorder.capture_ahp_reconciliation(
                str(step["channel"]),
                int(step["channelSequence"]),
                str(step["outcome"]),
                str(step["traceId"]),
            )
        else:  # pragma: no cover - corpus grammar is closed
            raise AssertionError(f"unknown corpus capture kind {kind!r}")
        assert captured is step["captured"]
    return recorder


class _CorpusReplayEnv:
    """Recording-driven replay environment for the shared corpus.

    Mirrors what a faithful live adapter path would have done — recorded
    results delivered, consent parked and resolved from recorded approval
    decisions, the corpus AHP reducer applied — without any runtime. The
    recorded envelopes themselves are the deterministic inputs.
    """

    def __init__(self, recording: LoadedProtocolRecording) -> None:
        self._results = {
            str(entry.payload["id"]): entry.payload
            for entry in recording.envelopes
            if entry.direction == "result"
        }
        self._approvals = [
            entry for entry in recording.approvals if entry.state == "DECIDED"
        ]
        self._used: set[str] = set()
        self._parked: tuple[str, Any] | None = None
        self.submitted: list[str] = []

    @staticmethod
    def _counter_reducer(state: Any, action: Mapping[str, object]) -> dict[str, int]:
        assert action["kind"] == "increment"
        return {"count": int(state["count"]) + int(action["payload"]["by"])}

    def hooks(self, recording: LoadedProtocolRecording) -> ReplayHooks:
        hooks = ReplayHooks(
            submit=self.submit,
            drain=lambda: None,
            pending_approvals=self.pending,
            decide_approval=self.decide,
            cancel=lambda token: True,
        )
        if any(entry.kind == "action" for entry in recording.ahp):
            hooks = ReplayHooks(
                submit=hooks.submit,
                drain=hooks.drain,
                pending_approvals=hooks.pending_approvals,
                decide_approval=hooks.decide_approval,
                ahp_reducer=self._counter_reducer,
            )
        return hooks

    def submit(self, envelope: ControlEnvelope, completion: Any) -> bool:
        self.submitted.append(envelope.id)
        approval = next(
            (
                entry
                for entry in self._approvals
                if entry.operation == envelope.method
                and entry.target == envelope.target
                and entry.approval_id not in self._used
            ),
            None,
        )
        if approval is not None:
            self._used.add(approval.approval_id)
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
        recorded = self._results.get(envelope.id)
        if recorded is None:
            completion(ControlOutcome(envelope.id, envelope.trace_id, result={}))
        else:
            completion(_outcome(recorded))
        return True

    def pending(self) -> tuple[str, ...]:
        return ("apr-live-1",) if self._parked is not None else ()

    def decide(
        self, identifier: str, verdict: ApprovalVerdict, scope: ApprovalScope | None
    ) -> None:
        assert self._parked is not None
        request_id, completion = self._parked
        self._parked = None
        if verdict is ApprovalVerdict.ALLOW:
            completion(_outcome(self._results[request_id]))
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


def _subsequence_positions(
    submitted: list[str], recorded: list[str]
) -> list[tuple[int, int]]:
    """Pair each submitted id with its recorded position and a cursor."""

    positions: dict[str, int] = {value: index for index, value in enumerate(recorded)}
    cursor = 0
    pairs: list[tuple[int, int]] = []
    for value in submitted:
        position = positions.get(value, -1)
        pairs.append((position, cursor))
        if position >= cursor:
            cursor = position + 1
    return pairs


def _apply_mutation(
    document: Mapping[str, object], mutation: Mapping[str, object]
) -> bytes:
    from copy import deepcopy

    mutated = deepcopy(dict(document))
    operation = mutation["op"]
    if "swapEnvelopeEntries" in operation:
        first, second = operation["swapEnvelopeEntries"]
        entries = mutated["streams"]["envelopes"]
        entries[first], entries[second] = entries[second], entries[first]
    elif "setPath" in operation:
        path = operation["setPath"]
        node = mutated
        for part in path[:-1]:
            node = node[part]
        node[path[-1]] = operation["value"]
    elif "deletePath" in operation:
        path = operation["deletePath"]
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
            f"sha256:{hashlib.sha256(canonical_json(selected)).hexdigest()}"
        )
    return canonical_json(mutated) + b"\n"


def _build_protocol_record_replay(registry: ScenarioRegistry) -> None:
    state: dict[str, Any] = {}

    def reproduce_byte_for_byte(context: Any) -> None:
        corpus = protocol_corpus()
        observed = [
            {
                "name": scenario["name"],
                "identical": canonical_json(recorder.document())
                == canonical_json(scenario["document"]),
                "truncated": recorder.truncated,
            }
            for scenario in corpus["scenarios"]
            for recorder in (_record_corpus_scenario(scenario),)
        ]
        expected = [
            {"name": scenario["name"], "identical": True, "truncated": scenario["truncated"]}
            for scenario in corpus["scenarios"]
        ]
        context.assert_equal(
            "corpus-reproduced-byte-for-byte", expected, observed
        )

    def replay_matches_stated_reports(context: Any) -> None:
        corpus = protocol_corpus()
        observed = []
        expected = []
        for scenario in corpus["scenarios"]:
            recording = decode_protocol_recording(
                canonical_json(scenario["document"]) + b"\n"
            )
            environment = _CorpusReplayEnv(recording)
            report = replay_protocol(recording, environment.hooks(recording))
            stated = scenario["replay"]
            assert isinstance(stated, Mapping)
            recorded_requests = [
                str(entry.payload["id"])
                for entry in recording.envelopes
                if entry.direction == "request"
            ]
            ordered_subsequence = all(
                position == -1 or position >= cursor
                for position, cursor in _subsequence_positions(
                    environment.submitted, recorded_requests
                )
            )
            observed_entry = {
                "name": scenario["name"],
                "outcome": report.outcome,
                "truncated": report.truncated,
                "submittedInRecordedOrder": ordered_subsequence,
            }
            expected_entry = {
                "name": scenario["name"],
                "outcome": stated["outcome"],
                "truncated": bool(stated.get("truncated", False)),
                "submittedInRecordedOrder": True,
            }
            for observed_field, report_field, stated_key in (
                ("requests", "requests_replayed", "requestsReplayed"),
                ("stubs", "stubs_verified", "stubsVerified"),
                ("approvals", "approvals_resolved", "approvalsResolved"),
                ("cancellations", "cancellations", "cancellations"),
                ("ahpActions", "ahp_actions", "ahpActions"),
                ("ahpSnapshots", "ahp_snapshots_verified", "ahpSnapshotsVerified"),
            ):
                if stated_key in stated:
                    observed_entry[observed_field] = getattr(report, report_field)
                    expected_entry[observed_field] = stated[stated_key]
            observed.append(observed_entry)
            expected.append(expected_entry)
        context.assert_equal(
            "corpus-replays-to-stated-reports-with-recorded-order",
            expected,
            observed,
        )

    def mutations_rejected_or_detected(context: Any) -> None:
        corpus = protocol_corpus()
        observed = []
        expected = []
        for mutation in corpus["mutations"]:
            scenario = next(
                item
                for item in corpus["scenarios"]
                if item["name"] == mutation["scenario"]
            )
            payload = _apply_mutation(scenario["document"], mutation)
            if mutation["expect"] == "invalid":
                try:
                    decode_protocol_recording(payload)
                    outcome = "accepted"
                except ProtocolRecordingError:
                    outcome = "invalid"
            else:
                recording = decode_protocol_recording(payload)
                pristine = decode_protocol_recording(
                    canonical_json(scenario["document"]) + b"\n"
                )
                report = replay_protocol(
                    recording, _CorpusReplayEnv(pristine).hooks(pristine)
                )
                outcome = report.outcome
            observed.append((mutation["name"], outcome))
            expected.append((mutation["name"], mutation["expect"]))
        context.assert_equal(
            "mutations-rejected-or-detected", expected, observed
        )

    def secrets_never_stored(context: Any) -> None:
        corpus = protocol_corpus()
        scenario = next(
            item for item in corpus["scenarios"] if item["name"] == "secrets-redaction"
        )
        text = canonical_json(scenario["document"]).decode("utf-8")
        context.assert_equal(
            "secrets-absent-from-bytes",
            True,
            all(secret not in text for secret in scenario["secretsAbsent"]),
        )
        recording = decode_protocol_recording(
            canonical_json(scenario["document"]) + b"\n"
        )
        context.assert_equal(
            "redaction-marked-in-envelope",
            [True, ("arguments.passphrase",)],
            [
                recording.redaction_applied,
                recording.approvals[0].redaction_fields
                if recording.approvals
                else None,
            ],
        )

    def cleanup(context: Any) -> None:
        state.clear()
        context.assert_equal("workspace-released", True, not state)

    registry.register(
        ScenarioDefinition(
            id="AC-17-PROTOCOL-RECORD-REPLAY",
            title="Protocol traffic replays over the shared corpus with stubbed side effects",
            family=_FAMILY,
            requirements=("AVUI-SER-025", "AVUI-SER-026"),
            profile=_PROFILE,
            capabilities=("headless", "virtual-time"),
            setup=lambda context: None,
            steps=(
                Step(id="reproduce-byte-for-byte", run=reproduce_byte_for_byte),
                Step(
                    id="replay-matches-stated-reports",
                    run=replay_matches_stated_reports,
                ),
                Step(
                    id="mutations-rejected-or-detected",
                    run=mutations_rejected_or_detected,
                ),
                Step(id="secrets-never-stored", run=secrets_never_stored),
            ),
            cleanup=cleanup,
            timeout_ms=30_000,
        )
    )


# ---------------------------------------------------------------------------
# AC-17-TIME-TRAVEL-SCRUB
# ---------------------------------------------------------------------------


def _travel_event(sequence: int, payload: object) -> Event:
    return Event(
        type="input.text",
        seq=sequence,
        ts_ms=sequence * 10,
        source="backend:headless",
        payload=payload,
        trace_id="ac17-travel",
    )


def _travel_sample(sequence: int) -> Sample:
    return Sample(
        value={"reading": sequence},
        timestamp_ms=sequence,
        sequence=sequence,
        source_id="avui://app/ac17/provider/feed",
    )


def _travel_frame(index: int) -> DisplayList:
    style = Style()
    cells = tuple(
        Cell(grapheme=character, width=1, style=style)
        for character in f"frame{index}"
    )
    return DisplayList(
        seq=100 + index,
        epoch=0,
        size=Size(8, 3),
        ops=(RunOp(at=Point(0, 0), style=style, cells=cells),),
        cursor=Cursor(at=Point(len(f"frame{index}"), 0)),
        title=f"frame {index}",
    )


def _build_time_travel_scrub(registry: ScenarioRegistry) -> None:
    state: dict[str, Any] = {}

    def setup(context: Any) -> None:
        state["buffer"] = TimeTravelBuffer(
            event_capacity=3,
            provider_delta_capacity=2,
            frame_capacity=4,
            redaction_policy=RedactionPolicy(secret_values=(RECORD_SECRET,)),
        )

    def capture_and_bounds(context: Any) -> None:
        buffer: TimeTravelBuffer = state["buffer"]
        for index in range(6):
            buffer.capture_event(_travel_event(10 + index, {"text": f"t{index}"}))
            buffer.capture_frame(index * 10, _travel_frame(index))
        buffer.capture_provider_delta(_travel_sample(1))
        buffer.capture_provider_delta(_travel_sample(2))
        projection = buffer.scrub_state()
        context.assert_equal(
            "bounded-retention-evicts-oldest",
            {"events": 3, "providerDeltas": 0, "frames": 2},
            projection["eviction"],
        )
        context.assert_equal(
            "retained-frame-count-honors-capacity",
            4,
            buffer.frame_count,
        )

    def scrubbing(context: Any) -> None:
        buffer: TimeTravelBuffer = state["buffer"]
        buffer.scrub_to_index(1)
        context.assert_equal(
            "scrub-to-index", [1, False], [buffer.cursor_index(), buffer.cursor_live]
        )
        buffer.scrub_forward(2)
        context.assert_equal(
            "scrub-forward", [3, False], [buffer.cursor_index(), buffer.cursor_live]
        )
        buffer.scrub_backward(3)
        context.assert_equal(
            "scrub-clamped-to-oldest-retained",
            [0, False],
            [buffer.cursor_index(), buffer.cursor_live],
        )
        buffer.scrub_newest()
        context.assert_equal("scrub-newest-is-live", True, buffer.cursor_live)

    def evidence_window(context: Any) -> None:
        buffer: TimeTravelBuffer = state["buffer"]
        buffer.scrub_newest()
        window = buffer.evidence_window(2)
        documents = [entry.to_json() for entry in window]
        context.assert_equal("evidence-window-bounded", 2, len(window))
        context.assert_equal(
            "evidence-names-causative-events",
            [True, True],
            [
                document["eventWindow"]["firstSeq"] is not None
                for document in documents
            ],
        )

    def redaction_before_entry(context: Any) -> None:
        buffer: TimeTravelBuffer = state["buffer"]
        buffer.capture_event(
            _travel_event(100, {"password": RECORD_SECRET, "plain": "visible"})
        )
        context.assert_equal(
            "sensitive-payload-redacted-before-entry",
            True,
            bool(buffer.scrub_state()["redactionApplied"]),
        )

    def save_produces_recording(context: Any) -> None:
        scratch = TemporaryDirectory(prefix="ac17-travel-")
        state["scratch"] = scratch
        target = Path(scratch.name) / "travel.avui-record.json"
        recorder = ApplicationRecorder(
            application_id=APP_ID,
            application_version="1.0.0",
            configuration={"schema": "avui.app/v1"},
        )
        expected_frames = state["buffer"].frame_count
        state["buffer"].save(target, recorder)
        recording = load_recording(target)
        context.assert_equal(
            "saved-envelope-decodes",
            expected_frames,
            len(recording.display),
        )
        verified = verify_recording(recording)
        context.assert_equal("saved-envelope-verifies", True, verified.ok)

    def cleanup(context: Any) -> None:
        buffer = state.pop("buffer", None)
        if buffer is not None:
            buffer.close()
        scratch = state.pop("scratch", None)
        if scratch is not None:
            scratch.cleanup()
        state.clear()
        context.assert_equal("workspace-released", True, not state)

    registry.register(
        ScenarioDefinition(
            id="AC-17-TIME-TRAVEL-SCRUB",
            title="Bounded time-travel ring with scrubbing, redaction, and recording export",
            family=_FAMILY,
            requirements=("AVUI-OBS-015", "AVUI-OBS-016"),
            profile=_PROFILE,
            capabilities=("headless", "virtual-time"),
            setup=setup,
            steps=(
                Step(id="capture-and-bounds", run=capture_and_bounds),
                Step(id="scrubbing", run=scrubbing),
                Step(id="evidence-window", run=evidence_window),
                Step(id="redaction-before-entry", run=redaction_before_entry),
                Step(id="save-produces-recording", run=save_produces_recording),
            ),
            cleanup=cleanup,
            timeout_ms=30_000,
        )
    )


# ---------------------------------------------------------------------------
# AC-17-AUDIT-CHAIN-ROTATION
# ---------------------------------------------------------------------------


def _build_audit_chain_rotation(registry: ScenarioRegistry) -> None:
    state: dict[str, Any] = {}

    def _config(directory: Path) -> AuditStorageConfig:
        return AuditStorageConfig(
            app="ac17-demo",
            state_directory=directory,
            max_records=4,
            max_bytes=65_536,
            max_segment_records=2,
            max_segment_bytes=8_192,
            clock=lambda: AUDIT_CLOCK_MS,
        )

    def _audit_entry(index: int) -> AuditEntry:
        return AuditEntry(
            f"ses-{index}",
            "mcp",
            AuditClientIdentity("orchestrator", "1", "stdio", "same-user"),
            f"trace-{index}",
            "operation.invoke",
            "pending",
            {"arguments": {"value": index}},
            operation="get",
            target="avui://app/demo/model/items",
            correlation=AuditCorrelation(tool_call_id=f"tool-{index}"),
        )

    def setup(context: Any) -> None:
        scratch = TemporaryDirectory(prefix="ac17-audit-")
        state["scratch"] = scratch
        state["root"] = Path(scratch.name)

    def produce_and_redact(context: Any) -> None:
        store = AuditSegmentStore(_config(state["root"]))
        state["store"] = store
        log = AuditLog(
            timestamp_factory=lambda: "2026-09-01T10:14:03.512Z",
            record_sink=store.append,
            max_records=4,
            max_bytes=65_536,
        )
        state["log"] = log
        producers = LocalAuditProducers(log)
        record = producers.command_invoked(
            "trace-ac17-1",
            command="app.refresh",
            arguments={"password": RECORD_SECRET, "safe": "value"},
        )
        context.assert_equal(
            "operator-actions-audited",
            "operation.invoke",
            record.event if record else None,
        )
        context.assert_equal(
            "redaction-runs-before-write",
            ["arguments.password"],
            list(record.redaction_fields) if record else None,
        )
        context.assert_equal(
            "payload-digest-committed",
            True,
            bool(record and record.payload_digest.startswith("sha256:")),
        )
        segment_text = "\n".join(
            path.read_text(encoding="utf-8")
            for path in sorted((state["root"] / "audit").glob("seg_*.jsonl"))
        )
        context.assert_equal(
            "secrets-never-reach-the-log", False, RECORD_SECRET in segment_text
        )

    def rotation_and_recovery(context: Any) -> None:
        log: AuditLog = state["log"]
        store: AuditSegmentStore = state["store"]
        for index in range(2, 6):
            log.append(_audit_entry(index))
        retained = [record.record_id for record in store.records]
        context.assert_equal(
            "retention-marker-seals-and-evicts",
            "replay.marker",
            store.records[-1].event,
        )
        context.assert_equal(
            "eviction-is-itself-recorded",
            "retention-evicted",
            store.records[-1].status,
        )
        context.assert_equal(
            "retention-bound-enforced", True, store.count <= 4
        )
        segments = sorted((state["root"] / "audit").glob("seg_*.jsonl"))
        context.assert_equal("oldest-segment-retired", True, len(segments) < 4)
        store.close()
        state["store"] = None
        with AuditSegmentStore(_config(state["root"])) as recovered:
            context.assert_equal(
                "recovered-chain-continues",
                retained,
                [record.record_id for record in recovered.records],
            )
            context.assert_equal(
                "recovered-count-respects-bound", len(retained), recovered.count
            )

    def tamper_detected(context: Any) -> None:
        segment = min((state["root"] / "audit").glob("seg_*.jsonl"))
        payload = segment.read_text(encoding="utf-8")
        segment.write_text(
            payload.replace('"$schema":"avui.audit/v1"', '"$schema":"avui.audit/x"', 1),
            encoding="utf-8",
        )
        try:
            AuditSegmentStore(_config(state["root"]))
        except AuditStorageError:
            context.assert_equal("tampering-detected-at-recovery", True, True)
        else:
            context.assert_equal(
                "tampering-detected-at-recovery", "detected", "accepted"
            )

    def posix_modes(context: Any) -> None:
        if os.name != "posix":
            context.assert_equal("posix-only-mode-check-recorded", True, True)
            return
        context.assert_equal(
            "audit-directory-mode-0700",
            0o700,
            (state["root"] / "audit").stat().st_mode & 0o777,
        )
        segment = min((state["root"] / "audit").glob("seg_*.jsonl"))
        context.assert_equal(
            "audit-segment-mode-0600",
            0o600,
            segment.stat().st_mode & 0o777,
        )

    def cleanup(context: Any) -> None:
        store = state.pop("store", None)
        if store is not None:
            store.close()
        scratch = state.pop("scratch", None)
        if scratch is not None:
            scratch.cleanup()
        state.clear()
        context.assert_equal("workspace-released", True, not state)

    registry.register(
        ScenarioDefinition(
            id="AC-17-AUDIT-CHAIN-ROTATION",
            title="Digest-chained audit segments with rotation, redaction, and tamper evidence",
            family=_FAMILY,
            requirements=("AVUI-OBS-018", "AVUI-OBS-019", "AVUI-OBS-020"),
            profile=_PROFILE,
            capabilities=("headless", "virtual-time"),
            setup=setup,
            steps=(
                Step(id="produce-and-redact", run=produce_and_redact),
                Step(id="rotation-and-recovery", run=rotation_and_recovery),
                Step(id="tamper-detected", run=tamper_detected),
                Step(id="posix-modes", run=posix_modes),
            ),
            cleanup=cleanup,
            timeout_ms=30_000,
        )
    )


# ---------------------------------------------------------------------------
# AC-17-TAG-TELEMETRY-SERIES
# ---------------------------------------------------------------------------


class _TelemetryNode:
    """A minimal TaggableNode realization for headless telemetry replay."""

    def __init__(self, identifier: str, tags: list[str], type_name: str) -> None:
        self._identifier = identifier
        self._type_name = type_name
        self._tags = [TagAssignment(Tag.parse(tag), Provenance.CODE) for tag in tags]
        self.pseudo_states: set[str] = set()

    @property
    def identifier(self) -> str:
        return self._identifier

    @property
    def type_name(self) -> str:
        return self._type_name

    @property
    def tag_assignments(self) -> list[TagAssignment]:
        return list(self._tags)

    def add_tag(self, tag: Tag) -> None:
        self._tags.append(TagAssignment(tag, Provenance.CODE))

    def pseudo_state(self, name: str) -> bool:
        return name in self.pseudo_states

    @property
    def parent(self) -> _TelemetryNode | None:
        return None

    @property
    def children(self) -> tuple[_TelemetryNode, ...]:
        return ()


def _build_tag_telemetry_series(registry: ScenarioRegistry) -> None:
    state: dict[str, Any] = {}

    def setup(context: Any) -> None:
        document = telemetry_fixture()
        index = TagIndex()
        index.types.register_type("Panel")
        index.types.register_type("Chip")
        nodes: dict[str, _TelemetryNode] = {}
        for spec in document["nodes"]:
            node = _TelemetryNode(spec["id"], list(spec["tags"]), spec["type"])
            nodes[spec["id"]] = node
            index.notify_mounted(node)
        clock = VirtualClock()
        metrics = MetricRegistry(clock)
        engine = TagTelemetryEngine(index, metrics)
        state.update(
            document=document,
            nodes=nodes,
            clock=clock,
            metrics=metrics,
            engine=engine,
        )

    def fixture_case_replays(context: Any) -> None:
        document = state["document"]
        engine: TagTelemetryEngine = state["engine"]
        nodes: dict[str, _TelemetryNode] = state["nodes"]
        clock: VirtualClock = state["clock"]
        case = next(
            item
            for item in document["cases"]
            if item["name"] == "attribution-overlap-and-rollover"
        )
        for step in case["steps"]:
            operation = step["op"]
            if operation == "advance":
                clock.advance(int(step["ms"]))
            elif operation == "activate":
                assert engine.activate(step["queryId"], step["text"]) is True
            elif operation == "deactivate":
                assert engine.deactivate(step["queryId"]) is True
            elif operation == "emitEvent":
                engine.emit_event(nodes[step["node"]], step.get("count", 1))
            elif operation == "emitProviderError":
                engine.emit_provider_error(nodes[step["node"]])
            elif operation == "emitInvalidation":
                engine.emit_invalidation(nodes[step["node"]])
            elif operation == "emitFramePaintMs":
                engine.emit_frame_paint_ms(int(step["value"]), nodes[step["node"]])
            else:  # pragma: no cover - fixture grammar is closed
                raise AssertionError(f"unknown fixture op {operation!r}")
        context.assert_equal(
            "shared-fixture-replays-byte-identically",
            case["expected"],
            engine.serialize(),
        )

    def series_reach_metrics_pipeline(context: Any) -> None:
        metrics: MetricRegistry = state["metrics"]
        snapshot = metrics.snapshot()
        entries = snapshot.get("entries", {})
        telemetry_names = sorted(
            name for name in entries if str(name).startswith("avui.telemetry.")
        )
        context.assert_equal(
            "four-tag-scoped-series-in-metrics-pipeline",
            [
                "avui.telemetry.events",
                "avui.telemetry.frame_paint_ms",
                "avui.telemetry.invalidations",
                "avui.telemetry.provider_errors",
            ],
            telemetry_names,
        )

    def query_ceiling(context: Any) -> None:
        engine: TagTelemetryEngine = state["engine"]
        context.assert_equal(
            "normative-32-query-ceiling", MAX_TELEMETRY_QUERIES, engine.max_queries
        )
        context.assert_equal(
            "ceiling-is-bounded-not-advisory", True, MAX_TELEMETRY_QUERIES <= 32
        )
        engine.close()
        state["engine"] = None
        context.assert_equal("engine-closed-cleanly", True, True)

    def cleanup(context: Any) -> None:
        engine = state.pop("engine", None)
        if engine is not None:
            engine.close()
        state.clear()
        context.assert_equal("workspace-released", True, not state)

    registry.register(
        ScenarioDefinition(
            id="AC-17-TAG-TELEMETRY-SERIES",
            title="Tag-scoped telemetry series emitted into the metrics pipeline",
            family=_FAMILY,
            requirements=("AVUI-OBS-017", "AVUI-TAG-026"),
            profile=_PROFILE,
            capabilities=("headless", "virtual-time"),
            setup=setup,
            steps=(
                Step(id="fixture-case-replays", run=fixture_case_replays),
                Step(
                    id="series-reach-metrics-pipeline",
                    run=series_reach_metrics_pipeline,
                ),
                Step(id="query-ceiling", run=query_ceiling),
            ),
            cleanup=cleanup,
            timeout_ms=30_000,
        )
    )


def build_ac17_registry() -> ScenarioRegistry:
    """Register every AC-17 scenario once on a fresh registry."""

    registry = ScenarioRegistry()
    _build_app_record_replay(registry)
    _build_replay_modes_tamper(registry)
    _build_protocol_record_replay(registry)
    _build_time_travel_scrub(registry)
    _build_audit_chain_rotation(registry)
    _build_tag_telemetry_series(registry)
    return registry


__all__ = ["build_ac17_registry"]
