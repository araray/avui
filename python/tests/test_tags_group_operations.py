"""Uniform group-operation conformance (AVUI-TAG-019/020)."""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import time

import pytest

from avui.backend import CapabilityProfile, ColorCapabilities, ColorLevel
from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandRegistry,
    CommandResult,
    HandlerTier,
)
from avui.control import AuditLog
from avui.core import (
    Availability,
    Enablement,
    PersistenceField,
    Sensitivity,
    Visibility,
)
from avui.data import (
    BindingContext,
    BindingDeclaration,
    BindingEngine,
    CallableProvider,
    ColumnMeta,
    MergePolicy,
    ModelRegistry,
    ObjectModel,
    PollResult,
    ProviderConfig,
    ProviderManager,
    ProviderRefreshResult,
    StaticProvider,
    TableModel,
    TimerProvider,
    TransformRegistry,
    WidgetBindingRegistry,
    make_property_adapter,
)
from avui.focus import FocusManager, ScopeConfig
from avui.persistence import CaptureContext, ExportService, RedactionResult
from avui.persistence.export import ExportFormat, ExportRequest, ExportScope
from avui.render import Color
from avui.widgets import Table
from avui.runtime import Application, Event, EventEmitter, RuntimeQueue, VirtualClock
from avui.style import (
    ClassRule,
    ColorRef,
    StyleEngine,
    StylePatch,
    Theme,
    compile_theme,
)
from avui.tags import (
    GroupOperationError,
    GroupOperations,
    GroupResult,
    GroupTargetStatus,
    Provenance,
    SelectionAddressResolver,
    SelectionManager,
    Tag,
    TagError,
    TagIndex,
)
from avui.widget import (
    InvalidationClass,
    Property,
    PropertyDeclaration,
    PropertyError,
    Widget,
    WidgetConfig,
    WidgetTree,
    WidgetTreeConfig,
)


def wait_until(
    application: Application,
    predicate: Callable[[], bool],
    timeout: float = 2.0,
) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        application.drain(4096)
        if predicate():
            return True
        time.sleep(0.001)
    application.drain(4096)
    return predicate()


def make_widget(
    identifier: str,
    *,
    production: bool = False,
    focusable: bool = False,
) -> Widget:
    widget = Widget(WidgetConfig(identifier, type_name="Button", focusable=focusable))
    if production:
        widget.assign_tag("prod", Provenance.CODE)
    return widget


def make_batch_widget(identifier: str, *, focusable: bool = False) -> Widget:
    widget = make_widget(identifier, focusable=focusable)
    widget.assign_tag("batch", Provenance.CODE)
    return widget


def widget_address(node: object) -> str:
    if not isinstance(node, Widget):
        raise TypeError("group test resolver requires a Widget")
    return node.address


def has_assignment(
    widget: Widget,
    tag: str,
    provenance: Provenance,
) -> bool:
    parsed = Tag.parse(tag)
    return any(
        assignment.tag == parsed and assignment.provenance is provenance
        for assignment in widget.tag_assignments
    )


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
    result = harness.groups.disable(harness.selections.freeze("production", "prod"))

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


class NumericPropertyWidget(Widget):
    def __init__(self, identifier: str, maximum: int) -> None:
        super().__init__(WidgetConfig(identifier, type_name="Button"))
        self.assign_tag("batch", Provenance.CODE)

        def bounded(value: int) -> int:
            if not 0 <= value <= maximum:
                raise PropertyError(f"setting outside [0, {maximum}]")
            return value

        self.setting = Property(
            self.properties,
            "setting",
            PropertyDeclaration(int, 1, normalize=bounded),
        )


class StringPropertyWidget(Widget):
    def __init__(self, identifier: str) -> None:
        super().__init__(WidgetConfig(identifier, type_name="Button"))
        self.assign_tag("batch", Provenance.CODE)
        self.setting = Property(
            self.properties,
            "setting",
            PropertyDeclaration(str, "original"),
        )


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


def test_property_set_validates_heterogeneous_targets_independently() -> None:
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
    text = root.add_child(StringPropertyWidget("text"))
    number = root.add_child(NumericPropertyWidget("number", 100))
    missing = root.add_child(make_widget("missing"))
    missing.assign_tag("batch", Provenance.CODE)
    tree.mount_root(root)

    result = GroupOperations(tree).set_property("*@batch", "setting", 7)

    assert (result.requested, result.applied, result.skipped, result.failed) == (
        3,
        1,
        1,
        1,
    )
    assert result.fully_accounted
    assert result.records[0].status is GroupTargetStatus.FAILED
    assert result.records[0].code == "tag.group.property_invalid"
    assert result.records[1].status is GroupTargetStatus.APPLIED
    assert result.records[2].status is GroupTargetStatus.SKIPPED
    assert result.records[2].code == "tag.group.property_missing"
    assert isinstance(text, StringPropertyWidget)
    assert isinstance(number, NumericPropertyWidget)
    assert text.setting.get() == "original"
    assert number.setting.get() == 7
    assert not number.setting.config_eligible


def test_property_set_is_atomic_and_continues_after_target_faults() -> None:
    queue = RuntimeQueue()
    index = TagIndex()
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            tag_index=index,
            address_prefix="avui://app/fleet/view/main/widget/",
        )
    )
    clock = VirtualClock()
    application = Application("fleet", clock)
    root = make_widget("root")
    bounded = root.add_child(NumericPropertyWidget("bounded", 10))
    open_ended = root.add_child(NumericPropertyWidget("open", 100))
    tree.mount_root(root)

    with SelectionManager(application, index, widget_address) as selections:
        selection = selections.freeze("batch", "batch")
        groups = GroupOperations(tree)

        validation = groups.set_property(selection, "setting", 50)
        assert (validation.applied, validation.failed) == (1, 1)
        assert validation.records[0].code == "tag.group.property_invalid"
        assert isinstance(bounded, NumericPropertyWidget)
        assert isinstance(open_ended, NumericPropertyWidget)
        assert bounded.setting.get() == 1
        assert open_ended.setting.get() == 50

        throw_now = True

        def fail_observer(_old: int, _new: int) -> None:
            if throw_now:
                raise RuntimeError("observer fault")

        bounded.setting.add_observer(fail_observer)
        observer_fault = groups.set_property(selection, "setting", 8)
        assert (observer_fault.applied, observer_fault.failed) == (1, 1)
        assert observer_fault.records[0].code == "tag.group.target_error"
        assert observer_fault.records[1].status is GroupTargetStatus.APPLIED
        assert bounded.setting.get() == 1
        assert open_ended.setting.get() == 8

        unchanged = groups.set_property("#open", "setting", 8)
        assert_all_applied(unchanged, 1)
        assert "already held" in unchanged.records[0].message

        throw_now = False
        nested_results: list[GroupResult] = []
        bounded.setting.add_observer(
            lambda _old, new: nested_results.append(
                groups.set_property("#bounded", "setting", new + 1)
            )
        )
        assert_all_applied(groups.set_property("#bounded", "setting", 3), 1)
        assert bounded.setting.get() == 3
        assert nested_results[0].records[0].code == "tag.group.property_rejected"


def test_focus_first_eligible_uses_document_order_and_full_eligibility() -> None:
    clock = VirtualClock()
    application = Application("fleet", clock)
    focus = FocusManager(EventEmitter(application.next_sequence, clock, "fleet"))
    index = TagIndex()
    diagnostics: list[str] = []
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            tag_index=index,
            address_prefix="avui://app/fleet/view/main/widget/",
            focus_manager=focus,
            diagnostic_sink=diagnostics.append,
        )
    )
    root = make_widget("root")
    root.add_child(make_batch_widget("outside", focusable=True))
    scope = root.add_child(make_widget("scope"))
    existing = scope.add_child(make_widget("existing", focusable=True))

    disabled = scope.add_child(make_batch_widget("disabled", focusable=True))
    disabled.set_enablement(Enablement.DISABLED)
    hidden_parent = scope.add_child(make_widget("hidden-parent"))
    hidden_parent.set_visibility(Visibility.HIDDEN)
    hidden_parent.add_child(make_batch_widget("hidden", focusable=True))
    unavailable = scope.add_child(make_batch_widget("unavailable", focusable=True))
    unavailable.set_availability(Availability.UNAVAILABLE)
    scope.add_child(make_batch_widget("not-focusable"))
    first = scope.add_child(make_batch_widget("first-eligible", focusable=True))
    first.set_tab_index(8)
    second = scope.add_child(make_batch_widget("second-eligible", focusable=True))
    second.set_tab_index(1)
    tree.mount_root(root)
    focus.push_scope(ScopeConfig("main", scope))
    assert focus.request_focus(existing, "test-baseline")

    result = GroupOperations(tree).focus_first_eligible("*@batch")

    assert (result.requested, result.applied, result.skipped, result.failed) == (
        7,
        1,
        6,
        0,
    )
    assert result.fully_accounted
    assert all(
        record.status is GroupTargetStatus.SKIPPED
        and record.code == "tag.group.focus_ineligible"
        for record in result.records[:5]
    )
    assert result.records[5].status is GroupTargetStatus.APPLIED
    assert result.records[6].status is GroupTargetStatus.SKIPPED
    assert result.records[6].code == "tag.group.focus_not_selected"
    assert focus.focused is first
    assert focus.focused is not second
    assert diagnostics == []


def test_focus_first_eligible_no_match_preserves_focus_and_diagnoses() -> None:
    clock = VirtualClock()
    application = Application("fleet", clock)
    focus = FocusManager(EventEmitter(application.next_sequence, clock, "fleet"))
    index = TagIndex()
    diagnostics: list[str] = []
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            tag_index=index,
            address_prefix="avui://app/fleet/view/main/widget/",
            focus_manager=focus,
            diagnostic_sink=diagnostics.append,
        )
    )
    root = make_widget("root")
    existing = root.add_child(make_widget("existing", focusable=True))
    disabled = root.add_child(make_batch_widget("disabled", focusable=True))
    disabled.set_enablement(Enablement.DISABLED)
    mounted_root = tree.mount_root(root)
    focus.push_scope(ScopeConfig("main", mounted_root))
    assert focus.focused is existing

    with SelectionManager(application, index, widget_address) as selections:
        result = GroupOperations(tree).focus_first_eligible(
            selections.freeze("batch", "batch")
        )

    assert (result.requested, result.applied, result.skipped, result.failed) == (
        1,
        0,
        1,
        0,
    )
    assert result.fully_accounted
    assert result.records[0].code == "tag.group.focus_ineligible"
    assert focus.focused is existing
    assert diagnostics == ["tag.group.no_eligible_focus"]

    empty = GroupOperations(tree).focus_first_eligible("#absent")
    assert empty.requested == 0 and empty.fully_accounted
    assert diagnostics == [
        "tag.group.no_eligible_focus",
        "tag.group.no_eligible_focus",
    ]


def test_focus_first_eligible_requires_scope_and_honors_veto() -> None:
    clock = VirtualClock()
    application = Application("fleet", clock)
    focus = FocusManager(EventEmitter(application.next_sequence, clock, "fleet"))
    index = TagIndex()
    diagnostics: list[str] = []
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            tag_index=index,
            address_prefix="avui://app/fleet/view/main/widget/",
            focus_manager=focus,
            diagnostic_sink=diagnostics.append,
        )
    )
    root = make_widget("root")
    existing = root.add_child(make_widget("existing", focusable=True))
    root.add_child(make_batch_widget("first", focusable=True))
    root.add_child(make_batch_widget("second", focusable=True))
    mounted_root = tree.mount_root(root)
    groups = GroupOperations(tree)

    with pytest.raises(GroupOperationError, match="tag.group.focus_scope"):
        groups.focus_first_eligible("batch")

    focus.push_scope(ScopeConfig("main", mounted_root))
    assert focus.request_focus(existing, "test-baseline")
    focus.set_delivery(lambda event, _node: event.type != "focus.request")

    result = groups.focus_first_eligible("batch")

    assert (result.requested, result.applied, result.skipped, result.failed) == (
        2,
        0,
        1,
        1,
    )
    assert result.records[0].code == "tag.group.focus_rejected"
    assert result.records[1].code == "tag.group.focus_not_selected"
    assert focus.focused is existing
    assert diagnostics == []


def test_style_classes_are_provenanced_idempotent_and_restyled() -> None:
    clock = VirtualClock()
    application = Application("fleet", clock)
    index = TagIndex()
    theme = Theme(
        name="group-style",
        version="1.0.0",
        defaults=StylePatch(fg=ColorRef(color=Color.named(1))),
        class_rules=[
            ClassRule(
                "attention",
                StylePatch(fg=ColorRef(color=Color.named(2))),
            )
        ],
    )
    compiled = compile_theme(theme)
    assert compiled.theme is not None, compiled.diagnostics
    styles = StyleEngine(
        compiled.theme,
        CapabilityProfile(color=ColorCapabilities(level=ColorLevel.TRUECOLOR)),
    )
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            tag_index=index,
            style_engine=styles,
            address_prefix="avui://app/fleet/view/main/widget/",
        )
    )
    root = make_widget("root")
    first = root.add_child(make_batch_widget("first"))
    first.assign_tag("attention", Provenance.THEME)
    second = root.add_child(make_batch_widget("second"))
    tree.mount_root(root)
    groups = GroupOperations(tree)

    with SelectionManager(application, index, widget_address) as selections:
        selection = selections.freeze("batch", "batch")
        assert styles.resolve(first).fg == Color.named(2)
        assert styles.resolve(second).fg == Color.named(1)
        generation_before = index.generation
        invalidations_before = styles.stats.subtree_invalidations

        assert_all_applied(groups.apply_style_class("*@batch", " Attention "), 2)
        assert has_assignment(first, "attention", Provenance.THEME)
        assert has_assignment(first, "attention", Provenance.CODE)
        assert has_assignment(second, "attention", Provenance.CODE)
        assert index.generation == generation_before + 2
        assert styles.stats.subtree_invalidations > invalidations_before
        assert styles.resolve(first).fg == Color.named(2)
        assert styles.resolve(second).fg == Color.named(2)

        generation_after_apply = index.generation
        invalidations_after_apply = styles.stats.subtree_invalidations
        assert_all_applied(groups.apply_style_class(selection, "attention"), 2)
        assert index.generation == generation_after_apply
        assert styles.stats.subtree_invalidations == invalidations_after_apply

        assert_all_applied(groups.remove_style_class("attention", "ATTENTION"), 2)
        assert has_assignment(first, "attention", Provenance.THEME)
        assert not has_assignment(first, "attention", Provenance.CODE)
        assert not has_assignment(second, "attention", Provenance.CODE)
        assert index.generation == generation_after_apply + 2
        assert styles.resolve(first).fg == Color.named(2)
        assert styles.resolve(second).fg == Color.named(1)

        generation_after_remove = index.generation
        invalidations_after_remove = styles.stats.subtree_invalidations
        assert_all_applied(groups.remove_style_class(selection, "attention"), 2)
        assert index.generation == generation_after_remove
        assert styles.stats.subtree_invalidations == invalidations_after_remove


def test_invalid_style_class_rejects_the_whole_request() -> None:
    harness = Harness()
    selection = harness.selections.freeze("production", "prod")
    generation = harness.index.generation

    with pytest.raises(TagError):
        harness.groups.apply_style_class(selection, "sys:busy")
    with pytest.raises(TagError):
        harness.groups.remove_style_class("*@prod", "bad tag")

    assert harness.index.generation == generation
    assert not has_assignment(harness.first, "sys:busy", Provenance.CODE)
    assert not has_assignment(harness.second, "sys:busy", Provenance.CODE)


def test_command_invocation_passes_context_and_isolates_outcomes() -> None:
    clock = VirtualClock()
    application = Application("fleet", clock)
    commands = CommandRegistry(EventEmitter(application.next_sequence, clock, "fleet"))
    assert commands.register_command(
        "group.run",
        "Run group action",
        (ArgField("value", ArgKind.INTEGER, required=True),),
    )
    received: list[CommandContext] = []
    disabled_handler_calls = 0

    def completed_handler(context: CommandContext) -> CommandResult:
        received.append(context)
        return CommandResult.completed()

    commands.add_handler(
        "group.run",
        HandlerTier.WIDGET_LOCAL,
        "first",
        None,
        completed_handler,
    )

    def disabled_handler(_context: CommandContext) -> CommandResult:
        nonlocal disabled_handler_calls
        disabled_handler_calls += 1
        return CommandResult.completed()

    commands.add_handler(
        "group.run",
        HandlerTier.WIDGET_LOCAL,
        "disabled",
        lambda _context: False,
        disabled_handler,
    )

    def fault_handler(_context: CommandContext) -> CommandResult:
        raise RuntimeError("command fault")

    commands.add_handler(
        "group.run",
        HandlerTier.WIDGET_LOCAL,
        "fault",
        None,
        fault_handler,
    )

    def pending_handler(context: CommandContext) -> CommandResult:
        received.append(context)
        return CommandResult.pending()

    commands.add_handler(
        "group.run",
        HandlerTier.WIDGET_LOCAL,
        "later",
        None,
        pending_handler,
    )

    index = TagIndex()
    focus = FocusManager(EventEmitter(application.next_sequence, clock, "fleet"))
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            tag_index=index,
            command_registry=commands,
            focus_manager=focus,
            address_prefix="avui://app/fleet/view/main/widget/",
        )
    )
    root = make_widget("root")
    for identifier in ("first", "disabled", "fault", "later"):
        root.add_child(make_batch_widget(identifier))
    mounted_root = tree.mount_root(root)
    focus.push_scope(ScopeConfig("group-scope", mounted_root))
    groups = GroupOperations(tree)

    with SelectionManager(application, index, widget_address) as selections:
        selection = selections.freeze("batch", "batch")
        result = groups.invoke_command(selection, "group.run", {"value": 7})

        assert (result.requested, result.applied, result.skipped, result.failed) == (
            4,
            2,
            1,
            1,
        )
        assert result.fully_accounted
        assert result.records[0].status is GroupTargetStatus.APPLIED
        assert result.records[1].code == "tag.group.command_disabled"
        assert result.records[2].code == "tag.group.command_failed"
        assert result.records[3].status is GroupTargetStatus.APPLIED
        assert disabled_handler_calls == 0
        assert commands.pending_count == 1

        assert len(received) == 2
        members = selection.members
        for received_index, member_index in enumerate((0, 3)):
            context = received[received_index]
            assert isinstance(context.target, Widget)
            assert context.target.identifier == members[member_index].widget
            assert context.group_member is not None
            assert context.group_member.target_address == members[member_index].address
            assert context.group_member.member_rank == members[member_index].rank
            assert context.group_member.selection_address == selection.address
            assert context.view_id == "main"
            assert context.scope_id == "group-scope"
            assert context.args == {"value": 7}

        query_result = groups.invoke_command("#first", "group.run", {"value": 8})
        assert_all_applied(query_result, 1)
        assert len(received) == 3
        assert received[-1].group_member is not None
        assert received[-1].group_member.selection_address is None
        assert received[-1].group_member.member_rank == members[0].rank


def test_command_invocation_preflights_the_whole_request() -> None:
    clock = VirtualClock()
    application = Application("fleet", clock)
    commands = CommandRegistry(EventEmitter(application.next_sequence, clock, "fleet"))
    assert commands.register_command(
        "group.run",
        "Run group action",
        (ArgField("value", ArgKind.INTEGER, required=True),),
    )
    handler_calls = 0

    def handler(_context: CommandContext) -> CommandResult:
        nonlocal handler_calls
        handler_calls += 1
        return CommandResult.completed()

    commands.add_handler(
        "group.run",
        HandlerTier.APPLICATION,
        "",
        None,
        handler,
    )
    events: list[Event] = []
    commands.set_event_sink(events.append)

    index = TagIndex()
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            tag_index=index,
            command_registry=commands,
        )
    )
    tree.mount_root(make_batch_widget("root"))
    groups = GroupOperations(tree)

    with pytest.raises(GroupOperationError, match="tag.group.command"):
        groups.invoke_command("batch", "group.run", {"value": "invalid"})
    with pytest.raises(GroupOperationError, match="tag.group.command"):
        groups.invoke_command("batch", "unknown.command")
    with pytest.raises(GroupOperationError, match="tag.group.command_name"):
        groups.invoke_command("batch", "", {"value": 1})
    assert handler_calls == 0
    assert events == []

    without_commands = Harness()
    with pytest.raises(GroupOperationError, match="tag.group.command_registry"):
        without_commands.groups.invoke_command("prod", "group.run", {"value": 1})


def test_provider_refresh_uses_bindings_lifecycle_and_failure_isolation() -> None:
    clock = VirtualClock()
    application = Application("fleet", clock)
    providers = ProviderManager(application)
    models = ModelRegistry(application)
    models.add(ObjectModel("shared-source", {"value": 0}))
    binding_widgets = WidgetBindingRegistry()
    bindings = BindingEngine(
        application,
        BindingContext(providers, models, binding_widgets),
        TransformRegistry.with_builtins(),
    )
    good_polls = 0
    failed_polls = 0

    def good_poll() -> PollResult:
        nonlocal good_polls
        good_polls += 1
        return PollResult.good(good_polls)

    def failed_poll() -> PollResult:
        nonlocal failed_polls
        failed_polls += 1
        return PollResult.failure("refresh fault")

    good_provider = CallableProvider(
        ProviderConfig(
            "good",
            run_on_start=False,
            initial_delay_ms=60_000,
            jitter=0.0,
        ),
        good_poll,
    )
    failed_provider = CallableProvider(
        ProviderConfig(
            "fault",
            run_on_start=False,
            initial_delay_ms=60_000,
            jitter=0.0,
        ),
        failed_poll,
    )
    providers.add(good_provider)
    providers.add(failed_provider)
    providers.add(TimerProvider(ProviderConfig("push", interval_ms=1_000)))

    index = TagIndex()
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            tag_index=index,
            binding_engine=bindings,
            provider_manager=providers,
            address_prefix="avui://app/fleet/view/main/widget/",
        )
    )
    root = make_widget("root")
    for identifier in ("first", "shared", "failed", "push", "unbound"):
        target = NumericPropertyWidget(identifier, 100)
        root.add_child(target)
        binding_widgets.register_widget(identifier, target)
        binding_widgets.expose(
            identifier,
            "setting",
            make_property_adapter(target.setting),
        )
    tree.mount_root(root)

    def bind(identifier: str, provider_id: str, widget_id: str) -> None:
        bindings.add(
            BindingDeclaration(
                identifier,
                f"provider:{provider_id}",
                f"widget:{widget_id}.setting",
            )
        )

    bind("good-first", "good", "first")
    bindings.add(
        BindingDeclaration(
            "good-shared-model",
            "provider:good",
            "model:shared-source.value",
            type="int",
        )
    )
    bindings.add(
        BindingDeclaration(
            "model-shared",
            "model:shared-source.value",
            "widget:shared.setting",
        )
    )
    bind("fault-failed", "fault", "failed")
    bind("push-push", "push", "push")
    groups = GroupOperations(tree)

    result = groups.refresh_providers("batch")

    assert (result.requested, result.applied, result.skipped, result.failed) == (
        5,
        3,
        1,
        1,
    )
    assert result.fully_accounted
    assert result.records[0].status is GroupTargetStatus.APPLIED
    assert result.records[1].status is GroupTargetStatus.APPLIED
    assert result.records[2].status is GroupTargetStatus.APPLIED
    assert result.records[3].code == "tag.group.provider_refresh_failed"
    assert result.records[4].code == "tag.group.provider_missing"
    assert wait_until(
        application,
        lambda: (
            good_provider.callable_counters.completed == 1
            and failed_provider.callable_counters.completed == 1
        ),
    )
    assert good_polls == 1
    assert failed_polls == 1

    providers.stop("good")
    providers.stop("fault")
    with SelectionManager(application, index, widget_address) as selections:
        selection_result = groups.refresh_providers(
            selections.freeze("refresh", "batch")
        )
    assert (selection_result.requested, selection_result.applied) == (5, 3)
    assert (selection_result.skipped, selection_result.failed) == (1, 1)
    assert selection_result.fully_accounted
    assert wait_until(
        application,
        lambda: (
            good_provider.callable_counters.completed == 2
            and failed_provider.callable_counters.completed == 2
        ),
    )
    assert good_polls == 2
    assert failed_polls == 2
    assert good_provider.counters.restarts == 1
    assert failed_provider.counters.restarts == 1
    bindings.close()


def test_provider_refresh_requires_runtime_services() -> None:
    harness = Harness()

    with pytest.raises(GroupOperationError, match="tag.group.provider_services"):
        harness.groups.refresh_providers("prod")


def test_provider_refresh_aggregates_statuses_and_contains_exceptions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = Application("fleet", VirtualClock())
    providers = ProviderManager(application)
    provider_ids = ("accept", "boom", "fail", "skip")
    for provider_id in provider_ids:
        providers.add(StaticProvider(ProviderConfig(provider_id), provider_id))
    binding_widgets = WidgetBindingRegistry()
    bindings = BindingEngine(
        application,
        BindingContext(providers, ModelRegistry(application), binding_widgets),
    )
    index = TagIndex()
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            tag_index=index,
            binding_engine=bindings,
            provider_manager=providers,
        )
    )
    root = make_widget("root")
    for identifier in ("mixed", "skipped", "failed", "exception"):
        target = NumericPropertyWidget(identifier, 100)
        root.add_child(target)
        binding_widgets.register_widget(identifier, target)
        binding_widgets.expose(
            identifier,
            "setting",
            make_property_adapter(target.setting),
        )
    tree.mount_root(root)

    def bind(identifier: str, provider_id: str, widget_id: str) -> None:
        bindings.add(
            BindingDeclaration(
                identifier,
                f"provider:{provider_id}",
                f"widget:{widget_id}.setting",
            )
        )

    bind("mixed-accept", "accept", "mixed")
    bind("mixed-skip", "skip", "mixed")
    bind("only-skip", "skip", "skipped")
    bind("failed-accept", "accept", "failed")
    bind("failed-fail", "fail", "failed")
    bind("exception-boom", "boom", "exception")
    calls: list[str] = []

    def request_refresh(provider_id: str) -> ProviderRefreshResult:
        calls.append(provider_id)
        if provider_id == "accept":
            return ProviderRefreshResult.accepted("accepted")
        if provider_id == "skip":
            return ProviderRefreshResult.skipped("already running")
        if provider_id == "fail":
            return ProviderRefreshResult.failed("failed")
        raise RuntimeError("refresh exception")

    monkeypatch.setattr(providers, "request_refresh", request_refresh)

    result = GroupOperations(tree).refresh_providers("batch")

    assert (result.requested, result.applied, result.skipped, result.failed) == (
        4,
        1,
        1,
        2,
    )
    assert result.fully_accounted
    assert result.records[0].status is GroupTargetStatus.APPLIED
    assert result.records[1].code == "tag.group.provider_refresh_skipped"
    assert result.records[2].code == "tag.group.provider_refresh_failed"
    assert result.records[3].code == "tag.group.provider_refresh_failed"
    assert "boom: refresh exception" in result.records[3].message
    assert calls == ["accept", "skip", "fail", "boom"]
    bindings.close()


@pytest.mark.parametrize(
    ("operation", "match"),
    [
        (lambda groups: groups.show("table.*@prod"), "tag.group.query"),
        (
            lambda groups: groups.set_visibility("prod", object()),
            "tag.group.invalid_visibility",
        ),
        (
            lambda groups: groups.set_enablement("prod", object()),
            "tag.group.invalid_enablement",
        ),
        (
            lambda groups: groups.set_property("prod", "", 1),
            "tag.group.property_name",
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


# --- Table 9.8 export-models and snapshot-selected-state rows (AVUI-TAG-023) ---


def _export_table(
    identifier: str, tags: tuple[str, ...], rows: dict[str, str]
) -> Table:
    model = TableModel(
        f"{identifier}-model",
        "id",
        (
            ColumnMeta("id", "string", "fixed(4)"),
            ColumnMeta("name", "string", "fixed(8)"),
        ),
        buffer_capacity=16,
    )
    outcome = model.apply_merge(
        [{"id": key, "name": value} for key, value in rows.items()],
        MergePolicy.REPLACE,
    )
    assert outcome.ok
    table = Table(WidgetConfig(identifier, type_name="Table"), model)
    for tag in tags:
        table.assign_tag(tag, Provenance.CODE)
    return table


class ExportHarness:
    """A group-operations tree whose tagged members are export-capable Tables."""

    def __init__(self) -> None:
        self.sequence = 0
        self.queue = RuntimeQueue()
        self.index = TagIndex()
        self.audit = AuditLog()
        self.clock = VirtualClock()

        def next_sequence() -> int:
            self.sequence += 1
            return self.sequence

        self.emitter = EventEmitter(next_sequence, self.clock, "group-export-test")
        self.commands = CommandRegistry(self.emitter)
        self.tree = WidgetTree(
            WidgetTreeConfig(
                self.queue,
                tag_index=self.index,
                command_registry=self.commands,
                export_service=ExportService(),
                operator_audit=self.audit,
                address_prefix="avui://app/fleet/view/main/widget/",
            )
        )
        self.groups = GroupOperations(self.tree)
        root = make_widget("root")
        self.first = root.add_child(
            _export_table("first", ("export", "solo"), {"a": "alpha", "b": "beta"})
        )
        self.second = root.add_child(
            _export_table("second", ("export",), {"c": "gamma"})
        )
        self.plain = root.add_child(make_widget("plain", production=True))
        self.tree.mount_root(root)
        self.queue.drain()


def drain_until(
    queue: RuntimeQueue,
    predicate: Callable[[], bool],
    timeout: float = 15.0,
) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        processed = queue.drain(4096)
        if predicate():
            return True
        if not processed:
            time.sleep(0.001)
    queue.drain(4096)
    return predicate()


def export_audits(harness: ExportHarness) -> list[object]:
    return [record for record in harness.audit.records if record.event == "data.export"]


def test_group_export_admits_members_shares_trace_and_completes(
    tmp_path: Path,
) -> None:
    harness = ExportHarness()
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    request = ExportRequest(
        ExportFormat.JSON, tmp_path / "unused.json", ExportScope.ALL
    )

    result = harness.groups.export_models(
        "export",
        request,
        {"first": first, "second": second},
        trace_id="trace-group-1",
    )

    assert result.requested == result.applied == 2
    assert result.skipped == result.failed == 0
    assert result.fully_accounted
    assert all(record.code == "tag.group.export_started" for record in result.records)
    assert drain_until(harness.queue, lambda: len(export_audits(harness)) == 2)
    audits = export_audits(harness)
    assert {record.target for record in audits} == {
        harness.first.address,
        harness.second.address,
    }
    assert {record.trace_id for record in audits} == {"trace-group-1"}
    assert all(record.status == "succeeded" for record in audits)
    first_records = json.loads(first.read_text(encoding="utf-8"))
    assert first_records == [{"id": "a", "name": "alpha"}, {"id": "b", "name": "beta"}]
    second_records = json.loads(second.read_text(encoding="utf-8"))
    assert second_records == [{"id": "c", "name": "gamma"}]


def test_group_export_without_force_never_silently_overwrites(tmp_path: Path) -> None:
    harness = ExportHarness()
    destination = tmp_path / "single.json"
    request = ExportRequest(ExportFormat.JSON, destination, ExportScope.ALL)

    first = harness.groups.export_models("solo", request)
    assert first.applied == 1
    assert drain_until(harness.queue, lambda: len(export_audits(harness)) == 1)
    original = destination.read_text(encoding="utf-8")

    second = harness.groups.export_models("solo", request)
    assert second.applied == 1
    assert drain_until(harness.queue, lambda: len(export_audits(harness)) == 2)
    assert export_audits(harness)[-1].status == "failed"
    assert destination.read_text(encoding="utf-8") == original

    forced = harness.groups.export_models(
        "solo",
        ExportRequest(ExportFormat.JSON, destination, ExportScope.ALL, True),
    )
    assert forced.applied == 1
    assert drain_until(harness.queue, lambda: len(export_audits(harness)) == 3)
    assert export_audits(harness)[-1].status == "succeeded"
    assert destination.read_text(encoding="utf-8") == original


def test_group_export_multi_member_destination_rules_are_request_wide(
    tmp_path: Path,
) -> None:
    harness = ExportHarness()
    request = ExportRequest(
        ExportFormat.JSON, tmp_path / "unused.json", ExportScope.ALL
    )

    with pytest.raises(GroupOperationError, match="tag.group.export_destinations"):
        harness.groups.export_models("export", request)
    with pytest.raises(GroupOperationError, match="tag.group.export_destinations"):
        harness.groups.export_models("export", request, {"first": tmp_path / "a.json"})
    with pytest.raises(GroupOperationError, match="tag.group.export_destinations"):
        harness.groups.export_models(
            "export",
            request,
            {
                "first": tmp_path / "a.json",
                "second": tmp_path / "b.json",
                "stranger": tmp_path / "c.json",
            },
        )
    with pytest.raises(GroupOperationError, match="tag.group.export_destinations"):
        harness.groups.export_models(
            "export",
            request,
            {"first": tmp_path / "same.json", "second": tmp_path / "same.json"},
        )
    with pytest.raises(GroupOperationError, match="tag.group.export_destination"):
        harness.groups.export_models(
            "export",
            request,
            {"first": tmp_path / "a.json", "second": tmp_path / "bad\x00.json"},
        )
    assert export_audits(harness) == []
    assert list(tmp_path.iterdir()) == []

    unexportable = harness.groups.export_models("prod", request)
    assert unexportable.requested == 1
    assert unexportable.applied == 0
    assert unexportable.records[0].status is GroupTargetStatus.SKIPPED
    assert unexportable.records[0].code == "tag.group.export_unavailable"


def test_group_export_preflights_request_shape(tmp_path: Path) -> None:
    harness = ExportHarness()
    request = ExportRequest(
        ExportFormat.JSON, tmp_path / "unused.json", ExportScope.ALL
    )
    with pytest.raises(GroupOperationError, match="tag.group.export_request"):
        harness.groups.export_models("solo", object())  # type: ignore[arg-type]
    with pytest.raises(GroupOperationError, match="tag.group.export_presentation"):
        harness.groups.export_models(
            "solo",
            ExportRequest(
                ExportFormat.JSON,
                tmp_path / "with-presentation.json",
                ExportScope.ALL,
                presentation=harness.first.address,
            ),
        )
    for bad_trace in ("", "tr\x00ace", "x" * 257, 7):
        with pytest.raises(GroupOperationError, match="tag.group.export_trace"):
            harness.groups.export_models(
                "solo",
                request,
                trace_id=bad_trace,  # type: ignore[arg-type]
            )
    assert export_audits(harness) == []


def test_group_export_requires_a_command_registry(tmp_path: Path) -> None:
    tree = WidgetTree(WidgetTreeConfig(RuntimeQueue()))
    groups = GroupOperations(tree)
    request = ExportRequest(
        ExportFormat.JSON, tmp_path / "unused.json", ExportScope.ALL
    )
    with pytest.raises(GroupOperationError, match="tag.group.command_registry"):
        groups.export_models("prod", request)


class SnapshotHarness:
    """A group-operations tree with declared persistence-field members."""

    def __init__(self) -> None:
        self.queue = RuntimeQueue()
        self.index = TagIndex()
        self.tree = WidgetTree(
            WidgetTreeConfig(
                self.queue,
                tag_index=self.index,
                address_prefix="avui://app/fleet/view/main/widget/",
            )
        )
        self.groups = GroupOperations(self.tree)
        root = make_widget("root")
        self.first = make_widget("first", production=True)
        self.first.assign_tag("drafty", Provenance.CODE)
        self.second = make_widget("second", production=True)
        self.second.assign_tag("clean", Provenance.CODE)
        self.second.assign_tag("mixed-op", Provenance.CODE)
        self.third = make_widget("third", production=True)
        self.third.assign_tag("mixed-op", Provenance.CODE)
        self.bare = make_widget("bare", production=True)
        self.bare.assign_tag("bare", Provenance.CODE)
        self._add_property(self.first, "cursor", 0)
        self._add_property(self.first, "draft", "")
        self._add_property(self.second, "cursor", 0)
        self._add_property(self.third, "token", "")
        root.add_child(self.first)
        root.add_child(self.second)
        root.add_child(self.third)
        root.add_child(self.bare)
        self.tree.mount_root(root)
        self.queue.drain()
        self.first.declare_persistence_field(PersistenceField("cursor", "integer", 0))
        self.first.declare_persistence_field(
            PersistenceField("draft", "string", "", Sensitivity.SENSITIVE)
        )
        self.second.declare_persistence_field(PersistenceField("cursor", "integer", 0))
        self.third.declare_persistence_field(
            PersistenceField("token", "string", "", Sensitivity.SECRET)
        )

    @staticmethod
    def _add_property(widget: Widget, name: str, default: object) -> None:
        Property(
            widget.properties,
            name,
            PropertyDeclaration(
                type(default),
                default,
                invalidation=InvalidationClass.PAINT,
            ),
        )


def test_group_snapshot_captures_only_declared_fields_by_stable_id() -> None:
    harness = SnapshotHarness()
    harness.second.properties.find("cursor").assign_json(9)

    outcome = harness.groups.snapshot_selected_state("clean")

    assert outcome.section.schema == "avui.widgets/v1"
    assert outcome.section.version == 1
    assert dict(outcome.section.fields) == {"second": {"cursor": 9}}
    assert outcome.accounting.requested == outcome.accounting.applied == 1
    assert outcome.accounting.skipped == outcome.accounting.failed == 0
    assert outcome.accounting.fully_accounted
    assert outcome.to_json()["section"]["schema"] == "avui.widgets/v1"
    # The selector itself is never persisted; keys are resolved stable IDs.
    assert set(dict(outcome.section.fields)) == {"second"}


def test_group_snapshot_skips_members_without_declarations() -> None:
    harness = SnapshotHarness()

    outcome = harness.groups.snapshot_selected_state("bare")

    assert outcome.accounting.requested == 1
    assert outcome.accounting.applied == 0
    assert outcome.accounting.skipped == 1
    assert outcome.accounting.failed == 0
    assert outcome.accounting.records[0].code == "tag.group.snapshot_undeclared"
    assert dict(outcome.section.fields) == {}


def test_group_snapshot_isolates_secret_values_without_capture() -> None:
    harness = SnapshotHarness()
    harness.second.properties.find("cursor").assign_json(4)
    harness.third.properties.find("token").assign_json("resolved-secret")

    outcome = harness.groups.snapshot_selected_state("mixed-op")

    assert outcome.accounting.requested == 2
    assert outcome.accounting.applied == 1
    assert outcome.accounting.failed == 1
    assert outcome.accounting.records[0].code == "tag.group.applied"
    assert outcome.accounting.records[1].code == "tag.group.snapshot_secret"
    assert dict(outcome.section.fields) == {"second": {"cursor": 4}}
    assert "resolved-secret" not in repr(outcome.section.to_json())


def test_group_snapshot_sensitive_values_pass_the_supplied_redactor() -> None:
    harness = SnapshotHarness()
    harness.first.properties.find("cursor").assign_json(3)
    harness.first.properties.find("draft").assign_json("password=hunter2")

    refused = harness.groups.snapshot_selected_state("drafty")
    assert refused.accounting.records[0].code == "tag.group.snapshot_redactor"
    assert dict(refused.section.fields) == {}

    calls: list[tuple[str, str]] = []

    def keep_safe(context: CaptureContext, value: object) -> RedactionResult:
        assert isinstance(value, str)
        calls.append((context.stable_id, context.field.key))
        return RedactionResult.keep("[safe]")

    kept = harness.groups.snapshot_selected_state("drafty", redactor=keep_safe)
    assert calls == [("first", "draft")]
    assert dict(kept.section.fields) == {"first": {"cursor": 3, "draft": "[safe]"}}

    excluded = harness.groups.snapshot_selected_state(
        "drafty", redactor=lambda _context, _value: RedactionResult.exclude()
    )
    assert dict(excluded.section.fields) == {"first": {"cursor": 3}}
