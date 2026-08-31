"""Named selection-set conformance (AVUI-TAG-016/017/018)."""

from __future__ import annotations

from dataclasses import dataclass, field
import gc
import weakref

import pytest

from avui.core import Address, address_to_string, canonicalize_address
from avui.runtime import Application, RuntimeQueue, VirtualClock
from avui.tags import (
    Provenance,
    SelectionError,
    SelectionAddressResolver,
    SelectionManager,
    SelectionMode,
    SelectionSet,
    Tag,
    TagAssignment,
    TagIndex,
)
from avui.widget import Widget, WidgetConfig, WidgetTree, WidgetTreeConfig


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

    def pseudo_state(self, name: str) -> bool:
        return name in self.states


@dataclass(slots=True)
class Fixture:
    tree: Node
    overlay: Node

    @property
    def document_order(self) -> tuple[Node, ...]:
        output: list[Node] = []

        def visit(node: Node) -> None:
            output.append(node)
            for child in node.children:
                visit(child)

        visit(self.tree)
        visit(self.overlay)
        return tuple(output)

    def find(self, identifier: str) -> Node:
        return next(node for node in self.document_order if node.identifier == identifier)


def make_fixture() -> Fixture:
    tree = Node("root", "View")
    header = tree.add("header", "Label")
    header.assign("prod", Provenance.CONFIG)
    main = tree.add("main", "View")
    metrics = main.add("metrics", "Table")
    metrics.assign("prod", Provenance.CONFIG)
    metrics.assign("metrics", Provenance.CODE)
    alerts = main.add("alerts", "Table")
    alerts.assign("prod", Provenance.CONFIG)
    alerts.assign("alerts", Provenance.CODE)
    alerts.assign("deprecated", Provenance.THEME)
    refresh = main.add("refresh", "Button")
    refresh.assign("prod", Provenance.PLUGIN)
    refresh.states.add("disabled")
    main.add("help", "Button")
    tree.add("footer", "Label")
    overlay = Node("overlay-root", "Dialog")
    confirm = overlay.add("confirm", "Button")
    confirm.assign("prod", Provenance.CONFIG)
    return Fixture(tree, overlay)


def address_of(node: object) -> str:
    if not isinstance(node, Node):
        raise TypeError("test resolver requires a Node")
    return address_to_string(
        Address("fleet", (("view", "main"), ("widget", node.identifier)))
    )


class Harness:
    def __init__(self) -> None:
        self.fixture = make_fixture()
        self.index = TagIndex()
        for name in ("View", "Label", "Table", "Button", "Dialog"):
            assert self.index.types.register_type(name)
        self.index.notify_mounted(self.fixture.tree)
        self.index.notify_mounted(self.fixture.overlay)
        self.clock = VirtualClock(42)
        self.app = Application("fleet", self.clock)
        self.selections = SelectionManager(self.app, self.index, address_of)


def member_ids(selection: SelectionSet) -> tuple[str, ...]:
    return tuple(member.widget for member in selection.members)


def test_frozen_schema_address_order_reasons_and_creation_stamp() -> None:
    harness = Harness()
    selection = harness.selections.freeze(
        "quarantine-wave", "*@prod,!deprecated"
    )

    assert selection.id == selection.name == "quarantine-wave"
    assert selection.address == "avui://app/fleet/selection/quarantine-wave"
    assert canonicalize_address(selection.address) == selection.address
    assert selection.mode is SelectionMode.FROZEN
    assert selection.query == "prod,!deprecated"
    assert selection.provenance is Provenance.CODE
    assert selection.created_sequence == 1
    assert selection.created_timestamp_ms == 42
    assert selection.revision == 0
    assert selection.generation == harness.index.generation
    assert selection.query_plan.driving_term == "tag:prod"

    assert member_ids(selection) == ("header", "metrics", "refresh", "confirm")
    assert tuple(member.rank for member in selection.members) == (1, 3, 5, 9)
    assert all(member.reasons == ("tag:prod",) for member in selection.members)

    document = selection.to_json()
    assert len(document) == 12
    assert document == {
        "$schema": "avui.selection/v1",
        "address": selection.address,
        "created": {"seq": 1, "ts_ms": 42},
        "generation": harness.index.generation,
        "id": "quarantine-wave",
        "members": [member.to_json() for member in selection.members],
        "mode": "frozen",
        "name": "quarantine-wave",
        "provenance": "code",
        "query": "prod,!deprecated",
        "revision": 0,
        "stats": {"dangling": 0, "matched": 4},
    }


def test_frozen_membership_never_changes_and_unmounts_become_dangling() -> None:
    harness = Harness()
    selection = harness.selections.freeze("wave", "prod,!deprecated")
    captured_generation = selection.generation

    harness.index.notify_unmounted(harness.fixture.find("main"))
    assert harness.index.generation > captured_generation
    assert member_ids(selection) == ("header", "metrics", "refresh", "confirm")
    assert selection.generation == captured_generation
    assert selection.revision == 0
    assert selection.stats.matched == 2
    assert selection.stats.dangling == 2
    assert selection.to_json()["stats"] == {"dangling": 2, "matched": 2}


def test_live_revision_bumps_exactly_when_identity_membership_changes() -> None:
    harness = Harness()
    selection = harness.selections.live("production", "prod")
    assert selection.revision == 0
    assert len(selection.members) == 5

    help_node = harness.fixture.find("help")
    unrelated = Tag.parse("unrelated")
    help_node.assign(unrelated, Provenance.CODE)
    harness.index.notify_tag_added(help_node, unrelated, Provenance.CODE)
    assert selection.revision == 0
    assert selection.generation == harness.index.generation

    prod = Tag.parse("prod")
    help_node.assign(prod, Provenance.CODE)
    harness.index.notify_tag_added(help_node, prod, Provenance.CODE)
    assert selection.revision == 1
    assert selection.contains("help")
    assert selection.revision == 1

    help_node.assign(prod, Provenance.PLUGIN)
    harness.index.notify_tag_added(help_node, prod, Provenance.PLUGIN)
    assert selection.revision == 1

    harness.index.notify_unmounted(harness.fixture.find("main"))
    assert selection.revision == 2
    assert member_ids(selection) == ("header", "confirm")
    assert selection.stats.dangling == 0


def test_live_reordering_updates_records_without_membership_revision() -> None:
    harness = Harness()
    selection = harness.selections.live("production-order", "prod")
    assert member_ids(selection) == (
        "header",
        "metrics",
        "alerts",
        "refresh",
        "confirm",
    )

    harness.index.notify_unmounted(harness.fixture.tree)
    harness.index.notify_mounted(harness.fixture.tree)
    assert selection.revision == 0
    assert member_ids(selection) == (
        "confirm",
        "header",
        "metrics",
        "alerts",
        "refresh",
    )
    assert selection.members[0].rank == 1


def test_reasons_cover_disjunction_negation_and_runtime_state() -> None:
    harness = Harness()
    either = harness.selections.freeze("either", "metrics|alerts")
    assert tuple(member.reasons for member in either.members) == (
        ("tag:metrics",),
        ("tag:alerts",),
    )
    negative = harness.selections.freeze("current", "!deprecated")
    assert all(
        member.reasons == ("not(tag:deprecated)",) for member in negative.members
    )

    disabled = harness.selections.live("disabled", ":disabled")
    assert member_ids(disabled) == ("refresh",)
    generation = harness.index.generation
    harness.fixture.find("help").states.add("disabled")
    assert member_ids(disabled) == ("refresh", "help")
    assert disabled.revision == 1
    assert disabled.generation == generation


def test_registry_enforces_unique_ids_and_names_with_both_claimants() -> None:
    harness = Harness()
    harness.selections.create(
        "set-1", "operators", SelectionMode.FROZEN, "prod", Provenance.CONFIG
    )

    with pytest.raises(SelectionError) as duplicate_name:
        harness.selections.create(
            "set-2", "operators", SelectionMode.LIVE, "metrics"
        )
    assert "selection.duplicate-name" in str(duplicate_name.value)
    assert "set-1" in str(duplicate_name.value) and "set-2" in str(
        duplicate_name.value
    )

    with pytest.raises(SelectionError) as duplicate_id:
        harness.selections.create(
            "set-1", "reviewers", SelectionMode.LIVE, "metrics"
        )
    assert "selection.duplicate-id" in str(duplicate_id.value)
    assert "operators" in str(duplicate_id.value) and "reviewers" in str(
        duplicate_id.value
    )

    assert harness.selections.size == 1
    assert harness.selections.find_by_id("set-1") is harness.selections.find_by_name(
        "operators"
    )
    assert harness.selections.remove_by_id("set-1")
    assert not harness.selections.remove_by_id("set-1")
    assert len(harness.selections) == 0
    with pytest.raises(SelectionError, match="unknown id"):
        harness.selections.at_id("set-1")


def test_application_admits_exactly_one_registry_until_close() -> None:
    clock = VirtualClock()
    application = Application("fleet", clock)
    index = TagIndex()
    first = SelectionManager(application, index, address_of)
    with pytest.raises(SelectionError, match="already has"):
        SelectionManager(application, index, address_of)
    first.close()
    with SelectionManager(application, index, address_of) as replacement:
        assert replacement.size == 0
    with pytest.raises(SelectionError, match="closed"):
        replacement.find_by_id("missing")

    automatic = SelectionManager(application, index, address_of)
    del automatic
    gc.collect()
    after_finalizer = SelectionManager(application, index, address_of)
    after_finalizer.close()


def test_closed_registry_releases_services_but_not_held_selection() -> None:
    application = Application("fleet", VirtualClock())
    index = TagIndex()
    node = Node("metrics", "Table")
    node.assign("prod", Provenance.CODE)
    index.notify_mounted(node)

    class ResolverOwner:
        def resolve(self, selected: object) -> str:
            return address_of(selected)

    resolver_owner = ResolverOwner()
    manager = SelectionManager(application, index, resolver_owner.resolve)
    selection = manager.live("production", "prod")
    application_ref = weakref.ref(application)
    index_ref = weakref.ref(index)
    resolver_ref = weakref.ref(resolver_owner)

    manager.close()
    assert manager._application is None
    assert manager._index is None
    assert manager._address_resolver is None
    assert manager._claim_finalizer is None
    with pytest.raises(SelectionError, match="registry is closed"):
        manager.live("late", "prod")
    manager.close()

    del application, index, resolver_owner
    gc.collect()
    assert application_ref() is None
    assert index_ref() is not None
    assert resolver_ref() is not None
    assert member_ids(selection) == ("metrics",)

    del selection
    gc.collect()
    assert index_ref() is None
    assert resolver_ref() is None


def test_invalid_queries_identities_and_resolver_addresses_do_not_insert() -> None:
    harness = Harness()
    with pytest.raises(SelectionError, match="selection.query"):
        harness.selections.freeze("bad", "table.*@prod")
    with pytest.raises(SelectionError, match="both be non-empty"):
        harness.selections.create("", "empty", SelectionMode.FROZEN, "prod")
    with pytest.raises(SelectionError, match="well-formed UTF-8"):
        harness.selections.create(
            "bad-name", "\ud800", SelectionMode.FROZEN, "prod"
        )
    with pytest.raises(SelectionError, match="cannot form"):
        harness.selections.freeze(".", "prod")
    assert harness.selections.size == 0

    cases: tuple[tuple[str, SelectionAddressResolver, str], ...] = (
        ("other", lambda _node: "not-avui", "invalid address"),
        (
            "fleet",
            lambda node: f"avui://app/fleet/provider/{node.identifier}",
            "does not identify",
        ),
        (
            "fleet",
            lambda node: f"avui://app/other/view/main/widget/{node.identifier}",
            "does not identify",
        ),
    )
    for app_id, resolver, message in cases:
        application = Application(app_id, VirtualClock())
        with SelectionManager(application, harness.index, resolver) as selections:
            with pytest.raises(SelectionError, match=message):
                selections.freeze("bad-address", "prod")
            assert selections.size == 0


def test_percent_encoded_identity_round_trips_exactly_once() -> None:
    harness = Harness()
    selection = harness.selections.freeze("wave/a", "metrics")
    assert selection.address == "avui://app/fleet/selection/wave%2Fa"
    assert harness.selections.at_id("wave/a") is selection
    assert harness.selections.at_name("wave/a") is selection


def test_real_widget_tree_lifecycle_supplies_canonical_members_and_dangling() -> None:
    index = TagIndex()
    widget_tree = WidgetTree(
        WidgetTreeConfig(
            RuntimeQueue(),
            tag_index=index,
            address_prefix="avui://app/fleet/view/main/widget/",
        )
    )
    root = Widget(WidgetConfig("root", type_name="View"))
    target = Widget(WidgetConfig("metrics/a", type_name="Table"))
    target.assign_tag("prod", Provenance.CODE)
    root.add_child(target)
    widget_tree.mount_root(root)

    def widget_address(node: object) -> str:
        if not isinstance(node, Widget):
            raise TypeError("selection resolver requires a Widget")
        return node.address

    application = Application("fleet", VirtualClock(7))
    with SelectionManager(application, index, widget_address) as selections:
        selection = selections.freeze("production", "prod")
        assert member_ids(selection) == ("metrics/a",)
        assert selection.members[0].address == (
            "avui://app/fleet/view/main/widget/metrics%2Fa"
        )
        assert selection.to_json()["stats"] == {"dangling": 0, "matched": 1}

        assert widget_tree.unmount("metrics/a") is target
        assert selection.stats.dangling == 1
        assert selection.to_json()["members"][0]["widget"] == "metrics/a"
    widget_tree.close()
