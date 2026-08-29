"""Uniform group-operation conformance (AVUI-TAG-019)."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from avui.core import Enablement, Visibility
from avui.focus import FocusManager, ScopeConfig
from avui.runtime import Application, EventEmitter, RuntimeQueue, VirtualClock
from avui.tags import (
    GroupOperationError,
    GroupOperations,
    GroupResult,
    GroupTargetStatus,
    Provenance,
    SelectionAddressResolver,
    SelectionManager,
    TagIndex,
)
from avui.widget import Widget, WidgetConfig, WidgetTree, WidgetTreeConfig


def make_widget(
    identifier: str,
    *,
    production: bool = False,
    focusable: bool = False,
) -> Widget:
    widget = Widget(
        WidgetConfig(identifier, type_name="Button", focusable=focusable)
    )
    if production:
        widget.assign_tag("prod", Provenance.CODE)
    return widget


def widget_address(node: object) -> str:
    if not isinstance(node, Widget):
        raise TypeError("group test resolver requires a Widget")
    return node.address


class Harness:
    def __init__(
        self,
        resolver: SelectionAddressResolver = widget_address,
    ) -> None:
        self.queue = RuntimeQueue()
        self.index = TagIndex()
        self.tree = WidgetTree(
            WidgetTreeConfig(
                self.queue,
                tag_index=self.index,
                address_prefix="avui://app/fleet/view/main/widget/",
            )
        )
        self.clock = VirtualClock()
        self.app = Application("fleet", self.clock)
        self.selections = SelectionManager(self.app, self.index, resolver)
        self.groups = GroupOperations(self.tree)
        root = make_widget("root")
        self.first = root.add_child(make_widget("first", production=True))
        self.second = root.add_child(make_widget("second", production=True))
        self.tree.mount_root(root)


def assert_all_applied(result: GroupResult, count: int) -> None:
    assert result.requested == result.applied == count
    assert result.skipped == result.failed == 0
    assert result.fully_accounted
    assert len(result.records) == count
    assert all(record.status is GroupTargetStatus.APPLIED for record in result.records)
    assert all(record.code == "tag.group.applied" for record in result.records)
    assert all(record.message for record in result.records)


def test_frozen_dangling_targets_are_skipped_and_fully_accounted() -> None:
    harness = Harness()
    selection = harness.selections.freeze("production", "prod")
    first_address, second_address = (
        selection.members[0].address,
        selection.members[1].address,
    )
    detached = harness.tree.unmount("first")
    assert detached is harness.first

    result = harness.groups.hide(selection)

    assert (result.requested, result.applied, result.skipped, result.failed) == (
        2,
        1,
        1,
        0,
    )
    assert result.fully_accounted
    assert result.records[0].address == first_address
    assert result.records[0].status is GroupTargetStatus.SKIPPED
    assert result.records[0].code == "tag.group.target_unmounted"
    assert result.records[1].address == second_address
    assert result.records[1].status is GroupTargetStatus.APPLIED
    assert detached.visibility is Visibility.VISIBLE
    assert harness.second.visibility is Visibility.HIDDEN
    assert result.to_json() == {
        "applied": 1,
        "failed": 0,
        "records": [record.to_json() for record in result.records],
        "requested": 2,
        "skipped": 1,
    }
    assert set(result.to_json()["records"][0]) == {
        "address",
        "code",
        "message",
        "status",
    }


def test_query_aliases_snapshot_document_order_and_establish_total_state() -> None:
    harness = Harness()

    collapsed = harness.groups.collapse("*@prod")
    assert_all_applied(collapsed, 2)
    assert tuple(record.address for record in collapsed.records) == (
        harness.first.address,
        harness.second.address,
    )
    assert (harness.first.visibility.value, harness.second.visibility.value) == (
        "COLLAPSED",
        "COLLAPSED",
    )

    assert_all_applied(harness.groups.show("prod"), 2)
    assert (harness.first.visibility.value, harness.second.visibility.value) == (
        "VISIBLE",
        "VISIBLE",
    )
    # Idempotence still establishes the requested total state and is applied.
    assert_all_applied(harness.groups.show("prod"), 2)

    assert_all_applied(harness.groups.disable("prod"), 2)
    assert (harness.first.enablement.value, harness.second.enablement.value) == (
        "DISABLED",
        "DISABLED",
    )

    # Both state-filter matches are resolved before the first mutation changes
    # that same predicate.
    assert_all_applied(harness.groups.enable(":disabled"), 2)
    assert (harness.first.enablement.value, harness.second.enablement.value) == (
        "ENABLED",
        "ENABLED",
    )


def test_state_sensitive_live_selection_refreshes_at_same_index_generation() -> None:
    harness = Harness()
    harness.first.set_enablement(Enablement.DISABLED)
    harness.second.set_enablement(Enablement.DISABLED)
    selection = harness.selections.live("disabled", ":disabled")
    assert len(selection.members) == 2
    generation = selection.generation

    assert_all_applied(harness.groups.enable(selection), 2)

    assert harness.index.generation == generation
    assert len(selection.members) == 0
    assert selection.revision == 1


def test_hiding_focused_target_uses_normal_deterministic_relocation() -> None:
    clock = VirtualClock()
    application = Application("fleet", clock)
    focus = FocusManager(EventEmitter(application.next_sequence, clock, "fleet"))
    index = TagIndex()
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            tag_index=index,
            address_prefix="avui://app/fleet/view/main/widget/",
            focus_manager=focus,
        )
    )
    root = make_widget("root")
    first = root.add_child(make_widget("first", focusable=True))
    second = root.add_child(make_widget("second", focusable=True))
    mounted_root = tree.mount_root(root)
    focus.push_scope(ScopeConfig("main", mounted_root))
    assert focus.request_focus(first, "test")
    assert focus.focused is first

    with SelectionManager(application, index, widget_address) as selections:
        result = GroupOperations(tree).hide(selections.freeze("focused", "#first"))

    assert_all_applied(result, 1)
    assert first.visibility is Visibility.HIDDEN
    assert focus.focused is second


def test_address_mismatch_fails_one_target_without_aborting_later_targets() -> None:
    def one_bad_address(node: object) -> str:
        if not isinstance(node, Widget):
            raise TypeError("group test resolver requires a Widget")
        if node.identifier == "first":
            return "avui://app/fleet/view/other/widget/first"
        return node.address

    harness = Harness(one_bad_address)
    result = harness.groups.disable(
        harness.selections.freeze("production", "prod")
    )

    assert (result.requested, result.applied, result.skipped, result.failed) == (
        2,
        1,
        0,
        1,
    )
    assert result.fully_accounted
    assert result.records[0].status is GroupTargetStatus.FAILED
    assert result.records[0].code == "tag.group.address_mismatch"
    assert result.records[1].status is GroupTargetStatus.APPLIED
    assert harness.first.enablement is Enablement.ENABLED
    assert harness.second.enablement is Enablement.DISABLED


class FailingEnablementWidget(Widget):
    def set_enablement(self, enablement: Enablement) -> bool:
        raise RuntimeError("injected enablement failure")


def test_target_exception_is_recorded_and_later_target_still_applies() -> None:
    queue = RuntimeQueue()
    index = TagIndex()
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            tag_index=index,
            address_prefix="avui://app/fleet/view/main/widget/",
        )
    )
    root = make_widget("root")
    failing = FailingEnablementWidget(WidgetConfig("failing", type_name="Button"))
    failing.assign_tag("prod", Provenance.CODE)
    healthy = make_widget("healthy", production=True)
    root.add_child(failing)
    root.add_child(healthy)
    tree.mount_root(root)

    result = GroupOperations(tree).disable("prod")

    assert result.fully_accounted
    assert (result.applied, result.failed) == (1, 1)
    assert result.records[0].code == "tag.group.target_error"
    assert "injected enablement failure" in result.records[0].message
    assert result.records[1].status is GroupTargetStatus.APPLIED
    assert healthy.enablement is Enablement.DISABLED


@pytest.mark.parametrize(
    ("operation", "match"),
    [
        (lambda groups: groups.show("table.*@prod"), "tag.group.query"),
        (
            lambda groups: groups.set_visibility(
                "prod", object()
            ),
            "tag.group.invalid_visibility",
        ),
        (
            lambda groups: groups.set_enablement(
                "prod", object()
            ),
            "tag.group.invalid_enablement",
        ),
    ],
)
def test_request_validation_happens_before_any_mutation(
    operation: Callable[[GroupOperations], object],
    match: str,
) -> None:
    harness = Harness()
    with pytest.raises(GroupOperationError, match=match):
        operation(harness.groups)
    assert harness.first.visibility is harness.second.visibility is Visibility.VISIBLE
    assert harness.first.enablement is harness.second.enablement is Enablement.ENABLED


def test_query_requires_transactional_tag_index_but_selection_target_is_typed() -> None:
    tree = WidgetTree(WidgetTreeConfig(RuntimeQueue()))
    groups = GroupOperations(tree)
    with pytest.raises(GroupOperationError, match="tag.group.index"):
        groups.hide("prod")
    with pytest.raises(TypeError, match="query string or SelectionSet"):
        groups.hide(object())  # type: ignore[arg-type]
