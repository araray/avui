# Interactive REPL (reference application)

The second agent reference app (Table 16.14 row 10): a REPL-style loop
over the operations palette on ordinary AVUI public surfaces — typed
command entry in an `AgentComposer` prompt whose lines are parsed into
command + JSON arguments, invocation through
`OperationsPaletteCommandPolicy` (capability checks, operator audit,
routing through the real `ApprovalRegistry` and the `AgentApproval`
overlay), the `CommandPalette` projection through
`OperationsPaletteBinding` (shared tag/ID/name query, enablement with
disabled reasons, capability warnings, bounded recent-actions list),
palette-driven invocation with the typed argument-entry form, and an
optional REPL completion adapter (`ReplAdapterRegistry` +
`AgentCompletionRegistry`) that answers asynchronously under virtual
time within its budget.

The back end is a deterministic fake command registry (echo, network
fetch, secret read, failing probe, offline helper). No network, no
credentials, no wall clock — approval decisions are scripted operator
actions under `VirtualClock`.

## Run

```sh
# Python (from the repository root)
PYTHONPATH=python python examples/reference/interactive_repl/interactive_repl.py
```

With an installed wheel the same script runs without `PYTHONPATH`. The
run prints phase frames (boot, filtered, echo, approval-presented,
denied, approved, secret-approval, degraded, disabled-visible,
palette-entry, too-small) followed by one canonical JSON summary. Exit
code 0 only when every scenario outcome holds.

## Test

```sh
cd python && pytest ../examples/reference/interactive_repl -q
```

## Scenario families

AC-AGENT (Table 16.6): the safe command palette of [file 09, §10.5.3] —
search through the shared query engine, enablement display with
reasons, typed-argument validation before invocation, capability-gated
commands routed through the approval overlay (AVUI-AGT-023) — and the
optional REPL adapters of §10.5.2 (AVUI-AGT-022). AC-INPUT (Table
16.6): typed entry, keyboard activation through the palette. Cited by
the acceptance pack for reference apps once registered (I07).

## Visible states

empty (no output), filtered (palette query), pending (approval
presented modally over the REPL), denied/approved (palette outcomes
with a session-scoped remembered grant), degraded (handler failure
with a bounded sanitized diagnostic), disabled (offline command with
its reason, visible but not executable), redacted (sensitive argument
masked as `[REDACTED]` in the approval and the audit), too-small
(below the 20x5 minimum; shared centered message).

## Language coverage

Python is the primary deliverable. The C++ twin is deferred — the
Python realization is the executable specification of this app for the
swarm; follow-up work tracked by I07 (see the final handoff notes).
