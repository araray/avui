"""Interactive REPL — B07-R3 reference application (Table 16.14 row 10).

Scenario families (Table 16.6, cited by Table 16.14): **AC-AGENT**
(the safe command palette of §10.5.3 and the optional REPL adapters of
§10.5.2 — AC-12 fixtures) and **AC-INPUT** (typed command entry,
keyboard activation through the palette — AC-05 fixtures). The REPL is
the specification's operations application: typed lines in an
``AgentComposer`` prompt drive an ``OperationsPaletteCommandPolicy`` so
every invocation is capability-checked, audited, and routed through the
real ``ApprovalRegistry`` and ``AgentApproval`` overlay; the
``CommandPalette`` projection searches commands by tag/ID/name through
the shared query engine, shows enablement with disabled reasons, marks
capability warnings, and keeps a bounded recent-actions list.

The command back end is a deterministic fake registry: a static echo, a
network fetch, a secret read, a failing probe, and an offline command.
No network, no credentials, no wall clock — approvals are decided by
scripted operator actions under ``VirtualClock``.

States handled visibly: **empty** (no output lines), **filtered**
(palette query), **pending** (approval presented modally over the
REPL), **denied**/**approved** (palette outcomes), **degraded**
(handler failure with a bounded sanitized diagnostic), **disabled**
(offline command with its reason), **redacted** (sensitive argument
masked in the approval and the audit), and **too-small** (below the
20x5 minimum; the shared centered message, AVUI-LAY-007 posture).

Run (Python, from the repository root):

    PYTHONPATH=python python examples/reference/interactive_repl/interactive_repl.py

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

from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandExposure,
    CommandRegistry,
    CommandResult,
    CommandStatus,
    HandlerTier,
)
from avui.control import ApprovalRegistry, ApprovalState, ApprovalVerdict, AuditLog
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
    AgentCompletionCandidate,
    AgentCompletionRegistration,
    AgentCompletionRegistry,
    AgentCompletionResult,
    AgentComposer,
    AgentComposerConfig,
    CommandPalette,
    Label,
    OperationsPaletteBinding,
    OperationsPaletteCatalog,
    OperationsPaletteCommandPolicy,
    OperationsPaletteOptions,
    ReplAdapterDescriptor,
    ReplAdapterKind,
    ReplAdapterOrigin,
    ReplAdapterRegistration,
    ReplAdapterRegistry,
    Stack,
    TextView,
)
from avui.widgets.text_buffer import TextBuffer, TextBufferConfig

APP_ID = "interactive-repl"
APP_ADDRESS = f"avui://app/{APP_ID}"
ADDRESS_PREFIX = f"{APP_ADDRESS}/view/main/widget/"
VIEWPORT = Size(90, 30)
OUTPUT_LINES = 200

_SOURCE = "examples.reference.interactive_repl"


def _clock_timestamp(clock: VirtualClock) -> str:
    value = datetime.fromtimestamp(clock.now_ms / 1000, timezone.utc)
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_line(line: str) -> tuple[str, dict[str, Any], str]:
    """Split a typed REPL line into command and JSON arguments."""

    head, _, rest = line.partition(" ")
    if not rest:
        return head, {}, ""
    try:
        arguments = json.loads(rest)
    except ValueError:
        return head, {}, "arguments must be a JSON object"
    if not isinstance(arguments, dict):
        return head, {}, "arguments must be a JSON object"
    return head, arguments, ""


class Repl:
    """Owns the widget tree, command policy, palette, and the scenario."""

    def __init__(self) -> None:
        self.clock = VirtualClock()
        self.application = Application(APP_ID, self.clock)
        self.emitter = EventEmitter(self.application.next_sequence, self.clock, APP_ID)
        self.commands = CommandRegistry(self.emitter)
        self.focus = FocusManager(self.emitter)
        self.router = EventRouter(self.emitter, self.commands)
        self.router.set_focus_manager(self.focus)
        self.router.set_view_id_provider(lambda: "main")

        self.completions = AgentCompletionRegistry()
        self.completions.add(
            AgentCompletionRegistration(
                "command-completion",
                "provider:repl_commands",
                self._completion_adapter,
            )
        )
        self.adapters = ReplAdapterRegistry()
        self.adapters.add(
            ReplAdapterRegistration(
                ReplAdapterDescriptor(
                    "command-completion",
                    ReplAdapterKind.COMPLETION,
                    {
                        "type": "object",
                        "properties": {"prefix": {"type": "string"}},
                    },
                    "1.0.0",
                    (),
                    ReplAdapterOrigin(
                        "interactive-repl", "local", "examples/reference"
                    ),
                    ">=0.0.0",
                ),
                lambda config: self,
            )
        )
        self.completion_calls = 0

        self.audit = AuditLog(timestamp_factory=lambda: _clock_timestamp(self.clock))
        self.approvals = ApprovalRegistry(
            APP_ADDRESS, self.application.scheduler, self.emitter, audit=self.audit
        )
        self.policy = OperationsPaletteCommandPolicy(
            self.commands,
            APP_ADDRESS,
            self.approvals,
            self.audit,
            session_id="repl-session",
        )

        self.status = Label("0 commands · no recent actions · no approval")
        self.output_buffer = TextBuffer(
            TextBufferConfig(max_lines=OUTPUT_LINES, max_line_bytes=4096)
        )
        self.output = TextView(WidgetConfig("output"), self.output_buffer)
        self.output.set_follow(True)
        self.palette_heading = Label("Operations palette (filtered by the prompt)")
        self.palette = CommandPalette(WidgetConfig("operations", focusable=True))
        self.prompt_heading = Label("Prompt (Enter runs · Ctrl+Space completes)")
        self.composer = AgentComposer(
            WidgetConfig("prompt", focusable=True),
            AgentComposerConfig(completion_adapter="command-completion"),
        )
        self.composer.set_submission_handler(self._submission)
        self.approval = AgentApproval(WidgetConfig("approval"))

        self.root = Stack(
            self.status,
            self.output,
            self.palette_heading,
            self.palette,
            self.prompt_heading,
            self.composer,
            self.approval,
        )
        self.root.set_tracks(
            [
                Length.cells(1),  # status line
                Length.fill(),  # output
                Length.cells(1),  # palette heading
                Length.cells(7),  # palette
                Length.cells(1),  # prompt heading
                Length.cells(3),  # composer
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
                agent_completion_registry=self.completions,
            )
        )
        self.tree.attach_approval_services(self.approvals)
        self.catalog = OperationsPaletteCatalog(
            self.commands,
            None,
            self.tree,
            OperationsPaletteOptions(recent_capacity=20, max_items=128),
            command_policy=self.policy,
        )
        self.binding = OperationsPaletteBinding(
            self.catalog, self.palette, self._palette_context
        )
        self._register_commands()
        self.tree.mount_root(self.root)
        self.drain()
        self.focus.push_scope(
            ScopeConfig("session", self.root, self.composer), "startup-view"
        )
        self.focus.request_focus(self.composer, "startup")
        self.drain()
        self._refresh_status()

    # --- completion adapter (AVUI-AGT-022 completion source) ----------------

    def _completion_adapter(self, request: Any, sink: Any) -> Any:
        self.completion_calls += 1
        prefix = request.text.strip()
        names = [
            metadata.id
            for metadata in self.commands.metadata
            if metadata.id.startswith(prefix)
        ][: request.candidate_limit]
        result = AgentCompletionResult.success(
            tuple(
                AgentCompletionCandidate(name, name, "registered REPL command")
                for name in names
            )
        )
        timer = self.application.scheduler.call_later(30, lambda: sink(result))

        def cancel() -> None:
            self.application.scheduler.cancel(timer)

        return cancel

    # --- commands ------------------------------------------------------------

    def _register_commands(self) -> None:
        registrations = (
            (
                "repl.echo",
                "Echo text to the output pane",
                (ArgField("text", ArgKind.STRING, required=True),),
                (),
                "_cmd_repl_echo",
                None,
                None,
            ),
            (
                "repl.fetch",
                "Fetch a URL through the fake agent",
                (ArgField("url", ArgKind.STRING, required=True),),
                ("network.http",),
                "_cmd_repl_fetch",
                None,
                None,
            ),
            (
                "repl.secret.read",
                "Read a secret from the configured provider",
                (
                    ArgField("name", ArgKind.STRING, required=True),
                    ArgField("token", ArgKind.STRING, required=True, sensitive=True),
                ),
                ("secrets.read",),
                "_cmd_repl_secret_read",
                None,
                None,
            ),
            (
                "repl.probe",
                "Probe the fake agent back end",
                (),
                (),
                "_cmd_repl_probe",
                None,
                None,
            ),
            (
                "repl.offline",
                "Run the offline-only helper",
                (),
                (),
                "_cmd_repl_offline",
                # Disabled with an honest reason the palette surfaces
                # instead of hiding the entry.
                lambda _context: False,
                lambda _context: "agent provider unavailable",
            ),
        )
        for (
            command_id,
            title,
            schema,
            capabilities,
            handler_name,
            enabled,
            disabled_reason,
        ) in registrations:
            self.commands.register_command(
                command_id, title, schema, exposure=CommandExposure.safe(),
                capabilities=capabilities,
            )
            self.commands.add_handler(
                command_id,
                HandlerTier.APPLICATION,
                "",
                enabled,
                getattr(self, handler_name),
                disabled_reason,
            )

    def _cmd_repl_echo(self, context: CommandContext) -> CommandResult:
        self._emit_line(f"echo: {context.args.get('text', '')}")
        return CommandResult.completed()

    def _cmd_repl_fetch(self, context: CommandContext) -> CommandResult:
        self._emit_line(f"fetch {context.args.get('url', '')}: 200 (fake)")
        return CommandResult.completed({"status": 200})

    def _cmd_repl_secret_read(self, context: CommandContext) -> CommandResult:
        token = str(context.args.get("token", ""))
        # The handler sees effective args; the output never repeats them.
        self._emit_line("secret read: [REDACTED] (value withheld)")
        return CommandResult.completed({"token_length": len(token)})

    def _cmd_repl_probe(self, _context: CommandContext) -> CommandResult:
        raise RuntimeError("agent back end unreachable \x1b[31m(red)")

    def _cmd_repl_offline(self, _context: CommandContext) -> CommandResult:
        return CommandResult.completed()

    # --- REPL loop -------------------------------------------------------------

    def _palette_context(self) -> CommandContext:
        return CommandContext(
            target=self.composer, view_id="main", scope_id="session"
        )

    def _submission(self, draft: str, done: Any) -> None:
        command, arguments, error = parse_line(draft)
        if error or not self.commands.lookup(command):
            self._emit_line(f"error: {error or f'unknown command {command!r}'}")
            done(False, error or "unknown command")
            return
        result = self.policy.invoke(command, arguments, self._palette_context())
        if result.status is CommandStatus.PENDING:
            self._emit_line(f"{command}: approval required — decide in the overlay")
        elif result.status is not CommandStatus.COMPLETED:
            self._emit_line(f"{command}: {result.status.value}: {result.error}")
        self.drain()
        done(result.status in {CommandStatus.COMPLETED, CommandStatus.PENDING}, "")

    def _emit_line(self, line: str) -> None:
        stamp = _clock_timestamp(self.clock)
        if not self.output_buffer.empty:
            self.output_buffer.append_bytes("\n")
        self.output_buffer.append_bytes(f"{stamp} {line}")
        self._refresh_status()

    def decide(self, allow: bool, scope: str = "once") -> CommandResult:
        command = "approval.allow" if allow else "approval.deny"
        args = {"scope": scope} if allow else {}
        return self.commands.invoke(
            command,
            args,
            CommandContext(scope_id=self.approval.overlay_root_id),
        )

    # --- projection -------------------------------------------------------------

    def _refresh_status(self) -> None:
        recent = self.catalog.recent_commands
        pending = self.approvals.pending_identifiers
        recent_text = (
            f"recent: {', '.join(recent[:3])}" if recent else "no recent actions"
        )
        pending_text = f"approval pending ({pending[0]})" if pending else "no approval"
        self.status.set_text(
            f"{self.catalog.project().command_count} commands · "
            f"{recent_text} · {pending_text}"
        )

    def drain(self) -> None:
        for _pass in range(6):
            self.application.drain(8192)

    def advance(self, milliseconds: int) -> None:
        self.clock.advance(milliseconds)
        self.drain()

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

    # --- scenario -----------------------------------------------------------------

    def key(self, chord: str) -> None:
        self.router.dispatch_input(
            self.emitter.emit("input.key.pressed", {"key": chord})
        )

    def type_text(self, value: str) -> None:
        self.router.dispatch_input(self.emitter.emit("input.text", {"text": value}))

    def run_line(self, line: str) -> None:
        self.composer.set_text(line)
        self.application.drain(4096)
        self.key("Enter")
        self.drain()
        self.composer.set_text("")

    def run_scenario(self) -> dict[str, Any]:
        frames: dict[str, list[str]] = {}
        frames["boot"] = self.render(VIEWPORT)

        # Typed entry with the shared query: the palette filters by the
        # same predicate core the inspector would use.
        self.type_text("repl.")
        self.drain()
        self.palette.set_filter("repl.fetch")
        self.drain()
        filtered = self.binding.refresh()
        fetch_record = next(
            (
                record
                for record in filtered.records
                if record["id"] == "command:repl.fetch"
            ),
            None,
        )
        frames["filtered"] = self.render(VIEWPORT)
        self.composer.set_text("")
        self.palette.set_filter("")
        self.drain()

        # Direct typed invocation with validation before execution.
        self.run_line('repl.echo {"text": "hello from the typed entry"}')
        frames["echo"] = self.render(VIEWPORT)

        # Invalid JSON is rejected before any invocation (no audit entry).
        audit_before = self.audit.count
        self.run_line('repl.echo {not json}')
        invalid_rejected = self.audit.count == audit_before

        # Capability-gated invocation: deny through the approval overlay.
        self.run_line('repl.fetch {"url": "https://example.internal/status"}')
        deny_record = self.approvals.find("palette_2_1")
        presented = (
            deny_record is not None
            and deny_record.state is ApprovalState.PRESENTED
            and self.approval.is_open
        )
        frames["approval-presented"] = self.render(VIEWPORT)
        self.decide(False)
        self.drain()
        denied = self.approvals.find("palette_2_1")
        frames["denied"] = self.render(VIEWPORT)

        # Approve with a session-scoped grant: the next fetch runs directly.
        self.run_line('repl.fetch {"url": "https://example.internal/status"}')
        self.decide(True, scope="session")
        self.drain()
        approved = self.approvals.find("palette_3_1")
        self.run_line('repl.fetch {"url": "https://example.internal/status"}')
        session_grant_held = not self.approvals.pending_identifiers
        frames["approved"] = self.render(VIEWPORT)

        # Sensitive argument: redacted in the approval and in the audit.
        self.run_line(
            'repl.secret.read {"name": "deploy-key", "token": "hunter2-supersecret"}'
        )
        secret_record = self.approvals.find("palette_5_1")
        redacted_in_approval = (
            secret_record is not None
            and secret_record.request.arguments.get("token") == "[REDACTED]"
            and secret_record.request.arguments.get("name") == "deploy-key"
        )
        frames["secret-approval"] = self.render(VIEWPORT)
        self.decide(False)
        self.drain()
        redaction_fields = {
            field
            for record in self.audit.records
            for field in record.redaction_fields
        }
        secret_leak = any(
            "hunter2-supersecret" in json.dumps(record_to_json(record))
            for record in self.audit.records
        )

        # Degraded: the failing probe surfaces a bounded sanitized error.
        self.run_line("repl.probe")
        frames["degraded"] = self.render(VIEWPORT)

        # Disabled entry with its reason, projected but not executable.
        projection = self.binding.refresh()
        offline = next(
            (
                record
                for record in projection.records
                if record["id"] == "command:repl.offline"
            ),
            None,
        )
        capability_warning = (
            fetch_record is not None
            and fetch_record["capability_warning"] == "approval required: network.http"
        )
        frames["disabled-visible"] = self.render(VIEWPORT)

        # Palette-driven invocation with the argument-entry form: focus the
        # palette, choose the echo command, fill the typed argument, submit.
        self.focus.request_focus(self.palette, "scenario")
        self.drain()
        self.palette.set_filter("repl.echo")
        self.drain()
        self.palette.open_popup()
        self.drain()
        self.key("Enter")
        self.drain()
        argument_entry = self.palette.argument_entry_open
        if argument_entry:
            self.palette.set_argument_value("text", "from the palette entry form")
            self.drain()
            self.palette.submit_arguments()
            self.drain()
        self.focus.request_focus(self.composer, "scenario")
        self.drain()
        frames["palette-entry"] = self.render(VIEWPORT)

        # Completion adapter: the async source answers under virtual time
        # and applying a candidate inserts it at the cursor.
        self.type_text("repl.ec")
        self.drain()
        self.composer.request_completion()
        completion_pending = self.composer.completion_pending
        self.advance(40)
        candidates = self.composer.completion_candidates
        applied = bool(candidates) and self.composer.apply_completion(0)
        completed_text = self.composer.value
        self.composer.set_text("")

        # History recall without submitting.
        recalled = self.composer.history_previous()
        self.drain()

        # Adapter registry lookup (registration is honest and queryable).
        adapter_names = self.adapters.names

        # Too-small viewport below the 20x5 minimum.
        frames["too-small"] = self.render(Size(12, 4))

        summary = {
            "application": APP_ID,
            "filtered_matches": len(filtered.records),
            "fetch_capability_warning": capability_warning,
            "invalid_json_rejected_before_invocation": invalid_rejected,
            "approval_presented": presented,
            "approval_denied": (
                denied is not None
                and denied.state is ApprovalState.DECIDED
                and denied.verdict is ApprovalVerdict.DENY
            ),
            "approval_approved_session": (
                approved is not None
                and approved.state is ApprovalState.DECIDED
                and approved.scope is not None
                and approved.scope.value == "session"
            ),
            "session_grant_held": session_grant_held,
            "secret_redacted_in_approval": redacted_in_approval,
            "secret_redaction_fields": sorted(redaction_fields),
            "secret_never_leaked": not secret_leak,
            "offline_disabled": (
                offline is not None
                and offline["disabled"]
                and offline["disabled_reason"] == "agent provider unavailable"
            ),
            "palette_argument_entry": argument_entry,
            "completion_async": completion_pending and bool(candidates),
            "completion_candidates": [
                candidate.insert_text for candidate in candidates
            ],
            "completion_applied": applied and completed_text.endswith("repl.echo"),
            "completion_calls": self.completion_calls,
            "history_recalled_without_submit": recalled
            and not self.composer.submission_pending,
            "adapter_registry": adapter_names,
            "recent_actions": list(self.catalog.recent_commands),
            "audit_records": self.audit.count,
            "audit_events": sorted({record.event for record in self.audit.records}),
            "output_last_line": self.output_buffer.plain_line(
                self.output_buffer.size - 1
            ),
            "too_small": frames["too-small"] == [TOO_SMALL_MESSAGE.center(12).rstrip()],
            "frames": frames,
        }

        for name in (
            "boot",
            "filtered",
            "echo",
            "approval-presented",
            "denied",
            "approved",
            "secret-approval",
            "degraded",
            "disabled-visible",
            "palette-entry",
            "too-small",
        ):
            print(f"--- {name} ---")
            for row in frames[name]:
                print(row)
        return summary

    def close(self) -> None:
        if self.composer.submission_pending:
            self.composer.cancel_or_clear()
        while self.focus.scope_depth:
            self.focus.pop_scope("repl close")
        self.binding.close()
        self.catalog.close()
        self.policy.close()
        self.tree.shutdown_unmount_all()
        self.tree.close()
        self.approvals.close()


def record_to_json(record: Any) -> dict[str, Any]:
    return {
        field: getattr(record, field)
        for field in (
            "record_id",
            "timestamp",
            "sequence",
            "session_id",
            "adapter",
            "trace_id",
            "event",
            "operation",
            "target",
            "status",
            "error_code",
            "redaction_fields",
            "payload_digest",
        )
    }


def main() -> int:
    repl = Repl()
    try:
        summary = repl.run_scenario()
    except AvuiError as error:
        print(f"interactive repl scenario failed: {error.code}", file=sys.stderr)
        return 1
    finally:
        repl.close()
    print("--- summary ---")
    print(json.dumps(summary, sort_keys=True, ensure_ascii=False, indent=2))
    checks = (
        summary["filtered_matches"] >= 1,
        summary["fetch_capability_warning"],
        summary["invalid_json_rejected_before_invocation"],
        summary["approval_presented"],
        summary["approval_denied"],
        summary["approval_approved_session"],
        summary["session_grant_held"],
        summary["secret_redacted_in_approval"],
        any(
            field.endswith("token")
            for field in summary["secret_redaction_fields"]
        ),
        summary["secret_never_leaked"],
        summary["offline_disabled"],
        summary["palette_argument_entry"],
        summary["completion_async"],
        summary["completion_applied"],
        summary["completion_calls"] == 1,
        summary["history_recalled_without_submit"],
        list(summary["adapter_registry"]) == ["command-completion"],
        len(summary["recent_actions"]) >= 2,
        summary["audit_records"] >= 6,
        summary["too_small"],
    )
    if not all(checks):
        print("interactive repl scenario outcomes incomplete", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
