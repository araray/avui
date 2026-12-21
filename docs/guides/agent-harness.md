# Building agent harnesses with AVUI

[![A transcript with a live draft](../assets/diagrams/agent.svg)](../assets/diagrams/agent.png)

See [Wairu NEXT](https://x-y.dev/projects/wairu/next/) for a working
console with four views. The [reference applications](../../examples/reference/)
use simulated agents so you can explore transcripts, approvals and
session changes offline without a provider account.

## The widget set (`avui.widgets`)

- **AgentTranscript / AgentTranscriptModel** — append-only,
  block-bounded transcript with drop-oldest retention, revision
  counting, and optional persisted content. Stream token batches as they
  arrive; the model bounds blocks, bytes, and lines.
- **AgentComposer** (a TextArea specialization) — bounded input with
  submit semantics; pair with the transcript for a complete chat loop.
- **AgentApproval** (a Dialog) — the consent surface over the real
  approval registry: request → allow-once/deny/timeout, remembered
  scopes, withdrawal on cancellation, and the exact ratified
  force-quit prompt on the interrupt chord.
- **AgentToolInspector** — tool detail/semantic/diagnostics panes over
  a bounded inspector stream with stale-state reporting.
- **AgentDiffView / AgentDiffModel** — bounded unified-diff model,
  inline and side-by-side projections, changed-span navigation,
  keyboard-complete review.
- **OperationsPalette** — one live catalog over commands, aliases,
  providers, and widgets with disabled reasons and typed argument entry
  (sensitive input redacted).

## From a speaker to a decision

[![A task graph with dependencies and the selected task](../assets/screens/agent_task_graph.png)](../reference/components.md#agent-graph)

Use `AgentGraph` when a task can depend on another. A transcript gives
chronology. The graph gives dependency order. An inspector holds tool-call
detail. One operation can affect all three, so carry a trace ID and a
separate stable ID for every task, call and block. Reusing a display label
as a key makes two agents called “Review” indistinguishable.

1. Attach speaker metadata when appending a transcript block. Preserve
   the original label on historical blocks even if the roster changes.
2. Update the [participant directory](../../python/avui/widgets/agent_participants.py)
   through `apply_snapshot`. A `ParticipantPane` exposes a selected entry
   and selected speaker IDs. Re-resolve the intended ID against the latest
   directory before routing. The [native tests](../../cpp/tests/widgets/test_agent_participants.cpp)
   and [Python tests](../../python/tests/test_widgets_agent_participants.py)
   cover these library surfaces. The pane has no separate entry in the
   35-name declarative widget catalog.
3. Record a tool call with its own ID and monotonic start. Append output
   under that ID, then finish it once. Preserve the difference between
   cancellation of a request and successful completion of its effect.
4. To show a decision, mount the presenter before creating a registry
   request. Include the real target and the proposed effect. Revalidate
   scope and expiry before acting. The [worked example](../reference/components.md#agent-approval)
   creates a local request and leaves it pending. It performs no write.

![The gallery’s pending approval with origin and consequence](../assets/widgets/agent-approval.png)

## Sessions and cancellation

The runtime's interrupt controller drives the agent loop: the first
press cancels the foreground scope (withdrawing any pending approval);
a second press inside the one-second window opens the force-quit
confirmation; idle presses hint. Everything runs under virtual time in
tests — `HeadlessHarness` plus `VirtualClock` from `avui.testing` —
so harness tests are deterministic and wall-clock free.

## Approvals and audit

Destructive tool calls park on `consent.required` with the approval
address; the audit chain correlates `transcriptBlockId`/`toolCallId`
with payload digests and redacted argument paths. One trace ID
reconstructs the full decision sequence. Exercise approvals, denials, timeouts and
revocation separately. A remembered decision should apply only to the
request scope for which it was granted.

## The reference applications

- `examples/reference/agent_chat_harness/` — streamed transcript +
  composer + session persistence + cancellation
- `examples/reference/interactive_repl/` — REPL over the operations
  palette
- `examples/reference/approval_flow/` — the full approval lifecycle
- `examples/reference/tool_inspector/` — inspector over a scripted
  stream
- `examples/reference/diff_review/` — side-by-side keyboard review

Each declares its scenario families in its README and ships a headless
test.

## What to read next

- `docs/reference/api-python.md` — classified signatures for every widget
- `docs/guides/security.md` — grants/consent/redaction in depth

## Color the speaker and distinguish failed replies in Python

A projected `AgentTranscript` header takes its color from the block's role and status. Use an `agent-transcript` class rule with parts such as `role-user`, `role-assistant`, `role-tool` and `role-system`. A status part changes the fields that differ from the base style. Attributes combine. For example, the following rule gives a streaming assistant the speaker's blue and the status weight. After failure the header turns red.

```python
from avui.render import Attr, Color
from avui.style import ClassRule, ColorRef, StylePatch, Theme, compile_theme

rule = ClassRule("agent-transcript", parts=(
    ("role-assistant", StylePatch(fg=ColorRef(color=Color.rgb(65, 185, 255)))),
    ("status-streaming", StylePatch(attrs=Attr.BOLD)),
    ("status-failed", StylePatch(fg=ColorRef(color=Color.rgb(255, 128, 115)))),
))
result = compile_theme(Theme(name="review", version="1", class_rules=[rule]))
assert result.theme is not None
```

Apply the compiled result with `app.set_theme(result.theme)`. The header uses its projected line ID. A message containing a line that looks like a header remains message text. Explicit line decorations, highlighting, search and selection follow the ordinary `TextView` paint order. The projection forgets old header styles on eviction or reset. This behavior is specific to the Python widget.


## Restore a selection before first layout

An agent harness often creates an inspector with an existing selection. With the Python `ListView`, `TreeView` and `Table` you can load the model, select the intended row or child and mount the widget. Automatic cursor scrolling waits for a nonzero viewport. Previously a list that would have fit completely could start on its third row after preselection. The first actual arrangement now keeps the earlier rows in view when they fit. Later resizes still bring the cursor into view. Keep a stable item key in the host when the underlying results can reorder.

## Keep an overview aligned with a task graph

When a summary and an `AgentGraph` share a cursor, make the graph the
focus owner. Project visible members by stable task ID. Invalidate the
summary when its selection or data changes, including while motion is
off. A partial commit can reach one view before another. The
[frame pipeline](architecture.md#5-trace-paint-commit-and-repair) retains
the exact delivered cells so a second invalidation can catch up.

The [Wairu NEXT operator walkthrough](https://github.com/araray/wairu/blob/main/docs/guides/next-views.md)
shows a working example. Follow the selected member across the progress
grid, the graph and the bird margin. Notice how a previous attempt under
a worker stays available for inspection without adding another worker to
the total. The [screen authoring guide](https://github.com/araray/wairu/blob/main/docs/guides/next-theme-authoring.md)
describes how the same workspace keeps a pending approval across a view
change.
