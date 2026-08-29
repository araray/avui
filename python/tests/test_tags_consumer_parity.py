"""Cross-consumer selector parity over one committed corpus (AVUI-TAG-024)."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any

from avui.events import ChannelHub
from avui.runtime import Event, Scope, ScopeKind
from avui.style import compile_selector
from avui.tags import (
    Diagnostic,
    DiagnosticSeverity,
    Provenance,
    Tag,
    TagAssignment,
    TagIndex,
    TaggableNode,
    TypeRegistry,
    compile_query,
)


DATA = (
    Path(__file__).parents[2]
    / "cpp"
    / "tests"
    / "tags"
    / "data"
    / "consumer_parity.jsonl"
)


@dataclass(slots=True)
class Node:
    identifier: str
    type_name: str
    parent: Node | None = None
    children: list[Node] = field(default_factory=list)
    tag_assignments: list[TagAssignment] = field(default_factory=list)
    states: set[str] = field(default_factory=set)

    def add(self, identifier: str, type_name: str) -> Node:
        child = Node(identifier, type_name, self)
        self.children.append(child)
        return child

    def assign(self, text: str, provenance: Provenance) -> None:
        self.tag_assignments.append(TagAssignment(Tag.parse(text), provenance))

    def pseudo_state(self, name: str) -> bool:
        return name in self.states


def fixture() -> tuple[tuple[Node, ...], TypeRegistry, TagIndex]:
    index = TagIndex()
    types = index.types
    for type_name in ("View", "Label", "Table", "Button", "Dialog"):
        assert types.register_type(type_name)

    root = Node("root", "View")
    header = root.add("header", "Label")
    header.assign("prod", Provenance.CONFIG)
    main = root.add("main", "View")
    metrics = main.add("metrics", "Table")
    metrics.assign("prod", Provenance.CONFIG)
    metrics.assign("metrics", Provenance.CODE)
    metrics.assign("agent:planner", Provenance.PLUGIN)
    metrics.states.add("loading")
    alerts = main.add("alerts", "Table")
    alerts.assign("prod", Provenance.CONFIG)
    alerts.assign("alerts", Provenance.CODE)
    alerts.assign("deprecated", Provenance.THEME)
    refresh = main.add("refresh", "Button")
    refresh.assign("prod", Provenance.PLUGIN)
    refresh.states.add("disabled")
    main.add("help", "Button")
    footer = root.add("footer", "Label")
    footer.assign("os:linux", Provenance.CODE)
    overlay = Node("overlay-root", "Dialog")
    confirm = overlay.add("confirm", "Button")
    confirm.assign("prod", Provenance.CONFIG)
    confirm.states.add("pressed")

    nodes: list[Node] = []

    def visit(node: Node) -> None:
        nodes.append(node)
        for child in node.children:
            visit(child)

    visit(root)
    visit(overlay)
    index.notify_mounted(root)
    index.notify_mounted(overlay)
    return tuple(nodes), types, index


def has_diagnostic(
    diagnostics: tuple[Diagnostic, ...],
    code: str,
    severity: DiagnosticSeverity,
) -> bool:
    return any(
        diagnostic.code == code and diagnostic.severity is severity
        for diagnostic in diagnostics
    )


def diagnostic_signature(
    diagnostics: tuple[Diagnostic, ...],
) -> list[tuple[str, DiagnosticSeverity]]:
    return [(diagnostic.code, diagnostic.severity) for diagnostic in diagnostics]


def test_shared_corpus_matches_across_all_selector_consumers() -> None:
    nodes, types, index = fixture()
    cases: list[dict[str, Any]] = [
        json.loads(line) for line in DATA.read_text().splitlines() if line
    ]
    hub = ChannelHub()
    scope = Scope(ScopeKind.APPLICATION, "consumer-parity")
    errors = 0
    warnings = 0

    for case in cases:
        query = str(case["query"])
        direct = compile_query(query, types)
        style = compile_selector(str(case["style"]), types)
        event_ids: list[str] = []

        def record(_event: Event, origin: TaggableNode | None) -> None:
            assert origin is not None
            event_ids.append(origin.identifier)

        subscription = hub.subscribe(
            scope,
            f"user.parity@{query}",
            types,
            record,
        )
        assert diagnostic_signature(style.diagnostics) == diagnostic_signature(
            direct.diagnostics
        ), case["comment"]
        assert diagnostic_signature(subscription.diagnostics) == diagnostic_signature(
            direct.diagnostics
        ), case["comment"]

        if "error" in case:
            errors += 1
            code = str(case["error"])
            assert not direct.ok, case["comment"]
            assert not style.ok, case["comment"]
            assert not subscription.ok, case["comment"]
            assert has_diagnostic(direct.diagnostics, code, DiagnosticSeverity.ERROR), (
                case["comment"]
            )
            assert has_diagnostic(style.diagnostics, code, DiagnosticSeverity.ERROR), (
                case["comment"]
            )
            assert has_diagnostic(
                subscription.diagnostics, code, DiagnosticSeverity.ERROR
            ), case["comment"]
            continue

        assert direct.matcher is not None, case["comment"]
        assert style.selector is not None, case["comment"]
        assert subscription.identifier is not None, case["comment"]

        if "warn" in case:
            warnings += 1
            code = str(case["warn"])
            assert has_diagnostic(
                direct.diagnostics, code, DiagnosticSeverity.WARNING
            ), case["comment"]
            assert has_diagnostic(
                style.diagnostics, code, DiagnosticSeverity.WARNING
            ), case["comment"]
            assert has_diagnostic(
                subscription.diagnostics, code, DiagnosticSeverity.WARNING
            ), case["comment"]

        for node in nodes:
            hub.publish(Event("user.parity"), node)
        assert hub.unsubscribe(subscription.identifier), case["comment"]

        expected = [str(identifier) for identifier in case["expect"]]
        assert [
            node.identifier for node in nodes if direct.matcher.matches(node)
        ] == expected, case["comment"]
        assert list(index.query(direct.matcher).ids) == expected, case["comment"]
        assert [
            node.identifier for node in nodes if style.selector.matches(node)
        ] == expected, case["comment"]
        assert event_ids == expected, case["comment"]

    scope.teardown()
    assert len(cases) >= 12
    assert errors >= 1
    assert warnings >= 1
