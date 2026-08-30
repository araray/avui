"""Cross-runtime tag, predicate, and live-index parity."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any

import pytest

from avui.runtime import Event, Lane, Message, PostResult, RuntimeQueue
from avui.tags import (
    DiagnosticSeverity,
    Provenance,
    Tag,
    TagAssignment,
    TagError,
    TagErrorReason,
    TagIndex,
    TypeRegistry,
    compile_combined,
    compile_query,
    compile_widget_targeting,
    describe,
    is_framework_namespace,
    is_reserved_namespace,
    normalize_tag,
    validate_assignment,
)

DATA = Path(__file__).parents[2] / "cpp" / "tests" / "tags" / "data"


@dataclass(slots=True)
class Node:
    identifier: str
    type_name: str
    tag_assignments: list[TagAssignment] = field(default_factory=list)
    parent: Node | None = None
    children: list[Node] = field(default_factory=list)
    states: set[str] = field(default_factory=set)

    def add(self, identifier: str, type_name: str) -> Node:
        child = Node(identifier, type_name, parent=self)
        self.children.append(child)
        return child

    def assign(self, raw: str | Tag, provenance: Provenance) -> bool:
        tag = raw if isinstance(raw, Tag) else Tag.parse(raw)
        assignment = TagAssignment(tag, provenance)
        if assignment in self.tag_assignments:
            return False
        self.tag_assignments.append(assignment)
        return True

    def unassign(self, tag: Tag, provenance: Provenance) -> bool:
        try:
            self.tag_assignments.remove(TagAssignment(tag, provenance))
        except ValueError:
            return False
        return True

    def pseudo_state(self, name: str) -> bool:
        return name in self.states


@dataclass(slots=True)
class Fixture:
    tree: Node
    overlay: Node
    types: TypeRegistry

    @property
    def roots(self) -> tuple[Node, Node]:
        return self.tree, self.overlay

    @property
    def document_order(self) -> list[Node]:
        output: list[Node] = []

        def visit(node: Node) -> None:
            output.append(node)
            for child in node.children:
                visit(child)

        for root in self.roots:
            visit(root)
        return output

    def find(self, identifier: str) -> Node:
        return next(
            node for node in self.document_order if node.identifier == identifier
        )


def fixture() -> Fixture:
    types = TypeRegistry()
    for name in ("View", "Label", "Table", "Button", "Dialog"):
        assert types.register_type(name)

    tree = Node("root", "View")
    header = tree.add("header", "Label")
    header.assign("prod", Provenance.CONFIG)
    main = tree.add("main", "View")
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
    footer = tree.add("footer", "Label")
    footer.assign("os:linux", Provenance.CODE)

    overlay = Node("overlay-root", "Dialog")
    confirm = overlay.add("confirm", "Button")
    confirm.assign("prod", Provenance.CONFIG)
    confirm.states.add("pressed")
    return Fixture(tree, overlay, types)


def jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def matcher(fixture_value: Fixture, text: str):
    result = compile_query(text, fixture_value.types)
    assert result.matcher is not None, result.diagnostics
    return result.matcher


def mounted_index(fixture_value: Fixture) -> TagIndex:
    index = TagIndex()
    for name in ("View", "Label", "Table", "Button", "Dialog"):
        assert index.types.register_type(name)
    index.notify_mounted(fixture_value.tree)
    index.notify_mounted(fixture_value.overlay)
    return index


def test_shared_tag_normalization_corpus_and_typed_errors() -> None:
    cases = jsonl(DATA / "tag_normalization.jsonl")
    assert len(cases) >= 25
    for case in cases:
        if "error" in case:
            with pytest.raises(TagError) as raised:
                normalize_tag(case["input"], "corpus")
            assert raised.value.reason.value == case["error"], case["comment"]
        else:
            assert normalize_tag(case["input"]) == case["expect"], case["comment"]


def test_tag_value_namespaces_provenance_and_assignment_authority() -> None:
    tag = Tag.parse(" Agent:Planner ")
    assert tag.text == "agent:planner"
    assert tag.namespace == "agent"
    assert tag.name == "planner"
    assert not tag.bare
    assert Tag.parse("prod").bare
    assert is_reserved_namespace("user")
    assert is_framework_namespace("sys")
    assert not is_framework_namespace("user")
    validate_assignment(Tag.parse("user:custom"), Provenance.CODE)
    with pytest.raises(TagError) as reserved:
        validate_assignment(Tag.parse("sys:busy"), Provenance.CONFIG)
    assert reserved.value.reason is TagErrorReason.RESERVED_NAMESPACE
    with pytest.raises(ValueError, match="Tag must be constructed"):
        Tag(" PROD ")


def test_type_registry_is_closed_and_case_insensitive() -> None:
    types = TypeRegistry()
    assert types.register_type("Table")
    assert types.lookup("TABLE") == "Table"
    assert not types.register_type("table")
    assert not types.register_type("Bad_Name")
    assert len(types) == 1


def test_shared_selector_truth_table_and_diagnostics_corpus() -> None:
    f = fixture()
    cases = jsonl(DATA / "selector_corpus.jsonl")
    assert len(cases) >= 55
    errors = warnings = 0
    for case in cases:
        result = compile_query(case["q"], f.types)
        if "error" in case:
            errors += 1
            assert not result.ok, case["comment"]
            matching = [
                diagnostic
                for diagnostic in result.diagnostics
                if diagnostic.code == case["error"]
                and diagnostic.severity is DiagnosticSeverity.ERROR
            ]
            assert matching, (case["comment"], result.diagnostics)
            if "at" in case:
                assert any(item.position == case["at"] for item in matching)
            continue
        assert result.matcher is not None, (case["comment"], result.diagnostics)
        if "warn" in case:
            warnings += 1
            assert any(
                diagnostic.code == case["warn"]
                and diagnostic.severity is DiagnosticSeverity.WARNING
                for diagnostic in result.diagnostics
            ), (case["comment"], result.diagnostics)
        found = [
            node.identifier for node in f.document_order if result.matcher.matches(node)
        ]
        assert found == case["expect"], case["comment"]
    assert errors >= 15
    assert warnings >= 5


def test_normalization_ast_equivalence_and_match_reasons() -> None:
    f = fixture()
    compact = matcher(f, "Table.metrics")
    explicit = matcher(f, "Table,metrics")
    assert describe(compact.root) == describe(explicit.root)
    spaced = compile_query("prod , !deprecated", f.types)
    assert spaced.normalized_text == "prod , !deprecated"
    assert describe(spaced.matcher.root) == "and(tag:prod,not(tag:deprecated))"
    metrics = f.find("metrics")
    assert spaced.matcher.match_reasons(metrics) == ("tag:prod",)
    negative = matcher(f, "!deprecated")
    assert negative.match_reasons(metrics) == ("not(tag:deprecated)",)
    assert not compact.observes_runtime_state
    assert matcher(f, "Button:disabled").observes_runtime_state


def test_complexity_bounds_are_hard_compile_errors() -> None:
    atom = "a" * 15
    q511 = ",".join([atom] * 32)
    q512 = f"{atom}b,{','.join([atom] * 31)}"
    q513 = f"{atom}bc,{','.join([atom] * 31)}"
    assert len(q511) == 511 and len(q512) == 512 and len(q513) == 513
    assert compile_query(q511).ok
    assert compile_query(q512).ok
    assert any(
        item.code == "tag.query.length" for item in compile_query(q513).diagnostics
    )

    q64 = ",".join("a" for _ in range(64))
    q65 = f"{q64},a"
    assert compile_query(q64).ok
    assert any(
        item.code == "tag.query.atoms" for item in compile_query(q65).diagnostics
    )
    assert compile_query("|".join(f"a{i}" for i in range(16))).ok
    assert any(
        item.code == "tag.query.or_fanout"
        for item in compile_query("|".join(f"a{i}" for i in range(17))).diagnostics
    )
    assert compile_query("(" * 8 + "prod" + ")" * 8).ok
    assert any(
        item.code == "tag.query.depth"
        for item in compile_query("(" * 9 + "prod" + ")" * 9).diagnostics
    )

    types = TypeRegistry()
    types.register_type("Table")
    compact32 = ",".join(f"Table.t{i}" for i in range(32))
    compact33 = f"{compact32},Table.t32"
    assert compile_query(compact32, types).ok
    assert any(
        item.code == "tag.query.atoms"
        for item in compile_query(compact33, types).diagnostics
    )


def test_compiled_matcher_is_reusable_and_observes_current_node_state() -> None:
    node = Node("w", "Button")
    compiled = compile_query("prod")
    assert compiled.matcher is not None
    assert not compiled.matcher.matches(node)
    node.assign("prod", Provenance.CODE)
    assert compiled.matcher.matches(node)
    node.unassign(Tag.parse("prod"), Provenance.CODE)
    assert not compiled.matcher.matches(node)
    assert compiled.matcher.normalized_text == "prod"
    assert compiled.matcher.atom_count == 1


def test_combined_event_selectors_and_widget_targeting_surface() -> None:
    f = fixture()
    metrics = f.find("metrics")
    metrics.assign("hosts", Provenance.CODE)
    combined = compile_combined("table.cell_activated@hosts", f.types)
    assert combined.selector is not None
    assert not combined.selector.widget_targeting_valid
    assert combined.selector.matches(Event("table.cell_activated"), metrics)
    assert not combined.selector.matches(Event("widget.activated"), metrics)
    assert not combined.selector.matches(Event("table.cell_activated"), None)

    glob = compile_combined("table.*", f.types)
    assert glob.selector is not None
    assert glob.selector.matches(Event("table.cell_activated"), None)
    assert not glob.selector.matches(Event("timer.fired"), None)
    starred = compile_widget_targeting("*@prod,!deprecated", f.types)
    plain = compile_widget_targeting("prod,!deprecated", f.types)
    assert starred.matcher is not None and plain.matcher is not None
    assert describe(starred.matcher.root) == describe(plain.matcher.root)
    bad = compile_widget_targeting("table.*@prod", f.types)
    assert any(item.code == "tag.query.widget_targeting" for item in bad.diagnostics)
    assert not compile_combined("@prod").ok
    assert not compile_combined("bad name@prod").ok
    assert not compile_combined("a@b@c").ok


def test_mount_queue_visibility_generation_and_document_order() -> None:
    f = fixture()
    index = TagIndex()
    for name in ("View", "Label", "Table", "Button", "Dialog"):
        index.types.register_type(name)
    queue = RuntimeQueue()
    assert index.post_mounted(queue, f.tree) is PostResult.ACCEPTED
    assert index.post_mounted(queue, f.overlay) is PostResult.ACCEPTED
    assert index.mounted_count == 0 and index.generation == 0
    queue.drain()
    assert index.mounted_count == 10 and index.generation == 2
    result = index.query(matcher(f, "prod"))
    assert result.ids == ("header", "metrics", "alerts", "refresh", "confirm")
    assert index.query(matcher(f, "*")).ids == tuple(
        node.identifier for node in f.document_order
    )


def test_tag_mutation_is_atomic_when_node_and_index_share_one_message() -> None:
    f = fixture()
    index = mounted_index(f)
    help_node = f.find("help")
    tag = Tag.parse("focus-candidate")
    queue = RuntimeQueue()

    def add() -> None:
        help_node.assign(tag, Provenance.CODE)
        index.notify_tag_added(help_node, tag, Provenance.CODE)

    generation = index.generation
    assert queue.post(Message(Lane.INTERNAL, add)) is PostResult.ACCEPTED
    assert index.query(matcher(f, "focus-candidate")).ids == ()
    queue.drain()
    assert index.generation == generation + 1
    assert index.query(matcher(f, "focus-candidate")).ids == ("help",)

    def remove() -> None:
        help_node.unassign(tag, Provenance.CODE)
        index.notify_tag_removed(help_node, tag, Provenance.CODE)

    queue.post(Message(Lane.INTERNAL, remove))
    queue.drain()
    assert index.generation == generation + 2
    assert index.query(matcher(f, "focus-candidate")).ids == ()


def test_generation_noops_and_multi_provenance_removal() -> None:
    f = fixture()
    index = mounted_index(f)
    help_node = f.find("help")
    shared = Tag.parse("shared")
    generation = index.generation
    for authority in (Provenance.CONFIG, Provenance.PLUGIN):
        help_node.assign(shared, authority)
        index.notify_tag_added(help_node, shared, authority)
    assert index.generation == generation + 2
    assert index.tag_cardinality("shared") == 1
    assert len(index.assignments(help_node)) == 2

    help_node.unassign(shared, Provenance.CONFIG)
    index.notify_tag_removed(help_node, shared, Provenance.CONFIG)
    assert index.query(matcher(f, "shared")).ids == ("help",)
    assert index.query(matcher(f, "shared,from(plugin)")).ids == ("help",)
    assert index.query(matcher(f, "shared,from(config)")).ids == ()
    help_node.unassign(shared, Provenance.PLUGIN)
    index.notify_tag_removed(help_node, shared, Provenance.PLUGIN)
    assert index.tag_cardinality("shared") == 0

    after = index.generation
    index.notify_tag_removed(help_node, shared, Provenance.PLUGIN)
    index.notify_tag_added(Node("stray", "View"), shared, Provenance.CODE)
    index.notify_mounted(f.tree)
    assert index.generation == after


def test_subtree_unmount_cannot_leak_through_index_or_scan_fallback() -> None:
    f = fixture()
    index = mounted_index(f)
    main = f.find("main")
    generation = index.generation
    index.notify_unmounted(main)
    assert index.generation == generation + 1
    assert index.mounted_count == 5
    assert index.query(matcher(f, "prod")).ids == ("header", "confirm")
    assert index.query(matcher(f, "!deprecated")).ids == (
        "root",
        "header",
        "footer",
        "overlay-root",
        "confirm",
    )
    assert index.find("refresh") is None


def test_query_planner_uses_smallest_indexed_term_and_reports_fallback() -> None:
    f = fixture()
    index = mounted_index(f)
    result = index.query(matcher(f, "prod,metrics"))
    assert result.ids == ("metrics",)
    assert result.plan.driving_term == "tag:metrics"
    assert result.plan.term_candidates == (("tag:prod", 5), ("tag:metrics", 1))
    assert result.plan.residual_filters == ("tag:prod",)
    assert not result.plan.tree_scan_fallback

    assert index.query(matcher(f, "agent:*")).plan.driving_term == "prefix:agent"
    assert index.query(matcher(f, "#refresh")).plan.driving_term == "id:refresh"
    assert index.query(matcher(f, "Table")).ids == ("metrics", "alerts")
    disjunction = index.query(matcher(f, "metrics|alerts"))
    assert disjunction.plan.driving_term == "or(tag:metrics,tag:alerts)"
    assert disjunction.ids == ("metrics", "alerts")

    fallback = index.query(matcher(f, "!deprecated"))
    assert fallback.plan.tree_scan_fallback
    assert not fallback.plan.driving_term
    assert fallback.plan.residual_filters == ("not(tag:deprecated)",)
    assert index.query(matcher(f, "from(plugin)")).ids == ("metrics", "refresh")
    assert index.query(matcher(f, "metrics|!prod")).plan.tree_scan_fallback


def test_plan_json_rank_and_overlay_mount_order_are_deterministic() -> None:
    f = fixture()
    index = mounted_index(f)
    result = index.query(matcher(f, "prod,!deprecated"))
    assert result.plan.to_json() == {
        "driving_term": "tag:prod",
        "generation": 2,
        "residual_filters": ["not(tag:deprecated)"],
        "result_count": 4,
        "term_candidates": [{"term": "tag:prod", "candidates": 5}],
        "tree_scan_fallback": False,
    }
    assert index.document_rank(f.find("metrics")) == 3
    assert index.document_rank(Node("stray", "View")) is None

    reverse = TagIndex()
    for name in ("View", "Label", "Table", "Button", "Dialog"):
        reverse.types.register_type(name)
    reverse.notify_mounted(f.overlay)
    reverse.notify_mounted(f.tree)
    assert reverse.query(matcher(f, "prod")).ids[0] == "confirm"
