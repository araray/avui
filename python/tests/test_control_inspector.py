"""Focused tests for the dev-inspector projections, widget, and envelope reads.

Covers AVUI-OBS-011 (nine synchronized views), AVUI-OBS-012 (tag-query
filtering and cell hit-test selection), AVUI-OBS-013 (style/layout
why-explanations), AVUI-OBS-014 + AVUI-CTL-011 (every read through the
ordinary control envelope, no privileged bypass), AVUI-CTL-024 (session
oversight with pause/resume/quarantine through ``lifecycle.control``), and
the bounded-everything invariants (flood with visible eviction).
"""

from __future__ import annotations

from collections.abc import Generator

import pytest

from avui.backend import (
    CapabilityProfile,
    ColorCapabilities,
    ColorLevel,
    UnicodeCapabilities,
)
from avui.commands import CommandRegistry
from avui.control import (
    ApprovalOrigin,
    ApprovalOriginKind,
    ApprovalRegistry,
    ApprovalRequest,
    ApprovalRisk,
    AuditLog,
    CapabilityGrant,
    ClientIdentity,
    ControlDispatcher,
    ControlEnvelope,
    ControlErrorCode,
    DevInspectorModel,
    GrantId,
    InspectorError,
    RuntimeControlObjectResolver,
    SessionAdapter,
    SessionRegistry,
)
from avui.core import Point, Rect, Size
from avui.data import (
    BindingContext,
    BindingEngine,
    ModelRegistry,
    ProviderConfig,
    ProviderManager,
    StaticProvider,
)
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.observability import ObservabilitySession, TraceStage
from avui.render import Canvas, Color, Painter
from avui.runtime import Application, EventEmitter, VirtualClock
from avui.runtime.diagnostics import InvalidationDiagnostics
from avui.style import (
    ClassRule,
    ColorRef,
    StyleEngine,
    StylePatch,
    TagRule,
    Theme,
    compile_theme,
)
from avui.tags import Provenance, TagIndex
from avui.widget import (
    InvalidationClass,
    Widget,
    WidgetConfig,
    WidgetTree,
    WidgetTreeConfig,
)
from avui.widgets.dev_inspector import DevInspectorWidget


def _capabilities() -> CapabilityProfile:
    return CapabilityProfile(
        color=ColorCapabilities(level=ColorLevel.TRUECOLOR),
        unicode=UnicodeCapabilities(utf8=True),
    )


def _compiled_theme(registry):  # type: ignore[no-untyped-def]
    theme = Theme(name="inspector-test", version="1.0.0")
    theme.class_rules.append(
        ClassRule("label", StylePatch(fg=ColorRef(color=Color.named(2))))
    )
    theme.tag_rules.append(
        TagRule("Label", StylePatch(fg=ColorRef(color=Color.named(4))))
    )
    result = compile_theme(theme, registry)
    assert result.theme is not None, result.diagnostics
    return result.theme


class InspectorFixture:
    def __init__(self) -> None:
        self.clock = VirtualClock()
        self.application = Application("demo", self.clock)
        self.application.views.add("main")
        self.observability = ObservabilitySession(clock=self.clock)
        self.invalidations = InvalidationDiagnostics(capture_call_sites=True)
        self.providers = ProviderManager(self.application)
        self.models = ModelRegistry(self.application)
        self.bindings = BindingEngine(
            self.application,
            BindingContext(self.providers, self.models, None),
        )
        self.event_sequence = 0

        def next_event_sequence() -> int:
            self.event_sequence += 1
            return self.event_sequence

        self.emitter = EventEmitter(next_event_sequence, self.clock, "inspector-test")
        self.commands = CommandRegistry(self.emitter)
        self.focus = FocusManager(self.emitter)
        self.router = EventRouter(self.emitter, self.commands)
        self.router.set_focus_manager(self.focus)
        self.tags = TagIndex()
        self.audit = AuditLog(timestamp_factory=lambda: "2026-09-06T10:00:00.000Z")
        self.approvals = ApprovalRegistry(
            "avui://app/demo",
            self.application.scheduler,
            self.emitter,
            audit=self.audit,
        )
        self.sessions = SessionRegistry(
            "avui://app/demo",
            self.application.scheduler,
            self.emitter,
            approvals=self.approvals,
            audit=self.audit,
        )
        theme_registry = self.tags.types
        for widget_type in ("Stack", "Label", "DevInspector"):
            assert theme_registry.register_type(widget_type)
        self.tree = WidgetTree(
            WidgetTreeConfig(
                self.application.queue,
                tag_index=self.tags,
                focus_manager=self.focus,
                router=self.router,
                style_engine=StyleEngine(
                    _compiled_theme(theme_registry), _capabilities()
                ),
                address_prefix="avui://app/demo/view/main/widget/",
                invalidation_sink=lambda klass, widget_id: self.invalidations.record(
                    klass, widget_id=widget_id
                ),
            )
        )
        root = Widget(WidgetConfig("root", type_name="Stack"))
        root.set_focusable(True)
        child = Widget(WidgetConfig("child", type_name="Label"))
        child.set_focusable(True)
        assert child.assign_tag("prod", Provenance.CODE)
        root.add_child(child)
        self.inspector = DevInspectorWidget(id="inspector")
        root.add_child(self.inspector)
        self.tree.mount_root(root)
        self.application.queue.drain(4096)
        self.providers.add(StaticProvider(ProviderConfig("feed"), {"value": 1}))
        self.model = DevInspectorModel(
            self.application,
            self.tree,
            providers=self.providers,
            models=self.models,
            bindings=self.bindings,
            tags=self.tags,
            diagnostics=self.invalidations,
            observability=self.observability,
            audit=self.audit,
            sessions=self.sessions,
            approvals=self.approvals,
            counters_provider=lambda: self.dispatcher.counters,
        )
        assert self.inspector.set_model(self.model)
        self.resolver = RuntimeControlObjectResolver(
            self.application,
            self.tree,
            "main",
            providers=self.providers,
            models=self.models,
            bindings=self.bindings,
            commands=self.commands,
            tags=self.tags,
            approvals=self.approvals,
            sessions=self.sessions,
        )
        self.dispatcher = ControlDispatcher(
            self.application.queue,
            self.application.scheduler,
            self.resolver,
            self.sessions,
            self.approvals,
            self.audit,
        )

    def drain(self) -> None:
        self.application.queue.drain(4096)

    def submit(
        self,
        method: str,
        target: str,
        arguments: dict[str, object] | None = None,
        identifier: str = "request-1",
        session_id: str | None = None,
        capability_token: str | None = "tok",
    ):
        document: dict[str, object] = {
            "envelope": "avui.control/v1",
            "id": identifier,
            "method": method,
            "target": target,
            "arguments": arguments or {},
            "traceId": f"trace-{identifier}",
        }
        if session_id is not None:
            document["sessionId"] = session_id
        if capability_token is not None:
            document["capabilityToken"] = capability_token
        envelope = ControlEnvelope.from_json(document)
        outcomes: list[object] = []
        assert self.dispatcher.submit(envelope, outcomes.append)
        self.drain()
        assert len(outcomes) == 1
        return outcomes[0]

    def close(self) -> None:
        self.dispatcher.close()
        self.bindings.close()
        self.models.close()
        self.providers.shutdown()
        self.sessions.close()
        self.approvals.close()
        self.audit.close()
        self.tree.close()
        self.observability.close()
        self.drain()


@pytest.fixture
def fixture() -> Generator[InspectorFixture, None, None]:
    selected = InspectorFixture()
    try:
        yield selected
    finally:
        selected.close()


class TestNineViews:
    def test_snapshot_contains_all_nine_views(self, fixture: InspectorFixture) -> None:
        snapshot = fixture.model.node_views("child")
        assert snapshot.schema == "avui.inspector/v1"
        assert snapshot.selected_id == "child"
        assert [entry.identifier for entry in snapshot.tree] == [
            "root",
            "child",
            "inspector",
        ]
        assert snapshot.tree[1].tags == ("label", "prod")
        assert snapshot.tree[1].widget_type == "Label"
        tags_by_id = {entry.identifier: entry for entry in snapshot.tags}
        assert [item["tag"] for item in tags_by_id["child"].tags] == ["label", "prod"]
        assert tags_by_id["child"].tags[0]["provenance"] == "code"
        assert [entry.identifier for entry in snapshot.styles] == ["child"]
        assert snapshot.styles[0].why is not None
        assert snapshot.focus[0].focusable is True
        assert snapshot.focus[0].address.endswith("/widget/child")
        assert [entry.identifier for entry in snapshot.providers] == ["feed"]
        assert snapshot.providers[0].address == "avui://app/demo/provider/feed"
        assert snapshot.bindings == ()
        assert snapshot.query_plan is None
        assert snapshot.counters["mountedWidgets"] == 3

    def test_styles_why_explains_precedence(self, fixture: InspectorFixture) -> None:
        snapshot = fixture.model.node_views("child")
        why = snapshot.styles[0].why
        assert why.theme == "inspector-test 1.0.0"
        origins = [step.origin for step in why.precedence]
        assert origins[0] == "defaults"
        assert "theme.class" in origins or "theme.tag" in origins
        applied = [step for step in why.precedence if step.applied]
        assert applied, "at least the defaults step must apply"

    def test_layout_why_explains_constraints(self, fixture: InspectorFixture) -> None:
        child = fixture.tree.find("child")
        assert child is not None
        child.measure(Size(20, 4))
        child.arrange(Rect(Point(0, 0), Size(20, 4)))
        snapshot = fixture.model.node_views("child")
        assert snapshot.layout, "layout view must contain the selected node"
        entry = snapshot.layout[0]
        assert entry.identifier == "child"
        assert entry.why is not None
        assert entry.why.arranged_by != ""
        assert entry.why.explanation != ""

    def test_focus_view_tracks_focus_and_scopes(
        self, fixture: InspectorFixture
    ) -> None:
        child = fixture.tree.find("child")
        root = fixture.tree.find("root")
        assert child is not None and root is not None
        fixture.focus.push_scope(ScopeConfig("main", root))
        assert fixture.focus.request_focus(child, "test")
        snapshot = fixture.model.node_views("child")
        assert snapshot.focus[0].focused is True
        assert snapshot.tree[1].focused is True

    def test_events_view_reads_trace_buffer(self, fixture: InspectorFixture) -> None:
        context = fixture.observability.begin_trace("trace-inspector-1")
        fixture.observability.trace_stage(
            context, TraceStage.RAW_INPUT, {"event": "key.press"}
        )
        fixture.observability.trace_stage(
            context, TraceStage.COMMAND, {"command": "noop"}
        )
        snapshot = fixture.model.node_views("child")
        assert len(snapshot.events) == 2
        assert snapshot.events[0].trace_id == "trace-inspector-1"
        assert snapshot.events[0].fields == {"command": "noop"}
        assert snapshot.events[1].stage == "raw_input"

    def test_invalidations_view_and_visible_eviction(
        self, fixture: InspectorFixture
    ) -> None:
        child = fixture.tree.find("child")
        assert child is not None
        for _ in range(1100):
            child.mark_invalidated(InvalidationClass.PAINT)
        snapshot = fixture.model.node_views("child")
        assert len(snapshot.invalidations) <= 1024
        assert snapshot.invalidations_evicted > 0
        assert snapshot.invalidations[-1].widget_id == "child"
        assert snapshot.invalidations[0].invalidation_class == "paint"

    def test_provider_flood_sets_visible_truncation(
        self, fixture: InspectorFixture
    ) -> None:
        for index in range(300):
            fixture.providers.add(
                StaticProvider(ProviderConfig(f"feed-{index}"), {"value": index})
            )
        snapshot = fixture.model.node_views("child")
        assert len(snapshot.providers) == 256
        assert snapshot.truncated is True

    def test_providers_view_reports_health(self, fixture: InspectorFixture) -> None:
        snapshot = fixture.model.node_views("child")
        entry = snapshot.providers[0]
        assert entry.status == "CREATED"
        assert entry.samples == 0
        assert entry.stale is False


class TestTagQueryFiltering:
    def test_filter_narrows_views_and_reports_plan(
        self, fixture: InspectorFixture
    ) -> None:
        snapshot = fixture.model.node_views("child", "@prod")
        assert snapshot.query == "@prod"
        assert snapshot.query_plan is not None
        tags_by_id = {entry.identifier: entry for entry in snapshot.tags}
        assert tags_by_id["child"].matched is True
        assert tags_by_id["root"].matched is False
        assert snapshot.counters["matchedNodes"] == 1

    def test_invalid_query_raises_structured_error(
        self, fixture: InspectorFixture
    ) -> None:
        with pytest.raises(InspectorError):
            fixture.model.node_views("child", "((")

    def test_oversized_query_rejected(self, fixture: InspectorFixture) -> None:
        with pytest.raises(InspectorError):
            fixture.model.node_views("child", "x" * 300)


class TestHitTestSelection:
    def test_hit_test_resolves_event_target(self, fixture: InspectorFixture) -> None:
        root = fixture.tree.find("root")
        child = fixture.tree.find("child")
        assert root is not None and child is not None
        root.measure(Size(80, 24))
        root.arrange(Rect(Point(0, 0), Size(80, 24)))
        child.measure(Size(10, 2))
        child.arrange(Rect(Point(0, 0), Size(10, 2)))
        selection = fixture.model.hit_test(Point(4, 1))
        assert selection.hit is True
        assert selection.origin == "base"
        assert selection.widget_id == "child"
        assert selection.address == "avui://app/demo/view/main/widget/child"
        assert selection.chain[-1] == "child"

    def test_hit_test_miss_reports_truthfully(self, fixture: InspectorFixture) -> None:
        selection = fixture.model.hit_test(Point(70, 20))
        assert selection.hit is False
        assert selection.origin == "miss"
        assert selection.widget_id is None

    def test_widget_select_at_updates_selection(
        self, fixture: InspectorFixture
    ) -> None:
        root = fixture.tree.find("root")
        child = fixture.tree.find("child")
        assert root is not None and child is not None
        root.measure(Size(80, 24))
        root.arrange(Rect(Point(0, 0), Size(80, 24)))
        child.measure(Size(10, 2))
        child.arrange(Rect(Point(0, 0), Size(10, 2)))
        assert fixture.inspector.select_at(4, 1) is True
        assert fixture.inspector.selected == "child"
        assert fixture.inspector.snapshot is not None
        assert fixture.inspector.snapshot.selected_id == "child"


class TestEnvelopeConformance:
    def test_inspector_state_reachable_through_get(
        self, fixture: InspectorFixture
    ) -> None:
        outcome = fixture.submit(
            "get", "avui://app/demo/view/main/widget/inspector"
        )
        assert outcome.ok, outcome.error
        result = outcome.result
        assert result is not None
        inspector = result["state"]["inspector"]
        assert inspector["snapshotSchema"] == "avui.inspector/v1"
        snapshot = inspector["snapshot"]
        for view in (
            "tree",
            "tags",
            "styles",
            "layout",
            "focus",
            "providers",
            "bindings",
            "events",
            "invalidations",
        ):
            assert view in snapshot

    def test_filter_set_through_property_set(self, fixture: InspectorFixture) -> None:
        outcome = fixture.submit(
            "property.set",
            "avui://app/demo/view/main/widget/inspector",
            {"property": "filter", "value": "@prod"},
            identifier="set-filter",
        )
        assert outcome.ok, outcome.error
        assert fixture.inspector.filter == "@prod"
        read_back = fixture.submit(
            "get",
            "avui://app/demo/view/main/widget/inspector",
            identifier="get-filtered",
        )
        assert read_back.ok
        snapshot = read_back.result["state"]["inspector"]["snapshot"]
        assert snapshot["query"] == "@prod"
        matched = [entry for entry in snapshot["tags"] if entry["matched"]]
        assert [entry["id"] for entry in matched] == ["child"]

    def test_invalid_filter_is_structured_error(
        self, fixture: InspectorFixture
    ) -> None:
        outcome = fixture.submit(
            "property.set",
            "avui://app/demo/view/main/widget/inspector",
            {"property": "filter", "value": "(("},
            identifier="set-bad-filter",
        )
        assert not outcome.ok
        assert outcome.error is not None
        assert outcome.error.code == ControlErrorCode.VALIDATION_FAILED

    def test_unknown_view_rejected(self, fixture: InspectorFixture) -> None:
        outcome = fixture.submit(
            "property.set",
            "avui://app/demo/view/main/widget/inspector",
            {"property": "view", "value": "secrets"},
            identifier="set-bad-view",
        )
        assert not outcome.ok
        assert outcome.error is not None

    def test_semantic_tree_covers_inspector(self, fixture: InspectorFixture) -> None:
        outcome = fixture.submit(
            "get", "avui://app/demo/semantree/main", identifier="semantree"
        )
        assert outcome.ok, outcome.error
        state = outcome.result["state"]
        assert state["nodeCount"] >= 3


class TestSessionOversight:
    @staticmethod
    def _connect(fixture: InspectorFixture) -> str:
        fixture.sessions.connect(
            "agent-1",
            SessionAdapter.MCP,
            ClientIdentity("agent", "1", "stdio", "same-user"),
            "trace-connect",
        )
        fixture.sessions.authenticate("agent-1", "trace-auth")
        return fixture.sessions.activate(
            "agent-1",
            ("2026-07-28",),
            (),
            "trace-active",
        ).token.value

    def test_oversight_shows_identity_versions_grants(
        self, fixture: InspectorFixture
    ) -> None:
        self._connect(fixture)
        fixture.sessions.grant(
            "agent-1", CapabilityGrant(GrantId.STATE_READ, "avui://app/demo/provider/*")
        )
        snapshot = fixture.model.session_oversight()
        assert len(snapshot.oversight_sessions) == 1
        entry = snapshot.oversight_sessions[0]
        assert entry.identifier == "agent-1"
        assert entry.adapter == "mcp"
        assert entry.state == "ACTIVE"
        assert entry.identity_name == "agent"
        assert entry.negotiated_versions == ("2026-07-28",)
        assert entry.grants == (
            {"grant": "state.read", "resource": "avui://app/demo/provider/*"},
        )
        assert entry.pending_approvals == 0

    def test_oversight_counts_pending_approvals(
        self, fixture: InspectorFixture
    ) -> None:
        self._connect(fixture)
        fixture.approvals.create(
            ApprovalRequest(
                identifier="apr-1",
                capability="filesystem.write",
                operation="command.invoke",
                target="avui://app/demo/command/files.write",
                arguments={"content": "[redacted]"},
                origin=ApprovalOrigin(ApprovalOriginKind.EXTERNAL, "agent"),
                risk=ApprovalRisk.HIGH,
                trace_id="trace-apr-1",
                consequences="Writes a file.",
                session_id="agent-1",
            )
        )
        fixture.drain()
        snapshot = fixture.model.session_oversight()
        assert snapshot.oversight_sessions[0].pending_approvals == 1
        assert snapshot.oversight_totals["pendingApprovals"] == 1

    def test_oversight_shows_recent_audit_and_failures(
        self, fixture: InspectorFixture
    ) -> None:
        token = self._connect(fixture)
        fixture.sessions.grant(
            "agent-1", CapabilityGrant(GrantId.STATE_READ, "avui://app/demo/provider/*")
        )
        allowed = fixture.submit(
            "get",
            "avui://app/demo/provider/feed",
            identifier="allowed-read",
            session_id="agent-1",
            capability_token=token,
        )
        assert allowed.ok, allowed.error

        fixture.sessions.connect(
            "agent-2",
            SessionAdapter.MCP,
            ClientIdentity("agent", "2", "stdio", "same-user"),
            "trace-connect-2",
        )
        fixture.sessions.authenticate("agent-2", "trace-auth-2")
        denied_token = fixture.sessions.activate(
            "agent-2", ("2026-07-28",), (), "trace-active-2"
        ).token.value
        denied = fixture.submit(
            "get",
            "avui://app/demo/provider/feed",
            identifier="denied-read",
            session_id="agent-2",
            capability_token=denied_token,
        )
        assert not denied.ok

        snapshot = fixture.model.session_oversight()
        assert len(snapshot.oversight_sessions) == 2
        assert snapshot.oversight_records, "audit tail must be visible"
        events = {record.event for record in snapshot.oversight_records}
        assert "operation.result" in events
        by_id = {entry.identifier: entry for entry in snapshot.oversight_sessions}
        assert by_id["agent-1"].recent_requests >= 1
        assert by_id["agent-1"].recent_failures == 0
        assert by_id["agent-2"].recent_requests >= 1
        assert by_id["agent-2"].recent_failures >= 1

    def test_oversight_actions_via_lifecycle_control(
        self, fixture: InspectorFixture
    ) -> None:
        self._connect(fixture)
        paused = fixture.submit(
            "lifecycle.control",
            "avui://app/demo/session/agent-1",
            {"action": "pause", "reason": "operator"},
            identifier="pause-agent",
        )
        assert paused.ok, paused.error
        snapshot = fixture.model.session_oversight()
        assert snapshot.oversight_sessions[0].state == "PAUSED"
        resumed = fixture.submit(
            "lifecycle.control",
            "avui://app/demo/session/agent-1",
            {"action": "resume", "reason": "operator"},
            identifier="resume-agent",
        )
        assert resumed.ok
        quarantined = fixture.submit(
            "lifecycle.control",
            "avui://app/demo/session/agent-1",
            {"action": "quarantine", "reason": "operator"},
            identifier="quarantine-agent",
        )
        assert quarantined.ok
        snapshot = fixture.model.session_oversight()
        assert snapshot.oversight_sessions[0].state == "QUARANTINED"


class TestWidgetPaintAndBounds:
    def test_paint_is_bounded_and_deterministic(
        self, fixture: InspectorFixture
    ) -> None:
        assert fixture.inspector.refresh()
        size = Size(80, 24)
        frame = Rect(Point(0, 0), size)

        def render() -> list[tuple[object, ...]]:
            canvas = Canvas(size)
            painter = Painter(canvas, frame)
            fixture.inspector.measure(size)
            fixture.inspector.arrange(frame)
            fixture.inspector.paint(painter)
            return canvas.rows()

        first = render()
        second = render()
        assert first == second
        assert any(
            cell.grapheme != " " and cell.grapheme != "" for row in first for cell in row
        )

    def test_paint_ellipsizes_wide_rows(self, fixture: InspectorFixture) -> None:
        assert fixture.inspector.refresh()
        size = Size(10, 2)
        frame = Rect(Point(0, 0), size)
        canvas = Canvas(size)
        painter = Painter(canvas, frame)
        fixture.inspector.measure(size)
        fixture.inspector.arrange(frame)
        fixture.inspector.paint(painter)
        for row in canvas.rows():
            for cell in row:
                assert cell.width in (0, 1, 2)

    def test_oversight_view_paints_sessions(self, fixture: InspectorFixture) -> None:
        assert fixture.inspector.set_view("oversight")
        assert fixture.inspector.refresh()
        assert fixture.inspector.snapshot is not None
        assert fixture.inspector.snapshot.oversight_totals["sessions"] == 0

    def test_dispose_releases_model_reference(
        self, fixture: InspectorFixture
    ) -> None:
        widget = DevInspectorWidget(id="ephemeral", model=fixture.model)
        assert widget.model is fixture.model
        assert widget._dispose_inert() is True
        assert widget.model is None


class TestTelemetryLane:
    """TAG-026: the tags view renders the tag-telemetry overlay projection."""

    @staticmethod
    def _engine(fixture: InspectorFixture):
        from avui.observability import MetricRegistry
        from avui.observability.telemetry import TagTelemetryEngine

        registry = MetricRegistry(VirtualClock())
        engine = TagTelemetryEngine(fixture.tags, registry)
        assert engine.activate("q1", "prod")
        return engine

    def test_model_projects_telemetry_labels(
        self, fixture: InspectorFixture
    ) -> None:
        engine = self._engine(fixture)
        model = DevInspectorModel(
            fixture.application,
            fixture.tree,
            telemetry=engine,
        )
        child = fixture.tree.base_roots[0].children[0]
        engine.emit_invalidation(child)
        engine.emit_event(child, 2)
        snapshot = model.node_views("child")
        assert snapshot.telemetry_labels == (
            "q1 avui.telemetry.events=2",
            "q1 avui.telemetry.invalidations=1",
        )
        assert snapshot.telemetry_labels_omitted == 0
        document = snapshot.to_json()
        assert document["telemetryLabels"] == list(snapshot.telemetry_labels)
        assert document["telemetryLabelsOmitted"] == 0
        engine.close()

    def test_absent_engine_projects_empty_lane(
        self, fixture: InspectorFixture
    ) -> None:
        snapshot = fixture.model.node_views("child")
        assert snapshot.telemetry_labels == ()
        assert snapshot.telemetry_labels_omitted == 0

    def test_degraded_source_projects_empty_lane(
        self, fixture: InspectorFixture
    ) -> None:
        class Hostile:
            def snapshot(self):
                raise RuntimeError("boom")

        model = DevInspectorModel(
            fixture.application, fixture.tree, telemetry=Hostile()
        )
        snapshot = model.node_views("child")
        assert snapshot.telemetry_labels == ()

        class Garbage:
            def snapshot(self):
                return {"not": "the canonical document"}

        model = DevInspectorModel(
            fixture.application, fixture.tree, telemetry=Garbage()
        )
        assert model.node_views("child").telemetry_labels == ()

    def test_construction_rejects_non_snapshot_telemetry(
        self, fixture: InspectorFixture
    ) -> None:
        with pytest.raises(InspectorError):
            DevInspectorModel(  # type: ignore[arg-type]
                fixture.application,
                fixture.tree,
                telemetry=object(),
            )

    def test_tags_view_paints_the_telemetry_lane(
        self, fixture: InspectorFixture
    ) -> None:
        engine = self._engine(fixture)
        model = DevInspectorModel(
            fixture.application,
            fixture.tree,
            telemetry=engine,
        )
        assert fixture.inspector.set_model(model)
        assert fixture.inspector.set_view("tags")
        child = fixture.tree.base_roots[0].children[0]
        engine.emit_invalidation(child)
        assert fixture.inspector.refresh()
        rows = fixture.inspector._paint_rows()
        assert rows[1] == "telemetry labels=1 omitted=0"
        assert rows[2] == "q1 avui.telemetry.invalidations=1"
        assert any(row.startswith("child:") for row in rows)
        engine.close()


class TestModelBounds:
    def test_construction_validates_sources(self, fixture: InspectorFixture) -> None:
        with pytest.raises(InspectorError):
            DevInspectorModel(fixture.application, fixture.tree, audit=object())  # type: ignore[arg-type]
        with pytest.raises(InspectorError):
            DevInspectorModel(  # type: ignore[arg-type]
                fixture.application,
                fixture.tree,
                counters_provider=object(),
            )
