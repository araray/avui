"""``config.reload`` control operation adapter (AVUI-CFG-023, ADR-0002)."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from avui.config.construction import load_fully_validated_app
from avui.config.normalize import normalize_app_document
from avui.config.reload import ReloadDeniedError, ReloadValidationError
from avui.control.audit import AuditLog
from avui.control.reload_operation import (
    ConsentDeniedError,
    ConsentRequiredError,
    RELOAD_GRANT,
    ReloadOperationAdapter,
    ReloadOperationError,
    ReloadRequestEnvelope,
    advertise_reload_operation,
    consent_summary,
    decode_reload_request,
    document_digest,
    reload_request_from_json,
    validate_reload_result,
)
from avui.errors import AvuiError

BASE_DOCUMENT = """
schema: avui.app/v1
application: {name: Reload Demo, id: com.example.reload-demo, profile: core}
settings: {target_fps: 30}
providers:
  ticker:
    type: timer
    interval: 1.0
    stale_after: 5.0
    max_parallel: 1
  feed:
    type: command
    argv: ["cat", "feed.log"]
    interval: 2.0
    stale_after: 10.0
views:
  main:
    focus: quit
    children:
      - type: stack
        id: root
        children:
          - type: label
            id: title
            text: Hello
          - type: button
            id: quit
            text: Quit
            command: command:app.quit
  side:
    children:
      - type: label
        id: side-note
        text: Side
keymaps:
  - key: Ctrl+X
    command: command:app.quit
bindings:
  - id: t
    source: provider:ticker
    target: widget:title.text
  - id: f
    source: provider:feed
    target: widget:side-note.text
"""

TARGET = "avui://app/com.example.reload-demo"


def _canonical(text: str = BASE_DOCUMENT) -> dict[str, Any]:
    import os
    import tempfile

    directory = Path(tempfile.mkdtemp())
    path = directory / "app.yaml"
    path.write_text(text, encoding="utf-8")
    os.chmod(path, 0o600)
    result = load_fully_validated_app(path)
    assert result.ok, [item.code for item in result.source.diagnostics]
    return normalize_app_document(result)


def _mutated(base: dict[str, Any], path: str, value: Any) -> dict[str, Any]:
    document = deepcopy(base)
    node: Any = document
    segments = path.split(".")
    for segment in segments[:-1]:
        node = node[int(segment)] if isinstance(node, list) else node[segment]
    last = segments[-1]
    if value is _MISSING:
        if isinstance(node, list):
            del node[int(last)]
        else:
            del node[last]
    elif isinstance(node, list):
        node[int(last)] = value
    else:
        node[last] = value
    return document


_MISSING = object()


def _request(
    document: Mapping[str, Any],
    *,
    id: str = "op-1",
    trace_id: str = "tr-1",
    target: str = TARGET,
    allow: Mapping[str, object] | None = None,
    digest: str | None = None,
    method: str = "config.reload",
    envelope: str = "avui.control/v1",
    extra: Mapping[str, object] | None = None,
) -> dict[str, object]:
    arguments: dict[str, object] = {
        "document": dict(document),
        "documentDigest": digest or document_digest(document),
    }
    if allow is not None:
        arguments["allow"] = dict(allow)
    request: dict[str, object] = {
        "envelope": envelope,
        "id": id,
        "method": method,
        "target": target,
        "arguments": arguments,
        "traceId": trace_id,
    }
    if extra is not None:
        request.update(extra)
    return request


class FakeTarget:
    """Protocol-faithful reload target with observable call evidence."""

    def __init__(
        self,
        document: dict[str, Any],
        generation: int = 7,
        *,
        apply_error: Exception | None = None,
    ) -> None:
        self.document = deepcopy(document)
        self.generation = generation
        self.apply_error = apply_error
        self.writer_events: list[str] = []
        self.running_document_calls = 0
        self.restarts: list[str] = []
        self.rebuilds: list[str] = []
        self.captured: dict[str, Any] = {}

    def running_document(self) -> Mapping[str, Any]:
        self.running_document_calls += 1
        return self.document

    def configuration_generation(self) -> int:
        return self.generation

    def run_on_writer(self, operation: Callable[[], Any]) -> Any:
        self.writer_events.append("enter")
        try:
            return operation()
        finally:
            self.writer_events.append("exit")

    def apply_reload_changes(
        self, changes: Sequence[Any], candidate: Mapping[str, Any]
    ) -> None:
        self.writer_events.append("apply")
        if self.apply_error is not None:
            raise self.apply_error
        for change in changes:
            self.captured[change.path] = _value_at(self.document, change.path)
            _apply_at(self.document, change.path, _value_at(candidate, change.path))

    def restart_provider(self, provider_id: str) -> None:
        self.writer_events.append(f"restart:{provider_id}")
        self.restarts.append(provider_id)

    def rebuild_view(self, view_id: str) -> None:
        self.writer_events.append(f"rebuild:{view_id}")
        self.rebuilds.append(view_id)

    def restore_reload_changes(self, changes: Sequence[Any]) -> None:
        self.writer_events.append("restore")
        for change in changes:
            prior = self.captured.get(change.path, _MISSING)
            _apply_at(self.document, change.path, prior)

    def advance_configuration_generation(self) -> int:
        self.writer_events.append("advance")
        self.generation += 1
        return self.generation


def _value_at(document: Mapping[str, Any], path: str) -> Any:
    node: Any = document
    for segment in path.split("."):
        if isinstance(node, list):
            index = int(segment)
            if index >= len(node):
                return _MISSING
            node = node[index]
        elif isinstance(node, Mapping) and segment in node:
            node = node[segment]
        else:
            return _MISSING
    return node


def _apply_at(document: dict[str, Any], path: str, value: Any) -> None:
    node: Any = document
    segments = path.split(".")
    for segment in segments[:-1]:
        node = node[int(segment)] if isinstance(node, list) else node[segment]
    last = segments[-1]
    if value is _MISSING:
        if isinstance(node, list):
            del node[int(last)]
        else:
            del node[last]
    elif isinstance(node, list):
        node[int(last)] = value
    else:
        node[last] = value


def _adapter(
    target: FakeTarget,
    *,
    authorize: Callable[[str], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
    consent: Any = None,
    audit: AuditLog | None = None,
    clock: Callable[[], int] | None = None,
    admission_gate: Callable[[ReloadRequestEnvelope], None] | None = None,
) -> ReloadOperationAdapter:
    return ReloadOperationAdapter(
        target,
        authorize=authorize,
        cancelled=cancelled,
        consent=consent,
        audit=audit,
        clock=clock,
        admission_gate=admission_gate,
    )


def _handle(
    adapter: ReloadOperationAdapter, request: Mapping[str, object]
) -> Any:
    return adapter.handle(reload_request_from_json(request))


# ----------------------------------------------------------------------
# Envelope and argument admission (closed shapes, digest binding)


def test_arguments_admit_exact_shape_and_default_allow() -> None:
    request = reload_request_from_json(_request(_canonical()))
    assert request.document_digest == document_digest(request.document)
    assert request.allow_provider_restart is False
    assert request.allow_view_rebuild is False
    assert request.timeout_ms == 60_000
    assert request.target == TARGET


def test_explicit_allow_flags_are_admitted_and_timeouts_clamped() -> None:
    request = reload_request_from_json(
        _request(
            _canonical(),
            allow={"providerRestart": True, "viewRebuild": False},
            extra={"timeoutMs": 1000},
        )
    )
    assert request.allow_provider_restart is True
    assert request.allow_view_rebuild is False
    # Clamped into the 5-300 s budget (ADR-0002 D11).
    assert request.timeout_ms == 5_000


@pytest.mark.parametrize(
    "mutate",
    [
        lambda request: request["arguments"].__setitem__("allow", {"bogus": True}),
        lambda request: request["arguments"].__setitem__(
            "allow", {"providerRestart": "yes"}
        ),
        lambda request: request["arguments"].__setitem__("extra", 1),
        lambda request: request["arguments"].pop("documentDigest"),
        lambda request: request["arguments"].__setitem__(
            "documentDigest", "sha256:nothex"
        ),
        lambda request: request["arguments"].__setitem__("document", [1, 2]),
    ],
)
def test_argument_admission_rejects_closed_vocabulary_violations(
    mutate: Callable[[dict[str, object]], None],
) -> None:
    request = _request(_canonical())
    mutate(request)  # type: ignore[index]
    with pytest.raises(ReloadOperationError):
        reload_request_from_json(request)


def test_digest_mismatch_is_rejected_before_any_target_activity() -> None:
    target = FakeTarget(_canonical())
    adapter = _adapter(target)
    with pytest.raises(ReloadOperationError, match="documentDigest"):
        _handle(
            adapter,
            _request(_canonical(), digest="sha256:" + "0" * 64),
        )
    assert target.running_document_calls == 0


def test_unsupported_envelope_version_is_rejected_atomically() -> None:
    with pytest.raises(ReloadOperationError, match="unsupported envelope"):
        reload_request_from_json(_request(_canonical(), envelope="avui.control/v2"))


def test_unknown_method_is_rejected_at_decode() -> None:
    with pytest.raises(ReloadOperationError, match="unknown control operation"):
        reload_request_from_json(_request(_canonical(), method="reload"))


def test_non_app_target_is_rejected() -> None:
    with pytest.raises(ReloadOperationError, match="does not admit target class"):
        reload_request_from_json(
            _request(_canonical(), target="avui://app/com.example.reload-demo/view/main")
        )


def test_unresolvable_target_is_rejected() -> None:
    with pytest.raises(ReloadOperationError, match="not a valid avui address"):
        reload_request_from_json(_request(_canonical(), target="not-an-address"))


def test_duplicate_keys_and_nonfinite_numbers_are_rejected() -> None:
    raw = '{"envelope": "avui.control/v1", "id": "op-1", "id": "op-2"}'
    with pytest.raises(ReloadOperationError, match="duplicate key"):
        decode_reload_request(raw)
    with pytest.raises(ReloadOperationError, match="non-finite"):
        decode_reload_request('{"value": NaN}')


def test_oversize_envelope_is_rejected_before_parsing() -> None:
    payload = _request(_canonical())
    serialized = repr(payload).encode()
    with pytest.raises(ReloadOperationError, match="exceeds ceiling"):
        decode_reload_request(serialized + b" " * 4096, max_bytes=4096)
    with pytest.raises(ReloadOperationError, match="exceeds ceiling"):
        decode_reload_request(
            b'{"envelope": "avui.control/v1", "pad": "' + b"x" * 8192 + b'"}',
            max_bytes=4096,
        )


# ----------------------------------------------------------------------
# Applied and rejected outcomes


def test_live_safe_delta_is_applied_and_matches_the_result_schema() -> None:
    candidate = _mutated(_canonical(), "settings.target_fps", 45)
    target = FakeTarget(_canonical())
    outcome = _handle(_adapter(target), _request(candidate))
    assert outcome.error is None
    result = outcome.result
    assert result is not None
    assert result["outcome"] == "applied"
    assert result["generation"] == 8
    assert result["rejected"] == []
    entries = result["applied"]
    assert any(
        entry["path"] == "settings.target_fps"
        and entry["classification"] == "live-safe"
        and entry["detail"] == "30 -> 45"
        for entry in entries
    )
    # The result is valid against the closed ConfigReloadResult shape.
    assert validate_reload_result(result) == dict(result)
    # The writer-serialized transaction actually ran and advanced.
    assert target.writer_events == ["enter", "apply", "advance", "exit"]
    assert target.document["settings"]["target_fps"] == 45


def test_restart_required_delta_is_a_completed_rejection() -> None:
    candidate = _mutated(_canonical(), "application.name", "Renamed App")
    target = FakeTarget(_canonical())
    outcome = _handle(_adapter(target), _request(candidate))
    assert outcome.error is None
    assert outcome.result is not None
    assert outcome.result["outcome"] == "rejected"
    assert outcome.result["generation"] == 7
    assert outcome.result["applied"] == []
    classifications = {
        entry["classification"] for entry in outcome.result["rejected"]
    }
    assert classifications == {"restart-required"}
    # Zero writer activity: a rejected plan is never submitted.
    assert target.writer_events == []
    assert target.document == _canonical()


def test_provider_restart_requires_admission_and_restarts_only_owner() -> None:
    candidate = _mutated(_canonical(), "providers.feed.argv", ["cat", "other.log"])
    target = FakeTarget(_canonical())
    denied = _handle(_adapter(target), _request(candidate))
    assert denied.result is not None
    assert denied.result["outcome"] == "rejected"
    assert target.writer_events == []

    admitted_target = FakeTarget(_canonical())
    admitted = _handle(
        _adapter(admitted_target),
        _request(candidate, allow={"providerRestart": True}),
    )
    assert admitted.result is not None
    assert admitted.result["outcome"] == "applied"
    assert admitted_target.restarts == ["feed"]
    assert admitted_target.writer_events == [
        "enter",
        "apply",
        "restart:feed",
        "advance",
        "exit",
    ]


def test_view_rebuild_requires_admission_and_rebuilds_only_that_view() -> None:
    candidate = _mutated(
        _canonical(),
        "views.extra",
        {"children": [{"type": "label", "id": "extra-note", "text": "Extra"}]},
    )
    target = FakeTarget(_canonical())
    denied = _handle(_adapter(target), _request(candidate))
    assert denied.result is not None
    assert denied.result["outcome"] == "rejected"

    admitted_target = FakeTarget(_canonical())
    admitted = _handle(
        _adapter(admitted_target),
        _request(candidate, allow={"viewRebuild": True}),
    )
    assert admitted.result is not None
    assert admitted.result["outcome"] == "applied"
    assert admitted_target.rebuilds == ["extra"]
    assert "restart:" not in ",".join(admitted_target.writer_events)


# ----------------------------------------------------------------------
# Authority, consent, queue admission, timeout, cancellation


def test_dispatch_denial_never_reaches_evaluation() -> None:
    candidate = _mutated(_canonical(), "settings.target_fps", 45)
    target = FakeTarget(_canonical())
    audit = AuditLog(timestamp_factory=lambda: "2026-09-05T00:00:00Z")

    def deny(target_address: str) -> None:
        raise ReloadDeniedError(
            "no config.reload grant",
            code="capability.denied",
        )

    outcome = _handle(
        _adapter(target, authorize=deny, audit=audit), _request(candidate)
    )
    assert outcome.error is not None
    assert outcome.error.code == "capability.denied"
    assert outcome.error.category == "capability"
    assert target.writer_events == []
    assert target.document == _canonical()
    records = audit.records
    assert [record.event for record in records] == [
        "capability.check",
        "operation.result",
    ]
    assert records[0].capability_check is not None
    assert records[0].capability_check.grant == RELOAD_GRANT
    assert records[0].capability_check.result == "denied"
    assert records[0].trace_id == "tr-1"


def test_final_action_point_revocation_aborts_before_mutation() -> None:
    candidate = _mutated(_canonical(), "settings.target_fps", 45)
    target = FakeTarget(_canonical())
    calls = {"count": 0}

    def authorize(target_address: str) -> None:
        calls["count"] += 1
        if calls["count"] >= 2:
            raise ReloadDeniedError(
                "revoked before application",
                code="capability.denied",
            )

    outcome = _handle(
        _adapter(target, authorize=authorize), _request(candidate)
    )
    assert outcome.error is not None
    assert outcome.error.code == "capability.denied"
    # The engine rechecked on the writer; no application happened.
    assert "apply" not in target.writer_events
    assert target.generation == 7
    assert target.document["settings"]["target_fps"] == 30


def test_cooperative_cancellation_leaves_zero_mutation() -> None:
    candidate = _mutated(_canonical(), "settings.target_fps", 45)
    target = FakeTarget(_canonical())
    outcome = _handle(
        _adapter(target, cancelled=lambda: True), _request(candidate)
    )
    assert outcome.error is not None
    assert outcome.error.code == "operation.cancelled"
    assert target.writer_events == []
    assert target.generation == 7


def test_timeout_after_admission_reports_operation_timeout() -> None:
    candidate = _mutated(_canonical(), "settings.target_fps", 45)
    target = FakeTarget(_canonical())
    ticks = {"count": 0}

    def clock() -> int:
        ticks["count"] += 1
        return 0 if ticks["count"] == 1 else 10**9

    outcome = _handle(_adapter(target, clock=clock), _request(candidate))
    assert outcome.error is not None
    assert outcome.error.code == "operation.timeout"
    assert outcome.error.retryable is True
    assert target.writer_events == []
    assert target.document == _canonical()


def test_duplicate_active_trace_is_refused() -> None:
    import threading

    candidate = _mutated(_canonical(), "settings.target_fps", 45)
    started = threading.Event()
    release = threading.Event()

    class BlockingWriterTarget(FakeTarget):
        def run_on_writer(self, operation: Callable[[], Any]) -> Any:
            started.set()
            release.wait(timeout=10)
            return super().run_on_writer(operation)

    adapter = _adapter(BlockingWriterTarget(_canonical()))
    worker_result: list[Any] = []

    def worker() -> None:
        worker_result.append(_handle(adapter, _request(candidate)))

    thread = threading.Thread(target=worker, name="reload-holder")
    thread.start()
    assert started.wait(timeout=10)
    try:
        second = _handle(adapter, _request(candidate))
        assert second.error is not None
        assert second.error.code == "validation.failed"
        assert "already active" in second.error.message
    finally:
        release.set()
        thread.join(timeout=10)
    assert len(worker_result) == 1
    assert worker_result[0].error is None


def test_admission_gate_refusal_is_reported_without_mutation() -> None:
    candidate = _mutated(_canonical(), "settings.target_fps", 45)
    target = FakeTarget(_canonical())

    def refuse(request: ReloadRequestEnvelope) -> None:
        raise RuntimeError("queue full")

    outcome = _handle(_adapter(target, admission_gate=refuse), _request(candidate))
    assert outcome.error is not None
    assert outcome.error.code == "validation.failed"
    assert "admitted" in outcome.error.message
    assert target.writer_events == []


def test_saturated_admission_queue_reports_operation_timeout() -> None:
    target = FakeTarget(_canonical())
    adapter = ReloadOperationAdapter(target, max_active_traces=0)
    outcome = _handle(adapter, _request(_canonical()))
    assert outcome.error is not None
    assert outcome.error.code == "operation.timeout"
    assert outcome.error.message == "the reload admission queue is saturated"


# ----------------------------------------------------------------------
# Server-authoritative revalidation (ADR-0002 D3)


def test_invalid_document_fails_instance_validation_with_zero_mutation() -> None:
    candidate = _mutated(
        _canonical(), "views.main.children.0.type", "unregistered-widget"
    )
    target = FakeTarget(_canonical())
    outcome = _handle(_adapter(target), _request(candidate))
    assert outcome.error is not None
    assert outcome.error.code == "validation.failed"
    assert outcome.error.category == "config"
    assert target.writer_events == []
    assert target.generation == 7
    assert target.document == _canonical()


def test_malformed_section_fails_the_instance_pipeline() -> None:
    candidate = _mutated(_canonical(), "settings.target_fps", "not-a-number")
    target = FakeTarget(_canonical())
    outcome = _handle(_adapter(target), _request(candidate))
    assert outcome.error is not None
    assert outcome.error.code == "validation.failed"


# ----------------------------------------------------------------------
# Consent routing (S3, external sessions)


class RecordingConsent:
    def __init__(self, refusal: Exception | None = None) -> None:
        self.summaries: list[Mapping[str, object]] = []
        self.refusal = refusal

    def consent(self, summary: Mapping[str, object]) -> None:
        self.summaries.append(summary)
        if self.refusal is not None:
            raise self.refusal


def test_external_session_requires_consent_with_redacted_summary() -> None:
    candidate = _mutated(_canonical(), "settings.target_fps", 45)
    target = FakeTarget(_canonical())
    consent = RecordingConsent(ConsentRequiredError("consent required"))
    outcome = _handle(
        _adapter(target, consent=consent),
        _request(candidate, extra={"sessionId": "sess-1"}),
    )
    assert outcome.error is not None
    assert outcome.error.code == "consent.required"
    assert target.writer_events == []
    summary = consent.summaries[0]
    assert summary["changedPathCount"] == 1
    assert summary["changedPaths"] == ["settings.target_fps"]
    assert summary["classificationCounts"] == {"live-safe": 1}
    # The redacted summary never carries values, only paths and classes.
    assert "30" not in str(summary) and "45" not in str(summary)


def test_consent_denied_refuses_without_mutation() -> None:
    candidate = _mutated(_canonical(), "settings.target_fps", 45)
    target = FakeTarget(_canonical())
    consent = RecordingConsent(ConsentDeniedError("consent denied"))
    outcome = _handle(
        _adapter(target, consent=consent),
        _request(candidate, extra={"sessionId": "sess-1"}),
    )
    assert outcome.error is not None
    assert outcome.error.code == "consent.denied"
    assert target.writer_events == []


def test_consent_granted_proceeds_to_apply() -> None:
    candidate = _mutated(_canonical(), "settings.target_fps", 45)
    target = FakeTarget(_canonical())
    consent = RecordingConsent()
    outcome = _handle(
        _adapter(target, consent=consent),
        _request(candidate, extra={"sessionId": "sess-1"}),
    )
    assert outcome.error is None
    assert outcome.result is not None
    assert outcome.result["outcome"] == "applied"


def test_internal_session_skips_consent_routing() -> None:
    candidate = _mutated(_canonical(), "settings.target_fps", 45)
    target = FakeTarget(_canonical())
    consent = RecordingConsent()
    outcome = _handle(
        _adapter(target, consent=consent),
        _request(candidate, extra={"sessionId": "internal"}),
    )
    assert outcome.error is None
    assert consent.summaries == []


def test_consent_summary_contains_only_paths_and_classifications() -> None:
    candidate = _mutated(_canonical(), "providers.feed.argv", ["cat", "other.log"])
    plan = _evaluate_plan(candidate)
    summary = consent_summary(plan)
    assert summary["classificationCounts"] == {"provider-restart": 1}
    # Leaf-granular diffing addresses list elements positionally.
    assert summary["changedPaths"] == ["providers.feed.argv.1"]
    assert "detail" not in str(summary)


def _evaluate_plan(candidate: dict[str, Any]) -> Any:
    from avui.config.reload import evaluate_reload_plan
    from avui.control.reload_operation import reload_candidate_from_document

    request_target = FakeTarget(_canonical())
    prepared = reload_candidate_from_document(candidate)
    return evaluate_reload_plan(
        prepared,
        request_target,
        allow_provider_restart=True,
    )


# ----------------------------------------------------------------------
# Transaction failure and structured records


def test_mid_commit_failure_rolls_back_and_reports_stable_code() -> None:
    candidate = _mutated(_canonical(), "settings.target_fps", 45)
    target = FakeTarget(_canonical(), apply_error=RuntimeError("disk gone"))
    outcome = _handle(_adapter(target), _request(candidate))
    assert outcome.error is not None
    assert outcome.error.code == "config.reload.failed"
    assert outcome.error.category == "config"
    assert outcome.error.retryable is True
    context = outcome.error.context or {}
    assert context["rolled_back"] is True
    assert context["first_failing_path"] == "settings.target_fps"
    assert target.generation == 7
    assert "restore" in target.writer_events


def test_process_fatal_conditions_are_never_contained() -> None:
    candidate = _mutated(_canonical(), "settings.target_fps", 45)
    target = FakeTarget(_canonical(), apply_error=KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        _handle(_adapter(target), _request(candidate))


def test_engine_records_are_stable_avui_errors() -> None:
    error = ReloadValidationError(
        "candidate failed", code="config.reload.validation_failed"
    )
    assert isinstance(error, AvuiError)
    record = error.to_record()
    assert record["code"] == "config.reload.validation_failed"


# ----------------------------------------------------------------------
# Audit correlation


def test_audit_records_carry_trace_id_and_digest_without_payload() -> None:
    candidate = _mutated(_canonical(), "settings.target_fps", 45)
    target = FakeTarget(_canonical())
    audit = AuditLog(timestamp_factory=lambda: "2026-09-05T00:00:00Z")
    outcome = _handle(
        _adapter(target, audit=audit),
        _request(candidate),
    )
    assert outcome.error is None
    records = audit.records
    # The dispatch-time authority check always runs and is audited
    # (ADR-0002 D7): with no host authority hook wired, the internal
    # same-user consumer posture (D6.4) grants at dispatch.
    events = [record.event for record in records]
    assert events == ["capability.check", "operation.result"]
    granted = records[0]
    assert granted.capability_check is not None
    assert granted.capability_check.grant == RELOAD_GRANT
    assert granted.capability_check.result == "granted"
    record = records[1]
    assert record.trace_id == "tr-1"
    assert record.operation == "config.reload"
    assert record.session_id == "internal"
    assert record.to_json()["payloadDigest"].startswith("sha256:")


def test_audit_with_wired_authority_records_capability_and_result() -> None:
    candidate = _mutated(_canonical(), "settings.target_fps", 45)
    target = FakeTarget(_canonical())
    audit = AuditLog(timestamp_factory=lambda: "2026-09-05T00:00:00Z")
    outcome = _handle(
        _adapter(target, audit=audit, authorize=lambda _target: None),
        _request(candidate),
    )
    assert outcome.error is None
    granted, terminal = audit.records
    assert granted.event == "capability.check"
    assert granted.capability_check is not None
    assert granted.capability_check.grant == RELOAD_GRANT
    assert granted.capability_check.result == "granted"
    # Retention keeps only the payload digest; the document (and even
    # its digest echo) is never retained (redaction before retention).
    rendered = json.dumps(granted.to_json())
    assert "payloadDigest" in rendered and granted.payload_digest.startswith("sha256:")
    assert "document" not in rendered
    assert terminal.event == "operation.result"
    assert terminal.to_json()["payloadDigest"].startswith("sha256:")


# ----------------------------------------------------------------------
# Result validation and capability advertisement


@pytest.mark.parametrize(
    "shape",
    [
        {},
    ],
)
def test_validate_reload_result_rejects_malformed_shapes(
    shape: dict[str, object],
) -> None:
    with pytest.raises(ReloadOperationError):
        validate_reload_result(shape)


def test_validate_reload_result_accepts_and_rejects_exact_shapes() -> None:
    good = {        "generation": 8,
        "outcome": "applied",
        "applied": [
            {
                "path": "settings.target_fps",
                "action": "updated",
                "classification": "live-safe",
                "detail": "30 -> 45",
            }
        ],
        "rejected": [],
        "diagnostics": [],
    }
    assert validate_reload_result(good) == good
    bad_shapes = [
        {},
        {**good, "extra": 1},
        {**good, "generation": -1},
        {**good, "outcome": "maybe"},
        {**good, "rejected": [good["applied"][0]]},
        {**good, "applied": [{"path": "", "action": "updated", "classification": "live-safe"}]},
        {**good, "applied": [{"path": "a", "action": "updated", "classification": "bogus"}]},
        {
            **good,
            "applied": [
                {
                    "path": "a",
                    "action": "updated",
                    "classification": "live-safe",
                    "detail": "line\nbreak",
                }
            ],
        },
    ]
    for shape in bad_shapes:
        with pytest.raises(ReloadOperationError):
            validate_reload_result(shape)


def test_rejected_result_must_not_list_applied_changes() -> None:
    shape = {
        "generation": 8,
        "outcome": "rejected",
        "applied": [
            {"path": "settings.target_fps", "action": "updated",
             "classification": "live-safe"}
        ],
        "rejected": [],
        "diagnostics": [],
    }
    with pytest.raises(ReloadOperationError, match="rejected result"):
        validate_reload_result(shape)


def test_capability_is_advertised_only_when_usable() -> None:
    assert advertise_reload_operation(target_wired=False) is None
    advertisement = advertise_reload_operation(target_wired=True)
    assert advertisement is not None
    assert advertisement["method"] == "config.reload"
    assert advertisement["grant"] == "config.reload"
    assert advertisement["sideEffect"] == "S3"
    assert advertisement["idempotent"] is False
    assert advertisement["timeout"] == {
        "defaultMs": 60_000,
        "minMs": 5_000,
        "maxMs": 300_000,
    }
    assert set(advertisement["allow"]) == {"providerRestart", "viewRebuild"}


def test_decode_reload_request_round_trips_the_wire_payload() -> None:
    candidate = _mutated(_canonical(), "settings.target_fps", 45)
    payload = json.dumps(
        _request(candidate, extra={"timeoutMs": 120000}),
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    request = decode_reload_request(payload)
    assert request.id == "op-1"
    assert request.trace_id == "tr-1"
    assert request.timeout_ms == 120_000
    assert request.document == candidate
