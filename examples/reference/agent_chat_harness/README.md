# Agent chat harness (reference application)

The first agent reference app (Table 16.14 row 9): a complete agent
chat session over ordinary AVUI public surfaces — **streamed transcript**
(`AgentTranscript` + `AgentTranscriptStream` over the token adapter with
frame-cadence coalescing and sequence-gap markers), **composer**
(`AgentComposer` with an async, cancellable submission handler, bounded
paste sanitization, history ring, and prompt templates), **cancellation
chord policy** (Table 10.8: `Ctrl+C` interrupts the running turn via the
composer's submission cancellation and marks the block `CANCELLED` with
partial content retained; an idle press shows a status hint; a second
press within one monotonic second raises the force-quit confirmation),
and **session persistence** (an `avui.snapshot/v1` envelope carrying the
`avui.session/v1` version-3 profile section of Schema 10.1, restored
into a fresh model with opt-out content marked `[content unavailable]`
and opt-in content byte-identical).

The agent back end is a deterministic fake: a scripted token schedule
executed under `VirtualClock` (same-frame chunks coalesce; sequences
4..9 go missing to produce the `INTERRUPTED-GAP` marker; one turn fails
with a bounded error digest). No network, no credentials, no wall clock.

## Run

```sh
# Python (from the repository root)
PYTHONPATH=python python examples/reference/agent_chat_harness/agent_chat_harness.py
```

With an installed wheel the same script runs without `PYTHONPATH`. The
run prints every phase frame (empty, streaming, complete, gap-failed,
cancelled, pasted, force-quit, resumed-no-content, stale, too-small)
followed by one canonical JSON summary. Exit code 0 only when every
scenario outcome holds.

## Test

```sh
cd python && pytest ../examples/reference/agent_chat_harness -q
```

## Scenario families

AC-AGENT (Table 16.6): transcript streaming through the streaming
primitives (AVUI-AGT-004/005/021), cancellation chord policy
(AVUI-AGT-016/017), composer contract (AVUI-AGT-006/007). AC-PERSIST
(Table 16.6): session snapshot fields and sensitivity classes of Table
10.10 with the default-off transcript content opt-in (AVUI-AGT-018/020).
Cited by the acceptance pack for reference apps once registered (I07).

## Visible states

empty (no blocks), streaming (loading), gap (degraded stream marker),
failed (error digest), cancelled (partial content retained), stale
(idle past 60 s on the virtual clock), resumed (snapshot restore with
content distinctly unavailable), too-small (below the 20x5 minimum;
the shared centered message, quit still routed).

## Language coverage

Python is the primary deliverable. The C++ twin is deferred — the
Python realization is the executable specification of this app for the
swarm; follow-up work tracked by I07 (see the final handoff notes).
