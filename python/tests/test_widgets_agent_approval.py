"""Agent approval presentation and interaction conformance."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from avui.commands import CommandContext, CommandRegistry, CommandStatus
from avui.control import (
    ApprovalOrigin,
    ApprovalOriginKind,
    ApprovalRegistry,
    ApprovalRequest,
    ApprovalRisk,
    ApprovalScope,
    ApprovalState,
    ApprovalVerdict,
    RememberedPolicyRegistry,
)
from avui.core import Point, Rect, Size, Visibility
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig, TrapState
from avui.runtime import EventEmitter, RuntimeQueue, Scheduler, VirtualClock
from avui.render import Canvas, Painter
from avui.widget import WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import (
    AgentApproval,
    ApprovalPreview,
    ApprovalPreviewKind,
    ApprovalPreviewService,
    Button,
    Dialog,
    Stack,
)


class PreviewStore(ApprovalPreviewService):
    def __init__(self) -> None:
        self.previews: dict[str, ApprovalPreview] = {}
        self.resolutions: list[str] = []

    def resolve(self, canonical_reference: str) -> ApprovalPreview | None:
        self.resolutions.append(canonical_reference)
        return self.previews.get(canonical_reference)


@dataclass(slots=True)
class Harness:
    queue: RuntimeQueue
    clock: VirtualClock
    scheduler: Scheduler
    emitter: EventEmitter
    commands: CommandRegistry
    focus: FocusManager
    router: EventRouter
    tree: WidgetTree
    approvals: ApprovalRegistry
    previews: PreviewStore
    base: Stack
    invoker: Button
    approval: AgentApproval

    def drain(self) -> None:
        for _pass in range(10):
            self.queue.drain()

    def paint_rows(self) -> tuple[str, ...]:
        viewport = Size(100, 36)
        for root in self.tree.roots:
            root.measure(viewport)
            root.arrange(Rect(Point(), viewport))
        canvas = Canvas(viewport)
        painter = Painter(canvas, canvas.bounds)
        for root in self.tree.roots:
            root.paint(painter)
        return tuple(
            "".join(canvas.cell(Point(x, y)).grapheme for x in range(viewport.width))
            for y in range(viewport.height)
        )

    def request(
        self,
        identifier: str,
        *,
        preview: bool = True,
        timeout_ms: int = 60_000,
    ) -> None:
        self.approvals.create(
            ApprovalRequest(
                identifier,
                "filesystem.write",
                "write-file",
                "avui://app/test/view/main/widget/editor",
                {
                    "path": "/workspace/readme.md",
                    "argv": ["apply-patch", "[REDACTED]"],
                    "token": "[REDACTED]",
                },
                ApprovalOrigin(
                    ApprovalOriginKind.EXTERNAL,
                    "review-agent",
                    "1.2",
                    "stdio",
                    "mcp",
                    "local-process",
                ),
                ApprovalRisk.HIGH,
                f"trace-{identifier}",
                "Overwrite a workspace file with the proposed content",
                preview_ref=(
                    "avui://app/test/view/main/widget/proposal" if preview else ""
                ),
                data_leaving=False,
                timeout_ms=timeout_ms,
            )
        )

    def key(self, value: str) -> None:
        self.router.dispatch_input(
            self.emitter.emit("input.key.pressed", {"key": value, "repeat": False})
        )


def make_harness(*, remembered: bool = True) -> Harness:
    queue = RuntimeQueue()
    clock = VirtualClock()
    scheduler = Scheduler(clock, queue)
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "approval-widget-test")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    router.set_view_id_provider(lambda: "main")
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            scheduler=scheduler,
            command_registry=commands,
            focus_manager=focus,
            router=router,
        )
    )
    remembered_policy = RememberedPolicyRegistry(
        trusted=remembered,
        wall_time_ms=lambda: clock.now_ms,
    )
    approvals = ApprovalRegistry(
        "avui://app/test",
        scheduler,
        emitter,
        trusted=remembered,
        remembered_allowed=remembered,
        remembered_policy=remembered_policy,
    )
    previews = PreviewStore()
    previews.previews["avui://app/test/view/main/widget/proposal"] = ApprovalPreview(
        ApprovalPreviewKind.UNIFIED_DIFF,
        "README update",
        (
            "--- a/README.md\n"
            "+++ b/README.md\n"
            "@@ -1 +1 @@\n"
            "-old\n"
            "+new\n"
            "@@ -4 +4 @@\n"
            "-before\n"
            "+after\n"
        ),
    )
    tree.attach_approval_services(approvals, previews)
    base = Stack(WidgetConfig("base"))
    invoker = Button(WidgetConfig("invoke"))
    invoker.set_text("Run agent")
    approval = AgentApproval(WidgetConfig("approval"))
    base.add_child(invoker)
    base.add_child(approval)
    tree.mount_root(base)
    queue.drain()
    focus.push_scope(ScopeConfig("main", base, invoker), "test-view")
    assert focus.request_focus(invoker, "test-invoker")
    return Harness(
        queue,
        clock,
        scheduler,
        emitter,
        commands,
        focus,
        router,
        tree,
        approvals,
        previews,
        base,
        invoker,
        approval,
    )


@pytest.fixture
def harness() -> Harness:
    selected = make_harness()
    yield selected
    try:
        selected.tree.shutdown_unmount_all()
    finally:
        selected.approvals.close()


# Covers AVUI-AGT-010: the overlay states risk, capability, origin,
# redacted arguments, and the diff preview truthfully.
def test_truthful_diff_presentation_scope_details_and_accessibility(
    harness: Harness,
) -> None:
    context = CommandContext(scope_id=harness.approval.overlay_root_id)
    assert not harness.commands.is_enabled("approval.allow", context)

    harness.request("write")
    harness.drain()
    record = harness.approvals.find("write")
    assert record is not None and record.state is ApprovalState.PRESENTED
    assert harness.approval.is_open
    assert harness.focus.trap_state is TrapState.TRAPPED
    assert harness.commands.is_enabled("approval.allow", context)
    assert harness.approval.remaining_seconds == 60
    assert harness.approval.diff_view.model.total_hunks == 2
    assert harness.previews.resolutions == ["avui://app/test/view/main/widget/proposal"]

    summary = harness.approval.summary_text
    for expected in (
        "[HIGH RISK]",
        "Capability: filesystem.write",
        "Operation: write-file",
        "Data leaving this process: no",
        "Origin: external: review-agent 1.2",
        "adapter=mcp",
        "Timeout: 60s (default deny)",
        "Arguments (redacted before presentation)",
        '"[REDACTED]"',
        "Exact argv",
    ):
        assert expected in summary
    assert "secret-value" not in summary

    rendered = "\n".join(harness.paint_rows())
    assert "HIGH RISK" in rendered
    assert "Capability: filesystem.write" in rendered
    assert "Allow" in rendered
    assert "Deny" in rendered

    semantics = harness.approval.inspect()["accessibility"]
    assert semantics == {
        "role": "alertdialog",
        "name": "Approval required · high risk",
        "modal": True,
        "risk_expressed_as_text": True,
    }
    assert harness.approval.diff_view.visibility is Visibility.VISIBLE
    toggled = harness.commands.invoke(
        "widget.activate",
        {},
        CommandContext(
            target=harness.approval.details_button,
            scope_id=harness.approval.overlay_root_id,
            trace_id="pointer-details",
        ),
    )
    assert toggled.status is CommandStatus.COMPLETED
    assert not harness.approval.details_expanded
    assert harness.approval.diff_view.visibility is Visibility.COLLAPSED
    toggled = harness.commands.invoke("approval.toggle_details", {}, context)
    assert toggled.status is CommandStatus.COMPLETED
    assert harness.approval.details_expanded

    assert (
        harness.commands.invoke(
            "widget.activate",
            {},
            CommandContext(
                target=harness.approval.scope_button,
                scope_id=harness.approval.overlay_root_id,
            ),
        ).status
        is CommandStatus.COMPLETED
    )
    assert harness.approval.selected_scope is ApprovalScope.SESSION
    assert (
        harness.commands.invoke("approval.cycle_scope", {}, context).status
        is CommandStatus.COMPLETED
    )
    assert harness.approval.selected_scope is ApprovalScope.SCOPED
    assert (
        harness.commands.invoke("approval.cycle_scope", {}, context).status
        is CommandStatus.COMPLETED
    )
    assert harness.approval.selected_scope is ApprovalScope.REMEMBERED
    assert (
        harness.commands.invoke("diff.hunk.next", {}, context).status
        is CommandStatus.COMPLETED
    )
    assert harness.approval.diff_view.current_hunk_index == 1
    assert harness.approval.accept("action-row-activation")
    harness.drain()
    decided = harness.approvals.find("write")
    assert decided is not None
    assert decided.verdict is ApprovalVerdict.ALLOW
    assert decided.scope is ApprovalScope.REMEMBERED


# Covers AVUI-AGT-011: Esc denies, Enter allows, and pointer and
# keyboard activation converge on the same semantic commands.
def test_keyboard_escape_denies_and_queue_advances(harness: Harness) -> None:
    harness.request("first", preview=False)
    harness.request("second", preview=False)
    harness.drain()
    first = harness.approvals.find("first")
    second = harness.approvals.find("second")
    assert first is not None and first.state is ApprovalState.PRESENTED
    assert second is not None and second.state is ApprovalState.REQUESTED

    harness.key("Esc")
    harness.drain()
    first = harness.approvals.find("first")
    second = harness.approvals.find("second")
    assert first is not None
    assert first.state is ApprovalState.DECIDED
    assert first.verdict is ApprovalVerdict.DENY
    assert second is not None and second.state is ApprovalState.PRESENTED
    assert harness.approval.current_approval_id == "second"
    assert harness.approval.is_open

    harness.key("Enter")
    harness.drain()
    second = harness.approvals.find("second")
    assert second is not None
    assert second.state is ApprovalState.DECIDED
    assert second.verdict is ApprovalVerdict.ALLOW
    assert second.scope is ApprovalScope.ONCE
    assert not harness.approval.is_open
    assert not harness.commands.is_enabled(
        "approval.allow",
        CommandContext(scope_id=harness.approval.overlay_root_id),
    )


def test_existing_topmost_modal_defers_presentation(harness: Harness) -> None:
    blocker = Dialog(WidgetConfig("blocking-dialog"))
    blocker.set_title("Finish current decision")
    blocker.set_body("The approval must wait behind this modal.")
    blocker.set_actions([{"label": "Close", "role": "cancel"}])
    harness.tree.mount(harness.base, blocker)
    harness.drain()
    assert blocker.is_open

    harness.request("blocked", preview=False)
    harness.drain()
    record = harness.approvals.find("blocked")
    assert record is not None and record.state is ApprovalState.REQUESTED
    assert not harness.approval.is_open

    assert blocker.dismiss("test-finished")
    harness.clock.advance_ms(50)
    harness.scheduler.run_due()
    harness.drain()
    record = harness.approvals.find("blocked")
    assert record is not None and record.state is ApprovalState.PRESENTED
    assert harness.approval.is_open


def test_timeout_is_visible_then_dismisses_and_restores_focus(
    harness: Harness,
) -> None:
    harness.request("deadline", preview=False, timeout_ms=1_000)
    harness.drain()
    assert harness.approval.remaining_seconds == 1
    assert harness.approval.is_open

    harness.clock.advance_ms(1_000)
    harness.scheduler.run_due()
    harness.drain()
    record = harness.approvals.find("deadline")
    assert record is not None
    assert record.state is ApprovalState.TIMED_OUT
    assert record.verdict is ApprovalVerdict.DENY
    assert not harness.approval.is_open
    assert harness.focus.focused is harness.invoker


def test_untrusted_presenter_never_offers_remembered_scope() -> None:
    harness = make_harness(remembered=False)
    try:
        harness.request("restricted", preview=False)
        harness.drain()
        context = CommandContext(scope_id=harness.approval.overlay_root_id)
        for expected in (
            ApprovalScope.SESSION,
            ApprovalScope.SCOPED,
            ApprovalScope.ONCE,
        ):
            result = harness.commands.invoke("approval.cycle_scope", {}, context)
            assert result.status is CommandStatus.COMPLETED
            assert harness.approval.selected_scope is expected
        denied = harness.commands.invoke(
            "approval.allow", {"scope": "remembered"}, context
        )
        assert denied.status is CommandStatus.FAILED
        record = harness.approvals.find("restricted")
        assert record is not None and record.state is ApprovalState.PRESENTED
    finally:
        harness.tree.shutdown_unmount_all()
        harness.approvals.close()


def test_only_one_mounted_presenter_claims_the_queue() -> None:
    harness = make_harness()
    second = AgentApproval(WidgetConfig("approval-secondary"))
    try:
        harness.tree.mount(harness.base, second)
        harness.drain()
        assert harness.approvals.presenter_owner == "approval"
        assert second.inspect()["approval"]["presenter_claimed"] is False
        harness.request("single", preview=False)
        harness.drain()
        assert harness.approval.current_approval_id == "single"
        assert second.current_approval_id == ""
    finally:
        harness.tree.shutdown_unmount_all()
        harness.approvals.close()
    assert harness.approvals.presenter_owner == ""
