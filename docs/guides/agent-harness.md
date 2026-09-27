# Building agent harnesses with AVUI

The agent-profile widget set and the session/approval machinery. The
reference applications under `examples/reference/` (R3 set) demonstrate
every surface below headlessly with deterministic fake agents — no
credentials, no network.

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
reconstructs the full decision sequence. See the AC-12 pack for the
worked matrix (approve/deny/timeout/remembered/revoke) — all asserted
through the public surfaces.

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
