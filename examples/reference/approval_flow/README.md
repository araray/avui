# Approval flow (reference application)

The third agent reference app (Table 16.14 row 11): the
`AgentApproval` dialog driven over the real `ApprovalRegistry`. Every
request is an addressable control object whose lifecycle is exactly
Tables 10.5–10.6 of [file 09, §10.3.1]; the dialog is the single modal
presenter; decisions go through the semantic commands
(`approval.allow` with a scope argument, `approval.deny`,
`approval.cycle_scope`, `approval.toggle_details`, `diff.hunk.next` /
`diff.hunk.previous`) and the `Esc` keybinding, which denies and never
allows. Every transition lands in the operator `AuditLog` correlated by
trace ID and approval address; the mutating request renders its unified
diff through the embedded `AgentDiffView` so the operator reviews one
rendering.

Lifecycle paths exercised end to end under virtual time: request →
present → approve once; deny via command and via `Esc`; **timeout**
with the visible countdown and the deny default (`via:
timeout-default`); **remembered scope** under a trusted posture
(offered in the scope cycle, granted, visible in the policy
inspection, then revoked); **queued** requests (one modal at a time);
a **policy** decision on a `REQUESTED` record (`via: policy`);
**withdrawal** by the requester (no grant issued); and rejection of an
operator decision on a non-presented record — a transition outside
Table 10.6 is diagnosed, never silently applied.

Requesters are deterministic fakes (filesystem write with diff
preview, network fetch, process execution); sensitive argument values
are redacted to `[REDACTED]` before presentation. No network, no
credentials, no wall clock.

## Run

```sh
# Python (from the repository root)
PYTHONPATH=python python examples/reference/approval_flow/approval_flow.py
```

```sh
# C++ twin (against a built or installed AVUI package)
cmake -S examples/reference/approval_flow -B build-approval-flow \
      -DCMAKE_BUILD_TYPE=Debug -DCMAKE_PREFIX_PATH=<avui-install>
cmake --build build-approval-flow -j4
./build-approval-flow/approval_flow
```

Both realizations print phase frames (idle, details-collapsed,
presented, queued, queued-presented, countdown, remembered-scope,
preview-unavailable, too-small) followed by one canonical JSON summary.
Exit code 0 only when every scenario outcome holds.

## Test

```sh
cd python && pytest ../examples/reference/approval_flow -q
```

## Scenario families

AC-AGENT (Table 16.6): the approval overlay lifecycle with deny and
timeout blocking execution and correlated audit
(AVUI-AGT-009/010/011/012 — AC-12 fixtures). AC-SEC (Table 16.6):
redaction before presentation and policy redaction in audit records
(AC-08 fixtures). Cited by the acceptance pack for reference apps once
registered (I07).

## Visible states

idle (no approvals pending), presented (risk label, capability,
redacted arguments, origin identity, argv, countdown), details
collapsed, queued (a second request waits while one is modal),
preview-unavailable (a stale reference degrades honestly), timed-out,
withdrawn, too-small (below the 20x5 minimum; shared centered
message).

## Language coverage

Python (primary) and the C++ twin (`approval_flow.cpp` +
`CMakeLists.txt`), both verified headlessly: the lifecycle paths
(present/allow-once/deny/queue/timeout/remembered/revoke/withdraw/
invalid-transition) run in both realizations.
