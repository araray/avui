"""Focused tests for the audit producers, sink seam, and telemetry
projection (AVUI-OBS-003/017/018/020)."""

from __future__ import annotations

import dataclasses
import json

import pytest

from avui.control.audit import AuditLog, AuditRecord
from avui.observability import MetricRegistry, TagTelemetryEngine
from avui.observability.audit_producers import (
    AuditProducerError,
    LocalAuditProducers,
    MAX_DIAGNOSTICS,
)
from avui.observability.export_seam import attach_audit_sink, register_audit_sink
from avui.observability.telemetry_projection import (
    overlay_projection,
    projection_summary,
    query_projection,
)
from avui.runtime.clock import VirtualClock
from avui.tags import Provenance, Tag, TagAssignment, TagIndex
from avui.plugins import (
    ApiStability,
    EntryOrigin,
    EntryStatus,
    FactoryStatus,
    PluginStatus,
    RegistryEntry,
    TrustIsolation,
    UnifiedPluginRegistry,
)

TRACE = "trace-0001"


def _log(**kwargs: object) -> AuditLog:
    return AuditLog(**kwargs)  # type: ignore[arg-type]


def _registry() -> UnifiedPluginRegistry:
    return UnifiedPluginRegistry()


def test_local_command_invocation_producer_emits_correlated_record() -> None:
    log = _log()
    producers = LocalAuditProducers(log)
    record = producers.command_invoked(
        TRACE,
        command="app.quit",
        target="avui://app/notes/command/app.quit",
        arguments={"save": True},
    )
    assert record is not None
    assert record.trace_id == TRACE
    assert record.event == "operation.invoke"
    assert record.operation == "command.invoke"
    assert record.session_id == "internal"
    assert record.adapter == "host"
    assert record.status == "ok"
    assert log.records == (record,)
    assert producers.counters.emitted == 1
    assert producers.counters.contained == 0


# Covers AVUI-SER-018: exports produce their operator audit
# records (data.export/model.export) with mandatory trace IDs.
def test_process_execution_file_write_reload_export_producers() -> None:
    log = _log()
    producers = LocalAuditProducers(log)
    assert producers.process_executed(TRACE, command_name="rg", exit_code=0)
    assert producers.file_written(
        TRACE, path="/tmp/avui-state.json", byte_count=128
    )
    assert producers.config_reload(TRACE, status="applied")
    assert producers.export_performed(TRACE, export_format="csv", byte_count=64)
    events = [(record.event, record.operation) for record in log.records]
    assert events == [
        ("operation.invoke", "process.execute"),
        ("operation.invoke", "framework.file-write"),
        ("config.reload", "config.reload"),
        ("data.export", "model.export"),
    ]
    for record in log.records:
        assert record.trace_id == TRACE  # mandatory trace IDs


def test_plugin_lifecycle_and_override_producers() -> None:
    log = _log()
    producers = LocalAuditProducers(log)
    assert producers.plugin_status_changed(
        TRACE, plugin="dev-tool:alpha", action="quarantine", reason="hostile"
    )
    # The unified registry's override audit intents (P2) are forwarded into
    # the audit producers through the registry's own audit sink.
    registry = UnifiedPluginRegistry(
        audit_sink=lambda record: producers.plugin_override(TRACE, record)
    )
    entry = RegistryEntry(
        kind="dev-tools",
        name="dev-tool:beta",
        version="1.0.0",
        framework=">=0.0.0",
        capabilities=(),
        origin=EntryOrigin(package="avui-core", publisher="p", path="/x"),
        config_schema="avui:empty",
        factory_status=FactoryStatus.INERT,
        api_stability=ApiStability.STABLE,
        trust_isolation=TrustIsolation.IN_PROCESS_TRUSTED,
        priority=0,
        summary="beta",
        status=EntryStatus.ACTIVE,
        factory=None,
    )
    registry.register(entry)
    replacement = RegistryEntry(
        kind="dev-tools",
        name="dev-tool:beta",
        version="2.0.0",
        framework=">=0.0.0",
        capabilities=(),
        origin=EntryOrigin(package="avui-core", publisher="p", path="/y"),
        config_schema="avui:empty",
        factory_status=FactoryStatus.INERT,
        api_stability=ApiStability.STABLE,
        trust_isolation=TrustIsolation.IN_PROCESS_TRUSTED,
        priority=0,
        summary="beta v2",
        status=EntryStatus.ACTIVE,
        factory=None,
    )
    registry.register(dataclasses.replace(replacement, override_acknowledged=True))
    by_operation = {record.operation for record in log.records}
    assert by_operation == {"plugin.quarantine", "registry.override"}
    override_record = next(
        record
        for record in log.records
        if record.operation == "registry.override"
    )
    payload = override_record.to_json()
    # The redacted payload of the audit intent is not retained; the digest
    # commits to it. Verify the record shape here.
    assert override_record.event == "operation.invoke"
    assert payload["sessionId"] == "internal"


def test_secret_corpus_is_redacted_before_write_with_payload_digest() -> None:
    log = _log()
    producers = LocalAuditProducers(log)
    secret = "sk-live-9f8e7d6c5b4a"
    record = producers.command_invoked(
        TRACE,
        command="app.run",
        arguments={"token": secret, "path": "/state/state.json"},
    )
    assert record is not None
    rendered = json.dumps(record.to_json())
    assert secret not in rendered  # redaction ran before retention
    assert record.redaction_fields  # applied is true exactly when fields exist
    assert record.to_json()["redaction"]["applied"] is True
    # The digest commits to the pre-redaction payload.
    import hashlib

    pre_redaction = json.dumps(
        {
            "command": "app.run",
            "arguments": {"token": secret, "path": "/state/state.json"},
        },
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    assert record.payload_digest == "sha256:" + hashlib.sha256(
        pre_redaction
    ).hexdigest()


def test_sink_failure_is_contained_and_actions_continue() -> None:
    failures: list[object] = []

    def broken_sink(records: tuple[AuditRecord, ...]) -> None:
        failures.append(records)
        raise RuntimeError("sink exploded")

    log = _log(record_sink=broken_sink)
    producers = LocalAuditProducers(log)
    record = producers.command_invoked(TRACE, command="app.quit")
    assert record is None  # the emission failed and was contained
    assert len(failures) == 1
    assert producers.counters.contained == 1
    assert producers.diagnostics[0].code == "observability.audit_write_contained"
    # The application action is not omitted: later emissions still run.
    assert producers.process_executed(TRACE, command_name="ls") is None
    assert producers.counters.emitted == 0
    assert producers.counters.contained == 2


def test_fail_closed_policy_refuses_on_audit_failure() -> None:
    log = _log()
    log.close()
    producers = LocalAuditProducers(log, fail_closed=True)
    with pytest.raises(Exception):
        producers.command_invoked(TRACE, command="app.quit")
    assert producers.counters.contained == 1

    containing = LocalAuditProducers(log)
    assert containing.command_invoked(TRACE, command="app.quit") is None
    assert containing.counters.contained == 1


def test_diagnostics_retention_is_bounded_with_visible_drops() -> None:
    log = _log()
    log.close()
    producers = LocalAuditProducers(log)
    for index in range(MAX_DIAGNOSTICS + 10):
        producers.command_invoked(TRACE, command="app.quit")
    counters = producers.counters
    assert counters.contained == MAX_DIAGNOSTICS + 10
    assert len(producers.diagnostics) == MAX_DIAGNOSTICS
    assert counters.diagnostics_dropped == 10


def test_missing_trace_id_is_a_structured_error() -> None:
    producers = LocalAuditProducers(_log())
    with pytest.raises(AuditProducerError) as excinfo:
        producers.command_invoked("", command="x")
    assert excinfo.value.code == "observability.audit_trace_required"
    with pytest.raises(AuditProducerError):
        producers.plugin_status_changed(TRACE, plugin="p", action="detonate")


def test_sink_seam_registers_through_the_unified_registry() -> None:
    registry = _registry()
    received: list[tuple[AuditRecord, ...]] = []

    def factory() -> object:
        def sink(records: tuple[AuditRecord, ...]) -> None:
            received.append(records)

        return sink

    register_audit_sink(
        registry,
        name="serializer:com.acme.audit-jsonl",
        factory=factory,
        origin_package="com.acme",
        origin_path="/plugins/acme",
        version="1.2.0",
    )
    sink = attach_audit_sink(registry, "serializer:com.acme.audit-jsonl")
    log = _log(record_sink=sink)
    producers = LocalAuditProducers(log)
    record = producers.command_invoked(TRACE, command="app.quit")
    assert record is not None
    assert received and received[0][0] is record


def test_sink_seam_refuses_wrong_kind_disabled_and_quarantined() -> None:
    registry = _registry()

    def factory() -> object:
        return lambda records: None

    def _entry(kind: str, name: str) -> RegistryEntry:
        return RegistryEntry(
            kind=kind,
            name=name,
            version="1.0.0",
            framework=">=0.0.0",
            capabilities=(),
            origin=EntryOrigin(package="avui-core", publisher="p", path="/x"),
            config_schema="avui:empty",
            factory_status=FactoryStatus.IN_PROCESS,
            api_stability=ApiStability.STABLE,
            trust_isolation=TrustIsolation.IN_PROCESS_TRUSTED,
            priority=0,
            summary="entry",
            status=EntryStatus.ACTIVE,
            factory=factory,
        )

    registry.register(_entry("dev-tools", "dev-tool:not-a-sink"))
    with pytest.raises(Exception):
        attach_audit_sink(registry, "dev-tool:not-a-sink")

    registry.register(_entry("serializers", "serializer:com.acme.off"))
    registry.set_status("serializer:com.acme.off", PluginStatus.DISABLED)
    with pytest.raises(Exception):
        attach_audit_sink(registry, "serializer:com.acme.off")
    registry.set_status("serializer:com.acme.off", PluginStatus.QUARANTINED)
    with pytest.raises(Exception):
        attach_audit_sink(registry, "serializer:com.acme.off")
    with pytest.raises(Exception):
        attach_audit_sink(registry, "serializer:never-registered")


class MockNode:
    """A minimal TaggableNode realization for headless telemetry tests."""

    def __init__(self, identifier: str, tags: list[str], type_name: str) -> None:
        self._identifier = identifier
        self._type_name = type_name
        self._tags = [
            TagAssignment(Tag.parse(tag), Provenance.CODE) for tag in tags
        ]

    @property
    def identifier(self) -> str:
        return self._identifier

    @property
    def type_name(self) -> str:
        return self._type_name

    @property
    def tag_assignments(self) -> list[TagAssignment]:
        return list(self._tags)

    def pseudo_state(self, name: str) -> bool:
        return False

    @property
    def parent(self) -> MockNode | None:
        return None

    @property
    def children(self) -> tuple[MockNode, ...]:
        return ()


def make_engine() -> tuple[TagTelemetryEngine, MetricRegistry, dict[str, MockNode], TagIndex]:
    index = TagIndex()
    index.types.register_type("Panel")
    nodes = {
        "hot": MockNode("hot", ["prod"], "Panel"),
        "cold": MockNode("cold", ["dev"], "Panel"),
    }
    for node in nodes.values():
        index.notify_mounted(node)
    registry = MetricRegistry(VirtualClock())
    engine = TagTelemetryEngine(index, registry)
    return engine, registry, nodes, index


def test_tag_telemetry_query_projection_aggregates_series() -> None:
    engine, _registry, nodes, _index = make_engine()
    hot = nodes["hot"]
    cold = nodes["cold"]
    engine.activate("q1", "prod")
    for _ in range(3):
        engine.emit_invalidation(hot)
        engine.emit_event(hot, 2)
    engine.emit_invalidation(cold)  # does not match @prod

    snapshot = engine.snapshot()
    projection = query_projection(snapshot)
    assert projection["schema"] == "avui.telemetry-projection/v1"
    assert projection["truncated"] == 0
    entry = projection["queries"]["q1"]
    assert entry["text"] == "prod"
    assert entry["metrics"]["avui.telemetry.invalidations"] == 3
    assert entry["metrics"]["avui.telemetry.events"] == 6

    engine.close()



def test_overlay_projection_is_bounded_and_deterministic() -> None:
    engine, _registry, nodes, _index = make_engine()
    node = nodes["hot"]
    engine.activate("q1", "prod")
    engine.emit_frame_paint_ms(12, node)
    engine.emit_invalidation(node)

    labels = overlay_projection(engine.snapshot())
    assert labels == [
        "q1 avui.telemetry.frame_paint_ms=12",
        "q1 avui.telemetry.invalidations=1",
    ]
    assert labels == overlay_projection(engine.snapshot())  # deterministic
    assert all(len(label) <= 96 for label in labels)

    summary = projection_summary(engine.snapshot())
    assert summary["active_queries"] == 1
    assert summary["overlay_labels"] == labels
    assert summary["query_errors"] == 0
    engine.close()


def test_projection_rejects_invalid_documents() -> None:
    from avui.observability.telemetry_projection import (
        TelemetryProjectionError,
    )

    with pytest.raises(TelemetryProjectionError):
        query_projection({})
    with pytest.raises(TelemetryProjectionError):
        query_projection({"activeQueries": []})


def test_correlation_fixture_traces_input_to_audit() -> None:
    """One trace ID threads input → control request → command → provider →
    frame → audit (AVUI-OBS-003)."""

    from avui.runtime.clock import VirtualClock
    from avui.observability.session import (
        ObservabilityConfig,
        ObservabilitySession,
    )
    from avui.observability.traces import TraceStage

    clock = VirtualClock()
    session = ObservabilitySession(ObservabilityConfig(), clock=clock)
    context = session.begin_trace("corr-1")
    context = session.trace_stage(context, TraceStage.RAW_INPUT)
    context = session.trace_stage(context, TraceStage.NORMALIZED_EVENT)
    context = session.trace_stage(context, TraceStage.TARGET_PATH)
    context = session.trace_stage(context, TraceStage.COMMAND)
    context = session.trace_stage(context, TraceStage.STATE_CHANGE)
    context = session.trace_stage(context, TraceStage.INVALIDATION)
    context = session.trace_stage(context, TraceStage.LAYOUT)
    context = session.trace_stage(context, TraceStage.PAINT)
    session.trace_stage(context, TraceStage.BACKEND_COMMIT)
    session.end_trace(context)

    log = _log()
    producers = LocalAuditProducers(log)
    producers.command_invoked("corr-1", command="app.refresh")
    producers.process_executed("corr-1", command_name="uptime")

    trace = session.trace_snapshot()
    stages = [
        record.get("stage")
        for record in trace.get("entries", [])
        if record.get("traceId") == "corr-1"
    ]
    assert stages == [
        "raw_input",
        "normalized_event",
        "target_path",
        "command",
        "state_change",
        "invalidation",
        "layout",
        "paint",
        "backend_commit",
    ]
    assert [record.trace_id for record in log.records] == ["corr-1", "corr-1"]
    session.close()
