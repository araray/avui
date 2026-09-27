# MAINT-019 provider-isolation sequencing record (swarm decision D6)

Audit date: 2026-09-27. Tree: `swarm/b07-g1` at base `9a8b7308`.

## The normative obligation

`docs/specs/15-acceptance-roadmap-migration.md`, Table 16.13:

> AVUI-MAINT-019 — Phases 1–4 (pure core through models/ tables) MUST
> complete before process-isolation hardening of providers begins,
> realizing the single-process-first sequencing rationale of [SRC-B §17].

Phase completion is defined by MAINT-016 (exit criteria evidenced by passing
artifacts recorded in the traceability matrix) and MAINT-017 (phase-gate
review recorded in the release journal). "Complete" therefore means
*gate-passed with recorded evidence*, not merely "the code exists".

Swarm decision D6 (`/av/repos/docs/avui/swarm/06-owner-decisions.md`)
pre-assigns the resolution method: record what is provable, acknowledge any
nonconformance, define a prospective corrective gate; never rewrite history
or fabricate an earlier review.

## Distinguishing three work classes (definitions fixed for this record)

1. **Process providers** — spawning argv command sources as child processes
   managed by the in-process provider framework. This is phase-5 scope
   itself ("process providers (argv default)") and carries no MAINT-019
   obligation.
2. **Process-isolation hardening** — moving execution of views, widgets, or
   providers into supervised isolated worker processes with a bounded IPC
   envelope, handshake, lifecycle supervision, and teardown ownership; plus
   the later out-of-process host mode. This is the MAINT-019 subject.
3. **External plugin isolation** — a separate optional boundary, deferred by
   design (AVUI-PLG-014) and dispositioned truthfully-absent by ADR-0006
   (proposed, 2026-09-06). Not the MAINT-019 subject.

## Chronology (commit SHA, author date, content)

Phase 1–4 substance (single-process core through models/tables):

| SHA | Date | Content |
|---|---|---|
| `133495f8` | 2026-08-25 21:08 | C++ M0 core substrate (before the spec import at 21:09) |
| `87ddcc67` | 2026-08-25 23:50 | M1 complete (render/text/headless/frame pipeline) |
| `2eccb35a` | 2026-08-26 23:40 | M2 complete (tags/style/layout/focus/input/events) |
| `feadaf81` | 2026-08-27 11:08 | M3b provider layer — manager, FSM, core providers (class 1: process *providers* are phase-5 scope; single-process) |
| `0f73ce67` | 2026-08-27 13:17 | M3c process execution, parsers, buffers, backpressure (class 1) |
| `95b37347` | 2026-08-27 14:33 | M3d model layer, binding engine |
| `f9c0a40c` | 2026-08-28 01:57 | C++ Table (AVUI-WID-020) |
| `f69e538d` | 2026-08-28 19:13 | C++ staged virtualized tree view |
| `990c37e1` | 2026-08-29 05:52 | Python collection virtualization substrate (AVUI-DAT-031) |
| `4621a784` | 2026-08-29 06:31 | Python bounded table model (AVUI-DAT-025) |
| `89aede8f` | 2026-08-29 06:58 | Python native table widget (AVUI-WID-018) |
| `d4f224b4` | 2026-08-29 12:33 | Python indexed tree model (AVUI-WID-022) |
| `0823d16e` | 2026-08-29 12:47 | Python native tree view — **last phase-4 substance commit** |

Phase-5 substance (single-process data pipeline; completed before isolation):

| SHA | Date | Content |
|---|---|---|
| `bb9a7a19` | 2026-08-29 07:39 | Python native provider runtime |
| `f3f5e420`…`b9e7e5ed` | 2026-08-29 09:53–10:30 | bounded file/system/channel/combined providers |
| `3aa3a6ab`…`cbed601f` | 2026-08-29 10:36–11:29 | bounded binding queue, endpoints, one-way bindings, freshness projection |
| `1b04d41f` | 2026-08-29 11:55 | complete bidirectional bindings — **single-process data pipeline complete in substance** |

Process-isolation hardening (class 2 — the MAINT-019 subject):

| SHA | Date | Content |
|---|---|---|
| `729379ce` | 2026-08-30 04:43 | bounded IPC envelope |
| `dc45294a` | 2026-08-30 04:51 | IPC handshake negotiation |
| `802416b0` | 2026-08-30 05:12 | **supervise isolated view workers** |
| `da6e1e8d` | 2026-08-30 05:37 | **spawn isolated POSIX workers** |
| `8b0d82a0` | 2026-08-30 06:09 | native Windows view workers |
| `55e0fc0e` | 2026-08-30 06:25 | synchronize revisioned view models |
| `087e66f0` | 2026-08-30 06:58 | delegate custom-widget work to workers |
| `c954a614`/`4995fa2a`/`2a80c7ba`/`f3d83694` | 2026-08-30/31 | worker-completion recovery, Python worker supervision, worker transport shutdown hardening |
| `4634378a` | 2026-09-08 22:28 | B05-H1 out-of-process `avui-host` sessions |

Availability of the normative text:

| SHA | Date | Content |
|---|---|---|
| `cc909831` | 2026-08-25 21:09 | spec files 00–09 imported (no file 15) |
| `3936fca5` | 2026-08-31 21:23 | **files 10–16 restored — file 15 (roadmap, MAINT-019) enters the repository** |

## Findings

**F1 — Substance ordering approximately held (16.8-hour margin).** The last
phase-4 substance commit (`0823d16e`, 2026-08-29 12:47) and the
single-process data-pipeline completion (`1b04d41f`, 2026-08-29 11:55) both
precede the first process-isolation commit (`729379ce`, 2026-08-30 04:43) by
about 16 hours. The build order therefore realized the [SRC-B §17] rationale
— pin the single-process pipeline before hardening it — even though nobody
was applying that rule from file 15 at the time.

**F2 — Procedural nonconformance is unambiguous and unfixable retroactively.**
MAINT-019's precondition is that phases 1–4 be *complete*, which per
MAINT-016/017 means gate-passed with recorded evidence. No phase gate was
ever held; the release journal does not exist; and the chapter containing the
obligation (file 15) only entered the repository on 2026-08-31 21:23 —
roughly 41 hours *after* isolation hardening began on 2026-08-30 04:43. A
contemporaneous MAINT-019 conformance record was therefore impossible in
this repository's actual history. This is recorded as a historical
nonconformance against the roadmap process, not back-dated into compliance.

**F3 — No aggravating interleaving on the MAINT-019 axis specifically.**
While other phases interleaved (declarative phase-6 work began 2026-08-28
03:14 before Python phase-4 completion; agent phase-8 widgets began
2026-08-29 21:56 before phase-7 persistence began 2026-08-31 21:46), the
isolation-vs-pipeline ordering itself has the F1 margin. The interleavings
are MAINT-016 evidence, recorded in the phase-gate audit, and are not
double-counted here.

**F4 — Later isolation expansion continued under a spec that was by then
present but unenforced.** Worker supervision completion (2026-08-31) and
`avui-host` (2026-09-08) postdate file 15's restoration, so from 2026-08-31
21:23 onward MAINT-019 was knowable from the in-repo spec; still no gate
record or ADR addressed the sequencing at those points. The swarm-era ADR
nearest the subject (ADR-0006, 2026-09-06) governs the *external plugin*
boundary only and explicitly does not reopen MAINT-019.

## Verdict

- Substance: **conforming in build order** (F1).
- Process: **historical nonconformance** (F2, F4): provider/view
  process-isolation hardening began 2026-08-30 04:43 without any recorded
  phases 1–4 closure, and no corrective record was made after the obligation
  became in-repo knowable.
- Retroactive compliance: **impossible** without fabrication, which D6 and
  AVUI-DOC-006 forbid.

## Prospective corrective gate (binding from ADR-0008 §D4)

CG-3 in ADR-0008 operationalizes this record: any *further* expansion of
process isolation — implementing the ADR-0006 external plugin isolation
boundary, adding new isolated provider/worker surfaces, or extending the
`avui-host` protocol — MUST be preceded by (a) accepted reconstructed
gate records for phases 1–5 (ADR-0008 CG-2, using the audit tables in
`phase-gate-audit.md`) and (b) an explicit release-journal entry naming the
isolation scope, the gate records it depends on, and the owning ADR. The
already-landed isolation surfaces (view/widget workers, avui-host) are
covered by the reconstructed records, not reverted.
