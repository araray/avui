# Tool inspector (reference application)

The fourth agent reference app (Table 16.14 row 12): the
`AgentToolInspector` fed exclusively by a scripted tool stream through
`AgentToolInspectorStream` (an `EventStreamAdapter` with monotonic
sequences). The table pane shows per-call command address, redacted
arguments, status (`running`/`succeeded`/`failed`/`cancelled`),
monotonic duration, bounded stdout/stderr/result previews, error
digest, and trace ID; the detail pane opens the bounded full record
for the selected call; a host `ToolActionService` gates `tool.cancel`
and `tool.retry` through capability checks (a revoked grant fails
closed); and a missing sequence range surfaces as the synthesized
`interrupted` diagnostics row with visible drop accounting.

The tool back end is a deterministic fake event schedule: a probe that
succeeds, a deploy that fails with a secret embedded in its error
digest (redacted before storage — the value never appears in any
frame), a sweep cancelled by the host action, a watcher with oversize
stdout (truncated with dropped-byte accounting) that outlives the
finished stream (the stale state), and a bulk phase that overflows the
bounded capacity (oldest calls evicted with counted drops). No
processes run, no network, no wall clock.

## Run

```sh
# Python (from the repository root)
PYTHONPATH=python python examples/reference/tool_inspector/tool_inspector.py
```

With an installed wheel the same script runs without `PYTHONPATH`. The
run prints phase frames (empty, running, failed-and-gap, detail-failed,
stream-loss, stale, overflow, too-small) followed by one canonical
JSON summary. Exit code 0 only when every scenario outcome holds.

## Test

```sh
cd python && pytest ../examples/reference/tool_inspector -q
```

## Scenario families

AC-AGENT (Table 16.6): the tool-call inspector contract of [file 09,
§10.3.2] — command address, redacted arguments, status, monotonic
duration, bounded previews, error digest, trace correlation, and
cancel/retry as ordinary capability-checked commands (AVUI-AGT-013 —
AC-12 fixtures). AC-OBS (Table 16.6): stream determinism with sequence
gaps and visible drop accounting (AC-17 fixtures). Cited by the
acceptance pack for reference apps once registered (I07).

## Visible states

empty (no calls — the shared empty presentation state), running
(durations tick under virtual time), failed (redacted digest), the
detail pane over the failed call, cancelled, stream-loss (the
`interrupted` diagnostics row after the sequence gap), overflow
(bounded retention with counted evictions), stale (a call still running
after the stream finished), too-small (below the 20x5 minimum; shared
centered message).

## Language coverage

Python is the primary deliverable. The C++ twin is deferred — the
Python realization is the executable specification of this app for the
swarm; follow-up work tracked by I07 (see the final handoff notes).
