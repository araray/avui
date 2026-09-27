"""Tool inspector — B07-R3 reference application (Table 16.14 row 12).

Scenario families (Table 16.6, cited by Table 16.14): **AC-AGENT**
(the tool-call inspector of [file 09, §10.3.2] — AC-12 fixtures) and
**AC-OBS** (stream determinism, visible drop accounting, redaction
before display — AC-17 fixtures). The inspector is the specification's
tool-observation application: ``AgentToolInspector`` (table + bounded
detail pane) fed exclusively through ``AgentToolInspectorStream`` (an
``EventStreamAdapter`` with monotonic sequences and gap detection), a
host ``ToolActionService`` that gates ``tool.cancel``/``tool.retry``
through capability checks, and per-call trace IDs that correlate rows
with transcript ``tool`` blocks and audit records.

The tool back end is a deterministic fake: a scripted event schedule
(succeeded, failed, cancelled, and long-running calls; a missing
sequence range; oversize stdout; a retention overflow) executed under
``VirtualClock``. No processes run, no network, no wall clock.

States handled visibly: **empty** (no calls — the shared empty
presentation state), **running** (durations tick under virtual time),
**failed** (error digest, redacted arguments), **cancelled**,
**stream-loss** (the synthesized diagnostics row after a sequence
gap), **overflow** (bounded retention with visible dropped accounting),
**stale** (a call still running after the stream finished), and
**too-small** (below the 20x5 minimum; the shared centered message).

Run (Python, from the repository root):

    PYTHONPATH=python python examples/reference/tool_inspector/tool_inspector.py

With an installed wheel the same script runs without ``PYTHONPATH``.
Deterministic: virtual clock, no terminal acquisition; prints phase
frames then one canonical JSON summary. Exit codes: 0 success, 1
scenario failure.
"""

from __future__ import annotations

import json
import sys
from typing import Any

from avui.commands import CommandContext, CommandRegistry, CommandResult
from avui.core import Point, Rect, Size
from avui.data import RedactionPolicy
from avui.errors import AvuiError
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.layout import DEFAULT_MIN_SIZE, TOO_SMALL_MESSAGE, Length
from avui.render import Canvas, Painter
from avui.runtime import Application, EventEmitter, VirtualClock
from avui.widget import WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import (
    AgentToolInspector,
    AgentToolInspectorConfig,
    AgentToolInspectorModel,
    AgentToolInspectorStream,
    Label,
    Stack,
    ToolActionService,
    ToolCallRecord,
    ToolCallStatus,
)

APP_ID = "tool-inspector"
ADDRESS_PREFIX = f"avui://app/{APP_ID}/view/main/widget/"
VIEWPORT = Size(110, 30)
STREAM_FINISHED_STALE_MS = 5_000
SECRET = "sk-xyz123456789"

_SOURCE = "examples.reference.tool_inspector"


class HostActions(ToolActionService):
    """Fake host policy seam: capability-gated cancel and retry."""

    def __init__(self, model: AgentToolInspectorModel, clock: VirtualClock) -> None:
        self.model = model
        self.clock = clock
        self.cancel_granted = True
        self.retry_budget = 1
        self.retried: list[str] = []

    def can_cancel(self, call: ToolCallRecord, _context: CommandContext) -> bool:
        return self.cancel_granted and call.status is ToolCallStatus.RUNNING

    def can_retry(self, call: ToolCallRecord, _context: CommandContext) -> bool:
        return self.retry_budget > 0 and call.status is ToolCallStatus.FAILED

    def cancel(self, call: ToolCallRecord, _context: CommandContext) -> CommandResult:
        if not self.model.finish_call(
            call.call_id, ToolCallStatus.CANCELLED, self.clock.now_ms
        ):
            return CommandResult.failed("tool call could not be cancelled")
        return CommandResult.completed({"call": call.call_id})

    def retry(self, call: ToolCallRecord, _context: CommandContext) -> CommandResult:
        self.retry_budget -= 1
        retry_id = f"{call.call_id}-retry"
        self.retried.append(retry_id)
        if not self.model.begin_call(
            retry_id,
            call.tool_name,
            call.command_address,
            call.arguments,
            f"{call.trace_id}-retry",
            self.clock.now_ms,
        ):
            return CommandResult.failed("retry could not start")
        self.model.set_result(retry_id, {"retried": True})
        self.model.finish_call(
            retry_id, ToolCallStatus.SUCCEEDED, self.clock.now_ms + 20
        )
        return CommandResult.completed({"call": retry_id})


class Inspector:
    """Owns the widget tree, the scripted tool stream, and the scenario."""

    def __init__(self) -> None:
        self.clock = VirtualClock()
        self.application = Application(APP_ID, self.clock)
        self.emitter = EventEmitter(self.application.next_sequence, self.clock, APP_ID)
        self.commands = CommandRegistry(self.emitter)
        self.focus = FocusManager(self.emitter)
        self.router = EventRouter(self.emitter, self.commands)
        self.router.set_focus_manager(self.focus)
        self.router.set_view_id_provider(lambda: "main")

        self.model = AgentToolInspectorModel(
            AgentToolInspectorConfig(
                capacity=6,
                preview_bytes=48,
                detail_bytes=256,
                max_total_bytes=16384,
            ),
            RedactionPolicy(secret_values=(SECRET,)),
        )
        self.stream = AgentToolInspectorStream(self.model, capacity=64)
        self.actions = HostActions(self.model, self.clock)
        self.inspector = AgentToolInspector(
            WidgetConfig("inspector", focusable=True), model=self.model
        )

        self.status = Label("0 calls · stream idle · no selection")
        self.heading = Label(
            "Tool calls (Enter details · tool.cancel / tool.retry capability-gated)"
        )
        self.root = Stack(self.status, self.heading, self.inspector)
        self.root.set_tracks(
            [
                Length.cells(1),  # status line
                Length.cells(1),  # heading
                Length.fill(),  # inspector (table + detail pane)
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
                tool_action_service=self.actions,
            )
        )
        self.tree.mount_root(self.root)
        self.drain()
        self.focus.push_scope(
            ScopeConfig("session", self.root, self.inspector), "startup-view"
        )
        self.focus.request_focus(self.inspector, "startup")
        self.drain()
        self.stream_finished_at: int | None = None
        self._refresh_status()

    # --- helpers ----------------------------------------------------------------

    def drain(self) -> None:
        for _pass in range(6):
            self.application.drain(8192)

    def advance(self, milliseconds: int) -> None:
        self.clock.advance(milliseconds)
        self.drain()

    def feed(self, events: list[dict[str, Any]]) -> None:
        """Feed scripted events, one clock tick apart, then drain."""

        for event in events:
            self.clock.advance(10)
            self.stream.feed_event(event)
            self.stream.drain()
        self.drain()
        self._refresh_status()

    def command(self, name: str) -> CommandResult:
        return self.commands.invoke(
            name,
            {},
            CommandContext(target=self.inspector, view_id="main",
                           scope_id="session"),
        )

    def _refresh_status(self) -> None:
        calls = self.model.calls
        running = [call for call in calls if call.status is ToolCallStatus.RUNNING]
        stale = ""
        if running and self.stream_finished_at is not None:
            idle = self.clock.now_ms - self.stream_finished_at
            if idle > STREAM_FINISHED_STALE_MS:
                stale = f" · STALE: {len(running)} still running {idle // 1000}s after stream end"
        selected = self.inspector.selected_call
        selection = selected.call_id if selected is not None else "no selection"
        self.status.set_text(
            f"{len(calls)} calls · dropped={self.model.dropped_calls} "
            f"gaps={self.model.sequence_gaps} · {selection}{stale}"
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

    def _select_call(self, call_id: str) -> bool:
        """Walk the table cursor to a call, forward then backward."""

        for direction in (1, -1):
            for _ in range(len(self.model.calls) + 1):
                selected = self.inspector.selected_call
                if selected is not None and selected.call_id == call_id:
                    return True
                if not self.inspector.move_cursor(direction):
                    break
        return False

    # --- scenario -------------------------------------------------------------------

    def run_scenario(self) -> dict[str, Any]:
        frames: dict[str, list[str]] = {}
        frames["empty"] = self.render(VIEWPORT)

        # Phase 1: a call runs, streams stdout, and succeeds; a second call
        # fails with a secret embedded in its error digest (redacted before
        # storage) and a third is cancelled by the host action command.
        self.feed(
            [
                {
                    "kind": "started",
                    "call_id": "call-probe",
                    "tool_name": "probe_services",
                    "command_address": "tool.probe",
                    "arguments": {"path": "/srv", "token": "sk-would-be-secret"},
                    "trace_id": "trace-probe",
                    "sequence": 0,
                    "monotonic_ms": self.clock.now_ms,
                },
                {
                    "kind": "stdout",
                    "call_id": "call-probe",
                    "text": "checking /srv\n3 services ok",
                    "sequence": 1,
                },
            ]
        )
        frames["running"] = self.render(VIEWPORT)
        self.advance(250)
        duration_ticked = self.model.duration_ms(
            self.model.call("call-probe"), self.clock.now_ms
        ) > 0
        self.feed(
            [
                {
                    "kind": "result",
                    "call_id": "call-probe",
                    "result": {"services": 3},
                    "sequence": 2,
                },
                {
                    "kind": "succeeded",
                    "call_id": "call-probe",
                    "monotonic_ms": self.clock.now_ms,
                    "sequence": 3,
                },
                {
                    "kind": "started",
                    "call_id": "call-deploy",
                    "tool_name": "deploy",
                    "command_address": "tool.deploy",
                    "arguments": {"argv": ["deploy-tool", "--staging"]},
                    "trace_id": "trace-deploy",
                    "sequence": 4,
                    "monotonic_ms": self.clock.now_ms,
                },
                {
                    "kind": "stderr",
                    "call_id": "call-deploy",
                    "text": f"deploy failed: quota exceeded (token={SECRET})",
                    "sequence": 5,
                },
            ]
        )
        # Sequences 6..8 go missing; the next event lands at 9.
        self.feed(
            [
                {
                    "kind": "failed",
                    "call_id": "call-deploy",
                    "monotonic_ms": self.clock.now_ms,
                    "error_digest": f"quota exceeded; retry with {SECRET}",
                    "sequence": 9,
                },
                {
                    "kind": "started",
                    "call_id": "call-sweep",
                    "tool_name": "sweep_logs",
                    "command_address": "tool.sweep",
                    "arguments": {"scope": "today"},
                    "trace_id": "trace-sweep",
                    "sequence": 10,
                    "monotonic_ms": self.clock.now_ms,
                },
            ]
        )
        frames["failed-and-gap"] = self.render(VIEWPORT)

        # Detail pane over the failed call: redacted digest and arguments,
        # distinct from empty fields.
        self._select_call("call-deploy")
        self.inspector.set_detail_open(True)
        self.drain()
        frames["detail-failed"] = self.render(VIEWPORT)
        detail_selected = (
            self.inspector.selected_call is not None
            and self.inspector.selected_call.call_id == "call-deploy"
        )
        deploy = self.model.call("call-deploy")
        digest_redacted = deploy is not None and SECRET not in deploy.error_digest
        probe = self.model.call("call-probe")
        args_redacted = probe is not None and probe.arguments_redacted

        # Capability-gated cancel: granted → the selected running call is
        # cancelled; revoked → the same command fails closed.
        self._select_call("call-sweep")
        cancelled = self.command("tool.cancel")
        self.drain()
        cancel_worked = (
            cancelled.status.value == "completed"
            and self.model.call("call-sweep") is not None
            and self.model.call("call-sweep").status is ToolCallStatus.CANCELLED
        )
        self.feed(
            [
                {
                    "kind": "started",
                    "call_id": "call-hang",
                    "tool_name": "watch_metrics",
                    "command_address": "tool.watch",
                    "arguments": {"interval_ms": 250},
                    "trace_id": "trace-hang",
                    "sequence": 11,
                    "monotonic_ms": self.clock.now_ms,
                },
                {
                    "kind": "stdout",
                    "call_id": "call-hang",
                    "text": "x" * 500,
                    "sequence": 12,
                },
            ]
        )
        self._select_call("call-hang")
        self.actions.cancel_granted = False
        denied = self.command("tool.cancel")
        self.actions.cancel_granted = True
        # Leave call-hang running: it becomes the stale call.
        stdout_truncated = (
            self.model.call("call-hang") is not None
            and self.model.call("call-hang").stdout_truncated
        )
        frames["stream-loss"] = self.render(VIEWPORT)

        # Retry through the capability check: the failed deploy call is
        # re-invoked as a new call with its own trace suffix.
        self._select_call("call-deploy")
        retried = self.command("tool.retry")
        self.drain()
        retry_record = self.model.call("call-deploy-retry")

        statuses_before_overflow = {
            call.call_id: call.status.value for call in self.model.calls
        }

        # Retention overflow: more calls than the bounded capacity evicts
        # the oldest with visible drop accounting.
        overflow_events: list[dict[str, Any]] = []
        for index in range(4):
            overflow_events.extend(
                (
                    {
                        "kind": "started",
                        "call_id": f"call-bulk-{index}",
                        "tool_name": "bulk_check",
                        "command_address": "tool.bulk",
                        "arguments": {"index": index},
                        "trace_id": f"trace-bulk-{index}",
                        "sequence": 13 + index * 2,
                        "monotonic_ms": self.clock.now_ms,
                    },
                    {
                        "kind": "succeeded",
                        "call_id": f"call-bulk-{index}",
                        "monotonic_ms": self.clock.now_ms,
                        "sequence": 14 + index * 2,
                    },
                )
            )
        self.feed(overflow_events)
        self._refresh_status()
        frames["overflow"] = self.render(VIEWPORT)

        # The scripted stream ends; the still-running call becomes stale
        # once it outlives the finished stream.
        self.stream.finish()
        self.stream_finished_at = self.clock.now_ms
        self.drain()
        self.advance(STREAM_FINISHED_STALE_MS + 600)
        self._refresh_status()
        frames["stale"] = self.render(VIEWPORT)

        # Too-small viewport below the 20x5 minimum.
        frames["too-small"] = self.render(Size(12, 4))

        summary = {
            "application": APP_ID,
            "empty_frame": any(
                "0 calls" in row for row in frames["empty"]
            ),
            "duration_ticked": duration_ticked,
            "call_statuses_before_overflow": statuses_before_overflow,
            "call_statuses": {
                call.call_id: call.status.value for call in self.model.calls
            },
            "gap_counters": {
                "gaps": self.model.sequence_gaps,
                "missing": self.model.missing_sequences,
                "late_dropped": self.model.late_dropped,
            },
            "stream_loss_row": any(
                "interr" in row for row in frames["stream-loss"]
            ),
            "digest_redacted": digest_redacted,
            "arguments_redacted": args_redacted,
            "detail_selected_failed": detail_selected,
            "detail_open": self.inspector.detail_open,
            "cancel_capability_granted": cancel_worked,
            "cancel_denied_without_grant": denied.status.value,
            "stdout_truncated": stdout_truncated,
            "stdout_dropped_bytes": (
                self.model.call("call-hang").stdout_dropped_bytes
                if self.model.call("call-hang")
                else 0
            ),
            "retry_completed": (
                retried.status.value == "completed" and retry_record is not None
            ),
            "retry_trace": retry_record.trace_id if retry_record else "",
            "stale_marker": any("STALE" in row for row in frames["stale"]),
            "dropped_calls": self.model.dropped_calls,
            "retained_calls": len(self.model.calls),
            "retention_bounded": len(self.model.calls) <= 6,
            "trace_ids": sorted(call.trace_id for call in self.model.calls),
            "too_small": frames["too-small"]
            == [TOO_SMALL_MESSAGE.center(12).rstrip()],
            "frames": frames,
        }

        for name in (
            "empty",
            "running",
            "failed-and-gap",
            "detail-failed",
            "stream-loss",
            "stale",
            "overflow",
            "too-small",
        ):
            print(f"--- {name} ---")
            for row in frames[name]:
                print(row)
        return summary

    def close(self) -> None:
        while self.focus.scope_depth:
            self.focus.pop_scope("inspector close")
        self.tree.shutdown_unmount_all()
        self.tree.close()
        self.application.run_shutdown("example complete")


def main() -> int:
    inspector = Inspector()
    try:
        summary = inspector.run_scenario()
    except AvuiError as error:
        print(f"tool inspector scenario failed: {error.code}", file=sys.stderr)
        return 1
    finally:
        inspector.close()
    print("--- summary ---")
    print(json.dumps(summary, sort_keys=True, ensure_ascii=False, indent=2))
    before_overflow = summary["call_statuses_before_overflow"]
    checks = (
        summary["empty_frame"],
        summary["duration_ticked"],
        before_overflow.get("call-probe") == "succeeded",
        before_overflow.get("call-deploy") == "failed",
        before_overflow.get("call-sweep") == "cancelled",
        before_overflow.get("call-hang") == "running",
        before_overflow.get("call-deploy-retry") == "succeeded",
        summary["gap_counters"]["gaps"] == 1,
        summary["gap_counters"]["missing"] == 3,
        summary["stream_loss_row"],
        summary["digest_redacted"],
        summary["arguments_redacted"],
        summary["detail_selected_failed"],
        summary["detail_open"],
        summary["cancel_capability_granted"],
        summary["cancel_denied_without_grant"] in {"failed", "disabled"},
        summary["stdout_truncated"],
        summary["stdout_dropped_bytes"] > 0,
        summary["retry_completed"],
        summary["retry_trace"] == "trace-deploy-retry",
        summary["stale_marker"],
        summary["dropped_calls"] >= 2,
        summary["retention_bounded"],
        summary["too_small"],
    )
    if not all(checks):
        print("tool inspector scenario outcomes incomplete", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
