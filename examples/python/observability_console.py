"""AVUI observability console — telemetry, inspector, doctor, audit export.

The capabilities this tour exercises are the operator-facing half of the
observability stack:

- **tag telemetry** — one engine attributes frame/invalidation/event
  series to live tag queries (``prod``, ``agent:planner``);
- **the overlay projection** — the same bounded labels the dev-inspector
  tags view renders in its telemetry lane;
- **doctor's telemetry summary** — the check an embedding host gets by
  passing the engine's snapshot to ``build_doctor_report``;
- **the shipped JSONL audit exporter** — a real ``AuditLog`` piped
  through the unified-registry seam (``serializer:avui.export.audit-jsonl``)
  into a canonical, byte-stable JSON Lines file.

Run it:

    PYTHONPATH=python python examples/python/observability_console.py
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from avui.control.audit import (
    AuditClientIdentity,
    AuditEntry,
    AuditLog,
)
from avui.control.inspector import DevInspectorModel
from avui.doctor import build_doctor_report
from avui.observability import MetricRegistry
from avui.observability.export_seam import attach_audit_sink
from avui.observability.exporters import (
    JSONL_EXPORTER_NAME,
    make_jsonl_audit_sink,
    register_builtin_exporters,
)
from avui.observability.telemetry import TagTelemetryEngine
from avui.observability.telemetry_projection import projection_summary
from avui.runtime import Application, VirtualClock
from avui.tags import Provenance, Tag, TagAssignment, TagIndex, TaggableNode
from avui.widget import WidgetTree, WidgetTreeConfig

IDENTITY = AuditClientIdentity(
    name="observability-console",
    version="1.0.0",
    transport="local",
    origin="example",
)


class Panel(TaggableNode):
    """A minimal tagged node standing in for a live widget."""

    def __init__(self, identifier: str, tags: list[str]) -> None:
        self._identifier = identifier
        self._assignments = [
            TagAssignment(Tag.parse(tag), Provenance.CODE) for tag in tags
        ]

    @property
    def identifier(self) -> str:
        return self._identifier

    @property
    def type_name(self) -> str:
        return "Panel"

    @property
    def tag_assignments(self) -> list[TagAssignment]:
        return list(self._assignments)

    def pseudo_state(self, name: str) -> bool:
        return False

    @property
    def parent(self) -> TaggableNode | None:
        return None

    @property
    def children(self) -> tuple[TaggableNode, ...]:
        return ()


def line(label: str, value: object) -> None:
    print(f"  {label:<34} {value}")


def section(title: str) -> None:
    print(f"\n{title}\n{'-' * len(title)}")


def main() -> None:
    clock = VirtualClock()
    application = Application("observability-console", clock)

    # --- tag telemetry: attribution by live query --------------------------
    section("1 · Tag telemetry — series attributed to live queries")
    index = TagIndex()
    index.types.register_type("Panel")
    registry = MetricRegistry(clock)
    engine = TagTelemetryEngine(index, registry)

    hot = Panel("status-panel", ["prod", "agent:planner"])
    cold = Panel("debug-panel", ["dev"])
    for panel in (hot, cold):
        index.notify_mounted(panel)

    assert engine.activate("prod-q", "prod")
    assert engine.activate("planner-q", "agent:planner")
    engine.emit_frame_paint_ms(12, hot)
    engine.emit_invalidation(hot)
    engine.emit_event(hot, 2)
    engine.emit_frame_paint_ms(30, cold)  # not matched by either query

    snapshot = engine.snapshot()
    summary = projection_summary(snapshot)
    line("active queries", summary["active_queries"])
    for label in summary["overlay_labels"]:
        print(f"    overlay label → {label}")
    line("labels omitted", summary["overlay_labels_omitted"])
    line("query errors", summary["query_errors"])

    # --- the inspector's telemetry lane -------------------------------------
    section("2 · The same projection, as the inspector renders it")
    tree = WidgetTree(
        WidgetTreeConfig(application.queue, tag_index=index)
    )
    model = DevInspectorModel(
        application, tree, tags=index, telemetry=engine
    )
    views = model.node_views("status-panel")
    line("inspector snapshot schema", views.schema)
    line("telemetry labels on the snapshot", len(views.telemetry_labels))
    line("omission counter", views.telemetry_labels_omitted)

    # --- doctor's telemetry check -------------------------------------------
    section("3 · doctor — the embedded host's telemetry summary")
    report = build_doctor_report(telemetry=snapshot)
    check = next(c for c in report["checks"] if c["id"] == "telemetry")
    line("status", check["status"])
    line("summary", check["summary"])
    line("active queries", check["details"]["active_queries"])
    line("query errors", check["details"]["query_errors"])

    # --- the shipped JSONL audit exporter ------------------------------------
    section("4 · Shipped exporter — audit log → canonical JSONL")
    with tempfile.TemporaryDirectory() as scratch:
        destination = Path(scratch) / "trail.jsonl"
        sink = make_jsonl_audit_sink(destination)
        log = AuditLog(record_sink=sink)
        for number in (1, 2):
            log.append(
                AuditEntry(
                    session_id="internal",
                    adapter="host",
                    client_identity=IDENTITY,
                    trace_id=f"trace-{number}",
                    event="operation.invoke",
                    operation="model.export",
                    status="succeeded",
                )
            )
        print("  exported artifact:")
        for row in destination.read_text(encoding="utf-8").splitlines():
            document = json.loads(row)
            print(
                f"    {document['sequence']:>2}  {document['event']:<18}"
                f"  {document['operation']}  trace={document['traceId']}"
            )
        line("record schema", "avui.audit/v1 (byte-stable, LF-locked)")

        # --- the registry seam ------------------------------------------------
        section("5 · The only extension path — the unified registry seam")
        from avui.plugins import UnifiedPluginRegistry

        registries = UnifiedPluginRegistry()
        register_builtin_exporters(
            registries, jsonl_destination=Path(scratch) / "second.jsonl"
        )
        entry = registries.view("serializers").get(JSONL_EXPORTER_NAME)
        line("registered name", JSONL_EXPORTER_NAME)
        line("origin", entry.origin.package if entry else "?")
        resolved = attach_audit_sink(registries, JSONL_EXPORTER_NAME)
        line("attach through the seam", callable(resolved))

    engine.close()
    print("\nAll five surfaces read the same telemetry/audit truth.\n")


if __name__ == "__main__":
    main()
