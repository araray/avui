# AVUI release journal

Append-only journal of roadmap phase-gate reviews and release-qualification
events, per AVUI-MAINT-017 (fields per entry: phase/gate ID, entry-criteria
confirmation, exit-criteria evidence with artifact references, affected master
files, date, reviewer). Created by the B07 integrator as corrective gate CG-1
of ADR-0008; the nine entries below are the CG-2 reconstructed gate reviews.
**Every CG-2 entry is labeled "reconstructed — not contemporaneous": these
reviews were performed retrospectively on 2026-09-27 from git history and
committed artifacts. None of the gates was held contemporaneously during the
2026-08-25 → 2026-09-02 initial push; that standing MAINT-016/017
nonconformance is recorded in ADR-0008 and is not cured by these entries.**

Verdict vocabulary (fixed, from the B07-G1 audit):
`satisfied` / `currently reconstructed` / `missing` / `impossible-to-prove
(deferred-owner)`.

Primary evidence records:
`docs/evidence/b07-g1/phase-gate-audit.md` (per-criterion tables),
`docs/evidence/b07-g1/maint-019-sequencing-record.md`,
`docs/evidence/b07-g1/scope-adr-and-deferred-status.md`.

---

## Phase 1 gate — Pure core, headless — reconstructed — not contemporaneous

- **Date of review:** 2026-09-27 (substance completed 2026-08-25).
- **Reviewer:** B07 integrator (coordinator proxy; owner ratification pending
  at the B07 gate).
- **Entry criteria:** files 00–02 ratified — *currently reconstructed* (files
  present from `cc909831`, 2026-08-25; no in-repo ratification record);
  ID ledger/tooling — *missing at phase time, currently reconstructed*
  (auditor exists since B00-D5 `31d73ce2`, now PASS over 670 IDs).
- **Exit criteria:** golden harness green — *currently reconstructed*
  (`cpp/tests/golden/data/*.jsonl` from 2026-08-25; native 2409/2409 at R122);
  deterministic headless diff (AC-02 seed) — *currently reconstructed*
  (`06896baa`, `3badcc1c`; formal pack B07-S2 in flight at review time);
  CI unit/property runs — *impossible-to-prove (deferred-owner)*.
- **Affected master files:** 02, 03 (core), 04 (render core) — in repo from
  2026-08-25 21:09.
- **Overall:** reconstructed.

## Phase 2 gate — Backends and runtime — reconstructed — not contemporaneous

- **Date of review:** 2026-09-27 (substance completed 2026-08-28/29).
- **Reviewer:** B07 integrator (coordinator proxy).
- **Entry criteria:** phase-1 gate passed — *impossible-to-prove* (no gate
  ever held; standing nonconformance).
- **Exit criteria:** AC-01/AC-03 on Linux/macOS/Windows — *impossible-to-prove*
  for non-Linux tiers (never executed, owner-deferred); Linux evidence strong
  (backend families both runtimes `9a5fca14`…`e0fdc01f`; B06-R2 real-PTY
  emergency restore 50–201 µs vs 2000 ms budget); PTY fidelity suite —
  *currently reconstructed* (B06-R2; full suite B07-S1 pending); backend
  conformance suites drafted — *satisfied*.
- **Affected master files:** 03, 04, 11, 12 (11/12 only in repo from
  2026-08-31 21:23 — after the phase-2 substance).
- **Overall:** reconstructed; platform tiers impossible-to-prove.

## Phase 3 gate — Focus, layout, widgets — reconstructed — not contemporaneous

- **Date of review:** 2026-09-27 (substance completed 2026-08-26).
- **Reviewer:** B07 integrator (coordinator proxy).
- **Entry criteria:** phase-2 gate passed — *impossible-to-prove*.
- **Exit criteria:** AC-05 — *missing (formal scenario pending; B07-S1)*;
  widget golden corpus × capability profiles — *currently reconstructed*
  (B06-P1 degraded profiles; single sweep B07-S2 scope); baseline widget
  contract checklist — *currently reconstructed* (conformance kits both
  runtimes; custom-widget kit B01-W2).
- **Affected master files:** 04, 05.
- **Overall:** reconstructed.

## Phase 4 gate — Models and tables — reconstructed — not contemporaneous

- **Date of review:** 2026-09-27 (substance completed 2026-08-28/29).
- **Reviewer:** B07 integrator (coordinator proxy).
- **Entry criteria:** phase-3 gate passed — *impossible-to-prove*.
- **Exit criteria:** AC-07 — *missing (formal scenario pending; B07-S3)*;
  100,000-row virtualization measured and gate-converted in TP-HEADLESS-200x60
  — *currently reconstructed* (bench capability exists since B06-Q4 with
  `_VIRTUALIZATION_ROWS = 100_000`; no committed record names the environment
  ID and no Table 15.15 metric was gate-converted).
- **Affected master files:** 05, 06.
- **Overall:** reconstructed.

## Phase 5 gate — Providers and bindings — reconstructed with recorded nonconformance — not contemporaneous

- **Date of review:** 2026-09-27 (substance completed 2026-08-27/29).
- **Reviewer:** B07 integrator (coordinator proxy).
- **Entry criteria:** phase-4 gate passed — *impossible-to-prove; historical
  process nonconformance*; single-process data pipeline complete
  (AVUI-MAINT-019) — *currently reconstructed (substance held; process did
  not)*: pipeline complete `feadaf81`…`1b04d41f` (2026-08-29 11:55) before
  isolation hardening began (`729379ce`, 2026-08-30 04:43), but no gate
  record existed; full chronology in
  `docs/evidence/b07-g1/maint-019-sequencing-record.md`.
- **Exit criteria:** AC-04/AC-11 — *missing (formal packs pending; B07-S3)*;
  backpressure and fuzz corpora clean — *currently reconstructed*
  (backpressure M3c + 2026-08-30 hardening; fuzz targets only since B06-Q2,
  no contemporaneous run record).
- **Affected master files:** 06.
- **Overall:** reconstructed with recorded nonconformance (MAINT-019).

## Phase 6 gate — Declarative runner — reconstructed — not contemporaneous

- **Date of review:** 2026-09-27 (substance completed 2026-08-28/29).
- **Reviewer:** B07 integrator (coordinator proxy).
- **Entry criteria:** phase-5 gate passed — *impossible-to-prove*.
- **Exit criteria:** AC-06/AC-19 — *currently reconstructed* (full CLI matrix
  both runtimes, stable exits, JSON; native dispatcher B01-C1 `51541bc3`;
  formal pack B07-S4 pending); zero-code declarative dashboard — *satisfied*
  (six dashboards in `examples/declarative/`, both runners).
- **Affected master files:** 07. Historical note: Python declarative work
  began 2026-08-28 03:14, before Python phase-4/5 substance completed —
  recorded as MAINT-016 evidence, not repaired.
- **Overall:** reconstructed/satisfied mix.

## Phase 7 gate — Persistence, plugins, devtools — reconstructed — not contemporaneous

- **Date of review:** 2026-09-27 (substance 2026-08-31 → 2026-09-06).
- **Reviewer:** B07 integrator (coordinator proxy).
- **Entry criteria:** phase-6 gate passed — *impossible-to-prove*.
- **Exit criteria:** AC-15/AC-17 — *currently reconstructed* (snapshots,
  migrations, two-phase restore; record/replay per ADR-0003; digest-chained
  audit; formal pack B07-S8 pending); soak assertions — *currently
  reconstructed* (B01-V2 + B06-Q3; no continuous CI cadence, owner-deferred);
  plugin trust corpus — *currently reconstructed* (B03 registries/trust; no
  frozen named corpus artifact).
- **Affected master files:** 13 — entered the repo 2026-08-31 21:23; phase-7
  substance began 21:46 the same day.
- **Overall:** reconstructed.

## Phase 8 gate — MCP/AHP adapters and agent profile — reconstructed — not contemporaneous

- **Date of review:** 2026-09-27 (substance 2026-08-29 → 2026-09-08).
- **Reviewer:** B07 integrator (coordinator proxy).
- **Entry criteria:** phase-7 gate passed — *impossible-to-prove*; control
  plane (file 10) frozen — *currently reconstructed* (file 10 in repo
  2026-08-31 21:23; amended exactly once via ADR-0002 `cf7f1764`; no
  contemporaneous freeze declaration).
- **Exit criteria:** AC-12/13/14 in capability-enabled builds — *currently
  reconstructed* (agent widgets, protocol-neutral control plane, MCP/AHP
  cores/transports/security corpus B04; formal packs B07-S5/S6/S7 pending);
  adapters removable for minimal builds per D-27 — *satisfied* (structured
  `CapabilityError` gating; CMake exclusion).
- **Affected master files:** 09 (from 2026-08-25), 10 (from 2026-08-31).
- **Overall:** reconstructed.

## Phase 9 gate — Hardening and release — OPEN (in progress)

- **Date of this status entry:** 2026-09-27. **This gate has not been passed;
  this is a status entry, not a gate pass.**
- **Reviewer:** B07 integrator (coordinator proxy).
- **Entry criteria:** phase-8 gate passed — *impossible-to-prove* (no gate
  ever held).
- **Exit criteria status:** process-isolation hardening — *currently
  reconstructed* (workers + `avui-host`; external plugin isolation truthfully
  absent per ADR-0006); performance gates AC-18 — *missing* (Table 15.15 all
  provisional; eight Python rows above ceilings at R122; B07-S10 pending);
  security sweeps — *currently reconstructed* (B06-S2 posture; threat-model
  review currency not a dated artifact); parity AC-20 — *missing as a single
  gate* (union corpus never executed as one gate; B07-S10/P1 pending);
  migration AC-21 — *satisfied* (`tests/cli/avui.ac21-results-*.v1.json`,
  both `qualified: true`); ABI/binding smoke AC-16 — *currently
  reconstructed* (B05; formal hostile-corpus run B07-S9 pending); release
  qualification checklist AVUI-MAINT-020 — *missing (never executed)*; risk
  register disposition — *missing*.
- **Affected master files:** 14, 15, 16.
- **Overall:** open. CG-4 of ADR-0008 (execute Table 17.20 / §15.5.1 in both
  implementations, CI clauses DEFERRED-OWNER) is the exit condition.

## Normative firehose evidence note (2026-09-27, post-R3 integration)

The opt-in 500 MiB normative AC-11 run (AVUI_AC11_NORMATIVE=1) has now
been attempted on two hosts with recorded results:

- aithusa (aarch64, 8c/7 GB): CHECK-INPUT-P95 474.9 ms (ceiling 100 ms),
  CHECK-VOLUME shortfall (365 of 500 MiB in the 600 s window), and one
  run-interrupting ProviderError (CHECK-000).
- local x86_64 dev host (4-core pin, idle priority): the declared-set
  assertion reported additional failures beyond CHECK-INPUT-P95 (exact
  list not retained; the artifact directory was ephemeral).

The default pack remains green with exactly {CHECK-INPUT-P95} declared.
The normative volume budget (≈52 MiB/min sustained through the provider
pipeline) has not been met on any available host; this is recorded as an
open performance finding for the owner (see the AVUI-PERF debt rows),
not hidden by widening the declaration. I07 must either capture a
green-except-declared normative run on a host that can sustain the
volume or record the shortfall as a product finding.

## Normative firehose closure (2026-09-28, Warlock, post deep-copy fix)

The opt-in 500 MiB normative AC-11 run completed green-except-declared on
the owner's Warlock host after the commit-path deep-copy elimination
(owner decision 1a=fix): both tests pass, the failing set matches the
declared {CHECK-INPUT-P95} exactly, volume is fully delivered, and no
ProviderError occurs. The earlier shortfalls (aithusa volume gap, local
extra failures) are superseded by this run. The journal's prior finding
is closed; input-lane p95 remains the single declared soak finding.

## P1 input-lane fix outcome (2026-09-29)

Owner chose `fix`. Landed: the input-latency interleave in BOTH queue
implementations (Python + C++, parity; native suite 2411/2411 with the
fairness test updated to interleave semantics). Measured effect on the
developer soak: input p95 385→331 ms — real but insufficient against the
100 ms ceiling. Diagnosis: the interleave bounds a probe's wait to one
provider callback, but a single flood-sample callback (parse + bind +
model update of a large chunk) costs ~300 ms on the pure-Python
single-writer loop. Closing the remaining gap requires chunked/yielding
flood ingestion inside the provider pipeline — a scoped architectural
project — or revising this one ceiling as ADR-0010 did for the bench
rows. CHECK-INPUT-P95 stays the single declared soak finding; the AC-11
pack's declaration machinery already gates it exactly.
