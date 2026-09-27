"""Diff review — B07-R3 reference application (Table 16.14 row 13).

Scenario families (Table 16.6, cited by Table 16.14): **AC-AGENT**
(the diff/patch viewer of [file 09, §10.3.3] — AC-12 fixtures) and
**AC-INPUT** (keyboard-complete review actions — AC-05 fixtures). The
reviewer is the specification's consent-adjacent reading surface: a
bounded ``AgentDiffModel`` loaded from a unified diff, projected by
``AgentDiffView`` in inline and side-by-side modes with syntax-agnostic
line classes and intra-line changed spans, hunk-index navigation with
an honest ``hunk N/M`` position, synchronized scrolling, and
``diff.apply``/``diff.reject`` routed through a host
``DiffReviewActionService`` that presents the *same* diff inside the
approval overlay — one rendering, not two — before any decision is
recorded.

The diff corpus is deterministic text: a three-hunk review diff with
intra-line changes across two files, an empty source, and an oversize
diff that overflows the configured hunk bound. No filesystem writes
ever happen — the viewer is read-only by construction and the only
mutation path is the approved command.

States handled visibly: **empty** (no hunks — the shared empty
presentation state), **inline**, **side-by-side** (paired panes,
synchronized scroll), **changed spans**, **approval-pending** (the
apply request presented over the review), **decided** (applied /
rejected), **truncated** (the oversize diff: dropped hunks counted,
apply refused), and **too-small** (below the 20x5 minimum; the shared
centered message).

Run (Python, from the repository root):

    PYTHONPATH=python python examples/reference/diff_review/diff_review.py

With an installed wheel the same script runs without ``PYTHONPATH``.
Deterministic: virtual clock, no terminal acquisition; prints phase
frames then one canonical JSON summary. Exit codes: 0 success, 1
scenario failure.
"""

from __future__ import annotations

import json
import sys
from typing import Any

from avui.commands import (
    CommandContext,
    CommandRegistry,
    CommandResult,
    KeyBinding,
    KeymapLayer,
)
from avui.control import (
    ApprovalOrigin,
    ApprovalOriginKind,
    ApprovalRegistry,
    ApprovalRequest,
    ApprovalRisk,
    ApprovalState,
)
from avui.core import Point, Rect, Size
from avui.errors import AvuiError
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.input import make_chord
from avui.layout import DEFAULT_MIN_SIZE, TOO_SMALL_MESSAGE, Length
from avui.render import Canvas, Painter
from avui.runtime import Application, EventEmitter, VirtualClock
from avui.widget import WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import (
    AgentApproval,
    AgentDiffModel,
    AgentDiffView,
    AgentDiffViewConfig,
    ApprovalPreview,
    ApprovalPreviewKind,
    ApprovalPreviewService,
    DiffReviewActionService,
    DiffReviewRequest,
    DiffViewMode,
    Label,
    Stack,
)

APP_ID = "diff-review"
APP_ADDRESS = f"avui://app/{APP_ID}"
ADDRESS_PREFIX = f"{APP_ADDRESS}/view/main/widget/"
VIEWPORT = Size(110, 30)
PREVIEW_REF = f"{ADDRESS_PREFIX}proposal_under_review"

REVIEW_DIFF = (
    "--- a/src/router.py\n"
    "+++ b/src/router.py\n"
    "@@ -10,7 +10,7 @@ class Router:\n"
    "     def dispatch(self, request):\n"
    "         handler = self.routes.get(request.path)\n"
    "         if handler is None:\n"
    "-            return NotFound(request.path)\n"
    "+            return NotFound(request.path, hint=self.suggest(request))\n"
    "         return handler(request)\n"
    "\n"
    "--- a/src/cache.py\n"
    "+++ b/src/cache.py\n"
    "@@ -40,6 +40,8 @@ class Cache:\n"
    "     def get(self, key):\n"
    "         entry = self.entries.get(key)\n"
    "         if entry is None:\n"
    "+            self.misses += 1\n"
    "+            self.record_miss(key)\n"
    "             return None\n"
    "         return entry.value\n"
    "@@ -80,4 +82,4 @@ class Cache:\n"
    "     def stats(self):\n"
    "         return {\n"
    "-            'hits': self.hits,\n"
    "+            'hits': self.hits, 'misses': self.misses,\n"
    "         }\n"
)

OVERSIZE_DIFF = "".join(
    f"--- a/f{i}.txt\n+++ b/f{i}.txt\n@@ -1,2 +1,2 @@\n-old {i}\n+new {i}\n"
    for i in range(6)
)

_SOURCE = "examples.reference.diff_review"


class ReviewStore(ApprovalPreviewService):
    """Resolves the proposal reference to the diff under review."""

    def __init__(self) -> None:
        self.content = ""
        self.resolutions: list[str] = []

    def resolve(self, canonical_reference: str) -> ApprovalPreview | None:
        self.resolutions.append(canonical_reference)
        if canonical_reference != PREVIEW_REF or not self.content:
            return None
        return ApprovalPreview(
            ApprovalPreviewKind.UNIFIED_DIFF, "Proposed change", self.content
        )


class ReviewActions(DiffReviewActionService):
    """Host route: apply/reject through the approval overlay."""

    def __init__(self, store: ReviewStore, approvals: ApprovalRegistry,
                 clock: VirtualClock) -> None:
        self.store = store
        self.approvals = approvals
        self.clock = clock
        self.decisions: list[dict[str, Any]] = []
        self.counter = 0

    def _pending_apply(self, request: DiffReviewRequest) -> str | None:
        pending = self.approvals.pending_identifiers
        return pending[0] if pending else None

    def can_apply(self, request: DiffReviewRequest,
                  _context: CommandContext) -> bool:
        return bool(request.preview)

    def can_reject(self, request: DiffReviewRequest,
                   _context: CommandContext) -> bool:
        return bool(request.preview)

    def request_apply_approval(self, request: DiffReviewRequest,
                               _context: CommandContext) -> CommandResult:
        self.counter += 1
        record = self.approvals.create(
            ApprovalRequest(
                f"apply-{self.counter}",
                "filesystem.write",
                "apply-patch",
                f"{APP_ADDRESS}/command/diff.apply",
                {"diff_id": request.diff_id, "hunks": request.hunk_count},
                ApprovalOrigin(ApprovalOriginKind.LOCAL, "diff-review"),
                ApprovalRisk.HIGH,
                f"trace-apply-{self.counter}",
                "Apply the reviewed diff to the working tree.",
                preview_ref=PREVIEW_REF,
            )
        )
        self.store.content = request.preview

        def terminal(decided: Any) -> None:
            self.decisions.append(
                {
                    "action": "apply",
                    "approval": decided.request.identifier,
                    "verdict": (
                        decided.verdict.value if decided.verdict else None
                    ),
                }
            )

        self.approvals.set_terminal_sink(record.request.identifier, terminal)
        return CommandResult.completed({"approval": record.request.identifier})

    def request_reject_approval(self, request: DiffReviewRequest,
                                _context: CommandContext) -> CommandResult:
        self.counter += 1
        record = self.approvals.create(
            ApprovalRequest(
                f"reject-{self.counter}",
                "filesystem.write",
                "discard-patch",
                f"{APP_ADDRESS}/command/diff.reject",
                {"diff_id": request.diff_id},
                ApprovalOrigin(ApprovalOriginKind.LOCAL, "diff-review"),
                ApprovalRisk.LOW,
                f"trace-reject-{self.counter}",
                "Discard the reviewed diff without applying it.",
            )
        )

        def terminal(decided: Any) -> None:
            self.decisions.append(
                {
                    "action": "reject",
                    "approval": decided.request.identifier,
                    "verdict": (
                        decided.verdict.value if decided.verdict else None
                    ),
                }
            )

        self.approvals.set_terminal_sink(record.request.identifier, terminal)
        return CommandResult.completed({"approval": record.request.identifier})


class Reviewer:
    """Owns the diff view, the approval route, and the scenario."""

    def __init__(self) -> None:
        self.clock = VirtualClock()
        self.application = Application(APP_ID, self.clock)
        self.emitter = EventEmitter(self.application.next_sequence, self.clock, APP_ID)
        self.commands = CommandRegistry(self.emitter)
        self.focus = FocusManager(self.emitter)
        self.router = EventRouter(self.emitter, self.commands)
        self.router.set_focus_manager(self.focus)
        self.router.set_view_id_provider(lambda: "main")

        self.approvals = ApprovalRegistry(
            APP_ADDRESS, self.application.scheduler, self.emitter
        )
        self.store = ReviewStore()
        self.actions = ReviewActions(self.store, self.approvals, self.clock)
        self.model = AgentDiffModel(
            AgentDiffViewConfig(
                max_hunks=4,
                context_lines=2,
                projection_hunks=2,
                max_projection_lines=64,
            )
        )
        self.diff_view = AgentDiffView(
            WidgetConfig("diff", focusable=True), model=self.model
        )
        self.approval = AgentApproval(WidgetConfig("approval"))
        self.status = Label("no diff loaded")
        self.heading = Label(
            "Diff review (]/[ hunks · m mode · a apply · r reject · "
            "diff.scroll.line/page)"
        )
        self.root = Stack(self.status, self.heading, self.diff_view,
                          self.approval)
        self.root.set_tracks(
            [
                Length.cells(1),  # status line
                Length.cells(1),  # heading
                Length.fill(),  # diff view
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
                diff_review_action_service=self.actions,
            )
        )
        self.tree.attach_approval_services(self.approvals, self.store)
        self._bind_keys()
        self.tree.mount_root(self.root)
        self.drain()
        self.focus.push_scope(
            ScopeConfig("review", self.root, self.diff_view), "startup-view"
        )
        self.focus.request_focus(self.diff_view, "startup")
        self.drain()
        self._refresh_status()

    # --- keymap: keyboard-complete review -------------------------------------

    def _bind_keys(self) -> None:
        for base, command in (
            ("]", "diff.hunk.next"),
            ("[", "diff.hunk.previous"),
            ("m", "diff.mode.toggle"),
            ("a", "diff.apply"),
            ("r", "diff.reject"),
        ):
            self.router.keymap.add_binding(
                KeyBinding(
                    KeymapLayer.APPLICATION,
                    make_chord(base),
                    command=command,
                    provenance=f"{_SOURCE}:{command}",
                )
            )

    # --- helpers -----------------------------------------------------------------

    def drain(self) -> None:
        for _pass in range(6):
            self.application.drain(8192)

    def command(self, name: str, args: dict[str, Any] | None = None) -> CommandResult:
        return self.commands.invoke(
            name,
            args or {},
            CommandContext(target=self.diff_view, view_id="main",
                           scope_id="review"),
        )

    def key(self, chord: str) -> None:
        self.router.dispatch_input(
            self.emitter.emit("input.key.pressed", {"key": chord})
        )

    def decide(self, allow: bool) -> CommandResult:
        return self.commands.invoke(
            "approval.allow" if allow else "approval.deny",
            {},
            CommandContext(scope_id=self.approval.overlay_root_id),
        )

    def _refresh_status(self) -> None:
        if self.model.retained_hunks == 0:
            self.status.set_text("no diff loaded")
            return
        position = f"hunk {self.diff_view.current_hunk_index + 1}/{self.model.total_hunks}"
        flags = []
        if self.model.truncated:
            flags.append(
                f"TRUNCATED (dropped hunks={self.model.dropped_hunks})"
            )
        if self.approvals.pending_identifiers:
            flags.append("approval pending")
        self.status.set_text(
            f"{position} · mode={self.diff_view.mode.value} · "
            f"hunks={self.model.retained_hunks}/{self.model.total_hunks}"
            + (f" · {' · '.join(flags)}" if flags else "")
        )

    # --- rendering -----------------------------------------------------------------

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

    # --- scenario ---------------------------------------------------------------------

    def run_scenario(self) -> dict[str, Any]:
        frames: dict[str, list[str]] = {}
        frames["empty"] = self.render(VIEWPORT)
        empty_state = self.diff_view.presentation_state

        # Load the review diff: three hunks across two files, intra-line
        # changes included.
        self.model.load_unified(REVIEW_DIFF, "review-1", "trace-review-1")
        self.drain()
        self._refresh_status()
        review_total_hunks = self.model.total_hunks
        review_changed_span_count = sum(
            1
            for hunk in self.model.hunks
            for line in hunk.lines
            if line.changed_span is not None
        )
        frames["inline"] = self.render(VIEWPORT)
        inline_position = "hunk 1/3"

        # Intra-line changed spans are computed from the diff itself.
        changed_spans = [
            (hunk.identifier, line.changed_span)
            for hunk in self.model.hunks
            for line in hunk.lines
            if line.changed_span is not None
        ]

        # Side-by-side projection: paired panes, removed left / added right.
        self.command("diff.mode.toggle")
        self.drain()
        self._refresh_status()
        frames["side-by-side"] = self.render(VIEWPORT)
        side_mode = self.diff_view.mode is DiffViewMode.SIDE_BY_SIDE
        old_text = self.diff_view.old_view.export_text
        new_text = self.diff_view.new_view.export_text

        # Synchronized scrolling in side mode.
        scrolled = self.command("diff.scroll.line", {"delta": 3})
        self.drain()
        sync_scroll = (
            self.diff_view.old_view.scroll_line_id
            == self.diff_view.new_view.scroll_line_id
        )
        self.command("diff.scroll.page", {"pages": -1})
        self.drain()

        # Hunk-index navigation with honest position reporting; the index
        # clamps at the ends.
        self.command("diff.hunk.next")
        self.drain()
        self._refresh_status()
        at_second = self.diff_view.current_hunk_index == 1
        self.command("diff.hunk.next")
        self.drain()
        at_third = self.diff_view.current_hunk_index == 2
        clamped = self.command("diff.hunk.next").status.value != "completed"
        back = self.command("diff.hunk.previous")
        self.drain()
        nav_back_index = self.diff_view.current_hunk_index
        frames["hunk-3"] = self.render(VIEWPORT)

        # Keyboard path: ']' and 'm' drive the same semantic commands through
        # the keymap while the view holds focus.
        self.key("]")
        self.drain()
        keyboard_next = self.diff_view.current_hunk_index == 2
        self.key("m")
        self.drain()
        keyboard_mode = self.diff_view.mode is DiffViewMode.INLINE
        self.key("m")
        self.drain()

        # Apply: routes through the approval overlay; the preview resolves to
        # the very diff under review (one rendering, not two).
        applied_request = self.command("diff.apply")
        self.drain()
        self._refresh_status()
        frames["approval-pending"] = self.render(VIEWPORT)
        approval_presented = (
            self.approvals.find("apply-1") is not None
            and self.approvals.find("apply-1").state is ApprovalState.PRESENTED
            and self.approval.diff_view.model.total_hunks == 3
        )
        self.decide(True)
        self.drain()
        self._refresh_status()
        frames["applied"] = self.render(VIEWPORT)

        # Reject: routes through the overlay and is denied — nothing applies.
        self.model.load_unified(REVIEW_DIFF, "review-2", "trace-review-2")
        self.drain()
        rejected_request = self.command("diff.reject")
        self.drain()
        self.decide(False)
        self.drain()
        self._refresh_status()

        # Empty source: honest empty state, apply refused.
        self.model.load_unified("", "empty", "trace-empty")
        self.drain()
        self._refresh_status()
        frames["empty-diff"] = self.render(VIEWPORT)
        empty_apply = self.command("diff.apply")

        # Oversize: six hunks against a bound of four — dropped hunks are
        # counted, the model is truncated, and apply is refused outright.
        self.model.load_unified(OVERSIZE_DIFF, "oversize", "trace-oversize")
        self.drain()
        self._refresh_status()
        frames["oversize"] = self.render(VIEWPORT)
        oversize_apply = self.command("diff.apply")

        # Export round trip: the bounded representation re-loads identically.
        exported = self.model.export_unified
        round_trip = AgentDiffModel()
        round_trip.load_unified(exported, "round-trip", "trace-round-trip")

        # Too-small viewport below the 20x5 minimum.
        frames["too-small"] = self.render(Size(12, 4))

        summary = {
            "application": APP_ID,
            "empty_state": empty_state,
            "empty_apply_refused": empty_apply.status.value != "completed",
            "inline_position": inline_position,
            "hunk_count": review_total_hunks,
            "review_hunks": 3,
            "changed_span_count": review_changed_span_count,
            "changed_spans": [
                [hunk_id, span.start, span.end]
                for hunk_id, span in changed_spans
            ],
            "side_mode": side_mode,
            "side_removed_visible": "NotFound(request.path)" in old_text,
            "side_added_visible": "hint=self.suggest(request))" in new_text,
            "scroll_synchronized": sync_scroll,
            "scroll_command": scrolled.status.value == "completed",
            "nav_second": at_second,
            "nav_third": at_third,
            "nav_clamped_at_end": clamped,
            "nav_back": back.status.value == "completed" and nav_back_index == 1,
            "keyboard_next": keyboard_next,
            "keyboard_mode": keyboard_mode,
            "apply_routed": applied_request.status.value == "completed",
            "approval_presented_same_diff": approval_presented,
            "preview_resolutions": list(self.store.resolutions),
            "applied_verdict": (
                self.actions.decisions[0]["verdict"]
                if self.actions.decisions
                else None
            ),
            "reject_routed": rejected_request.status.value == "completed",
            "rejected_verdict": (
                self.actions.decisions[-1]["verdict"]
                if len(self.actions.decisions) > 1
                else None
            ),
            "oversize_dropped_hunks": self.model.dropped_hunks,
            "oversize_truncated": self.model.truncated,
            "oversize_apply_refused": oversize_apply.status.value != "completed",
            "export_round_trip_hunks": round_trip.total_hunks,
            "too_small": frames["too-small"]
            == [TOO_SMALL_MESSAGE.center(12).rstrip()],
            "frames": frames,
        }

        for name in (
            "empty",
            "inline",
            "side-by-side",
            "hunk-3",
            "approval-pending",
            "applied",
            "empty-diff",
            "oversize",
            "too-small",
        ):
            print(f"--- {name} ---")
            for row in frames[name]:
                print(row)
        return summary

    def close(self) -> None:
        while self.focus.scope_depth:
            self.focus.pop_scope("review close")
        self.tree.shutdown_unmount_all()
        self.tree.close()
        self.approvals.close()


def main() -> int:
    reviewer = Reviewer()
    try:
        summary = reviewer.run_scenario()
    except AvuiError as error:
        print(f"diff review scenario failed: {error.code}", file=sys.stderr)
        return 1
    finally:
        reviewer.close()
    print("--- summary ---")
    print(json.dumps(summary, sort_keys=True, ensure_ascii=False, indent=2))
    checks = (
        summary["empty_state"] == "empty",
        summary["empty_apply_refused"],
        summary["hunk_count"] == 3,
        summary["changed_span_count"] >= 2,
        len(summary["changed_spans"]) >= 2,
        summary["side_mode"],
        summary["side_removed_visible"],
        summary["side_added_visible"],
        summary["scroll_synchronized"],
        summary["scroll_command"],
        summary["nav_second"],
        summary["nav_third"],
        summary["nav_clamped_at_end"],
        summary["nav_back"],
        summary["keyboard_next"],
        summary["keyboard_mode"],
        summary["apply_routed"],
        summary["approval_presented_same_diff"],
        summary["preview_resolutions"] == [PREVIEW_REF],
        summary["applied_verdict"] == "allow",
        summary["reject_routed"],
        summary["rejected_verdict"] == "deny",
        summary["oversize_dropped_hunks"] == 2,
        summary["oversize_truncated"],
        summary["oversize_apply_refused"],
        summary["export_round_trip_hunks"] == 4,
        summary["too_small"],
    )
    if not all(checks):
        print("diff review scenario outcomes incomplete", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
