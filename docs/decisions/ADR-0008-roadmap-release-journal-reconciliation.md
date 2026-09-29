# ADR-0008: Honest roadmap and release-journal reconciliation (phases 1–9, MAINT-019)

- **Status:** accepted (coordinator proxy, 2026-09-27; owner ratification — owner-ratified 2026-09-29 (P4: all ok)
  review pending at the B07 batch gate)
- **Date:** 2026-09-27
- **Supersedes / reopens:** none — this record reconciles history against
  AVUI-MAINT-016…020/028 and resolves swarm decision D6 by documentation. It
  reopens no ratified D/C decision and deprecates no requirement ID; the
  obligations themselves are unchanged and remain binding.

## Context and new evidence

The nine-phase roadmap of [file 15, Table 16.12] requires each phase to end
at a gate review whose entry confirmation, exit evidence, and affected master
files are recorded in the traceability matrix and a release journal
(AVUI-MAINT-016/017), phases to run in order (MAINT-016), phases 1–4 to
complete before provider process-isolation hardening begins (MAINT-019), and
phase 9 to execute the release qualification checklist in both
implementations (MAINT-020, AVUI-TEST-009). A git-archaeology audit
(2026-09-27, base `9a8b7308`) established:

1. **No phase-gate review ever occurred, and no release journal exists.**
   Not one gate record, in any form, is committed anywhere in the 794-commit
   history.
2. **The roadmap chapter postdates most of the work it governs.** Spec files
   00–09 entered at `cc909831` (2026-08-25 21:09); files 10–16, including
   file 15, only at `3936fca5` (2026-08-31 21:23). The initial implementation
   push (2026-08-25 → 09-02, 515 commits) delivered phases 1–8 substance
   largely before the governing text was in the repository; the M0 substrate
   commit `133495f8` (21:08) even precedes the spec import by one minute.
3. **MAINT-019 sequencing (swarm decision D6).** Provider/view
   process-isolation hardening began 2026-08-30 04:43 (`729379ce` IPC
   envelope; `802416b0`/`da6e1e8d` isolated workers). The single-process data
   pipeline was complete in substance by 2026-08-29 11:55 (`1b04d41f`) and
   the last phase-4 substance commit is `0823d16e` (2026-08-29 12:47) — the
   build order realized the single-process-first rationale with a ~16-hour
   margin. But "phases 1–4 complete" means gate-passed with recorded
   evidence, no such records exist, and the obligation itself entered the
   repository ~41 hours *after* isolation began. Contemporaneous conformance
   was therefore impossible, and retroactive compliance could only be
   fabricated — which [file 00, §1.2.3] and decision D6 forbid.
4. **Phase 9 is not complete.** AC-21 is qualified with frozen machine
   records (B02-M3) and AC-16 substance exists (B05), but the release
   qualification checklist (Table 17.20 / [file 14, §15.5.1]) was never
   executed, performance gates were never converted from provisional (eight
   Python rows exceed provisional ceilings), the AC-20 union parity gate has
   never run as one gate, and the risk register has no disposition artifact.
5. **A new realization-floor defect** (reported by the coordinator,
   2026-09-27): the Python package fails to import on CPython 3.11
   (`python/avui/runtime/ipc.py`, `IpcHandshakeConfig` `MappingProxyType`
   dataclass defaults), against AVUI-PY-001's 3.11 minimum.

Full evidence: `docs/evidence/b07-g1/phase-gate-audit.md` (nine-phase
entry/exit verdicts: satisfied / currently reconstructed / missing /
impossible-to-prove), `docs/evidence/b07-g1/maint-019-sequencing-record.md`
(sequencing chronology and finding), and
`docs/evidence/b07-g1/scope-adr-and-deferred-status.md` (ADR inventory,
OD-01/MAINT-028 status, spec-file availability map, phase-9 item status,
deferred-owner register, discovered spec discrepancies).

## Decision

### D1. Record the history as it happened; fabricate nothing

The audit's verdicts stand as the official reconciliation: all nine phase
gates are "currently reconstructed" at best (substance demonstrated by
current committed artifacts; no contemporaneous gate record), with the
per-criterion exceptions listed in the phase-gate audit (notably: CI clauses
and never-executed platform tiers are impossible-to-prove and deferred-owner;
AC-18 gate conversion, the AC-20 union gate, the qualification checklist,
and risk-register disposition are missing; phase 9 is open). Batch
integration revisions R116–R122 are what they are — batch integration
records — and are not retroactively renamed phase gates.

### D2. Historical nonconformances acknowledged (not cured)

- **AVUI-MAINT-016:** phases were not executed as gated, ordered phases;
  substance interleaved (e.g., phase-6 declarative work began 2026-08-28
  03:14 before phase-4 Python completion 2026-08-29 12:47; phase-8 agent
  widgets began 2026-08-29 21:56 before phase-7 persistence began
  2026-08-31 21:46).
- **AVUI-MAINT-017:** zero contemporaneous gate reviews; no release journal
  artifact has ever existed.
- **AVUI-MAINT-019:** provider/view process-isolation hardening began
  2026-08-30 04:43 without recorded phases 1–4 closure (D6 finding F2/F4);
  the substance ordering approximately held (F1) but that does not satisfy
  the obligation as written.
- **AVUI-MAINT-018:** conforming in mechanism from 2026-09-03 (ADR-0002…
  0007, same-change-set matrix/spec updates); no ADR process existed in the
  pre-swarm era; the file 10–16 restoration (2026-08-31) has no ADR —
  recorded as an evidence gap rather than a violation, since it restored the
  pre-existing approved master set rather than inventing scope.

### D3. MAINT-019 disposition (resolves swarm decision D6)

The single-process-first rationale was realized in build order; the
procedural precondition was not and cannot be retroactively. Accordingly:
no earlier review is fabricated; the sequencing record is normative history;
the already-landed isolation surfaces (view/widget workers 2026-08-30,
`avui-host` 2026-09-08) stand, covered by reconstructed gate records rather
than reverted; and CG-3 below governs future isolation expansion. The
external plugin isolation boundary remains truthfully absent per ADR-0006.

### D4. Prospective corrective gate (binding from acceptance)

- **CG-1 — Create the release journal.** An append-only release-journal
  artifact (owner: batch integrator; suggested `docs/release-journal.md`)
  with the MAINT-017 fields per entry: phase/gate ID, entry-criteria
  confirmation, exit-criteria evidence with artifact references, affected
  master files, date, and reviewer. Creation is an integration delta; this
  ADR does not add the central file itself.
- **CG-2 — Reconstructed gate reviews.** Execute nine retrospective gate
  reviews from the phase-gate audit tables, each journal entry labeled
  "reconstructed — not contemporaneous" with its verdict set. These restore
  forward traceability; they do not assert the gates were held historically.
- **CG-3 — Isolation sequencing freeze.** No further process-isolation
  expansion (implementing the ADR-0006 external plugin boundary, new
  isolated provider/worker surfaces, or `avui-host` protocol extensions)
  may begin before the CG-2 records for phases 1–5 are accepted; the work
  itself must then carry a journal entry citing those records and its owning
  ADR.
- **CG-4 — Phase-9 qualification must actually run.** Before any 1.0.0
  claim, execute Table 17.20 R1–R14 (file 16) / the [file 14, §15.5.1]
  checklist in both implementations, recording results against requirement
  IDs per AVUI-TEST-009, including: performance-gate conversion runs
  (AC-18), the AC-20 union parity gate, risk-register disposition, and the
  ADR-0005 §5 availability re-check. CI-matrix clauses remain
  DEFERRED-OWNER and are recorded as such, never as passing. The register
  review owed at every phase gate from phase 7 onward (AVUI-MAINT-028) is
  executed as part of the CG-2 reconstructed reviews and CG-4.
- **CG-5 — Scope changes keep the ADR path.** Any semantic scope change
  continues through [file 00, §1.2.3] with same-change-set matrix update
  (MAINT-018), as practiced since B00.

## Affected canonical requirement IDs

AVUI-MAINT-016, AVUI-MAINT-017, AVUI-MAINT-018, AVUI-MAINT-019,
AVUI-MAINT-020, AVUI-MAINT-028 (evidence/process records only — no statement,
applicability, or provenance changed, no ID deprecated); AVUI-TEST-009,
AVUI-TEST-026, AVUI-TEST-028 (referenced as qualification/DoD consumers of
this record). No requirement row is altered by this ADR.

## Affected chapter files

None edited. Two proposed integration deltas discovered by the audit are
recorded for the owning integrator (I07/G2) in
`docs/evidence/b07-g1/scope-adr-and-deferred-status.md` §2: (a) file 16
Table 17.20 R14 states package naming "remains open", superseded by
D-35/ADR-0005 (the closure commit `5c1ca2a5` updated files 00/11/12/15 but
not file 16); (b) file 15 §16.5.2 attaches release qualification to
"(phase 7)" where Table 16.12/MAINT-020 place it in phase 9.

## Migration impact

None to code or configuration. Process artifacts added under
`docs/evidence/b07-g1/`. Integrators must: create the release journal
(CG-1), file the nine reconstructed gate entries (CG-2), enforce CG-3 on
future isolation work, and treat CG-4 as the open phase-9 exit condition.
The Python 3.11 import defect (`python/avui/runtime/ipc.py`) is routed to
the Python-realization owner as a qualification blocker for AC-22/R1.
