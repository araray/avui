"""Group-command authority conformance (AVUI-TAG-022; file 10 §11.7).

Externally initiated group command execution derives the required scoped
grant from the command's exposure, plans per-target authorization before any
mutation, rechecks every target at its own mutation point, and records
denied/consent outcomes per member without hidden escalation. Local
initiators keep the application-authority behavior of Table 9.8.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandExposure,
    CommandRegistry,
    CommandResult,
    HandlerTier,
)
from avui.core import Enablement
from avui.focus import FocusManager
from avui.runtime import Application, EventEmitter, RuntimeQueue, VirtualClock
from avui.tags import (
    GRANT_COMMAND_INVOKE,
    GRANT_PROVIDER_EXEC,
    MAX_GROUP_COMMAND_TARGETS,
    CallableGroupAuthority,
    GroupAuthorityVerdict,
    GroupAuthorizationDecision,
    GroupOperationError,
    GroupOperations,
    GroupResult,
    GroupTargetStatus,
    LocalGroupAuthority,
    Provenance,
    ScopedGroupAuthority,
    SelectionManager,
    TagIndex,
    required_group_grant,
)
from avui.widget import Widget, WidgetConfig, WidgetTree, WidgetTreeConfig

ADDRESS_PREFIX = "avui://app/fleet/view/main/widget/"


def widget_address(node: object) -> str:
    if not isinstance(node, Widget):
        raise TypeError("authority test resolver requires a Widget")
    return node.address


class Harness:
    def __init__(self, exposure: CommandExposure | None = None) -> None:
        self.clock = VirtualClock()
        self.application = Application("fleet", self.clock)
        self.commands = CommandRegistry(
            EventEmitter(self.application.next_sequence, self.clock, "fleet")
        )
        assert self.commands.register_command(
            "group.run",
            "Run group action",
            (ArgField("value", ArgKind.INTEGER),),
            exposure if exposure is not None else CommandExposure(),
        )
        self.handler_calls: list[CommandContext] = []
        self.default_registration = self.commands.add_handler(
            "group.run",
            HandlerTier.APPLICATION,
            "",
            None,
            self._record,
        )
        self.events: list[object] = []
        self.commands.set_event_sink(self.events.append)
        self.index = TagIndex()
        self.focus = FocusManager(
            EventEmitter(self.application.next_sequence, self.clock, "fleet")
        )
        self.tree = WidgetTree(
            WidgetTreeConfig(
                RuntimeQueue(),
                tag_index=self.index,
                command_registry=self.commands,
                focus_manager=self.focus,
                address_prefix=ADDRESS_PREFIX,
            )
        )
        self.groups = GroupOperations(self.tree)
        self.root = Widget(WidgetConfig("root", type_name="Button"))
        self.mounted = False

    def _record(self, context: CommandContext) -> CommandResult:
        self.handler_calls.append(context)
        return CommandResult.completed()

    def replace_handler(self, handler: Callable[[CommandContext], CommandResult]) -> None:
        assert self.commands.remove_handler(self.default_registration)
        self.commands.add_handler(
            "group.run", HandlerTier.APPLICATION, "", None, handler
        )

    def add_member(self, identifier: str) -> Widget:
        widget = Widget(WidgetConfig(identifier, type_name="Button"))
        widget.assign_tag("batch", Provenance.CODE)
        self.root.add_child(widget)
        return widget

    def mount(self) -> None:
        self.tree.mount_root(self.root)
        self.mounted = True


def assert_fully_accounted(result: GroupResult) -> None:
    assert result.fully_accounted


def test_scoped_qualifier_allows_and_denies_members_in_document_order() -> None:
    harness = Harness(CommandExposure.safe())
    first = harness.add_member("first")
    second = harness.add_member("second")
    harness.mount()
    authority = ScopedGroupAuthority("agent-1", {GRANT_COMMAND_INVOKE: first.address})

    result = harness.groups.invoke_command(
        "*@batch", "group.run", {"value": 1}, authority
    )

    assert (result.requested, result.applied, result.skipped, result.failed) == (
        2,
        1,
        0,
        1,
    )
    assert_fully_accounted(result)
    assert result.records[0].status is GroupTargetStatus.APPLIED
    assert result.records[0].address == first.address
    assert result.records[1].status is GroupTargetStatus.FAILED
    assert result.records[1].code == "tag.group.capability_denied"
    assert result.records[1].address == second.address
    assert [context.target.identifier for context in harness.handler_calls] == [
        "first"
    ]
    assert harness.handler_calls[0].group_member is not None
    assert harness.handler_calls[0].group_member.member_rank == 1
    assert second.identifier == "second"


def test_universal_qualifier_executes_every_member() -> None:
    harness = Harness(CommandExposure.safe())
    harness.add_member("first")
    harness.add_member("second")
    harness.mount()
    authority = ScopedGroupAuthority(
        "agent-1", {GRANT_COMMAND_INVOKE: "avui://app/fleet/view/main/*"}
    )

    result = harness.groups.invoke_command(
        "*@batch", "group.run", {"value": 2}, authority
    )

    assert (result.applied, result.failed) == (2, 0)
    assert_fully_accounted(result)
    assert len(harness.handler_calls) == 2


def test_locally_exposed_command_rejects_external_request_before_execution() -> None:
    harness = Harness()
    harness.add_member("first")
    harness.mount()
    authority = ScopedGroupAuthority("agent-1", {GRANT_COMMAND_INVOKE: "*"})

    with pytest.raises(GroupOperationError, match="tag.group.exposure"):
        harness.groups.invoke_command("*@batch", "group.run", {"value": 1}, authority)

    assert harness.handler_calls == []
    assert harness.events == []


def test_local_initiators_keep_application_authority() -> None:
    harness = Harness()
    harness.add_member("first")
    harness.mount()

    default_result = harness.groups.invoke_command("*@batch", "group.run", {})
    explicit_result = harness.groups.invoke_command(
        "*@batch", "group.run", {}, LocalGroupAuthority()
    )

    assert default_result.applied == explicit_result.applied == 1
    assert_fully_accounted(default_result)
    assert_fully_accounted(explicit_result)
    assert all(
        record.code == "tag.group.applied" for record in explicit_result.records
    )
    assert len(harness.handler_calls) == 2


def test_provider_exposure_derives_the_provider_exec_grant() -> None:
    harness = Harness(CommandExposure.provider("fleet-provider"))
    harness.add_member("first")
    harness.mount()

    assert (
        required_group_grant(harness.commands, "group.run") == GRANT_PROVIDER_EXEC
    )
    invoke_only = ScopedGroupAuthority("agent-1", {GRANT_COMMAND_INVOKE: "*"})
    denied = harness.groups.invoke_command("#first", "group.run", {}, invoke_only)
    assert denied.records[0].code == "tag.group.capability_denied"
    assert harness.handler_calls == []

    provider_granted = ScopedGroupAuthority("agent-2", {GRANT_PROVIDER_EXEC: "*"})
    allowed = harness.groups.invoke_command(
        "#first", "group.run", {}, provider_granted
    )
    assert allowed.records[0].status is GroupTargetStatus.APPLIED
    assert len(harness.handler_calls) == 1


def test_consent_required_members_are_recorded_and_never_execute() -> None:
    harness = Harness(CommandExposure.safe())
    harness.add_member("first")
    harness.add_member("second")
    harness.mount()
    authority = ScopedGroupAuthority(
        "agent-1",
        {GRANT_COMMAND_INVOKE: "*"},
        consent_grants={GRANT_COMMAND_INVOKE},
    )

    result = harness.groups.invoke_command(
        "*@batch", "group.run", {"value": 3}, authority
    )

    assert (result.applied, result.failed) == (0, 2)
    assert_fully_accounted(result)
    assert all(
        record.code == "tag.group.consent_required" for record in result.records
    )
    assert harness.handler_calls == []
    assert harness.events == []


def test_revocation_between_plan_and_mutation_denies_later_targets() -> None:
    harness = Harness(CommandExposure.safe())
    first = harness.add_member("first")
    second = harness.add_member("second")
    harness.mount()
    authority = ScopedGroupAuthority("agent-1", {GRANT_COMMAND_INVOKE: "*"})

    def revoking_handler(context: CommandContext) -> CommandResult:
        harness.handler_calls.append(context)
        authority.revoke_all()
        return CommandResult.completed()

    harness.replace_handler(revoking_handler)

    result = harness.groups.invoke_command(
        "*@batch", "group.run", {"value": 4}, authority
    )

    assert (result.applied, result.failed) == (1, 1)
    assert_fully_accounted(result)
    assert result.records[0].status is GroupTargetStatus.APPLIED
    assert result.records[0].address == first.address
    assert result.records[1].code == "tag.group.capability_denied"
    assert result.records[1].address == second.address
    assert "revoked" in result.records[1].message


def test_mid_batch_widening_never_resurrects_a_denied_plan() -> None:
    harness = Harness(CommandExposure.safe())
    first = harness.add_member("first")
    second = harness.add_member("second")
    harness.mount()
    # The plan denies "second": the grant pattern covers only "first".
    authority = ScopedGroupAuthority(
        "agent-1", {GRANT_COMMAND_INVOKE: first.address}
    )

    def widening_handler(context: CommandContext) -> CommandResult:
        harness.handler_calls.append(context)
        authority.grant(GRANT_COMMAND_INVOKE, "*")
        return CommandResult.completed()

    harness.replace_handler(widening_handler)

    result = harness.groups.invoke_command(
        "*@batch", "group.run", {"value": 5}, authority
    )

    assert (result.applied, result.failed) == (1, 1)
    assert_fully_accounted(result)
    assert result.records[0].status is GroupTargetStatus.APPLIED
    assert result.records[1].code == "tag.group.capability_denied"
    assert result.records[1].address == second.address


def test_grant_qualifier_scopes_members_by_view_visibility() -> None:
    from avui.runtime import Scope, ScopeKind

    harness = Harness(CommandExposure.safe())
    harness.add_member("main-member")
    harness.mount()
    other_root = Widget(WidgetConfig("other-root", type_name="Button"))
    other_member = Widget(WidgetConfig("other-member", type_name="Button"))
    other_member.assign_tag("batch", Provenance.CODE)
    other_root.add_child(other_member)
    harness.tree.mount_view_root(
        other_root,
        Scope(ScopeKind.VIEW, "other"),
        "avui://app/fleet/view/other/widget/",
        active=False,
    )
    authority = ScopedGroupAuthority(
        "agent-1",
        # The grant is scoped to the main view; members of other views are
        # out of scope for this session (file 10 §11.7.1 address patterns).
        {GRANT_COMMAND_INVOKE: "avui://app/fleet/view/main/*"},
    )

    result = harness.groups.invoke_command(
        "*@batch", "group.run", {"value": 8}, authority
    )

    assert (result.requested, result.applied, result.skipped, result.failed) == (
        2,
        1,
        0,
        1,
    )
    assert_fully_accounted(result)
    assert result.records[0].status is GroupTargetStatus.APPLIED
    assert result.records[0].address == (
        "avui://app/fleet/view/main/widget/main-member"
    )
    assert result.records[1].status is GroupTargetStatus.FAILED
    assert result.records[1].code == "tag.group.capability_denied"
    assert result.records[1].address == (
        "avui://app/fleet/view/other/widget/other-member"
    )
    assert [context.target.identifier for context in harness.handler_calls] == [
        "main-member"
    ]


def test_disappearing_member_is_skipped_under_external_authority() -> None:
    harness = Harness(CommandExposure.safe())
    harness.add_member("first")
    harness.add_member("second")
    harness.mount()
    authority = ScopedGroupAuthority("agent-1", {GRANT_COMMAND_INVOKE: "*"})

    with SelectionManager(harness.application, harness.index, widget_address) as selections:
        selection = selections.freeze("batch", "*@batch")
        detached_address = selection.members[0].address
        harness.tree.unmount("first")

        result = harness.groups.invoke_command(
            selection, "group.run", {}, authority
        )

    assert (result.applied, result.skipped, result.failed) == (1, 1, 0)
    assert_fully_accounted(result)
    assert result.records[0].code == "tag.group.target_unmounted"
    assert result.records[0].address == detached_address
    assert [context.target.identifier for context in harness.handler_calls] == [
        "second"
    ]


def test_hostile_handler_faults_stay_isolated_per_member() -> None:
    harness = Harness(CommandExposure.safe())
    harness.add_member("first")
    harness.add_member("second")
    harness.mount()
    authority = ScopedGroupAuthority("agent-1", {GRANT_COMMAND_INVOKE: "*"})

    def hostile_handler(context: CommandContext) -> CommandResult:
        harness.handler_calls.append(context)
        raise RuntimeError("injected command fault")

    harness.replace_handler(hostile_handler)

    result = harness.groups.invoke_command("*@batch", "group.run", {}, authority)

    assert (result.applied, result.failed) == (0, 2)
    assert_fully_accounted(result)
    assert all(
        record.status is GroupTargetStatus.FAILED for record in result.records
    )
    # The registry contains handler exceptions as structured command
    # failures; the group result stays fully accounted and both members
    # were attempted.
    assert all(
        record.code == "tag.group.command_failed" for record in result.records
    )
    assert all(
        "injected command fault" in record.message for record in result.records
    )


def test_heterogeneous_enablement_keeps_per_target_semantics() -> None:
    harness = Harness(CommandExposure.safe())
    enabled = harness.add_member("enabled")
    disabled = harness.add_member("disabled")
    disabled.set_enablement(Enablement.DISABLED)
    harness.mount()
    authority = ScopedGroupAuthority("agent-1", {GRANT_COMMAND_INVOKE: "*"})
    assert harness.commands.remove_handler(harness.default_registration)
    harness.commands.add_handler(
        "group.run",
        HandlerTier.WIDGET_LOCAL,
        "enabled",
        None,
        harness._record,
    )
    harness.commands.add_handler(
        "group.run",
        HandlerTier.WIDGET_LOCAL,
        "disabled",
        lambda _context: False,
        lambda _context: CommandResult.completed(),
        lambda _context: "member is disabled",
    )

    result = harness.groups.invoke_command("*@batch", "group.run", {}, authority)

    assert (result.requested, result.applied, result.skipped, result.failed) == (
        2,
        1,
        1,
        0,
    )
    assert_fully_accounted(result)
    assert result.records[0].status is GroupTargetStatus.APPLIED
    assert result.records[0].address == enabled.address
    assert result.records[1].code == "tag.group.command_disabled"
    assert result.records[1].status is GroupTargetStatus.SKIPPED
    assert len(harness.handler_calls) == 1


def test_bounded_group_size_rejects_the_request_before_any_mutation() -> None:
    harness = Harness(CommandExposure.safe())
    for index in range(MAX_GROUP_COMMAND_TARGETS + 1):
        harness.add_member(f"w{index}")
    harness.mount()
    authority = ScopedGroupAuthority("agent-1", {GRANT_COMMAND_INVOKE: "*"})

    with pytest.raises(GroupOperationError, match="tag.group.size"):
        harness.groups.invoke_command("*@batch", "group.run", {}, authority)

    assert harness.handler_calls == []
    assert harness.events == []

    exactly_bounded = Harness(CommandExposure.safe())
    for index in range(MAX_GROUP_COMMAND_TARGETS):
        exactly_bounded.add_member(f"w{index}")
    exactly_bounded.mount()
    bounded_authority = ScopedGroupAuthority(
        "agent-1", {GRANT_COMMAND_INVOKE: "*"}
    )
    result = exactly_bounded.groups.invoke_command(
        "*@batch", "group.run", {}, bounded_authority
    )
    assert result.applied == MAX_GROUP_COMMAND_TARGETS
    assert_fully_accounted(result)


def test_external_result_schema_matches_the_local_shape() -> None:
    harness = Harness(CommandExposure.safe())
    harness.add_member("first")
    harness.mount()
    authority = ScopedGroupAuthority("agent-1", {GRANT_COMMAND_INVOKE: "*"})

    local = harness.groups.invoke_command("#first", "group.run", {}).to_json()
    external = harness.groups.invoke_command(
        "#first", "group.run", {}, authority
    ).to_json()

    assert set(local) == set(external) == {
        "applied",
        "failed",
        "records",
        "requested",
        "skipped",
    }
    assert set(local["records"][0]) == set(external["records"][0]) == {
        "address",
        "code",
        "message",
        "status",
    }
    assert external["records"][0]["status"] == "applied"


def test_scoped_authority_matching_revocation_and_validation() -> None:
    with pytest.raises(GroupOperationError, match="tag.group.authority"):
        ScopedGroupAuthority("internal", {GRANT_COMMAND_INVOKE: "*"})
    with pytest.raises(GroupOperationError, match="tag.group.authority"):
        ScopedGroupAuthority("", {GRANT_COMMAND_INVOKE: "*"})
    with pytest.raises(GroupOperationError, match="tag.group.authority"):
        ScopedGroupAuthority("agent-1", {"command.invoke": ""})
    with pytest.raises(GroupOperationError, match="tag.group.authority"):
        ScopedGroupAuthority("agent-1", {"command.invoke": "bad\x00pattern"})
    with pytest.raises(GroupOperationError, match="tag.group.authority"):
        ScopedGroupAuthority("agent-1", {"command.invoke": "*"}, "not-a-collection")
    with pytest.raises(GroupOperationError, match="tag.group.authority"):
        GroupAuthorizationDecision("not-a-verdict")  # type: ignore[arg-type]

    authority = ScopedGroupAuthority(
        "agent-1", {GRANT_COMMAND_INVOKE: "avui://app/fleet/*"}
    )
    assert (
        authority.authorize(
            GRANT_COMMAND_INVOKE, "avui://app/fleet/view/main/widget/first"
        ).verdict
        is GroupAuthorityVerdict.GRANTED
    )
    denied = authority.authorize(GRANT_COMMAND_INVOKE, "avui://app/other/widget/x")
    assert denied.verdict is GroupAuthorityVerdict.DENIED
    assert denied.reason
    # Deny-by-default for grants the session does not hold.
    assert (
        authority.authorize("fs.write", "avui://app/fleet/widget/first").verdict
        is GroupAuthorityVerdict.DENIED
    )

    # Grants are independently revocable.
    assert authority.revoke("provider.exec") is False
    assert authority.revoke(GRANT_COMMAND_INVOKE) is True
    assert (
        authority.authorize(
            GRANT_COMMAND_INVOKE, "avui://app/fleet/widget/first"
        ).verdict
        is GroupAuthorityVerdict.DENIED
    )
    assert authority.grant(GRANT_COMMAND_INVOKE, "*") is True
    assert (
        authority.authorize(GRANT_COMMAND_INVOKE, "anywhere").verdict
        is GroupAuthorityVerdict.GRANTED
    )
    authority.revoke_all()
    assert (
        authority.authorize(GRANT_COMMAND_INVOKE, "anywhere").verdict
        is GroupAuthorityVerdict.DENIED
    )
    # Revocation is terminal for this session authority object.
    assert authority.grant(GRANT_COMMAND_INVOKE, "*") is False

    consent = ScopedGroupAuthority(
        "agent-2", {GRANT_COMMAND_INVOKE: "*"}, consent_grants={GRANT_COMMAND_INVOKE}
    )
    decision = consent.authorize(GRANT_COMMAND_INVOKE, "target")
    assert decision.verdict is GroupAuthorityVerdict.CONSENT_REQUIRED
    assert decision.reason


def test_callable_authority_adapts_and_validates() -> None:
    decisions = [GroupAuthorizationDecision.granted()]
    seen: list[tuple[str, str]] = []

    def check(grant: str, address: str) -> GroupAuthorizationDecision:
        seen.append((grant, address))
        if decisions:
            return decisions.pop()
        return GroupAuthorizationDecision.denied("plan exhausted")

    authority = CallableGroupAuthority(check)

    with pytest.raises(GroupOperationError, match="tag.group.authority"):
        CallableGroupAuthority("not-callable")  # type: ignore[arg-type]

    first = authority.authorize(GRANT_COMMAND_INVOKE, "address")
    assert first.verdict is GroupAuthorityVerdict.GRANTED
    second = authority.authorize(GRANT_COMMAND_INVOKE, "address")
    assert second.verdict is GroupAuthorityVerdict.DENIED
    assert seen == [
        (GRANT_COMMAND_INVOKE, "address"),
        (GRANT_COMMAND_INVOKE, "address"),
    ]

    def returning_junk(_grant: str, _address: str) -> object:
        return "granted"

    with pytest.raises(GroupOperationError, match="tag.group.authority"):
        CallableGroupAuthority(returning_junk).authorize("g", "a")  # type: ignore[arg-type]


def test_derivation_rejects_unknown_commands_and_empty_names() -> None:
    harness = Harness(CommandExposure.safe())
    with pytest.raises(GroupOperationError, match="tag.group.command_name"):
        required_group_grant(harness.commands, "")
    with pytest.raises(GroupOperationError, match="tag.group.command"):
        required_group_grant(harness.commands, "missing.command")
