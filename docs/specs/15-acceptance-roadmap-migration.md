## 16. Acceptance, Roadmap, and Migration

**Document control:** version `1.0.0-draft.10`; status: draft; master file `15-acceptance-roadmap-migration.md` of the 17-file Markdown master set; depends on all of files 00–14; feeds file 16 (checklists and reference artifacts) and the release process.

This chapter closes the specification set. It consolidates every normative requirement allocated in files 00–14 into a single mechanically generated traceability matrix (retained item 153); defines the acceptance-scenario catalog that those requirements verify against — headless, replayable, and shared by both language realizations; fixes the definition of done per requirement class; converts the provisional performance ceilings of [file 14, §15.4.1] into release gates by recording the reference environments and terminal profiles required by [RAT §10]; states the nine-phase implementation roadmap with entry and exit gates; enumerates the reference application set (N-45, retained item 141); and specifies migration from the original AVUI and AVUI2 codebases, including the legacy tag-operation mapping (retained item 128), YAML dialect unification, and the unsafe patterns that migration must not carry forward. The open-decision register of §16.5.2 records the closure of the package/release naming decision (D-25/D-35, ADR-0005); the consolidated Markdown and DOCX filenames are fixed by [RAT §12] and are not open.

The chapter owns the acceptance scenario catalog, the traceability matrix, release gates, migration fixtures and mapping, the roadmap, and the open-decision register. Performance targets and the risk register remain owned by [file 14]; this chapter only converts those targets into gate procedure and records the environments in which they are measured. Requirement tables use the mandatory five-field row format of [file 00, §1.1.4]; new canonical IDs are allocated from the ranges `AVUI-TEST-020…060`, `AVUI-MAINT-016…040`, and `AVUI-DOC-012…025` assigned to this file. By the R0 governance batch (2026-12-12), the `AVUI-DOC-016…020` subrange of this file's DOC allocation is transferred to [file 00, §1.3.1] (ratified from DESIGN 01, recorded here per the AVUI-MAINT-018 no-silent-absorption discipline); this file retains `AVUI-DOC-012…015` and the unallocated remainder `AVUI-DOC-021…025`.

### 16.1 Normative Requirements and Traceability

#### 16.1.1 The consolidated traceability matrix

File 00 requires that every normative requirement trace to approved provenance and that the consolidated matrix link each canonical ID to at least one acceptance scenario or verification artifact (AVUI-DOC-005; [file 00, §1.3.1]); "code exists" is not verification [SRC-B §13.6, SRC-A §36]. Table 16.3 is that matrix. It is produced mechanically — not by hand — by extracting the five-field requirement rows from files 00–14 and appending the rows authored in this chapter, then mapping each row to a verification artifact by the fixed rule below. Because generation is mechanical, the matrix cannot silently drop or invent an ID: the row count is checked against the per-area sequence ledgers of files 00–14 at generation time, and any discrepancy fails the generation run (AVUI-TEST-020).

**Artifact mapping rule.** Each matrix row's acceptance/verification artifact is determined by the first matching clause:

1. **Explicit scenario citation.** If the row's verification field names one or more acceptance scenarios (for example, `acceptance scenario run (AC-05)`), those scenario IDs are the artifact. Chapters cite scenarios by ID; the scenario semantics are owned by the catalog in §16.2.1.
2. **Verification-phrase override.** Otherwise, if the verification field names a phrase with an obvious scenario home, the row maps to that home: `Conformance parity suite` → AC-PARITY (AC-20); `ABI conformance test` or `Binding smoke test` → AC-CPP (AC-16); `Performance gate` → AC-PERF (AC-18); `Threat-model or risk analysis` → AC-SEC (family); fuzz phrases → AC-SEC (AC-08); soak phrases → AC-PERF (AC-11).
3. **Area default.** Otherwise the row maps to the default scenario family of its area code per Table 16.2.

A family mapping means the requirement is verified by that family's scenario set and the verification method named in the row; it does not imply a unique scenario per requirement. Governance-class rows (areas `DOC`, `MAINT`) map to AC-GOV, whose artifacts are audits — traceability-matrix audit, specification review, delivery-pipeline inspection — rather than headless scenario runs. This satisfies [file 00, §1.3.1], which permits a verification artifact in place of a scenario.

**Table 16.1 — Normative requirements: traceability matrix mechanics**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-TEST-020 | The consolidated traceability matrix (Table 16.3) MUST be generated mechanically from the five-field requirement rows of files 00–16, MUST contain every allocated canonical ID exactly once, and MUST record for each ID the owning file and section, release applicability, verification method(s), provenance summary, and at least one acceptance scenario or verification artifact. | Traceability-matrix audit; Schema validation test (matrix schema check) | core-1.0 | retained item 153; [SRC-B §13.6] |
| AVUI-TEST-021 | The matrix MUST be regenerated and audited in the same change set as any change to a requirement row, decision, or correction, per the ADR process of [file 00, §1.2.3]; a change set whose matrix is stale or inconsistent with the requirement tables MUST fail review. | Traceability-matrix audit | core-1.0 | retained item 153 |
| AVUI-TEST-022 | The artifact mapping rule of §16.1.1 (explicit citation, then verification-phrase override, then area default) MUST be machine-readable, versioned with the matrix, and stable within a release; changing the rule MUST NOT change any requirement's verification obligation. | Schema validation test (matrix schema check); Specification review | core-1.0 | retained item 153 |
| AVUI-TEST-023 | A requirement row whose artifact column can name neither a scenario family nor a verification artifact MUST NOT be merged; "code exists" MUST NOT appear as a verification artifact. | Traceability-matrix audit | core-1.0 | retained item 153; [SRC-B §13.6]; [SRC-A §36] |
| AVUI-TEST-024 | Verification-method phrases in the matrix MUST be audited against the registry of [file 00, §1.3.1]; rows using unregistered phrases MUST be normalized to registered phrases, or the registry extended, in the same change set (AVUI-DOC-011). | Specification review; Traceability-matrix audit | core-1.0 | retained item 153 |
| AVUI-TEST-025 | The matrix MUST be published in machine-readable form generated from the same source as Table 16.3, and release tooling MUST scan `AVUI-*` identifiers in code and tests to report requirement IDs lacking a passing verification artifact. | Delivery-pipeline inspection | staged-1.0 | retained item 153; [SRC-B §13.6] |

**Table 16.2 — Default scenario family by requirement area (mapping-rule clause 3)**

| Area | Default family | Area | Default family | Area | Default family |
|---|---|---|---|---|---|
| `ARCH` | AC-PARITY | `CMD` | AC-INPUT | `SEC` | AC-SEC |
| `RUN` | AC-RECOVERY | `WID` | AC-RENDER | `REL` | AC-RECOVERY |
| `BCK` | AC-PORT | `DAT` | AC-DATA | `PERF` | AC-PERF |
| `DOM` | AC-LAYOUT | `CFG` | AC-CONFIG | `A11Y` | AC-PORT |
| `STA` | AC-RENDER | `SER` | AC-PERSIST | `I18N` | AC-PORT |
| `REN` | AC-RENDER | `PLG` | AC-CONFIG | `PORT` | AC-PORT |
| `TXT` | AC-RENDER | `API` | AC-PARITY | `TEST` | AC-PARITY |
| `LAY` | AC-LAYOUT | `CLI` | AC-CONFIG | `OBS` | AC-OBS |
| `STY` | AC-RENDER | `TAG` | AC-TAGS | `DOC` | AC-GOV |
| `EVT` | AC-INPUT | `AGT` | AC-AGENT | `MAINT` | AC-GOV |
| `FOC` | AC-INPUT | `CTL` | AC-AGENT | `ABI` | AC-CPP |
| `MCP` | AC-MCP | `AHP` | AC-AHP | `CPP` / `PY` | AC-CPP / AC-PY |

**Extraction anomalies resolved at Stage 4 integration.** The initial mechanical extraction of files 00–14 surfaced two source anomalies, both repaired in the owning chapters during the Stage 4 consistency pass (2026-09-01) and no longer present: (a) AVUI-DAT-010 in [file 06, §7.2.1] carried the non-canonical release-applicability string `core-1.0 (matrix rows as listed)`; it is now exactly `core-1.0` in file 06 and in Table 16.3. (b) Verification-phrase variants across files 00–14 (case variants, shortened forms such as `Unit test`/`headless golden test`/`soak run`, and unregistered forms such as `Focus-traversal test`, `Contract conformance suite`, and `Delivery-pipeline linkage gate`) were not literal phrases of the [file 00, §1.3.1] registry; all 206 affected rows in files 00–14 were normalized to registered phrases under AVUI-TEST-024 without changing any row's base verification method, and Table 16.3 was regenerated from the normalized rows. Every release-applicability field in files 00–15 is now exactly one of the four [RAT §2] values, and every verification-method phrase — after splitting on semicolons and stripping parenthetical qualifiers — exactly matches the [file 00, §1.3.1] registry. One standing extraction note remains: several verification fields contain semicolons inside parenthetical elaborations, so audit tooling treats parenthesized text as part of its phrase and strips parentheses before splitting. No requirement ID was duplicated, malformed, or dropped: 631 rows were extracted from files 00–14, all matching the `AVUI-<AREA>-<NNN>` grammar of [file 00, §1.1.3], with per-area sequences contiguous in every area.

**Table 16.3 — Consolidated normative requirements and traceability matrix (files 00–15)**

The matrix columns are: canonical ID; owning file and section; release applicability; verification method(s) as written in the owning chapter; provenance summary as written in the owning chapter; and the acceptance/verification artifact per the mapping rule above. Normative statements are not repeated here; the owning chapter's row is the single source of normative text, and this matrix is its index.

| Canonical ID | Owning file/section | Release applicability | Verification method(s) | Provenance | Acceptance/verification artifact |
|---|---|---|---|---|---|
| AVUI-DOC-001 | [file 00, §1.3.1] | core-1.0 | Specification review (lint over master set) | retained item 153 | AC-GOV (audit artifact) |
| AVUI-DOC-002 | [file 00, §1.3.1] | core-1.0 | Specification review; Traceability-matrix audit | retained item 153; [SRC-B §0.3]; [RAT §1] | AC-GOV (audit artifact) |
| AVUI-DOC-003 | [file 00, §1.3.1] | core-1.0 | Specification review; Schema validation test (matrix schema check) | retained item 153; [RAT §1] | AC-GOV (audit artifact) |
| AVUI-DOC-004 | [file 00, §1.3.1] | core-1.0 | Schema validation test (matrix schema check) | [RAT §2]; retained item 153 | AC-GOV (audit artifact) |
| AVUI-DOC-005 | [file 00, §1.3.1] | core-1.0 | Traceability-matrix audit (at Stage 4 gate) | retained item 153 | AC-GOV (audit artifact) |
| AVUI-DOC-006 | [file 00, §1.3.1] | core-1.0 | Specification review (at change time) | retained item 153 | AC-GOV (audit artifact) |
| AVUI-DOC-007 | [file 00, §1.3.1] | core-1.0 | Specification review (file-header lint) | retained item 153; D-26 | AC-GOV (audit artifact) |
| AVUI-DOC-008 | [file 00, §1.3.1] | core-1.0 | Delivery-pipeline inspection | D-26; [RAT §11] | AC-GOV (audit artifact) |
| AVUI-DOC-009 | [file 00, §1.3.1] | core-1.0 | Specification review | D-25 | AC-GOV (audit artifact) |
| AVUI-DOC-010 | [file 00, §1.3.1] | core-1.0 | Specification review (ID lint) | [RAT §1]; retained item 153 | AC-GOV (audit artifact) |
| AVUI-DOC-011 | [file 00, §1.3.1] | core-1.0 | Specification review; Schema validation test (matrix schema check) | retained item 153; [RAT §1] | AC-GOV (audit artifact) |
| AVUI-DOC-016 | [file 00, §1.3.1] | core-1.0 | Specification review | retained item 153; D-34; ratified from DESIGN 01 (2026-12-12) | AC-GOV (audit artifact) |
| AVUI-DOC-017 | [file 00, §1.3.1] | core-1.0 | Specification review; Traceability-matrix audit | retained item 153; D-34; ratified from DESIGN 01 (2026-12-12) | AC-GOV (audit artifact) |
| AVUI-DOC-018 | [file 00, §1.3.1] | core-1.0 | Specification review | retained item 153; ratified from DESIGN 01 (2026-12-12) | AC-GOV (audit artifact) |
| AVUI-DOC-019 | [file 00, §1.3.1] | core-1.0 | Traceability-matrix audit; Specification review | retained items 4, 27, 151, 153; D-34; ratified from DESIGN 01 (2026-12-12) | AC-GOV (audit artifact) |
| AVUI-DOC-020 | [file 00, §1.3.1] | core-1.0 | Specification review; Traceability-matrix audit | retained item 153; [RAT §1]; ratified from DESIGN 01 (2026-12-12) | AC-GOV (audit artifact) |
| AVUI-ARCH-001 | [file 01, §2.1.3] | core-1.0 | Specification review; Conformance parity suite | [SRC-C C-01, D-01, N-01] | AC-PARITY (AC-20) |
| AVUI-ARCH-002 | [file 01, §2.1.3] | core-1.0 | Headless golden display-list test (mode equivalence scenario) | [SRC-C §1.1]; retained items 1, 2, 5 | AC-PARITY (family) |
| AVUI-ARCH-003 | [file 01, §2.1.3] | core-1.0 | Headless golden display-list test | retained items 1–5 | AC-PARITY (family) |
| AVUI-ARCH-004 | [file 01, §2.1.3] | core-1.0 | Specification review (cross-check against [file 03]) | [SRC-C C-02, D-08] | AC-PARITY (family) |
| AVUI-ARCH-005 | [file 01, §2.1.3] | core-1.0 | Specification review | [SRC-C D-24] | AC-PARITY (family) |
| AVUI-ARCH-008 | [file 01, §2.1.3] | deferred | Specification review | [SRC-C D-24] | AC-PARITY (family) |
| AVUI-ARCH-006 | [file 01, §2.1.3] | core-1.0 | Specification review; API surface inspection | [SRC-C D-23] | AC-PARITY (family) |
| AVUI-ARCH-007 | [file 01, §2.1.3] | core-1.0 | Specification review (cross-check against [file 04]) | [SRC-C D-17] | AC-PARITY (family) |
| AVUI-AGT-001 | [file 01, §2.3.2] | staged-1.0 | Specification review; Profile conformance test | [SRC-C C-09, D-12, N-27]; [RAT §2] | AC-AGENT (family) |
| AVUI-CTL-001 | [file 01, §2.3.3] | optional-capability | Specification review; Build-target inspection | [SRC-C N-46, D-27, D-28] | AC-AGENT (family) |
| AVUI-CTL-002 | [file 01, §2.3.3] | optional-capability | Protocol conformance test | [SRC-C N-56, D-32] | AC-AGENT (family) |
| AVUI-CPP-001 | [file 01, §2.4.4] | core-1.0 | Build-matrix verification | [SRC-C D-04] | AC-CPP (family) |
| AVUI-PY-001 | [file 01, §2.4.4] | core-1.0 | Packaging/install test in CI | [SRC-C D-21, N-06] | AC-PY (family) |
| AVUI-ABI-001 | [file 01, §2.4.4] | staged-1.0 | ABI conformance test; Protocol conformance test | [SRC-C C-08, D-06, D-07, N-05] | AC-CPP (AC-16) |
| AVUI-PORT-001 | [file 01, §2.4.4] | core-1.0 | Backend conformance suite; CI matrix entry | [SRC-C D-11, N-32]; retained item 29 | AC-PORT (family) |
| AVUI-PORT-002 | [file 01, §2.4.4] | core-1.0 | CI matrix entry (including `TERM=dumb`); Soak, fuzz, or failure-injection run | retained items 30, 31 | AC-PORT (family) |
| AVUI-DOM-001 | [file 02, §3.1.1] | core-1.0 | Specification review; Unit or property test (terminology lint over the master set) | [SRC-C C-06, D-02] | AC-LAYOUT (family) |
| AVUI-DOM-002 | [file 02, §3.1.1] | core-1.0 | Specification review; Unit or property test (schema/API surface lint) | [SRC-C C-06, D-02]; [SRC-A §13.6] | AC-LAYOUT (family) |
| AVUI-DOM-009 | [file 02, §3.1.1] | core-1.0 | Specification review; Unit or property test (compatibility-shim delegation) | [SRC-C C-06, D-02]; [SRC-A §13.6] | AC-LAYOUT (family) |
| AVUI-DOM-003 | [file 02, §3.2.3] | core-1.0 | API surface inspection; Unit or property test (rect algebra) | [SRC-C C-04]; [SRC-A §8.2] | AC-LAYOUT (family) |
| AVUI-DOM-004 | [file 02, §3.2.3] | core-1.0 | Schema validation test | [SRC-C C-04] | AC-LAYOUT (family) |
| AVUI-DOM-005 | [file 02, §3.2.3] | core-1.0 | Unit or property test (Unicode stress corpus) | [SRC-A §8.2]; DS:RENDER-021 | AC-LAYOUT (family) |
| AVUI-API-001 | [file 02, §3.2.3] | core-1.0 | Specification review (API surface inspection); Unit or property test (conformance corpus) | [SRC-C D-23] | AC-PARITY (family) |
| AVUI-API-002 | [file 02, §3.2.3] | core-1.0 | Specification review (API surface inspection) | [SRC-C D-23] | AC-PARITY (family) |
| AVUI-DOM-006 | [file 02, §3.3.3] | core-1.0 | Unit or property test; Schema validation test | retained item 125 | AC-LAYOUT (family) |
| AVUI-DOM-007 | [file 02, §3.3.3] | core-1.0 | Specification review; API surface inspection | retained item 125 | AC-LAYOUT (family) |
| AVUI-DOM-008 | [file 02, §3.3.3] | core-1.0 | Unit or property test; Headless golden display-list test | retained item 126 | AC-LAYOUT (family) |
| AVUI-DOM-010 | [file 02, §3.6] | core-1.0 | Specification review; Traceability-matrix audit | D-34; 02/27a; t/09; RUN-027/028/043 ●, FOC-001…008 ●; `runtime/view.py`, `focus/manager.py:611-617`; ratified from DESIGN 15 (2026-12-14) | AC-LAYOUT (family) |
| AVUI-DOM-011 | [file 02, §3.6] | core-1.0 | API surface inspection; Specification review | D-34; 02/27d; t/01, t/09; RUN-027 ●; DP-05, DP-06; ratified from DESIGN 15 (2026-12-14) | AC-LAYOUT (family) |
| AVUI-TAG-001 | [file 02, §3.3.3] | core-1.0 | Unit or property test; Specification review (namespace lint over framework tag assignments) | [SRC-C N-20]; DS:EVT-002 | AC-TAGS (family) |
| AVUI-TAG-002 | [file 02, §3.3.3] | staged-1.0 | Unit or property test; Specification review (inspector conformance check) | [SRC-C N-20, C-10] | AC-TAGS (family) |
| AVUI-STA-001 | [file 02, §3.4.3] | core-1.0 | Specification review; API surface inspection | [SRC-A §14.2, §5.4]; D01:STA-010; [SRC-C D-18] | AC-RENDER (family) |
| AVUI-STA-002 | [file 02, §3.4.3] | core-1.0 | Specification review | [SRC-C D-18] | AC-RENDER (family) |
| AVUI-STA-003 | [file 02, §3.4.3] | core-1.0 | Unit or property test (paint-purity conformance) | [SRC-A §14.3]; [SRC-C D-18] | AC-RENDER (family) |
| AVUI-STA-004 | [file 02, §3.4.3] | core-1.0 | Unit or property test (thread-identity assertion in debug/test builds) | [SRC-A §14.6]; [SRC-C C-03]; retained item 14 | AC-RENDER (family) |
| AVUI-STA-005 | [file 02, §3.4.3] | core-1.0 | Unit or property test (paint-twice-identical, state digest) | DS:CMP-005; D01:STA-008 | AC-RENDER (family) |
| AVUI-STA-006 | [file 02, §3.4.3] | core-1.0 | Unit or property test (invalidation accounting, cycle injection) | [SRC-A §14.6, §14.8]; [SRC-C D-18] | AC-RENDER (family) |
| AVUI-CTL-003 | [file 02, §3.5.2] | core-1.0 | Unit or property test; Protocol conformance test (control-plane addressing) | [SRC-C N-47, N-48, D-28]; retained item 125; [RAT §3] | AC-AGENT (family) |
| AVUI-CTL-004 | [file 02, §3.5.2] | core-1.0 | Unit or property test (encode/decode round-trip and canonical-form comparison over an adversarial ID corpus) | [SRC-C N-48] | AC-AGENT (family) |
| AVUI-CTL-005 | [file 02, §3.5.2] | core-1.0 | Unit or property test; Specification review | [SRC-C N-48] | AC-AGENT (family) |
| AVUI-CTL-006 | [file 02, §3.5.2] | core-1.0 | Specification review | [SRC-C N-48, D-28]; [RAT §3] | AC-AGENT (family) |
| AVUI-CTL-007 | [file 02, §3.5.2] | core-1.0 | Unit or property test (chain conformance corpus); Specification review | [SRC-C N-48]; [RAT §3] | AC-AGENT (family) |
| AVUI-RUN-001 | [file 03, §4.1.6] | core-1.0 | Headless golden display-list test (mode equivalence); Specification review | retained items 1–5; AVUI-ARCH-003 | AC-RECOVERY (family) |
| AVUI-RUN-002 | [file 03, §4.1.6] | core-1.0 | Headless golden display-list test | retained item 5; [SRC-C C-11]; DS:ARCH-002 | AC-RECOVERY (family) |
| AVUI-RUN-003 | [file 03, §4.1.6] | core-1.0 | Unit or property test (import/construction side-effect scan); Specification review | retained item 6; D01:API-007; [SRC-A §25.7] | AC-RECOVERY (family) |
| AVUI-RUN-004 | [file 03, §4.1.6] | core-1.0 | Pseudo-terminal test with a VT parser; Acceptance scenario run (AC-01) | retained item 9; DS:API-001, DS:API-002 | AC-01 |
| AVUI-RUN-005 | [file 03, §4.1.6] | core-1.0 | Unit or property test (concurrent headless Applications) | retained item 8; [SRC-A §5.4] | AC-RECOVERY (family) |
| AVUI-RUN-006 | [file 03, §4.1.6] | core-1.0 | Acceptance scenario run; Pseudo-terminal test with a VT parser | retained items 7, 21; [SRC-A §11.7] | AC-RECOVERY (family) |
| AVUI-RUN-007 | [file 03, §4.2.6] | core-1.0 | Unit or property test (writer-identity assertion); Specification review | retained item 14; DS:ARCH-010, DS:ARCH-011; D01:CON-001 | AC-RECOVERY (family) |
| AVUI-RUN-008 | [file 03, §4.2.6] | core-1.0 | Specification review; Unit or property test | [SRC-C C-03]; retained item 14 | AC-RECOVERY (family) |
| AVUI-RUN-009 | [file 03, §4.2.6] | core-1.0 | Unit or property test (debug-build mutation assertion) | [SRC-B §2.4 C2]; [SRC-C C-03] | AC-RECOVERY (family) |
| AVUI-RUN-010 | [file 03, §4.2.6] | core-1.0 | Performance gate (frame-time watchdog); Unit or property test | [SRC-B §2.4 C3]; retained item 16 | AC-PERF (AC-18) |
| AVUI-RUN-011 | [file 03, §4.2.6] | core-1.0 | Soak, fuzz, or failure-injection run (deadlock injection); Specification review | [SRC-B §2.4 C4] | AC-SEC (AC-08) |
| AVUI-RUN-012 | [file 03, §4.2.6] | core-1.0 | Pseudo-terminal test with a VT parser; CI matrix entry | [SRC-B §2.4 C5]; [SRC-C D-11] | AC-RECOVERY (family) |
| AVUI-RUN-013 | [file 03, §4.2.6] | core-1.0 | API surface inspection | retained item 14; D01:BCK-005 | AC-RECOVERY (family) |
| AVUI-RUN-014 | [file 03, §4.2.6] | core-1.0 | Unit or property test (thread/context-identity assertion) | retained item 14; [SRC-B §2.4 C1]; D01:BCK-006 | AC-RECOVERY (family) |
| AVUI-RUN-015 | [file 03, §4.2.6] | core-1.0 | Specification review | [SRC-C C-02, D-08]; AVUI-ARCH-004 | AC-RECOVERY (family) |
| AVUI-RUN-016 | [file 03, §4.2.6] | core-1.0 | Specification review | [SRC-C C-02] | AC-RECOVERY (family) |
| AVUI-RUN-017 | [file 03, §4.2.6] | optional-capability | Soak, fuzz, or failure-injection run (worker kill/`kill -9` matrix) | [SRC-B §8.5]; DS:IPC-030 | AC-SEC (AC-08) |
| AVUI-RUN-018 | [file 03, §4.2.6] | core-1.0 | Unit or property test (codec round-trip under arbitrary chunking) | [SRC-B §8.3]; [RAT §6, §7] | AC-RECOVERY (family) |
| AVUI-RUN-019 | [file 03, §4.2.6] | core-1.0 | Specification review; Unit or property test | DS:IPC-001; [SRC-C C-08] | AC-RECOVERY (family) |
| AVUI-RUN-020 | [file 03, §4.2.6] | core-1.0 | Unit or property test (version-negotiation corpus) | DS:IPC-010 | AC-RECOVERY (family) |
| AVUI-RUN-021 | [file 03, §4.2.6] | optional-capability | Unit or property test (desync injection) | DS:ARCH-020; DS:IPC-020 | AC-RECOVERY (family) |
| AVUI-RUN-022 | [file 03, §4.2.6] | core-1.0 | Soak, fuzz, or failure-injection run; Unit or property test | DS:IPC-002, DS:IPC-003; [SRC-B §6.5] | AC-SEC (AC-08) |
| AVUI-RUN-023 | [file 03, §4.2.6] | core-1.0 | Soak, fuzz, or failure-injection run (IPC decoder fuzzing) | [SRC-B §8.3] | AC-SEC (AC-08) |
| AVUI-RUN-024 | [file 03, §4.2.6] | optional-capability | Binding smoke test; Specification review | [RAT §6, §7]; [SRC-C C-08] | AC-CPP (AC-16) |
| AVUI-BCK-001 | [file 03, §4.2.6] | core-1.0 | Backend conformance suite; API surface inspection | DS:ARCH-001; D01:BCK-001 | AC-PORT (family) |
| AVUI-BCK-002 | [file 03, §4.2.6] | core-1.0 | Pseudo-terminal test with a VT parser; Acceptance scenario run (AC-01) | DS:API-001, DS:API-002; DS:IPC-030 | AC-01 |
| AVUI-BCK-003 | [file 03, §4.2.6] | optional-capability | Build-target inspection; Delivery-pipeline inspection (import/linkage gate) | DS:ARCH-010, DS:ARCH-011 | AC-PORT (family) |
| AVUI-RUN-025 | [file 03, §4.3.3] | core-1.0 | Unit or property test (FSM transition corpus) | retained item 11; [SRC-A §11.2, App. A.1] | AC-RECOVERY (family) |
| AVUI-RUN-026 | [file 03, §4.3.3] | core-1.0 | Unit or property test | retained item 11; [SRC-A §11.2] | AC-RECOVERY (family) |
| AVUI-RUN-027 | [file 03, §4.3.3] | optional-capability | Unit or property test (FSM corpus); Headless golden display-list test (atomic switch) | retained item 12; DS:WIN-010, DS:WIN-011, DS:WIN-012; [RAT §6] | AC-RECOVERY (family) |
| AVUI-RUN-028 | [file 03, §4.3.3] | core-1.0 | Unit or property test | [RAT §6]; retained item 12 | AC-RECOVERY (family) |
| AVUI-RUN-029 | [file 03, §4.3.3] | core-1.0 | Acceptance scenario run (AC-01); Unit or property test | retained items 6, 9; [SRC-A §11.3]; DS:CFG-050 | AC-01 |
| AVUI-RUN-030 | [file 03, §4.3.3] | core-1.0 | Acceptance scenario run; Unit or property test | retained item 22 (partial); [SRC-A §11.5]; DS:IPC-030 | AC-RECOVERY (family) |
| AVUI-RUN-031 | [file 03, §4.3.3] | core-1.0 | Soak, fuzz, or failure-injection run (cleanup-failure matrix) | retained item 22; [SRC-A §11.5] | AC-SEC (AC-08) |
| AVUI-RUN-032 | [file 03, §4.3.3] | staged-1.0 | Acceptance scenario run; Pseudo-terminal test with a VT parser | [RAT §6] | AC-RECOVERY (family) |
| AVUI-RUN-043 | [file 03, §4.3.3] | core-1.0 | Unit or property test (switch-preservation and worker-reaping cases) | retained item 12; DS:WIN-012 | AC-RECOVERY (family) |
| AVUI-RUN-047 | [file 03, §4.3.3] | core-1.0 | Headless golden display-list test | D-34; 02/27a, 02/27d; RUN-043 ●; `focus/manager.py:611-617`; ratified from DESIGN 15 (2026-12-14) | AC-RECOVERY (family) |
| AVUI-RUN-033 | [file 03, §4.4.5] | core-1.0 | Unit or property test (ordering, coalescing, bound enforcement) | retained item 13; D01:EVT-017, D01:EVT-018, D01:EVT-020 | AC-RECOVERY (family) |
| AVUI-RUN-034 | [file 03, §4.4.5] | core-1.0 | Unit or property test (concurrent posting) | retained item 13; [SRC-A §15.9] | AC-RECOVERY (family) |
| AVUI-RUN-035 | [file 03, §4.4.5] | core-1.0 | Unit or property test (scope-teardown accounting) | retained items 15, 17; [SRC-A §21] | AC-RECOVERY (family) |
| AVUI-RUN-036 | [file 03, §4.4.5] | core-1.0 | Unit or property test | retained item 15; [SRC-A §21] | AC-RECOVERY (family) |
| AVUI-RUN-037 | [file 03, §4.4.5] | core-1.0 | Unit or property test (virtual-time conformance) | retained item 18; DS:DATA-030; DS:TEST-010 | AC-RECOVERY (family) |
| AVUI-RUN-038 | [file 03, §4.4.5] | core-1.0 | Unit or property test; Pseudo-terminal test with a VT parser (resize storm) | retained item 19; DS:RENDER-040 | AC-RECOVERY (family) |
| AVUI-RUN-039 | [file 03, §4.4.5] | core-1.0 | Soak, fuzz, or failure-injection run (firehose scenario); Acceptance scenario run (AC-11) | retained item 20; D01:EVT-019, D01:CON-012; DS:DATA-040 | AC-11 |
| AVUI-RUN-040 | [file 03, §4.4.5] | core-1.0 | Performance gate; Unit or property test | retained item 16; DS:DATA-031; [SRC-B §2.4 C3] | AC-PERF (AC-18) |
| AVUI-RUN-041 | [file 03, §4.5.1] | core-1.0 | Acceptance scenario run (CLI); Schema validation test | retained item 10; [RAT §9] | AC-RECOVERY (family) |
| AVUI-RUN-042 | [file 03, §4.5.1] | core-1.0 | Specification review; Unit or property test | retained item 10; DS:OBS-020 | AC-RECOVERY (family) |
| AVUI-RUN-048 | [file 03, §4.6.1] | core-1.0 | API surface inspection; Unit or property test | D-34; 02/30; t/12 §2 (Worker/WorkerState); RUN-040 ●, WID-034 ●; `workers.py:127`, `widget_worker.hpp:109-137`, `executor.py:53-68` vs `executor.hpp:52`; ADR-0009; ratified from DESIGN 17 (2026-12-13) | AC-RECOVERY (family) |
| AVUI-RUN-049 | [file 03, §4.6.1] | core-1.0 | Specification review; Unit or property test | D-34; 02/30; t/12 §2 (StateChanged); RUN-042 ●; DP-06; provider `worker_*` counters precedent (`api_surface.json:2378-2420`); ratified from DESIGN 17 (2026-12-13) | AC-RECOVERY (family) |
| AVUI-RUN-050 | [file 03, §4.6.1] | core-1.0 | Unit or property test; Specification review | D-34; 02/30; t/12 §2; RUN-035/036 ●; p/05 abort-on-change precedent; NEXT `wairu-participant-controls.md`; ratified from DESIGN 17 (2026-12-13) | AC-RECOVERY (family) |
| AVUI-RUN-053 | [file 03, §4.6.1] | core-1.0 | API surface inspection; Unit or property test | D-34; 02/30; t/12 §5 (cancel_group/cancel_node); RUN-035/036 ●; NEXT `wairu-participant-controls.md:29`, `wairu-coordination-views.md:26`; ADR-0009; ratified from DESIGN 17 (2026-12-13) | AC-RECOVERY (family) |
| AVUI-RUN-055 | [file 03, §4.5.1] | core-1.0 | API surface inspection; Conformance parity suite | D-34; RUN-041/042 ●; 02/30; `worker_supervisor.hpp:113` inspect precedent; `docs/python_workers.md` (no-payload counters); DP-07; ratified from DESIGN 17 (2026-12-13) | AC-PARITY (AC-20) |
| AVUI-RUN-051 | [file 03, §4.6.1] | core-1.0 | Headless golden display-list test; Unit or property test | D-34; 02/30; t/12 §3 (pull-only upstream); r/05 §track, p/05 (bounded bridge, single-flight, ~3 Hz — adopted disciplines); DP-05; NEXT `wairu-participant-controls.md:17,32`; planned Part 16 consumer; ratified from DESIGN 17 (2026-12-14) | AC-RECOVERY (family) |
| AVUI-RUN-052 | [file 03, §4.6.1] | core-1.0 | Unit or property test; Headless golden display-list test | D-34; 02/30; t/12 §7 (no upstream timeouts — native addition); RUN-037 ●; landed 30 s widget-worker completion timeout (`widget_worker.hpp:30`); DP-06; ratified from DESIGN 17 (2026-12-14) | AC-RECOVERY (family) |
| AVUI-RUN-054 | [file 03, §4.6.1] | core-1.0 | Unit or property test; Traceability-matrix audit | D-34; ADR-0009; `workers.py:207-212`, `asyncio_runtime.py:127-153`; t/12 §7 (DeadlockError precedent); ratified from DESIGN 17 (2026-12-14) | AC-RECOVERY (family) |
| AVUI-RUN-056 | [file 03, §4.6.1] | core-1.0 | Specification review; Traceability-matrix audit | D-34; D-31; invariant 10; RUN-017/040 ●, WID-034 ●; `executor.py:20-23` vs `executor.hpp:26-28`; ADR-0009; ratified from DESIGN 17 (2026-12-14) | AC-PARITY (AC-20) |
| AVUI-RUN-057 | [file 03, §4.6.1] | core-1.0 | Specification review; Traceability-matrix audit | D-34; AVUI-DOC-017/018 ●; r/05, p/02, p/05, t/12; DP-02/03/04; comparison/00 §4/§7; ratified from DESIGN 17 (2026-12-14) | AC-RECOVERY (family) |
| AVUI-RUN-058 | [file 03, §4.6.1] | core-1.0 | Specification review; Traceability-matrix audit | D-34; p/02 (inputhook); RUN-006 ●, RUN-024 ● (row tension — Part 00); API-001/002 ●; DP-04; ratified from DESIGN 17 (2026-12-14) | AC-RECOVERY (family) |
| AVUI-RUN-044 | [file 03, §4.7] | core-1.0 | API surface inspection; Headless golden display-list test | D-34; 02/31; t/01; RUN-007…016, 033…040 ●; `runtime/scheduler.py:189-217`, `_application.py:897`; ratified from DESIGN 15 (2026-12-14) | AC-RECOVERY (family) |
| AVUI-RUN-045 | [file 03, §4.7] | core-1.0 | Headless golden display-list test; Conformance parity suite | D-34; 02/32b (priority 14); t/11; RUN-007…016 ●; DP-03; ratified from DESIGN 15 (2026-12-14) | AC-PARITY (AC-20) |
| AVUI-RUN-046 | [file 03, §4.7] | core-1.0 | Headless golden display-list test | D-34; t/11; A11Y-001…007 ●; `runtime/scheduler.py` reduced-motion hook; ratified from DESIGN 15 (2026-12-14) | AC-RECOVERY (family) |
| AVUI-BCK-004 | [file 04, §5.1.8] | core-1.0 | Backend conformance suite; API surface inspection | retained item 23; [SRC-A §12.2]; [SRC-B §4.4] | AC-PORT (family) |
| AVUI-BCK-005 | [file 04, §5.1.8] | core-1.0 | Delivery-pipeline inspection (import/linkage gate); API surface inspection | retained item 23; DS:ARCH-001; D01:BCK-001, D01:BCK-005 | AC-PORT (family) |
| AVUI-BCK-006 | [file 04, §5.1.8] | core-1.0 | Schema validation test; Headless golden display-list test; Conformance parity suite | retained item 24; [SRC-C N-02] | AC-PARITY (AC-20) |
| AVUI-BCK-007 | [file 04, §5.1.8] | core-1.0 | Backend conformance suite; CI matrix entry (SSH/tmux/screen profiles) | retained items 25, 31; [SRC-C N-33] | AC-PORT (family) |
| AVUI-BCK-008 | [file 04, §5.1.8] | core-1.0 | Headless golden display-list test; Unit or property test | retained item 27; D01:BCK-015; DS:TEST-001 | AC-PORT (family) |
| AVUI-BCK-009 | [file 04, §5.1.8] | core-1.0 | Backend conformance suite; CI matrix entry (Windows tiers) | retained item 29; [SRC-C D-11, N-32] | AC-PORT (family) |
| AVUI-BCK-010 | [file 04, §5.1.8] | core-1.0 | CI matrix entry (`TERM=dumb`); Backend conformance suite | retained items 30, 31; [SRC-B §15] | AC-PORT (family) |
| AVUI-BCK-011 | [file 04, §5.1.8] | core-1.0 | Pseudo-terminal test with a VT parser; Acceptance scenario run (AC-03) | retained item 32; DS:RENDER-040 | AC-03 |
| AVUI-BCK-012 | [file 04, §5.1.8] | core-1.0 | Pseudo-terminal test with a VT parser (pair exhaustion, truecolor, sync-output cases) | retained items 33–35; DS:RENDER-030, DS:RENDER-031; DS:EVT-032 | AC-PORT (family) |
| AVUI-BCK-013 | [file 04, §5.1.8] | core-1.0 | Soak, fuzz, or failure-injection run; Pseudo-terminal test with a VT parser | retained item 23; [SRC-A §12.6]; D01:BCK-009; D01:REN-016 | AC-PORT (family) |
| AVUI-BCK-014 | [file 04, §5.1.8] | staged-1.0 | Backend conformance suite; CI matrix entry (Windows tiers, Python realization) | retained items 26, 28, 29; [SRC-C C-07, D-11, N-32] | AC-PORT (family) |
| AVUI-BCK-015 | [file 04, §5.1.8] | core-1.0 | Pseudo-terminal test with a VT parser (exact enable/disable byte chains); Unit or property test (motion-flood coalescing under `INPUT_EVENT_CAPACITY`); Backend conformance suite | D-34; Part 19 §D19.1; p/01, t/07–08 any-motion enable precedent; ratified from DESIGN 19 (2026-12-14) | AC-PORT (family) |
| AVUI-BCK-016 | [file 04, §5.1.8] | core-1.0 | Pseudo-terminal test with a VT parser (probe-gated push bytes; non-kitty zero kitty writes); Unit or property test (CSI u associated-text gate on/off) | D-34; t/07 kitty `1\|8\|16` push precedent; ratified from DESIGN 19 (2026-12-14) | AC-PORT (family) |
| AVUI-BCK-017 | [file 04, §5.1.8] | core-1.0 | Pseudo-terminal test with a VT parser (exact reply consumed, unrelated input preserved, no-reply fallback); Backend conformance suite (never-hang ≤ 100 ms budget) | D-34; Part 19 §D19.3; r/01 sync-output naming; ratified from DESIGN 19 (2026-12-14) | AC-PORT (family) |
| AVUI-BCK-018 | [file 04, §5.1.8] | core-1.0 | Pseudo-terminal test with a VT parser (`t` reply parse; multiplexer stamps keep enable off); Backend conformance suite (settle + full-damage unchanged) | D-34; Part 19 §D19.4; r/01, t/08 resize/multiplexer precedent; ratified from DESIGN 19 (2026-12-14) | AC-PORT (family) |
| AVUI-BCK-019 | [file 04, §5.1.8] | core-1.0 | Pseudo-terminal test with a VT parser (pixel decode + clamp; `?1016l` teardown); Backend conformance suite (non-affirming degrade, no error) | D-34; Part 19 §D19.5; t/08 pixel-mouse gating; ratified from DESIGN 19 (2026-12-14) | AC-PORT (family) |
| AVUI-BCK-020 | [file 04, §5.1.8] | core-1.0 | Backend conformance suite (pre-fix clipboard=false on every profile; post-fix opt-in write, counted drops, no `?52c`); Unit or property test | D-34; Part 19 §D19.6; DESIGN/02 row 38 fold-in (same change set); ADR-0012 local-only evidence; ratified from DESIGN 19 (2026-12-14) | AC-PORT (family) |
| AVUI-BCK-021 | [file 04, §5.1.8] | core-1.0 | Unit or property test (env matrix: spellings→levels, `NO_COLOR` outranks, invalid falls back with one bounded diagnostic); Backend conformance suite | D-34; Part 19 §D19.7; r/01, p/07 env-color channels; ratified from DESIGN 19 (2026-12-14) | AC-PORT (family) |
| AVUI-BCK-022 | [file 04, §5.1.8] | core-1.0 | Performance gate (per-backend rows with wall-clock ceilings; seeded regression trips the gate); Schema validation test (`avui.backend-performance/v1` extension) | D-34; Part 19 §D19.10; ADR-0010 ceiling-amendment pattern; ADR-0012 local-only rows; ratified from DESIGN 19 (2026-12-14) | AC-PORT (family) |
| AVUI-REN-001 | [file 04, §5.2.8] | core-1.0 | Unit or property test (tree-invariant corpus) | retained item 36; D01:DOM-001…003, D01:DOM-009 | AC-RENDER (family) |
| AVUI-REN-002 | [file 04, §5.2.8] | core-1.0 | Unit or property test (Unicode stress corpus); Schema validation test | retained items 38, 39; DS:RENDER-020; D01:REN-005, D01:REN-006 | AC-RENDER (family) |
| AVUI-REN-003 | [file 04, §5.2.8] | core-1.0 | Headless golden display-list test; Conformance parity suite | retained item 37; [SRC-C N-34]; DS:ARCH-002; D01:REN-002, D01:REN-009 | AC-PARITY (AC-20) |
| AVUI-REN-004 | [file 04, §5.2.8] | core-1.0 | Unit or property test (clipping corpus); API surface inspection | retained item 40; DS:RENDER-010 | AC-RENDER (family) |
| AVUI-REN-005 | [file 04, §5.2.8] | core-1.0 | Headless golden display-list test (replay determinism) | retained item 40; [SRC-C C-11]; DS:ARCH-002 | AC-RENDER (family) |
| AVUI-REN-006 | [file 04, §5.2.8] | core-1.0 | Unit or property test (paint-twice-identical plus state digest) | retained item 40; DS:CMP-005; D01:STA-008 | AC-RENDER (family) |
| AVUI-REN-007 | [file 04, §5.2.8] | core-1.0 | Unit or property test (pipeline-stage instrumentation); Performance gate | retained item 41; [SRC-B §4.1]; [SRC-A §17.4] | AC-PERF (AC-18) |
| AVUI-REN-008 | [file 04, §5.2.8] | core-1.0 | Performance gate (idle CPU); Soak, fuzz, or failure-injection run | retained item 41; DS:RENDER-002, DS:RENDER-003; D01:PERF-001 | AC-PERF (AC-18) |
| AVUI-REN-009 | [file 04, §5.2.8] | core-1.0 | Unit or property test (mutation-timing assertion) | retained item 36; DS:RENDER-001 | AC-RENDER (family) |
| AVUI-REN-010 | [file 04, §5.2.8] | core-1.0 | Unit or property test (coalescing walkthrough corpus, including Table in §5.2.6) | retained item 42; [SRC-B §4.2] | AC-RENDER (family) |
| AVUI-REN-011 | [file 04, §5.2.8] | core-1.0 | Unit or property test (diff-equivalence property over the Unicode stress corpus); Pseudo-terminal test with a VT parser | retained item 43; DS:RENDER-022; [SRC-B App. C]; D01:REN-010…012 | AC-RENDER (family) |
| AVUI-REN-012 | [file 04, §5.2.8] | core-1.0 | Soak, fuzz, or failure-injection run; Unit or property test | retained item 43; D01:REN-016 | AC-RENDER (family) |
| AVUI-REN-013 | [file 04, §5.2.8] | core-1.0 | Headless golden display-list test (overlay corpus) | retained item 44; [SRC-A §17.7, §17.8] | AC-RENDER (family) |
| AVUI-REN-014 | [file 04, §5.2.8] | core-1.0 | Headless golden display-list test (cursor/title corpus) | retained item 65; D01:REN-022; D01:FOC-016 | AC-RENDER (family) |
| AVUI-REN-015 | [file 04, §5.2.8] | core-1.0 | Pseudo-terminal test with a VT parser; Backend conformance suite | D-34; This part §F5; ptk/07 emission catalog; textual/08 DEC-2026 gating; AVUI-BCK-005/013 seam; ratified from DESIGN 10 (2026-12-13) | AC-RENDER (family) |
| AVUI-REN-016 | [file 04, §5.2.8] | core-1.0 | Unit or property test (diagnostics counter corpus); Soak, fuzz, or failure-injection run | D-34; AVUI-REN-004 (clip-and-count); AVUI-TXT-003 (width-lie); `observability/overlay_render.py:97-138`; this part §F1/F4; ratified from DESIGN 10 (2026-12-13) | AC-SEC (AC-08) |
| AVUI-TXT-001 | [file 04, §5.3.5] | core-1.0 | Unit or property test (Unicode stress corpus); Conformance parity suite | retained item 53; [SRC-C D-22]; DS:RENDER-021; D01:REN-005 | AC-PARITY (AC-20) |
| AVUI-TXT-002 | [file 04, §5.3.5] | core-1.0 | Unit or property test (control-character corpus) | retained item 53; DS:RENDER-021 | AC-RENDER (family) |
| AVUI-TXT-003 | [file 04, §5.3.5] | core-1.0 | Pseudo-terminal test with a VT parser; Backend conformance suite | retained item 53; DS:RENDER-022 | AC-RENDER (family) |
| AVUI-TXT-004 | [file 04, §5.3.5] | core-1.0 | Specification review; API surface inspection | [SRC-C D-23] | AC-RENDER (family) |
| AVUI-TXT-005 | [file 04, §5.3.5] | core-1.0 | Unit or property test (truncation/wrap corpus over the Unicode stress corpus) | retained item 54; DS:CMP-110 | AC-RENDER (family) |
| AVUI-TXT-006 | [file 04, §5.3.5] | core-1.0 | Unit or property test (hostile-sequence corpus); Soak, fuzz, or failure-injection run | retained item 55; DS:SEC-011; D01:BCK-012 | AC-SEC (AC-08) |
| AVUI-TXT-007 | [file 04, §5.3.5] | core-1.0 | Headless golden display-list test (reduced-motion corpus) | retained item 56; DS:STY-014; D01:A11Y-005 | AC-RENDER (family) |
| AVUI-TXT-008 | [file 04, §5.3.5] | core-1.0 | Conformance parity suite; Soak, fuzz, or failure-injection run (version-mismatch injection) | D-34; `text/_unicode.py:8-29`; `text/unicode_impl.hpp:41-77`; AVUI-CPP-015; this part §F2; ratified from DESIGN 10 (2026-12-13) | AC-SEC (AC-08) |
| AVUI-TXT-009 | [file 04, §5.3.5] | core-1.0 | Specification review; API surface inspection (change-set audit per DP-07) | D-34; This part §F2; survey rich/03 (21-version fan-out as counter-design); AVUI-DOC-003 provenance rule; ratified from DESIGN 10 (2026-12-13) | AC-RENDER (family) |
| AVUI-TXT-010 | [file 04, §5.3.5] | core-1.0 | Unit or property test (cache-invalidation walkthrough corpus); Performance gate | D-34; `widgets/text_buffer.py:1084-1330`; `cpp/…/text_buffer.hpp:26,159`; AVUI-TXT-005 (extension); DS:CMP-110; DP-03; ratified from DESIGN 10 (2026-12-13) | AC-PERF (AC-18) |
| AVUI-TXT-011 | [file 04, §5.3.5] | core-1.0 | Unit or property test (Unicode stress corpus); Conformance parity suite | D-34; `text/width.py:49-66`; AVUI-TXT-001 (extension); survey rich/03 VS16 handling; ratified from DESIGN 10 (2026-12-13) | AC-PARITY (AC-20) |
| AVUI-TXT-012 | [file 04, §5.3.5] | core-1.0 | Unit or property test (wrap corpus over the Unicode stress corpus); Headless golden display-list test | D-34; `widgets/text_buffer.py:1330-1369`; AVUI-TXT-005 (extension); survey rich/03 `divide_line` (divergence recorded); ratified from DESIGN 10 (2026-12-13) | AC-RENDER (family) |
| AVUI-TXT-013 | [file 04, §5.3.5] | core-1.0 | API surface inspection; Unit or property test | D-34; `widgets/table.py:2648-2674`; AVUI-LAY-005; survey rich/03 `Measurement` (non-adoption recorded); ratified from DESIGN 10 (2026-12-13) | AC-RENDER (family) |
| AVUI-TXT-014 | [file 04, §5.3.5] | core-1.0 | API surface inspection; Unit or property test (span-domain corpus) | D-34; `render/sgr.py:19-31, 168-229`; `text/positions.py`; AVUI-TXT-004/006 (extensions); DP-08; ratified from DESIGN 10 (2026-12-13) | AC-RENDER (family) |
| AVUI-LAY-001 | [file 04, §5.4.6] | core-1.0 | Schema validation test; Unit or property test | retained item 45; [SRC-B §3.4.1] | AC-LAYOUT (family) |
| AVUI-LAY-002 | [file 04, §5.4.6] | core-1.0 | Headless golden display-list test (container corpus); Specification review | retained item 46; [SRC-C D-16] | AC-LAYOUT (family) |
| AVUI-LAY-003 | [file 04, §5.4.6] | core-1.0 | Unit or property test (distribution corpus) | retained item 47; DS:CMP-011; [SRC-B §3.4.3] | AC-LAYOUT (family) |
| AVUI-LAY-004 | [file 04, §5.4.6] | core-1.0 | Unit or property test (layout algebra property) | retained item 47; DS:CMP-011 | AC-LAYOUT (family) |
| AVUI-LAY-005 | [file 04, §5.4.6] | core-1.0 | Unit or property test (measure/paint agreement corpus) | retained item 48; [SRC-A §18.5] | AC-LAYOUT (family) |
| AVUI-LAY-006 | [file 04, §5.4.6] | core-1.0 | Headless golden display-list test (collapse corpus); Unit or property test | retained item 50; DS:CMP-004; [SRC-B §3.3.1] | AC-LAYOUT (family) |
| AVUI-LAY-007 | [file 04, §5.4.6] | core-1.0 | Acceptance scenario run (AC-03); Pseudo-terminal test with a VT parser | retained item 50; DS:RENDER-040; D01:LAY-012…015 | AC-03 |
| AVUI-LAY-008 | [file 04, §5.4.6] | core-1.0 | Headless golden display-list test (overflow corpus) | retained item 49; [SRC-A §18.7] | AC-LAYOUT (family) |
| AVUI-LAY-009 | [file 04, §5.4.6] | core-1.0 | Unit or property test (oscillation corpus); Soak, fuzz, or failure-injection run | retained item 51; D01:LAY-019 | AC-PERF (AC-11) |
| AVUI-LAY-010 | [file 04, §5.4.6] | core-1.0 | Acceptance scenario run (CLI `explain-layout`); Schema validation test (JSON form) | retained item 52; [SRC-C N-28]; D01:LAY-020 | AC-LAYOUT (family) |
| AVUI-LAY-011 | [file 04, §5.4.6] | staged-1.0 | Headless golden display-list test (container corpus); Specification review | retained item 46; [SRC-C D-16]; [RAT §2] | AC-LAYOUT (family) |
| AVUI-LAY-012 | [file 04, §5.4.6] | core-1.0 | Unit or property test (both runtimes; property corpus); Conformance parity suite (cross-runtime) | D-34; D-16 (scroll mandatory); matrix row 12; this part (F1); ratified from DESIGN 12 (2026-12-13) | AC-PARITY (AC-20) |
| AVUI-LAY-013 | [file 04, §5.4.6] | core-1.0 | Unit or property test (both runtimes); API surface inspection; Specification review | D-34; D-16; AVUI-DOC-019 rows 5/11; this part (F1); ratified from DESIGN 12 (2026-12-13) | AC-LAYOUT (family) |
| AVUI-LAY-014 | [file 04, §5.4.6] | core-1.0 | Acceptance scenario run (PTY; keyboard-only); Unit or property test (both runtimes); Headless golden display-list test | D-34; AVUI-A11Y-001/002/007; this part (F1); ratified from DESIGN 12 (2026-12-13) | AC-LAYOUT (family) |
| AVUI-LAY-015 | [file 04, §5.4.6] | core-1.0 | Unit or property test (both runtimes; property corpus); Conformance parity suite (cross-runtime) | D-34; matrix row 12; textual/02 scroll-visible contract; this part (F3a); ratified from DESIGN 12 (2026-12-13) | AC-PARITY (AC-20) |
| AVUI-LAY-016 | [file 04, §5.4.6] | core-1.0 | Unit or property test (both runtimes); Headless golden display-list test; Conformance parity suite (cross-runtime) | D-34; ptk Float flip contract (p/03); this part (F3b); ratified from DESIGN 12 (2026-12-13) | AC-PARITY (AC-20) |
| AVUI-LAY-017 | [file 04, §5.4.6] | core-1.0 | Unit or property test (both runtimes); Headless golden display-list test (nested corpus); Acceptance scenario run (PTY; keyboard-only) | D-34; NEXT/wairu-coordination-views.md (independently scrolling views); matrix row 12; this part (F2); ratified from DESIGN 12 (2026-12-13) | AC-LAYOUT (family) |
| AVUI-LAY-018 | [file 04, §5.4.6] | core-1.0 | Unit or property test (both runtimes); Specification review; Traceability-matrix audit | D-34; ptk/03 counter-example (matrix §4/§7); NEXT/wrapped-text-paint.md; this part (F4); ratified from DESIGN 12 (2026-12-13) | AC-LAYOUT (family) |
| AVUI-LAY-019 | [file 04, §5.4.6] | core-1.0 | Unit or property test (both runtimes); Specification review | D-34; ptk/03 ConditionalContainer; DP-03; this part (F5); ratified from DESIGN 12 (2026-12-13) | AC-LAYOUT (family) |
| AVUI-LAY-020 | [file 04, §5.4.6] | core-1.0 | Unit or property test (both runtimes); Specification review | D-34; AVUI-DAT-026; matrix row 12 EXCEEDS; this part (§Gap analysis); ratified from DESIGN 12 (2026-12-13) | AC-LAYOUT (family) |
| AVUI-LAY-021 | [file 04, §5.4.6] | core-1.0 | Specification review; Traceability-matrix audit | D-34; matrix row 11 ("No %-of-viewport units"); D-17 boundary; this part; ratified from DESIGN 12 (2026-12-13) | AC-LAYOUT (family) |
| AVUI-STY-001 | [file 04, §5.5.2] | core-1.0 | Specification review; Unit or property test (merge algebra) | [SRC-C D-17]; [SRC-A §19.2, §19.3] | AC-RENDER (family) |
| AVUI-STY-002 | [file 04, §5.5.2] | core-1.0 | Unit or property test (selector truth tables, shared with [file 08]); Specification review | [RAT §5]; D01:STA-010 | AC-RENDER (family) |
| AVUI-STY-003 | [file 04, §5.5.2] | core-1.0 | Headless golden display-list test (theme corpus); Unit or property test | DS:THEME-010; [SRC-A §19.4] | AC-RENDER (family) |
| AVUI-STY-004 | [file 04, §5.5.2] | core-1.0 | Acceptance scenario run (AC-10); Headless golden display-list test (across capability profiles) | DS:THEME-001; retained item 56 link; [SRC-B §10] | AC-10 |
| AVUI-STY-005 | [file 04, §5.5.2] | core-1.0 | Headless golden display-list test (mono profile corpus); Specification review | DS:THEME-003; D01:STY-008, D01:STY-009; D01:A11Y-002 | AC-RENDER (family) |
| AVUI-STY-006 | [file 04, §5.5.2] | core-1.0 | Headless golden display-list test (ASCII/`LC_ALL=C` corpus); CI matrix entry | DS:THEME-020; DS:CMP-150 | AC-RENDER (family) |
| AVUI-STY-007 | [file 04, §5.5.2] | core-1.0 | Unit or property test (theme-switch corpus); Headless golden display-list test | DS:THEME-011; D01:STY-011, D01:STY-012; [RAT §8] | AC-RENDER (family) |
| AVUI-STY-008 | [file 04, §5.5.2] | core-1.0 | Conformance parity suite; Headless golden display-list test (attribute corpus regeneration) | D-34; `render/style.py:30-37`; C++ `style.hpp:69`; survey r/02 (Style attrs, `underline2`/`conceal`); matrix row 7; this part §F1; ratified from DESIGN 11 (2026-12-13) | AC-PARITY (AC-20) |
| AVUI-STY-009 | [file 04, §5.5.2] | core-1.0 | Unit or property test (shared markup corpus); Headless golden display-list test | D-34; Matrix row 5 (GAP); Part 02 priority rank 4; surveys r/02 (markup grammar), t/03 §4.2 (markup subset); this part §F3; ratified from DESIGN 11 (2026-12-13) | AC-RENDER (family) |
| AVUI-STY-010 | [file 04, §5.5.2] | core-1.0 | Headless golden display-list test (per-theme × glyph-set × color-level frames); API surface inspection | D-34; `_bootstrap.py` (single built-in today); `config/plain_render.py:71-160`; NEXT/wairu-python-profile.md (named-palette demand); survey t/03 (`BUILTIN_THEMES`); matrix row 8; this part §F4; ratified from DESIGN 11 (2026-12-13) | AC-RENDER (family) |
| AVUI-STY-011 | [file 04, §5.5.2] | core-1.0 | Unit or property test (shared derivation corpus); Headless golden display-list test | D-34; Survey t/03 (`ColorSystem.generate`, luminosity_spread 0.15); `_rgb_to_lab`/`nearest_xterm_256` (`render/style.py`); matrix row 8 extension; this part §F5; ratified from DESIGN 11 (2026-12-13) | AC-RENDER (family) |
| AVUI-STY-012 | [file 04, §5.5.2] | core-1.0 | Headless golden display-list test (scope frames); Soak, fuzz, or failure-injection run (scope overflow; destruction inertness) | D-34; Survey r/02 (`ThemeStack`); t/03 (`COMPONENT_CLASSES`); NEXT/wairu-python-profile.md (pane-level preview); this part §F6; ratified from DESIGN 11 (2026-12-13) | AC-SEC (AC-08) |
| AVUI-STY-013 | [file 04, §5.5.2] | core-1.0 | Unit or property test (part-override corpus); API surface inspection | D-34; `widgets/table.py:1289` (declared parts); `style/resolve.py` (tier chain); survey t/03 (inline-over-base); this part §F7; ratified from DESIGN 11 (2026-12-13) | AC-RENDER (family) |
| AVUI-STY-014 | [file 04, §5.5.2] | core-1.0 | Unit or property test (profile tables); Conformance parity suite; Headless golden display-list test | D-34; `render/style.py:44-61` (`_SYSTEM_16`); survey r/02 (three `Palette` objects); matrix row 9 extension; this part §F8; ratified from DESIGN 11 (2026-12-13) | AC-PARITY (AC-20) |
| AVUI-STY-015 | [file 04, §5.5.2] | core-1.0 | Headless golden display-list test (glyph set × edge mask); Unit or property test | D-34; STY-006 (extension); survey r/02 (Box families, ascii substitution); this part §F9; ratified from DESIGN 11 (2026-12-13) | AC-RENDER (family) |
| AVUI-STY-016 | [file 04, §5.5.2] | core-1.0 | Conformance parity suite; Headless golden display-list test (mono/NO_COLOR runs) | D-34; STY-004/005 (extensions); survey r/02 (Style→SGR two-stage, single reset); `render/sgr.py` seam; 10/REN-015 coordination; this part §F10; ratified from DESIGN 11 (2026-12-13) | AC-PARITY (AC-20) |
| AVUI-STY-017 | [file 04, §5.5.2] | core-1.0 | Unit or property test; API surface inspection | D-34; 10 §F1 (Cell.link carriage) and 10/REN-015 (emission gating); surveys r/02, t/03 (`link`/`meta`); this part §F10 sub-block; ratified from DESIGN 11 (2026-12-13) | AC-RENDER (family) |
| AVUI-FOC-001 | [file 04, §5.6.9] | core-1.0 | Unit or property test (focus corpus); Acceptance scenario run (AC-05) | retained items 57, 58; [SRC-A §16] | AC-05 |
| AVUI-FOC-002 | [file 04, §5.6.9] | core-1.0 | Unit or property test (eligibility matrix) | retained item 58; D01:FOC-002 | AC-INPUT (family) |
| AVUI-FOC-003 | [file 04, §5.6.9] | core-1.0 | Unit or property test (traversal corpus) | retained item 59; DS:CMP-032 | AC-INPUT (family) |
| AVUI-FOC-004 | [file 04, §5.6.9] | core-1.0 | Unit or property test (relocation corpus); Acceptance scenario run (AC-05) | retained item 59; D01:FOC-006, D01:FOC-007 | AC-05 |
| AVUI-FOC-005 | [file 04, §5.6.9] | core-1.0 | Unit or property test (FSM transition corpus); Acceptance scenario run (AC-05) | retained item 60; [SRC-B §3.6]; [SRC-A §16, App. A.6] | AC-05 |
| AVUI-FOC-006 | [file 04, §5.6.9] | core-1.0 | Unit or property test (event-order corpus; oscillation case) | retained item 61; D01:FOC-010 | AC-INPUT (family) |
| AVUI-FOC-007 | [file 04, §5.6.9] | core-1.0 | Headless golden display-list test (mono profile); Specification review | DS:CMP-033; D01:A11Y-001 | AC-INPUT (family) |
| AVUI-FOC-008 | [file 04, §5.6.9] | optional-capability | Unit or property test (spatial-navigation corpus) | retained item 59 | AC-INPUT (family) |
| AVUI-FOC-009 | [file 04, §5.6.9] | core-1.0 | Specification review; Traceability-matrix audit | D-34; 02/27b, 02/19; t/09, t/07; FOC-001…008 ●, EVT-009 ●; NEXT dialog contract; ADR-0009; ratified from DESIGN 15 (2026-12-14) | AC-INPUT (family) |
| AVUI-EVT-001 | [file 04, §5.6.9] | core-1.0 | Schema validation test; Conformance parity suite | retained item 66; [SRC-A §15.1] | AC-PARITY (AC-20) |
| AVUI-EVT-002 | [file 04, §5.6.9] | core-1.0 | Unit or property test (payload corpus) | retained item 66; DS:EVT-001 | AC-INPUT (family) |
| AVUI-EVT-003 | [file 04, §5.6.9] | core-1.0 | Specification review; Unit or property test (type-registry lint) | retained item 67; DS:EVT-002 | AC-INPUT (family) |
| AVUI-EVT-004 | [file 04, §5.6.9] | core-1.0 | Pseudo-terminal test with a VT parser; Backend conformance suite | retained item 68; DS:EVT-031, DS:EVT-032 | AC-INPUT (family) |
| AVUI-EVT-005 | [file 04, §5.6.9] | core-1.0 | API surface inspection; Delivery-pipeline inspection | retained item 68; D01:EVT-002 | AC-INPUT (family) |
| AVUI-EVT-006 | [file 04, §5.6.9] | core-1.0 | Unit or property test (routing corpus) | retained item 69; [SRC-A §15]; [SRC-B §3.6] | AC-INPUT (family) |
| AVUI-EVT-007 | [file 04, §5.6.9] | core-1.0 | Soak, fuzz, or failure-injection run; Unit or property test | retained item 74; DS:EVT-021 | AC-INPUT (family) |
| AVUI-EVT-008 | [file 04, §5.6.9] | core-1.0 | Unit or property test (loop corpus) | retained item 75; [SRC-B §7.3] | AC-INPUT (family) |
| AVUI-EVT-009 | [file 04, §5.6.9] | core-1.0 | Acceptance scenario run (AC-05, AC-11); Unit or property test | retained item 76; DS:EVT-030 | AC-05, AC-11 |
| AVUI-EVT-010 | [file 04, §5.6.9] | core-1.0 | Unit or property test (hit-test corpus over overlay compositions) | retained item 62; [SRC-A §16.8] | AC-INPUT (family) |
| AVUI-EVT-011 | [file 04, §5.6.9] | core-1.0 | Unit or property test (capture corpus) | retained item 63; [SRC-A §16.8] | AC-INPUT (family) |
| AVUI-EVT-012 | [file 04, §5.6.9] | core-1.0 | Acceptance scenario run (AC-05); Unit or property test | retained item 64; D01:EVT-015 | AC-05 |
| AVUI-EVT-013 | [file 04, §5.6.9] | core-1.0 | Specification review; Unit or property test (scope-teardown corpus; event-pattern truth tables, shared with [file 08]) | retained items 72, 73; D01:EVT-022; [RAT §5]; DS:EVT-010 | AC-INPUT (family) |
| AVUI-CMD-001 | [file 04, §5.6.9] | core-1.0 | Unit or property test (command corpus); Specification review | retained item 70; [SRC-A §16.7] | AC-INPUT (family) |
| AVUI-CMD-002 | [file 04, §5.6.9] | core-1.0 | Unit or property test (enablement corpus) | retained item 70; [SRC-A §16.7] | AC-INPUT (family) |
| AVUI-CMD-003 | [file 04, §5.6.9] | core-1.0 | Unit or property test (keymap resolution corpus) | retained item 71; [SRC-B App. B]; [SRC-A App. B.5] | AC-INPUT (family) |
| AVUI-CMD-004 | [file 04, §5.6.9] | core-1.0 | Schema validation test (lint over keymap documents); Acceptance scenario run (CLI) | retained item 71; DS:API-020 | AC-INPUT (family) |
| AVUI-CMD-007 | [file 04, §5.6.9] | core-1.0 | Headless golden display-list test (suspend/resume transcripts); Unit or property test (over-budget failure corpus) | D-34; r/09 print lane; p/02 StdoutProxy declined; ratified from DESIGN 14 (2026-12-13) | AC-INPUT (family) |
| AVUI-CMD-010 | [file 04, §5.6.9] | core-1.0 | Specification review; Traceability-matrix audit | D-34; 02/28b; t/01, t/06; CMD-001…004 ●, AGT-023 ●; ratified from DESIGN 15 (2026-12-14) | AC-INPUT (family) |
| AVUI-CMD-011 | [file 04, §5.6.9] | core-1.0 | Specification review; Traceability-matrix audit | D-34; 02/19 (seam); t/07, t/09; CMD-004 ●, EVT-009 ●; ADR-0009; ratified from DESIGN 15 (2026-12-14) | AC-INPUT (family) |
| AVUI-CMD-012 | [file 04, §5.6.9] | core-1.0 | API surface inspection; Specification review | D-34; 02/28b; NEXT `wairu-python-profile.md`; `command-reference.md` §`app.*`; `_application.py:401-405`; ratified from DESIGN 15 (2026-12-14) | AC-INPUT (family) |
| AVUI-WID-001 | [file 05, §6.1.1] | core-1.0 | Conformance parity suite (per-type widget contract checklist executed headlessly); Specification review | retained item 79; [SRC-A §26.2; SRC-B §5.0] | AC-PARITY (AC-20) |
| AVUI-WID-002 | [file 05, §6.1.1] | core-1.0 | Schema validation test; Specification review | retained items 79, 112; DS:CMP-160; DS:PLG-008 | AC-RENDER (family) |
| AVUI-WID-003 | [file 05, §6.1.1] | core-1.0 | Unit or property test (lifecycle transition corpus); Acceptance scenario run (suspension/teardown) | [SRC-A §13.4, App. A.2]; retained item 79 | AC-RENDER (family) |
| AVUI-WID-004 | [file 05, §6.1.1] | core-1.0 | Unit or property test (state-dimension corpus) | retained item 79; [file 02, §3.4.1] | AC-RENDER (family) |
| AVUI-WID-005 | [file 05, §6.1.1] | core-1.0 | Acceptance scenario run (headless inspection); Acceptance scenario run (`inspect` CLI) | retained item 79; [SRC-A §26.2] | AC-RENDER (family) |
| AVUI-WID-006 | [file 05, §6.1.1] | core-1.0 | Unit or property test (snapshot round-trip); Schema validation test | retained items 79, 120; [SRC-A §23] | AC-RENDER (family) |
| AVUI-WID-007 | [file 05, §6.1.2] | core-1.0 | Headless golden display-list test (per state); Specification review | retained item 80; [SRC-A §26.18] | AC-RENDER (family) |
| AVUI-WID-008 | [file 05, §6.1.2] | core-1.0 | Headless golden display-list test (under `mono` capability profile); Specification review (accessibility checklist, [file 14, §15.3]) | retained items 80, 147 | AC-RENDER (family) |
| AVUI-WID-009 | [file 05, §6.1.2] | core-1.0 | Headless golden display-list test; Unit or property test (freshness mapping) | retained items 80, 106; D01:DAT-021; [SRC-A §20.13] | AC-RENDER (family) |
| AVUI-WID-010 | [file 05, §6.1.2] | core-1.0 | Acceptance scenario run (focus traversal); Acceptance scenario run (restricted profile) | retained item 80; [file 07, §8.4] | AC-RENDER (family) |
| AVUI-WID-011 | [file 05, §6.2.7] | core-1.0 | Specification review; Unit or property test (conformance checklist generation) | retained items 77–79; [SRC-B §5] | AC-RENDER (family) |
| AVUI-WID-012 | [file 05, §6.2.7] | core-1.0 | Unit or property test (invalidation-count and damage-rect assertions); Headless golden display-list test | retained item 77; DS:CMP-100 | AC-RENDER (family) |
| AVUI-WID-013 | [file 05, §6.2.7] | core-1.0 | Unit or property test (activation corpus incl. key repeat and pointer capture); Acceptance scenario run | retained item 86; DS:CMP-140; [SRC-A §26.4] | AC-RENDER (family) |
| AVUI-WID-014 | [file 05, §6.2.7] | core-1.0 | Schema validation test; Acceptance scenario run (confirm flow) | retained items 86, 115; DS:CMP-141; [SRC-A §26.4] | AC-RENDER (family) |
| AVUI-WID-015 | [file 05, §6.2.7] | core-1.0 | Unit or property test (wrap-cache invalidation corpus; chunked-decode corpus; large-line test) | retained item 84; DS:CMP-110 | AC-RENDER (family) |
| AVUI-WID-016 | [file 05, §6.2.7] | core-1.0 | Unit or property test (range corpus); Headless golden display-list test; Specification review (accessibility checklist) | retained item 87; [SRC-A §26.7] | AC-RENDER (family) |
| AVUI-WID-017 | [file 05, §6.2.7] | core-1.0 | Unit or property test (selection-stability corpus) | retained item 83; DS:CMP-120 | AC-RENDER (family) |
| AVUI-WID-018 | [file 05, §6.2.7] | core-1.0 | Unit or property test (width-resolution corpus with row-count instrumentation) | retained item 82; DS:CMP-130, DS:CMP-131 | AC-RENDER (family) |
| AVUI-WID-019 | [file 05, §6.2.7] | core-1.0 | Unit or property test (sort/filter corpus incl. adversarial regex); Performance gate | retained item 82; DS:CMP-132, DS:CMP-133 | AC-PERF (AC-18) |
| AVUI-WID-020 | [file 05, §6.2.7] | core-1.0 | Unit or property test (malformed-row corpus); Headless golden display-list test | retained item 82; [SRC-A §26.9] | AC-RENDER (family) |
| AVUI-WID-021 | [file 05, §6.2.7] | core-1.0 | Acceptance scenario run (export); Specification review | retained items 82, 122; DS:CMP-134 | AC-RENDER (family) |
| AVUI-WID-022 | [file 05, §6.3.3] | staged-1.0 | Unit or property test (tree-model corpus); Headless golden display-list test | retained item 78; [SRC-A §26.10] | AC-RENDER (family) |
| AVUI-WID-023 | [file 05, §6.3.3] | staged-1.0 | Unit or property test (form-control corpus); Specification review | retained item 78; [SRC-A §26.11] | AC-RENDER (family) |
| AVUI-WID-024 | [file 05, §6.3.3] | staged-1.0 | Headless golden display-list test (overlay composition); Unit or property test (enablement rendering) | retained item 78; [SRC-C N-18]; [SRC-A §26.12] | AC-RENDER (family) |
| AVUI-WID-036 | [file 05, §6.3.3] | optional-capability | Headless golden display-list test (submenu open/dismiss); Schema validation test (unsupported-capability rejection) | retained item 78; [SRC-A §26.12] | AC-RENDER (family) |
| AVUI-WID-025 | [file 05, §6.3.3] | staged-1.0 | Acceptance scenario run (modal focus FSM); Headless golden display-list test (under resize) | retained item 88; [SRC-A §26.13] | AC-RENDER (family) |
| AVUI-WID-026 | [file 05, §6.3.3] | staged-1.0 | Delivery-pipeline inspection (linkage gate); Unit or property test (strict-mode painter audit) | retained item 78; [SRC-A §26.15] | AC-RENDER (family) |
| AVUI-WID-027 | [file 05, §6.3.3] | staged-1.0 | Acceptance scenario run (focus traversal); Headless golden display-list test; Specification review | retained item 89; [SRC-A §26.14] | AC-RENDER (family) |
| AVUI-WID-028 | [file 05, §6.4.2] | core-1.0 | Performance gate (paint cost invariant across model sizes); Unit or property test | retained item 81; [SRC-A §26.17] | AC-PERF (AC-18) |
| AVUI-WID-029 | [file 05, §6.4.2] | core-1.0 | Unit or property test (delta corpus incl. §6.4.2 scenario) | retained items 81, 83; DS:CMP-132 | AC-RENDER (family) |
| AVUI-WID-030 | [file 05, §6.4.2] | core-1.0 | Unit or property test (anchoring corpus) | retained items 81, 100; [file 06, §7.5] | AC-RENDER (family) |
| AVUI-WID-031 | [file 05, §6.4.2] | core-1.0 | Unit or property test (headless range-calculation corpus); Specification review | retained item 81; [SRC-A §26.17] | AC-RENDER (family) |
| AVUI-WID-032 | [file 05, §6.5.1] | staged-1.0 | Unit or property test (registry conformance); Schema validation test | retained items 90, 131; DS:CMP-160 | AC-RENDER (family) |
| AVUI-WID-033 | [file 05, §6.5.1] | staged-1.0 | Unit or property test (snapshot round-trip and version matrix) | retained item 90; DS:CMP-160 | AC-RENDER (family) |
| AVUI-WID-034 | [file 05, §6.5.1] | staged-1.0 | Unit or property test (paint-twice-identical); Schema validation test; Unit or property test (worker delegation on process executors) | retained items 90, 115; DS:CMP-160 | AC-RENDER (family) |
| AVUI-WID-035 | [file 05, §6.5.1] | staged-1.0 | Conformance parity suite (custom-widget fixture); Unit or property test (registry conformance) | retained items 90, 132; [file 13, §14.3] | AC-PARITY (AC-20) |
| AVUI-WID-069 | [file 05, §6.3.4] | core-1.0 | Headless golden display-list test (composer completion regression) | D-34; Part 02 priority row 3; AGT mention flow; ratified from DESIGN 14 (2026-12-13) | AC-RENDER (family) |
| AVUI-WID-060 | [file 05, §6.3.4] | core-1.0 | Unit or property test (staleness/deadline adversarial corpus); Headless golden display-list test (async interleaving) | D-34; t/13 Suggester; composer AgentCompletion; ratified from DESIGN 14 (2026-12-13) | AC-RENDER (family) |
| AVUI-WID-061 | [file 05, §6.3.4] | core-1.0 | Headless golden display-list test (menu open/scroll/accept) | D-34; Part 16 dependency; t/13 consumer shape; ratified from DESIGN 14 (2026-12-13) | AC-RENDER (family) |
| AVUI-WID-044 | [file 05, §6.5.3] | staged-1.0 | Headless golden display-list test (block corpus incl. hostile/nested/unterminated constructs); Soak, fuzz, or failure-injection run (flood-append responsiveness; ADR-0011 input ceiling); Unit or property test (anchor/TOC navigation); Unit or property test (intent-only assertion for links) | D-34; Part 02 row 16 GAP, rank 10 (P2, M); `textual/06` Markdown/MarkdownViewer/MarkdownStream; depends on Part 12 markup grammar (ratified as AVUI-STY-009, R2-a); ratified from DESIGN 13 (2026-12-13) | AC-SEC (AC-08) |
| AVUI-WID-045 | [file 05, §6.5.3] | staged-1.0 | Unit or property test (registry conformance: duplicate/override diagnostics); Schema validation test (markdown-view and block-registry schemas); Headless golden display-list test (unknown-block + missing-adapter fallbacks); Build-target inspection (linkage gate: no grammar dependency in either runtime) | D-34; Part 02 rank 11 (syntax registry, P2, L); Part 02 non-goals (Pygments/tree-sitter); §13.3; P18 row 25 interface; ratified from DESIGN 13 (2026-12-13) | AC-RENDER (family) |
| AVUI-WID-058 | [file 05, §6.3.5] | core-1.0 | API surface inspection; Headless golden display-list test | D-34; 02/29; t/06; WID-022…032 ●; `widgets/status_surfaces.py:936-1383`; ratified from DESIGN 15 (2026-12-14) | AC-RENDER (family) |
| AVUI-WID-059 | [file 05, §6.3.5] | core-1.0 | API surface inspection; Headless golden display-list test | D-34; 02/27c; t/09; AGT-011 + dialog contract ●; `widgets/dialog.py:96-105, 1885-1935`; Part 14 row 41* builds on this; ratified from DESIGN 15 (2026-12-14) | AC-RENDER (family) |
| AVUI-WID-056 | [file 05, §6.1.3] | core-1.0 | Unit or property test (registry conformance); Headless golden display-list test (overlay over live children + reduced-motion static; virtual-clock double-run identity); Unit or property test (input non-interference) | D-34; spec 05 Table 6.4 Loading row generalized; `textual/02` §10.3 `loading` content-swap counter-example; ptk/04 `SpinningWheel` 3 Hz; progress-bar detail stays with the progress part (row 24); ratified from DESIGN 13 (2026-12-13) | AC-RENDER (family) |
| AVUI-DAT-001 | [file 06, §7.1.1] | core-1.0 | Specification review; Unit or property test (thread-identity assertion); Soak, fuzz, or failure-injection run (cross-thread posting stress) | retained items 91, 108; D01:DAT-001, D01:DAT-003; [SRC-A §20.1] | AC-SEC (AC-08) |
| AVUI-DAT-002 | [file 06, §7.1.1] | core-1.0 | Unit or property test; Specification review | retained items 91, 108; D01:DAT-002, D01:DAT-005; [SRC-B §6.1] | AC-DATA (family) |
| AVUI-DAT-003 | [file 06, §7.1.1] | core-1.0 | Unit or property test (scope-teardown accounting) | retained item 15; AVUI-RUN-035, AVUI-RUN-036; [SRC-A §21] | AC-DATA (family) |
| AVUI-DAT-004 | [file 06, §7.1.1] | core-1.0 | Unit or property test (multi-binding fan-out with acquisition counting) | D01:DAT-022; [SRC-A §20.9] | AC-DATA (family) |
| AVUI-DAT-005 | [file 06, §7.1.1] | core-1.0 | Soak, fuzz, or failure-injection run | D01:DAT-023; [SRC-A §27.1] | AC-SEC (AC-08) |
| AVUI-DAT-006 | [file 06, §7.1.2] | core-1.0 | Unit or property test (lifecycle transition corpus) | retained item 92; [SRC-A §20.3, App. A.5] | AC-DATA (family) |
| AVUI-DAT-007 | [file 06, §7.1.2] | core-1.0 | Unit or property test; Schema validation test (event schema) | retained item 92; D01:DAT-009; [file 04, §5.6.4] | AC-DATA (family) |
| AVUI-DAT-008 | [file 06, §7.1.2] | core-1.0 | Soak, fuzz, or failure-injection run (kill and restore the data source) | DS:DATA-016; [SRC-B §6.2] | AC-SEC (AC-08) |
| AVUI-DAT-009 | [file 06, §7.1.3] | core-1.0 | Schema validation test; Unit or property test | retained item 93; [SRC-A §20.4]; DS:DATA-030 | AC-DATA (family) |
| AVUI-DAT-010 | [file 06, §7.2.1] | core-1.0 | Unit or property test (per-type checklist executed headlessly); Profile conformance test (capability-profile declaration) | retained items 94, 107; [SRC-A §20.5]; [RAT §8] | AC-DATA (family) |
| AVUI-DAT-011 | [file 06, §7.2.1] | core-1.0 | Unit or property test; Headless golden display-list test | retained item 107; D01:DAT-024 | AC-DATA (family) |
| AVUI-CFG-001 | [file 06, §7.3.6] | core-1.0 | Schema validation test; Specification review | C-12; D-20; [SRC-C §1.2]; DS:DATA-010 | AC-CONFIG (family) |
| AVUI-DAT-012 | [file 06, §7.3.6] | core-1.0 | Unit or property test (tokenizer corpus); Schema validation test | retained item 95; D-14; DS:DATA-010; D01:DAT-016 | AC-DATA (family) |
| AVUI-DAT-013 | [file 06, §7.3.6] | core-1.0 | Soak, fuzz, or failure-injection run (cross-thread execution stress, output flood) | DS:DATA-011; AVUI-RUN-040; [SRC-B §6.2] | AC-SEC (AC-08) |
| AVUI-DAT-014 | [file 06, §7.3.6] | core-1.0 | Unit or property test (pipeline orphan detection on POSIX and Windows) | DS:DATA-012; N-32; [SRC-B §6.2] | AC-DATA (family) |
| AVUI-DAT-015 | [file 06, §7.3.6] | core-1.0 | Unit or property test; Pseudo-terminal test with a VT parser (display integrity) | DS:DATA-016, DS:DATA-017 | AC-DATA (family) |
| AVUI-DAT-016 | [file 06, §7.3.6] | core-1.0 | Unit or property test (substitution corpus, metacharacter payloads) | retained item 98; DS:SEC-012 | AC-DATA (family) |
| AVUI-DAT-017 | [file 06, §7.3.6] | core-1.0 | Unit or property test (virtual time) | retained item 99; DS:DATA-014, DS:DATA-015, DS:DATA-016, DS:DATA-030 | AC-DATA (family) |
| AVUI-DAT-018 | [file 06, §7.3.6] | core-1.0 | Unit or property test (virtual time) | DS:DATA-032 | AC-DATA (family) |
| AVUI-DAT-019 | [file 06, §7.3.6] | core-1.0 | Unit or property test (overlap injection under virtual time) | retained item 95; DS:DATA-013 | AC-DATA (family) |
| AVUI-DAT-020 | [file 06, §7.3.6] | core-1.0 | Specification review; Schema validation test | N-37; [SRC-C §4.6] | AC-DATA (family) |
| AVUI-CFG-002 | [file 06, §7.3.6] | core-1.0 | Schema validation test; Acceptance scenario run (hostile manifest, AC-08) | DS:DATA-010; D01:DAT-017; C-12 | AC-08 |
| AVUI-DAT-021 | [file 06, §7.4.2] | core-1.0 | Unit or property test (parser conformance corpus shared by C++ and Python) | retained item 97; [SRC-B §6.3]; DS:DATA-020, DS:DATA-050 | AC-DATA (family) |
| AVUI-DAT-022 | [file 06, §7.4.2] | core-1.0 | Soak, fuzz, or failure-injection run (arbitrary-byte parser corpus); Unit or property test | retained item 97; DS:DATA-021; [SRC-C §3.7] | AC-SEC (AC-08) |
| AVUI-DAT-023 | [file 06, §7.4.2] | core-1.0 | Unit or property test (injection corpus: OSC 52, OSC 8, title sequences); Specification review | retained item 97; DS:SEC-011; AVUI-TXT-006 | AC-DATA (family) |
| AVUI-DAT-024 | [file 06, §7.4.2] | core-1.0 | Unit or property test (merge algebra: replace/append/upsert over scripted batches) | retained item 96; DS:DATA-001, DS:DATA-002 | AC-DATA (family) |
| AVUI-DAT-025 | [file 06, §7.5.3] | core-1.0 | Unit or property test (buffer accounting); Headless golden display-list test (footer counters) | retained item 100; DS:CMP-021; [SRC-B §3.5] | AC-DATA (family) |
| AVUI-DAT-026 | [file 06, §7.5.3] | core-1.0 | Headless golden display-list test (eviction-under-scroll corpus) | retained item 100; DS:CMP-022 | AC-DATA (family) |
| AVUI-DAT-027 | [file 06, §7.5.3] | core-1.0 | Soak, fuzz, or failure-injection run (500 MiB firehose scenario); Acceptance scenario run (AC-11) | retained item 101; DS:DATA-040; D01:DAT-007, D01:DAT-008 | AC-11 |
| AVUI-DAT-028 | [file 06, §7.5.3] | core-1.0 | Soak, fuzz, or failure-injection run; Schema validation test (lint) | retained item 101; D01:DAT-007, D01:DAT-008; [SRC-A §20.12] | AC-SEC (AC-08) |
| AVUI-DAT-029 | [file 06, §7.5.3] | core-1.0 | Unit or property test (gap/late-data corpus under virtual time) | N-16; [SRC-C §4.2] | AC-DATA (family) |
| AVUI-DAT-030 | [file 06, §7.6.6] | core-1.0 | Unit or property test (application-registry enumeration); Specification review | retained item 102; D01:DAT-010; [SRC-A §20.8] | AC-DATA (family) |
| AVUI-DAT-031 | [file 06, §7.6.6] | core-1.0 | Unit or property test (selection-preservation corpus); Acceptance scenario run (AC-07) | retained item 102; D01:DAT-011; [SRC-A §20.8] | AC-07 |
| AVUI-DAT-032 | [file 06, §7.6.6] | core-1.0 | Schema validation test; Unit or property test | retained item 103; D01:DAT-012, D01:DAT-013 | AC-DATA (family) |
| AVUI-DAT-033 | [file 06, §7.6.6] | core-1.0 | Schema validation test (cycle corpus) | retained item 103; AVUI-STA-006; [SRC-A §20.9] | AC-DATA (family) |
| AVUI-DAT-034 | [file 06, §7.6.6] | core-1.0 | Soak, fuzz, or failure-injection run; Unit or property test (inspector error counters) | retained item 103; D01:DAT-020; [SRC-A §20.11] | AC-SEC (AC-08) |
| AVUI-DAT-035 | [file 06, §7.6.6] | core-1.0 | Threat-model or risk analysis; Schema validation test (hostile transform corpus) | retained item 104; D-15; D01:DAT-014, D01:DAT-015; DS:CFG-021 | AC-SEC (family) |
| AVUI-DAT-036 | [file 06, §7.6.6] | core-1.0 | Performance gate; Unit or property test (budget-exhaustion corpus) | retained item 104; D01:DAT-025 | AC-PERF (AC-18) |
| AVUI-DAT-037 | [file 06, §7.6.6] | core-1.0 | Soak, fuzz, or failure-injection run; Schema validation test (diagnostics record schema) | retained item 105; D01:DAT-013; [SRC-A §20.11] | AC-SEC (AC-08) |
| AVUI-DAT-038 | [file 06, §7.6.6] | core-1.0 | Headless golden display-list test (per state under the `mono` capability profile); Acceptance scenario run (AC-04) | retained item 106; D01:DAT-021; AVUI-WID-008 | AC-04 |
| AVUI-DAT-039 | [file 06, §7.6.6] | core-1.0 | Unit or property test (virtual time) | retained items 99, 106; DS:DATA-030; AVUI-RUN-037 | AC-DATA (family) |
| AVUI-DAT-040 | [file 06, §7.6.6] | core-1.0 | Soak, fuzz, or failure-injection run (secret-injection corpus) | N-38; [SRC-B §14]; [file 14] | AC-SEC (AC-08) |
| AVUI-CFG-003 | [file 07, §8.1.2] | core-1.0 | Schema validation test (generation-diff check); Specification review | retained item 109; [SRC-C C-05, D-03, N-26] | AC-CONFIG (family) |
| AVUI-CFG-004 | [file 07, §8.1.2] | core-1.0 | Schema validation test (missing/wrong identifier corpus) | retained item 109; D01:CFG-001, D01:CFG-002 | AC-CONFIG (family) |
| AVUI-CFG-005 | [file 07, §8.1.2] | core-1.0 | Unit or property test (hostile-YAML corpus); Specification review | DS:CFG-020; [SRC-C §1.11] | AC-CONFIG (family) |
| AVUI-CFG-006 | [file 07, §8.1.2] | core-1.0 | Conformance parity suite; Traceability-matrix audit | [SRC-C N-26, N-61] | AC-PARITY (AC-20) |
| AVUI-CFG-007 | [file 07, §8.2.4] | core-1.0 | Schema validation test (section corpus) | retained item 110; [SRC-A §22.2]; [SRC-B §9.2] | AC-CONFIG (family) |
| AVUI-CFG-008 | [file 07, §8.2.4] | core-1.0 | Schema validation test | retained item 113 | AC-CONFIG (family) |
| AVUI-CFG-009 | [file 07, §8.2.4] | core-1.0 | Schema validation test (dangling-reference corpus) | retained item 114 | AC-CONFIG (family) |
| AVUI-CFG-010 | [file 07, §8.2.4] | core-1.0 | Schema validation test; Specification review (registry lint) | retained item 112; D01:CFG-005; DS:PLG-008 | AC-CONFIG (family) |
| AVUI-CFG-011 | [file 07, §8.2.4] | core-1.0 | Schema validation test (hostile-behavior corpus); Specification review | retained item 115; D01:CFG-009 | AC-CONFIG (family) |
| AVUI-CFG-012 | [file 07, §8.2.4] | core-1.0 | Unit or property test (migration round-trip and failure-injection) | retained item 111; [SRC-A §22.10] | AC-CONFIG (family) |
| AVUI-CFG-013 | [file 07, §8.2.4] | staged-1.0 | Specification review; Schema validation test (deprecation fixtures) | retained item 111; [SRC-B §16.2] | AC-CONFIG (family) |
| AVUI-CFG-014 | [file 07, §8.2.4] | core-1.0 | Schema validation test (suggestion-quality corpus) | retained item 111; DS:CFG-031; [SRC-A §22.6] | AC-CONFIG (family) |
| AVUI-CFG-015 | [file 07, §8.2.4] | core-1.0 | Unit or property test (extension round-trip) | retained item 111 | AC-CONFIG (family) |
| AVUI-CFG-032 | [file 07, §8.2.4] | core-1.0 | Schema validation test; Specification review | retained item 120; [RAT §8] | AC-CONFIG (family) |
| AVUI-CFG-016 | [file 07, §8.3.4] | core-1.0 | Unit or property test (cycle and explosion corpora); Complexity or resource-bound analysis | retained item 116; [SRC-A §22.7] | AC-CONFIG (family) |
| AVUI-CFG-017 | [file 07, §8.3.4] | core-1.0 | Acceptance scenario run (offline default); Specification review | retained item 116; D-20 | AC-CONFIG (family) |
| AVUI-CFG-018 | [file 07, §8.3.4] | core-1.0 | Unit or property test (merge matrix) | retained item 116; [SRC-A §22.7] | AC-CONFIG (family) |
| AVUI-CFG-019 | [file 07, §8.3.4] | core-1.0 | Schema validation test (interpolation corpus) | retained item 117; DS:CFG-030 | AC-CONFIG (family) |
| AVUI-CFG-020 | [file 07, §8.3.4] | core-1.0 | Soak, fuzz, or failure-injection run (redaction sweep); Specification review | retained item 117; [SRC-C N-38] | AC-SEC (AC-08) |
| AVUI-CFG-021 | [file 07, §8.3.4] | staged-1.0 | Unit or property test (resolution fixtures); Acceptance scenario run (lockfile drift) | [SRC-C N-30] | AC-CONFIG (family) |
| AVUI-CFG-022 | [file 07, §8.3.4] | core-1.0 | Acceptance scenario run (invalid theme during watch); Soak, fuzz, or failure-injection run | [RAT §8] | AC-SEC (AC-08) |
| AVUI-CFG-023 | [file 07, §8.3.4] | core-1.0 | Acceptance scenario run (reload accept/reject matrix); Unit or property test (atomicity) | retained item 119; [RAT §8] | AC-CONFIG (family) |
| AVUI-CFG-024 | [file 07, §8.4.3] | core-1.0 | Profile conformance test; Schema validation test (profile-denial corpus) | [SRC-C N-27] | AC-CONFIG (family) |
| AVUI-CFG-025 | [file 07, §8.4.3] | core-1.0 | Acceptance scenario run (stance matrix); Threat-model or risk analysis | [SRC-C C-12]; DS:SEC-001 cross-reference | AC-SEC (family) |
| AVUI-CFG-026 | [file 07, §8.4.3] | core-1.0 | Acceptance scenario run (unknown-file posture); Unit or property test (permission warning) | [SRC-C D-20, C-12]; DS:SEC-001 | AC-CONFIG (family) |
| AVUI-CFG-027 | [file 07, §8.5.3] | core-1.0 | Schema validation test (diagnostic-corpus parity); Conformance parity suite | retained item 118; [SRC-A §22.11]; DS:CFG-030 | AC-PARITY (AC-20) |
| AVUI-CFG-028 | [file 07, §8.5.3] | core-1.0 | Acceptance scenario run (hostile manifest validation); Specification review | DS:CFG-050; retained item 118 | AC-CONFIG (family) |
| AVUI-CFG-029 | [file 07, §8.5.3] | core-1.0 | Unit or property test (normalization idempotence and determinism) | retained item 119 | AC-CONFIG (family) |
| AVUI-CFG-030 | [file 07, §8.5.3] | core-1.0 | Acceptance scenario run; Unit or property test (form equivalence) | [SRC-C N-28] | AC-CONFIG (family) |
| AVUI-CFG-031 | [file 07, §8.5.3] | core-1.0 | Schema validation test (catalog schema); Specification review | [SRC-C N-29] | AC-CONFIG (family) |
| AVUI-CLI-001 | [file 07, §8.6.5] | core-1.0 | Acceptance scenario run (CLI acceptance scenarios); Specification review | retained item 123; [RAT §9] | AC-CONFIG (family) |
| AVUI-CLI-002 | [file 07, §8.6.5] | core-1.0 | Acceptance scenario run (invalid document across commands); Specification review | retained item 118; DS:CFG-050 | AC-CONFIG (family) |
| AVUI-CLI-003 | [file 07, §8.6.5] | core-1.0 | Acceptance scenario run (exit-code matrix) | retained item 123 | AC-CONFIG (family) |
| AVUI-CLI-004 | [file 07, §8.6.5] | core-1.0 | Unit or property test (CLI round-trip fixtures) | retained item 119, 123 | AC-CONFIG (family) |
| AVUI-CLI-005 | [file 07, §8.6.5] | core-1.0 | Unit or property test (migration chain fixtures); Acceptance scenario run | retained item 111, 123 | AC-CONFIG (family) |
| AVUI-CLI-006 | [file 07, §8.6.5] | core-1.0 | Acceptance scenario run (reload accept/reject via CLI) | [RAT §8]; retained item 123 | AC-CONFIG (family) |
| AVUI-CLI-007 | [file 07, §8.6.5] | core-1.0 | Acceptance scenario run (JSON shape fixtures); Schema validation test | retained item 124; [RAT §9] | AC-CONFIG (family) |
| AVUI-CLI-008 | [file 07, §8.6.5] | core-1.0 | Acceptance scenario run (precedence fixtures) | retained item 124; DS:CFG-040 | AC-CONFIG (family) |
| AVUI-CLI-009 | [file 07, §8.6.5] | core-1.0 | Acceptance scenario run (`--no-shell` hostile manifest) | DS:DATA-010; [SRC-C C-12] | AC-CONFIG (family) |
| AVUI-CLI-010 | [file 07, §8.6.5] | core-1.0 | Headless golden display-list test (record/replay round trip) | retained item 123; DS:CFG-040 | AC-CONFIG (family) |
| AVUI-CLI-011 | [file 07, §8.6.5] | core-1.0 | Acceptance scenario run (degraded-environment fixtures) | retained item 123 | AC-CONFIG (family) |
| AVUI-CLI-012 | [file 07, §8.6.5] | core-1.0 | Acceptance scenario run (output fixtures); Schema validation test | retained item 123; [SRC-C N-26] | AC-CONFIG (family) |
| AVUI-CLI-013 | [file 07, §8.6.5] | optional-capability | Schema validation test (enablement corpus); Acceptance scenario run (undeclared control-plane use) | [SRC-C N-46, N-62; D-27]; [RAT §8] | AC-CONFIG (family) |
| AVUI-CLI-014 | [file 07, §8.6.5] | optional-capability | Acceptance scenario run (generate-then-validate) | [SRC-C N-43] | AC-CONFIG (family) |
| AVUI-CLI-015 | [file 07, §8.6.5] | optional-capability | Delivery-pipeline inspection; Acceptance scenario run (codemod fixtures) | [SRC-C N-44] | AC-CONFIG (family) |
| AVUI-TAG-003 | [file 08, §9.1.1] | core-1.0 | Unit or property test (normalization corpus); Schema validation test (configuration validation) | [SRC-C N-20, C-10] | AC-TAGS (family) |
| AVUI-TAG-004 | [file 08, §9.1.1] | core-1.0 | Unit or property test; Schema validation test (configuration validation); Specification review (namespace lint) | [SRC-C N-20]; DS:EVT-002 | AC-TAGS (family) |
| AVUI-TAG-005 | [file 08, §9.1.1] | staged-1.0 | Unit or property test (multi-authority assignment/removal; predicate truth tables) | [SRC-C N-20, C-10]; AVUI-TAG-002 refinement | AC-TAGS (family) |
| AVUI-TAG-006 | [file 08, §9.1.1] | optional-capability | Unit or property test (derivation recompute accounting); Specification review (capability-profile declaration check) | [SRC-C N-20] | AC-TAGS (family) |
| AVUI-TAG-007 | [file 08, §9.2.3] | core-1.0 | Unit or property test (selector truth tables, shared across surfaces; error positions) | [SRC-C N-21]; DS:EVT-010 | AC-TAGS (family) |
| AVUI-TAG-008 | [file 08, §9.2.3] | core-1.0 | Soak, fuzz, or failure-injection run (adversarial selector corpus); Unit or property test | [SRC-C N-21]; DS:SEC-009 analogue; [SRC-A §29.6] | AC-SEC (AC-08) |
| AVUI-TAG-009 | [file 08, §9.2.3] | core-1.0 | Unit or property test (repeatability, golden ordering); Headless golden display-list test | [SRC-C N-21]; DS:EVT-010; retained item 126 | AC-TAGS (family) |
| AVUI-TAG-010 | [file 08, §9.2.3] | staged-1.0 | Unit or property test (diagnostic catalog); Specification review (configuration lint) | [SRC-C N-21, N-29] | AC-TAGS (family) |
| AVUI-TAG-011 | [file 08, §9.2.3] | core-1.0 | Specification review; Conformance parity suite (selector truth tables shared across surfaces) | [RAT §5]; retained items 73, 127 | AC-PARITY (AC-20) |
| AVUI-TAG-012 | [file 08, §9.2.3] | core-1.0 | Unit or property test (surface rejection corpus) | retained item 73; DS:EVT-010 | AC-TAGS (family) |
| AVUI-TAG-013 | [file 08, §9.3.1] | core-1.0 | Unit or property test (mutation/query interleavings; index vs. tree-scan equivalence) | [SRC-C N-22] | AC-TAGS (family) |
| AVUI-TAG-014 | [file 08, §9.3.1] | staged-1.0 | Performance gate (microbenchmark against the reference environment of [file 15]); Unit or property test (plan selection) | [SRC-C N-22]; D01:PERF-010 analogue | AC-PERF (AC-18) |
| AVUI-TAG-015 | [file 08, §9.3.1] | staged-1.0 | Unit or property test (headless inspection); Acceptance scenario run (CLI `inspect --format json`) | [SRC-C N-22, N-41] | AC-TAGS (family) |
| AVUI-TAG-016 | [file 08, §9.4.1] | staged-1.0 | Schema validation test; Unit or property test (addressing round trip) | [SRC-C N-23, N-48] | AC-TAGS (family) |
| AVUI-TAG-017 | [file 08, §9.4.1] | staged-1.0 | Unit or property test (unmount after capture; revision accounting) | [SRC-C N-23]; AVUI-DOM-007 | AC-TAGS (family) |
| AVUI-TAG-018 | [file 08, §9.4.1] | staged-1.0 | Unit or property test (headless inspection); Headless golden display-list test | [SRC-C N-23, N-41] | AC-TAGS (family) |
| AVUI-TAG-019 | [file 08, §9.5.1] | staged-1.0 | Unit or property test (mixed-validity batch; failure isolation) | [SRC-C N-24]; retained item 130 | AC-TAGS (family) |
| AVUI-TAG-020 | [file 08, §9.5.1] | staged-1.0 | Unit or property test (heterogeneous set) | [SRC-C N-24]; AVUI-STA-003 | AC-TAGS (family) |
| AVUI-TAG-021 | [file 08, §9.5.1] | staged-1.0 | Unit or property test (focus-traversal corpus); Headless golden display-list test | [SRC-C N-24] | AC-TAGS (family) |
| AVUI-TAG-022 | [file 08, §9.5.1] | staged-1.0 | Unit or property test (context capture, exception injection; control-plane capability grants) | [SRC-C N-24, D-32] | AC-TAGS (family) |
| AVUI-TAG-023 | [file 08, §9.5.1] | staged-1.0 | Unit or property test (field declarations, secret exclusion); Headless golden display-list test (restyle) | [SRC-C N-24]; D01:SER-001 analogue | AC-TAGS (family) |
| AVUI-TAG-024 | [file 08, §9.6.3] | core-1.0 | Specification review; Conformance parity suite (shared corpus across consumers) | retained item 127; [RAT §5] | AC-PARITY (AC-20) |
| AVUI-TAG-025 | [file 08, §9.6.3] | staged-1.0 | Specification review; Acceptance scenario run (migration fixtures of [file 15]) | retained item 128; [SRC-A §39.2] | AC-TAGS (family) |
| AVUI-TAG-026 | [file 08, §9.6.3] | staged-1.0 | Unit or property test (attribution, overlap accounting); Soak, fuzz, or failure-injection run (RSS ceiling with telemetry active) | [SRC-C N-25] | AC-SEC (AC-08) |
| AVUI-AGT-002 | [file 09, §10.1.1] | staged-1.0 | Profile conformance test; Schema validation test | [SRC-C N-27, D-12]; [RAT §2] | AC-AGENT (family) |
| AVUI-AGT-003 | [file 09, §10.1.1] | staged-1.0 | Profile conformance test; Headless golden display-list test | [SRC-C C-09, D-12]; retained items 79, 112 | AC-AGENT (family) |
| AVUI-AGT-004 | [file 09, §10.2.2] | staged-1.0 | Headless golden display-list test (block corpus per status); Profile conformance test | [SRC-C N-08]; retained item 84 | AC-AGENT (family) |
| AVUI-AGT-005 | [file 09, §10.2.2] | staged-1.0 | Unit or property test (gap corpus under virtual time); Soak, fuzz, or failure-injection run | [SRC-C N-08, N-16]; [file 06, §7.5.3] | AC-SEC (AC-08) |
| AVUI-AGT-006 | [file 09, §10.2.2] | staged-1.0 | Unit or property test; Profile conformance test | [SRC-C N-09]; retained items 85, 115 | AC-AGENT (family) |
| AVUI-AGT-007 | [file 09, §10.2.2] | staged-1.0 | Pseudo-terminal test with a VT parser (bracketed-paste corpus); Unit or property test | [SRC-C N-09]; retained item 68 | AC-AGENT (family) |
| AVUI-AGT-008 | [file 09, §10.2.2] | staged-1.0 | Acceptance scenario run (suspend/edit/resume); Pseudo-terminal test with a VT parser | [SRC-C N-09]; retained item 7 | AC-AGENT (family) |
| AVUI-AGT-009 | [file 09, §10.3.4] | staged-1.0 | Unit or property test (lifecycle corpus); Headless golden display-list test | [SRC-C N-10]; [RAT §4] | AC-AGENT (family) |
| AVUI-AGT-010 | [file 09, §10.3.4] | staged-1.0 | Headless golden display-list test; Threat-model or risk analysis | [SRC-C N-10, N-57, D-33] | AC-SEC (family) |
| AVUI-AGT-011 | [file 09, §10.3.4] | staged-1.0 | Acceptance scenario run (keyboard-only approval flow); Headless golden display-list test | [SRC-C N-10]; retained item 147 | AC-AGENT (family) |
| AVUI-AGT-012 | [file 09, §10.3.4] | staged-1.0 | Schema validation test; Unit or property test (timeout corpus under virtual time) | [SRC-C N-10]; [SRC-C C-12, D-20] | AC-AGENT (family) |
| AVUI-AGT-013 | [file 09, §10.3.4] | staged-1.0 | Headless golden display-list test; Profile conformance test | [SRC-C N-11]; N-38 | AC-AGENT (family) |
| AVUI-AGT-014 | [file 09, §10.3.4] | staged-1.0 | Headless golden display-list test (large-diff corpus); Performance gate | [SRC-C N-12] | AC-PERF (AC-18) |
| AVUI-AGT-015 | [file 09, §10.3.4] | staged-1.0 | Profile conformance test; Acceptance scenario run | [SRC-C N-13]; [file 08, §9.5] | AC-AGENT (family) |
| AVUI-AGT-016 | [file 09, §10.4.1] | staged-1.0 | Acceptance scenario run (chord corpus); Pseudo-terminal test with a VT parser | [SRC-C N-14]; [RAT §6] | AC-AGENT (family) |
| AVUI-AGT-017 | [file 09, §10.4.1] | staged-1.0 | Soak, fuzz, or failure-injection run (signal storm during paint); Pseudo-terminal test with a VT parser | [SRC-C N-14]; [RAT §6]; retained item 145 | AC-SEC (AC-08) |
| AVUI-AGT-018 | [file 09, §10.4.2] | staged-1.0 | Schema validation test; Acceptance scenario run (snapshot save/restore) | [SRC-C N-15, D-19]; retained item 120 | AC-AGENT (family) |
| AVUI-AGT-019 | [file 09, §10.4.2] | staged-1.0 | Soak, fuzz, or failure-injection run (secret-injection corpus); Schema validation test | [SRC-C N-15]; N-38; [SRC-B §14] | AC-SEC (AC-08) |
| AVUI-AGT-020 | [file 09, §10.4.2] | staged-1.0 | Acceptance scenario run (resume matrix); Unit or property test | [SRC-C N-15]; [file 13, §14.1] | AC-AGENT (family) |
| AVUI-AGT-021 | [file 09, §10.5.1] | staged-1.0 | Acceptance scenario run (worked example of §10.5.1); Soak, fuzz, or failure-injection run | [SRC-C N-16, N-08, N-11] | AC-SEC (AC-08) |
| AVUI-AGT-022 | [file 09, §10.5.2] | staged-1.0 | Build-target inspection; Unit or property test (adapter failure corpus) | [SRC-C N-17] | AC-AGENT (family) |
| AVUI-AGT-023 | [file 09, §10.5.3] | staged-1.0 | Acceptance scenario run (palette corpus); Profile conformance test | [SRC-C N-18]; retained item 78 | AC-AGENT (family) |
| AVUI-AGT-024 | [file 09, §10.5.4] | staged-1.0 | Acceptance scenario run (crash/restore scenario); Soak, fuzz, or failure-injection run | [SRC-C N-19]; retained items 9, 145 | AC-SEC (AC-08) |
| AVUI-AGT-026 | [file 09, §10.2.2] | staged-1.0 | Headless golden display-list test; Conformance parity suite (shared corpus); Pseudo-terminal test with a VT parser | D-34; NEXT `wairu-participant-controls.md` §Transcript and composer; orchestrator assignment; ratified from DESIGN 20 (2026-12-13) | AC-AGENT (family) |
| AVUI-AGT-028 | [file 09, §10.3.5] | staged-1.0 | Headless golden display-list test; Conformance parity suite (shared corpus); Pseudo-terminal test with a VT parser | D-34; NEXT §Participant and job detail; ledger item "participant list" (coordination-views:17); ratified from DESIGN 20 (2026-12-13) | AC-AGENT (family) |
| AVUI-AGT-033 | [file 09, §10.5.5] | core-1.0 | Acceptance scenario run (local acceptance pack); Specification review | D-34; NEXT `wairu-python-profile.md` §Profile requirements; AVUI-PY-026/027 baseline; ratified from DESIGN 20 (2026-12-13) | AC-AGENT (family) |
| AVUI-AGT-034 | [file 09, §10.5.5] | core-1.0 | API surface inspection; Headless golden display-list test (pipe-run probe) | D-34; NEXT §Profile requirements; invariant 5; DP-07; ratified from DESIGN 20 (2026-12-13) | AC-AGENT (family) |
| AVUI-AGT-035 | [file 09, §10.5.5] | core-1.0 | Acceptance scenario run (local acceptance pack); Pseudo-terminal test with a VT parser | D-34; NEXT §Consumer acceptance; ADR-0012 (no CI); ratified from DESIGN 20 (2026-12-13) | AC-AGENT (family) |
| AVUI-CTL-008 | [file 10, §11.2.2] | optional-capability | Build-target inspection; Specification review | [SRC-C N-46, D-27] | AC-AGENT (family) |
| AVUI-CTL-009 | [file 10, §11.2.2] | core-1.0 | Build-target inspection; Packaging/install test in CI | [SRC-C N-46, D-27] | AC-AGENT (family) |
| AVUI-CTL-010 | [file 10, §11.2.2] | optional-capability | Threat-model or risk analysis; Protocol conformance test (cross-application reachability probe) | [SRC-C N-62] | AC-SEC (family) |
| AVUI-CTL-011 | [file 10, §11.2.2] | core-1.0 | API surface inspection; Specification review | [SRC-C N-47, D-28]; [RAT §3] | AC-AGENT (family) |
| AVUI-CTL-012 | [file 10, §11.2.2] | core-1.0 | Specification review; Unit or property test (queue-mediated mutation corpus) | [SRC-C N-47, D-28]; C-03 | AC-AGENT (family) |
| AVUI-CTL-013 | [file 10, §11.2.2] | optional-capability | Protocol conformance test (session FSM corpus) | [SRC-C N-47, N-58] | AC-AGENT (family) |
| AVUI-CTL-014 | [file 10, §11.2.2] | optional-capability | Unit or property test (teardown idempotence); Soak, fuzz, or failure-injection run | [SRC-C N-47, N-58]; [RAT §6] | AC-SEC (AC-08) |
| AVUI-CTL-015 | [file 10, §11.3.2] | core-1.0 | Schema validation test; Protocol conformance test | [SRC-C N-48]; [RAT §3] | AC-AGENT (family) |
| AVUI-CTL-016 | [file 10, §11.3.2] | core-1.0 | Schema validation test (compat corpus); Specification review | [SRC-C N-48] | AC-AGENT (family) |
| AVUI-CTL-017 | [file 10, §11.3.2] | core-1.0 | Specification review; Schema validation test | [SRC-C N-48] | AC-AGENT (family) |
| AVUI-CTL-018 | [file 10, §11.3.2] | optional-capability | Protocol conformance test (consent-routing corpus); Acceptance scenario run | [SRC-C N-48, N-57, D-33] | AC-AGENT (family) |
| AVUI-MCP-001 | [file 10, §11.4.3] | optional-capability | Protocol conformance test (resource corpus) | [SRC-C N-49, D-29] | AC-MCP (family) |
| AVUI-MCP-002 | [file 10, §11.4.3] | optional-capability | Protocol conformance test; Specification review | [SRC-C N-49, D-29] | AC-MCP (family) |
| AVUI-MCP-003 | [file 10, §11.4.3] | optional-capability | Protocol conformance test (prompt expansion corpus) | [SRC-C N-49] | AC-MCP (family) |
| AVUI-MCP-004 | [file 10, §11.4.3] | optional-capability | Protocol conformance test (structured-content round-trip) | [SRC-C N-49] | AC-MCP (family) |
| AVUI-MCP-005 | [file 10, §11.4.3] | optional-capability | Protocol conformance test (2026-07-28 suite) | [SRC-C N-50]; [RAT §3] | AC-MCP (family) |
| AVUI-MCP-006 | [file 10, §11.4.3] | optional-capability | Protocol conformance test (discovery diff) | [SRC-C N-50]; [RAT §3] | AC-MCP (family) |
| AVUI-MCP-007 | [file 10, §11.4.3] | optional-capability | Protocol conformance test | [SRC-C N-50] | AC-MCP (family) |
| AVUI-MCP-008 | [file 10, §11.4.3] | optional-capability | Protocol conformance test (annotation/authorization separation); Threat-model or risk analysis | [SRC-C N-50, D-32] | AC-SEC (family) |
| AVUI-MCP-009 | [file 10, §11.4.3] | optional-capability | Protocol conformance test (2025-11-25 compat profile); Specification review | [RAT §3]; [SRC-C N-50] | AC-MCP (family) |
| AVUI-MCP-010 | [file 10, §11.4.3] | optional-capability | Profile conformance test; Protocol conformance test | [SRC-C N-51, D-29] | AC-MCP (family) |
| AVUI-MCP-011 | [file 10, §11.4.3] | optional-capability | Acceptance scenario run (palette/inspector corpus) | [SRC-C N-51] | AC-MCP (family) |
| AVUI-MCP-012 | [file 10, §11.4.3] | optional-capability | Protocol conformance test (session correlation corpus) | [SRC-C N-50]; [RAT §3] | AC-MCP (family) |
| AVUI-MCP-013 | [file 10, §11.4.3] | optional-capability | Protocol conformance test (transport matrix); Specification review | [SRC-C N-55, D-31] | AC-MCP (family) |
| AVUI-MCP-014 | [file 10, §11.4.3] | optional-capability | Specification review; Schema validation test | [SRC-C N-49, N-61, D-28] | AC-MCP (family) |
| AVUI-MCP-015 | [file 10, §11.4.3] | optional-capability | Conformance parity suite | [SRC-C N-61, D-34] | AC-PARITY (AC-20) |
| AVUI-AHP-001 | [file 10, §11.5.3] | optional-capability | Protocol conformance test (host-authority corpus) | [SRC-C N-52, D-30] | AC-AHP (family) |
| AVUI-AHP-002 | [file 10, §11.5.3] | optional-capability | Protocol conformance test (snapshot/stream reconstruction) | [SRC-C N-52]; [RAT §3] | AC-AHP (family) |
| AVUI-AHP-003 | [file 10, §11.5.3] | optional-capability | Unit or property test (reducer determinism corpus) | [SRC-C N-52]; [RAT §3] | AC-AHP (family) |
| AVUI-AHP-004 | [file 10, §11.5.3] | optional-capability | Profile conformance test; Headless golden display-list test | [SRC-C N-53, D-30] | AC-AHP (family) |
| AVUI-AHP-005 | [file 10, §11.5.3] | optional-capability | Protocol conformance test (origin-reconciliation corpus) | [SRC-C N-53]; [RAT §3] | AC-AHP (family) |
| AVUI-AHP-006 | [file 10, §11.5.3] | optional-capability | Specification review; Unit or property test | [SRC-C N-54] | AC-AHP (family) |
| AVUI-AHP-007 | [file 10, §11.5.3] | optional-capability | Specification review; Unit or property test (queue mediation) | [SRC-C N-54]; C-03 | AC-AHP (family) |
| AVUI-AHP-008 | [file 10, §11.5.3] | optional-capability | Protocol conformance test (version matrix) | [SRC-C N-54]; [RAT §3] | AC-AHP (family) |
| AVUI-AHP-009 | [file 10, §11.5.3] | optional-capability | Protocol conformance test (stability-index corpus) | [SRC-C N-54]; [RAT §3] | AC-AHP (family) |
| AVUI-AHP-010 | [file 10, §11.5.3] | optional-capability | Protocol conformance test (reconnect corpus); Acceptance scenario run (worked example) | [SRC-C N-54]; [RAT §3] | AC-AHP (family) |
| AVUI-AHP-011 | [file 10, §11.5.3] | optional-capability | Protocol conformance test (stale-rejection corpus) | [SRC-C N-54]; [RAT §3] | AC-AHP (family) |
| AVUI-AHP-012 | [file 10, §11.5.3] | optional-capability | Protocol conformance test (degradation matrix); Schema validation test | [RAT §3]; [SRC-C N-54] | AC-AHP (family) |
| AVUI-AHP-013 | [file 10, §11.5.3] | optional-capability | Protocol conformance test (transport matrix) | [SRC-C N-55, D-31] | AC-AHP (family) |
| AVUI-AHP-014 | [file 10, §11.5.3] | optional-capability | Protocol conformance test (session FSM corpus) | [SRC-C N-52, N-54] | AC-AHP (family) |
| AVUI-AHP-015 | [file 10, §11.5.3] | optional-capability | Conformance parity suite | [SRC-C N-61, D-34] | AC-PARITY (AC-20) |
| AVUI-CTL-019 | [file 10, §11.6.1] | optional-capability | Protocol conformance test (transport matrix); Specification review | [SRC-C N-55, D-31] | AC-AGENT (family) |
| AVUI-CTL-020 | [file 10, §11.6.1] | optional-capability | Threat-model or risk analysis; Protocol conformance test (auth/TLS matrix) | [SRC-C N-55, D-31] | AC-SEC (family) |
| AVUI-CTL-021 | [file 10, §11.7.3] | optional-capability | Protocol conformance test (grant matrix corpus) | [SRC-C N-56, D-32] | AC-AGENT (family) |
| AVUI-CTL-022 | [file 10, §11.7.3] | optional-capability | Acceptance scenario run (worked example of §11.7.2); Protocol conformance test | [SRC-C N-57, D-33] | AC-AGENT (family) |
| AVUI-CTL-023 | [file 10, §11.7.3] | optional-capability | Schema validation test; Acceptance scenario run (trace-correlation scenario) | [SRC-C N-58, D-33] | AC-AGENT (family) |
| AVUI-CTL-024 | [file 10, §11.8.3] | optional-capability | Acceptance scenario run (inspector scenario); Profile conformance test | [SRC-C N-59, D-33] | AC-AGENT (family) |
| AVUI-CTL-025 | [file 10, §11.8.3] | optional-capability | Acceptance scenario run (replay equivalence); Soak, fuzz, or failure-injection run | [SRC-C N-60, D-33] | AC-SEC (AC-08) |
| AVUI-CPP-002 | [file 11, §12.1.3] | core-1.0 | Build-target inspection (link-line audit); CI matrix entry | [SRC-C N-03]; C-01 | AC-CPP (family) |
| AVUI-CPP-003 | [file 11, §12.1.3] | core-1.0 | Build-target inspection; API surface inspection | [SRC-C N-03] | AC-CPP (family) |
| AVUI-CPP-004 | [file 11, §12.1.3] | core-1.0 | Build-target inspection; Backend conformance suite | [SRC-C N-03, D-10] | AC-CPP (family) |
| AVUI-CPP-005 | [file 11, §12.1.3] | core-1.0 | Build-target inspection; Schema validation test | [SRC-C N-03, D-03] | AC-CPP (family) |
| AVUI-CPP-006 | [file 11, §12.1.3] | core-1.0 | Build-target inspection; Packaging/install test in CI | [SRC-C N-03] | AC-CPP (family) |
| AVUI-CPP-007 | [file 11, §12.1.3] | staged-1.0 | ABI conformance test; API surface inspection (dynamic symbol audit) | [SRC-C N-03, C-08]; [RAT §7] | AC-CPP (AC-16) |
| AVUI-CPP-008 | [file 11, §12.1.3] | core-1.0 | Packaging/install test in CI | [SRC-C N-03, D-05] | AC-CPP (family) |
| AVUI-CPP-009 | [file 11, §12.1.3] | core-1.0 | Build-matrix verification; Conformance parity suite | [SRC-C D-05] | AC-PARITY (AC-20) |
| AVUI-CPP-010 | [file 11, §12.1.3] | core-1.0 | Packaging/install test in CI | [SRC-C N-03, N-04, D-05] | AC-CPP (family) |
| AVUI-CPP-011 | [file 11, §12.1.3] | core-1.0 | API surface inspection (dynamic symbol audit); CI matrix entry | [SRC-C N-03, D-05] | AC-CPP (family) |
| AVUI-CPP-012 | [file 11, §12.1.3] | core-1.0 | CI matrix entry; Soak, fuzz, or failure-injection run | [SRC-C N-03] | AC-SEC (AC-08) |
| AVUI-CPP-013 | [file 11, §12.1.3] | staged-1.0 | Packaging/install test in CI | [SRC-C N-03, D-05] | AC-CPP (family) |
| AVUI-CPP-014 | [file 11, §12.1.3] | core-1.0 | Build-matrix verification; ABI conformance test | [SRC-C D-04]; [RAT §7] | AC-CPP (AC-16) |
| AVUI-CPP-015 | [file 11, §12.1.3] | core-1.0 | Conformance parity suite (Unicode corpus); Specification review (table provenance) | [SRC-C D-22, N-02, N-07] | AC-PARITY (AC-20) |
| AVUI-CPP-016 | [file 11, §12.2.2] | core-1.0 | Unit or property test (locale/signal/stdio invariant harness); Pseudo-terminal test with a VT parser | [SRC-C N-04] | AC-CPP (family) |
| AVUI-CPP-017 | [file 11, §12.2.2] | core-1.0 | Unit or property test (load-time invariant); API surface inspection | [SRC-C N-04]; retained item 6 | AC-CPP (family) |
| AVUI-CPP-018 | [file 11, §12.2.2] | core-1.0 | Unit or property test (exception/partial-failure matrix); Pseudo-terminal test with a VT parser | [SRC-C N-04]; retained item 9 | AC-CPP (family) |
| AVUI-CPP-019 | [file 11, §12.2.2] | core-1.0 | Unit or property test; Soak, fuzz, or failure-injection run | [SRC-C N-04]; C-03 | AC-SEC (AC-08) |
| AVUI-ABI-002 | [file 11, §12.3.1] | staged-1.0 | ABI conformance test; API surface inspection | [SRC-C C-08, N-05]; [RAT §7] | AC-CPP (AC-16) |
| AVUI-ABI-003 | [file 11, §12.3.1] | staged-1.0 | ABI conformance test (ownership matrix); Unit or property test | [SRC-C C-08, N-05]; [RAT §7] | AC-CPP (AC-16) |
| AVUI-ABI-004 | [file 11, §12.3.1] | staged-1.0 | ABI conformance test (UTF-8 corpus); Unit or property test | [SRC-C C-08, N-05]; [RAT §7] | AC-CPP (AC-16) |
| AVUI-ABI-005 | [file 11, §12.3.1] | staged-1.0 | ABI conformance test; Unit or property test (unregister race) | [SRC-C C-08, N-05]; [RAT §7] | AC-CPP (AC-16) |
| AVUI-ABI-006 | [file 11, §12.3.1] | staged-1.0 | ABI conformance test (size-gated forward/backward cases) | [SRC-C C-08, N-05]; [RAT §7] | AC-CPP (AC-16) |
| AVUI-ABI-007 | [file 11, §12.3.1] | staged-1.0 | ABI conformance test (error-object completeness) | [SRC-C C-08, N-05]; [RAT §7] | AC-CPP (AC-16) |
| AVUI-ABI-008 | [file 11, §12.3.1] | staged-1.0 | ABI conformance test (exception-injection); Soak, fuzz, or failure-injection run | [SRC-C C-08, N-05]; [RAT §7] | AC-CPP (AC-16) |
| AVUI-ABI-009 | [file 11, §12.3.1] | staged-1.0 | ABI conformance test (dual-major load); Specification review | [SRC-C C-08, D-06]; [RAT §7] | AC-CPP (AC-16) |
| AVUI-ABI-010 | [file 11, §12.3.1] | staged-1.0 | Binding smoke test; Specification review (generation pipeline) | [SRC-C C-08, N-05, D-06] | AC-CPP (AC-16) |
| AVUI-API-003 | [file 11, §12.3.1] | core-1.0 | API surface inspection (install-tree audit) | [SRC-C N-03, D-05] | AC-PARITY (family) |
| AVUI-API-004 | [file 11, §12.3.1] | core-1.0 | API surface inspection; Specification review | [SRC-C D-05]; retained item 153 | AC-PARITY (family) |
| AVUI-API-005 | [file 11, §12.3.1] | core-1.0 | Conformance parity suite; API surface inspection | [SRC-C C-01, D-34, N-07] | AC-PARITY (AC-20) |
| AVUI-API-006 | [file 11, §12.3.1] | core-1.0 | API surface inspection; Specification review | retained item 153; D-05; ratified from DESIGN 01 (2026-12-12) | AC-GOV (audit artifact) |
| AVUI-ABI-011 | [file 11, §12.3.2] | staged-1.0 | Binding smoke test; Specification review | [SRC-C C-08, D-07] | AC-CPP (AC-16) |
| AVUI-ABI-012 | [file 11, §12.3.2] | staged-1.0 | Binding smoke test (both modes); Specification review | [SRC-C C-08, D-06, D-07]; [RAT §7] | AC-CPP (AC-16) |
| AVUI-ABI-013 | [file 11, §12.3.2] | staged-1.0 | Binding smoke test | [SRC-C C-08, D-07] | AC-CPP (AC-16) |
| AVUI-ABI-014 | [file 11, §12.3.2] | staged-1.0 | Binding smoke test | [SRC-C C-08, D-07] | AC-CPP (AC-16) |
| AVUI-ABI-015 | [file 11, §12.3.3] | staged-1.0 | Unit or property test (framed-envelope round-trip over `avui-host`); Specification review | [SRC-C N-05, D-06]; [RAT §6, §7] | AC-CPP (family) |
| AVUI-ABI-016 | [file 11, §12.3.3] | staged-1.0 | Soak, fuzz, or failure-injection run; Pseudo-terminal test with a VT parser | [SRC-C N-05, D-06]; retained item 9; [RAT §7] | AC-SEC (AC-08) |
| AVUI-CPP-020 | [file 11, §12.4.2] | core-1.0 | API surface inspection; Unit or property test (queue bounds/overflow) | [SRC-C C-03]; retained item 14 | AC-CPP (family) |
| AVUI-CPP-021 | [file 11, §12.4.2] | core-1.0 | Unit or property test (cancellation/completion-context); CI matrix entry (`tsan` preset) | [SRC-C C-03, D-04] | AC-CPP (family) |
| AVUI-CPP-022 | [file 11, §12.4.2] | core-1.0 | Unit or property test (affinity assertions); CI matrix entry (`tsan` preset); API surface inspection | [SRC-C C-03]; retained item 14 | AC-CPP (family) |
| AVUI-CPP-023 | [file 11, §12.4.2] | core-1.0 | Backend conformance suite; Schema validation test | [SRC-C C-07, D-10, N-31] | AC-CPP (family) |
| AVUI-CPP-024 | [file 11, §12.4.2] | core-1.0 | Backend conformance suite (Windows tier); CI matrix entry | [SRC-C D-11, N-32] | AC-CPP (family) |
| AVUI-CPP-025 | [file 11, §12.4.2] | core-1.0 | Build-target inspection (link audit); Backend conformance suite | [SRC-C C-07, D-10] | AC-CPP (family) |
| AVUI-CPP-026 | [file 11, §12.5.2] | optional-capability | Build-target inspection; Protocol conformance test (MCP/AHP) | [SRC-C N-46, D-27, D-28] | AC-CPP (family) |
| AVUI-CPP-027 | [file 11, §12.5.2] | core-1.0 | Build-matrix verification; Conformance parity suite | [SRC-C N-46, D-27] | AC-PARITY (AC-20) |
| AVUI-CPP-028 | [file 11, §12.5.2] | core-1.0 | Conformance parity suite; CI matrix entry | [SRC-C N-07, N-02, D-34] | AC-PARITY (AC-20) |
| AVUI-CPP-029 | [file 11, §12.5.2] | core-1.0 | Conformance parity suite; Schema validation test | [SRC-C N-07, D-34] | AC-PARITY (AC-20) |
| AVUI-CPP-030 | [file 11, §12.5.2] | core-1.0 | Conformance parity suite; Delivery-pipeline inspection | [SRC-C D-34] | AC-PARITY (AC-20) |
| AVUI-PY-002 | [file 12, §13.1.1] | core-1.0 | Build-target inspection; Unit or property test (architecture/dependency tests) | [SRC-C C-01]; [SRC-A §37.2]; retained item 138 | AC-PY (family) |
| AVUI-PY-003 | [file 12, §13.1.1] | core-1.0 | API surface inspection | [SRC-A §25.2]; D01:API-002 | AC-PY (family) |
| AVUI-PY-004 | [file 12, §13.1.1] | core-1.0 | API surface inspection; CI matrix entry | [SRC-C N-06, D-21]; [SRC-A §25.1] | AC-PY (family) |
| AVUI-PY-005 | [file 12, §13.1.1] | core-1.0 | API surface inspection | retained item 138; [SRC-A §24.10] | AC-PY (family) |
| AVUI-PY-006 | [file 12, §13.1.1] | core-1.0 | Unit or property test (import-isolation and double-bootstrap tests) | [SRC-A §37.4, §25.5]; retained item 138 | AC-PY (family) |
| AVUI-PY-007 | [file 12, §13.1.1] | core-1.0 | Unit or property test; API surface inspection | [SRC-A §25.6]; [SRC-C C-01] | AC-PY (family) |
| AVUI-PY-008 | [file 12, §13.1.1] | core-1.0 | Unit or property test; Acceptance scenario run | DS:OBS-001; [SRC-A §25.7] | AC-PY (family) |
| AVUI-PY-009 | [file 12, §13.1.2] | core-1.0 | Packaging/install test in CI; Specification review | [SRC-C D-21]; [SRC-A §32.3] | AC-PY (family) |
| AVUI-PY-010 | [file 12, §13.1.2] | core-1.0 | Packaging/install test in CI (minimal environment); Conformance parity suite | [SRC-C N-06, D-21, C-01] | AC-PARITY (AC-20) |
| AVUI-PY-011 | [file 12, §13.2.1] | core-1.0 | Unit or property test (scope-teardown and cross-thread assertion); Conformance parity suite | [SRC-C D-09, C-03, N-06] | AC-PARITY (AC-20) |
| AVUI-PY-012 | [file 12, §13.2.1] | core-1.0 | Unit or property test; Complexity or resource-bound analysis | [SRC-C D-09]; [SRC-A §21.4] | AC-PY (family) |
| AVUI-PY-013 | [file 12, §13.2.1] | core-1.0 | Unit or property test; Complexity or resource-bound analysis | [SRC-C D-09, C-03]; [SRC-A §21.5] | AC-PY (family) |
| AVUI-PY-014 | [file 12, §13.2.1] | core-1.0 | Unit or property test (foreign-thread injection) | [SRC-A §21.4]; [SRC-C C-03] | AC-PY (family) |
| AVUI-PY-015 | [file 12, §13.2.2] | core-1.0 | Unit or property test (running-loop detection, wrapper/native golden equivalence) | [SRC-C D-09, N-06]; [SRC-A §11.6] | AC-PY (family) |
| AVUI-PY-016 | [file 12, §13.3.1] | core-1.0 | Backend conformance suite; Pseudo-terminal test with a VT parser | [SRC-C C-07]; [SRC-A §12.4, §12.5] | AC-PY (family) |
| AVUI-PY-017 | [file 12, §13.3.1] | staged-1.0 | Backend conformance suite; CI matrix entry | [SRC-C C-07, D-11] | AC-PY (family) |
| AVUI-PY-018 | [file 12, §13.3.1] | core-1.0 | Build-target inspection (import-graph check); Unit or property test (curses-free import) | [SRC-C C-07]; [SRC-A §12.4] | AC-PY (family) |
| AVUI-PY-019 | [file 12, §13.3.1] | core-1.0 | Backend conformance suite; Pseudo-terminal test with a VT parser | [SRC-A §12.4]; [SRC-C C-07] | AC-PY (family) |
| AVUI-PY-020 | [file 12, §13.3.1] | core-1.0 | Headless golden display-list test | [SRC-A §12.5]; [SRC-C C-07] | AC-PY (family) |
| AVUI-PY-021 | [file 12, §13.3.2] | core-1.0 | Conformance parity suite; Unit or property test | [SRC-C C-01, D-14]; retained items 91–95 | AC-PARITY (AC-20) |
| AVUI-PY-022 | [file 12, §13.3.2] | core-1.0 | Schema validation test; Conformance parity suite | [SRC-C N-26, D-03, C-05] | AC-PARITY (AC-20) |
| AVUI-PY-023 | [file 12, §13.3.2] | core-1.0 | Acceptance scenario run (CLI acceptance scenarios); Packaging/install test in CI | [SRC-C N-26]; [RAT §9]; [SRC-A §25.8] | AC-PY (family) |
| AVUI-PY-024 | [file 12, §13.4.1] | optional-capability | Packaging/install test in CI (minimal environment); API surface inspection | [SRC-C N-46, D-27]; [RAT §2] | AC-PY (family) |
| AVUI-PY-025 | [file 12, §13.4.1] | optional-capability | Unit or property test | [SRC-C N-46, D-27] | AC-PY (family) |
| AVUI-PY-026 | [file 12, §13.4.1] | core-1.0 | Specification review; Packaging/install test in CI | [SRC-A §32.4]; [SRC-C D-22] | AC-PY (family) |
| AVUI-PY-027 | [file 12, §13.4.1] | core-1.0 | Packaging/install test in CI; Build-target inspection | [SRC-C D-21, N-06]; retained item 138 | AC-PY (family) |
| AVUI-PY-028 | [file 12, §13.4.2] | core-1.0 | Conformance parity suite | [SRC-C N-07, D-34] | AC-PARITY (AC-20) |
| AVUI-PY-029 | [file 12, §13.4.2] | core-1.0 | CI matrix entry | [SRC-C D-11, D-21]; [SRC-B §13.5] | AC-PY (family) |
| AVUI-PY-030 | [file 12, §13.4.2] | core-1.0 | Unit or property test; Pseudo-terminal test with a VT parser; Performance gate | [SRC-B §13.2, §13.5]; [RAT §10] | AC-PERF (AC-18) |
| AVUI-SER-001 | [file 13, §14.1.1] | core-1.0 | Schema validation test | retained item 120; D-19; [RAT §8] | AC-PERSIST (family) |
| AVUI-SER-002 | [file 13, §14.1.1] | core-1.0 | Unit or property test (declaration-coverage sweep); Soak, fuzz, or failure-injection run (state-mutation fuzz vs. snapshot diff) | retained item 120; D-19 | AC-SEC (AC-08) |
| AVUI-SER-003 | [file 13, §14.1.1] | core-1.0 | Unit or property test; API surface inspection | retained item 120; retained item 125 | AC-PERSIST (family) |
| AVUI-SER-004 | [file 13, §14.1.1] | core-1.0 | Soak, fuzz, or failure-injection run (secret-injection corpus); Schema validation test | retained item 120; [SRC-C N-38]; D-19 | AC-SEC (AC-08) |
| AVUI-SER-005 | [file 13, §14.1.1] | core-1.0 | Schema validation test; Unit or property test (corruption fixtures) | retained item 120; retained item 121 | AC-PERSIST (family) |
| AVUI-SER-006 | [file 13, §14.1.1] | core-1.0 | Unit or property test (migration-chain fixtures); Schema validation test | retained item 120; retained item 111 | AC-PERSIST (family) |
| AVUI-SER-007 | [file 13, §14.1.1] | core-1.0 | Acceptance scenario run (restore-timing scenario); Headless golden display-list test | retained item 120 | AC-PERSIST (family) |
| AVUI-SER-008 | [file 13, §14.1.1] | core-1.0 | Acceptance scenario run (stale-ID worked example of §14.1.4); Unit or property test | retained item 120 | AC-PERSIST (family) |
| AVUI-SER-009 | [file 13, §14.1.2] | core-1.0 | Acceptance scenario run (per-platform path fixtures); CI matrix entry | retained item 121; [RAT §8] | AC-PERSIST (family) |
| AVUI-SER-010 | [file 13, §14.1.2] | core-1.0 | Soak, fuzz, or failure-injection run (kill-during-write corpus) | retained item 121 | AC-SEC (AC-08) |
| AVUI-SER-011 | [file 13, §14.1.2] | core-1.0 | Soak, fuzz, or failure-injection run (corruption fixtures); Acceptance scenario run | retained item 121 | AC-SEC (AC-08) |
| AVUI-SER-012 | [file 13, §14.1.2] | core-1.0 | Unit or property test (two-instance contention); Acceptance scenario run | retained item 121 | AC-PERSIST (family) |
| AVUI-SER-013 | [file 13, §14.1.2] | core-1.0 | CI matrix entry (permission assertions); Specification review | retained item 121; [RAT §8] | AC-PERSIST (family) |
| AVUI-SER-027 | [file 13, §14.1.2] | core-1.0 | Unit or property test (ceiling and coalescing fixtures); Soak, fuzz, or failure-injection run (write-flood run) | retained item 120; D-19; [SRC-A §23] | AC-SEC (AC-08) |
| AVUI-SER-014 | [file 13, §14.1.3] | core-1.0 | Specification review; API surface inspection | retained item 122 | AC-PERSIST (family) |
| AVUI-SER-015 | [file 13, §14.1.3] | core-1.0 | Unit or property test (format fixtures); Acceptance scenario run (CLI export) | retained item 122 | AC-PERSIST (family) |
| AVUI-SER-016 | [file 13, §14.1.3] | core-1.0 | Unit or property test (injection-pattern corpus); Soak, fuzz, or failure-injection run | retained item 122; retained item 152 | AC-SEC (AC-08) |
| AVUI-SER-017 | [file 13, §14.1.3] | core-1.0 | Acceptance scenario run (overwrite-prompt scenario); Unit or property test | retained item 122 | AC-PERSIST (family) |
| AVUI-SER-018 | [file 13, §14.1.3] | core-1.0 | Acceptance scenario run (audit-correlation scenario); Soak, fuzz, or failure-injection run (redaction sweep) | retained item 122; [SRC-C N-40]; D-33 | AC-SEC (AC-08) |
| AVUI-SER-028 | [file 13, §14.1.3] | core-1.0 | Unit or property test (scope and RFC 4180 fixtures); Acceptance scenario run (worker-side non-blocking export scenario) | retained item 122; [SRC-A §23.8]; DS:CMP-134 | AC-PERSIST (family) |
| AVUI-SER-029 | [file 13, §14.2.2] | staged-1.0 | Headless golden display-list test (replay corpus); Schema validation test | [SRC-C N-35]; DS:CFG-040 | AC-PERSIST (family) |
| AVUI-SER-019 | [file 13, §14.1.4] | staged-1.0 | Schema validation test; Acceptance scenario run (save/migrate/restore worked example) | [SRC-C N-15]; D-19; retained item 120 | AC-PERSIST (family) |
| AVUI-SER-020 | [file 13, §14.1.4] | staged-1.0 | Acceptance scenario run (resume matrix); Unit or property test | [SRC-C N-15]; [SRC-C N-40]; D-33 | AC-PERSIST (family) |
| AVUI-SER-021 | [file 13, §14.2.2] | staged-1.0 | Schema validation test; Acceptance scenario run (record/replay CLI scenarios) | [SRC-C N-35]; DS:CFG-040 | AC-PERSIST (family) |
| AVUI-SER-022 | [file 13, §14.2.2] | staged-1.0 | Soak, fuzz, or failure-injection run (secret-injection corpus against recordings) | [SRC-C N-35]; [SRC-C N-38]; D-33 | AC-SEC (AC-08) |
| AVUI-SER-023 | [file 13, §14.2.2] | staged-1.0 | Headless golden display-list test (replay corpus); Acceptance scenario run | [SRC-C N-35]; [SRC-C C-11] | AC-PERSIST (family) |
| AVUI-SER-024 | [file 13, §14.2.2] | staged-1.0 | Unit or property test (ceiling fixtures); Acceptance scenario run (CLI metadata) | [SRC-C N-35]; [RAT §9] | AC-PERSIST (family) |
| AVUI-SER-025 | [file 13, §14.2.2] | optional-capability | Protocol conformance test (record/replay corpus); Schema validation test | [SRC-C N-60]; [RAT §4] | AC-PERSIST (family) |
| AVUI-SER-026 | [file 13, §14.2.2] | optional-capability | Protocol conformance test (replay-stub corpus); Acceptance scenario run | [SRC-C N-60]; D-33 | AC-PERSIST (family) |
| AVUI-PLG-001 | [file 13, §14.3.1] | core-1.0 | API surface inspection; Schema validation test | retained item 131 | AC-CONFIG (family) |
| AVUI-PLG-002 | [file 13, §14.3.1] | core-1.0 | Schema validation test; Unit or property test (resolution fixtures) | retained item 131; retained item 112; retained item 114 | AC-CONFIG (family) |
| AVUI-PLG-003 | [file 13, §14.3.1] | core-1.0 | Schema validation test (malicious-name corpus); Specification review | retained item 115; retained item 131; retained item 152 | AC-CONFIG (family) |
| AVUI-PLG-004 | [file 13, §14.3.1] | core-1.0 | Acceptance scenario run (denied-capability plugin scenario); Specification review | retained item 131; C-12; D-20 | AC-CONFIG (family) |
| AVUI-PLG-005 | [file 13, §14.3.2] | core-1.0 | Unit or property test (duplicate/override matrix) | retained item 132 | AC-CONFIG (family) |
| AVUI-PLG-006 | [file 13, §14.3.2] | core-1.0 | Unit or property test; Acceptance scenario run (audit correlation) | retained item 132; [SRC-C N-40] | AC-CONFIG (family) |
| AVUI-PLG-007 | [file 13, §14.3.2] | core-1.0 | Pseudo-terminal test with a VT parser (failure-before-mode-entry) | retained item 134; retained item 145 | AC-CONFIG (family) |
| AVUI-PLG-008 | [file 13, §14.3.3] | core-1.0 | Acceptance scenario run (discovery fixtures); Specification review | retained item 133; retained item 152 | AC-CONFIG (family) |
| AVUI-PLG-009 | [file 13, §14.3.3] | core-1.0 | Acceptance scenario run (hardened-mode scenario); API surface inspection | retained item 133; D-20 | AC-CONFIG (family) |
| AVUI-PLG-010 | [file 13, §14.3.3] | core-1.0 | Schema validation test (import-attempt corpus); Soak, fuzz, or failure-injection run | retained item 133; retained item 115; retained item 152 | AC-SEC (AC-08) |
| AVUI-PLG-011 | [file 13, §14.3.3] | core-1.0 | Unit or property test (hook-order and isolation fixtures) | retained item 134 | AC-CONFIG (family) |
| AVUI-PLG-012 | [file 13, §14.3.3] | core-1.0 | Unit or property test (range fixtures); Pseudo-terminal test with a VT parser | retained item 134 | AC-CONFIG (family) |
| AVUI-PLG-013 | [file 13, §14.3.4] | core-1.0 | Specification review; Acceptance scenario run (trust-gated load) | retained item 135; C-12; D-20 | AC-CONFIG (family) |
| AVUI-PLG-014 | [file 13, §14.3.4] | deferred | Complexity or resource-bound analysis; Specification review | retained item 135; D-08 | AC-CONFIG (family) |
| AVUI-PLG-015 | [file 13, §14.3.4] | core-1.0 | Acceptance scenario run (doctor output); API surface inspection | [SRC-C N-39]; retained item 135 | AC-CONFIG (family) |
| AVUI-PLG-016 | [file 13, §14.3.4] | core-1.0 | Delivery-pipeline inspection; Packaging/install test in CI | [SRC-C N-39] | AC-CONFIG (family) |
| AVUI-PLG-017 | [file 13, §14.3.5] | core-1.0 | API surface inspection; Unit or property test (injection fixtures) | retained item 136 | AC-CONFIG (family) |
| AVUI-PLG-018 | [file 13, §14.3.5] | core-1.0 | Headless golden display-list test (fake-clock conformance); API surface inspection | retained item 136; DS:TEST-010 | AC-CONFIG (family) |
| AVUI-PLG-019 | [file 13, §14.3.5] | core-1.0 | Unit or property test (scope-lifetime fixtures) | retained item 137 | AC-CONFIG (family) |
| AVUI-PLG-020 | [file 13, §14.3.5] | core-1.0 | Unit or property test (disposal-order fixtures) | retained item 137 | AC-CONFIG (family) |
| AVUI-PLG-021 | [file 13, §14.3.5] | core-1.0 | Unit or property test (cycle fixtures) | retained item 137 | AC-CONFIG (family) |
| AVUI-PLG-022 | [file 13, §14.3.6] | core-1.0 | API surface inspection | retained item 138 | AC-CONFIG (family) |
| AVUI-PLG-023 | [file 13, §14.3.6] | core-1.0 | API surface inspection; Unit or property test (error-fixture corpus) | retained item 139 | AC-CONFIG (family) |
| AVUI-PLG-024 | [file 13, §14.3.6] | core-1.0 | Unit or property test; Soak, fuzz, or failure-injection run | retained item 139; retained item 132 | AC-SEC (AC-08) |
| AVUI-PLG-025 | [file 13, §14.3.6] | core-1.0 | Unit or property test (retry fixtures); Conformance parity suite | retained item 139 | AC-PARITY (AC-20) |
| AVUI-MAINT-001 | [file 13, §14.3.6] | core-1.0 | Delivery-pipeline inspection; Specification review | retained item 138 | AC-GOV (audit artifact) |
| AVUI-MAINT-002 | [file 13, §14.3.6] | core-1.0 | Specification review; Traceability-matrix audit | retained item 138; [SRC-B §0.3] | AC-GOV (audit artifact) |
| AVUI-PLG-026 | [file 13, §14.3.7] | core-1.0 | Pseudo-terminal test with a VT parser (clean-frame corpus); Specification review | retained item 140 | AC-CONFIG (family) |
| AVUI-PLG-027 | [file 13, §14.3.7] | core-1.0 | Unit or property test; Pseudo-terminal test with a VT parser | retained item 140 | AC-CONFIG (family) |
| AVUI-PLG-028 | [file 13, §14.3.7] | core-1.0 | Acceptance scenario run (dev-mode scenario); Unit or property test | retained item 140 | AC-CONFIG (family) |
| AVUI-OBS-001 | [file 13, §14.4.1] | core-1.0 | Unit or property test (log-fixture corpus); API surface inspection | retained item 146; [SRC-A §28.2] | AC-OBS (family) |
| AVUI-OBS-002 | [file 13, §14.4.1] | core-1.0 | Performance gate (overhead ceiling); API surface inspection | retained item 146; [SRC-A §28.3] | AC-PERF (AC-18) |
| AVUI-OBS-003 | [file 13, §14.4.1] | core-1.0 | Acceptance scenario run (trace-correlation scenario); Unit or property test | retained item 146; [SRC-A §28.4]; [SRC-C N-58] | AC-OBS (family) |
| AVUI-OBS-004 | [file 13, §14.4.1] | core-1.0 | Soak, fuzz, or failure-injection run (RSS ceiling under event flood); Complexity or resource-bound analysis | retained item 146; retained item 151 | AC-SEC (AC-08) |
| AVUI-OBS-005 | [file 13, §14.4.1] | staged-1.0 | Headless golden display-list test (overlay corpus); Documented manual procedure | retained item 146; [SRC-A §28.6] | AC-OBS (family) |
| AVUI-OBS-006 | [file 13, §14.4.1] | core-1.0 | Acceptance scenario run (doctor scenario, `--format json`); CI matrix entry | retained item 146; [SRC-A §28.7] | AC-OBS (family) |
| AVUI-OBS-007 | [file 13, §14.4.1] | core-1.0 | Soak, fuzz, or failure-injection run (crash corpus, redaction sweep) | retained item 146; [SRC-A §28.8]; D-33 | AC-SEC (AC-08) |
| AVUI-OBS-008 | [file 13, §14.4.1] | core-1.0 | Performance gate; Unit or property test | retained item 146; retained item 151 | AC-PERF (AC-18) |
| AVUI-OBS-009 | [file 13, §14.4.1] | core-1.0 | Acceptance scenario run (degraded-provider scenario); Unit or property test | retained item 146; [SRC-A §28.3] | AC-OBS (family) |
| AVUI-OBS-010 | [file 13, §14.4.1] | staged-1.0 | Unit or property test; Specification review | retained item 146; retained item 151 | AC-OBS (family) |
| AVUI-OBS-011 | [file 13, §14.4.2] | staged-1.0 | Headless golden display-list test (inspector corpus); Acceptance scenario run (CLI inspect) | [SRC-C N-41]; [SRC-A §28.5] | AC-OBS (family) |
| AVUI-OBS-012 | [file 13, §14.4.2] | staged-1.0 | Unit or property test (filter/hit-test fixtures); Headless golden display-list test | [SRC-C N-41]; [SRC-C N-22] | AC-OBS (family) |
| AVUI-OBS-013 | [file 13, §14.4.2] | staged-1.0 | Acceptance scenario run (why-explanation scenario); Unit or property test | [SRC-C N-41] | AC-OBS (family) |
| AVUI-OBS-014 | [file 13, §14.4.2] | core-1.0 | Protocol conformance test (envelope corpus); Specification review | [SRC-C N-41]; D-28 | AC-OBS (family) |
| AVUI-OBS-015 | [file 13, §14.4.3] | staged-1.0 | Acceptance scenario run (scrub scenario); Unit or property test (bound fixtures) | [SRC-C N-42] | AC-OBS (family) |
| AVUI-OBS-016 | [file 13, §14.4.3] | staged-1.0 | Soak, fuzz, or failure-injection run (secret-injection corpus); Schema validation test | [SRC-C N-42]; [SRC-C N-38] | AC-SEC (AC-08) |
| AVUI-OBS-017 | [file 13, §14.4.4] | staged-1.0 | Unit or property test (series fixtures); Acceptance scenario run (telemetry scenario) | [SRC-C N-25] | AC-OBS (family) |
| AVUI-OBS-018 | [file 13, §14.4.4] | staged-1.0 | Acceptance scenario run (audit-correlation scenario); Schema validation test | [SRC-C N-40]; D-33 | AC-OBS (family) |
| AVUI-OBS-019 | [file 13, §14.4.4] | staged-1.0 | Unit or property test (rotation/chain fixtures); Soak, fuzz, or failure-injection run (tamper corpus) | [SRC-C N-40]; [RAT §4] | AC-SEC (AC-08) |
| AVUI-OBS-020 | [file 13, §14.4.4] | staged-1.0 | Soak, fuzz, or failure-injection run (redaction sweep); Schema validation test | [SRC-C N-40]; [SRC-C N-58]; D-33 | AC-SEC (AC-08) |
| AVUI-OBS-021 | [file 13, §14.4.5] | staged-1.0 | Delivery-pipeline inspection; Specification review | retained item 141 | AC-OBS (family) |
| AVUI-OBS-022 | [file 13, §14.4.6] | core-1.0 | Headless golden display-list test (default-config frames unchanged; animated fixture double-run identity under the virtual clock; reduced-motion static golden); Unit or property test (monochrome distinguishability check) | D-34; Part 02 rank 12; r/05 `SPINNERS`/`Status`; t/05 §14 `LoadingIndicator` `animation_level`; spec 05 §6.4 Loading row; catalog WID-056 (Part 13); ratified from DESIGN 16 (2026-12-14) | AC-OBS (family) |
| AVUI-OBS-023 | [file 13, §14.4.6] | staged-1.0 | Headless golden display-list test (busy-field frames at fixed virtual-clock ticks); Unit or property test (a11y-tree assertion; overflow-invariance against a non-animated twin) | D-34; Part 02 rank 12; r/05 `Status` = Live+Spinner; `status_surfaces.py:315-568` (WID-022…032 base); ratified from DESIGN 16 (2026-12-14) | AC-OBS (family) |
| AVUI-OBS-024 | [file 13, §14.4.6] | core-1.0 | Unit or property test (registry conformance — no new spinner family); Specification review (conformance docs list the three compositions); Acceptance scenario run (example corpus exercises each composition) | D-34; Part 02 rank 12; Part 13 KPI-decline precedent ("composition, no new widget"); DP-04 record; ratified from DESIGN 16 (2026-12-14) | AC-OBS (family) |
| AVUI-OBS-025 | [file 13, §14.4.6] | core-1.0 | Unit or property test (eviction at 65+ updates; bounds-change reset; inspect-shape assertion; memory-neutral ring) | D-34; Part 02 rank 12; r/05 `Task` deque maxlen 1000 (counter-example re-bounded); DP-05; ratified from DESIGN 16 (2026-12-14) | AC-OBS (family) |
| AVUI-OBS-026 | [file 13, §14.4.6] | core-1.0 | Unit or property test (registration conformance in both runtimes; fixture corpus outputs byte-stable cross-runtime; unknown-name failure-record) | D-34; Part 02 rank 12; r/05 12 `ProgressColumn` classes; `transforms.py:436-532` built-in precedent; ratified from DESIGN 16 (2026-12-14) | AC-OBS (family) |
| AVUI-OBS-027 | [file 13, §14.4.6] | core-1.0 | Headless golden display-list test (default-line identity; composed-line goldens); Unit or property test (validation failures — 5 names, unregistered name; ellipsize boundary) | D-34; Part 02 rank 12; r/05 columns; p/04 formatters; `progress_bar.py:385-407` fallback pattern; ratified from DESIGN 16 (2026-12-14) | AC-OBS (family) |
| AVUI-OBS-028 | [file 13, §14.4.6] | core-1.0 | Unit or property test (parity fixtures vs rich-reference expected strings at fixed fake-clock timestamps; zero/edge corpus — flat, single-sample, finished, indeterminate; determinism double-run) | D-34; Part 02 rank 12; r/05 `speed_estimate_period`; t/05 §13 ETA quantization precedent; ratified from DESIGN 16 (2026-12-14) | AC-OBS (family) |
| AVUI-OBS-029 | [file 13, §14.4.6] | core-1.0 | Unit or property test (contract conformance against every animated widget incl. failure paths; frame-stats assertion of one damaged frame per tick batch); Headless golden display-list test (double-run identity) | D-34; Part 02 row 24; `progress_bar.py:485-548` (shipped instance); `presentation.hpp:11` rule (AVUI-WID-008); Part 15 transition contract parity; ratified from DESIGN 16 (2026-12-14) | AC-OBS (family) |
| AVUI-OBS-030 | [file 13, §14.4.6] | core-1.0 | Unit or property test (thread-object absence in the animation path; off-writer refresh queue routing; getter/pure-function audit — grep-verifiable absence) | D-34; DESIGN 01 Layer R "Live regions" row (ratified posture: thread refresh forbidden); r/05 `Live` counter-example; invariant 1/6; ratified from DESIGN 16 (2026-12-14) | AC-OBS (family) |
| AVUI-OBS-031 | [file 13, §14.4.6] | core-1.0 | Unit or property test (pretty corpus — deep/wide/nested/atomic fixtures — golden and byte-identical in both runtimes; overflow-marker visibility; determinism double-run) | D-34; Part 02 rank 13 / row 25; r/07 `Pretty` dispatch ladder; DESIGN 01 Layer R traceback row (gap-check owner = this part); ratified from DESIGN 16 (2026-12-14) | AC-OBS (family) |
| AVUI-OBS-032 | [file 13, §14.4.6] | core-1.0 | Unit or property test (traceback corpus — long chains, groups, notes, planted secrets — golden in both runtimes; redaction end-to-end assertion — no planted secret appears; elision-marker visibility) | D-34; Part 02 rank 13 / row 25; r/08 `Traceback` (`max_frames=100`, locals 10/80, groups, notes); `crash_report.py:27,109-131` capture bounds; ratified from DESIGN 16 (2026-12-14) | AC-OBS (family) |
| AVUI-OBS-033 | [file 13, §14.4.6] | core-1.0 | Unit or property test (consumption-seam equality — export golden equals displayed text byte-for-byte; typed rejection of arbitrary live objects); Specification review (boundary note cross-checked against Part 13 rows) | D-34; Part 02 rank 13; WID-021/SER-014…018 (seam); t/14 LogGroup/`Pretty` warts; Part 12 content-inert boundary; ratified from DESIGN 16 (2026-12-14) | AC-OBS (family) |
| AVUI-OBS-034 | [file 13, §14.4.6] | core-1.0 | Unit or property test (handler suite — level/prefix/bounds/failure; 65-entry prefix map → typed record; closed-session counted drop; thread safety) | D-34; Part 02 row 25; r/08 `RichHandler`; t/14 `TextualHandler`; AVUI-OBS-001 (closed categories); `session.py:233-330` seam; ratified from DESIGN 16 (2026-12-14) | AC-OBS (family) |
| AVUI-OBS-035 | [file 13, §14.4.6] | core-1.0 | Unit or property test (publish writer-ownership; suppressed/drop counters visible in observability views; idempotent close; no-acquisition audit) | D-34; t/14 silent-drop wart (counter-example); invariants 1/5/8; `session.py` writer-owned publish docstring; ratified from DESIGN 16 (2026-12-14) | AC-OBS (family) |
| AVUI-OBS-036 | [file 13, §14.4.6] | core-1.0 | Unit or property test (enum-unchanged; grep-verifiable absence of writer code); Specification review (docs-register diff shows the added row) | D-34; Part 02 rank 24; DESIGN 01 §"Non-goals per library" SVG row (ratified); r/01 `export_html`/`save_svg`; AVUI-TEST-035 goldens supersede; ratified from DESIGN 16 (2026-12-14) | AC-OBS (family) |
| AVUI-OBS-037 | [file 13, §14.4.6] | core-1.0 | Unit or property test (export golden equals displayed-text golden — what-I-see scope — in both runtimes) | D-34; Part 02 rank 24 / row 26; SER-014…018 atomic/audit/overwrite contract; WID-021 seam; ratified from DESIGN 16 (2026-12-14) | AC-OBS (family) |
| AVUI-OBS-038 | [file 13, §14.4.6] | core-1.0 | Unit or property test (grep-absence of pager code); Delivery-pipeline inspection (docs regeneration includes the runbook pattern); Specification review (register diff shows the entry) | D-34; Part 02 rank 25 / row 26; RUN-006 (Part 15, Done); r/01 `Pager` ABC; invariant 5 (no ambient execution); ratified from DESIGN 16 (2026-12-14) | AC-OBS (family) |
| AVUI-OBS-039 | [file 13, §14.4.6] | core-1.0 | API surface inspection (api_surface.json regeneration zero-drift; profile/allowlist diff); Unit or property test (inspector view-registry conformance; doctor run read-only on pipes) | D-34; DP-07; invariant 5/7; proposed AVUI-API-006; routing "Part 20" display-facing residue clause (Scope §2); ratified from DESIGN 16 (2026-12-14) | AC-OBS (family) |
| AVUI-OBS-040 | [file 13, §14.4.6] | core-1.0 | Unit or property test (cross-runtime byte-identity over every new corpus; C++ suite rows for each Python row); Specification review (declared-difference register diff) | D-34; invariant 10; `session.hpp:122` C++ seam evidence; AVUI-TEST-035 artifact pattern; ratified from DESIGN 16 (2026-12-14) | AC-OBS (family) |
| AVUI-MAINT-003 | [file 13, §14.4.5] | staged-1.0 | Packaging/install test in CI; CI matrix entry | retained item 141 | AC-GOV (audit artifact) |
| AVUI-REL-001 | [file 14, §15.1.1] | core-1.0 | Unit or property test (error-fixture corpus); API surface inspection | retained item 142; [SRC-A §27.1] | AC-RECOVERY (family) |
| AVUI-REL-002 | [file 14, §15.1.1] | core-1.0 | Unit or property test; Soak, fuzz, or failure-injection run (exception-injection corpus) | retained item 142; [SRC-A §27.1] | AC-SEC (AC-08) |
| AVUI-REL-003 | [file 14, §15.1.1] | core-1.0 | Unit or property test (boundary matrix); Headless golden display-list test (error-surface corpus) | retained item 143; [SRC-A §27.2] | AC-RECOVERY (family) |
| AVUI-REL-004 | [file 14, §15.1.1] | core-1.0 | Unit or property test (retry fixtures under fake clock); Acceptance scenario run (degraded-provider scenario) | retained item 143; [SRC-A §27.4] | AC-RECOVERY (family) |
| AVUI-REL-005 | [file 14, §15.1.1] | core-1.0 | Unit or property test (escalation liveness); Soak, fuzz, or failure-injection run | retained item 143; [SRC-A §27.2] | AC-SEC (AC-08) |
| AVUI-REL-006 | [file 14, §15.1.1] | core-1.0 | Pseudo-terminal test with a VT parser; Soak, fuzz, or failure-injection run (signal corpus) | retained items 143, 145; [SRC-A §27.2] | AC-SEC (AC-08) |
| AVUI-REL-007 | [file 14, §15.1.2] | core-1.0 | Schema validation test (error corpus); Unit or property test | retained item 144; [SRC-A §27.3] | AC-RECOVERY (family) |
| AVUI-REL-008 | [file 14, §15.1.2] | core-1.0 | Soak, fuzz, or failure-injection run (hostile-text and secret-injection corpus); Pseudo-terminal test with a VT parser | retained item 144; [SRC-A §27.7]; DS:SEC-011 | AC-SEC (AC-08) |
| AVUI-REL-009 | [file 14, §15.1.2] | core-1.0 | Headless golden display-list test (error-surface corpus); Specification review | retained item 144; [SRC-A §27.7] | AC-RECOVERY (family) |
| AVUI-REL-010 | [file 14, §15.1.2] | core-1.0 | Unit or property test (clipping fixtures); Headless golden display-list test | retained item 144; [SRC-A §27.6]; AVUI-REN-004 cross-reference | AC-RECOVERY (family) |
| AVUI-REL-011 | [file 14, §15.1.3] | core-1.0 | Pseudo-terminal test with a VT parser (exit-path matrix); Acceptance scenario run (crash/restore scenario) | retained item 145; [SRC-A §27.5]; DS:API-001, DS:API-002 | AC-RECOVERY (family) |
| AVUI-REL-012 | [file 14, §15.1.3] | core-1.0 | Pseudo-terminal test with a VT parser; Soak, fuzz, or failure-injection run | retained item 145; AVUI-RUN-004 cross-reference | AC-SEC (AC-08) |
| AVUI-REL-013 | [file 14, §15.1.3] | core-1.0 | Pseudo-terminal test with a VT parser (signal corpus); Specification review | retained item 145; [RAT §6] | AC-RECOVERY (family) |
| AVUI-REL-014 | [file 14, §15.1.3] | core-1.0 | Acceptance scenario run; Documented manual procedure | retained item 145; [SRC-A §27.5]; [SRC-B §18 R12] | AC-RECOVERY (family) |
| AVUI-REL-015 | [file 14, §15.1.3] | core-1.0 | Performance gate; Pseudo-terminal test with a VT parser | retained items 145, 151; [RAT §10] | AC-PERF (AC-18) |
| AVUI-REL-016 | [file 14, §15.1.3] | core-1.0 | Specification review; API surface inspection | D-34; retained item 13; DP-05; ratified from DESIGN 21 (2026-12-14) | AC-RECOVERY (family) |
| AVUI-REL-017 | [file 14, §15.1.3] | core-1.0 | Schema validation test (error corpus); Specification review | retained item 144; D-34; ratified from DESIGN 21 (2026-12-14) | AC-RECOVERY (family) |
| AVUI-REL-018 | [file 14, §15.1.3] | core-1.0 | Unit or property test (boundary matrix); Soak, fuzz, or failure-injection run | retained items 142–144; D-34; ratified from DESIGN 21 (2026-12-14) | AC-SEC (AC-08) |
| AVUI-REL-019 | [file 14, §15.1.3] | core-1.0 | Backend conformance suite; Acceptance scenario run | retained item 149; D-34; ratified from DESIGN 21 (2026-12-14) | AC-RECOVERY (family) |
| AVUI-REL-020 | [file 14, §15.1.3] | core-1.0 | Pseudo-terminal test with a VT parser (exit-path matrix); Soak, fuzz, or failure-injection run | retained item 145; D-34; ratified from DESIGN 21 (2026-12-14) | AC-SEC (AC-08) |
| AVUI-SEC-001 | [file 14, §15.2.1] | core-1.0 | Unit or property test (malicious-config corpus); Soak, fuzz, or failure-injection run (loader fuzz) | retained item 152; DS:SEC-002, DS:SEC-003; D-15 | AC-SEC (AC-08) |
| AVUI-SEC-002 | [file 14, §15.2.1] | core-1.0 | Acceptance scenario run (shell-gating matrix); Unit or property test | retained item 152; DS:SEC-004, DS:SEC-005; D-14; C-12 | AC-SEC (family) |
| AVUI-SEC-003 | [file 14, §15.2.1] | core-1.0 | Pseudo-terminal test with a VT parser (escape-injection corpus); Unit or property test | retained item 152; DS:SEC-007, DS:SEC-016 | AC-SEC (family) |
| AVUI-SEC-004 | [file 14, §15.2.1] | core-1.0 | Complexity or resource-bound analysis; Soak, fuzz, or failure-injection run (flood corpus) | retained item 152; DS:SEC-009 | AC-SEC (AC-08) |
| AVUI-SEC-005 | [file 14, §15.2.1] | core-1.0 | Unit or property test (path-traversal corpus); CI matrix entry (permission check) | retained item 152; [SRC-A §29.7]; DS:SEC-015; [RAT §8] | AC-SEC (family) |
| AVUI-SEC-006 | [file 14, §15.2.1] | core-1.0 | Soak, fuzz, or failure-injection run (secret-injection sweep across all sinks); Schema validation test | retained item 152; N-38; DS:SEC-014 | AC-SEC (AC-08) |
| AVUI-SEC-007 | [file 14, §15.2.1] | core-1.0 | Unit or property test (discovery corpus); Specification review | retained item 152; DS:SEC-013; retained items 133–134 | AC-SEC (family) |
| AVUI-SEC-008 | [file 14, §15.2.1] | core-1.0 | Specification review (dependency and code scan); Soak, fuzz, or failure-injection run (envelope fuzz) | retained item 152; DS:SEC-006; [SRC-A §29.9] | AC-SEC (AC-08) |
| AVUI-SEC-009 | [file 14, §15.2.1] | core-1.0 | Specification review | retained item 152; [SRC-B §14.2] | AC-SEC (family) |
| AVUI-SEC-010 | [file 14, §15.2.2] | core-1.0 | Profile conformance test (stance-by-capability corpus); Acceptance scenario run (stance matrix) | retained item 152; C-12; D-20; [RAT §4] | AC-SEC (family) |
| AVUI-SEC-011 | [file 14, §15.2.2] | core-1.0 | Acceptance scenario run (unknown-file posture); Threat-model or risk analysis | D-20; C-12 | AC-SEC (family) |
| AVUI-SEC-012 | [file 14, §15.2.2] | core-1.0 | Acceptance scenario run; Schema validation test (classification corpus) | C-12; D-20; DS:SEC-001 | AC-SEC (family) |
| AVUI-SEC-013 | [file 14, §15.2.2] | optional-capability | Profile conformance test; Protocol conformance test (MCP/AHP) | N-46; D-27; D-32; N-62 | AC-SEC (family) |
| AVUI-SEC-014 | [file 14, §15.2.3] | core-1.0 | Unit or property test (verdict corpus); Acceptance scenario run | N-36 | AC-SEC (family) |
| AVUI-SEC-015 | [file 14, §15.2.3] | core-1.0 | Acceptance scenario run (approval-flow scenario); Unit or property test | N-36; N-57; D-33 | AC-SEC (family) |
| AVUI-SEC-016 | [file 14, §15.2.3] | core-1.0 | Acceptance scenario run (audit-correlation scenario); Soak, fuzz, or failure-injection run | N-36; N-40; D-33 | AC-SEC (AC-08) |
| AVUI-SEC-017 | [file 14, §15.2.4] | core-1.0 | Unit or property test (hook failure corpus); Soak, fuzz, or failure-injection run | N-37; [RAT §4] | AC-SEC (AC-08) |
| AVUI-SEC-018 | [file 14, §15.2.4] | core-1.0 | Soak, fuzz, or failure-injection run (secret-injection sweep); Unit or property test (type-behavior corpus) | N-38 | AC-SEC (AC-08) |
| AVUI-SEC-019 | [file 14, §15.2.4] | core-1.0 | Acceptance scenario run (reveal-prompt scenario); Threat-model or risk analysis | N-38 | AC-SEC (family) |
| AVUI-SEC-020 | [file 14, §15.2.4] | staged-1.0 | Delivery-pipeline inspection (SBOM presence); Packaging/install test in CI | N-39; [SRC-A §32.4] | AC-SEC (family) |
| AVUI-SEC-021 | [file 14, §15.2.4] | staged-1.0 | Soak, fuzz, or failure-injection run (tamper corpus); Acceptance scenario run (CLI inspect) | N-40; D-33; [RAT §4] | AC-SEC (AC-08) |
| AVUI-SEC-022 | [file 14, §15.2.4] | core-1.0 | Specification review; Delivery-pipeline inspection | [SRC-A §32.4]; retained item 152 | AC-SEC (family) |
| AVUI-SEC-023 | [file 14, §15.2.5] | optional-capability | Threat-model or risk analysis; Protocol conformance test (MCP/AHP) | D-32; D-33; N-62; [RAT §4] | AC-SEC (family) |
| AVUI-SEC-024 | [file 14, §15.2.5] | optional-capability | Protocol conformance test (annotation-manipulation corpus); Threat-model or risk analysis | D-33; AVUI-MCP-008 cross-reference | AC-SEC (family) |
| AVUI-SEC-025 | [file 14, §15.2.5] | optional-capability | Acceptance scenario run (approval-flow scenario); Soak, fuzz, or failure-injection run (hostile-prompt corpus) | D-33; N-57 | AC-SEC (AC-08) |
| AVUI-SEC-026 | [file 14, §15.2.5] | core-1.0 | Profile conformance test; Protocol conformance test | D-34; retained item 152; D-32; D-33; N-36; ratified from DESIGN 21 (2026-12-14) | AC-SEC (family) |
| AVUI-SEC-027 | [file 14, §15.2.5] | core-1.0 | Soak, fuzz, or failure-injection run (hostile corpus); Traceability-matrix audit | D-34; retained item 152; N-40; D-33; ratified from DESIGN 21 (2026-12-14) | AC-SEC (AC-08) |
| AVUI-A11Y-001 | [file 14, §15.3.1] | core-1.0 | Acceptance scenario run (keyboard-only navigation corpus); Headless golden display-list test | retained item 147; [SRC-A §30.3] | AC-PORT (family) |
| AVUI-A11Y-002 | [file 14, §15.3.1] | core-1.0 | Headless golden display-list test (under `mono` capability profile); Documented manual procedure | retained item 147; [SRC-A §30.4]; AVUI-WID-008 cross-reference | AC-PORT (family) |
| AVUI-A11Y-003 | [file 14, §15.3.1] | core-1.0 | Headless golden display-list test (semantic-tree corpus); Conformance parity suite | retained item 147; [SRC-A §30.2]; N-34 | AC-PARITY (AC-20) |
| AVUI-A11Y-004 | [file 14, §15.3.1] | staged-1.0 | Protocol conformance test (tree.read corpus); Acceptance scenario run | retained item 147; N-47; [SRC-A §30.10] | AC-PORT (family) |
| AVUI-A11Y-005 | [file 14, §15.3.1] | staged-1.0 | Headless golden display-list test (modal corpus); Acceptance scenario run | retained item 147; retained item 88 | AC-PORT (family) |
| AVUI-A11Y-006 | [file 14, §15.3.1] | core-1.0 | Headless golden display-list test (reduced-motion corpus); Unit or property test | retained item 147; retained item 56; [SRC-A §30.5] | AC-PORT (family) |
| AVUI-A11Y-007 | [file 14, §15.3.1] | core-1.0 | Headless golden display-list test (under Table 15.17 profiles); CI matrix entry | retained item 147; retained item 80 | AC-PORT (family) |
| AVUI-I18N-001 | [file 14, §15.3.2] | core-1.0 | Unit or property test (catalog completeness sweep); API surface inspection | retained item 148; [SRC-A §30.6] | AC-PORT (family) |
| AVUI-I18N-002 | [file 14, §15.3.2] | core-1.0 | Specification review (string lint); Unit or property test | retained item 148; [SRC-A §30.6] | AC-PORT (family) |
| AVUI-I18N-003 | [file 14, §15.3.2] | optional-capability | API surface inspection; Unit or property test (fallback corpus) | retained item 148; D-22 | AC-PORT (family) |
| AVUI-I18N-004 | [file 14, §15.3.2] | core-1.0 | Backend conformance suite (`LC_ALL=C` entry); Acceptance scenario run | retained item 148; retained item 149; DS:THEME-020 | AC-PORT (family) |
| AVUI-PERF-001 | [file 14, §15.4.1] | core-1.0 | Performance gate (idle probe); Unit or property test (no-op tick) | retained item 151; [SRC-A §31.2]; [RAT §10] | AC-PERF (AC-18) |
| AVUI-PERF-002 | [file 14, §15.4.1] | core-1.0 | Complexity or resource-bound analysis; Performance gate (100,000-row corpus) | retained item 151; retained item 81; DS:PERF-002 | AC-PERF (AC-18) |
| AVUI-PERF-003 | [file 14, §15.4.1] | core-1.0 | Complexity or resource-bound analysis; Unit or property test | retained item 151; [SRC-A §31.3] | AC-PERF (family) |
| AVUI-PERF-004 | [file 14, §15.4.1] | core-1.0 | Performance gate; Acceptance scenario run (slow-handler scenario) | retained item 151; DS:PERF-001; [SRC-A §31.6] | AC-PERF (AC-18) |
| AVUI-PERF-005 | [file 14, §15.4.1] | core-1.0 | Performance gate; Delivery-pipeline inspection | retained item 151; [SRC-A §31.5] | AC-PERF (AC-18) |
| AVUI-PERF-006 | [file 14, §15.4.1] | core-1.0 | Performance gate; Traceability-matrix audit | [RAT §10]; retained item 151 | AC-PERF (AC-18) |
| AVUI-PERF-007 | [file 14, §15.4.1] | core-1.0 | Soak, fuzz, or failure-injection run (flood corpus); Complexity or resource-bound analysis | retained items 151, 13; [file 01, §2.1.2, Table 2.1 P-7] | AC-SEC (AC-08) |
| AVUI-PERF-008 | [file 14, §15.4.1] | core-1.0 | Performance gate; Pseudo-terminal test with a VT parser | retained items 145, 151; [RAT §10] | AC-PERF (AC-18) |
| AVUI-PORT-003 | [file 14, §15.4.2] | core-1.0 | Backend conformance suite; CI matrix entry (profile sweep) | retained item 149; [SRC-A §32.2] | AC-PORT (family) |
| AVUI-PORT-004 | [file 14, §15.4.2] | core-1.0 | Headless golden display-list test (under degraded profiles); Acceptance scenario run | retained item 149; [SRC-A §32.2] | AC-PORT (family) |
| AVUI-PORT-005 | [file 14, §15.4.2] | core-1.0 | Backend conformance suite (`TERM=dumb` entry); Acceptance scenario run (CLI acceptance scenarios) | retained items 30, 149; AVUI-PORT-002 cross-reference | AC-PORT (family) |
| AVUI-PORT-006 | [file 14, §15.4.2] | core-1.0 | CI matrix entry (`LC_ALL=C`); Unit or property test (width-invariant corpus) | retained item 149; DS:THEME-020 | AC-PORT (family) |
| AVUI-PORT-007 | [file 14, §15.4.2] | core-1.0 | Specification review; API surface inspection | D-23; [file 04, §5.3.2] cross-reference | AC-PORT (family) |
| AVUI-PORT-008 | [file 14, §15.4.2] | core-1.0 | Backend conformance suite; Build-matrix verification | retained item 149; [SRC-A §32.7] | AC-PORT (family) |
| AVUI-PORT-009 | [file 14, §15.4.2] | core-1.0 | Backend conformance suite (Windows); CI matrix entry | D-11; N-32; AVUI-PORT-001 cross-reference | AC-PORT (family) |
| AVUI-PORT-010 | [file 14, §15.4.2] | core-1.0 | Pseudo-terminal test with a VT parser (each ladder fallback exercised in budget); Specification review (ladder rows reviewed against §D19.1–D19.6) | D-34; Part 19 portability ladder discipline; BCK-015…020 same-change-set; ratified from DESIGN 19 (2026-12-14) | AC-PORT (family) |
| AVUI-PORT-011 | [file 14, §15.4.2] | core-1.0 | Backend conformance suite (per-tier contract matrix); CI matrix entry (Windows tiers) | D-34; Part 19 §D19.9; p/00 hybrid-proxy counter-example; ratified from DESIGN 19 (2026-12-14) | AC-PORT (family) |
| AVUI-PORT-012 | [file 14, §15.4.2] | core-1.0 | Pseudo-terminal test with a VT parser (stop/continue: cooked modes restored, renegotiated modes + full repaint on continue); Unit or property test (embedding profile inert; `suspend_for` handler no-op) | D-34; Part 19 §D19.8; t/08 SIGTSTP/SIGCONT pair; ratified from DESIGN 19 (2026-12-14) | AC-PORT (family) |
| AVUI-PORT-013 | [file 14, §15.4.2] | core-1.0 | Backend conformance suite (per-profile fixtures); Conformance parity suite (cross-runtime identical profiles for every fixture) | D-34; Part 19 profile DB (N-33); ratified from DESIGN 19 (2026-12-14) | AC-PORT (family) |
| AVUI-PORT-014 | [file 14, §15.4.2] | core-1.0 | Specification review (records present in Part 19 §D19.11 and the amended DESIGN/02 decision table); Traceability-matrix audit (no `inline`/`web` driver enum minted) | D-34; Part 19 §D19.11; AVUI-ARCH-008 adjacency; DESIGN/02 decision-table amend (same change set); ratified from DESIGN 19 (2026-12-14) | AC-PORT (family) |
| AVUI-TEST-001 | [file 14, §15.5.1] | core-1.0 | Headless golden display-list test; Specification review | retained items 4, 27, 150; DS:TEST-001 | AC-PARITY (family) |
| AVUI-TEST-002 | [file 14, §15.5.1] | core-1.0 | Delivery-pipeline inspection; CI matrix entry | retained item 150; DS:TEST-011 | AC-PARITY (family) |
| AVUI-TEST-003 | [file 14, §15.5.1] | core-1.0 | Unit or property test | retained item 150; [SRC-B §13.2] | AC-PARITY (family) |
| AVUI-TEST-004 | [file 14, §15.5.1] | core-1.0 | Backend conformance suite; Traceability-matrix audit | retained item 150; [SRC-A §32.5] | AC-PARITY (family) |
| AVUI-TEST-005 | [file 14, §15.5.1] | core-1.0 | Pseudo-terminal test with a VT parser | retained items 145, 150; DS:TEST-002 | AC-PARITY (family) |
| AVUI-TEST-006 | [file 14, §15.5.1] | core-1.0 | Soak, fuzz, or failure-injection run | retained item 150; [SRC-B §13.4] | AC-SEC (AC-08) |
| AVUI-TEST-007 | [file 14, §15.5.1] | core-1.0 | Soak, fuzz, or failure-injection run | retained item 150; DS:TEST-020 | AC-SEC (AC-08) |
| AVUI-TEST-008 | [file 14, §15.5.1] | core-1.0 | Soak, fuzz, or failure-injection run | retained items 143, 145, 150 | AC-SEC (AC-08) |
| AVUI-TEST-009 | [file 14, §15.5.1] | core-1.0 | Delivery-pipeline inspection; Traceability-matrix audit | retained items 150, 153 | AC-PARITY (family) |
| AVUI-TEST-019 | [file 14, §15.5.1] | core-1.0 | Delivery-pipeline inspection; Schema validation test (gate corpus) | retained item 150; [SRC-A §33]; [SRC-B §13] | AC-PARITY (family) |
| AVUI-TEST-010 | [file 14, §15.5.2] | core-1.0 | Backend conformance suite (degradation sweep); Delivery-pipeline inspection | retained items 149, 150; DS:TEST-030 | AC-PARITY (family) |
| AVUI-TEST-011 | [file 14, §15.5.2] | core-1.0 | Build-matrix verification | retained items 149, 150; D-11 | AC-PARITY (family) |
| AVUI-TEST-012 | [file 14, §15.5.2] | core-1.0 | Conformance parity suite; Traceability-matrix audit | N-07; D-34; N-61 | AC-PARITY (AC-20) |
| AVUI-TEST-013 | [file 14, §15.5.2] | core-1.0 | Delivery-pipeline inspection; Specification review | N-07; C-01 | AC-PARITY (family) |
| AVUI-TEST-014 | [file 14, §15.5.3] | core-1.0 | Traceability-matrix audit | retained item 153 | AC-PARITY (family) |
| AVUI-TEST-015 | [file 14, §15.5.3] | core-1.0 | Specification review (at change time); Traceability-matrix audit | retained item 153 | AC-PARITY (family) |
| AVUI-TEST-016 | [file 14, §15.5.3] | core-1.0 | Specification review | retained item 153; [file 16, §17.5.2] cross-reference | AC-PARITY (family) |
| AVUI-TEST-017 | [file 14, §15.5.4] | core-1.0 | Threat-model or risk analysis; Delivery-pipeline inspection | retained item 153; [SRC-B §18] | AC-SEC (family) |
| AVUI-TEST-018 | [file 14, §15.5.4] | core-1.0 | Traceability-matrix audit; Specification review | retained item 153 | AC-PARITY (family) |
| AVUI-TEST-020 | [file 15, §16.1.1] | core-1.0 | Traceability-matrix audit; Schema validation test (matrix schema check) | retained item 153; [SRC-B §13.6] | AC-GOV (audit artifact) |
| AVUI-TEST-021 | [file 15, §16.1.1] | core-1.0 | Traceability-matrix audit | retained item 153 | AC-GOV (audit artifact) |
| AVUI-TEST-022 | [file 15, §16.1.1] | core-1.0 | Schema validation test (matrix schema check); Specification review | retained item 153 | AC-GOV (audit artifact) |
| AVUI-TEST-023 | [file 15, §16.1.1] | core-1.0 | Traceability-matrix audit | retained item 153; [SRC-B §13.6]; [SRC-A §36] | AC-GOV (audit artifact) |
| AVUI-TEST-024 | [file 15, §16.1.1] | core-1.0 | Specification review; Traceability-matrix audit | retained item 153 | AC-GOV (audit artifact) |
| AVUI-TEST-025 | [file 15, §16.1.1] | staged-1.0 | Delivery-pipeline inspection | retained item 153; [SRC-B §13.6] | AC-GOV (audit artifact) |
| AVUI-TEST-026 | [file 15, §16.1.2] | core-1.0 | Traceability-matrix audit; Delivery-pipeline inspection | D-34; retained items 150, 153 | AC-PARITY (AC-20) |
| AVUI-TEST-027 | [file 15, §16.1.2] | core-1.0 | Profile conformance test | D-34; [RAT §2] | AC-PARITY (AC-20) |
| AVUI-TEST-028 | [file 15, §16.1.2] | core-1.0 | Specification review | [RAT §2]; retained item 153 | AC-GOV (audit artifact) |
| AVUI-TEST-029 | [file 15, §16.2.1] | core-1.0 | Acceptance scenario run; CI matrix entry | retained item 150; [SRC-B §13.1] | All families (catalog-wide) |
| AVUI-TEST-030 | [file 15, §16.2.1] | core-1.0 | Pseudo-terminal test with a VT parser; Acceptance scenario run | retained item 145; [SRC-B §13.6] | AC-01 |
| AVUI-TEST-031 | [file 15, §16.2.1] | core-1.0 | Headless golden display-list test | retained item 150; D-34; [SRC-B §13.1] | AC-02 |
| AVUI-TEST-032 | [file 15, §16.2.1] | core-1.0 | Schema validation test | retained items 150, 153 | All families (catalog-wide) |
| AVUI-TEST-033 | [file 15, §16.2.1] | core-1.0 | Specification review | retained item 153 | AC-GOV (audit artifact) |
| AVUI-TEST-034 | [file 15, §16.2.1] | staged-1.0 | Delivery-pipeline inspection | retained item 150 | AC-GOV (audit artifact) |
| AVUI-TEST-035 | [file 15, §16.2.2] | core-1.0 | Conformance parity suite; Traceability-matrix audit | D-34; C-01 | AC-20 |
| AVUI-TEST-036 | [file 15, §16.2.2] | core-1.0 | Conformance parity suite | D-34 | AC-20 |
| AVUI-TEST-037 | [file 15, §16.2.2] | core-1.0 | Conformance parity suite; CI matrix entry | D-34; retained item 150 | AC-20 |
| AVUI-TEST-038 | [file 15, §16.2.3] | core-1.0 | Performance gate; Specification review | [RAT §10]; retained item 151 | AC-18 |
| AVUI-TEST-039 | [file 15, §16.2.3] | core-1.0 | Performance gate | retained item 151; [RAT §10] | AC-18 |
| AVUI-TEST-040 | [file 15, §16.2.3] | core-1.0 | Specification review | [RAT §10]; [SRC-B §4.6] | AC-18 |
| AVUI-TEST-041 | [file 15, §16.2.4] | core-1.0 | API surface inspection; Unit or property test; Specification review | retained item 150; 02/33; t/14 §2; AVUI-PY-030 ●; D-34; AVUI-API-003/006; ratified from DESIGN 18 (2026-12-14) | AC-PARITY (family) |
| AVUI-TEST-042 | [file 15, §16.2.4] | core-1.0 | Unit or property test; Headless golden display-list test; Specification review | D-34; 02/33; t/14 §1.3, §1.5; retained item 150; DP-06; D-05; ratified from DESIGN 18 (2026-12-14) | AC-PARITY (family) |
| AVUI-TEST-043 | [file 15, §16.2.4] | core-1.0 | Unit or property test; Specification review | D-34; 02/33; t/14 §1.4; AVUI-RUN-007…016 ●; retained item 150; invariant 6; pre-landed at agent-101 (commit 50a57f9); ratified from DESIGN 18 (2026-12-14) | AC-PARITY (family) |
| AVUI-TEST-044 | [file 15, §16.2.4] | core-1.0 | Unit or property test; Schema validation test (matrix schema check); Specification review | D-34; 02/33; t/14 §2; AVUI-TEST-035 ●; D-05; N-07 (shared corpus); ratified from DESIGN 18 (2026-12-14) | AC-PARITY (family) |
| AVUI-TEST-045 | [file 15, §16.2.4] | core-1.0 | Unit or property test; Specification review | D-34; 02/33; t/01 §6.4; AVUI-RUN-007…016 ●; spec 13:181; invariant 6; ratified from DESIGN 18 (2026-12-14) | AC-PARITY (family) |
| AVUI-TEST-046 | [file 15, §16.2.4] | core-1.0 | Headless golden display-list test; Delivery-pipeline inspection; Specification review | retained items 4, 27; 02/34; r/00 §5 (direct harness read); t/14 §3; AVUI-TEST-012/013 ●; C-01; N-07; D-34; ratified from DESIGN 18 (2026-12-14) | AC-PARITY (family) |
| AVUI-TEST-047 | [file 15, §16.2.4] | core-1.0 | Headless golden display-list test; Traceability-matrix audit | D-34; AVUI-TEST-002 ● (local form); ADR-0012; t/14 §3; retained items 4, 27; 02/34; ratified from DESIGN 18 (2026-12-14) | AC-PARITY (family) |
| AVUI-TEST-048 | [file 15, §16.2.4] | core-1.0 | Pseudo-terminal test with a VT parser; Headless golden display-list test; Schema validation test (matrix schema check) | D-34; retained item 145; AVUI-TEST-001 ●; AVUI-TEST-005 ●; NEXT wairu-python-profile.md; 02/34; DESIGN 01 non-goals register; ratified from DESIGN 18 (2026-12-14) | AC-PARITY (family) |
| AVUI-TEST-049 | [file 15, §16.2.4] | core-1.0 | Specification review; Threat-model or risk analysis; Acceptance scenario run (headless, replayable; includes CLI acceptance scenarios) | D-34; 02/35; t/14 §5, §7.3; DESIGN 01 non-goals register (AVUI-DOC-018); AVUI-OBS-011…014 ◐; retained item 153; invariant 5; ratified from DESIGN 18 (2026-12-14) | AC-SEC (family) |
| AVUI-TEST-050 | [file 15, §16.2.4] | core-1.0 | Performance gate; Profile conformance test | D-34; retained item 151; AVUI-PERF-001…008 ●; ADR-0010/0011; 02/20; [RAT §10]; ratified from DESIGN 18 (2026-12-14) | AC-PERF (AC-18) |
| AVUI-TEST-051 | [file 15, §16.2.4] | core-1.0 | Soak, fuzz, or failure-injection run; Traceability-matrix audit | D-34; AVUI-TEST-006/008 ●; retained item 150; 02/19; [SRC-B §13.4]; ratified from DESIGN 18 (2026-12-14) | AC-SEC (AC-08) |
| AVUI-TEST-052 | [file 15, §16.2.4] | core-1.0 | Soak, fuzz, or failure-injection run; Performance gate | D-34; AVUI-DAT-027 ●; AC-11 ●; AVUI-TEST-007 ●; ADR-0011; retained item 151; [SRC-B §13.4]; ratified from DESIGN 18 (2026-12-14) | AC-SEC (AC-08) |
| AVUI-TEST-053 | [file 15, §16.2.4] | core-1.0 | Traceability-matrix audit; Delivery-pipeline inspection | retained item 153; AVUI-DOC-001…011 ◐; AVUI-TEST-025 ●; [SRC-B §13.6]; D-34; ratified from DESIGN 18 (2026-12-14) | AC-PARITY (family) |
| AVUI-TEST-054 | [file 15, §16.2.4] | core-1.0 | Soak, fuzz, or failure-injection run; Traceability-matrix audit | D-34; AVUI-TEST-006/008 ●; retained items 150, 153; 02/19; [SRC-B §13.4]; ratified from DESIGN 18 (2026-12-14) | AC-SEC (AC-08) |
| AVUI-TEST-055 | [file 15, §16.2.4] | core-1.0 | Specification review; Traceability-matrix audit; Delivery-pipeline inspection | D-34; retained item 153; AVUI-DOC-019; ADR-0012; [SRC-B §13.6]; DESIGN 01 §Acceptance (12-row bar); ratified from DESIGN 18 (2026-12-14) | AC-PARITY (family) |
| AVUI-TEST-056 | [file 15, §16.2.4] | core-1.0 | Schema validation test (matrix schema check); Acceptance scenario run (headless, replayable; includes CLI acceptance scenarios) | D-34; AVUI-TEST-029/032-034 ●; retained item 153; spec 15 §16.2.1; C-01; [SRC-B §13.6]; ratified from DESIGN 18 (2026-12-14) | AC-PARITY (family) |
| AVUI-TEST-057 | [file 15, §16.2.4] | core-1.0 | Conformance parity suite; Schema validation test (matrix schema check) | AVUI-TEST-012/036 ●; D-34; N-07 (shared corpus); AC13-WD-1; [RAT §2]; ratified from DESIGN 18 (2026-12-14) | AC-PARITY (AC-20) |
| AVUI-TEST-058 | [file 15, §16.2.4] | core-1.0 | API surface inspection; Delivery-pipeline inspection | AVUI-API-006; AVUI-PY-030 ●; retained item 153; DP-07; D-34; ratified from DESIGN 18 (2026-12-14) | AC-PARITY (family) |
| AVUI-TEST-059 | [file 15, §16.2.4] | core-1.0 | Delivery-pipeline inspection; Specification review | D-34; AVUI-TEST-019 ●; AVUI-TEST-035 ●; retained item 150; invariant 6; t/01 §7.4 (counter-example); ratified from DESIGN 18 (2026-12-14) | AC-PARITY (family) |
| AVUI-MAINT-016 | [file 15, §16.3.1] | staged-1.0 | Traceability-matrix audit | [SRC-C §1.2]; [SRC-B §17] | AC-GOV (audit artifact) |
| AVUI-MAINT-017 | [file 15, §16.3.1] | staged-1.0 | Documented manual procedure | [SRC-B §17] | AC-GOV (audit artifact) |
| AVUI-MAINT-018 | [file 15, §16.3.1] | staged-1.0 | Specification review | retained item 153 | AC-GOV (audit artifact) |
| AVUI-MAINT-019 | [file 15, §16.3.1] | staged-1.0 | Traceability-matrix audit | [SRC-B §17] | AC-GOV (audit artifact) |
| AVUI-MAINT-020 | [file 15, §16.3.1] | core-1.0 | Acceptance scenario run; Delivery-pipeline inspection | retained items 150, 153 | AC-GOV (audit artifact) |
| AVUI-DOC-012 | [file 15, §16.4.1] | staged-1.0 | Packaging/install test in CI | N-45; retained item 141 | AC-GOV (audit artifact) |
| AVUI-DOC-013 | [file 15, §16.4.1] | staged-1.0 | Specification review | N-45; retained item 141 | AC-GOV (audit artifact) |
| AVUI-DOC-014 | [file 15, §16.4.1] | staged-1.0 | Specification review | retained item 141; [SRC-B §13.6] | AC-GOV (audit artifact) |
| AVUI-DOC-015 | [file 15, §16.4.1] | staged-1.0 | API surface inspection; Delivery-pipeline inspection | retained item 141 | AC-GOV (audit artifact) |
| AVUI-MAINT-021 | [file 15, §16.5.1] | staged-1.0 | Specification review; Acceptance scenario run (AC-21) | retained item 128; [SRC-A §39.1] | AC-21 |
| AVUI-MAINT-022 | [file 15, §16.5.1] | staged-1.0 | Acceptance scenario run (AC-21); Schema validation test | retained item 128; [SRC-A §39.4] | AC-21 |
| AVUI-MAINT-023 | [file 15, §16.5.1] | core-1.0 | Acceptance scenario run (AC-21) | D-14; C-12; [SRC-A §39.4] | AC-21 |
| AVUI-MAINT-024 | [file 15, §16.5.1] | core-1.0 | Acceptance scenario run (AC-21) | retained item 152; [SRC-A §39.4] | AC-21 |
| AVUI-MAINT-025 | [file 15, §16.5.1] | optional-capability | Specification review | retained item 128; [SRC-A §39.5] | AC-GOV (audit artifact) |
| AVUI-MAINT-026 | [file 15, §16.5.1] | core-1.0 | Specification review; Acceptance scenario run (AC-21) | retained item 152; [SRC-A §39.1]; C-02; C-03; C-07 | AC-21 |
| AVUI-MAINT-027 | [file 15, §16.5.1] | staged-1.0 | Acceptance scenario run (AC-21) | [SRC-A §39.6] | AC-21 |
| AVUI-MAINT-028 | [file 15, §16.5.1] | staged-1.0 | Documented manual procedure | D-25; D-26; [RAT §12] | AC-GOV (audit artifact) |

#### 16.1.2 Definition of done per requirement class

A requirement is *done* when three kinds of evidence exist and agree: implementation evidence (the obligation is realized in both language implementations, or its absence is declared in the machine-readable capability profile of the affected implementation, per D-34 and [RAT §2]); verification evidence (the verification method named in the row has produced a passing artifact recorded in Table 16.3); and documentation evidence (the user-facing and API documentation that covers the obligation is current). Table 16.4 instantiates this rule as a checklist per requirement class. The checklist is executed per release candidate; a `core-1.0` or `staged-1.0` row failing any applicable item blocks the release (AVUI-TEST-026).

**Table 16.4 — Definition-of-done checklist by requirement class**

| Requirement class (areas) | Implementation evidence | Verification evidence | Documentation evidence |
|---|---|---|---|
| Core runtime and rendering (`ARCH`, `RUN`, `DOM`, `STA`, `REN`, `TXT`, `LAY`) | Implemented in AVUI/C++ and AVUI/Python behind the same language-neutral contract | Property/unit tests plus AC-02 golden display lists pass in both implementations; stage instrumentation present | Concepts chapter and API reference current |
| Backends and portability (`BCK`, `PORT`, `A11Y`, `I18N`) | Each shipped backend realizes the normalized behavior contract; deviations declared as capability differences | Backend conformance suite and pseudo-terminal suite pass on every CI matrix entry of [file 14, Table 15.21]; AC-10 profile sweep green | Portability matrix and tiering notes current |
| Widgets, focus, events, styling (`WID`, `FOC`, `EVT`, `CMD`, `STY`) | Widget contract checklist of [file 05] satisfied per type in both languages | Widget golden corpus across capability profiles; AC-05 input/focus scenario green | Widget reference entry with states, properties, events, and example |
| Data, providers, configuration (`DAT`, `CFG`) | Provider FSM, backpressure chain, and binding engine implemented; command sources argv-default | AC-04, AC-07, AC-11 green; fuzz corpus on parsers/config loader clean | Provider authoring guide and schema reference current |
| Declarative schema and CLI (`CFG`, `CLI`) | Ratified command set of [RAT §9] present in both realizations | AC-06 and AC-19 green; `--format json` outputs validate against published schemas | CLI reference and schema reference current, with examples |
| Tags and selection (`TAG`) | Tag algebra, live index, selection sets, and group operations implemented | AC-09 green; selector truth tables shared across style/event/query surfaces | Tag/query chapter examples runnable |
| Agent/REPL profile (`AGT`) | Profile widgets built from ordinary widgets/providers; no framework fork | AC-12 green; profile conformance test passes | Agent-harness tutorial and approval-flow guide current |
| Control plane and protocol adapters (`CTL`, `MCP`, `AHP`) | Control plane realized identically in both languages; adapters declared in capability profile (optional-capability) | AC-13/AC-14 protocol conformance suites pass when enabled; parity corpus clean | Protocol adapter guides, capability grant matrix, and audit field reference current |
| Language realizations and bindings (`API`, `ABI`, `CPP`, `PY`) | Public API classification applied; C ABI stable surface frozen for the major version | AC-16 ABI/binding smoke matrix and AC-22 Python gates pass; packaging/install tests green in CI | API reference generated from shipped surface; binding guides current |
| Persistence, plugins, observability (`SER`, `PLG`, `OBS`) | Snapshot/export/record-replay and registries/DI implemented with declared bounds | AC-15, AC-17 green; soak assertions (RSS, fds, zombies) hold | Persistence/plugin author guides and operator observability guide current |
| Security, reliability, performance (`SEC`, `REL`, `PERF`) | Trust-profile permission matrix and resource limits enforced; invalidation-driven runtime | AC-01, AC-08, AC-18 green; redaction sweeps and threat-model review current | Security-posture document and performance baseline page current |
| Governance (`DOC`, `MAINT`, `TEST`) | Process artifacts exist (ADR log, registers, release journal) | Traceability-matrix audit and specification review pass; this checklist executed | Document-control blocks current in all 17 files |

**Table 16.5 — Normative requirements: definition of done**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-TEST-026 | Every `core-1.0` and `staged-1.0` requirement MUST satisfy the definition-of-done checklist of Table 16.4 for its requirement class before stable 1.0: implemented in both language realizations or declared absent in the machine-readable capability profile, its conformance verification present and passing in CI, and its documentation updated. | Traceability-matrix audit; Delivery-pipeline inspection | core-1.0 | D-34; retained items 150, 153 |
| AVUI-TEST-027 | Every `optional-capability` requirement MUST be verified in every build and capability profile that enables the capability, and the capability profile MUST list optional requirements declared unimplemented so that absence is machine-distinguishable from failure. | Profile conformance test | core-1.0 | D-34; [RAT §2] |
| AVUI-TEST-028 | A `deferred` requirement MUST NOT accumulate a partial implementation without an ADR that changes its release applicability, per [file 00, §1.2.3]; deferred design boundaries MUST be re-confirmed at each roadmap phase gate from phase 7 onward. | Specification review | core-1.0 | [RAT §2]; retained item 153 |

### 16.2 Acceptance Scenarios

#### 16.2.1 The acceptance scenario catalog

Acceptance scenarios are the integration-level verification layer between the unit/property suites of [file 14, §15.5] and release qualification. Every scenario is **headless and replayable**: it runs against the headless backend with recorded inputs and deterministic virtual time, so a scenario produces identical observable outcomes on every run and in both implementations, and it can be recorded once and replayed by `avui replay` for diagnosis (AVUI-TEST-029). Observable outcomes are golden display lists, machine-readable state assertions, or structured JSON result records — never screenshots or human judgment. Each scenario emits a JSON result record naming the scenario ID, the requirement IDs it evidences, the environment or terminal profile, and pass/fail with diffs on failure (AVUI-TEST-032); these records are what the traceability matrix's artifact column points at.

Scenarios are organized into **families** so that requirements which share a verification home can map to the family rather than to a single scenario (mapping rule, §16.1.1). Table 16.6 is the family registry; Table 16.7 is the catalog. The catalog covers every area the outline requires — rendering golden diffs, provider lifecycle, configuration validation, tag group operations, the agent approval flow, MCP/AHP conformance, and crash/restore behavior — plus the portability, security, performance, persistence, observability, parity, and migration coverage that files 03–14 reference by scenario ID. Scenario IDs cited by earlier chapters (AC-01, AC-03, AC-04, AC-05, AC-07, AC-08, AC-10, AC-11) keep exactly the semantics those chapters assumed.

**Table 16.6 — Acceptance scenario family registry**

| Family | Scope | Scenario IDs | Primary owning chapters |
|---|---|---|---|
| AC-RENDER | Deterministic rendering and golden display lists | AC-02 | 04, 05 |
| AC-LAYOUT | Geometry, resize, too-small handling | AC-03 | 04 |
| AC-INPUT | Focus, keyboard/pointer activation, emergency bindings | AC-05 | 04 |
| AC-CONFIG | Declarative validation, trust postures, CLI acceptance | AC-06, AC-19 | 06, 07 |
| AC-DATA | Provider lifecycle, freshness, model operations | AC-04, AC-07 | 06 |
| AC-TAGS | Tag algebra, selection sets, group operations | AC-09 | 08 |
| AC-AGENT | Agent profile, approval flow, cancellation | AC-12 | 09, 10 |
| AC-MCP | MCP adapter conformance | AC-13 | 10 |
| AC-AHP | AHP adapter conformance | AC-14 | 10 |
| AC-CPP | C ABI conformance and binding smoke | AC-16 | 11 |
| AC-PY | Python realization gates | AC-22 | 12 |
| AC-PERSIST | Snapshots, crash/restore, migration fixtures | AC-15, AC-21 | 13, 15 |
| AC-OBS | Record/replay, audit, telemetry determinism | AC-17 | 13 |
| AC-SEC | Hostile inputs, redaction, resource bounds | AC-08 | 06, 14 |
| AC-PERF | Flood/backpressure, soak, performance gates | AC-11, AC-18 | 06, 14, 15 |
| AC-PORT | Capability degradation and platform tiers | AC-10 | 04, 14 |
| AC-RECOVERY | Startup ordering, exit paths, terminal restoration | AC-01 | 03, 14 |
| AC-PARITY | Cross-language conformance parity | AC-20 | 10, 11, 12, 15 |
| AC-GOV | Governance audits (no headless scenario; audit artifacts only) | — | 00, 15 |

**Table 16.7 — Acceptance scenario catalog (headless, replayable)**

| Scenario | Family | Purpose and coverage | Fixture and inputs | Expected observable outcomes |
|---|---|---|---|---|
| AC-01 | AC-RECOVERY | Startup ordering and terminal restoration across the full exit-path matrix (AVUI-TEST-030) | Headless/PTY harness with scripted exit triggers: normal quit, cancellation chord, injected unhandled exception, `SIGTERM`, `SIGHUP`, worker crash, `kill -9` of a worker, partial backend-initialization failure | Restoration sequence observed on every path per [file 03, §4.3] and [file 14, §15.1.3]; diagnostics emitted only after restoration; no leaked child processes; per-path JSON result |
| AC-02 | AC-RENDER | Rendering golden-diff determinism (AVUI-TEST-031) | Corpus of widget compositions × capability profiles with recorded frame inputs | Display lists byte-identical to committed goldens in both implementations; paint-twice-identical; state digests match |
| AC-03 | AC-LAYOUT | Resize-storm coalescing and too-small geometry | Recorded PTY resize-event storm; sizes driven below `layout.min_size` (default 20×5) and back | Debounced settle per AVUI-BCK-011; full correct frame after geometry-epoch bump; centered too-small message with input and quit still routed per AVUI-LAY-007; recovery frame correct |
| AC-04 | AC-DATA | Provider lifecycle and freshness presentation | Scripted providers: normal, slow, stale, degraded, error, recovering, flooding, crashing | FSM transitions match [file 06]; four-state freshness mapping visible and semantically distinct under the mono profile per AVUI-DAT-038; last-good data retained |
| AC-05 | AC-INPUT | Focus, activation convergence, emergency bindings | Recorded key/pointer streams over the focus corpus, including a misbehaving-widget fixture | Exactly one focus target per scope; deterministic relocation per AVUI-FOC-004; modal trapping per AVUI-FOC-005; pointer click focuses before activation; exactly one activation per interaction per AVUI-EVT-012; emergency bindings fire per AVUI-EVT-009 |
| AC-06 | AC-CONFIG | Configuration validation and trust postures | Corpus of valid and invalid `avui.app/v1` documents; unknown-origin, group-writable, and non-owner-writable files; posture transitions restricted → trusted | Typed diagnostics with location and code; unknown files load inspect-only per D-20; posture rules of [file 07] and C-12 enforced; no execution in inspect-only |
| AC-07 | AC-DATA | Model operations and selection stability | Keyed list/table/tree fixtures under replace, upsert-merge, sort, and filter streams | Selection, cursor, and scroll anchors survive by stable key per AVUI-DAT-031; export contains declared opt-in fields only |
| AC-08 | AC-SEC | Hostile manifest and hostile output | Manifests declaring `shell: true`, path-traversal includes, oversized inputs; provider output with ANSI/OSC and secret-shaped values | `shell: true` warning/rejection per AVUI-CFG-002; bounded-resource typed errors; OSC stripped always; redaction in logs, errors, and inspector per [file 14] |
| AC-09 | AC-TAGS | Tag algebra and group operations | Tagged tree with namespaces and provenance; query corpus including `*@prod,!deprecated`; live and frozen selection sets | Deterministic document-order results per AVUI-DOM-008; group operation matrix semantics of [file 08, §9.5] including per-target validation, dangling-member skip, and focus-first-eligible |
| AC-10 | AC-PORT | Capability degradation sweep | Profile sweep: truecolor, 256, 16, 8, mono, ASCII/`LC_ALL=C`, `TERM=dumb`; `NO_COLOR`/`CLICOLOR_FORCE` combinations | Color ladder per AVUI-STY-004; every state distinguishable without color per AVUI-STY-005 and AVUI-A11Y-007; `TERM=dumb` refuses interactive mode or renders once per AVUI-PORT-005 |
| AC-11 | AC-PERF | Provider flood, backpressure, and soak | 500 MiB firehose fixture plus sustained multi-provider load over the soak window | Lane batch caps hold per AVUI-RUN-039; input and quit responsive; drops visible and counted per AVUI-DAT-027; RSS ceiling, fd stability, no zombies per AVUI-TEST-007; graceful shutdown ≤2 s |
| AC-12 | AC-AGENT | Agent approval flow end to end | Agent-harness fixture issuing destructive/high-risk tool calls with scripted approve, deny, and timeout | Approval overlay lifecycle per [file 09, §10.3.1]; deny and timeout block execution; audit records correlated per [file 10, §11.7.3] with policy redaction; cancellation chord policy per [RAT §6] |
| AC-13 | AC-MCP | MCP adapter conformance (baseline MCP 2026-07-28 [RAT §3]) | JSON-RPC 2.0 conformance corpus over stdio and Streamable HTTP; `server/discover`; capability negotiation fixtures | Operations map onto the control plane per D-28; inspect-only default per D-32; scoped grants enforced; per-request protocol metadata correct; no reliance on removed session-handshake behavior |
| AC-14 | AC-AHP | AHP adapter conformance (baseline AHP 0.8.0 [RAT §3]) | SemVer negotiation corpus; channel snapshot followed by ordered action envelopes; reducer-purity checks; unstable-channel fixtures | Host-authoritative immutable channel state; write-ahead client actions with origin reconciliation; capability checks and graceful degradation per [file 10, §11.5] |
| AC-15 | AC-PERSIST | Crash/restore and snapshot resume | Crash fixtures at scripted lifecycle points; stale, corrupt, and tampered snapshot files; schema-version migration chains | Two-phase restore per [file 13]; stale-ID policy applied; original snapshot preserved on migration failure; atomic write and backup mechanics verified; sensitivity classes honored |
| AC-16 | AC-CPP | ABI conformance and binding smoke matrix | C ABI conformance corpus; C, Rust, Go (cgo and pure-Go host), C#, Swift smoke applications; `avui-host` out-of-process session | Opaque-handle ownership and destroy rules hold; structured error objects per [RAT §7]; no C++ exceptions or STL ownership across the ABI; versioned structs honored |
| AC-17 | AC-OBS | Record/replay and audit determinism | Recorded application streams and protocol traffic ([file 13]; [file 10, §11.8.2]); time-travel buffer fixtures | Replay reproduces display lists and state digests; audit-log digest chain verifies; retention bounds enforced; secrets absent by default |
| AC-18 | AC-PERF | Performance gate run | Table 15.15 workloads executed in the Table 16.10 environments | Every gated ceiling met; p50/p95 published with environment IDs and commit per AVUI-TEST-039; regressions fail or flag CI per AVUI-PERF-005 |
| AC-19 | AC-CONFIG | CLI acceptance suite | Scripted invocations of the ratified command set [RAT §9]: `run`, `validate`/`check`, `config normalize`, `config migrate`, `inspect`, `explain-layout`, `doctor`, `record`, `replay`, `version`, `schema` | Exit codes and `--format json` outputs validate against the published schemas; unknown-file posture per D-20; doctor diagnostics actionable |
| AC-20 | AC-PARITY | Cross-language parity run | Shared conformance corpus (goldens, event/command names, config/snapshot schemas, control-plane schemas, capability IDs, error codes) executed in both implementations | Identical pass sets; differences present only as declared capability-profile entries per AVUI-TEST-035 and AVUI-TEST-036 |
| AC-21 | AC-PERSIST | Migration fixture run | Legacy AVUI and AVUI2 fixtures: both YAML dialects, legacy tag operations, unsafe-pattern samples | Table 16.16 mapping applied; source dialect identified; migration report with confidence ratings and manual actions per AVUI-MAINT-022; shell commands quarantined per AVUI-MAINT-023; validation set of AVUI-MAINT-027 executed |
| AC-22 | AC-PY | Python realization gates | Packaging, typing, and extras fixtures for AVUI/Python | Strict typing gate clean per [file 14, §15.5.1]; extras import cleanly; asyncio-native and sync-wrapper smoke parity; no stdout/stderr writes in raw/alternate-screen mode per retained item 140 |

**Table 16.8 — Normative requirements: acceptance scenarios**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-TEST-029 | Every scenario of Table 16.7 MUST be implemented as a headless, replayable scenario with recorded inputs, deterministic virtual time, and golden display-list or machine-readable outputs, and MUST run unattended in CI for both language realizations. | Acceptance scenario run; CI matrix entry | core-1.0 | retained item 150; [SRC-B §13.1] |
| AVUI-TEST-030 | Scenario AC-01 MUST exercise the full exit-path matrix — normal exit, cancellation chord, unhandled exception, `SIGTERM`, `SIGHUP`, worker crash, `kill -9` of a worker, and partial backend-initialization failure — asserting complete terminal restoration on every path. | Pseudo-terminal test with a VT parser; Acceptance scenario run | core-1.0 | retained item 145; [SRC-B §13.6] |
| AVUI-TEST-031 | Scenario AC-02 golden display lists MUST be byte-stable across repeated runs and across implementations within a declared capability profile, and MUST be shared corpus artifacts per [file 14, §15.5.2]. | Headless golden display-list test | core-1.0 | retained item 150; D-34; [SRC-B §13.1] |
| AVUI-TEST-032 | Every scenario run MUST emit a machine-readable (JSON) result record naming the scenario ID, the requirement IDs it evidences, the environment or profile, and pass/fail with diffs on failure; results MUST be recorded against requirement IDs in the traceability matrix. | Schema validation test | core-1.0 | retained items 150, 153 |
| AVUI-TEST-033 | A new acceptance scenario introduced by any chapter MUST be registered in the Table 16.7 catalog — with family, fixture, steps, and expected observable outcomes — in the same change set as the requirement rows that cite it. | Specification review | core-1.0 | retained item 153 |
| AVUI-TEST-034 | A scenario that fails nondeterministically MUST be quarantined with a tracked defect and MUST NOT be retried silently to green; quarantine beyond one milestone MUST be dispositioned at a phase gate. | Delivery-pipeline inspection | staged-1.0 | retained item 150 |

#### 16.2.2 The C++/Python parity gate

Decision D-34 makes cross-language parity a release condition, not an aspiration: the same control model, schemas, capability IDs, errors, and conformance suite must hold in both implementations before stable 1.0. This section turns that decision into a gate. The **parity corpus** is the union of the shared artifacts ratified by C-01 — golden display lists, event and command names, configuration and snapshot schemas, control-plane schemas and capability IDs, and error codes — executed as scenario AC-20. The gate rule is absolute: no stable 1.0 is declared until both AVUI/C++ and AVUI/Python pass the corpus with *identical pass sets* (AVUI-TEST-035). Divergence is permitted only as machine-readable capability-profile entries — for example, an optional backend or an optional-capability adapter not built in one realization — and each such entry names the affected requirement IDs, a cause class (platform, backend, capability, deferred feature), and a remediation horizon (AVUI-TEST-036). Undocumented divergence fails the gate; this is the enforcement mechanism behind the [RAT §2] rule that silent deviation is a conformance failure. The corpus runs on every release candidate and on a scheduled trunk cadence in the reference environments of Table 16.10 (AVUI-TEST-037), and its results feed the definition-of-done checklist of Table 16.4 row by row.

**Table 16.9 — Normative requirements: parity gate**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-TEST-035 | No stable 1.0 release MUST be declared until AVUI/C++ and AVUI/Python both pass the same shared conformance corpus — golden display lists, event and command names, configuration and snapshot schemas, control-plane schemas and capability IDs, and error codes — with differences present only as machine-readably declared capability-profile entries. | Conformance parity suite; Traceability-matrix audit | core-1.0 | D-34; C-01 |
| AVUI-TEST-036 | Every declared parity difference MUST name the affected requirement IDs, a cause class (platform, backend, capability, or deferred feature), and a remediation horizon; undocumented divergence MUST fail the parity gate. | Conformance parity suite | core-1.0 | D-34 |
| AVUI-TEST-037 | The parity corpus MUST execute as scenario AC-20 on every release candidate and on a scheduled trunk cadence, in the reference environments of Table 16.10, for both build configurations of each implementation. | Conformance parity suite; CI matrix entry | core-1.0 | D-34; retained item 150 |

#### 16.2.3 Performance reference environments and terminal profiles

File 14's Table 15.15 deliberately ships with provisional normative ceilings: per [RAT §10], the numbers become release gates only after the reference environments and terminal profiles are recorded here, and source-draft microbenchmarks remain provisional reference baselines until measured in those environments. Table 16.10 records them. An environment record is complete only when it names the hardware class, OS version, terminal or multiplexer, implementation build configuration, and measurement-harness version (AVUI-TEST-038); an environment is re-recorded whenever any of those fields changes, and gate results always cite the environment ID so that numbers are comparable across time.

**Table 16.10 — Performance reference environments and terminal profiles**

| ID | Kind | Specification | Gates (Table 15.15 metrics) |
|---|---|---|---|
| REF-CPP-1 | AVUI/C++ reference host | Linux x86-64, current LTS release; GCC and Clang `-O2` release builds; static and shared link configurations; recorded 4-core/8 GB CI runner class | All AVUI/C++ measurement columns |
| REF-PY-1 | AVUI/Python reference host | Same host class as REF-CPP-1; CPython 3.11 and the newest supported minor; default and optional-extras configurations | All AVUI/Python measurement columns |
| REF-CI-1 | CI gate container | Published container image with recorded digest; headless backend only; no display server | CI executions of AC-18 and AC-20 |
| REF-WIN-1 | Windows reference host | Windows (current), ConPTY-hosted session; AVUI/C++ and AVUI/Python per [file 11] and [file 12] build targets | Windows-tier portability metrics; not a ceiling gate in 1.0 |
| TP-HEADLESS-120x40 | Terminal profile | Headless backend, 120×40, deterministic clock | Idle CPU; incremental frame p95 at ≤10% changed cells |
| TP-HEADLESS-200x60 | Terminal profile | Headless backend, 200×60, deterministic clock | Full frame p95; 100,000-row table memory; virtualized paint scaling |
| TP-LOCAL-VT | Terminal profile | Local interactive terminal, `xterm-256color` | Key-to-visible p95; resize stabilization |
| TP-WIN-CONPTY | Terminal profile | Windows ConPTY, VT enabled | Windows key-to-visible and resize sanity |
| TP-TMUX | Terminal profile | `tmux-256color` (tmux ≥ 3.2) | Degradation-path sanity; not a ceiling gate |
| TP-DUMB | Terminal profile | `TERM=dumb` | Refusal/render-once path (AC-10); explicitly not a performance gate |

**Gate conversion procedure.** (1) Record the environment per AVUI-TEST-038. (2) Measure each Table 15.15 metric over at least 30 runs of the AC-18 workload in the matching profile; discard warmup per the harness protocol. (3) Publish p50/p95 with environment ID and commit (AVUI-TEST-039). (4) Flip the metric's status in Table 15.15 from provisional to gate in the same change set as the measurement record. (5) Thereafter, regressions beyond configured thresholds fail or flag CI per AVUI-PERF-005. Metrics whose reference-environment field names a non-gating profile (TP-TMUX, TP-DUMB, REF-WIN-1) remain informational. The legacy baselines — <2 ms five-widget 80×24 Python frame, <150 ms worker spawn, <250 ms startup-to-first-frame, <120 MB RSS for the 100,000-row table [SRC-B §4.6] — stay labeled provisional in every published artifact until reproduced under this procedure (AVUI-TEST-040).

**Table 16.11 — Normative requirements: performance gates**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-TEST-038 | The reference environments and terminal profiles of Table 16.10 MUST be recorded — hardware, OS, terminal or multiplexer, implementation build configuration, and measurement-harness version — before any ceiling of [file 14, Table 15.15] becomes a release gate. | Performance gate; Specification review | core-1.0 | [RAT §10]; retained item 151 |
| AVUI-TEST-039 | Performance gate runs (AC-18) MUST publish per-metric p50/p95 values, the environment and terminal-profile IDs, and the commit under test, and regressions beyond configured thresholds MUST fail or flag CI per AVUI-PERF-005. | Performance gate | core-1.0 | retained item 151; [RAT §10] |
| AVUI-TEST-040 | Source-draft microbenchmark baselines (for example the <2 ms five-widget 80×24 Python frame and <150 ms worker spawn of [SRC-B §4.6]) MUST remain labeled provisional in all published materials until reproduced in a recorded Table 16.10 environment. | Specification review | core-1.0 | [RAT §10]; [SRC-B §4.6] |

#### 16.2.4 The testing harness, goldens, and devtools contract

DESIGN 18's testing/devtools part ratifies here. The harness is a public surface in both runtimes — the 13-symbol Python `avui.testing` facade and its C++ `avui::testing` mirror — with side-effect-free construction, bounded recorded state, normalized pointer/resize injection through the real backend event path, a scoped opt-in observation tap, and monotonic virtual-clock control (AVUI-TEST-041…045). Golden display lists live in the shared implementation-neutral corpus under a versioned manifest with an explicit update flow, first-difference artifacts, and bounded retention (AVUI-TEST-046/047); the sanctioned visual artifacts are exactly two kinds, and scenarios asserting real terminal output run only under the declared `visible-terminal` capability (AVUI-TEST-048). The toolchain ships diagnostics in-tree — no console package, no ambient debug socket (AVUI-TEST-049) — and the testing infrastructure carries its own quality contract: benchmark-protocol integrity (AVUI-TEST-050), fault-to-requirement mapping and bounded evidence retention (AVUI-TEST-051/054), the acceptance meta-contract and cross-runtime scenario parity (AVUI-TEST-055…057), provisional classification of every public testing symbol (AVUI-TEST-058), and the static determinism gate (AVUI-TEST-059). AVUI-TEST-043 — the settle primitive — was pre-landed at agent-101 (commit 50a57f9) and ratifies here with the wave.

**Table 16.20 — Normative requirements: testing and devtools**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-TEST-041 | The testing harness MUST be a public surface in both runtimes: Python `avui.testing` (the 13-symbol surface, unchanged) and a new C++ `avui::testing` header family mirroring it — harness/config, key/text injection, `advance`, `settle`, `stop`, golden asserts. Import/link MUST be side-effect-free (no terminal acquisition, no provider start), recorded state MUST be bounded, and public failures MUST be `avui.Error`-derived records carrying the same codes the Python harness raises; the C++ module MUST enter `cpp/api_surface.json` as provisional per AVUI-API-006. | API surface inspection; Unit or property test; Specification review | core-1.0 | retained item 150; 02/33; t/14 §2; AVUI-PY-030 ●; D-34; AVUI-API-003/006; ratified from DESIGN 18 (2026-12-14) |
| AVUI-TEST-042 | The harness MUST inject fully-specified normalized pointer events — verbs click/hover/down/up, target a widget instance or stable address, integer `offset_cells`, `times` capped at 3 — and resize events through the same backend event path real terminals feed, settling (TEST-043) before returning. A pointer injection MUST report whether it landed (hit-tested target equals the addressed widget; hidden or obscured targets report false), and out-of-screen offsets MUST fail with the typed record `testing.harness_pointer_out_of_bounds`. No injection lane may bypass the application event router. | Unit or property test; Headless golden display-list test; Specification review | core-1.0 | D-34; 02/33; t/14 §1.3, §1.5; retained item 150; DP-06; D-05; ratified from DESIGN 18 (2026-12-14) |
| AVUI-TEST-043 | The harness MUST provide a `settle` primitive: drain every lane of the runtime queue, then await one frame commit, then one virtual-clock tick. The bounded timeout MUST fail as the typed record `testing.harness_settle_timeout` carrying per-lane pending counts, and `settle` MUST return immediately if the application task has already finished. | Unit or property test; Specification review | core-1.0 | D-34; 02/33; t/14 §1.4; AVUI-RUN-007…016 ●; retained item 150; invariant 6; pre-landed at agent-101 (commit 50a57f9); ratified from DESIGN 18 (2026-12-14) |
| AVUI-TEST-044 | The harness MUST provide a scoped, opt-in observation tap — `observe_events(capacity)` observing delivered events at the writer's single observation point — with a bounded ring (default 4096) and counted visible overflow, ordinary payload redaction, zero behavioral effect when no tap is open, and event records identical to those record/replay persists (AVUI-TEST-035). | Unit or property test; Schema validation test (matrix schema check); Specification review | core-1.0 | D-34; 02/33; t/14 §2; AVUI-TEST-035 ●; D-05; N-07 (shared corpus); ratified from DESIGN 18 (2026-12-14) |
| AVUI-TEST-045 | The injected virtual clock MUST expose `advance_to(target)`: monotonic forward jumps only — a backward jump MUST fail with the typed record `testing.clock_non_monotonic` — with every scheduled expiry between now and target firing in deterministic scheduler order and re-phasing, never bursting, so one semantics governs `advance` and `advance_to`. The static test-suite determinism gate is minted separately as TEST-059. | Unit or property test; Specification review | core-1.0 | D-34; 02/33; t/01 §6.4; AVUI-RUN-007…016 ●; spec 13:181; invariant 6; ratified from DESIGN 18 (2026-12-14) |
| AVUI-TEST-046 | Golden display lists MUST live in the shared implementation-neutral corpus under a versioned manifest (name → file → schema id → digest) that both runtimes read and write identically. Normalization rules MUST be closed — a field is suppressed only if declared in the manifest, otherwise the golden fails. Regeneration MUST go through the explicit update flow (`avui-test-golden update`, or `AVUI_TEST_GOLDEN_UPDATE=1` for the C++-shared path), which writes the manifest digest and emits a canonical old/new diff as the review artifact; the legacy `AVUI_UPDATE_GOLDEN` spelling remains a deprecated alias for one release. | Headless golden display-list test; Delivery-pipeline inspection; Specification review | core-1.0 | retained items 4, 27; 02/34; r/00 §5 (direct harness read); t/14 §3; AVUI-TEST-012/013 ●; C-01; N-07; D-34; ratified from DESIGN 18 (2026-12-14) |
| AVUI-TEST-047 | A golden comparison against a changed file MUST fail on a bare run with the first-difference artifact (frame index, cell coordinates, expected/actual run) plus the remediation naming the explicit update flow; the update flow MUST record the digest change in the manifest and leave no orphan golden files; manifest and artifact retention MUST be bounded. | Headless golden display-list test; Traceability-matrix audit | core-1.0 | D-34; AVUI-TEST-002 ● (local form); ADR-0012; t/14 §3; retained items 4, 27; 02/34; ratified from DESIGN 18 (2026-12-14) |
| AVUI-TEST-048 | The sanctioned visual artifacts are exactly two: plain-text rows carrying a declared per-artifact `TrailingSpacePolicy`, and region-scoped cell-matrix renders — both generated from the committed headless frame, never a second render pipeline, stored beside their golden in the same manifest. A scenario asserting real terminal output MUST declare the framework capability `visible-terminal`, run only where a PTY exists (otherwise skip with a permitted reason), and carry environment identity in its result record. SVG/HTML screenshot artifacts are out of contract. | Pseudo-terminal test with a VT parser; Headless golden display-list test; Schema validation test (matrix schema check) | core-1.0 | D-34; retained item 145; AVUI-TEST-001 ●; AVUI-TEST-005 ●; NEXT wairu-python-profile.md; 02/34; DESIGN 01 non-goals register; ratified from DESIGN 18 (2026-12-14) |
| AVUI-TEST-049 | The toolchain MUST NOT grow an external devtools console package or an ambient debug socket: diagnostics ship in-tree, run terminal-inert, and start nothing. The decline carries obligations: every diagnostic channel MUST be bounded with visible overflow (silent-drop is a defect; counter-example — textual's devtools-gated logger, t/14 §7.3); the DevInspector follow-ups OBS-011…014 stay the tracked in-tree backlog with feature design owned by the observability domain and verification binding through TEST-055; `doctor` conformance MUST be covered by an AC-19-family scenario; a stdlib-logging bridge is recorded not-needed-for-V1 with a named-consumer-requirement revisit trigger. | Specification review; Threat-model or risk analysis; Acceptance scenario run (headless, replayable; includes CLI acceptance scenarios) | core-1.0 | D-34; 02/35; t/14 §5, §7.3; DESIGN 01 non-goals register (AVUI-DOC-018); AVUI-OBS-011…014 ◐; retained item 153; invariant 5; ratified from DESIGN 18 (2026-12-14) |
| AVUI-TEST-050 | The benchmark protocol MUST keep its 13 rows with exact environment identity and drift detection, ≥30-run p50/p95 after warmup, always-provisional thresholds, bounded retention, and C++ parity rows, with an armed declared-failure set; any ceiling revision MUST go through the ADR-0010/0011 amend pattern and return the declared set to empty in the same change set. | Performance gate; Profile conformance test | core-1.0 | D-34; retained item 151; AVUI-PERF-001…008 ●; ADR-0010/0011; 02/20; [RAT §10]; ratified from DESIGN 18 (2026-12-14) |
| AVUI-TEST-051 | Every fault-injection scenario MUST map to the requirement IDs whose containment/restoration it proves, and a production gap a scenario exposes MUST be routed as evidence, never patched in the harness (the faults package's own docstring rule); the scenario-to-requirement report MUST be canonical and regenerable. | Soak, fuzz, or failure-injection run; Traceability-matrix audit | core-1.0 | D-34; AVUI-TEST-006/008 ●; retained item 150; 02/19; [SRC-B §13.4]; ratified from DESIGN 18 (2026-12-14) |
| AVUI-TEST-052 | The soak harness MUST keep asserting the AVUI-TEST-007 resource set (RSS ceiling, file-descriptor stability, no zombies, input responsiveness) and the ADR-0011 input p95, under deadline-watchdog supervision, in both runtimes, local-only per ADR-0012. | Soak, fuzz, or failure-injection run; Performance gate | core-1.0 | D-34; AVUI-DAT-027 ●; AC-11 ●; AVUI-TEST-007 ●; ADR-0011; retained item 151; [SRC-B §13.4]; ratified from DESIGN 18 (2026-12-14) |
| AVUI-TEST-053 | A mechanical coverage report MUST map every canonical requirement ID to its covering tests and artifacts and flag orphans both ways (uncovered IDs; tests citing no ID), published with the progress-matrix regeneration in the same change set as TEST-020/025; a coverage gap on a Done row MUST fail the governance audit rather than being silently accepted. | Traceability-matrix audit; Delivery-pipeline inspection | core-1.0 | retained item 153; AVUI-DOC-001…011 ◐; AVUI-TEST-025 ●; [SRC-B §13.6]; D-34; ratified from DESIGN 18 (2026-12-14) |
| AVUI-TEST-054 | Minimized crashers, hostile inputs, and security-probe evidence MUST be retained under a bounded, manifest-tracked artifact directory with per-artifact requirement-ID tags, mirroring the bench store's bounded retention; retention overflow MUST be counted and visible, never silent deletion. | Soak, fuzz, or failure-injection run; Traceability-matrix audit | core-1.0 | D-34; AVUI-TEST-006/008 ●; retained items 150, 153; 02/19; [SRC-B §13.4]; ratified from DESIGN 18 (2026-12-14) |
| AVUI-TEST-055 | Every sibling part's Acceptance & verification plan MUST satisfy this meta-contract: (a) each proposed requirement ID names verification methods drawn from the registered vocabulary only; (b) every named gate is a local reproducible command (no CI, ADR-0012); (c) each row joins or extends an existing AC family or mints a new pack under the acceptance framework's closed states; (d) review MUST reject unregistered verification phrases and non-local gates. The contract binds whichever parts the ratified allocation owns (numbering-agnostic). | Specification review; Traceability-matrix audit; Delivery-pipeline inspection | core-1.0 | D-34; retained item 153; AVUI-DOC-019; ADR-0012; [SRC-B §13.6]; DESIGN 01 §Acceptance (12-row bar); ratified from DESIGN 18 (2026-12-14) |
| AVUI-TEST-056 | Acceptance packs MUST produce canonical, integrity-checked results under the closed state set (pass/fail/skip/quarantined with permitted reasons), with quarantine expiry, first-difference artifacts, and a bounded artifact directory — the landed framework contract (spec 15 §16.2.1), made normative. | Schema validation test (matrix schema check); Acceptance scenario run (headless, replayable; includes CLI acceptance scenarios) | core-1.0 | D-34; AVUI-TEST-029/032-034 ●; retained item 153; spec 15 §16.2.1; C-01; [SRC-B §13.6]; ratified from DESIGN 18 (2026-12-14) |
| AVUI-TEST-057 | One acceptance scenario definition MUST run in both runtimes over the shared corpora and produce byte-comparable canonical results; every runtime-specific difference MUST be declared in the declared-difference register (live example: AC13-WD-1). | Conformance parity suite; Schema validation test (matrix schema check) | core-1.0 | AVUI-TEST-012/036 ●; D-34; N-07 (shared corpus); AC13-WD-1; [RAT §2]; ratified from DESIGN 18 (2026-12-14) |
| AVUI-TEST-058 | Every public `avui.testing`/`avui::testing` symbol MUST enter its runtime's classified API manifest as provisional per AVUI-API-006, with references regenerated in the same change set; promotion out of provisional MUST show both-runtime evidence. | API surface inspection; Delivery-pipeline inspection | core-1.0 | AVUI-API-006; AVUI-PY-030 ●; retained item 153; DP-07; D-34; ratified from DESIGN 18 (2026-12-14) |
| AVUI-TEST-059 | The test suites MUST contain no wall-clock sleeps and no ambient-clock reads for assertions: every wait is drain-driven (TEST-043), predicate-driven (virtual advance), or clock-driven. The rule MUST be enforced as a TEST-019-class static local gate reporting each finding with a remediation. Split out of the TEST-045 draft per governance §1.1.4 row atomicity; D5's determinism prose is this row's design text. | Delivery-pipeline inspection; Specification review | core-1.0 | D-34; AVUI-TEST-019 ●; AVUI-TEST-035 ●; retained item 150; invariant 6; t/01 §7.4 (counter-example); ratified from DESIGN 18 (2026-12-14) |

### 16.3 Roadmap

#### 16.3.1 Phase table with entry and exit gates

The roadmap sequences implementation so that hard subsystems are pinned by tests in their simplest form before being hardened — most importantly, the data pipeline is built and validated in a single process before provider isolation hardening begins, the sequencing rationale inherited from [SRC-B §17] and ratified as AVUI-MAINT-019. The nine phases of Table 16.12 follow the approved roadmap item [SRC-C §1.2] and the stage gates of the project plan. A phase starts only when its entry criteria hold and ends only at a gate review whose exit evidence is recorded in the traceability matrix and the release journal (AVUI-MAINT-016, AVUI-MAINT-017). Scope discovered mid-phase enters through the ADR process, never silently (AVUI-MAINT-018).

**Table 16.12 — Roadmap phases, gates, and affected files**

| Phase | Name and scope | Entry criteria | Exit criteria (gate) | Affected master files |
|---|---|---|---|---|
| 1 | Pure core, headless: object model, state and reactivity, geometry, headless backend, display lists, frame loop | Files 00–02 ratified; ID ledger and corpus tooling stubbed | Golden harness green; a headless application renders and diffs deterministically (seed of AC-02); unit/property suites running in CI | 02, 03 (core), 04 (render core) |
| 2 | Backends and runtime: runtime queue and lanes, lifecycle and cancellation, POSIX terminfo/curses, direct ANSI/VT, Windows Console/ConPTY, terminal restoration, stable C ABI surface drafted | Phase 1 gate passed | AC-01 and AC-03 pass on Linux, macOS, and Windows tiers; pseudo-terminal fidelity suite green; backend conformance suite drafted | 03, 04, 11, 12 |
| 3 | Focus, layout, widgets: focus manager and scopes, stack/dock/overlay/scroll layout, baseline widget set with full contract | Phase 2 gate passed | AC-05 green; widget golden corpus across capability profiles green; baseline widget contract checklist complete in both languages | 04, 05 |
| 4 | Models and tables: collection models, virtualization, sorting/filtering, Table/TreeView realization | Phase 3 gate passed | AC-07 green; 100,000-row virtualization measured and bounded in TP-HEADLESS-200x60 | 05, 06 |
| 5 | Providers and bindings: provider framework and FSM, process providers (argv default), parsers, scheduling, backpressure chain, typed binding engine | Phase 4 gate passed; single-process data pipeline complete (AVUI-MAINT-019) | AC-04 and AC-11 green; backpressure and fuzz corpora clean | 06 |
| 6 | Declarative runner: `avui.app/v1` schema, loader, interpolation/includes, trust postures, CLI core (`run`, `validate`, `config normalize`/`migrate`, `inspect`, `explain-layout`, `doctor`) | Phase 5 gate passed | AC-06 and AC-19 green; the reference declarative dashboard runs with zero application code | 07 |
| 7 | Persistence, plugins, devtools: snapshots and migrations, record/replay, typed registries, plugin discovery and trust, DI, inspector, telemetry and audit storage | Phase 6 gate passed | AC-15 and AC-17 green; soak assertions hold; plugin trust corpus clean | 13 |
| 8 | MCP/AHP adapters and agent profile: protocol-neutral control plane frozen, MCP and AHP adapters, agent/REPL profile widgets, approval overlay | Phase 7 gate passed; control-plane specification (file 10) frozen | AC-12, AC-13, AC-14 green in capability-enabled builds; adapters removable for minimal builds per D-27 | 09, 10 |
| 9 | Hardening and release: process-isolation hardening, performance gates, security sweeps, parity, migration fixtures, release qualification | Phase 8 gate passed | AC-16, AC-18, AC-20, AC-21 green; release qualification checklist of [file 14, §15.5] executed in both implementations (AVUI-MAINT-020); risk register dispositioned | all files 00–16 |

Flex and grid layout (D-16), staged widgets, and the bundled agent harness are `staged-1.0` per [RAT §2]: they are normative before stable 1.0 but may land in phases 3–8 after the earliest usable milestone. MCP/AHP remain `optional-capability`: phase 8 delivers them, but a release without them is conformant when the capability profile declares their absence (AVUI-TEST-027).

**Table 16.13 — Normative requirements: roadmap gates**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-MAINT-016 | The nine-phase roadmap of Table 16.12 MUST be executed in phase order; a phase MUST NOT be declared complete until its exit criteria are evidenced by passing artifacts recorded in the traceability matrix. | Traceability-matrix audit | staged-1.0 | [SRC-C §1.2]; [SRC-B §17] |
| AVUI-MAINT-017 | Each phase-gate review MUST record entry-criteria confirmation, exit-criteria evidence with artifact references, and the affected master files in the release journal. | Documented manual procedure | staged-1.0 | [SRC-B §17] |
| AVUI-MAINT-018 | Scope discovered during a phase MUST enter through the inventory/ADR process of [file 00, §1.2.3] with new canonical IDs; it MUST NOT be absorbed silently into existing requirement rows. | Specification review | staged-1.0 | retained item 153 |
| AVUI-MAINT-019 | Phases 1–4 (pure core through models/tables) MUST complete before process-isolation hardening of providers begins, realizing the single-process-first sequencing rationale of [SRC-B §17]. | Traceability-matrix audit | staged-1.0 | [SRC-B §17] |
| AVUI-MAINT-020 | Phase 9 (hardening/release) MUST include execution of the release qualification checklist of [file 14, §15.5] in both implementations, with results recorded against requirement IDs per AVUI-TEST-009. | Acceptance scenario run; Delivery-pipeline inspection | core-1.0 | retained items 150, 153 |

### 16.4 Reference Applications

#### 16.4.1 The reference application set

The reference applications are the specification's executable examples: each one exists to exercise a named slice of the framework end to end, in both languages, built and run headlessly in CI under the executable-examples rule AVUI-MAINT-003 (N-45; retained item 141). Table 16.14 fixes the set — the eight applications inherited from the source drafts plus the five agent-era additions of N-45 — with the surfaces each exercises and the scenario families whose fixtures it reuses. A reference application is never untested documentation: each names its scenario families and is cited by at least one scenario, tutorial, or chapter example (AVUI-DOC-013).

**Table 16.14 — Reference application set**

| Reference application | Primary surfaces exercised | Scenario families | Language coverage |
|---|---|---|---|
| System dashboard | Stack/dock layout, gauges/sparklines, process providers, scheduling, freshness states | AC-RENDER, AC-DATA, AC-PERF | C++ and Python |
| Log viewer | Stream model, filtering with regex budgets, virtualization, export | AC-DATA, AC-SEC | C++ and Python |
| Admin console | Forms/dialogs, commands and keymaps, focus scopes, confirmations | AC-INPUT, AC-CONFIG | C++ and Python |
| Process viewer | Table with sorting/filtering, selection stability, cancellation of slow probes | AC-DATA, AC-INPUT | C++ and Python |
| Declarative dashboard | `avui.app/v1` end to end: zero application code, CLI `run`/`validate`, trust postures | AC-CONFIG | Declarative (both runners) |
| Hybrid application | Declarative shell with code-registered widgets/providers, plugin discovery | AC-CONFIG, AC-PERSIST | C++ and Python |
| Custom widget/plugin | Widget contract, registry metadata, DI scopes, packaging | AC-RENDER, AC-PERSIST | C++ and Python |
| Headless test suite | Headless backend, golden display lists, record/replay as an application-testing tool | AC-RENDER, AC-OBS | C++ and Python |
| Agent chat harness | Transcript streaming, composer, cancellation chord, session persistence | AC-AGENT, AC-PERSIST | C++ and Python (staged-1.0) |
| Interactive REPL | REPL profile widgets, safe command palette, adapters | AC-AGENT, AC-INPUT | C++ and Python (staged-1.0) |
| Approval flow | Approval overlay lifecycle, scoped grants, audit correlation | AC-AGENT, AC-SEC | C++ and Python (staged-1.0) |
| Tool inspector | Tool-call inspector widget, semantic tree, diagnostics drill-down | AC-AGENT, AC-OBS | C++ and Python (staged-1.0) |
| Diff review | Diff/patch viewer, side-by-side layout, keyboard-complete review actions | AC-AGENT, AC-INPUT | C++ and Python (staged-1.0) |

**Table 16.15 — Normative requirements: reference applications and documentation**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-DOC-012 | The reference application set of Table 16.14 MUST ship as executable examples in both language realizations and MUST build and run headlessly in CI, per the executable-examples rule AVUI-MAINT-003. | Packaging/install test in CI | staged-1.0 | N-45; retained item 141 |
| AVUI-DOC-013 | Each reference application MUST name the scenario families it exercises, and each MUST be cited by at least one acceptance scenario, tutorial, or chapter example so that no reference application is untested documentation. | Specification review | staged-1.0 | N-45; retained item 141 |
| AVUI-DOC-014 | The documentation set MUST comprise a README, a usage guide, the widget reference, the declarative schema reference, an extension/plugin guide, a security-posture document, and migration notes — the legacy documentation baseline expanded for C++, Python, bindings, and the agent harness. | Specification review | staged-1.0 | retained item 141; [SRC-B §13.6] |
| AVUI-DOC-015 | Public API reference documentation MUST be generated from, or checked against, the shipped API surface of each implementation, and divergence between documented and shipped signatures MUST fail the documentation build. | API surface inspection; Delivery-pipeline inspection | staged-1.0 | retained item 141 |

### 16.5 Migration and Open Decisions

#### 16.5.1 Migration mapping from old AVUI and AVUI2

Migration preserves user intent and data where feasible — tags, show/hide, titles, component IDs, typed events, data sources, themes, YAML descriptions remain recognizable — while legacy bugs, unsafe threading, direct curses coupling, duplicate schemas, and ambiguous state are explicitly *not* compatibility requirements [SRC-A §39.1]. Table 16.16 is the normative mapping (AVUI-MAINT-021). It consolidates the legacy tag-operation mapping owned by [file 08, Table 9.10] with the wider AVUI 1.x and AVUI2 concept mappings of [SRC-A §39.2–39.3]; where the sources disagree, this table and [file 08] agree by construction, and any future change must update both in one change set. Migration tooling (`avui config migrate`, AC-21) recognizes both demonstrated AVUI2 YAML dialects — the serialized window-layout form (`class`, `state`, color enum names) and the runnable system-monitor form (`type`, nested `command`, raw color-pair numbers) — identifies the dialect, emits `avui.app/v1` plus an optional initial snapshot, and produces a migration report with confidence ratings and enumerated manual actions (AVUI-MAINT-022). Shell-requiring commands are quarantined for manual security review, never carried forward silently (AVUI-MAINT-023); non-serializable callbacks and unresolved behaviors are reported, never dropped or serialized (AVUI-MAINT-024).

**Table 16.16 — Legacy-to-new migration mapping**

| Legacy surface (AVUI 1.x / AVUI2) | Replacement in this specification | Migration tooling behavior |
|---|---|---|
| `Avui()` | `Application()`; initialization no longer changes terminal state until `run`/context entry | Mechanical rename; lifecycle note emitted |
| `ScreenManager` singleton | `Application` plus internal runtime; multiple headless/test applications possible | Flag singleton usage; suggest explicit Application instances |
| `Window` | `View` / `Frame` / `Overlay` by role | Role inferred from usage where possible; manual action otherwise |
| `Component` base | `Widget` contract of [file 05]; no curses subwindow, thread, or generic buffer in the base class | Subclass audit; custom-component manual action |
| `add_window(dim_y, dim_x, pos_y, pos_x, *tags)` | `View`, `Frame`, or positioned `Overlay`; geometry as `Point{x,y}`/`Size{width,height}` (C-04) | Coordinates converted to absolute layout wrappers or responsive replacements recommended |
| `get_win_by_tag(tag)` | `app.query(tag-query)` or a named selection set [file 08, §9.4] | Served by the live index; IDs recommended for unique references (AVUI-DOM-007) |
| `wprint(y, x, text, *tags)` | Model update or content property of target Label/TextView; batch property set for groups | Direct coordinate printing is not an application API; manual action with target-widget suggestion |
| `show_win(tag)` / `hide_win(tag)` | Group visibility operation or reactive visibility property | Focus-safe note: hiding the focused widget triggers deterministic relocation [file 04, §5.6.2] |
| `move_win(tag, y, x)` | Layout property or Overlay placement | Parent layout owns ordinary positioning; absolute placement recorded as escape hatch |
| `window_title(tag, title)` | `Frame.title` property or view metadata | Decoration rendering is theme-controlled [file 04, §5.5] |
| Tag lists in AVUI2 YAML state files | `tags:` key in `avui.app/v1`; snapshots carry declared fields only | Config/snapshot separation per [file 13]; assignments carry `config` provenance |
| Curses panel stacking | Overlay stack and z-order composed in the virtual canvas | Backend-independent; no action beyond stacking-order review |
| `finalize()` | Context-managed, idempotent, exception-safe shutdown | Mechanical; verify restoration behavior via AC-01 |
| `ComponentState` monolith | Orthogonal state dimensions: lifecycle, visibility, enablement, availability, focus | State reads mapped per dimension; ambiguous states flagged |
| `Event` / `EventType` | Immutable normalized event hierarchy with phases, sequence, source, commands | Handler signatures migrated; unknown event types flagged |
| `Channel` broadcast as routing | Typed lifecycle-scoped pub/sub; targeted dispatch and the focus manager own routing | Broadcast usage reviewed; focus-routing substitutions are manual actions |
| `DataSource` / `CommandDataSource` | `Provider` / process provider with lifecycle, cancellation, freshness, typed output; `shell` off by default (D-14) | Commands converted to argv form; `shell: true` quarantined per AVUI-MAINT-023 |
| Component-owned data thread | Provider task plus runtime queue plus binding; no background render calls (C-03) | Thread usage is a manual action; render-call sites rejected |
| `DefaultTheme` color pairs | Semantic theme tokens; backend allocates pairs and capability fallbacks | Raw color-pair numbers mapped to semantic or literal style values |
| Fixed `(position, size)` | Layout constraints; absolute placement as documented escape hatch | Responsive replacement recommended per widget role |
| `save_layout` serialized class names | `avui.app/v1` configuration plus `avui.snapshot/v1` state; registered stable type names | Classes mapped to stable widget type names; unknown classes flagged |
| Hard-coded `_get_component_class` | Widget registry; plugin-extensible and schema-aware | Custom classes become registered plugins or manual actions |
| Example-managed focus list | Centralized focus manager | Removed; traversal order reviewed via AC-05 fixtures |
| Runner `setattr` binding | Typed binding engine with validated paths, transforms, and errors | Bindings rewritten; invalid paths are manual actions |
| Serialized callables (pickle/IPC, arbitrary `module:function` imports) | Registered handler names resolved through typed registries with allowlists; serialized callables forbidden (retained item 152) | Rejected with manual action; never rewritten automatically (AVUI-MAINT-024) |

**Table 16.17 — Unsafe legacy patterns and their replacements**

| Unsafe pattern | Legacy form | Replacement | Enforcement |
|---|---|---|---|
| Widget-owned rendering threads | Component data threads calling render from the background | One UI writer plus runtime queue plus scoped tasks/workers (C-03) | Writer-identity assertions in debug/test builds; AC-05 fixtures |
| Broadcast events as routing substitute | Channel `emit` fan-out used instead of focus routing | Targeted dispatch, focus manager, typed pub/sub with stated delivery guarantees | Specification review; routing-corpus tests |
| Serialized callables | Pickle over IPC; YAML names resolved by arbitrary import | Registered names in typed registries; controlled plugin discovery; allowlists | AVUI-MAINT-024; plugin trust corpus (AC-21) |
| Shell-by-default execution | String commands through a shell | argv default; `shell: true` warned and rejected from unsafe paths (AVUI-CFG-001, AVUI-CFG-002) | AC-08 hostile-manifest corpus; migration quarantine (AVUI-MAINT-023) |
| Direct curses coupling | Curses subwindows and panel stacking in the object model | Backend-neutral core with headless/ANSI/Windows backends (C-07) | Backend conformance suite; API surface inspection |

Migrated applications are validated, not merely converted: the AC-21 fixture set runs normalized widget-tree comparison, headless visual snapshots, action/command behavior tests, provider output fixtures, focus and navigation scenarios, a terminal-size matrix, and — mandatorily manual — review of shell and process capabilities (AVUI-MAINT-027; [SRC-A §39.6]). A compatibility shim may ease simple code over, but it emits deprecation warnings, delegates to the replacement mechanisms, never reintroduces Table 16.17 patterns, and carries a documented support and removal horizon (AVUI-MAINT-025, AVUI-MAINT-026; [SRC-A §39.5]).

**Table 16.18 — Normative requirements: migration**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-MAINT-021 | The migration mapping of Table 16.16 MUST be normative for migrations from original AVUI and AVUI2: migration preserves user intent and data where feasible and MUST NOT preserve implementation accidents. | Specification review; Acceptance scenario run (AC-21) | staged-1.0 | retained item 128; [SRC-A §39.1] |
| AVUI-MAINT-022 | `avui config migrate` MUST recognize both demonstrated AVUI2 YAML dialects — the serialized window-layout form and the runnable system-monitor form — MUST identify the source dialect, and MUST emit `avui.app/v1` output plus a migration report with confidence ratings and enumerated manual actions. | Acceptance scenario run (AC-21); Schema validation test | staged-1.0 | retained item 128; [SRC-A §39.4] |
| AVUI-MAINT-023 | The migrator MUST quarantine commands requiring a shell for manual security review and MUST NOT carry `shell: true` forward silently into migrated documents. | Acceptance scenario run (AC-21) | core-1.0 | D-14; C-12; [SRC-A §39.4] |
| AVUI-MAINT-024 | Non-serializable callbacks and unresolved behaviors in legacy documents MUST be reported as manual actions in the migration report; they MUST NOT be silently dropped or serialized as callables. | Acceptance scenario run (AC-21) | core-1.0 | retained item 152; [SRC-A §39.4] |
| AVUI-MAINT-025 | A compatibility shim (the `avui.compat` package or C++ compatibility header), when provided, MUST emit deprecation warnings, MUST delegate to the replacement mechanisms of Table 16.16, MUST NOT reintroduce the unsafe patterns of Table 16.17, and MUST carry a documented support and removal horizon. | Specification review | optional-capability | retained item 128; [SRC-A §39.5] |
| AVUI-MAINT-026 | The unsafe legacy patterns of Table 16.17 — widget-owned rendering threads, broadcast events as a substitute for focus routing, serialized callables, shell-by-default execution, and direct curses coupling — MUST NOT be reintroduced by migration tooling, shims, or migrated documents. | Specification review; Acceptance scenario run (AC-21) | core-1.0 | retained item 152; [SRC-A §39.1]; C-02; C-03; C-07 |
| AVUI-MAINT-027 | Migrated applications MUST be validated through the AC-21 migration fixture set: normalized widget-tree comparison, headless visual snapshots, action/command behavior tests, provider output fixtures, focus and navigation scenarios, a terminal-size matrix, and manual review of shell and process capabilities. | Acceptance scenario run (AC-21) | staged-1.0 | [SRC-A §39.6] |
| AVUI-MAINT-028 | The open-decision register of Table 16.19 MUST be reviewed at every phase gate from phase 7 onward, and OD-01 (package/release naming) MUST be closed before the consolidated Markdown and DOCX deliverables of [file 00, §1.3.2] are produced; OD-01 is recorded Closed per D-35 (ADR-0005), and release qualification re-runs the availability checks with the ADR-0005 §5 fallback rule before first publication. | Documented manual procedure | staged-1.0 | D-25; D-26; [RAT §12] |

#### 16.5.2 Closed decision: package and release naming

The approved inventory's single deferred scope decision is now closed. D-25 fixed the project name as **AVUI** — used consistently across all chapters, schemas (`avui.app/v1`, `avui.snapshot/v1`), control addresses (`avui://`), and CLI examples (AVUI-DOC-009) — and deliberately deferred the *package and release* naming of the C++ and Python distribution artifacts to an availability review. That review was performed and recorded as decision **D-35** (ADR-0005), appended to the decision log of [file 00, §1.2.1] per [file 00, §1.2.3]: the Python distribution is `avui` on PyPI (import package and console script `avui` frozen for the project lifetime), the C++ source package is `avui-cpp`, the CMake package name is `AVUI` with the `AVUI::` export namespace, and the canonical naming table of ADR-0005 (§1) fixes the remaining surfaces — library basenames and soname constraints, the generated C ABI header `<prefix>/include/avui/avui_c.h`, executables, binding crate/module/package names, schema-ID and schema-file naming, and the reserved `AVUI_` environment prefix. Artifact versions stay literal `0.0.0` until release qualification; the first qualified release is `1.0.0`. Registry availability is point-in-time evidence, not a reservation: release qualification (phase 9) re-runs the availability checks immediately before first publication and applies the ADR-0005 §5 fallback rule if any name was taken. The register is Table 16.19; it retains the standing review obligation of AVUI-MAINT-028 at every phase gate from phase 7 onward, and no open decision remains in it.

**Table 16.19 — Open-decision register**

| ID | Decision | Status | Closure condition | Blocks | Provenance |
|---|---|---|---|---|---|
| OD-01 | Package and release naming for the C++ and Python distribution artifacts (for example PyPI and package-manager names) | Closed | Availability review completed and recorded as an addendum to the decision log per [file 00, §1.2.3] — closed by D-35 (ADR-0005), with the §5 availability fallback rule carried into release qualification | Distribution artifact names only | D-25 |

The deliverable filenames are **not** open: per [RAT §12] and D-26 the final specification version is `1.0.0-draft.0`, the master Markdown files live in `/mnt/agents/output/avui_final_spec/`, the consolidated Markdown file is `/mnt/agents/output/AVUI_final_specification.agent.final.md`, and the consolidated Word document is `/mnt/agents/output/AVUI_final_specification.docx`, generated from the approved master set in one conversion step and never hand-edited [file 00, §1.3.2]. Only the consolidation mechanics — ordering, front matter, and conversion tooling — remain as implementation planning for the delivery stage, and they introduce no normative content.

### 16.6 Version History

| Version | Date | Status | Change summary | Affected canonical requirement IDs | Reviewer / approver |
|---|---|---|---|---|---|
| 1.0.0-draft.0 | 2026-09-01 | draft | Initial drafting of chapter 16 per outline §16 and ratifications: mechanically generated consolidated traceability matrix (Table 16.3; 631 requirement rows extracted from files 00–14 plus 38 rows authored here) with the three-clause artifact mapping rule and the area-default family table (Table 16.2); extraction anomaly report (AVUI-DAT-010 applicability string, unregistered verification-phrase variants) recorded without altering source chapters; definition-of-done checklist per requirement class (Table 16.4); acceptance scenario catalog of 22 headless replayable scenarios in 19 families (Tables 16.6–16.7), preserving the semantics of scenario IDs AC-01/03/04/05/07/08/10/11 cited by files 03–14; C++/Python parity gate per D-34; performance reference environments and terminal profiles (Table 16.10) converting the file 14 target table into release gates per [RAT §10]; nine-phase roadmap with entry/exit gates (Table 16.12); reference application set of 13 applications (Table 16.14; N-45); migration mapping, unsafe-pattern table, and migration fixtures per retained item 128 and [SRC-A §39]; open-decision register with OD-01 package/release naming (D-25) and fixed consolidated filenames per [RAT §12]. | AVUI-TEST-020…040; AVUI-MAINT-016…028; AVUI-DOC-012…015 | writing swarm / orchestrator |
| 1.0.0-draft.0 | 2026-09-01 | draft | Stage 4 integration consistency pass: Table 16.3 regenerated from the normalized source rows of files 00–14 (207 matrix rows updated: 206 verification-method fields now use exact [file 00, §1.3.1] registry phrases; AVUI-DAT-010 applicability now `core-1.0`); §16.1.1 anomaly report updated — both extraction anomalies resolved, source applicability and verification phrases now registry-conformant. No canonical ID renumbered, added, or dropped; matrix still holds 631 source rows plus 38 rows authored here. | (no requirement semantics changed; index regeneration only) | integration swarm / orchestrator |
| 1.0.0-draft.0 | 2026-09-01 | draft | Implementation reconciliation corrected the traceability anchors for AVUI-AGT-021…023 from the enclosing panic subsection to their exact owning streaming, adapter, and operations-palette subsections. AVUI-AGT-024 remains anchored to §10.5.4. No requirement semantics changed. | AVUI-AGT-021…024 (index correction only) | implementation reconciliation / pending review |
| 1.0.0-draft.1 | 2026-12-12 | draft | R0 governance batch: Table 16.3 extended with the six ratified DESIGN 01 rows (AVUI-DOC-016…020 → [file 00, §1.3.1]; AVUI-API-006 → [file 11, §12.3.1]; artifacts AC-GOV); allocation note records the AVUI-DOC-016…020 transfer to file 00; "CI MUST" errata batch (ADR-0012, DESIGN 22 amendment 20) synced five verification cells (AVUI-TEST-010/011/019, AVUI-PORT-005, AVUI-I18N-004) with their file 14 owners; spec version bumped to 1.0.0-draft.1. | AVUI-DOC-016…020; AVUI-API-006; AVUI-TEST-010, AVUI-TEST-011, AVUI-TEST-019, AVUI-PORT-005, AVUI-I18N-004 | R0 governance batch / orchestrator |
| 1.0.0-draft.2 | 2026-12-13 | draft | R1 ratification batch: Table 16.3 extended with seven ratified implementation-wave rows — AVUI-CMD-007 ([file 04, §5.6.9]), AVUI-WID-069 ([file 05, §6.3.4]), AVUI-AGT-026 ([file 09, §10.2.2]), AVUI-AGT-028 ([file 09, §10.3.5]), AVUI-AGT-033…035 ([file 09, §10.5.5]) — each citing its owning table position with artifact AC-INPUT/AC-RENDER/AC-AGENT (family); verification phrases from the file 00 §1.3.1 registry and provenance qualified "D-34; …; ratified from DESIGN 14/20 (2026-12-13)" per AVUI-DOC-005/011; spec version bumped to 1.0.0-draft.2. | AVUI-CMD-007; AVUI-WID-069; AVUI-AGT-026, AVUI-AGT-028, AVUI-AGT-033…035 | R1 ratification batch / orchestrator |
| 1.0.0-draft.3 | 2026-12-13 | draft | R1 wave continuation: Table 16.3 extended with two ratified rows at the agent-94 landing — AVUI-WID-060 and AVUI-WID-061 ([file 05, §6.3.4], artifact AC-RENDER (family)) — with registry verification phrases and "D-34; …; ratified from DESIGN 14 (2026-12-13)" provenance; spec version bumped to 1.0.0-draft.3. | AVUI-WID-060, AVUI-WID-061 | R1 wave continuation / orchestrator |
| 1.0.0-draft.4 | 2026-12-13 | draft | R2-b wave-end ratification: Table 16.3 extended with two ratified rows at the agent-102 landing — AVUI-WID-044 (artifact AC-SEC (AC-08), fuzz phrase) and AVUI-WID-045 (artifact AC-RENDER (family)) — both [file 05, §6.5.3], registry verification phrases, provenance "D-34; …; ratified from DESIGN 13 (2026-12-13)"; spec version bumped to 1.0.0-draft.4. | AVUI-WID-044, AVUI-WID-045 | R2-b wave-end batch / orchestrator |
| 1.0.0-draft.5 | 2026-12-13 | draft | R3 docs-only ratification: Table 16.3 extended with the 24 ratified rows — AVUI-REN-015/016 and AVUI-TXT-008…014 ([file 04, §5.2.8]/[file 04, §5.3.5]), AVUI-LAY-012…021 ([file 04, §5.4.6]), AVUI-STY-013…017 ([file 04, §5.5.2]) — verification phrases and provenance string-identical to the file 04 rows (MTX-002); artifacts per the §16.1.1 mapping rule: fuzz-phrase rows REN-016/TXT-008 → AC-SEC (AC-08), TXT-010 → AC-PERF (AC-18) (Performance gate), TXT-011/STY-014/STY-016/LAY-012/015/016 → AC-PARITY (AC-20) (Conformance parity suite; STY-014 maps by its first phrase with a scenario home — "Unit or property test" has none, so the parity phrase fires), all others the area default AC-RENDER/AC-LAYOUT (family); spec version bumped to 1.0.0-draft.5. | AVUI-REN-015, AVUI-REN-016, AVUI-TXT-008…014, AVUI-STY-013…017, AVUI-LAY-012…021 | R3 docs-only batch / orchestrator |
| 1.0.0-draft.6 | 2026-12-14 | draft | R4 wave-end ratification: Table 16.3 extended with the 12 ratified rows at the agents-108…112 landing — AVUI-DOM-010/011 ([file 02, §3.6], artifact AC-LAYOUT (family)), AVUI-RUN-047 ([file 03, §4.3.3]) plus AVUI-RUN-044/046 ([file 03, §4.7]) (artifact AC-RECOVERY (family)), AVUI-RUN-045 ([file 03, §4.7], artifact AC-PARITY (AC-20) by its parity phrase), AVUI-FOC-009 and AVUI-CMD-010/011/012 ([file 04, §5.6.9], artifact AC-INPUT (family)), AVUI-WID-058/059 ([file 05, §6.3.5], artifact AC-RENDER (family)) — verification phrases and provenance string-identical to the owning spec rows (MTX-002) with artifacts per the §16.1.1 mapping rule; spec version bumped to 1.0.0-draft.6. | AVUI-DOM-010, AVUI-DOM-011, AVUI-RUN-044, AVUI-RUN-045, AVUI-RUN-046, AVUI-RUN-047, AVUI-FOC-009, AVUI-CMD-010, AVUI-CMD-011, AVUI-CMD-012, AVUI-WID-058, AVUI-WID-059 | R4 wave-end batch / orchestrator |
| 1.0.0-draft.7 | 2026-12-14 | draft | R5 wave-end ratification: Table 16.3 extended with the 20 ratified rows at the agents-113…116 landing — AVUI-WID-056 ([file 05, §6.1.3], artifact AC-RENDER (family)) and AVUI-OBS-022…040 ([file 13, §14.4.6], artifact AC-OBS (family)); verification phrases and provenance string-identical to the owning spec rows (MTX-002), with OBS-023 release `staged-1.0` preserved; spec version bumped to 1.0.0-draft.7. | AVUI-WID-056; AVUI-OBS-022…040 | R5 wave-end batch / orchestrator |
| 1.0.0-draft.8 | 2026-12-14 | draft | R6 wave-end ratification: Table 16.3 extended with the 19 ratified rows at the agents-117…121 landing — AVUI-RUN-051/052 (worker scalar progress; per-call deadlines) and the Phase-A formalizations AVUI-RUN-054/056/057/058 ([file 03, §4.6.1], AC-RECOVERY family; RUN-056 AC-PARITY (AC-20)); AVUI-BCK-015…022 ([file 04, §5.1.8], AC-PORT family; mouse motion modes, kitty flags policy, DECRQSS probe, in-band resize + pixel size, pixel mouse, OSC52 bounded write, AVUI_COLORS override, per-backend performance rows); AVUI-PORT-010…014 ([file 14, §15.4.2], AC-PORT family; degradation-ladder rows, per-tier Windows contract, SIGTSTP/SIGCONT restoration, shared profile fixtures, inline/web decline records); verification phrases and provenance string-identical to the owning spec rows (MTX-002); spec version bumped to 1.0.0-draft.8. | AVUI-RUN-051/052/054/056/057/058; AVUI-BCK-015…022; AVUI-PORT-010…014 | R6 wave-end batch / orchestrator |
| 1.0.0-draft.9 | 2026-12-18 | draft | R7 wave-end ratification: §16.2.4 gains Table 16.20 with the 19 ratified rows AVUI-TEST-041…059 (TEST-043 pre-landed at agent-101, commit 50a57f9); Table 16.3 mirrors extended with all 26 R7 rows (19 TEST → [file 15, §16.2.4]; REL-016…020 → [file 14, §15.1.3]; SEC-026/027 → [file 14, §15.2.5]) verification/provenance string-identical (MTX-002), artifacts per the §16.1.1 mapping rule; spec version bumped to 1.0.0-draft.9. | AVUI-TEST-041…059; AVUI-REL-016…020; AVUI-SEC-026, AVUI-SEC-027 | R7 wave-end batch / orchestrator |
| 1.0.0-draft.10 | 2026-12-18 | draft | R7 §G erratum (editorial correction of spec-text drift, IDs unchanged, AVUI-DOC-005 discipline): the §16.2.4 ratification prose and the AVUI-TEST-041 row corrected "the 14-symbol surface" to the landed 13-symbol `avui.testing` facade (per `python/avui/testing/__init__.py` `__all__` and `python/avui/api_surface.json`; DESIGN 18's inventory counted the pre-rewrite baseline snapshot); no verification phrase, provenance, or ID changed (MTX-002 unaffected); spec version bumped to 1.0.0-draft.10. | AVUI-TEST-041 | R7 §G erratum / orchestrator |
