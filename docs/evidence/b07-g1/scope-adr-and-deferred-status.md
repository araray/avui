# B07-G1 scope, ADR, OD-01, deferred evidence, and phase-9 status record

Audit date: 2026-09-27. Tree: `swarm/b07-g1` at base `9a8b7308`.

## 1. Accepted scope changes and ADRs (AVUI-MAINT-018 audit)

| ADR | Date | Status (as recorded in the ADR) | Scope effect | Normative files changed in same change set |
|---|---|---|---|---|
| ADR-0001 SWRR distribution | 2026-08-26 | proposed | Flags a drafting defect in AVUI-LAY-003/004 (§5.4 integer distribution); no D/C reopened | none (defect record only) |
| ADR-0002 `config.reload` | 2026-09-03 | accepted (coordinator proxy; owner ratification pending at B00 gate) | New control operation in file 10 Table 11.5 + recorded endpoint file 13 §14.1.2 behind file 07 CLI spelling | 07, 10, 13, 14, 16 + schemas (`cf7f1764`) |
| ADR-0003 self-contained replay | 2026-09-03 | accepted (coordinator proxy; pending) | New AVUI-SER-029; re-bases AVUI-SER-021/023 | 07, 13, 16 + `avui.record/v1` schema (`f33e6caa`, `f22de12a`) |
| ADR-0004 widget-state versioning | 2026-09-03 | accepted (coordinator proxy; pending) | Operationalizes AVUI-WID-033/035 | 05, 13, 16 (`2ea99820`) |
| ADR-0005 OD-01 naming (D-35) | 2026-09-03 | accepted (coordinator proxy; pending) | Closes OD-01; D-35 appended to the file 00 log; AVUI-DOC-009 aligned | 00, 11, 12, 15 (`5c1ca2a5`) |
| ADR-0006 external plugin isolation | 2026-09-06 | proposed (coordinator proxy acceptance pending) | Truthful optional absence of the external plugin boundary; glossary nine-kind correction | 13, 16 (`066d3334`) |
| ADR-0007 SBOM format | 2026-09-06 | proposed (pending) | Local SBOM/dependency-metadata format (AVUI-SEC-020/022, AVUI-PLG-015/016) | none (implementation + registry) |

MAINT-018 verdict, split by era:

- **Swarm era (2026-09-03 onward): conforming in mechanism.** Scope changes
  entered through ADRs with same-change-set normative-file and matrix updates
  (verified above by commit). Caveat recorded honestly: every "accepted"
  status is a coordinator-proxy acceptance with owner ratification still
  pending; ADR-0006/0007 remain "proposed". The proxy pattern was the
  swarm-pack D6/D1…D5 process and is not misrepresented anywhere as owner
  ratification.
- **Pre-swarm era (2026-08-25 → 09-02): no ADR process existed.** 515
  commits delivered phases 1–8 substance with ADR-0001 as the only decision
  record. No mid-phase scope absorption was *recorded* either way, so silent
  absorption cannot be excluded or proven — an evidence gap inherent to the
  era, not a falsifiable violation.
- **Spec restoration (`3936fca5`, 2026-08-31 21:23):** files 10–16 entered
  the repository without an ADR. Recorded as a process evidence gap, not
  asserted as an MAINT-018 violation: the restored text was the pre-existing
  approved master set (externally drafted; its own version-history blocks are
  dated 2026-09-01), not newly invented scope. The restoration is the single
  most consequential event for roadmap-governance honesty because it postdates
  most implementation (see the phase-gate audit).

ADR numbering note: the first B00 proposals were committed as "ADR-0002"
four times (`66aed83e`…`3d662404`, 2026-09-03 15:22–15:53) and renumbered to
ADR-0002…0005 in `abfb4a79` (2026-09-03 18:43) with duplicates removed. The
final numbering is coherent; the transient misnumbering is history, not a
defect.

## 2. OD-01 closure and AVUI-MAINT-028 (verdict: ordering satisfied)

- OD-01 closed 2026-09-03 as D-35 via ADR-0005 (coordinator-proxy
  acceptance): Python distribution `avui` (PyPI; import package and console
  script frozen), C++ source package `avui-cpp`, CMake package `AVUI` with
  `AVUI::`, C ABI header `<prefix>/include/avui/avui_c.h` with `avui_`
  symbols, binding names, `avui.<area>/v<major>` schema-ID namespace,
  reserved `AVUI_` env prefix. File 15 Table 16.19 records Status: Closed;
  no open decision remains in the register.
- MAINT-028's ordering obligation — OD-01 closed **before** the consolidated
  Markdown/DOCX deliverables are produced — is **satisfied**: those
  deliverables do not exist yet (B07-G2 is blocked on exactly this
  prerequisite, per the batch card).
- Standing obligations carried forward, not yet executed (no phase gates
  exist): register review at every phase gate from phase 7 onward; the
  pre-publication availability re-check with the ADR-0005 §5 fallback rule.
  Both are folded into the ADR-0008 corrective gate (CG-2/CG-4).
- Artifact versions remain literal `0.0.0` (`python/pyproject.toml` line 9),
  consistent with "first qualified release is 1.0.0" — qualification has not
  occurred.

**Spec discrepancy found (proposed integration delta; file not edited here —
outside task ownership):** `docs/specs/16-appendices.md`, Table 17.20, item
R14 still reads "package naming remains open pending the recorded
availability review". That was true before 2026-09-03 and is false after
D-35/ADR-0005: the closure application commit `5c1ca2a5` updated files 00,
11, 12, and 15 but not the appendix file 16. Impact: a reviewer executing
Table 17.20 at release qualification would mark R14 against a stale question
and could conclude the release is blocked on a decision that is closed.
Proposed delta (owner: file 15/file 16 integrator, I07/G2): reword R14 to
"Project naming is 'AVUI' throughout; package naming follows D-35 (ADR-0005),
with availability re-verified immediately before first publication per the
ADR-0005 §5 fallback rule (AVUI-DOC-009, AVUI-MAINT-028)."

**Second editorial observation (same class):** file 15 §16.5.2 narrative
says "release qualification (phase 7) re-runs the availability checks" — but
release qualification is the phase-9 activity per Table 16.12 and
AVUI-MAINT-020, while the neighboring clauses correctly say "at every phase
gate from phase 7 onward". The parenthetical appears to be a drafting slip
for phase 9. Impact: minor reader confusion at gate time; the MAINT-028
requirement row itself is unambiguous. Proposed delta: correct the
parenthetical to "(phase 9)" or delete it.

## 3. Affected master files (Table 16.12 column 5) vs in-repo availability

| Spec file | First in-repo commit | Date | Notes |
|---|---|---|---|
| 00–09 | `cc909831` | 2026-08-25 21:09 | Present for the entire implementation push |
| 10–16 | `3936fca5` | 2026-08-31 21:23 | Restored ~6 days after work began; file 09 also amended later by `1162a340` (2026-09-01) |

Consequence recorded for the roadmap audit: phases whose affected files
include 10–16 (phases 2, 7, 8, 9 per Table 16.12) were necessarily begun
without their owning normative text in the repository. Post-restoration ADR
applications touched: 00/11/12/15 (ADR-0005), 07/10/13/14/16 (ADR-0002),
07/13/16 (ADR-0003), 05/13/16 (ADR-0004), 13/16 (ADR-0006); the file 15
matrix rows for ADR-0002/0003 were aligned in the B00 central edits
(`d32ec0ff`/`660a5073`) rather than in the application commits themselves.

## 4. Real phase-9 qualification status (AVUI-MAINT-020 / AVUI-TEST-009)

Executed: **no**. Nothing resembling a release-candidate qualification run
exists. Item-by-item against file 16 Table 17.20 (which expands the
[file 14, §15.5.1] skeleton):

| Item | Status | Evidence / gap |
|---|---|---|
| R1 DoD matrix per class | Not executed; inputs partial | Governance audit PASS over 670 IDs (`docs/audit/governance-summary.md`); progress matrix 326 Done/282 Partial/56 Not started/5 Deferred/1 N/A at R116 recount — the per-class DoD checklist itself has never been run |
| R2 optional-capability verified per enabling profile | Partial | Capability truth v2 (`schemas/avui.capability.v2.schema.json`, B04); extras gated (B06-Y3); no qualification-cycle profile sweep record |
| R3 no deferred-with-partial-implementation without ADR | Partial | ADR-0006 governs the external plugin boundary; other `deferred` rows not re-confirmed at any gate (no gates) |
| R4 full acceptance catalog green, headless, both implementations | Missing | Framework exists (B06 F0: `python/avui/testing/`, `tests/acceptance/framework/`, `schemas/avui.acceptance-result.v1.schema.json`); the AC-01…AC-22 packs are B07 S1–S10, in flight |
| R5 exit-path matrix (AC-01) | Reconstructed | B06-R2 24-case exit matrix, real-PTY emergency restore, 50–201 µs vs 2000 ms ceiling; formal AC-01 pack pending (S1) |
| R6 golden byte-stability (AC-02) | Reconstructed | Goldens committed and green in R122 suites (native 2409/2409; Python 3204 passed/19 skipped); formal AC-02 pack pending (S2) |
| R7 no unquarantined flaky scenario | Partial | Quarantine machinery exists in F0; documented open defects exist (see below) without quarantine records |
| R8 performance gates as AC-18 | Missing | No gate-conversion run; eight Python benchmark rows above provisional ceilings (full-frame p95 ≈84 ms vs 2 ms row; YAML parse 32 KiB p95 ≈0.30 s); no committed p50/p95 record with environment ID + commit |
| R9 graceful shutdown within ceiling | Satisfied locally | B06-R2 measured 50–201 µs against the 2000 ms budget, both runtimes |
| R10 CLI command set, exits, JSON schemas | Satisfied locally | Shared command matrix green in both runtimes (B01-C1/C2, B02 CLI adapters) |
| R11 traceability-matrix audit | Satisfied | `scripts/audit_governance.py` PASS, 54 findings all accepted as explicit data exceptions, 0 stale |
| R12 document-control blocks + consolidated regeneration | Partial | Document-control blocks present and audited; consolidated Markdown/DOCX never generated (G2 pending, correctly blocked on nothing further after OD-01) |
| R13 SBOMs and registry metadata | Satisfied locally | ADR-0007 registry + deterministic SPDX SBOM (B03-P7); SBOM included in Python packaging proofs (B06-Y3) |
| R14 naming | Blocked by stale checklist text | Naming itself closed (D-35); the checklist row is stale — see §2 discrepancy |

Additional phase-9 open items recorded honestly (from R122 plus this audit):

- Documented open defects: C++ `yaml-cpp LoadAll` hang on a lone `,`;
  Python empty-document `AttributeError` in config source; non-monotonic
  clock acceptance in the audit store; unopenable torn final audit line;
  order-sensitive `ChoiceFixture.Palette*` heap corruption (also reproduces
  pre-B06); eight Python perf rows over provisional ceilings.
- **Python 3.11 floor defect (reported 2026-09-27 by the coordinator,
  code-confirmed in shape):** the package fails to import on CPython 3.11 —
  `IpcHandshakeConfig` in `python/avui/runtime/ipc.py` (~line 779) uses
  `MappingProxyType({})` dataclass field defaults, which the 3.11 dataclass
  machinery rejects. AVUI-PY-001/[file 12, §13.1] fixes Python 3.11 as the
  minimum supported interpreter and `requires-python = ">=3.11"`, so an
  import failure on 3.11 is a direct conformance defect of the
  realization-level floor, not deferred evidence. Local development and all
  swarm verification ran on 3.12.13. This blocks R1/R4 (AC-22 Python gates)
  for any release candidate until fixed or explicitly dispositioned.
- CI matrix execution, platform tiers, and publication remain deferred (§5).

Phase-9 verdict: **in progress; qualification checklist unexecuted; exit
criteria currently a mix of reconstructed (AC-16 substance, AC-21 done),
missing (AC-18 gate conversion, AC-20 union parity, checklist, risk-register
disposition), and deferred-owner (CI-executed clauses).**

## 5. Deferred CI / platform / release evidence (DEFERRED-OWNER register)

By standing owner instruction (recorded R115 and swarm pack), the following
are implemented locally where applicable but never executed on hosted
infrastructure, and MUST NOT be reported as passing:

1. All CI-matrix execution: AVUI-TEST-029 CI clause, TEST-037 trunk cadence,
   TEST-026 "passing in CI" clause, PERF-005 regression flagging, DOC-012
   packaging/install in CI.
2. Platform tiers: macOS and Windows execution of any suite (development was
   Linux-only; Windows backend code exists untested on Windows hosts);
   REF-WIN-1 reference-environment records.
3. Publication and registry steps: registry availability re-check
   (ADR-0005 §5), package publication, version bump from literal `0.0.0`.
4. Consolidated deliverables: consolidated Markdown/DOCX generation and its
   clean-regeneration check (G2 scope, post-OD-01).

The B07 batch card explicitly keeps these `DEFERRED-OWNER` after local
runners/fixtures/evidence records are complete; this record is the evidence
half of that contract for the roadmap/governance family.
