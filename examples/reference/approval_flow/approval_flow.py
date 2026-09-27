"""Approval flow — B07-R3 reference application (Table 16.14 row 11).

Scenario families (Table 16.6, cited by Table 16.14): **AC-AGENT**
(the approval overlay lifecycle of [file 09, §10.3.1], Tables 10.5–10.6 —
AC-12 fixtures) and **AC-SEC** (redaction before presentation,
correlated audit records, deny-on-timeout default — AC-08 fixtures).
The flow is the specification's consent application: the real
``ApprovalRegistry`` owns every request; the ``AgentApproval`` dialog is
the single modal presenter; decisions go through the semantic commands
(``approval.allow``/``approval.deny``/``approval.cycle_scope``/
``approval.toggle_details`` plus diff navigation) and the ``Esc``
keybinding; and every transition lands in the operator ``AuditLog``
correlated by trace ID and approval address.

Requesters are deterministic fakes (a filesystem write with a unified
diff preview, a network fetch, a process execution, a secret read) —
no network, no credentials, no wall clock; timeouts are virtual-clock
advances.

Lifecycle paths exercised: request → present → approve (once), deny via
``Esc``, timeout with the deny default (``via: timeout-default``),
remembered scope under a trusted posture (offered, granted, then
revoked), queued requests (one modal at a time), policy decision on a
``REQUESTED`` record (``via: policy``), withdrawal by the requester,
and rejection of a transition outside Table 10.6.

States handled visibly: **idle** (no pending approvals), **presented**
(overlay with risk label, capability, redacted arguments, origin
identity, countdown), **details-collapsed**, **queued** (a second
request waits while one is modal), **preview-unavailable** (stale
reference degrades honestly), **timed-out**, **withdrawn**, and
**too-small** (below the 20x5 minimum; the shared centered message).

Run (Python, from the repository root):

    PYTHONPATH=python python examples/reference/approval_flow/approval_flow.py

With an installed wheel the same script runs without ``PYTHONPATH``.
Deterministic: virtual clock, no terminal acquisition; prints phase
frames then one canonical JSON summary. Exit codes: 0 success, 1
scenario failure.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from typing import Any

from avui.commands import CommandContext, CommandRegistry
from avui.control import (
    ApprovalError,
    ApprovalOrigin,
    ApprovalOriginKind,
    ApprovalRegistry,
    ApprovalRequest,
    ApprovalRisk,
    ApprovalScope,
    ApprovalState,
    ApprovalVerdict,
    ApprovalVia,
    AuditLog,
    RememberedPolicyRegistry,
)
from avui.core import Point, Rect, Size
from avui.errors import AvuiError
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.layout import DEFAULT_MIN_SIZE, TOO_SMALL_MESSAGE, Length
from avui.render import Canvas, Painter
from avui.runtime import Application, EventEmitter, VirtualClock
from avui.widget import WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import (
    AgentApproval,
    ApprovalPreview,
    ApprovalPreviewKind,
    ApprovalPreviewService,
    Button,
    Label,
    Stack,
)

APP_ID = "approval-flow"
APP_ADDRESS = f"avui://app/{APP_ID}"
ADDRESS_PREFIX = f"{APP_ADDRESS}/view/main/widget/"
VIEWPORT = Size(100, 36)

DIFF_PREVIEW = (
    "--- a/README.md\n"
    "+++ b/README.md\n"
    "@@ -1,3 +1,4 @@\n"
    " # Approval flow\n"
    " The overlay is the only consent path.\n"
    "+Every decision is audited with its trace ID.\n"
    " context line\n"
    "@@ -12,3 +13,3 @@\n"
    "-old default\n"
    "+deny on timeout\n"
    " tail context\n"
)

PREVIEW_REFS = {
    "avui://app/approval-flow/view/main/widget/proposal_write_diff": ApprovalPreview(
        ApprovalPreviewKind.UNIFIED_DIFF, "README update", DIFF_PREVIEW
    ),
    "avui://app/approval-flow/view/main/widget/proposal_exec_argv": ApprovalPreview(
        ApprovalPreviewKind.TEXT,
        "Exact command",
        "deploy-tool --target staging --confirm\n(replayed argv)",
    ),
}


def _clock_timestamp(clock: VirtualClock) -> str:
    value = datetime.fromtimestamp(clock.now_ms / 1000, timezone.utc)
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class PreviewStore(ApprovalPreviewService):
    """Bounded in-memory proposal store; unknown refs degrade honestly."""

    def __init__(self) -> None:
        self.resolutions: list[str] = []

    def resolve(self, canonical_reference: str) -> ApprovalPreview | None:
        self.resolutions.append(canonical_reference)
        return PREVIEW_REFS.get(canonical_reference)


class ApprovalFlow:
    """Owns the registry, the presenter dialog, and the scenario."""

    def __init__(self) -> None:
        self.clock = VirtualClock()
        self.application = Application(APP_ID, self.clock)
        self.emitter = EventEmitter(self.application.next_sequence, self.clock, APP_ID)
        self.commands = CommandRegistry(self.emitter)
        self.focus = FocusManager(self.emitter)
        self.router = EventRouter(self.emitter, self.commands)
        self.router.set_focus_manager(self.focus)
        self.router.set_view_id_provider(lambda: "main")

        self.audit = AuditLog(timestamp_factory=lambda: _clock_timestamp(self.clock))
        self.remembered = RememberedPolicyRegistry(
            trusted=True, wall_time_ms=lambda: self.clock.now_ms
        )
        self.approvals = ApprovalRegistry(
            APP_ADDRESS,
            self.application.scheduler,
            self.emitter,
            audit=self.audit,
            trusted=True,
            remembered_allowed=True,
            remembered_policy=self.remembered,
        )
        self.previews = PreviewStore()

        self.status = Label("no approvals pending")
        self.ledger: list[dict[str, str]] = []
        self.invoker = Button(WidgetConfig("invoke", focusable=True))
        self.invoker.set_text("Run agent tool")
        self.invoker.set_command("app.run-agent-tool")
        self.approval = AgentApproval(WidgetConfig("approval"))

        self.root = Stack(self.status, self.invoker, self.approval)
        self.root.set_tracks(
            [
                Length.cells(1),  # status line
                Length.cells(1),  # invoker button
                Length.auto(),  # closed approval overlay owner
            ]
        )
        self.tree = WidgetTree(
            WidgetTreeConfig(
                self.application.queue,
                scheduler=self.application.scheduler,
                command_registry=self.commands,
                focus_manager=self.focus,
                router=self.router,
                address_prefix=ADDRESS_PREFIX,
            )
        )
        self.tree.attach_approval_services(self.approvals, self.previews)
        self.tree.mount_root(self.root)
        self.drain()
        self.focus.push_scope(
            ScopeConfig("main", self.root, self.invoker), "startup-view"
        )
        self.focus.request_focus(self.invoker, "startup")
        self.drain()
        self._refresh_status()

    # --- fake requesters -----------------------------------------------------

    def request(self, identifier: str) -> Any:
        """Create one approval request with sensible scripted defaults."""

        external = ApprovalOrigin(
            ApprovalOriginKind.EXTERNAL,
            "review-agent",
            "1.2",
            "stdio",
            "mcp",
            "local-process",
        )
        session = ApprovalOrigin(
            ApprovalOriginKind.SESSION,
            "agent-session-7",
        )
        local = ApprovalOrigin(
            ApprovalOriginKind.LOCAL,
            "operations-palette",
        )
        write_args = {"path": "/workspace/README.md", "token": "[REDACTED]"}
        definitions: dict[str, dict[str, Any]] = {
            "write-diff": {
                "capability": "filesystem.write",
                "risk": ApprovalRisk.HIGH,
                "origin": external,
                "arguments": write_args,
                "preview_ref": (
                    "avui://app/approval-flow/view/main/widget/"
                    "proposal_write_diff"
                ),
            },
            "net-fetch": {
                "capability": "network.http",
                "risk": ApprovalRisk.MODERATE,
                "origin": session,
                "arguments": {"url": "https://example.internal/status"},
            },
            "net-timeout": {
                "capability": "network.http",
                "risk": ApprovalRisk.MODERATE,
                "origin": session,
                "arguments": {"url": "https://example.internal/health"},
                "timeout_ms": 2_000,
            },
            "exec-tool": {
                "capability": "process.execute",
                "risk": ApprovalRisk.HIGH,
                "origin": local,
                "arguments": {"argv": ["deploy-tool", "--target", "staging"]},
                "preview_ref": (
                    "avui://app/approval-flow/view/main/widget/"
                    "proposal_exec_argv"
                ),
            },
            "queued-second": {
                "capability": "filesystem.write",
                "risk": ApprovalRisk.HIGH,
                "origin": external,
                "arguments": {
                    "path": "/workspace/NOTES.md",
                    "token": "[REDACTED]",
                },
            },
            "stale-preview": {
                "capability": "filesystem.write",
                "risk": ApprovalRisk.LOW,
                "origin": local,
                "arguments": {"path": "/tmp/gone.md"},
                "preview_ref": (
                    "avui://app/approval-flow/view/main/widget/"
                    "proposal_no_longer_retained"
                ),
            },
            "withdrawn-write": {
                "capability": "filesystem.write",
                "risk": ApprovalRisk.MODERATE,
                "origin": session,
                "arguments": {"path": "/tmp/scratch.md"},
            },
            "policy-deny": {
                "capability": "filesystem.read",
                "risk": ApprovalRisk.LOW,
                "origin": local,
                "arguments": {"path": "/workspace/README.md"},
            },
            "invalid-target": {
                "capability": "filesystem.write",
                "risk": ApprovalRisk.MODERATE,
                "origin": local,
                "arguments": {"path": "/tmp/other.md"},
            },
        }
        selected = definitions[identifier]
        request = ApprovalRequest(
            identifier,
            selected["capability"],
            "write-file" if selected["capability"] == "filesystem.write"
            else "command.invoke",
            f"{APP_ADDRESS}/view/main/widget/{identifier.replace('-', '_')}",
            selected["arguments"],
            selected["origin"],
            selected["risk"],
            f"trace-{identifier}",
            f"Scripted request {identifier} for the approval flow app.",
            preview_ref=selected.get("preview_ref", ""),
            timeout_ms=selected.get("timeout_ms", 60_000),
        )
        record = self.approvals.create(request)

        def terminal(decided: Any) -> None:
            if decided.verdict is ApprovalVerdict.ALLOW:
                self.ledger.append(
                    {
                        "approval": decided.request.identifier,
                        "trace": decided.request.trace_id,
                        "capability": decided.request.capability,
                    }
                )

        self.approvals.set_terminal_sink(identifier, terminal)
        self.drain()
        self._refresh_status()
        return record

    # --- helpers ----------------------------------------------------------------

    def drain(self) -> None:
        for _pass in range(8):
            self.application.drain(8192)

    def advance(self, milliseconds: int) -> None:
        self.clock.advance(milliseconds)
        self.drain()

    def command(self, name: str, args: dict[str, Any] | None = None) -> Any:
        return self.commands.invoke(
            name, args or {}, CommandContext(scope_id=self.approval.overlay_root_id)
        )

    def key(self, chord: str) -> None:
        self.router.dispatch_input(
            self.emitter.emit("input.key.pressed", {"key": chord})
        )

    def _refresh_status(self) -> None:
        pending = self.approvals.pending_identifiers
        current = self.approval.current_approval_id
        if not pending:
            self.status.set_text("no approvals pending")
        else:
            self.status.set_text(
                f"{len(pending)} pending · presenting {current or '—'} · "
                f"executed {len(self.ledger)}"
            )

    # --- rendering ----------------------------------------------------------------

    def render(self, viewport: Size) -> list[str]:
        if (
            viewport.width < DEFAULT_MIN_SIZE.width
            or viewport.height < DEFAULT_MIN_SIZE.height
        ):
            return [TOO_SMALL_MESSAGE.center(viewport.width).rstrip()]
        for root in self.tree.roots:
            root.measure(viewport)
            root.arrange(Rect(Point(), viewport))
        canvas = Canvas(viewport)
        painter = Painter(canvas, canvas.bounds)
        for root in self.tree.roots:
            root.paint(painter)
        rows = [
            "".join(
                canvas.cell(Point(column, row)).grapheme
                for column in range(viewport.width)
            ).rstrip()
            for row in range(viewport.height)
        ]
        return [row for row in rows if row]

    # --- scenario -------------------------------------------------------------------

    def run_scenario(self) -> dict[str, Any]:
        frames: dict[str, list[str]] = {}
        frames["idle"] = self.render(VIEWPORT)

        # Path 1: request → present → scope cycle → details toggle → diff
        # navigation → approve once. The diff preview renders inside the
        # overlay through the embedded agent-diff-view.
        self.request("write-diff")
        presented = self.approval.is_open and self.approval.diff_view.model.total_hunks == 2
        initial_scope = self.approval.selected_scope
        self.command("approval.cycle_scope")
        cycled_scope = self.approval.selected_scope
        self.command("approval.toggle_details")
        collapsed = not self.approval.details_expanded
        frames["details-collapsed"] = self.render(VIEWPORT)
        self.command("approval.toggle_details")
        hunks_moved = self.command("diff.hunk.next").status.value
        self.command("diff.hunk.previous")
        frames["presented"] = self.render(VIEWPORT)

        # Path 2: a second request queues while the first is modal.
        queued = self.request("queued-second")
        queued_state_before = queued.state
        frames["queued"] = self.render(VIEWPORT)
        self.command("approval.allow", {"scope": "once"})
        self.drain()
        write_final = self.approvals.find("write-diff")
        queued_presented = (
            self.approvals.find("queued-second").state is ApprovalState.PRESENTED
        )
        frames["queued-presented"] = self.render(VIEWPORT)

        # Path 3: net-fetch queues behind queued-second, then queued-second
        # is denied through the operator command; net-fetch presents and is
        # denied through the Esc keybinding (Esc denies, never allows).
        self.request("net-fetch")
        self.command("approval.deny")
        self.drain()
        queued_final = self.approvals.find("queued-second")
        self.drain()
        net_final = self.approvals.find("net-fetch")
        esc_record = self.approvals.find("net-fetch")
        if esc_record is not None and esc_record.state is ApprovalState.PRESENTED:
            self.key("Esc")
            self.drain()
        net_final = self.approvals.find("net-fetch")

        # Path 4: timeout with the deny default under virtual time; the
        # countdown is visible while presented.
        self.request("net-timeout")
        countdown_start = self.approval.remaining_seconds
        self.advance(1_000)
        countdown_mid = self.approval.remaining_seconds
        frames["countdown"] = self.render(VIEWPORT)
        self.advance(1_100)
        timeout_final = self.approvals.find("net-timeout")

        # Path 5: remembered scope under a trusted posture: offered in the
        # cycle, granted, visible in the policy inspection, then revoked.
        remembered_offered = self.approvals.remembered_allowed
        self.request("exec-tool")
        for _ in range(3):
            self.command("approval.cycle_scope")
        remembered_selected = self.approval.selected_scope is ApprovalScope.REMEMBERED
        frames["remembered-scope"] = self.render(VIEWPORT)
        self.command("approval.allow")
        self.drain()
        inspection = self.approvals.remembered_policy_inspection()
        policy_id = (
            inspection["entries"][0]["id"] if inspection["entries"] else None
        )
        revoked = policy_id is not None and self.approvals.revoke_remembered_policy(
            policy_id
        )
        after_revoke = self.approvals.remembered_policy_inspection()["count"]

        # Path 6: stale preview reference degrades honestly; a policy
        # decision lands on a REQUESTED record while the modal is busy.
        self.request("stale-preview")
        self.request("policy-deny")
        frames["preview-unavailable"] = self.render(VIEWPORT)
        self.approvals.decide_policy("policy-deny", ApprovalVerdict.DENY)
        self.drain()
        policy_final = self.approvals.find("policy-deny")
        self.command("approval.deny")
        self.drain()

        # Path 7: withdrawal by the requester (no grant, overlay dismissed),
        # and an operator decision on a REQUESTED (not presented) record is
        # rejected and diagnosed as a transition outside Table 10.6.
        self.request("withdrawn-write")
        self.request("invalid-target")
        withdrawn_open = self.approval.is_open
        invalid_rejected = False
        try:
            self.approvals.decide_operator("invalid-target", ApprovalVerdict.ALLOW)
        except ApprovalError:
            invalid_rejected = True
        self.approvals.withdraw("invalid-target")
        self.approvals.withdraw("withdrawn-write")
        self.drain()
        withdrawn_final = self.approvals.find("withdrawn-write")

        # Too-small viewport below the 20x5 minimum.
        frames["too-small"] = self.render(Size(12, 4))

        approval_records = [
            record for record in self.audit.records
            if record.event.startswith("approval.")
        ]
        correlated = all(
            record.approval_ref is not None and record.approval_ref.startswith(
                f"{APP_ADDRESS}/approval/"
            )
            for record in approval_records
        )
        summary = {
            "application": APP_ID,
            "write_presented_with_diff": presented,
            "write_initial_scope": initial_scope.value,
            "write_cycled_scope": cycled_scope.value,
            "details_collapsed": collapsed,
            "diff_navigation": hunks_moved == "completed",
            "write_allowed_once": (
                write_final is not None
                and write_final.state is ApprovalState.DECIDED
                and write_final.verdict is ApprovalVerdict.ALLOW
                and write_final.via is ApprovalVia.OPERATOR
                and write_final.scope is ApprovalScope.ONCE
            ),
            "queued_waited": queued_state_before is ApprovalState.REQUESTED,
            "queued_presented_after_drain": queued_presented,
            "queued_denied_by_operator": (
                queued_final is not None
                and queued_final.state is ApprovalState.DECIDED
                and queued_final.verdict is ApprovalVerdict.DENY
                and queued_final.via is ApprovalVia.OPERATOR
            ),
            "policy_denied_without_presentation": (
                policy_final is not None
                and policy_final.state is ApprovalState.DECIDED
                and policy_final.verdict is ApprovalVerdict.DENY
                and policy_final.via is ApprovalVia.POLICY
            ),
            "esc_denies": (
                net_final is not None
                and net_final.state is ApprovalState.DECIDED
                and net_final.verdict is ApprovalVerdict.DENY
                and net_final.via is ApprovalVia.OPERATOR
            ),
            "countdown_visible": countdown_start == 2 and countdown_mid == 1,
            "timeout_default_deny": (
                timeout_final is not None
                and timeout_final.state is ApprovalState.TIMED_OUT
                and timeout_final.verdict is ApprovalVerdict.DENY
                and timeout_final.via is ApprovalVia.TIMEOUT_DEFAULT
            ),
            "remembered_offered": remembered_offered,
            "remembered_selected": remembered_selected,
            "remembered_granted_then_revoked": revoked and after_revoke == 0,
            "stale_preview_resolved": "avui://app/approval-flow/view/main/widget/proposal_no_longer_retained"
            in self.previews.resolutions,
            "withdrawn": (
                withdrawn_final is not None
                and withdrawn_final.state is ApprovalState.WITHDRAWN
                and withdrawn_final.verdict is None
                and withdrawn_open
            ),
            "invalid_transition_rejected": invalid_rejected,
            "audit_approval_events": len(approval_records),
            "audit_events": sorted({record.event for record in self.audit.records}),
            "audit_correlated": correlated,
            "audit_trace_ids": sorted({record.trace_id for record in approval_records}),
            "ledger": self.ledger,
            "preview_resolutions": list(self.previews.resolutions),
            "pending_after_scenario": list(self.approvals.pending_identifiers),
            "too_small": frames["too-small"] == [TOO_SMALL_MESSAGE.center(12).rstrip()],
            "frames": frames,
        }

        for name in (
            "idle",
            "details-collapsed",
            "presented",
            "queued",
            "queued-presented",
            "countdown",
            "remembered-scope",
            "preview-unavailable",
            "too-small",
        ):
            print(f"--- {name} ---")
            for row in frames[name]:
                print(row)
        return summary

    def close(self) -> None:
        while self.focus.scope_depth:
            self.focus.pop_scope("flow close")
        self.tree.shutdown_unmount_all()
        self.tree.close()
        self.approvals.close()


def main() -> int:
    flow = ApprovalFlow()
    try:
        summary = flow.run_scenario()
    except AvuiError as error:
        print(f"approval flow scenario failed: {error.code}", file=sys.stderr)
        return 1
    finally:
        flow.close()
    print("--- summary ---")
    print(json.dumps(summary, sort_keys=True, ensure_ascii=False, indent=2))
    checks = (
        summary["write_presented_with_diff"],
        summary["write_initial_scope"] == "once",
        summary["write_cycled_scope"] == "session",
        summary["details_collapsed"],
        summary["diff_navigation"],
        summary["write_allowed_once"],
        summary["queued_waited"],
        summary["queued_presented_after_drain"],
        summary["queued_denied_by_operator"],
        summary["policy_denied_without_presentation"],
        summary["esc_denies"],
        summary["countdown_visible"],
        summary["timeout_default_deny"],
        summary["remembered_offered"],
        summary["remembered_selected"],
        summary["remembered_granted_then_revoked"],
        summary["stale_preview_resolved"],
        summary["withdrawn"],
        summary["invalid_transition_rejected"],
        summary["audit_approval_events"] >= 14,
        summary["audit_correlated"],
        summary["audit_trace_ids"],
        [entry["approval"] for entry in summary["ledger"]]
        == ["write-diff", "exec-tool"],
        not summary["pending_after_scenario"],
        summary["too_small"],
    )
    if not all(checks):
        print("approval flow scenario outcomes incomplete", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
