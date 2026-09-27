"""Agent chat harness — B07-R3 reference application (Table 16.14 row 9).

Scenario families (Table 16.6, cited by Table 16.14): **AC-AGENT**
(transcript streaming through the token adapter, cancellation chord
policy, session snapshot round trip — AC-12 fixtures) and **AC-PERSIST**
(``avui.snapshot/v1`` envelope with the ``avui.session/v1`` profile
section, Table 10.10 sensitivity defaults — AC-15 fixtures). The harness
is the specification's agent-session application: it composes
``AgentTranscript`` + ``AgentTranscriptStream`` (frame-coalesced token
adapter with gap markers), ``AgentComposer`` (async cancellable
submission, bounded paste sanitization, history ring, prompt template),
the transcript commands, and the Ctrl+C interrupt/force-quit chord
policy of Table 10.8 — never a single backend command feeding a Table.

The agent is a deterministic fake: a scripted token schedule executed
under ``VirtualClock``. No network, no credentials, no wall clock.

States handled visibly: **empty** (no blocks), **streaming** (loading),
**gap** (degraded stream — INTERRUPTED-GAP marker), **failed** (error
digest), **cancelled** (partial content retained), **stale** (session
idle past 60 s on the virtual clock), **resumed** (snapshot restore with
opt-out content marked unavailable), and **too-small** (viewport below
the 20x5 minimum renders the shared too-small message, AVUI-LAY-007
posture at application level).

Run (Python, from the repository root):

    PYTHONPATH=python python examples/reference/agent_chat_harness/agent_chat_harness.py

With an installed wheel the same script runs without ``PYTHONPATH``.
The run is fully deterministic: virtual clock, no terminal acquisition;
it prints the painted rows of every phase followed by one canonical JSON
summary. Exit codes: 0 success, 1 scenario failure.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from typing import Any

from avui.commands import (
    CommandContext,
    CommandRegistry,
    CommandResult,
    HandlerTier,
    KeyBinding,
    KeymapLayer,
)
from avui.core import Point, Rect, Size
from avui.errors import AvuiError
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.input import make_chord
from avui.layout import DEFAULT_MIN_SIZE, TOO_SMALL_MESSAGE, Length
from avui.persistence.snapshot import (
    SnapshotEnvelope,
    SnapshotSection,
    decode_snapshot,
    encode_snapshot,
)
from avui.render import Canvas, Painter
from avui.runtime import Application, EventEmitter, VirtualClock
from avui.widget import WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import (
    AgentComposer,
    AgentComposerConfig,
    AgentTranscript,
    AgentTranscriptConfig,
    AgentTranscriptModel,
    AgentTranscriptStream,
    Label,
    PromptTemplateAsset,
    PromptTemplateRegistry,
    Stack,
    TranscriptRole,
    TranscriptStatus,
    TranscriptTimestampMode,
)

APP_ID = "agent-chat-harness"
ADDRESS_PREFIX = f"avui://app/{APP_ID}/view/main/widget/"
VIEWPORT = Size(80, 28)
SESSION_ID = "sess_b07r3_chat"
STALE_AFTER_MS = 60_000
FORCE_QUIT_WINDOW_MS = 1_000
SECRET_PATTERN = re.compile(r"(sk-[A-Za-z0-9]{8,}|password[=:]\S+)", re.IGNORECASE)

# Scripted token schedules: (delay_ms from turn start, sequence, text).
TURN_COMPLETE = (
    (20, 0, "The deployment summary "),
    (20, 1, "covers three services: "),
    (20, 2, "edge-router (healthy), "),
    (20, 3, "auth-gateway (degraded "),  # same-frame burst: coalesces
    (20, 4, "since 12:02), "),
    (60, 5, "and the billing worker "),
    (60, 6, "which is idle."),
)
TURN_GAP_FAILED = (
    (20, 0, "Rechecking auth-gateway: "),
    (20, 1, "token refresh returned "),
    (20, 2, "HTTP 503, retrying "),
    (20, 3, "with backoff... "),
    (40, 10, "connection lost"),  # sequences 4..9 go missing
    (40, 11, " mid-retry"),
)
TURN_CANCELLABLE = (
    (20, 0, "Drafting the incident "),
    (20, 1, "report outline: "),
    (2000, 2, "this chunk never arrives before the interrupt"),
)

TOOL_OUTPUT = "\n".join(f"probe {index}: ok" for index in range(24))

_SOURCE = "examples.reference.agent_chat_harness"


@dataclass(frozen=True, slots=True)
class ScriptedTurn:
    """One scripted agent reply."""

    name: str
    schedule: tuple[tuple[int, int, str], ...]
    final_status: TranscriptStatus
    error_digest: str = ""


TURNS = (
    ScriptedTurn("complete", TURN_COMPLETE, TranscriptStatus.COMPLETE),
    ScriptedTurn("gap-failed", TURN_GAP_FAILED, TranscriptStatus.FAILED,
                 "provider: connection lost after sequence gap"),
    ScriptedTurn("cancellable", TURN_CANCELLABLE, TranscriptStatus.COMPLETE),
)


def filter_secret_history(entries: list[str]) -> list[str]:
    """Table 10.10 sensitive-field filter: drop secret-shaped history rows."""

    return [entry for entry in entries if not SECRET_PATTERN.search(entry)]


class ChatHarness:
    """Owns the widget tree, the scripted agent, and the scenario."""

    def __init__(self) -> None:
        self.clock = VirtualClock()
        self.application = Application(APP_ID, self.clock)
        self.emitter = EventEmitter(self.application.next_sequence, self.clock, APP_ID)
        self.commands = CommandRegistry(self.emitter)
        self.focus = FocusManager(self.emitter)
        self.router = EventRouter(self.emitter, self.commands)
        self.router.set_focus_manager(self.focus)
        self.router.set_view_id_provider(lambda: "main")
        self.session_created_ms = self.clock.now_ms

        # Transcript: model owned by the app so snapshots are model-level.
        self.model = AgentTranscriptModel(
            AgentTranscriptConfig(persist_content=False)
        )
        self.transcript = AgentTranscript(
            WidgetConfig("transcript", focusable=True), model=self.model
        )
        self.composer = AgentComposer(
            WidgetConfig("composer", focusable=True),
            AgentComposerConfig(
                max_paste_bytes=4096,
                submission_timeout_ms=30_000,
            ),
        )
        self.composer.set_submission_handler(self._submission)
        self.status = Label("0 blocks · following · no turn running")
        self.heading = Label("Composer (Enter submits · Ctrl+J newline · Alt+Up history)")

        self.templates = PromptTemplateRegistry()
        self.templates.add(
            PromptTemplateAsset(
                "incident_review",
                "Review the {{target}} incident and list blast radius.",
                ("target",),
            )
        )

        self.root = Stack(
            self.status,
            self.transcript,
            self.heading,
            self.composer,
        )
        self.root.set_tracks(
            [
                Length.cells(1),  # session status line
                Length.fill(),  # transcript
                Length.cells(1),  # composer heading
                Length.cells(4),  # composer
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
                prompt_template_registry=self.templates,
            )
        )
        self._register_commands()
        self._bind_keys()
        self.tree.mount_root(self.root)
        self.application.drain(4096)
        self.focus.push_scope(
            ScopeConfig("session", self.root, self.composer), "startup-view"
        )
        self.focus.request_focus(self.composer, "startup")
        self.application.drain(4096)

        # Scripted-agent turn state.
        self.turn_index = -1
        self.active_stream: AgentTranscriptStream | None = None
        self.turn_timers: list[int] = []
        self.chunks_fed = 0
        self.last_batches = 0
        self.interrupt_at_ms: int | None = None
        self.force_quit_opened = False
        self.force_quit_confirmed = False
        self.nothing_to_interrupt_hints = 0
        self._refresh_status()

    # --- commands and keymap ----------------------------------------------

    def _register_commands(self) -> None:
        self.commands.register_command(
            "session.interrupt", "Interrupt the current agent turn (Ctrl+C)"
        )
        self.commands.add_handler(
            "session.interrupt",
            HandlerTier.APPLICATION,
            "",
            None,
            self._interrupt,
        )

    def _bind_keys(self) -> None:
        self.router.keymap.add_binding(
            KeyBinding(
                KeymapLayer.APPLICATION,
                make_chord("c", ("ctrl",)),
                command="session.interrupt",
                provenance=f"{_SOURCE}:session.interrupt",
            )
        )

    # --- scripted agent -----------------------------------------------------

    def _cancel_turn_timers(self) -> None:
        for timer in self.turn_timers:
            self.application.scheduler.cancel(timer)
        self.turn_timers = []

    def _submission(self, draft: str, done: Any) -> Any:
        """SubmissionHandler: append the user block and stream the reply."""

        now = self.clock.now_ms
        self.model.append_block(TranscriptRole.USER, draft, now)
        self.turn_index += 1
        turn = TURNS[self.turn_index % len(TURNS)]
        stream = AgentTranscriptStream(
            self.model,
            TranscriptRole.ASSISTANT,
            now,
            frame_ms=33,
        )
        self.active_stream = stream

        def feed(sequence: int, text: str) -> None:
            current = self.clock.now_ms
            stream.feed(text, sequence, current)
            self.chunks_fed += 1
            stream.flush_due(current)

        for delay, sequence, text in turn.schedule:
            self.turn_timers.append(
                self.application.scheduler.call_later(
                    delay, lambda s=sequence, t=text: feed(s, t)
                )
            )

        def finalize() -> None:
            stream.finish(self.clock.now_ms, turn.final_status, turn.error_digest)
            self.active_stream = None
            self.last_batches = stream.batches
            self._cancel_turn_timers()
            done(turn.final_status is not TranscriptStatus.FAILED,
                 turn.error_digest)

        finalize_delay = max(item[0] for item in turn.schedule) + 40
        self.turn_timers.append(
            self.application.scheduler.call_later(finalize_delay, finalize)
        )

        def cancel() -> None:
            self._cancel_turn_timers()
            self.active_stream = None

        return cancel

    def advance(self, milliseconds: int) -> None:
        self.clock.advance(milliseconds)
        self.application.drain(8192)
        self.application.drain(8192)
        self._refresh_status()

    # --- cancellation chord policy (Table 10.8) -----------------------------

    def _interrupt(self, _context: CommandContext) -> CommandResult:
        """First Ctrl+C semantics: interrupt the turn; idle presses hint."""

        stream = self.active_stream
        if stream is not None or self.composer.submission_pending:
            cancelled = self.composer.cancel_or_clear()
            if stream is not None:
                stream.cancel(self.clock.now_ms)
            self.active_stream = None
            self.interrupt_at_ms = self.clock.now_ms
            self._refresh_status()
            return CommandResult.completed({"interrupted": True,
                                            "submission_cancelled": cancelled})
        # Idle: no-op with status hint; a second press inside the monotonic
        # window opens the force-quit confirmation.
        self.nothing_to_interrupt_hints += 1
        if (
            self.interrupt_at_ms is not None
            and self.clock.now_ms - self.interrupt_at_ms <= FORCE_QUIT_WINDOW_MS
        ):
            self.force_quit_opened = True
            self._refresh_status()
            return CommandResult.completed({"force_quit_confirmation": True})
        self.interrupt_at_ms = self.clock.now_ms
        self._refresh_status()
        return CommandResult.completed({"interrupted": False})

    # --- projection ----------------------------------------------------------

    def _status_text(self) -> str:
        # Chord-policy states are short so they stay visible at 80 columns.
        if self.force_quit_opened:
            return (
                f"{self.model.size} blocks · FORCE-QUIT? "
                "confirm to tear down, any other key stays"
            )
        hint_live = (
            self.nothing_to_interrupt_hints > 0
            and self.interrupt_at_ms is not None
            and self.clock.now_ms - self.interrupt_at_ms <= FORCE_QUIT_WINDOW_MS
        )
        if hint_live:
            return (
                f"{self.model.size} blocks · nothing to interrupt; "
                "press again within 1s to force-quit"
            )
        blocks = self.model.size
        turn = "turn running" if self.active_stream is not None else "no turn running"
        follow = "following" if self.transcript.following else "paused"
        counters = (
            f"dropped={self.model.dropped_blocks}"
            f" gaps={self.model.sequence_gaps}"
        )
        stale = ""
        if self.model.blocks:
            age = self.clock.now_ms - self.model.blocks[-1].timestamp_ms
            if age > STALE_AFTER_MS:
                stale = f" · STALE (idle {age // 1000}s)"
        return f"{blocks} blocks · {follow} · {turn} · {counters}{stale}"

    def _refresh_status(self) -> None:
        self.status.set_text(self._status_text())

    # --- rendering ------------------------------------------------------------

    def arrange(self, viewport: Size) -> None:
        for root in self.tree.roots:
            root.measure(viewport)
            root.arrange(Rect(Point(), viewport))

    def painted_rows(self, viewport: Size) -> list[str]:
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

    def render(self, viewport: Size) -> list[str]:
        """Arrange, paint, and return the too-small-gated projection."""

        if (
            viewport.width < DEFAULT_MIN_SIZE.width
            or viewport.height < DEFAULT_MIN_SIZE.height
        ):
            return [TOO_SMALL_MESSAGE.center(viewport.width).rstrip()]
        self.arrange(viewport)
        return self.painted_rows(viewport)

    # --- session snapshot round trip (Table 10.10 / Schema 10.1) --------------

    def capture_session(self, persist_content: bool) -> bytes:
        """Assemble the ``avui.session/v1`` section inside a snapshot."""

        transcript_fields: dict[str, Any] = {
            "persist_content": persist_content,
            "meta": self.model.persistence_metadata(),
        }
        if persist_content:
            transcript_fields["content"] = self.model.persistence_content()
        history = filter_secret_history(
            list(self.composer.capture_persistence_field("history"))
        )
        section = SnapshotSection(
            "avui.session/v1",
            3,
            {
                "session": {
                    "id": SESSION_ID,
                    "created_ms": self.session_created_ms,
                    "last_active_ms": self.clock.now_ms,
                },
                "transcript": transcript_fields,
                "composer": {
                    "history": history,
                    "draft": None,
                },
                "approvals": {"remembered": []},
                "layout": {"active_view": "main", "splits": []},
                "model": {"provider": "provider:scripted_agent", "parameters": {}},
                "viewport": self.transcript.viewport_state(),
            },
        )
        envelope = SnapshotEnvelope(
            f"snap_{APP_ID}",
            APP_ID,
            self.clock.now_ms,
            "0.0.0",
            {"agent-session": section},
        )
        return encode_snapshot(envelope)

    @staticmethod
    def restore_session(payload: bytes) -> dict[str, Any]:
        """Decode a snapshot and restore transcript/composer/viewport state."""

        envelope = decode_snapshot(payload, expected_app=APP_ID)
        section = envelope.sections["agent-session"]
        if section.schema != "avui.session/v1" or section.version != 3:
            raise ValueError("unexpected agent-session section")
        fields = dict(section.fields)
        transcript_fields = dict(fields["transcript"])
        meta = transcript_fields["meta"]
        content = transcript_fields.get("content")
        model = AgentTranscriptModel(AgentTranscriptConfig())
        model.restore_persistence(meta, content if content is not None else None)
        composer_history = list(fields["composer"]["history"])
        widget = AgentTranscript(WidgetConfig("restored", focusable=True),
                                 model=model)
        widget.restore_viewport_state(fields["viewport"])
        return {
            "model": model,
            "transcript": widget,
            "history": composer_history,
            "persist_content": transcript_fields["persist_content"],
        }

    # --- scenario ----------------------------------------------------------

    def key(self, chord: str) -> None:
        if self.force_quit_opened and chord in {"Esc", "Enter"}:
            # Confirmation is modal: Enter confirms the orderly teardown,
            # Esc stays. Either key consumes the confirmation first.
            self.force_quit_confirmed = chord == "Enter"
            self.force_quit_opened = False
            self._refresh_status()
            return
        self.router.dispatch_input(
            self.emitter.emit("input.key.pressed", {"key": chord})
        )

    def type_text(self, value: str) -> None:
        self.router.dispatch_input(self.emitter.emit("input.text", {"text": value}))

    def run_scenario(self) -> dict[str, Any]:
        frames: dict[str, list[str]] = {}
        frames["empty"] = self.render(VIEWPORT)

        # Turn 1: submit through the composer chord; the reply streams under
        # virtual time with same-frame chunks coalescing into one batch.
        chunks_before = self.chunks_fed
        self.type_text("Summarize the deployment.")
        self.application.drain(4096)
        self.key("Enter")
        self.application.drain(4096)
        self.advance(20)
        frames["streaming"] = self.render(VIEWPORT)
        self.advance(200)
        turn1_batches = self.last_batches
        turn1_chunks = self.chunks_fed - chunks_before
        frames["complete"] = self.render(VIEWPORT)

        # A tool block with long output, collapsed through the model API
        # (the projection folds it to a one-line summary).
        tool_block = self.model.append_block(
            TranscriptRole.TOOL,
            TOOL_OUTPUT,
            self.clock.now_ms,
            TranscriptStatus.COMPLETE,
            tool_name="probe_all",
            call_id="call-1",
            trace_id="trace-1",
        )
        self.application.drain(4096)
        self.model.set_collapsed(tool_block, True)
        self.application.drain(4096)

        # Timestamps toggle through the public widget property (display-only
        # projection change; the model is untouched).
        self.transcript.set_timestamp_mode(TranscriptTimestampMode.RELATIVE)
        self.application.drain(4096)

        # Turn 2: sequence gap then provider failure.
        self.type_text("Recheck auth-gateway.")
        self.application.drain(4096)
        self.key("Enter")
        self.application.drain(4096)
        self.advance(200)
        frames["gap-failed"] = self.render(VIEWPORT)
        # A failed submission deliberately keeps its draft for editing; the
        # operator discards it before composing the next turn.
        self.composer.set_text("")

        # Follow/pause: scroll up pauses follow; new blocks do not move the
        # viewport; resume pins to the newest block again.
        self.transcript.set_follow(False)
        paused_anchor = self.transcript.viewport_state()["anchor_block"]
        appended_while_paused = self.model.size

        # Turn 3: cancellable. Pause follow mid-stream, then interrupt.
        self.type_text("Draft the incident report.")
        self.application.drain(4096)
        self.key("Enter")
        self.application.drain(4096)
        self.advance(60)
        frames["cancelled-streaming"] = self.render(VIEWPORT)
        self.key("ctrl+c")
        self.application.drain(4096)
        self.advance(10)
        frames["cancelled"] = self.render(VIEWPORT)
        cancelled_blocks = [
            block
            for block in self.model.blocks
            if block.status is TranscriptStatus.CANCELLED
        ]
        self.transcript.set_follow(True)
        self.application.drain(4096)

        # Paste policy: control characters stripped, oversize rejected and
        # counted, paste never submits.
        self.composer.set_text("")
        self.composer.paste(
            "paste \x1b[31mred\x07\x00text\nsecond line", bracketed=True
        )
        sanitized_value = self.composer.value
        oversize = "x" * 5000
        oversize_accepted = self.composer.paste(oversize, bracketed=True,
                                                source_bytes=5000)
        still_pending = self.composer.submission_pending
        frames["pasted"] = self.render(VIEWPORT)

        # History recall: previous prompts return without submitting.
        self.composer.set_text("")
        recalled = self.composer.history_previous()
        self.application.drain(4096)

        # Template expansion inserts editable text (no serialized callables).
        self.composer.set_text("")
        expanded = self.composer.expand_template(
            "incident_review", {"target": "auth-gateway"}
        )
        template_value = self.composer.value
        self.composer.set_text("")

        # Idle Ctrl+C: status hint, then a second press inside the monotonic
        # window records the force-quit confirmation path. Move past the
        # window opened by the turn interrupt first so the presses are idle.
        self.advance(FORCE_QUIT_WINDOW_MS + 1)
        self.key("ctrl+c")
        self.application.drain(4096)
        first_idle = self.render(VIEWPORT)
        self.advance(FORCE_QUIT_WINDOW_MS - 100)
        self.key("ctrl+c")
        self.application.drain(4096)
        frames["force-quit"] = self.render(VIEWPORT)
        self.key("Esc")
        self.application.drain(4096)

        # Session snapshot round trip: content opt-out, then opt-in.
        payload_out = self.capture_session(persist_content=False)
        restored_out = self.restore_session(payload_out)
        unavailable_bodies = sum(
            1
            for block in restored_out["model"].blocks
            if not block.content_available
        )
        transcript_out = restored_out["transcript"]
        frames["resumed-no-content"] = [
            row
            for row in self._render_restored(transcript_out)
        ]

        self.transcript.set_persist_content(True)  # audited opt-in
        self.application.drain(4096)
        payload_in = self.capture_session(persist_content=True)
        restored_in = self.restore_session(payload_in)
        content_roundtrip = all(
            original.content == restored.content
            for original, restored in zip(
                self.model.blocks, restored_in["model"].blocks, strict=False
            )
            if original.content_available
        )

        # Stale session marker after the idle window.
        self.advance(STALE_AFTER_MS + 1)
        frames["stale"] = self.render(VIEWPORT)

        # Too-small viewport below the 20x5 minimum.
        frames["too-small"] = self.render(Size(12, 4))

        gap_blocks = [
            block
            for block in self.model.blocks
            if block.status is TranscriptStatus.INTERRUPTED_GAP
        ]
        failed_blocks = [
            block
            for block in self.model.blocks
            if block.status is TranscriptStatus.FAILED
        ]
        summary = {
            "application": APP_ID,
            "blocks": self.model.size,
            "roles": self.model.persistence_metadata()["roles"],
            "chunks_fed": self.chunks_fed,
            "turn1_chunks": turn1_chunks,
            "streaming_batches": turn1_batches,
            "coalesced": turn1_batches < turn1_chunks,
            "sequence_gaps": self.model.sequence_gaps,
            "missing_sequences": self.model.missing_sequences,
            "gap_markers": [block.gap_from for block in gap_blocks],
            "failed_digests": [block.error_digest for block in failed_blocks],
            "cancelled_blocks": [block.id for block in cancelled_blocks],
            "cancelled_kept_content": all(block.content for block in cancelled_blocks),
            "follow_paused_anchor": paused_anchor,
            "appended_while_paused": appended_while_paused < self.model.size,
            "paste_sanitized": sanitized_value,
            "paste_escape_stripped": "\x1b" not in sanitized_value,
            "oversize_rejected": (not oversize_accepted)
            and self.composer.rejected_pastes == 1,
            "paste_never_submits": not still_pending,
            "history_recalled_without_submit": recalled
            and not self.composer.submission_pending,
            "history_entries": list(self.composer.history),
            "secret_history_filtered": all(
                not SECRET_PATTERN.search(entry)
                for entry in restored_out["history"]
            ),
            "template_expanded": expanded and "auth-gateway" in template_value,
            "idle_hint_then_force_quit": self.nothing_to_interrupt_hints >= 2
            and any("FORCE-QUIT?" in row for row in frames["force-quit"]),
            "force_quit_dismissed_stayed": (
                not self.force_quit_opened and not self.force_quit_confirmed
            ),
            "force_quit_frame_shows_confirmation": any(
                "FORCE-QUIT?" in row for row in frames["force-quit"]
            ),
            "idle_first_frame_hint": any(
                "nothing to interrupt" in row for row in first_idle
            ),
            "restored_blocks": restored_out["model"].size,
            "restored_content_unavailable": unavailable_bodies,
            "restored_history": restored_out["history"],
            "content_roundtrip": content_roundtrip,
            "persist_opt_in_audited": self.transcript.persist_content,
            "timestamp_mode": self.transcript.timestamp_mode.value,
            "collapsed_tool_block": self.model.block(tool_block).collapsed,
            "stale_marker": any("STALE" in row for row in frames["stale"]),
            "too_small": frames["too-small"]
            == [TOO_SMALL_MESSAGE.center(12).rstrip()],
            "frames": frames,
        }

        for name in (
            "empty",
            "streaming",
            "complete",
            "gap-failed",
            "cancelled",
            "pasted",
            "force-quit",
            "resumed-no-content",
            "stale",
            "too-small",
        ):
            print(f"--- {name} ---")
            for row in frames[name]:
                print(row)
        return summary

    def _render_restored(self, transcript: AgentTranscript) -> list[str]:
        canvas = Canvas(VIEWPORT)
        painter = Painter(canvas, canvas.bounds)
        transcript.measure(VIEWPORT)
        transcript.arrange(Rect(Point(), VIEWPORT))
        transcript.paint(painter)
        rows = [
            "".join(
                canvas.cell(Point(column, row)).grapheme
                for column in range(VIEWPORT.width)
            ).rstrip()
            for row in range(VIEWPORT.height)
        ]
        return [row for row in rows if row]

    def close(self) -> None:
        self._cancel_turn_timers()
        if self.composer.submission_pending:
            self.composer.cancel_or_clear()
        while self.focus.scope_depth:
            self.focus.pop_scope("harness close")
        self.tree.shutdown_unmount_all()
        self.tree.close()
        self.application.run_shutdown("example complete")


def main() -> int:
    harness = ChatHarness()
    try:
        summary = harness.run_scenario()
    except AvuiError as error:
        print(f"chat harness scenario failed: {error.code}", file=sys.stderr)
        return 1
    finally:
        harness.close()
    print("--- summary ---")
    print(json.dumps(summary, sort_keys=True, ensure_ascii=False, indent=2))
    checks = (
        summary["coalesced"],
        summary["streaming_batches"] >= 1,
        summary["sequence_gaps"] == 1,
        summary["missing_sequences"] == 6,
        len(summary["gap_markers"]) == 1,
        summary["gap_markers"] == [4],
        len(summary["failed_digests"]) == 1,
        len(summary["cancelled_blocks"]) == 1,
        summary["cancelled_kept_content"],
        summary["appended_while_paused"],
        summary["paste_escape_stripped"],
        summary["oversize_rejected"],
        summary["paste_never_submits"],
        summary["history_recalled_without_submit"],
        summary["secret_history_filtered"],
        summary["template_expanded"],
        summary["idle_first_frame_hint"],
        summary["idle_hint_then_force_quit"],
        summary["force_quit_dismissed_stayed"],
        summary["restored_content_unavailable"] > 0,
        summary["restored_blocks"] == summary["blocks"],
        summary["restored_history"] == ["Summarize the deployment."],
        summary["content_roundtrip"],
        summary["persist_opt_in_audited"],
        summary["timestamp_mode"] == TranscriptTimestampMode.RELATIVE.value,
        summary["collapsed_tool_block"],
        summary["stale_marker"],
        summary["too_small"],
    )
    if not all(checks):
        print("chat harness scenario outcomes incomplete", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
