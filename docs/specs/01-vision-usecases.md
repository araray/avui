## 2. Vision, Use Cases, and Product Scope

**Document control:** version `1.0.0-draft.1`; status: draft; master file `01-vision-usecases.md` of the 17-file Markdown master set; depends on file 00; feeds files 02–16, which cite this chapter's scope statements as rationale.

This chapter fixes what AVUI is, whom it serves, what it must do, and where its boundaries lie. It uses the canonical terminology (Application, View, Overlay, Widget, Container, Provider, Model, Binding, Command, Backend, Canvas, Cell, DisplayList, DamageSet, FocusManager, Theme, Registry) as defined in [file 02] without redefining it. Mechanism requirements — protocol mechanics, API signatures, configuration keys, layout algorithms, security policy — are owned by files 03 through 14 and only cross-referenced here. This chapter owns the normative product-scope requirements in Tables 2.2, 2.6, 2.7, and 2.9; other capability statements are scope claims whose testable requirements live in the cited owning chapter.

### 2.1 Product Vision and Design Principles

#### 2.1.1 Product vision

> **Vision statement.** AVUI is a general-purpose terminal user interface (TUI) framework for building rich, responsive, data-driven text applications, usable both as a library embedded in host application code and as a standalone CLI runner that executes declarative application definitions, with engineering discipline — deterministic rendering, safe command execution, bounded resources, and least-privilege external control — treated as a product feature rather than an afterthought. [SRC-A §4.1; SRC-C §1.1]

The framework targets applications that benefit from terminal deployment but need more structure than ad-hoc terminal loops: dashboards, monitors, log viewers, control consoles, forms, process viewers, embedded text interfaces, operational tools, and — as a first-class specialization — agent harnesses and interactive REPL/CLI sessions [SRC-C §1.1, C-09]. It serves small utilities and complex multi-view applications alike, without forcing authors to coordinate terminal initialization, subwindows, input decoding, focus, resize, polling loops, or color-pair allocation by hand [SRC-A §4.1].

Six scope pillars follow from the approved inventory and bind every downstream chapter:

1. **Dual delivery form.** One semantic core is exposed as an embeddable library and as a standalone CLI runner for declarative application files (retained items 1, 2, 5) [SRC-C §1.1].
2. **Declarative-capable.** YAML 1.2 and JSON are equal input serializations of one data-model-first schema; YAML is the ergonomic authoring format and JSON the machine/interop format [SRC-C C-05, D-03]. The schema is defined in [file 07]. The standalone CLI runs a complete application from a declarative file in either serialization of the versioned data model, and a YAML-only dialect is not reintroduced; the normative CLI requirements are owned by [file 07, §8.6].
3. **Command data sources.** Executing local commands and structuring their output is a retained, hardened core capability: argv-list execution by default, no shell by default, total parsers, bounded buffers, and explicit scheduling and backpressure [SRC-C D-14; SRC-B §6]. The mechanism is defined in [file 06].
4. **Tags and selectors as primary operators.** Tags are a first-class algebra with live indexes, selection sets, and group operations, not a styling convenience [SRC-C C-10, D-13]. The grammar is owned by [file 08].
5. **Agent-harness and REPL specialization.** Agent sessions are served by a profile of ordinary widgets and providers — not a separate framework [SRC-C C-09, D-12] — specified in [file 09].
6. **Dual implementations and bindings.** One language-neutral normative architecture is realized by AVUI/C++17+ and AVUI/Python 3.11+, with bindings for C, Rust, Go, C#, and Swift over a stable C ABI [SRC-C C-01, D-01, C-08, D-07].

AVUI succeeds the legacy AVUI and AVUI2 codebases. Concepts that proved useful — tagged views and widgets, central lifecycle ownership, typed events, themes, command-backed data sources, runnable declarative layouts — remain recognizable; the unsafe legacy patterns (background-thread rendering, broadcast input routing, duplicate YAML dialects, serialized callables, shell-by-default execution, direct curses coupling in widgets, import-time global side effects, ambiguous mixed state enums, unbounded buffers) are explicitly not compatibility requirements [SRC-A §5.3, §5.4; SRC-C §1.1]. The migration mapping is owned by [file 15, §16.5].

Optionally, an AVUI application MAY expose itself to external AI agents through the MCP and AHP control plane (per AVUI-CTL-001); this layer is disabled by default and independently removable [SRC-C N-46, D-27]. Its scope is stated in §2.3.3 and its requirements are owned by [file 10].

#### 2.1.2 Design principles

The principles in Table 2.1 are the merged, ratified principle set of the two source drafts [SRC-B §1.4; SRC-A §4.2] as amended by the approved corrections. Each principle names the chapter that turns it into testable requirements.

**Table 2.1 — Design principles**

| # | Principle | Statement | Realized in | Provenance |
|---|---|---|---|---|
| P-1 | Single-writer terminal discipline | Exactly one runtime context writes to the terminal; workers compute, fetch, parse, and supervise subprocesses but never draw. | [file 03, §4.2] | [SRC-B §2.2; SRC-A §10.4]; retained item 14 |
| P-2 | Backend neutrality | Widget and layout logic never depends on curses objects, terminal constants, or backend handles; all platform behavior sits behind the Backend contract and capability profile. | [file 04, §5.1] | [SRC-C C-07, D-10]; retained item 23 |
| P-3 | Deterministic rendering | The display list is a pure function of view model, geometry, resolved style, and capabilities; time ticks and provider deltas enter only as explicit frame inputs. | [file 04, §5.2] | [SRC-C C-11]; retained item 40 |
| P-4 | Safety by default | Configuration is data, not code; shell execution is off by default; untrusted output never influences terminal state; unknown declarative files run restricted. | [file 07, §8.4; file 14, §15.2] | [SRC-C C-12, D-20]; retained item 152 |
| P-5 | Declarative and imperative parity | Any core capability available in code is representable declaratively where serialization is meaningful, without arbitrary code execution. | [file 07, §8.1] | [SRC-C C-05]; retained item 109 |
| P-6 | Dual-language parity | C++ and Python implementations share one conformance contract; divergences exist only as machine-readably declared capability differences. | [file 15, §16.2.2] | [SRC-C C-01, D-34, N-07] |
| P-7 | Bounded resources | Every queue, buffer, frame, allocation, retry, and grammar has a declared bound with visible drop accounting; silent data loss is a defect. | [file 06, §7.5; file 14, §15.4] | [DS:G7]; retained items 13, 100 |
| P-8 | Testability as architecture | All core behavior runs against a headless backend with deterministic events, fake clocks, and golden display-list snapshots. | [file 04, §5.1.4; file 14, §15.5] | retained items 4, 27 |

Two consequences are worth stating at vision level. Terminal restoration is the highest-priority reliability obligation — after normal exit, cancellation, exceptions, signals, and partial startup failure — with diagnostics printed only after restoration (requirements in [file 14, §15.1.3]) [DS:API-001/002; D01:REL-001]. And responsiveness is default behavior: idle applications consume no repaint work, and blocking work moves off the UI path to bounded executors [D01:DP-07, D01:DP-08].

#### 2.1.3 Explicit non-goals

The following are out of scope for the first stable release. Each non-goal is recorded with its approved decision so that rejected legacy positions cannot be silently resurrected; reopening one requires the ADR process of [file 00, §1.2.3].

- **No full CSS cascade.** Styling is semantic tokens, typed style objects, and bounded selectors only; browser-grade selector specificity, inheritance, and cascade are rejected [SRC-C D-17]. The normative styling model is owned by [file 04, §5.5].
- **No bundled VT emulator in v1.** A terminal-in-a-pane (pty) widget is deferred to a future gated component; the backend boundary is kept compatible so the component remains possible [SRC-C D-24]. Boundary requirements live in [file 04, §5.1].
- **No full bidirectional text in the first release.** Bidi limits are documented, and cursor/selection APIs are shaped so future bidi support is not foreclosed [SRC-C D-23]; see [file 04, §5.3.2].
- **No mandatory process-per-window.** The legacy position that every view runs in its own process is rejected; isolation is capability- and policy-driven with providers, commands, and plugins as the first-class isolation boundaries [SRC-C C-02, D-08]; see [file 03, §4.2.5].
- **No Python-only or curses-only scope.** Both source drafts were Python-only and curses-first; the approved scope is a language-neutral architecture with C++17+ and Python 3.11+ realizations and a backend family in which curses is one optional backend [SRC-C C-01, C-07].
- **No YAML-only configuration.** The legacy YAML-only posture is superseded: JSON is a first-class serialization of the same data model [SRC-C C-05, D-03].
- **No Windows tier-2.** Windows is a first-class target with documented tiering, not a best-effort port [SRC-C D-11, N-32]; the tier matrix is Table 2.8.
- **Not a desktop GUI toolkit.** No pixel graphics, arbitrary font rendering, or native-widget replacement is attempted [SRC-A §7.2].
- **No transparent execution of untrusted pipelines.** A config that declares commands is an executable artifact and is treated as such [SRC-C C-12, D-20]; see [file 14, §15.2].
- **No sandboxing guarantee for in-process plugins and commands.** Plugins are trusted code; sandbox hooks are an integration point, not a security boundary. This non-protection is documented because an undocumented limitation is indistinguishable from a vulnerability [SRC-B §14.2; SRC-C N-37].
- **No mandatory distributed state or multi-user synchronization.** External-host-authoritative state exists only inside the optional AHP adapter [SRC-C N-54; file 10].
- **No promise of identical behavior across every terminal.** Capability-gated degradation with documented tiers is the contract instead [SRC-A §7.2; retained item 149].

**Table 2.2 — Normative product-scope requirements (vision and boundaries)**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-ARCH-001 | AVUI MUST be specified as one language-neutral normative architecture realized by exactly two implementation specifications, AVUI/C++17+ and AVUI/Python 3.11+, sharing the conformance artifacts defined in [file 15]; the Python-only, curses-first scope of the source drafts MUST NOT apply. | Specification review; Conformance parity suite | core-1.0 | [SRC-C C-01, D-01, N-01] |
| AVUI-ARCH-002 | The framework MUST be deliverable in two forms over one semantic core: an embeddable library wired into host application code, and a standalone CLI runner executing declarative application files. | Headless golden display-list test (mode equivalence scenario) | core-1.0 | [SRC-C §1.1]; retained items 1, 2, 5 |
| AVUI-ARCH-003 | AVUI MUST support four execution modes — embedded imperative, standalone declarative runner, hybrid, and headless deterministic — such that identical view models produce identical display lists in headless and interactive modes, per [file 03, §4.1]. | Headless golden display-list test | core-1.0 | retained items 1–5 |
| AVUI-ARCH-004 | Process isolation MUST be capability- and policy-driven; a mandatory process-per-window topology MUST NOT be the default or required execution model, per [file 03, §4.2.5]. | Specification review (cross-check against [file 03]) | core-1.0 | [SRC-C C-02, D-08] |
| AVUI-ARCH-005 | The first stable release MUST NOT bundle a VT-emulator (terminal-in-a-pane) widget. | Specification review | core-1.0 | [SRC-C D-24] |
| AVUI-ARCH-008 | The backend boundary specified in [file 04, §5.1] MUST remain compatible with a future gated terminal-in-a-pane component. | Specification review | deferred | [SRC-C D-24] |
| AVUI-ARCH-006 | Full bidirectional text MUST NOT be claimed in the first release, and cursor/selection APIs MUST NOT be byte-offset-only, per [file 04, §5.3.2]. | Specification review; API surface inspection | core-1.0 | [SRC-C D-23] |
| AVUI-ARCH-007 | Styling MUST be limited to semantic tokens, typed style objects, and bounded selectors; a full CSS-like cascade MUST NOT be implemented, per [file 04, §5.5]. | Specification review (cross-check against [file 04]) | core-1.0 | [SRC-C D-17] |

### 2.2 Personas and Stakeholders

#### 2.2.1 Persona table

Table 2.3 defines the personas the specification serves. The first six are the approved persona set; the operator and security-reviewer rows are retained stakeholders from the source drafts whose needs constrain every persona-facing surface [SRC-A §6.1].

**Table 2.3 — Personas and stakeholders**

| Persona | Description and primary goal | Main deliverable form | Provenance |
|---|---|---|---|
| Application developer | Embeds AVUI as a library in a C++ or Python host that owns `main`, logging, and business logic; wants predictable lifecycle, extensible widgets, and no global side effects. | C++/Python library | [SRC-A §6.1]; [SRC-C N-04] |
| Declarative tool author | Builds dashboards and operational tools by writing YAML/JSON application files and registering providers and commands, without writing framework plumbing. | Declarative files + CLI runner | [SRC-A §6.1]; [SRC-C §1.1, C-05] |
| Agent-harness builder | Builds chat-style agent frontends, interactive REPLs, and approval-driven tool consoles on the agent-repl profile. | Library + profile + reference apps | [SRC-C C-09, N-08–N-19] |
| External AI agent operator | Operates an AVUI application remotely through the MCP/AHP control plane under scoped, consented capabilities. | Protocol adapters (optional) | [SRC-C N-46–N-62] |
| Binding consumer | Drives AVUI from C, Rust, Go, C#, or Swift hosts, in-process over the C ABI or out-of-process via `avui-host`. | Bindings + C ABI | [SRC-C C-08, D-06, D-07] |
| Framework contributor | Extends or maintains AVUI itself: backends, widgets, providers, conformance artifacts. | Source tree + conformance suite | [SRC-A §6.1 (maintainer)] |
| End user / operator | Interacts with finished applications by keyboard and pointer; depends on responsive updates, honest staleness indicators, and terminal restoration after failure. | Finished applications | [SRC-A §6.1] |
| Security reviewer | Audits trust boundaries among config files, providers, plugins, commands, and external agents; needs the threat model and audit surfaces to be explicit. | [file 14] artifacts | [SRC-A §6.1; SRC-C N-36–N-40] |

#### 2.2.2 API surfaces and trust posture

Each persona touches a defined subset of the API surface and is assigned a default trust posture. Postures preview the profile semantics of [file 07, §8.4] and the permission matrix of [file 14, §15.2]; this chapter assigns posture, those chapters make it enforceable.

**Table 2.4 — Persona to API-surface and trust-posture mapping**

| Persona | API surfaces touched | Default trust posture | Owning chapters |
|---|---|---|---|
| Application developer | Runtime API, Widget/Provider/Command registries, embedding contract, TerminalSession acquisition | Trusted in-process code; host retains ownership of process-global concerns | [file 03; file 11, §12.2; file 12] |
| Declarative tool author | `avui.app/v1` schema, CLI (`run`, `validate`, `explain-layout`), profiles | Untrusted by default: unknown files run restricted/inspect-only; command-declaring configs are executable artifacts | [file 07, §8.4; file 14, §15.2] |
| Agent-harness builder | agent-repl profile widgets, streaming providers, approval overlay, session persistence | Trusted application code; tool/agent output is untrusted data | [file 09; file 06, §7.5] |
| External AI agent operator | Protocol-neutral control plane via MCP/AHP adapters only | Deny-by-default, inspect-only baseline; scoped grants with human consent and audit | [file 10, §11.7; file 14, §15.2.5] |
| Binding consumer | Stable C ABI, `avui-host` framed protocol | ABI boundary is a trust and lifetime boundary; no C++ exceptions cross it | [file 11, §12.3]; [RAT §7] |
| Framework contributor | Internal APIs, conformance corpus, golden display lists | Trusted; changes gated by the parity suite and traceability review | [file 15] |
| End user / operator | Keymaps, commands, dialogs, approval overlays | Authenticated local operator; pasted and provider-supplied content is untrusted input | [file 04, §5.6; file 09, §10.3] |
| Security reviewer | Audit logs, capability policy engine, introspection UI, threat model | Read-mostly; audit surfaces are normative product features | [file 10, §11.7–11.8; file 14, §15.2] |

The trust asymmetry in Table 2.4 is deliberate: code authors are trusted, documents are not, data is never trusted, and external agents are granted less than either. This implements the inherited two-boundary model — configuration is executable when it can run commands, and provider output never influences terminal state [SRC-B §14; SRC-C C-12].

### 2.3 Use Cases

#### 2.3.1 Core use-case matrix

Table 2.5 maps the retained execution-mode use cases and the inherited application-class use cases to the capabilities they require. "Owning files" names the chapters whose requirements realize each capability; this section asserts only that the use case is in scope.

**Table 2.5 — Use-case to capability matrix**

| Use case | Summary | Required capabilities | Modes | Owning files | Provenance |
|---|---|---|---|---|---|
| UC-01 Embedded imperative library | Host application constructs Applications, Views, and Widgets in code and owns the process. | Explicit startup/shutdown, no import-time side effects, embedding contract, multiple apps per process | Embedded | 03, 05, 11, 12 | retained items 1, 6, 8; [SRC-C N-04] |
| UC-02 Standalone declarative runner | Complete application launched from a versioned YAML/JSON file by the CLI. | `avui.app/v1` schema, validation before terminal mode, registered providers/commands, trust profiles | Declarative | 07, 06 | retained items 2, 109; [SRC-C C-05] |
| UC-03 Hybrid application | Declarative shell wiring code-registered actions and providers. | Namespaced references, registries, no serialized callables, schema-identical loaders in both languages | Hybrid | 07, 13 | retained item 3; [SRC-C N-26] |
| UC-04 Headless CI / screenshot | Layout, event, and rendering verification without a real terminal; deterministic cell snapshots for CI and documentation. | Headless backend, fake clock, scripted input, golden display lists, record/replay | Headless | 04, 13, 14, 15 | retained items 4, 27; [SRC-C N-35] |
| UC-05 System dashboard / monitor | CPU, memory, storage, network, and process panels with periodic refresh, sorting, filtering, drill-down. | Command providers, parser matrix, bounded ring buffers, Table/ListView virtualization, freshness states | Any | 05, 06 | [D01:UC-01; SRC-C §1.1, D-14] |
| UC-06 Log viewer | Follow streams with bounded history, search, pause, copy, export. | File-tail/stream providers, drop accounting, TextView follow/tail, export path | Any | 05, 06, 13 | [D01:UC-02]; retained items 100, 122 |
| UC-07 Administrative console / forms | Forms and tables driving safe actions with confirmations and progress. | TextInput validation, Dialog modality, semantic commands, approval hooks, operator audit log | Any | 04, 05, 13 | [D01:UC-03]; [SRC-C N-40] |
| UC-08 Process viewer / operational tool | Live `ps`-style tables refreshed by command providers with selection preserved across updates. | argv providers, upsert merge with stable keys, interval-from-completion scheduling, overlap policy | Any | 06, 05 | [SRC-C §1.1]; retained items 82, 95–96 |

Mode equivalence is itself a scope guarantee: one semantic core serves all four execution modes, so a dashboard developed imperatively can be snapshot-tested headlessly and repackaged declaratively without semantic change (retained item 5; AVUI-ARCH-003).

#### 2.3.2 Agent harness and interactive REPL/CLI sessions

Agent-facing interfaces — streaming chat transcripts, prompt composers, approval overlays, tool-call inspectors, diff review, task graphs — are a first-class use-case family, elevated from the dashboard-only center of the source drafts [SRC-C C-09]. The specialization is realized as the agent-repl profile: a reusable widget set plus provider and command conventions composed from the ordinary widget catalog, streaming primitives, and profile mechanism, never a separate framework [SRC-C D-12; file 09, §10.1]. Session concerns generic dashboards lack — cancellation chords separating interrupt-agent from quit, opt-in transcript persistence, approval-driven tool execution — are profile behaviors with requirements in [file 09, §10.4] [SRC-C N-14, N-15, D-19].

**Table 2.6 — Normative scope requirements (agent/REPL profile)**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-AGT-001 | The agent-harness and REPL/CLI specialization MUST be implemented as a profile of ordinary widgets, providers, and commands on the generic core, per [file 09]; a separate agent framework MUST NOT be introduced. | Specification review; Profile conformance test | staged-1.0 | [SRC-C C-09, D-12, N-27]; [RAT §2] |

#### 2.3.3 External-agent-controlled tools

An AVUI application MAY be exposed to external AI agents through the optional MCP and AHP control plane (AVUI-CTL-001) [SRC-C N-46]. Three scope decisions govern this use case. Architecture: a stable protocol-neutral fine-grained control plane is specified first, and MCP and AHP exist only as adapters over it — never as separate back doors [SRC-C D-28; file 10, §11.2]. Availability: the layer is built in but disabled by default, explicitly enabled by the application author and/or user, and independently removable from minimal embedded builds [SRC-C D-27]. Authority: the default posture is deny-by-default, inspect-only reads; mutations, input injection, process execution, file/network/secret access, exports, and lifecycle control each require explicit scoped grants; dangerous operations route through the same human approval overlay as local actions; and enabling a protocol grants no authority beyond the exposing application [SRC-C D-32, D-33, N-62].

Protocol baselines are pinned at MCP specification 2026-07-28 and AHP specification 0.8.0 [RAT §3]; adapter semantics, transports, capability grants, consent, and audit are owned by [file 10], with the threat model in [file 14, §15.2.5].

**Table 2.7 — Normative scope requirements (agent-facing use cases)**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-CTL-001 | External-agent control via MCP and AHP MUST be an optional adapter layer over the protocol-neutral control plane, disabled by default and independently removable for minimal builds, per [file 10]. | Specification review; Build-target inspection | optional-capability | [SRC-C N-46, D-27, D-28] |
| AVUI-CTL-002 | The default external-agent posture MUST be deny-by-default with inspect-only semantic/tree reads; every mutation, input injection, process execution, file/network/secret access, export, and lifecycle operation MUST require an explicit scoped grant, per [file 10, §11.7]. | Protocol conformance test | optional-capability | [SRC-C N-56, D-32] |

### 2.4 Platform, Language, and Binding Scope

#### 2.4.1 Dual-language scope

The normative architecture in files 02–10 is language-neutral, realized by two implementation specifications: AVUI/C++17+ in [file 11] and AVUI/Python 3.11+ in [file 12] [SRC-C C-01, D-01, N-01]. Drift is controlled by shared conformance artifacts rather than editorial discipline: one normative JSON Schema for configuration and snapshots, canonical golden display lists, a language-neutral event/command reference, the terminal capability profile JSON, shared Unicode and parser corpora, and one acceptance suite [SRC-C N-02, N-07]. Divergence is permitted only as machine-readably declared capability differences, and no stable 1.0 ships until both implementations pass the same conformance suite [SRC-C D-34; file 15, §16.2.2].

#### 2.4.2 Language floors

The C++ realization targets a C++17 core; C++20/23 facilities (for example coroutines) are optional extensions placed behind feature macros so the core remains buildable at the floor [SRC-C D-04; file 11, §12.1.3]. Unicode correctness dependencies are permitted, and C++ may use ICU or reviewed bundled tables [SRC-C D-22]. The Python realization requires Python 3.11 or later with a fully typed public API; optional use of the C++ core through bindings is permitted but never required for a pure-Python install [SRC-C D-21, N-06; file 12, §13.1.2].

#### 2.4.3 Binding scope

*This section is a non-normative scope preview. The binding mechanics summarized here — the C ABI contract, the per-language binding mechanisms, and the `avui-host` protocol — are owned by [file 11, §12.3], which is authoritative; if this preview and file 11 disagree, file 11 wins.*

Bindings are built on a stable C ABI: opaque handles, explicit destroy functions, UTF-8 buffers with lengths, callback trampolines, versioned structs, structured error objects, and no C++ exceptions, STL ownership, or C++ type layout across the boundary [SRC-C C-08, D-06; RAT §7]. C is the canonical generated binding; Rust, C#, and Swift bind in-process over the C ABI; Go supports cgo in-process and a pure-Go out-of-process host binding, the latter recommended for isolation-sensitive applications [SRC-C D-07; RAT §7]. The out-of-process `avui-host` mode uses a framed protocol over stdio or sockets so hosts that cannot tolerate ABI/lifetime hazards still get the full control surface [SRC-C N-05, D-06]. ABI evolution is additive within a major version [RAT §7].

#### 2.4.4 Platform tier matrix

Linux, macOS, and Windows are first-class platforms; the legacy POSIX-first and Windows-best-effort postures are rejected [SRC-C C-07, D-11]. Windows is tiered by mechanism: VT mode preferred, ConPTY for hosted child sessions, legacy console API as documented fallback, with console input events and polling replacing signal assumptions [SRC-C N-32; file 04, §5.1.5]. Degraded environments are supported by contract: `TERM=dumb` refuses interactive mode or offers render-once/plain-text output, and SSH/tmux/screen sessions degrade under short probe timeouts instead of hanging (retained items 30, 31).

**Table 2.8 — Platform and language tier matrix**

| Target | Tier / applicability | Scope notes | Verification | Provenance |
|---|---|---|---|---|
| AVUI/C++17+ core | core-1.0 | Language floor; no terminal dependency in `avui_core` | Conformance parity suite | [SRC-C D-04, N-03] |
| C++20/23 extensions | optional-capability | Behind feature macros only | Build-matrix inspection | [SRC-C D-04] |
| AVUI/Python 3.11+ | core-1.0 | Typed public API; asyncio-native runtime | Conformance parity suite | [SRC-C D-21, N-06] |
| C binding | staged-1.0 | Canonical generated binding over the C ABI | ABI conformance test | [SRC-C C-08, D-06]; [RAT §7] |
| Rust binding | staged-1.0 | Crate over the C ABI | Binding smoke tests | [SRC-C D-07] |
| Go binding | staged-1.0 | cgo in-process or pure-Go over `avui-host`; pure-Go host recommended for isolation-sensitive hosts | Binding smoke tests; protocol conformance | [SRC-C D-07, N-05]; [RAT §7] |
| C# binding | staged-1.0 | P/Invoke over the C ABI | Binding smoke tests | [SRC-C D-07] |
| Swift binding | staged-1.0 | C interop over the C ABI | Binding smoke tests | [SRC-C D-07] |
| Linux | First-class platform | POSIX terminfo/curses and direct ANSI/VT backends | Backend conformance suite; CI matrix | [SRC-C C-07, D-10] |
| macOS | First-class platform | Same POSIX backend family; platform snapshot paths per [RAT §8] | Backend conformance suite; CI matrix | [SRC-C C-07] |
| Windows — VT mode | First-class platform (preferred) | Windows Terminal/ConPTY-capable VT path | Backend conformance suite; CI matrix | [SRC-C D-11, N-32] |
| Windows — ConPTY | First-class, scenario-scoped | Hosted child terminal sessions | Pseudo-terminal test with a VT parser | [SRC-C N-32]; retained item 29 |
| Windows — legacy console API | Documented fallback tier | Console input events for resize/mouse; polling where signals are absent; no fake `SIGWINCH` assumptions | Backend conformance suite | [SRC-C N-32]; retained item 29 |
| `TERM=dumb` | Degraded environment | Interactive mode refused, or render-once/plain-text mode offered | CI matrix entry (mandatory) | retained item 30; [DS:PORT-001] |
| SSH / tmux / screen | Degraded-capable environment | Short probe timeouts; capability degradation without hangs | Failure-injection run; CI matrix | retained item 31 |

**Table 2.9 — Normative scope requirements (platform, language, bindings)**

| Canonical ID | Normative statement | Verification method | Release applicability | Provenance |
|---|---|---|---|---|
| AVUI-CPP-001 | The C++ realization MUST build its core at C++17; C++20/23 facilities MAY be offered only as optional extensions behind feature macros, per [file 11, §12.1.3]. | Build-matrix verification | core-1.0 | [SRC-C D-04] |
| AVUI-PY-001 | The Python realization MUST require Python 3.11 or later, and MUST NOT require the C++ core for a pure-Python install, per [file 12, §13.1.2]. | Packaging/install test in CI | core-1.0 | [SRC-C D-21, N-06] |
| AVUI-ABI-001 | Bindings for C, Rust, Go, C#, and Swift MUST be provided over the stable C ABI, with an optional out-of-process `avui-host` mode for hosts that cannot share ABI/lifetime hazards, per [file 11, §12.3]. | ABI conformance test; Protocol conformance test | staged-1.0 | [SRC-C C-08, D-06, D-07, N-05] |
| AVUI-PORT-001 | Linux, macOS, and Windows MUST be first-class platforms with the documented Windows tiering of Table 2.8; a best-effort Windows tier-2 posture MUST NOT be reinstated. | Backend conformance suite; CI matrix entry | core-1.0 | [SRC-C D-11, N-32]; retained item 29 |
| AVUI-PORT-002 | Degraded environments MUST behave per contract: `TERM=dumb` refuses interactive mode or offers render-once/plain-text mode, and SSH/tmux/screen sessions degrade under bounded probe timeouts, per [file 04, §5.1.6]. | CI matrix entry (including `TERM=dumb`); Soak, fuzz, or failure-injection run | core-1.0 | retained items 30, 31 |
### 2.5 Version History

| Version | Date | Change summary | Affected canonical requirement IDs | Reviewer / approver |
|---|---|---|---|---|
| 1.0.0-draft.0 | 2026-09-01 | Stage 4 integration consistency pass: version-history block added per AVUI-DOC-007 (this chapter previously carried none), and verification-method fields normalized to the [file 00, §1.3.1] registry (7 rows: case variants capitalized; `failure-injection run` → `Soak, fuzz, or failure-injection run`; `Specification review of [file NN]` → `Specification review (cross-check against [file NN])`; non-parenthesized qualifiers parenthesized). No normative statement, applicability, or provenance changed. | AVUI-ARCH-001, AVUI-ARCH-004, AVUI-ARCH-007, AVUI-AGT-001, AVUI-CTL-001, AVUI-ABI-001, AVUI-PORT-002 | integration swarm / orchestrator |
| 1.0.0-draft.1 | 2026-12-12 | Version bump to 1.0.0-draft.1 (R0 governance batch); no normative change in this file. | (none — version bump only) | R0 governance batch / orchestrator |
