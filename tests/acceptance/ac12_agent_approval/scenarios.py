"""Registered AC-12 acceptance scenarios (Table 16.7, family AC-AGENT).

Four scenarios cover the catalog row:

- ``AC-12-DESTRUCTIVE-CONSENT`` — a destructive provider tool call from an
  external MCP session parks on consent, flows through the exact approval
  lifecycle of [file 09, Tables 10.5-10.6] (approve once, deny, timeout with
  deny default), executes only when allowed, and leaves one correlated audit
  chain per trace ID (AVUI-AGT-009/012, AVUI-CTL-022/023).
- ``AC-12-REMEMBERED-REVOKE`` — remembered consent scope under a trusted
  posture: offered only where permitted, auto-applied while active, revoked
  consent returns to prompting, and revoking the session grant denies at the
  capability check (AVUI-AGT-012, AVUI-CTL-021/022).
- ``AC-12-AUDIT-TRANSCRIPT`` — Schema 11.2 audit records with mandatory
  trace IDs, correlation fields, redaction-before-write, and payload
  digests, correlated with transcript tool blocks carrying the same trace
  and call IDs (AVUI-CTL-023, AVUI-AGT-009).
- ``AC-12-CANCELLATION-CHORD`` — the overlay's ``Esc`` denies and never
  allows; the interrupt chord cancels the agent-turn scope which withdraws
  the pending approval; a second press within the monotonic one-second
  window opens the force-quit confirmation; an idle press yields the status
  hint; recorded through the real B02 envelope (AVUI-AGT-016, AVUI-AGT-009,
  AVUI-TEST-029).
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from framework.registry import ScenarioDefinition, ScenarioRegistry, Step
from framework.runner import ScenarioContext

from avui.control import (
    ApprovalError,
    ApprovalOrigin,
    ApprovalOriginKind,
    ApprovalRequest,
    ApprovalScope,
    ApprovalVerdict,
    AuthorizationResult,
    CapabilityPolicyEngine,
    GrantId,
)
from avui.control.audit import (
    AuditClientIdentity,
    AuditCorrelation,
    AuditEntry,
    AuditLog,
    AuditRecord,
)
from avui.control.policy import ApprovalTimeoutRule
from avui.errors import ArgumentError
from avui.geometry import Point, Rect, Size
from avui.render import Canvas, Painter, display_list_from_canvas
from avui.runtime import (
    Application,
    InterruptController,
    InterruptHooks,
    InterruptPolicyConfig,
    Scope,
    ScopeKind,
    VirtualClock,
)
from avui.widgets import AgentTranscriptModel, TranscriptRole, TranscriptStatus

from .support import (
    FIXED_AUDIT_TIMESTAMP,
    SECRET_ARGUMENT,
    ApprovalSurfaceHarness,
    ControlPlaneHarness,
    destructive_request,
    make_approval_surface,
    make_control_plane,
)


def _paint_display_list(surface: ApprovalSurfaceHarness, size: Size) -> Any:
    for root in surface.tree.roots:
        root.measure(size)
        root.arrange(Rect(Point(), size))
    canvas = Canvas(size)
    painter = Painter(canvas, canvas.bounds)
    for root in surface.tree.roots:
        root.paint(painter)
    return display_list_from_canvas(canvas)


def _destructive_consent_scenario(registry: ScenarioRegistry) -> None:
    harness: ControlPlaneHarness | None = None

    def setup(context: ScenarioContext) -> None:
        nonlocal harness
        harness = make_control_plane(
            policy=CapabilityPolicyEngine(
                timeout_rules={
                    "command.invoke": ApprovalTimeoutRule(timeout_ms=1_000)
                }
            ),
        )

    def consent_parks(context: ScenarioContext) -> None:
        assert harness is not None
        token = harness.connect_session()
        outcomes = harness.call_tool("wipe-1", token)
        context.assert_equal(
            "AVUI-CTL-022.consent-required-parks-envelope",
            {"code": "consent.required", "parked": 1},
            {
                "code": outcomes[0].error.code.value,  # type: ignore[union-attr]
                "parked": harness.dispatcher.counters.active_parked,
            },
        )
        record = harness.approvals.find("control-1")
        assert record is not None
        context.assert_equal(
            "AVUI-CTL-022.request-carries-origin-risk-and-redaction",
            {
                "state": "REQUESTED",
                "capability": "provider.exec",
                "risk": "high",
                "session": "review-agent",
                "trace": "trace-wipe-1",
                "secret": "[REDACTED]",
                "timeout_ms": 1_000,
            },
            {
                "state": record.state.value,
                "capability": record.request.capability,
                "risk": record.request.risk.value,
                "session": record.request.session_id,
                "trace": record.request.trace_id,
                "secret": record.request.arguments["secret"],
                "timeout_ms": record.request.timeout_ms,
            },
        )

    def lifecycle_and_approve(context: ScenarioContext) -> None:
        assert harness is not None
        illegal: list[str] = []
        try:
            harness.approvals.decide_operator("control-1", ApprovalVerdict.ALLOW)
        except ApprovalError:
            illegal.append("decide-from-requested")
        presented = harness.approvals.present("control-1")
        try:
            harness.approvals.present("control-1")
        except ApprovalError:
            illegal.append("present-from-presented")
        context.assert_equal(
            "AVUI-AGT-009.illegal-transitions-rejected",
            ["decide-from-requested", "present-from-presented"],
            illegal,
        )
        context.assert_equal(
            "AVUI-AGT-009.requested-to-presented",
            "PRESENTED",
            presented.state.value,
        )
        decided = harness.approvals.decide_operator(
            "control-1", ApprovalVerdict.ALLOW, ApprovalScope.ONCE
        )
        harness.drain()
        context.assert_equal(
            "AVUI-AGT-009.allow-once-decides-and-executes",
            {
                "state": "DECIDED",
                "verdict": "allow",
                "scope": "once",
                "via": "operator",
                "executed": 1,
            },
            {
                "state": decided.state.value,
                "verdict": decided.verdict.value if decided.verdict else None,
                "scope": decided.scope.value if decided.scope else None,
                "via": decided.via.value if decided.via else None,
                "executed": len(harness.executed),
            },
        )

    def deny_blocks(context: ScenarioContext) -> None:
        assert harness is not None
        outcomes = harness.call_tool("wipe-2", harness.active_token)
        context.assert_equal(
            "AVUI-CTL-022.denied-call-consents-again",
            "consent.required",
            outcomes[0].error.code.value,  # type: ignore[union-attr]
        )
        harness.approvals.present("control-2")
        denied = harness.approvals.decide_operator("control-2", ApprovalVerdict.DENY)
        harness.drain()
        context.assert_equal(
            "AVUI-CTL-022.deny-blocks-execution",
            {
                "state": "DECIDED",
                "verdict": "deny",
                "scope": None,
                "outcome": "consent.denied",
                "executed": 1,
            },
            {
                "state": denied.state.value,
                "verdict": denied.verdict.value if denied.verdict else None,
                "scope": denied.scope.value if denied.scope else None,
                "outcome": outcomes[-1].error.code.value,  # type: ignore[union-attr]
                "executed": len(harness.executed),
            },
        )
        withdrawn_rejected = False
        try:
            harness.approvals.withdraw("control-2")
        except ApprovalError:
            withdrawn_rejected = True
        context.assert_equal(
            "AVUI-AGT-009.terminal-records-never-transition",
            True,
            withdrawn_rejected,
        )

    def timeout_blocks(context: ScenarioContext) -> None:
        assert harness is not None
        outcomes = harness.call_tool("wipe-3", harness.active_token)
        harness.approvals.present("control-3")
        harness.clock.advance_ms(1_000)
        harness.application.scheduler.run_due()
        harness.drain()
        timed = harness.approvals.find("control-3")
        assert timed is not None
        context.assert_equal(
            "AVUI-AGT-012.timeout-applies-deny-default-and-blocks",
            {
                "state": "TIMED_OUT",
                "verdict": "deny",
                "via": "timeout-default",
                "outcome": "consent.denied",
                "executed": 1,
            },
            {
                "state": timed.state.value,
                "verdict": timed.verdict.value if timed.verdict else None,
                "via": timed.via.value if timed.via else None,
                "outcome": outcomes[-1].error.code.value,  # type: ignore[union-attr]
                "executed": len(harness.executed),
            },
        )
        untrusted = make_control_plane()
        rejected = False
        try:
            untrusted.approvals.create(
                ApprovalRequest(
                    "allow-on-timeout",
                    "filesystem.write",
                    "write-file",
                    "avui://app/agentops/view/main/widget/editor",
                    {"path": "/workspace/deploy.lock"},
                    ApprovalOrigin(
                        ApprovalOriginKind.EXTERNAL,
                        "review-agent",
                        "1.2",
                        "stdio",
                        "mcp",
                        "local-process",
                    ),
                    destructive_request("x").risk,
                    "trace-allow-on-timeout",
                    "Overwrite the deployment lock file",
                    timeout_ms=2_000,
                    timeout_default=ApprovalVerdict.ALLOW,
                )
            )
        except ApprovalError:
            rejected = True
        finally:
            untrusted.close()
        context.assert_equal(
            "AVUI-AGT-012.allow-on-timeout-rejected-untrusted",
            True,
            rejected,
        )

    def audit_correlation(context: ScenarioContext) -> None:
        assert harness is not None
        correlated = [
            record for record in harness.audit.records
            if record.trace_id == "trace-wipe-1"
        ]
        context.assert_equal(
            "AVUI-CTL-023.one-trace-reconstructs-the-incident",
            [
                "operation.invoke",
                "capability.check",
                "approval.requested",
                "approval.presented",
                "approval.decided",
                "operation.result",
            ],
            [record.event for record in correlated],
        )
        check = correlated[1]
        assert check.capability_check is not None
        final = correlated[-1]
        context.assert_equal(
            "AVUI-CTL-023.capability-check-and-approval-reference",
            {
                "result": "consent-required",
                "decided_approval_ref": "avui://app/agentops/approval/control-1",
                "result_event": "operation.result",
            },
            {
                "result": check.capability_check.result,
                "decided_approval_ref": correlated[4].approval_ref,
                "result_event": final.event,
            },
        )
        every_trace = all(record.trace_id for record in correlated)
        secret_free = all(
            SECRET_ARGUMENT not in str(record.to_json())
            for record in harness.audit.records
        )
        redacted = [
            record for record in correlated if record.redaction_fields
        ]
        digests_ok = all(
            record.payload_digest.startswith("sha256:")
            and len(record.payload_digest) == 71
            for record in correlated
        )
        context.assert_equal(
            "AVUI-CTL-023.redaction-before-write-and-payload-digest",
            {
                "trace_ids_mandatory": True,
                "secret_absent": True,
                "redaction_field_records": 5,
                "payload_digests": True,
            },
            {
                "trace_ids_mandatory": every_trace,
                "secret_absent": secret_free,
                "redaction_field_records": len(redacted),
                "payload_digests": digests_ok,
            },
        )

    def cleanup(context: ScenarioContext) -> None:
        assert harness is not None
        context.assert_equal(
            "AVUI-AGT-009.cleanup-no-pending-approvals",
            (),
            harness.approvals.pending_identifiers,
        )
        harness.close()

    registry.register(
        ScenarioDefinition(
            id="AC-12-DESTRUCTIVE-CONSENT",
            title="Destructive tool approve, deny, and timeout with audit",
            family="AC-AGENT",
            requirements=(
                "AVUI-AGT-009",
                "AVUI-AGT-012",
                "AVUI-CTL-022",
                "AVUI-CTL-023",
            ),
            profile="TP-HEADLESS-80x24",
            capabilities=("headless", "virtual-time"),
            setup=setup,
            steps=(
                Step(id="consent-parks", run=consent_parks),
                Step(id="lifecycle-and-approve", run=lifecycle_and_approve),
                Step(id="deny-blocks", run=deny_blocks),
                Step(id="timeout-blocks", run=timeout_blocks),
                Step(id="audit-correlation", run=audit_correlation),
            ),
            cleanup=cleanup,
        )
    )


def _remembered_revoke_scenario(registry: ScenarioRegistry) -> None:
    harness: ControlPlaneHarness | None = None

    def setup(context: ScenarioContext) -> None:
        nonlocal harness
        harness = make_control_plane(trusted=True, granted_session=True)
        harness.connect_session()

    def remembered_requires_trusted(context: ScenarioContext) -> None:
        assert harness is not None
        untrusted = make_control_plane()
        context.assert_equal(
            "AVUI-AGT-012.untrusted-posture-offers-no-remembered-scope",
            False,
            untrusted.approvals.remembered_allowed,
        )
        untrusted.approvals.create(destructive_request("untrusted-1"))
        untrusted.approvals.present("untrusted-1")
        rejected = False
        try:
            untrusted.approvals.decide_operator(
                "untrusted-1", ApprovalVerdict.ALLOW, ApprovalScope.REMEMBERED
            )
        except ApprovalError:
            rejected = True
        finally:
            untrusted.close()
        context.assert_equal(
            "AVUI-AGT-012.remembered-decision-rejected-untrusted",
            True,
            rejected,
        )
        context.assert_equal(
            "AVUI-CTL-021.trusted-session-grant-active",
            AuthorizationResult.GRANTED,
            harness.sessions.authorize(
                "review-agent",
                harness.active_token,
                GrantId.PROVIDER_EXEC,
                "avui://app/agentops/command/deploy.wipe",
            ),
        )

    def consent_then_remembered_allow(context: ScenarioContext) -> None:
        assert harness is not None
        outcomes = harness.call_tool("wipe-1", harness.active_token)
        context.assert_equal(
            "AVUI-CTL-022.sensitive-tool-consents-despite-grant",
            "consent.required",
            outcomes[0].error.code.value,  # type: ignore[union-attr]
        )
        harness.approvals.present("control-1")
        decided = harness.approvals.decide_operator(
            "control-1", ApprovalVerdict.ALLOW, ApprovalScope.REMEMBERED
        )
        harness.drain()
        inspection = harness.approvals.remembered_policy_inspection()
        context.assert_equal(
            "AVUI-AGT-012.remembered-scope-executes-and-persists",
            {
                "state": "DECIDED",
                "scope": "remembered",
                "executed": 1,
                "policy_entries": 1,
                "policy_id_recorded": True,
            },
            {
                "state": decided.state.value,
                "scope": decided.scope.value if decided.scope else None,
                "executed": len(harness.executed),
                "policy_entries": inspection["count"],
                "policy_id_recorded": decided.remembered_policy_id is not None,
            },
        )

    def remembered_auto_applies(context: ScenarioContext) -> None:
        assert harness is not None
        outcomes = harness.call_tool("wipe-2", harness.active_token)
        granted_checks = [
            record
            for record in harness.audit.records
            if record.trace_id == "trace-wipe-2"
            and record.event == "capability.check"
        ]
        check = granted_checks[0].capability_check
        context.assert_equal(
            "AVUI-CTL-022.remembered-consent-auto-applies-without-prompt",
            {
                "outcome_ok": True,
                "approval_registry": ("control-1",),
                "pending": (),
                "capability_check": "granted",
                "executed": 2,
            },
            {
                "outcome_ok": outcomes[-1].ok,
                "approval_registry": harness.approvals.identifiers,
                "pending": harness.approvals.pending_identifiers,
                "capability_check": check.result if check else None,
                "executed": len(harness.executed),
            },
        )

    def revoke_remembered(context: ScenarioContext) -> None:
        assert harness is not None
        decided = harness.approvals.find("control-1")
        assert decided is not None and decided.remembered_policy_id is not None
        context.assert_equal(
            "AVUI-AGT-012.remembered-grant-is-revocable",
            True,
            harness.approvals.revoke_remembered_policy(
                decided.remembered_policy_id
            ),
        )
        token = harness.active_token
        outcomes = harness.call_tool("wipe-3", token)
        context.assert_equal(
            "AVUI-AGT-012.revoked-consent-returns-to-prompting",
            "consent.required",
            outcomes[0].error.code.value,  # type: ignore[union-attr]
        )
        harness.approvals.present("control-2")
        harness.approvals.decide_operator("control-2", ApprovalVerdict.DENY)
        harness.drain()

    def revoke_session_grant(context: ScenarioContext) -> None:
        assert harness is not None
        context.assert_equal(
            "AVUI-CTL-021.grant-revocation-takes-effect",
            True,
            harness.sessions.revoke("review-agent", GrantId.PROVIDER_EXEC),
        )
        outcomes = harness.call_tool("wipe-4", harness.active_token)
        context.assert_equal(
            "AVUI-CTL-021.revoked-grant-denies-at-capability-check",
            "capability.denied",
            outcomes[0].error.code.value,  # type: ignore[union-attr]
        )

    def cleanup(context: ScenarioContext) -> None:
        assert harness is not None
        context.assert_equal(
            "AVUI-AGT-009.cleanup-no-pending-approvals",
            (),
            harness.approvals.pending_identifiers,
        )
        harness.close()

    registry.register(
        ScenarioDefinition(
            id="AC-12-REMEMBERED-REVOKE",
            title="Remembered consent scope and grant revocation",
            family="AC-AGENT",
            requirements=(
                "AVUI-AGT-012",
                "AVUI-CTL-021",
                "AVUI-CTL-022",
            ),
            profile="TP-HEADLESS-80x24",
            capabilities=("headless", "virtual-time"),
            setup=setup,
            steps=(
                Step(id="remembered-requires-trusted", run=remembered_requires_trusted),
                Step(id="consent-then-remembered-allow", run=consent_then_remembered_allow),
                Step(id="remembered-auto-applies", run=remembered_auto_applies),
                Step(id="revoke-remembered", run=revoke_remembered),
                Step(id="revoke-session-grant", run=revoke_session_grant),
            ),
            cleanup=cleanup,
        )
    )


def _audit_transcript_scenario(registry: ScenarioRegistry) -> None:
    transcript: AgentTranscriptModel | None = None
    audit_log: Any = None

    def setup(context: ScenarioContext) -> None:
        nonlocal transcript, audit_log
        transcript = AgentTranscriptModel()
        audit_log = AuditLog(timestamp_factory=lambda: FIXED_AUDIT_TIMESTAMP)

    def transcript_tool_blocks(context: ScenarioContext) -> None:
        assert transcript is not None
        transcript.append_block(
            TranscriptRole.USER, "wipe the staging deployment", 1_000
        )
        transcript.append_block(
            TranscriptRole.TOOL,
            "wiping staging",
            1_050,
            status=TranscriptStatus.PENDING,
            tool_name="deploy.wipe",
            call_id="tc-44",
            trace_id="trc_77aa01",
        )
        blocks = transcript.blocks
        metadata_rejected = False
        try:
            transcript.append_block(
                TranscriptRole.USER,
                "x",
                1_100,
                tool_name="deploy.wipe",
            )
        except ArgumentError:
            metadata_rejected = True
        context.assert_equal(
            "AVUI-AGT-009.tool-blocks-carry-trace-and-call-ids",
            {
                "roles": ["user", "tool"],
                "trace": "trc_77aa01",
                "call": "tc-44",
                "tool": "deploy.wipe",
                "user_metadata_rejected": True,
            },
            {
                "roles": [block.role.value for block in blocks],
                "trace": blocks[1].trace_id,
                "call": blocks[1].call_id,
                "tool": blocks[1].tool_name,
                "user_metadata_rejected": metadata_rejected,
            },
        )

    def audit_correlation_fields(context: ScenarioContext) -> None:
        assert audit_log is not None
        record = audit_log.append(
            AuditEntry(
                "ses_3c19",
                "mcp",
                AuditClientIdentity("orchestrator-cli", "0.4", "stdio", "same-user"),
                "trc_77aa01",
                "operation.invoke",
                "ok",
                {
                    "command": "deploy.wipe",
                    "arguments": {"confirm": True, "token": "raw-secret-value"},
                },
                operation="command.invoke",
                target="avui://app/agentops/command/deploy.wipe",
                correlation=AuditCorrelation("blk-188", "tc-44"),
            )
        )
        second = audit_log.append(
            AuditEntry(
                "ses_3c19",
                "mcp",
                AuditClientIdentity("orchestrator-cli", "0.4", "stdio", "same-user"),
                "trc_77aa01",
                "operation.result",
                "ok",
                None,
                operation="command.invoke",
                target="avui://app/agentops/command/deploy.wipe",
                correlation=AuditCorrelation("blk-188", "tc-44"),
                error_code=None,
            )
        )
        document = record.to_json()
        context.assert_equal(
            "AVUI-CTL-023.correlation-and-session-sequence",
            {
                "correlation": {
                    "transcriptBlockId": "blk-188",
                    "toolCallId": "tc-44",
                },
                "sequences": [1, 2],
                "trace": "trc_77aa01",
            },
            {
                "correlation": document["correlation"],
                "sequences": [record.sequence, second.sequence],
                "trace": document["traceId"],
            },
        )
        context.assert_equal(
            "AVUI-CTL-023.redacted-before-write-with-digest-commitment",
            {
                "applied": True,
                "fields": ["arguments.token"],
                "payload_retained": False,
                "digest": "sha256:"
                + _sha256(
                    {
                        "command": "deploy.wipe",
                        "arguments": {"confirm": True, "token": "raw-secret-value"},
                    }
                ),
            },
            {
                "applied": document["redaction"]["applied"],
                "fields": document["redaction"]["fields"],
                "payload_retained": "payload" in document,
                "digest": record.payload_digest,
            },
        )
        roundtrip = AuditRecord.from_json(document)
        context.assert_equal(
            "AVUI-CTL-023.schema-round-trips",
            ("blk-188", "tc-44", "trc_77aa01"),
            (
                roundtrip.correlation.transcript_block_id,
                roundtrip.correlation.tool_call_id,
                roundtrip.trace_id,
            ),
        )

    def transcript_cancelled_marker(context: ScenarioContext) -> None:
        assert transcript is not None
        transcript.append_block(
            TranscriptRole.TOOL,
            "wiping staging",
            1_200,
            status=TranscriptStatus.CANCELLED,
            tool_name="deploy.wipe",
            call_id="tc-44",
            trace_id="trc_77aa01",
            error_digest="sha256:cancelled-by-interrupt",
        )
        last = transcript.blocks[-1]
        context.assert_equal(
            "AVUI-AGT-009.cancelled-tool-block-marked",
            {
                "status": "CANCELLED",
                "trace": "trc_77aa01",
                "digest": "sha256:cancelled-by-interrupt",
            },
            {
                "status": last.status.value,
                "trace": last.trace_id,
                "digest": last.error_digest,
            },
        )

    def cleanup(context: ScenarioContext) -> None:
        assert audit_log is not None
        audit_log.close()

    registry.register(
        ScenarioDefinition(
            id="AC-12-AUDIT-TRANSCRIPT",
            title="Correlated audit records and transcript tool blocks",
            family="AC-AGENT",
            requirements=("AVUI-CTL-023", "AVUI-AGT-009"),
            profile="TP-HEADLESS-80x24",
            capabilities=("headless", "virtual-time"),
            setup=setup,
            steps=(
                Step(id="transcript-tool-blocks", run=transcript_tool_blocks),
                Step(id="audit-correlation-fields", run=audit_correlation_fields),
                Step(id="transcript-cancelled-marker", run=transcript_cancelled_marker),
            ),
            cleanup=cleanup,
        )
    )


def _sha256(value: Any) -> str:
    import hashlib
    import json

    encoded = json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _cancellation_scenario(registry: ScenarioRegistry) -> None:
    surface: ApprovalSurfaceHarness | None = None
    interrupts: InterruptController | None = None
    runtime_clock: VirtualClock | None = None
    turn_scope: Scope | None = None
    transcript: AgentTranscriptModel | None = None
    prompts: list[str] = []
    hints: list[str] = []

    def setup(context: ScenarioContext) -> None:
        nonlocal surface, interrupts, runtime_clock, turn_scope, transcript
        surface = make_approval_surface()
        runtime_clock = VirtualClock(10_000)
        application = Application("agentops", runtime_clock)
        prompts.clear()
        hints.clear()

        def request_confirmation(prompt: str, resolve: Any) -> bool:
            prompts.append(prompt)
            resolve(False)
            return True

        def status_hint(hint: str) -> None:
            hints.append(hint)

        interrupts = InterruptController(
            application,
            InterruptPolicyConfig(),
            InterruptHooks(
                status_hint=status_hint,
                request_confirmation=request_confirmation,
            ),
        )
        turn_scope = application.root_scope.create_child(
            ScopeKind.COMMAND, "agent-turn"
        )
        assert interrupts.register_foreground(turn_scope, "agent-turn") == 1
        transcript = AgentTranscriptModel()

    def esc_denies(context: ScenarioContext) -> None:
        assert surface is not None
        recorder = context.adapters("recorder")
        surface.request("write-1")
        surface.drain()
        record = surface.approvals.find("write-1")
        assert record is not None
        context.assert_equal(
            "AVUI-AGT-009.overlay-presents-requested",
            {"state": "PRESENTED", "open": True, "current": "write-1"},
            {
                "state": record.state.value,
                "open": surface.approval.is_open,
                "current": surface.approval.current_approval_id,
            },
        )
        sequence = 0

        def capture() -> bool:
            nonlocal sequence
            sequence += 1
            surface.clock.advance(50)
            frame = _paint_display_list(surface, Size(80, 24))
            return recorder.capture_frame(
                surface.clock.now_ms, replace(frame, seq=sequence)
            )

        first = capture()
        surface.key("Esc")
        surface.drain()
        decided = surface.approvals.find("write-1")
        assert decided is not None
        second = capture()
        context.assert_equal(
            "AVUI-AGT-016.esc-denies-never-allows",
            {
                "state": "DECIDED",
                "verdict": "deny",
                "overlay_open": False,
                "frames": (True, True),
            },
            {
                "state": decided.state.value,
                "verdict": decided.verdict.value if decided.verdict else None,
                "overlay_open": surface.approval.is_open,
                "frames": (first, second),
            },
        )

    def interrupt_withdraws(context: ScenarioContext) -> None:
        assert surface is not None and interrupts is not None
        assert turn_scope is not None and transcript is not None
        surface.approvals.create(
            destructive_request("write-2"),
            requester_scope=turn_scope,
        )
        surface.drain()
        transcript.append_block(
            TranscriptRole.TOOL,
            "wiping production",
            surface.clock.now_ms,
            status=TranscriptStatus.PENDING,
            tool_name="write-file",
            call_id="tc-81",
            trace_id="trace-write-2",
        )
        outcome = interrupts.interrupt()
        context.assert_equal(
            "AVUI-AGT-016.first-press-cancels-foreground-scope",
            {"outcome": "foreground-cancelled", "scope_cancelled": True},
            {
                "outcome": outcome.value,
                "scope_cancelled": turn_scope.cancel_requested,
            },
        )
        turn_scope.teardown()
        surface.drain()
        withdrawn = surface.approvals.find("write-2")
        assert withdrawn is not None
        transcript.append_block(
            TranscriptRole.TOOL,
            "wiping production",
            surface.clock.now_ms + 1,
            status=TranscriptStatus.CANCELLED,
            tool_name="write-file",
            call_id="tc-81",
            trace_id="trace-write-2",
        )
        context.assert_equal(
            "AVUI-AGT-009.cancelled-scope-withdraws-without-grant",
            {
                "state": "WITHDRAWN",
                "verdict": None,
                "scope": None,
                "transcript_status": "CANCELLED",
            },
            {
                "state": withdrawn.state.value,
                "verdict": withdrawn.verdict.value if withdrawn.verdict else None,
                "scope": withdrawn.scope.value if withdrawn.scope else None,
                "transcript_status": transcript.blocks[-1].status.value,
            },
        )
        surface.approvals.create(destructive_request("write-3", session_id="ses-b"))
        surface.drain()
        withdrawn_count = surface.approvals.withdraw_session("ses-b")
        surface.drain()
        context.assert_equal(
            "AVUI-AGT-009.session-revocation-withdraws-pending",
            {"count": 1, "state": "WITHDRAWN"},
            {
                "count": withdrawn_count,
                "state": surface.approvals.find("write-3").state.value,  # type: ignore[union-attr]
            },
        )

    def double_press_confirmation(context: ScenarioContext) -> None:
        assert interrupts is not None and runtime_clock is not None
        runtime_clock.advance_ms(500)
        outcome = interrupts.interrupt()
        context.assert_equal(
            "AVUI-AGT-016.second-press-within-window-opens-confirmation",
            {
                "outcome": "confirmation-requested",
                "prompt": (
                    "Force-quit AVUI? The current session will be shut down."
                ),
                "counters": 1,
            },
            {
                "outcome": outcome.value,
                "prompt": prompts[0] if prompts else "",
                "counters": interrupts.counters.confirmations_requested,
            },
        )

    def idle_hint(context: ScenarioContext) -> None:
        assert interrupts is not None and runtime_clock is not None
        runtime_clock.advance_ms(2_000)
        outcome = interrupts.interrupt()
        context.assert_equal(
            "AVUI-AGT-016.idle-press-yields-status-hint",
            {
                "outcome": "idle-hint",
                "hint": (
                    "nothing to interrupt; press again within 1 s to force-quit"
                ),
            },
            {
                "outcome": outcome.value,
                "hint": hints[0] if hints else "",
            },
        )

    def cleanup(context: ScenarioContext) -> None:
        assert surface is not None and interrupts is not None
        context.assert_equal(
            "AVUI-AGT-009.cleanup-no-pending-approvals",
            (),
            surface.approvals.pending_identifiers,
        )
        surface.close()
        interrupts.close()

    registry.register(
        ScenarioDefinition(
            id="AC-12-CANCELLATION-CHORD",
            title="Esc denial, interrupt withdrawal, and the chord policy",
            family="AC-AGENT",
            requirements=("AVUI-AGT-016", "AVUI-AGT-009", "AVUI-TEST-029"),
            profile="TP-HEADLESS-80x24",
            capabilities=("headless", "virtual-time", "recording"),
            setup=setup,
            steps=(
                Step(id="esc-denies", run=esc_denies),
                Step(id="interrupt-withdraws", run=interrupt_withdraws),
                Step(id="double-press-confirmation", run=double_press_confirmation),
                Step(id="idle-hint", run=idle_hint),
            ),
            cleanup=cleanup,
        )
    )


def build_ac12_registry() -> ScenarioRegistry:
    """Register every AC-12 scenario once."""

    registry = ScenarioRegistry()
    _destructive_consent_scenario(registry)
    _remembered_revoke_scenario(registry)
    _audit_transcript_scenario(registry)
    _cancellation_scenario(registry)
    return registry


__all__ = ["build_ac12_registry"]
