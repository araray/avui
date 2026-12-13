## 1. Governance, Conventions, and Requirement Traceability

**Document control:** version `1.0.0-draft.1`; status: draft; master file `00-governance.md` of the 17-file Markdown master set; applies to files 00 through 16.

This chapter defines the rules under which the entire specification is written, read, and changed: the normative language, the requirement identifier grammar, the evidence and provenance conventions, the approved decision log (D-01 through D-35), the correction register (C-01 through C-12), the change process for reopening decisions, the traceability policy, and the document-control rules for the deliverable set. Every other chapter cites these conventions normatively; this chapter deliberately does not restate runtime architecture, protocol, CLI, or security content, which is owned by files 03 through 14. The provenance aliases used throughout the document set are defined in §1.1.2.

### 1.1 Normative Language and Document Conventions

#### 1.1.1 RFC 2119/8174 keyword usage and binding to requirement IDs

The key words MUST, MUST NOT, SHOULD, SHOULD NOT, and MAY are to be interpreted as described in RFC 2119 as clarified by RFC 8174, and are normative only when they appear in uppercase form. Lowercase occurrences ("must", "should", "may") in explanatory prose, rationale, and examples are descriptive and carry no normative force.

A keyword becomes binding only through a canonical requirement ID (grammar in §1.1.3). Across all 17 files, the binding rules are:

1. Every sentence carrying an uppercase keyword either (a) appears as the normative statement of a requirement table row with a canonical ID, or (b) is an explicit cross-reference to such a row (for example, "per AVUI-RUN-014"); AVUI-DOC-001 makes this binding.
2. A keyword appearing outside a requirement row without a cross-reference is a drafting defect; review tooling treats it as a traceability error (§1.3.1).
3. One requirement row carries one atomic obligation where practical; compound obligations are split per §1.1.3 rather than stacked under one ID.

| Keyword | Normative meaning | Binding and verification rule |
|---|---|---|
| MUST / MUST NOT | Absolute requirement / absolute prohibition. | Valid only inside a requirement row with a canonical ID or in an explicit cross-reference to such a row. Verification is mandatory before stable 1.0; no waiver mechanism exists. |
| SHOULD / SHOULD NOT | Recommended / discouraged; deviation is permitted for documented reasons. | Deviation must be recorded in the machine-readable capability profile of the affected implementation or in an ADR (§1.2.3); silent deviation is a conformance failure. |
| MAY | A genuinely optional behavior or extension point. | Implementation presence is declared in the capability profile; absence is never a conformance failure. |

#### 1.1.2 Evidence and provenance labels

Provenance labels distinguish where a fact or decision comes from. They are inline annotations, not requirement IDs, and are mandatory wherever provenance affects interpretation.

| Label | Refers to | Content class |
|---|---|---|
| `[SRC-A]` | `AVUI_Architecture_Design_and_Software_Requirements_Specification_Draft_0.1.md` (AVUI2 architecture/SRS draft, Draft 0.1) | Source-derived fact; inherited framework-wide contract. |
| `[SRC-B]` | `AVUI-DESIGN-SPEC.md` (legacy Python/curses AVUI design spec, AVUI-DS-001 v2.0.0-draft.1) | Source-derived fact; inherited mechanism or rationale. |
| `[SRC-C …]` | Approved feature inventory (`AVUI_feature_inventory_for_approval.md`) | Approved target scope: decisions `D-01..D-34`, corrections `C-01..C-12`, new features `N-01..N-62`, retained items 1–153. |
| `[RAT §n]` | `avui_orchestrator_ratifications.md` | Binding drafting resolution issued after inventory approval (ID scheme, protocol baselines, ownership, staging). |

Legacy requirement citations use the aliases `D01:<OLD-ID>` for [SRC-A] and `DS:<OLD-ID>` for [SRC-B] [RAT §1], so legacy markers can never collide with approved decision IDs. Audit-style evidence labels inherited from [SRC-A §3] (`[E]` empirical, `[I]` inferred, `[N]` normative target, `[P]` proposed, `[O]` open) may annotate analysis prose but must not appear inside requirement statements.

**Provenance identifiers are not requirement IDs.** `D-*`, `C-*`, `N-*`, retained item numbers (1–153), and legacy draft IDs (`DS:*`, `D01:*`) identify *where a requirement comes from*. They never appear in the canonical-ID column of a requirement table, never satisfy traceability by themselves, and are never assigned to new content after this document set is ratified.

#### 1.1.3 Requirement identifier grammar

Canonical requirement identifiers follow the ratified grammar `AVUI-<AREA>-<NNN>` [RAT §1]:

```text
requirement-id = "AVUI-" area "-" seq
area           = ALPHA 1*4(ALPHA / DIGIT)
               ; 2-5 characters: uppercase ASCII letter first, then uppercase
               ; letters or digits (admits registered codes such as A11Y, I18N);
               ; registered area code below
seq            = 3DIGIT     ; zero-padded, allocated monotonically per area
```

The `<AREA>` code locates the requirement in the normative subject registry; the `<NNN>` sequence is unique within an area across the whole document set. Example: `AVUI-REN-043` is the 43rd requirement allocated in the rendering area.

**Area registry** (closed set; extension requires an ADR per §1.2.3):

| Area | Scope | Area | Scope | Area | Scope |
|---|---|---|---|---|---|
| `ARCH` | Architecture invariants | `CMD` | Commands and keymaps | `CTL` | Protocol-neutral control plane |
| `RUN` | Runtime, lifecycle, concurrency | `WID` | Widget and container catalog | `MCP` | MCP adapter |
| `BCK` | Terminal backends | `DAT` | Providers, models, bindings | `AHP` | AHP adapter |
| `DOM` | Object model, identity, geometry | `CFG` | Declarative schema | `ABI` | C ABI and bindings |
| `STA` | State and reactivity | `SER` | Persistence and snapshots | `CPP` | C++17+ realization |
| `REN` | Rendering pipeline | `PLG` | Plugins, registries, DI | `PY` | Python 3.11+ realization |
| `TXT` | Unicode and text layout | `API` | Public API and embedding | `SEC` | Security |
| `LAY` | Layout engine | `CLI` | Command-line interface | `REL` | Reliability and restoration |
| `STY` | Styling and theming | `TAG` | Tags, selectors, group operations | `PERF` | Performance |
| `EVT` | Events and input routing | `AGT` | Agent/REPL profile | `A11Y` | Accessibility |
| `FOC` | Focus management | `DOC` | Documentation and governance | `I18N` | Internationalization |
| | | `OBS` | Observability | `PORT` | Portability |
| | | `TEST` | Testing and verification | `MAINT` | Maintenance and deprecation |

Sequence numbers are allocated through the central traceability matrix (file 15) so that two chapters never allocate the same `AVUI-<AREA>-<NNN>`.

**Immutability and lifecycle rules** (ratified; inherited from [SRC-B §0.3]):

- After publication in a ratified document version, an ID is immutable and tombstoned: it is never reused, even after its requirement is removed.
- *Splitting.* If a requirement proves non-atomic in verification, it is split into two or more new IDs; the original ID is deprecated in place with a pointer to its successors.
- *Deprecation.* A deprecated row keeps its ID, its history, and the marker `DEPRECATED — superseded by <ID>` or `DEPRECATED — withdrawn by <ADR>`; the statement text is never deleted.
- *Editorial change.* Wording changes that do not alter the normative semantics keep the ID and are recorded only in the file's version history (§1.3.2).
- *Semantic change.* Any change to the obligation itself follows the ADR process in §1.2.3 and produces a deprecation plus a new ID.

#### 1.1.4 Document conventions

The master set comprises exactly 17 files, named `00-governance.md` through `16-appendices.md`, one per outline chapter [SRC-C §5]: 00 governance, 01 vision/use cases, 02 concepts/model, 03 runtime architecture, 04 rendering/layout/input, 05 widget catalog, 06 data/command sources, 07 declarative schema/CLI, 08 tags/selectors, 09 agent-REPL profile, 10 agent-control protocols, 11 C++ implementation, 12 Python implementation, 13 persistence/plugins/observability, 14 quality/security/portability, 15 acceptance/roadmap/migration, 16 appendices.

Structural conventions:

- **Heading depth.** H2 is the chapter title; H3 and H4 structure content; H4 is the maximum depth. No file uses H5 or deeper.
- **Numbering.** Tables and schemas are numbered per chapter (`Table 4.3`, `Schema 10.2`); state machines and worked examples are named (`FSM: provider lifecycle`).
- **Cross-file citation.** References use the form `[file NN, §X.Y]` (for example, `[file 07, §8.4]`); intra-file references use `[§1.2.1]`; requirement references use the bare canonical ID.
- **Requirement tables.** Every normative requirement row carries exactly five fields: canonical ID, normative statement, verification method, release applicability, and provenance [RAT §1]. Release applicability is exactly one of `core-1.0`, `staged-1.0`, `optional-capability`, or `deferred`, as defined in [RAT §2].
- **Appendix rule.** File 16 collects and republishes normative artifacts owned by other chapters; it never introduces new normative content.

### 1.2 Decision Log and Correction Register

This section is the authoritative record of scope decisions. The decision log freezes the 34 approved defaults; the correction register freezes the 12 approved syntheses that resolve contradictions between [SRC-A] and [SRC-B]. Both are append-only after ratification (§1.2.3): decision rows appended after ratification (D-35 onward) are recorded by ADR per §1.2.3 and join the same log.

#### 1.2.1 Decision log (D-01 through D-35)

Each row records the approved default verbatim from [SRC-C §6], the alternatives that were considered and rejected, and the chapter files where the decision is applied normatively. Where [SRC-A] open questions (O-001…O-020) or [SRC-B] questions (Q1–Q7) cover the same ground, the D-item wins.

| ID | Topic | Approved default (verbatim) | Rejected alternatives | Applied in |
|---|---|---|---|---|
| D-01 | Overall shape | One language-neutral spec + C++ and Python implementation chapters | Separate independent specs; Python-only spec with C++ later | files 02, 11, 12 (all) |
| D-02 | Canonical names | Application/View/Widget/Provider/Command; compatibility aliases for Screen/Window/Component/DataSource | Keep Window/Component as canonical; invent new names | file 02 (all) |
| D-03 | Config formats | YAML ergonomic + JSON first-class, same JSON Schema data model | YAML only; JSON only; add TOML | file 07 |
| D-04 | C++ standard floor | C++17 core, optional C++20/23 extensions behind feature macros | C++20 floor; C++17 only | file 11 |
| D-05 | C++ library packaging | Static + shared + embeddable source/CMake package; stable C ABI for bindings | Header-only only; shared only; no stable ABI | file 11 |
| D-06 | Binding mechanism | C ABI opaque handles first; optional out-of-process host protocol for hard isolation | Direct C++ API bindings only; IPC-only | files 03, 11 |
| D-07 | Binding languages | C, Rust, Go, C#, Swift in the normative plan | Reduce to C/Rust/Go first; add more later | file 11 |
| D-08 | Process isolation | Optional and policy-driven; providers/commands/plugins can be isolated; per-screen isolation available but not mandatory | Mandatory process per screen; no process isolation | files 03, 11 |
| D-09 | Python concurrency | Asyncio canonical UI runtime + bounded thread/process executors; safe sync wrapper | Threads-only core; asyncio-only with no sync wrapper | files 03, 12 |
| D-10 | C++ terminal backends | Headless + direct ANSI/VT + Windows Console/ConPTY + optional ncurses/terminfo | ncurses only; Windows best-effort only | files 04, 11 |
| D-11 | Windows support | First-class target with documented tiering and tests | Best-effort tier-2 only | files 04, 11, 14 |
| D-12 | Agent/REPL specialization | Built as a profile/reusable widget set on generic core | Separate framework; ignore in v1 | file 09 |
| D-13 | Tag system | First-class tag algebra, live indexes, selection sets, group operations | Keep tags as simple labels only | file 08 |
| D-14 | CLI data sources | Keep and harden: argv default, no shell by default, structured parsers, scheduling, backpressure | Keep as simple shell hooks; remove command sources | file 06 |
| D-15 | Safe expressions | Registered transforms + small restricted predicate grammar for styles/filters | No expressions; full scripting; unrestricted eval | files 04, 06, 07 |
| D-16 | Layout scope for first stable spec | Stack/dock/overlay/scroll mandatory; flex and grid normative before stable 1.0 | Absolute only; include full constraint solver | file 04 |
| D-17 | Styling | Semantic tokens + typed styles + bounded selectors; no full CSS | Full CSS-like cascade; literal styles only | file 04 |
| D-18 | State model | Local reactive properties + optional unidirectional store | Global store only; explicit invalidation only | file 02 |
| D-19 | Persistence | Config/snapshot separation; atomic versioned snapshots; transcript persistence opt-in | No persistence; persist everything by default | files 09, 13 |
| D-20 | Security default | Unknown declarative files run in restricted/inspect-only posture; commands make config executable | Trust all local configs silently | files 07, 14 |
| D-21 | Minimum Python | Python 3.11+ | Python 3.12+; broader 3.9/3.10 | file 12 |
| D-22 | Unicode dependency policy | Correctness-focused grapheme/width dependencies allowed; C++ may use ICU or bundled tables after review | No dependencies; full bidi/ICU mandatory initially | files 04, 11 |
| D-23 | Bidi text | Document limits initially; avoid byte-offset-only cursor design | Full bidi in first release; ignore entirely | file 04 |
| D-24 | Pty/terminal-in-a-pane | Defer to a future gated component; design backend boundary so it is possible | Include full VT emulator in v1 | files 01, 04 |
| D-25 | Release naming | Project "AVUI"; package/release naming resolved after availability review | Force `avui3`; keep `avui2` | §1.3.3; file 15 — package/release half completed by D-35 (ADR-0005) |
| D-26 | Final output format | Markdown master set + DOCX consolidated document | Markdown only; DOCX only; add PDF | §1.3.2 |
| D-27 | MCP/AHP availability | Built-in but optional modules, disabled by default and explicitly selected by the application/user | Always enabled; external plugin only; AHP only; MCP only | files 10, 11, 12 |
| D-28 | Control-plane architecture | Stable protocol-neutral fine-grained internal API first; MCP and AHP adapters map onto it | Protocol-specific integrations scattered through widgets; remote control only through generic key injection | file 10 |
| D-29 | MCP role | Optional MCP server for external control plus optional MCP client in the agent/REPL profile | Server only; client only; no MCP client | file 10 |
| D-30 | AHP role | Optional embedded AHP host plus optional AHP client mode; host is authoritative when enabled | Client only; host only; no embedded host | file 10 |
| D-31 | Protocol transports | MCP stdio locally + Streamable HTTP remotely; AHP JSON-RPC over WebSocket remotely + local IPC/message-port locally | stdio only; WebSocket only; all transports in every build | file 10 |
| D-32 | Default external-agent privileges | Inspect-only semantic/tree reads; mutations, input injection, process execution, file/network/secret access, exports, and lifecycle control require explicit scoped grants | Full control once protocol is enabled; read-only only | files 10, 14 |
| D-33 | Agent safety and audit | Human-in-the-loop approval for destructive/high-risk actions plus bounded redacted audit log and introspection UI | Trust MCP/AHP annotations; approvals optional; no protocol-specific audit | files 09, 10, 13 |
| D-34 | C++/Python protocol parity | Same control model, schemas, capability IDs, errors, and conformance suite in both implementations before stable 1.0 | Implement Python first; implement C++ first; allow undocumented divergence | files 10, 11, 12, 15 |
| D-35 | OD-01 package/release naming (completes the deferred half of D-25) | Per ADR-0005: project name **AVUI** retained; canonical package/release naming adopted — Python distribution `avui` on PyPI with import package and console script `avui` (frozen for the project lifetime), C++ source package `avui-cpp`, CMake package name `AVUI` with `AVUI::` export namespace and targets `avui_core`/`avui_render`/`avui_terminal`/`avui_config`/`avui_cli`/`avui_c`, C ABI header `<prefix>/include/avui/avui_c.h` with symbol prefix `avui_`, executables `avui-run`/`avui-host`/`avui-reset`, library basenames `libavui_core`/`libavui_terminal`/`libavui_config`/`libavui_c`, binding names (`avui-sys` + `avui` crates, `github.com/avui-project/avui-go`, C# `Avui`, Swift `Avui`/`CAvui`), schema-ID namespace `avui.<area>/v<major>` with `<schema-id>.schema.json` file names, and the reserved `AVUI_` environment-variable prefix; artifact versions stay literal `0.0.0` until release qualification, the first qualified release is `1.0.0`, and registry availability is re-verified immediately before first publication with the ADR-0005 §5 fallback rule | Force `avui3`; `avui2`/`avui3` distribution names; `avui-py`/`avui-cpp` as primary distribution names; lowercase `avui::` CMake namespace; vanity Go domain (`go.avui.dev`) as a dependency; `avui.org` project domain (unavailable) | §1.3.3; files 11, 12, 15 (ADR-0005) |

#### 1.2.2 Correction register (C-01 through C-12)

Each row records the original tension between the two uploaded drafts, the approved synthesis from [SRC-C §2], and the chapter files that realize it. Corrections override both source drafts wherever they conflict; neither source draft is itself ratified.

| ID | Topic | Tension between source drafts | Approved synthesis | Affected files |
|---|---|---|---|---|
| C-01 | Language/runtime scope | [SRC-A]/[SRC-B] are Python-only and curses-first; the approved scope adds C++17+, embeddable static/dynamic libraries, and many bindings. | One language-neutral architecture and conformance contract, plus two implementation specifications (AVUI/C++17+, AVUI/Python 3.11+). Shared artifacts: JSON Schema, golden display lists, event/command names, capability profile, config/snapshot schemas, requirement IDs, acceptance tests. | files 02, 11, 12 (all) |
| C-02 | Process isolation | [SRC-B] treats per-window process isolation as baseline; [SRC-A] favors a single asyncio-compatible runtime; mandatory process-per-window is too heavy for a general library and C++ embedding. | Isolation is capability- and policy-driven: default in-process runtime; optional worker threads; optional worker processes for untrusted/heavy providers; optional per-screen isolation for standalone deployments. Isolation boundaries are providers/commands/plugins, not every window. | files 03, 11 |
| C-03 | Concurrency model | [SRC-B] rejects asyncio as the core model; [SRC-A] uses an asyncio-compatible reactor. | Language-neutral rule: one UI writer + explicit runtime queue + scoped tasks/workers. Python exposes asyncio-native APIs with bounded thread/process executors; C++ exposes explicit `run_loop`, `post_to_ui`, `spawn_worker`, futures/coroutines where available. Neither permits widget-owned terminal threads. | files 03, 11, 12 |
| C-04 | Coordinates | [SRC-B] insists on `(row, col)` named fields; [SRC-A] uses `x, y, width, height`. | Public APIs use named structs `Point{x,y}` / `Size{width,height}` with documented terminal aliases `row=y`, `col=x`. Configs accept `{row, col, rows, cols}` or `{x, y, width, height}` and normalize to one internal model. | file 02 |
| C-05 | Declarative formats | YAML is canonical in both drafts; the approved scope requires YAML/JSON. | Data-model-first schema with normative JSON Schema. YAML 1.2 and JSON are equal input serializations: YAML is the ergonomic authoring format, JSON the machine/interop format. | file 07 |
| C-06 | Terminology | Components vs widgets vs screens/windows are used inconsistently across the drafts. | Canonical: Application, View, Overlay, Widget, Container, Provider, Model, Command, Backend. Aliases: Screen = View; Window = View/Frame/Overlay by context; Component = Widget. | file 02 |
| C-07 | Curses vs direct backends | Curses is practical for Python/POSIX but a poor fit for Windows, embedding, and C++ portability. | Backend-neutral core with reference backends: headless; POSIX terminfo/curses; direct ANSI/VT; Windows Console/ConPTY/VT. C++ must not require ncurses as the only path; Python ships curses + headless first, then direct VT/Windows backends. | files 04, 11, 12 |
| C-08 | Bindings | Not covered by the source drafts. | Stable C ABI: opaque handles, callbacks, serialized value envelopes, explicit destroy functions, UTF-8 buffers with lengths, versioned structs, error objects, no C++ exceptions across the ABI. Bindings: C first, then Rust, Go (cgo or pure-Go over IPC), C# P/Invoke, Swift C interop; out-of-process `avui-host` protocol for unsafe-hostile environments. | file 11 |
| C-09 | Agent-harness focus | The drafts target dashboards; the approved scope adds agent harnesses and interactive REPL/CLI sessions. | Agent/REPL profile on the generic framework: streaming transcript, prompt composer, approvals, tool-call inspector, diff viewer, task graph, cancellation model, session persistence, security prompts — built from ordinary widgets/providers, not a separate framework. | file 09 |
| C-10 | Tags | Legacy tags are styling/event/query conveniences; the approved scope makes tags a primary way to find, filter, and operate. | Elevate tags to a first-class tag algebra and tag operations API: live indexes, namespaces, query language, group commands, batch mutations, selection sets, provenance, and devtools. | file 08 |
| C-11 | Rendering purity | Both drafts agree on deterministic rendering, but process isolation and animation need clearer limits. | Rendering is deterministic for a fixed frame input; time-driven ticks and provider deltas are admitted only as explicit frame inputs. Paint remains pure; animation state changes only through scheduler ticks. | files 03, 04 |
| C-12 | Security trust wording | [SRC-B] says the config is trusted as code; [SRC-A] proposes restricted/inspect-only profiles. | Both kept and made precise: `inspect-only` = no execution; `restricted` = built-ins/allowlisted providers and no shell; `trusted` = explicit capabilities may execute. A config that declares commands is an executable artifact even in restricted mode. | files 06, 07, 14 |

#### 1.2.3 Change process for decisions and requirements

Decisions D-01 through D-34 and corrections C-01 through C-12 are ratified scope; decision rows appended after ratification (D-35 onward) enter the log only through the ADR process below. Reopening one is possible but deliberately costly, because downstream chapters cite them normatively.

1. **ADR requirement.** Reopening a decision or correction requires an Architecture Decision Record (ADR) that names the superseded D- or C-identifier, the new evidence, the affected canonical requirement IDs, the affected chapter files, and the migration impact. An ADR is approved through the same review gate that ratified the inventory; informal edits to the log or register are forbidden.
2. **Append-only registers.** The decision log and correction register are append-only after ratification. A reversed decision is recorded as a new row referencing the old one (for example, `D-35 supersedes D-16`); the original row is annotated `SUPERSEDED`, never rewritten or deleted.
3. **Requirement-ID version bump.** Requirement IDs are immutable (§1.1.3), so a semantic change forced by a reopened decision deprecates the affected IDs in place and issues new IDs; the traceability matrix records the supersession pair and bumps the normative statement version of each affected row. Editorial changes keep the ID and are logged only in the file version history.
4. **Traceability matrix update.** The traceability matrix (file 15) is updated in the same change set as the ADR. A change is incomplete — and must fail review — until the matrix, the affected requirement tables, and this chapter's log/register agree.

### 1.3 Traceability and Document Control

#### 1.3.1 Traceability policy

Every normative requirement in files 00–16 must trace to at least one approved provenance source: a retained inventory item (1–153), a new feature (`N-01..N-62`), or a decision (`D-01..D-34`) [SRC-C], or an orchestrator ratification (`[RAT §n]`) for binding drafting resolutions issued after inventory approval. Corrections (`C-01..C-12`) appear as provenance qualifiers where the requirement realizes an approved synthesis. **Orphan requirements are forbidden**: a requirement whose provenance field cannot name such a source is a drafting defect and fails the Stage 4 integration review.

Traceability is many-to-many: one requirement may cite several provenance sources, and one provenance source may fan out to many requirements (for example, D-34 fans out to parity requirements in files 10, 11, 12, and 15). The consolidated matrix in file 15 links each canonical ID to its provenance and to at least one acceptance scenario or verification artifact; "code exists" is not verification [SRC-B §13.6, SRC-A §36].

Verification methods use the four base methods **Test**, **Inspection**, **Analysis**, and **Demonstration** (consistent with ISO/IEC/IEEE 29148 practice). The verification-method field of a requirement row names one or more method-specific phrases from the registry below; every phrase maps to exactly one base method. The registry is closed: chapters may not invent unregistered phrases, and extending the registry is a governance change recorded in this file's version history and reflected in the file 15 matrix in the same change set (AVUI-DOC-011).

| Method-specific phrase | Base method |
|---|---|
| Specification review (including file-header lint and master-set lint) | Inspection |
| Traceability-matrix audit | Inspection |
| Delivery-pipeline inspection | Inspection |
| Build-target inspection | Inspection |
| API surface inspection | Inspection |
| Unit or property test | Test |
| Headless golden display-list test | Test |
| Schema validation test (including matrix schema check) | Test |
| Backend conformance suite | Test |
| Pseudo-terminal test with a VT parser | Test |
| Protocol conformance test (MCP/AHP) | Test |
| ABI conformance test | Test |
| Binding smoke test | Test |
| Conformance parity suite | Test |
| Profile conformance test | Test |
| Packaging/install test in CI | Test |
| CI matrix entry | Test |
| Build-matrix verification | Test |
| Acceptance scenario run (headless, replayable; includes CLI acceptance scenarios) | Test |
| Soak, fuzz, or failure-injection run | Test |
| Performance gate | Test |
| Threat-model or risk analysis | Analysis |
| Complexity or resource-bound analysis | Analysis |
| Documented manual procedure | Demonstration |

Each base method maps to the verification layers defined in [file 14, §15.5]; the file 15 matrix records the base method alongside the phrase for each canonical ID.

The governance requirements of this chapter, expressed in the mandatory five-field row format:

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-DOC-001 | Every normative statement in files 00–16 MUST carry an RFC 2119/8174 keyword and MUST bind to a canonical requirement ID either as a requirement row or as an explicit cross-reference. | Specification review (lint over master set) | core-1.0 | retained item 153 |
| AVUI-DOC-002 | Requirement IDs MUST use the grammar `AVUI-<AREA>-<NNN>` with an area code from the §1.1.3 registry, and MUST be tombstoned after publication — never reused, never reassigned. | Specification review; Traceability-matrix audit | core-1.0 | retained item 153; [SRC-B §0.3]; [RAT §1] |
| AVUI-DOC-003 | Every requirement table row MUST include exactly the five fields: canonical ID, normative statement, verification method, release applicability, and provenance. | Specification review; Schema validation test (matrix schema check) | core-1.0 | retained item 153; [RAT §1] |
| AVUI-DOC-004 | Release applicability MUST be exactly one of `core-1.0`, `staged-1.0`, `optional-capability`, or `deferred`, interpreted per [RAT §2]. | Schema validation test (matrix schema check) | core-1.0 | [RAT §2]; retained item 153 |
| AVUI-DOC-005 | Every requirement MUST trace to a retained item (1–153), an N-feature (N-01..N-62), a decision (D-01..D-34), or an orchestrator ratification ([RAT §n]); orphan requirements MUST NOT be merged. | Traceability-matrix audit (at Stage 4 gate) | core-1.0 | retained item 153 |
| AVUI-DOC-006 | The decision log and correction register MUST be append-only after ratification; reopening a decision MUST follow the ADR process of §1.2.3 including same-change-set matrix update. | Specification review (at change time) | core-1.0 | retained item 153 |
| AVUI-DOC-007 | Each master file MUST carry a version history block and review/approval metadata per §1.3.2. | Specification review (file-header lint) | core-1.0 | retained item 153; D-26 |
| AVUI-DOC-008 | The deliverable set MUST comprise the 17-file Markdown master set, a consolidated Markdown document, and a consolidated DOCX produced after the writing and review pipeline; the DOCX MUST be derived, never hand-edited. | Delivery-pipeline inspection | core-1.0 | D-26; [RAT §11] |
| AVUI-DOC-009 | The project name MUST be written "AVUI"; package/release naming MUST follow the canonical naming adopted by D-35 (ADR-0005) as recorded in §1.3.3, and frozen names MUST NOT be re-spelled. | Specification review | core-1.0 | D-25 |
| AVUI-DOC-010 | Provenance identifiers (`D-*`, `C-*`, `N-*`, retained item numbers, `DS:*`, `D01:*`) MUST NOT be used as canonical requirement IDs in any normative row. | Specification review (ID lint) | core-1.0 | [RAT §1]; retained item 153 |
| AVUI-DOC-011 | Requirement rows MUST use only verification-method phrases registered in §1.3.1, and any new phrase MUST be added to that registry in the same change set as the rows that use it. | Specification review; Schema validation test (matrix schema check) | core-1.0 | retained item 153; [RAT §1] |
| AVUI-DOC-016 | Every avui/DESIGN feature part MUST state, before its gap analysis, which parity layer each proposed capability is benchmarked against — rendering/text against rich, input/editing against python-prompt-toolkit, app-framework against textual, per the cross-layer assignments of DESIGN 01 — and MUST cite the upstream version pins in its header. | Specification review | core-1.0 | retained item 153; D-34; ratified from DESIGN 01 (2026-12-12) |
| AVUI-DOC-017 | For every proposed capability, the owning part MUST record a MIRROR or INVENT decision naming the mirrored reference contract or the native justification, a dual-runtime cost line, the ten-invariant filter check, and the deterministic-testability consequence; an INVENT decision MUST cite one of: an invariant violated by the upstream shape, a documented upstream wart, parity-proof difficulty across runtimes, or consumer demand. | Specification review; Traceability-matrix audit | core-1.0 | retained item 153; D-34; ratified from DESIGN 01 (2026-12-12) |
| AVUI-DOC-018 | Every deliberate non-adoption MUST be recorded in the owning part with its reason and a revisit trigger; a non-goal silently dropped from a part's scope MUST be treated as a drafting defect. | Specification review | core-1.0 | retained item 153; ratified from DESIGN 01 (2026-12-12) |
| AVUI-DOC-019 | A DESIGN-proposed feature MUST satisfy all twelve quality-bar rows of DESIGN 01 before its progress-matrix row may become Done: both-runtime tests, byte-stable shared corpora, headless goldens, record/replay where the feature touches data streams, regenerated references, an accurate per-ID matrix row, ADR-0010/0011 ceilings, degradation-ladder rows, keyboard-only operability, enumerated structured failures with fatal-propagation and teardown tests, capability-truth manifest/profile/doctor updates, and local-only verification. | Traceability-matrix audit; Specification review | core-1.0 | retained items 4, 27, 151, 153; D-34; ratified from DESIGN 01 (2026-12-12) |
| AVUI-DOC-020 | Ratification of a DESIGN part MUST assign provenance to every proposed row (orphan rows MUST NOT merge, per AVUI-DOC-005) and MUST be preceded by an accepted ADR for any change that reopens a ratified decision or correction, revises a performance ceiling, adds a new public API family, extends the requirement-area registry, or changes platform or verification scope; semantic changes deprecate affected IDs in place and issue new IDs per the governance lifecycle. | Specification review; Traceability-matrix audit | core-1.0 | retained item 153; [RAT §1]; ratified from DESIGN 01 (2026-12-12) |

#### 1.3.2 Document control

The specification version is `1.0.0-draft.0` [RAT §11]. The Markdown master set is the single source of truth and lives at `/mnt/agents/output/avui_final_spec/` as files `00-governance.md` through `16-appendices.md`. Two consolidated artifacts are derived from it after the writing and review pipeline [RAT §11]:

- Consolidated Markdown: `/mnt/agents/output/AVUI_final_specification.agent.final.md`
- Consolidated Word document: `/mnt/agents/output/AVUI_final_specification.docx`

The DOCX is the default delivery format per D-26 and the delivery stage of the project plan; it is generated from the approved master set in one conversion step and is never edited directly. If the consolidated files and the master set disagree, the master set wins and the consolidated artifacts are regenerated.

Each master file carries a document-control block with: document version (SemVer, shared across the set), status (`draft` / `in-review` / `approved`), last-change date, change summary, affected canonical requirement IDs, and reviewer/approver identity. A file's version history block records every merged change; approvals are recorded per file, and the set is approved only when all 17 files are approved and the file 15 traceability matrix is complete. The staged writing pipeline (inventory, approval gate, architecture lock, parallel drafting, integration review, formatting/delivery) defines the review gates at which these metadata fields transition.

#### 1.3.3 Release naming rule

Per D-25 and D-35 (ADR-0005), the project name is **AVUI** and is used consistently across all chapters, schemas (`avui.app/v1`, `avui.snapshot/v1`), control addresses (`avui://`), and CLI examples. Package and release naming is no longer open: D-35 (ADR-0005, closing open decision OD-01 of [file 15, §16.5.2]) adopted the canonical naming — the Python distribution `avui` on PyPI with the import package and console script `avui` frozen for the project lifetime, the C++ source package `avui-cpp`, the CMake package name `AVUI` with the `AVUI::` export namespace, the C ABI header `<prefix>/include/avui/avui_c.h` with the `avui_` symbol prefix, the binding/package names, library basenames, executable names, schema-file conventions, and reserved-path rows of the ADR-0005 canonical naming table, and the schema-ID namespace `avui.<area>/v<major>`. Artifact versions remain literal `0.0.0` until release qualification; the first qualified release is `1.0.0`; registry availability is point-in-time evidence and is re-verified immediately before first publication, applying the ADR-0005 §5 fallback rule if a name was taken. The descriptive labels "AVUI/C++" and "AVUI/Python" remain the implementation labels used across the chapters; they are not package names and carry no normative deployment meaning.
### 1.4 Version History

| Version | Date | Change summary | Affected canonical requirement IDs | Reviewer / approver |
|---|---|---|---|---|
| 1.0.0-draft.0 | 2026-09-01 | Stage 4 integration consistency pass: version-history block added per AVUI-DOC-007 (this chapter previously carried none), and verification-method fields normalized to the §1.3.1 registry (8 rows: `traceability-matrix audit` and `matrix schema check` variants mapped to `Traceability-matrix audit` and `Schema validation test (matrix schema check)`; `file-header lint`/`ID lint` folded into qualified `Specification review` phrases; trailing qualifiers parenthesized). No normative statement, applicability, or provenance changed. | AVUI-DOC-002, AVUI-DOC-003, AVUI-DOC-004, AVUI-DOC-005, AVUI-DOC-006, AVUI-DOC-007, AVUI-DOC-010, AVUI-DOC-011 | integration swarm / orchestrator |
| 1.0.0-draft.1 | 2026-12-12 | R0 governance batch: ratified the five DESIGN 01 process rows AVUI-DOC-016…020 into §1.3.1 (statements/verification/applicability verbatim; provenance qualified "ratified from DESIGN 01 (2026-12-12)"); no verification-registry extension needed; spec version bumped to 1.0.0-draft.1 across the 17-file set. | AVUI-DOC-016, AVUI-DOC-017, AVUI-DOC-018, AVUI-DOC-019, AVUI-DOC-020 | R0 governance batch / orchestrator |
