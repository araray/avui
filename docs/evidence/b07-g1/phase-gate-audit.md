# B07-G1 retrospective phase-gate audit — evidence record

Audit date: 2026-09-27. Audited tree: `swarm/b07-g1` at base `9a8b7308`
(Merge B06, 2026-09-11). Method: git-history archaeology over the 794-commit
repository (`git log`/`git show` with author dates, first-commit dates per
spec file) cross-checked against current committed artifacts (tests, corpora,
harnesses, audit records). No Git history was rewritten and no earlier review
is fabricated: where a contemporaneous gate record never existed, that is the
recorded finding.

Companion records:

- `maint-019-sequencing-record.md` — the provider-isolation sequencing
  chronology and finding (MAINT-019, swarm decision D6).
- `scope-adr-and-deferred-status.md` — accepted scope changes (ADR-0001…0007),
  OD-01 closure, affected spec files, deferred CI/platform/release evidence,
  and the real phase-9 qualification status.
- `docs/decisions/ADR-0008-roadmap-release-journal-reconciliation.md` — the
  reconciliation decision and the prospective corrective gate.

## Verdict vocabulary (fixed for this audit)

| Verdict | Meaning |
|---|---|
| Satisfied | Demonstrated by committed evidence that is current and intrinsic to the criterion (runnable today; no missing infrastructure). |
| Currently reconstructed | Demonstrable today from committed artifacts (tests, goldens, harnesses, records), but the artifacts postdate the phase's substantive work or were produced for another purpose; no contemporaneous gate review ever recorded the criterion. |
| Missing | No artifact demonstrates the criterion even today. |
| Impossible-to-prove | The criterion inherently requires events or infrastructure that never existed (contemporaneous gate reviews, CI matrix execution, platform tiers never available); it can only be executed prospectively or remains deferred by owner instruction. |

Context that governs every verdict below:

1. **The roadmap chapter arrived after most of the work.** Specification files
   00–09 entered the repository at `cc909831` (2026-08-25 21:09); files 10–16,
   including file 15 with Table 16.12 (the nine-phase roadmap), Table 16.7
   (the AC scenario catalog), and MAINT-016…020, entered only at `3936fca5`
   ("docs(spec): restore complete master set", 2026-08-31 21:23). No phase-gate
   review conforming to MAINT-016/017 could have been recorded before that
   timestamp, and none exists after it either: no release-journal artifact has
   ever been created in this repository.
2. **The first implementation commit precedes the spec import.** M0 core
   substrate `133495f8` is dated 2026-08-25 21:08, one minute before the
   spec import `cc909831` (21:09). Implementation was never formally gated on
   in-repo spec availability.
3. **CI never existed.** There is no workflow file of any kind in the tree;
   CI execution is deferred by standing owner instruction. Every exit
   criterion clause that says "in CI" is impossible-to-prove / deferred-owner,
   never satisfied.
4. **Swarm-era process (2026-09-03 onward)** created the governance auditor
   (`scripts/audit_governance.py`, `docs/audit/requirement-ledger.json`,
   PASS over 670 requirements) and the ADR cadence, but batch gates
   (R116–R122 integration revisions in `AGENTS_CONTEXT.md`) are batch
   integration records, not phase-gate reviews under Table 16.12.

## Per-phase audit (Table 16.12 entry/exit criteria)

### Phase 1 — Pure core, headless

Entry criteria:

| Criterion | Verdict | Evidence |
|---|---|---|
| Files 00–02 ratified | Currently reconstructed | Files present from `cc909831` (2026-08-25 21:09) in `1.0.0-draft.0` draft status; "ratified" is a writing-pipeline state that has no in-repo record. The writing swarm's Stage 4 pass is dated 2026-09-01 inside the files' own version-history blocks. |
| ID ledger and corpus tooling stubbed | Missing at phase time; currently reconstructed | The requirement ledger and mechanical auditor only exist since B00-D5 (`31d73ce2` auditor + `9aa7a50a` tests, 2026-09-03), now `docs/audit/requirement-ledger.json` (PASS, 670 IDs). At the time only the M0 commit `133495f8` (2026-08-25 21:08) existed — before the spec import. |

Exit criteria:

| Criterion | Verdict | Evidence |
|---|---|---|
| Golden harness green | Currently reconstructed | C++ golden corpus committed with M1 (`cpp/tests/golden/data/*.jsonl` from `60b59621`…`87ddcc67`, 2026-08-25) and still green in the R122 full suite (native 2409/2409). No contemporaneous gate record. |
| Headless app renders and diffs deterministically (seed of AC-02) | Currently reconstructed | Headless backend + frame pipeline `06896baa` (2026-08-25 23:05); deterministic Python frame pipeline `3badcc1c` (2026-08-29). AC-02 as a formal scenario is defined only in file 15 (in repo from 2026-08-31 21:23); the formal scenario pack is B07-S2, in flight at this audit. |
| Unit/property suites running in CI | Impossible-to-prove (deferred-owner) | Property layer exists since B06-Q1 (`44232077`, 2026-09-09, 46 seeded property tests); CI never existed and is owner-deferred. |

Affected master files per Table 16.12 (02, 03 core, 04 render core): all
present in repo from 2026-08-25 21:09 (files 00–09 import).

### Phase 2 — Backends and runtime

Entry (Phase 1 gate passed): **impossible-to-prove** — no phase-1 gate review
was ever held; this is the standing MAINT-016/017 nonconformance recorded in
ADR-0008, not a per-phase anomaly.

Exit criteria:

| Criterion | Verdict | Evidence |
|---|---|---|
| AC-01 and AC-03 pass on Linux, macOS, and Windows tiers | Impossible-to-prove | No CI matrix and no macOS/Windows execution of any kind has ever occurred (Linux-only development host). Local Linux evidence is strong: full backend families in both runtimes (C++ POSIX/ANSI-VT/Windows-VT/legacy-ConPTY `9a5fca14`…`eaa109fb`, 2026-08-28; Python curses/VT/Windows/ConPTY `634dd7df`…`e0fdc01f`, 2026-08-29); B06-R2 proved async-signal-safe emergency restore on a real PTY through the shipped runner (2026-09-10, measured 50–201 µs vs 2000 ms budget, 24-case exit matrix). Formal AC-01/AC-03 scenario packs are B07-S1/S2, pending. |
| Pseudo-terminal fidelity suite green | Currently reconstructed | Real-PTY emergency-restore proof (B06-R2, `1c7c71d3`/`0a1de71d`/`af885176`); VT input normalizer tests (`python/tests/test_backend_ansi_vt.py`). The full VT-parser fidelity suite is B07-S1 scope, pending. |
| Backend conformance suite drafted | Satisfied (as "drafted") | `python/tests/test_backend_*.py` (discovery, headless, POSIX, curses, ANSI VT, Windows input/VT/legacy/ConPTY) and `cpp/tests/backend/` exist and pass in the current suites. |

Affected files (03, 04, 11, 12): files 11/12 only in repo from 2026-08-31
21:23 — the phase-2 work necessarily proceeded against files 00–09 plus
external knowledge.

### Phase 3 — Focus, layout, widgets

Entry (Phase 2 gate passed): impossible-to-prove (no gate ever held).

Exit criteria:

| Criterion | Verdict | Evidence |
|---|---|---|
| AC-05 green | Missing (formal scenario pending) | Focus/input/event routing implemented M2d (`2eccb35a`, 2026-08-26) with per-requirement tests (AVUI-FOC/EVT/WID rows in the matrix); misbehaving-widget and activation-convergence coverage exists at unit level. The formal AC-05 pack is B07-S1, pending. |
| Widget golden corpus across capability profiles green | Currently reconstructed | Widget goldens committed (C++ golden corpus; Python `avui/testing/golden.py`); degraded-profile corpus exists since B06-P1 (`2f72dfc5`, 2026-09-09, `tests/portability/`); accessibility degraded-color profiles since B06-A0 (`ceab25d5`). A single "widget goldens × capability profiles" sweep is B07-S2 scope. |
| Baseline widget contract checklist complete in both languages | Currently reconstructed | Conformance kits: `python/avui/testing/widget_conformance.py`, `cpp/tests/widget/test_widget_conformance.cpp` (+ `widget_conformance.hpp`); custom-widget conformance kit B01-W2 (`58c2a63b`/`c103d615`, 2026-09-05). |

Affected files (04, 05): in repo from 2026-08-25.

### Phase 4 — Models and tables

Entry (Phase 3 gate passed): impossible-to-prove (no gate ever held).

Exit criteria:

| Criterion | Verdict | Evidence |
|---|---|---|
| AC-07 green | Missing (formal scenario pending) | Selection/cursor/scroll stability by stable key is implemented and tested (AVUI-DAT-031; eviction-under-scroll shared golden corpus B01-V1 `ef669a50`/`5216fa81`/`c4262e9a`, 2026-09-04). Formal AC-07 pack is B07-S3, pending. |
| 100,000-row virtualization measured and bounded in TP-HEADLESS-200x60 | Currently reconstructed | The benchmark case exists with exact environment identity (B06-Q4, `24874de4` 2026-09-09: `python/avui/testing/bench/`, `_VIRTUALIZATION_ROWS = 100_000` in `cases.py`, ≥30-run p50/p95 after warmup, always-provisional thresholds). No committed result record names profile TP-HEADLESS-200x60 and no Table 15.15 metric was flipped from provisional to gate, so the criterion as written (gate-converted measurement) is not met — only the measuring capability exists. |

Substance completion stamps used by the MAINT-019 analysis: C++ Table
`f9c0a40c` (2026-08-28 01:57), staged virtualized tree view `f69e538d`
(2026-08-28 19:13); Python virtualization substrate `990c37e1` (2026-08-29
05:52), bounded table model `4621a784` (06:31), native table widget
`89aede8f` (06:58), indexed tree model `d4f224b4` (12:33), native tree view
`0823d16e` (12:47) — the last phase-4 substance commit in the initial push.

Affected files (05, 06): in repo from 2026-08-25.

### Phase 5 — Providers and bindings

Entry criteria:

| Criterion | Verdict | Evidence |
|---|---|---|
| Phase 4 gate passed | Impossible-to-prove; historical nonconformance | No gate review ever occurred; see ADR-0008 §D3 and the MAINT-019 sequencing record. |
| Single-process data pipeline complete (AVUI-MAINT-019) | Currently reconstructed (substance held; process did not) | The single-process provider pipeline was complete in substance before isolation hardening began: C++ provider manager/FSM/parsers/backpressure `feadaf81`/`0f73ce67`/`95b37347` (2026-08-27); Python provider runtime `bb9a7a19` (2026-08-29 07:39) through complete bidirectional bindings `1b04d41f` (11:55). No gate record exists. Full chronology in `maint-019-sequencing-record.md`. |

Exit criteria:

| Criterion | Verdict | Evidence |
|---|---|---|
| AC-04 and AC-11 green | Missing (formal scenario pending) | Provider FSM/freshness/recovery implemented and unit-tested (M3b, 2026-08-27; hardening wave 2026-08-30); sustained-load soak harness B01-V2 (`615d99bb`…`577`, 2026-09-04/05, `python/avui/testing/soak/` with 500 MiB firehose fixture, RSS/fd/zombie supervision, deadline watchdog `2ef28cfc`). Formal AC-04/AC-11 packs are B07-S3, pending. |
| Backpressure and fuzz corpora clean | Currently reconstructed | Backpressure chain implemented with M3c (2026-08-27) and hardened 2026-08-30 (`2fa158f0` pause-upstream flow control et al.); fuzz harnesses only exist since B06-Q2 (`e694ebe0`, 2026-09-09, 24 local targets with ASan/UBSan) — long after the phase-5 substance. No contemporaneous corpus run record. |

Affected file (06): in repo from 2026-08-25.

### Phase 6 — Declarative runner

Entry (Phase 5 gate passed): impossible-to-prove (no gate ever held).

Exit criteria:

| Criterion | Verdict | Evidence |
|---|---|---|
| AC-06 and AC-19 green | Currently reconstructed | Complete CLI command matrix in both runtimes with stable exits and `--format json` (`python/tests/test_cli_matrix.py`, native dispatcher B01-C1 `51541bc3`); trust postures and inert validation from the initial push (`111db516`…`51f5e7c2`, 2026-08-28). Formal AC-06/AC-19 pack is B07-S4, pending. |
| Reference declarative dashboard runs with zero application code | Satisfied | Six multi-provider declarative dashboards in `examples/declarative/` (`disk_usage`, `environment_browser`, `git_activity`, `live_stream`, `process_monitor`, `user_accounts`), runnable by both runners via `avui run`/native runner with no application code; exercised by catalog-pipeline tests (`ae745a01`). |

Note: the historical order inverted phases 6 and 4/5 on the Python side —
declarative validation work began 2026-08-28 03:14 (`111db516`), before
Python models/tables completed 2026-08-29 12:47. Recorded as MAINT-016
evidence, not repaired.

Affected file (07): in repo from 2026-08-25.

### Phase 7 — Persistence, plugins, devtools

Entry (Phase 6 gate passed): impossible-to-prove (no gate ever held).

Exit criteria:

| Criterion | Verdict | Evidence |
|---|---|---|
| AC-15 and AC-17 green | Currently reconstructed | Snapshots/migrations/two-phase restore (`a1d4a212`…, 2026-08-31 onward); record/replay with self-contained reconstruction per ADR-0003 (B02: `76ffd40f`/`778c8eb5`/`49fcc32e`, 2026-09-05, AVUI-SER-023/029); digest-chained audit (`46081e49`, 2026-09-01). Formal AC-15/AC-17 pack is B07-S8, pending. |
| Soak assertions hold | Currently reconstructed | B01-V2 soak harness + B06-Q3 fault-injection with resource measurement (17 bounded scenarios); R122 records clean local runs. No continuous/CI soak cadence (owner-deferred). |
| Plugin trust corpus clean | Currently reconstructed | Unified nine-kind registry + trust admission B03 (`0181df9b`/`0e88f3a2`/`53db07f9`, 2026-09-06); scoped DI and lifecycle P4/P5 (`4c383f29`/`f0b825e8`). "Trust corpus" as a frozen named artifact does not exist; coverage is per-test. |

Affected file (13): in repo only from 2026-08-31 21:23 — phase-7 substance
began `a1d4a212` (2026-08-31 21:46), 23 minutes after the file entered the
tree; the persistence work therefore started against a file-13 text that had
been unavailable for the entire prior week.

### Phase 8 — MCP/AHP adapters and agent profile

Entry criteria:

| Criterion | Verdict | Evidence |
|---|---|---|
| Phase 7 gate passed | Impossible-to-prove (no gate ever held). |
| Control-plane specification (file 10) frozen | Currently reconstructed | File 10 entered the repo 2026-08-31 21:23 and was amended exactly once, through the sanctioned ADR process: ADR-0002 adds `config.reload` (`cf7f1764`, 2026-09-03). Freeze-with-recorded-amendment holds; a contemporaneous freeze declaration does not exist. |

Exit criteria:

| Criterion | Verdict | Evidence |
|---|---|---|
| AC-12, AC-13, AC-14 green in capability-enabled builds | Currently reconstructed | Agent profile widgets from the initial push (`06fd8fd6`…, 2026-08-29/30, transcript/composer/inspector/diff/graph/approval overlay `602c513e` 2026-09-01); protocol-neutral control plane complete 2026-09-01/02; MCP/AHP adapter cores, transports, security/consent corpus, and protocol recording B04 (`8b9188e7`…`accb87df`, 2026-09-07/08; `tests/mcp/`, `tests/ahp/`); capability truth `avui.capability/v2` (`0844493e`). Formal AC-12/13/14 packs are B07-S5/S6/S7, pending. |
| Adapters removable for minimal builds per D-27 | Satisfied | Python extras `mcp`, `ahp`, `http`, `devtools`, `compat` are gated by structured `CapabilityError` (B06-Y3 `f93215f8`); native builds exclude adapters by CMake option; capability profiles declare absence. |

Affected files (09, 10): file 09 from 2026-08-25; file 10 from 2026-08-31
21:23. Agent widgets (file 09 subject matter) predate file 10's availability
by ~47 hours.

### Phase 9 — Hardening and release (status: IN PROGRESS, not complete)

Entry (Phase 8 gate passed): impossible-to-prove (no gate ever held).

Exit criteria:

| Criterion | Verdict | Evidence |
|---|---|---|
| Process-isolation hardening | Currently reconstructed | Supervised isolated view/POSIX/Windows workers with bounded IPC envelope and handshake (`729379ce`…`087e66f0`, 2026-08-30); worker supervision finalization (`4995fa2a`/`2a80c7ba`/`f3d83694`, 2026-08-31); out-of-process `avui-host` (B05-H1 `4634378a`, 2026-09-08). External plugin isolation is truthfully absent per ADR-0006 (proposed; deferred posture). Began before recorded phases 1–4 closure — see the MAINT-019 record. |
| Performance gates (AC-18) | Missing | Table 15.15 metrics remain provisional; no gate conversion run exists (no committed p50/p95 record naming a Table 16.10 environment ID and commit); R122 records eight Python benchmark rows above provisional ceilings (full-frame p95 ≈84 ms vs 2 ms row; YAML parse 32 KiB p95 ≈0.30 s) — open performance debt, honestly recorded. B07-S10 pending. |
| Security sweeps | Currently reconstructed | B06-S2 hostile-input corpus and security posture review (`2b152bc1`, 2026-09-11; `docs/audit/b06-security-posture.md`); secret masking-by-construction (`0d9d31dd`); SBOM/dependency registry (ADR-0007, B03-P7). Threat-model review currency (S16) not recorded as a dated artifact. |
| Parity (AC-20) | Missing as a single gate | Parity evidence is piecemeal and real (shared error corpus, consumer-parity corpora, migration byte-parity, golden corpora), but the union corpus has never been executed as one AC-20 gate with identical-pass-set comparison; AVUI-TEST-035…037 remain Partial in the matrix. B07-S10/P1 pending. |
| Migration fixtures (AC-21) | Satisfied | B02-M0…M3 (2026-09-05/06): neutral frozen corpus, both AVUI2 dialects + original-AVUI dialect in both runtimes with byte-identical canonical outputs, and unattended machine-readable qualification records `tests/cli/avui.ac21-results-{python,native}.v1.json`, both `qualified: true`. |
| ABI/binding smoke (AC-16) | Currently reconstructed | C ABI `avui_c` (B05-A1 `73a362b3`), Rust/Go/C#/Swift bindings, pure-Go host-mode client, `avui-host` out-of-process sessions (B05, 2026-09-08/09); binding build proof present. The hostile-corpus formal AC-16 run (B07-S9) is pending; local toolchains for some binding targets are recorded absent rather than silently passed. |
| Release qualification checklist executed in both implementations (AVUI-MAINT-020) | Missing | Never executed. See the item-by-item status in `scope-adr-and-deferred-status.md` §4. |
| Risk register dispositioned | Missing | Table 15.24 exists as specification text; no disposition artifact against its rows exists. |

## Summary

| Phase | Substance exists | Contemporaneous gate record | Formal AC scenarios | Overall |
|---|---|---|---|---|
| 1 | Yes (goldens, headless determinism) | No | AC-02 pending S2 | Reconstructed |
| 2 | Yes (backends, PTY restore proof) | No | AC-01/AC-03 pending S1/S2 | Reconstructed; platform tiers impossible-to-prove |
| 3 | Yes (widgets, conformance kits) | No | AC-05 pending S1 | Reconstructed |
| 4 | Yes (models/tables, bench case) | No | AC-07 pending S3 | Reconstructed |
| 5 | Yes (providers, soak, fuzz) | No; entry criterion violated in process (MAINT-019) | AC-04/AC-11 pending S3 | Reconstructed with recorded nonconformance |
| 6 | Yes (CLI matrix, dashboards) | No | AC-06/AC-19 pending S4 | Reconstructed/satisfied mix |
| 7 | Yes (persistence, replay, audit, plugins) | No | AC-15/AC-17 pending S8 | Reconstructed |
| 8 | Yes (control plane, MCP/AHP, gating) | No; freeze amended via ADR-0002 | AC-12/13/14 pending S5–S7 | Reconstructed |
| 9 | Partial (isolation, security, AC-21 done) | No | AC-16/18/20 pending | Open; qualification checklist unexecuted |

The controlling conclusion for ADR-0008: every phase gate that Table 16.12
requires is either reconstructed or absent; none was held contemporaneously;
phase 9 is not complete; and the one sequencing obligation with a hard
ordering (MAINT-019) is a historical nonconformance in process terms whose
substantive rationale nevertheless approximately held.
