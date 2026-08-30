# AVUI implementation progress matrix

**Status date:** 2026-08-30
**Scope:** every canonical requirement row currently checked into
`docs/specs/00-governance.md` through `docs/specs/09-agent-repl-profile.md`.

The checked-in specification contains **342 canonical requirements in 25
areas**. This matrix accounts for all 342. Contiguous IDs are grouped only when
they have the same implementation status and remaining work; no requirement is
omitted. Files 10–16 are not present yet, so work owned exclusively by those
chapters is listed separately as spec-gated rather than guessed.

This is an engineering status document, not a claim that the draft
specification has completed its review process. “Done” means implemented and
covered by the current automated suite in both realizations when the
requirement applies to both.

## Legend

| Status | Meaning |
|---|---|
| **Done** | Implemented and covered by automated tests. |
| **Partial** | A real implementation exists, but one named clause, platform, or realization remains. |
| **Active** | The next dependency-ordered implementation slice is in progress. |
| **Not started** | No production implementation of this requirement exists yet. |
| **Spec-gated** | The owning detail is in a missing normative chapter; implementation would require inventing a contract. |
| **Deferred / optional** | Deliberately outside the current core release or only needed when that capability is selected. |
| **N/A** | The row governs shared documentation or another non-language-specific artifact. |

## Documentation, architecture, and public surface

| Requirement IDs | Work item | C++ | Python | Current evidence / remaining work |
|---|---|---:|---:|---|
| AVUI-DOC-001…007, 009…011 | Normative-document rules, IDs, provenance, review metadata, naming, verification vocabulary | N/A | N/A | **Partial** — checked-in chapters follow the conventions, but the full-set lint, traceability matrix, and Stage 4 review cannot finish without files 10–16. |
| AVUI-DOC-008 | Complete 17-file master set plus generated consolidated Markdown and DOCX | N/A | N/A | **Spec-gated** — only files 00–09 exist; consolidated deliverables are absent. |
| AVUI-ARCH-001 | One language-neutral architecture, two implementation specifications, shared conformance artifacts | Partial | Partial | Both native realizations and shared corpora exist; implementation specs 11/12 and acceptance/traceability file 15 are missing. |
| AVUI-ARCH-002…007 | Library + runner forms, four modes, policy-driven topology, v1 scope exclusions, bounded styling | Done | Done | Implemented across core, headless, declarative, direct-backend, and shared conformance paths. |
| AVUI-ARCH-008 | Keep backend boundary compatible with a future terminal-in-a-pane component | Deferred | Deferred | Boundary is capability-based and does not preclude it; the component itself is explicitly deferred. |
| AVUI-CPP-001 | C++17 core floor with newer language features gated | Done | N/A | CMake enforces C++17 and warning-clean builds. |
| AVUI-PY-001 | Pure Python 3.11+ realization with no C++ runtime dependency | N/A | Done | Package and test suite run independently of the C++ library. |
| AVUI-ABI-001 | Stable C ABI plus C, Rust, Go, C#, Swift bindings and optional `avui-host` | Not started | N/A | **Spec-gated** on file 11 and the M6 protocol/host work. |
| AVUI-PORT-001 | Linux, macOS, and Windows as first-class platforms | Done | Partial | C++ and Python now implement Windows VT/legacy/hosted-ConPTY tiering as well as POSIX paths. The remaining gap is platform CI proof, including native-Windows execution of the Python conditional lane; CI work is explicitly deferred for now. |
| AVUI-PORT-002 | Contracted degraded behavior for dumb/remote terminals | Done | Done | Refusal/render-once and bounded capability discovery paths are implemented and tested. |
| AVUI-API-001…002 | Stable IDs, typed public APIs, and no import-time terminal ownership | Done | Done | Core surfaces use stable names/types; construction and imports remain inert. |
| AVUI-DOM-001…009 | Application/view/widget identity, ownership, geometry, selectors, and tree invariants | Done | Done | Implemented in the runtime, widget tree, layout, address, and selector layers. |
| AVUI-STA-001…006 | Orthogonal state dimensions and legal state projection | Done | Done | Runtime, provider, presentation, focus, and visibility/enablement states are typed and covered. |
| AVUI-CTL-001…002 | Optional MCP/AHP adapters, deny-by-default grants, consent, and audit | Spec-gated | Spec-gated | Only an optional removable `cmcp` integration boundary/link smoke test exists. The protocol-neutral control plane and security envelope belong to missing file 10. |
| AVUI-CTL-003…007 | Stable `avui://` object addresses, codec, lifetime, identity-only grammar, allowed chains | Done | Done | Exact codec and allowed-chain corpora pass in both realizations. Snapshot-backed cross-run identity remains conditional on the future snapshot facility, as the requirement states. |

## Runtime, backends, rendering, layout, and interaction

| Requirement IDs | Work item | C++ | Python | Current evidence / remaining work |
|---|---|---:|---:|---|
| AVUI-RUN-001…005 | Four execution modes, deterministic inputs, inert construction, explicit lifecycle | Done | Done | Embedded, declarative, hybrid construction, and headless paths share the semantic core. |
| AVUI-RUN-006 | Managed suspend/resume with terminal release and reacquisition | Done | Done | Both RuntimeSession realizations own commit-or-clear, terminal release, lifecycle/queue/timer gating, sync activity plus Python async activity, backend reacquisition and capability/size rediscovery, widget/focus/theme restoration hooks, and mandatory clear-plus-full repair. C++ declarative applications expose `app.suspend` through the overrideable Ctrl+Z default. |
| AVUI-RUN-007…016 | Single writer, bounded priority queue, scheduler, cancellation, async waits, context enforcement, isolation policy boundary | Done | Done | Native runtime and deterministic virtual-time suites cover these contracts; isolation remains optional. |
| AVUI-RUN-017 | Optional isolated-worker supervision, heartbeat, parent death, restart, retained stale view | Done | Done | Both runtimes now have matching supervised POSIX and Windows transports. POSIX uses spawn-equivalent creation, a private socketpair, descriptor isolation, process groups, pipe EOF, and Linux `PR_SET_PDEATHSIG`. Windows uses suspended `CreateProcessW`, two anonymous pipes, an explicit inherited-handle allowlist, `NUL` standard streams, assign-before-resume kill-on-close Job ownership, and worker-side pipe endpoints. All transports preserve final buffered frames before exit delivery, apply bounded Schema 4.1 I/O/backpressure, and post callbacks on the runtime writer. Real POSIX tests, portable Win32 seam tests, native-Windows conditional tests, and strict MinGW compilation cover the implementation; running the conditional native test on Windows remains portability evidence, not missing product code. |
| AVUI-RUN-018 | Shared framed-envelope wire format | Done | Done | Both runtimes implement Schema 4.1 exactly: uint32 big-endian bounded length excluding itself, flags/type bytes, every registered message code, arbitrary-chunk incremental decoding, and compressed-bit preservation. |
| AVUI-RUN-019 | Safe schema-constrained IPC serialization | Done | Done | JSON is the selected safe negotiated codec. Exact bounded object encoding/decoding requires a non-empty payload-family `$schema` and rejects non-finite, non-JSON, malformed, and structurally excessive values; no pickle, native-object, or code-carrying path exists. |
| AVUI-RUN-020 | HELLO/WELCOME version and feature negotiation | Done | Done | Strict schema-versioned HELLO/WELCOME records carry role, identity, pid, major/minor protocol, capabilities, selected safe codec, compression availability, run/view/config/theme context, and negotiated features. Major mismatch and no-common-codec fail closed; lower minor selects the minimum and disables features introduced later. |
| AVUI-RUN-021 | Revisioned full/delta View-model transfer and desync recovery | Done | Done | Strict schema-versioned `VM_FULL`, `VM_DELTA`, and `VM_REQUEST` payloads use bounded exact JSON and canonical CRC32 snapshots. The worker supervisor accepts only matching per-component revisions, discards stale/out-of-order deltas, requests `desync`, refreshes known components after restart/resize, retains revision state across worker death, and exposes malformed/desync accounting. Mirrored codec and supervisor tests cover CRC failure, all delta operation names, recovery, and accepted-frame delivery. |
| AVUI-RUN-022 | Frame bounds, delivery queues, coalescing, and backpressure | Done | Done | Decoders reject oversize declarations before body allocation. Configurable bounded per-direction queues default to 256, apply append-concat or last-value coalescing before saturation, and return/count backpressure without silent drops. Compression remains an optional negotiated optimization. |
| AVUI-RUN-023 | Malformed-frame accounting, safe error response, and supervised teardown | Done | Done | Reserved flags and unknown framed types are counted/recoverable without hiding later frames; invalid/oversize lengths fail before allocation. The supervisor sends fixed non-disclosing schema-versioned `ERROR` replies for recoverable decoder faults and tears down/restarts the worker on fatal framing or transport failure. |
| AVUI-RUN-024 | Out-of-process `avui-host` mode | Spec-gated | Spec-gated | The common envelope is ready, but host operations depend on the missing file-10 control operation schema and file-11 binding API. |
| AVUI-RUN-025…026 | Application lifecycle state machine, observable transitions, and typed failures | Done | Done | The exact eight-state matrix, application sequence domain, lifecycle events, typed illegal-edge failures, idempotent stop behavior, and cleanup routing are implemented and tested. |
| AVUI-RUN-027 | Isolation/warmth View lifecycle | Done | Done | Application-owned registries implement the exact six-state matrix, two-step activation, guarded monotonic WIP deadlines, canonical and named events, zero-or-one active invariant, atomic one-damage switching, and frame-bound removal. |
| AVUI-RUN-028 | Simplified in-process View lifecycle | Done | Done | The default registry exposes only `ACTIVE`, `INACTIVE`, and `TERMINATED`; warmth/failure distinctions project through orthogonal availability without requiring worker semantics. |
| AVUI-RUN-029 | Fixed startup ordering and restoration on startup failure | Done | Done | Application and RuntimeSession tests cover the ordered lifecycle, pre-terminal validation/construction, post-acquisition restoration, and first-frame boundary. |
| AVUI-RUN-030…031 | Complete shutdown flushing and resource/child cleanup | Partial | Partial | Normal in-process cleanup plus POSIX and Windows isolated-worker terminate/kill/reap, final-frame draining, Job/process-group ownership, and transport-thread joining are complete. Only the persistence flush clause remains, gated by file 13. |
| AVUI-RUN-032 | Configurable staged interrupt policy | Done | Done | Backend-neutral controllers use monotonic double-press escalation, live foreground-scope cancellation, a real confirmation service, orderly-shutdown hooks, and declarative `settings.interrupt`; native signal/control notifications are queued as normalized input before semantic dispatch. |
| AVUI-RUN-033…040 | Backpressure, fairness, runtime budgets, deterministic time, queue observation | Done | Done | Bounded queues, provider/binding policies, counters, and virtual-clock coverage are in place. |
| AVUI-RUN-041…042 | Schema-versioned diagnostics and observability surfaces | Partial | Partial | Structured diagnostics exist; the complete persistence/observability schema and all CLI projections depend on file 13. |
| AVUI-RUN-043 | Runtime-side View interaction-state preservation | Done | Done | Each View retains an exact bounded JSON model owned by the arbiter. Focus, scroll offsets, selections, filters, and other serializable state survive atomic switches, WIP failure, and worker-death/reaping projection; inspection returns safe copies and bounded histories. |
| AVUI-BCK-001…002 | Backend contract and capability profile | Done | Done | Typed backend interfaces and immutable `avui.caps/v1` profiles exist. |
| AVUI-BCK-003 | Optional isolated backend boundary | Done | Done | Isolated workers receive redirected non-terminal standard streams and an explicit IPC-only descriptor/handle allowlist. Worker helper targets use the backend-neutral runtime transport and do not acquire or import terminal backends. |
| AVUI-BCK-004…008 | Terminal ownership boundary, discovery, degradation, and deterministic headless backend | Done | Done | Direct terminal dependencies stay outside core; headless/capability suites are shared in behavior. |
| AVUI-BCK-009 | Windows preferred VT, semantic legacy fallback, and hosted ConPTY tiers | Done | Done | Both realizations provide preferred direct VT, semantic legacy fallback, and scenario-scoped hosted-child ConPTY with bounded I/O and owned tree teardown. |
| AVUI-BCK-010…013 | Probe bounds, resize settle, async wake, and restoration guarantees | Done | Done | POSIX/direct and injected Windows transport tests cover these contracts. |
| AVUI-BCK-014 | Native direct-backend realization profile | Done | Done | Python now matches the complete C++ POSIX/direct-Windows/hosted-ConPTY mechanism set; native-Windows CI proof is tracked under AVUI-PORT-001. |
| AVUI-REN-001…014 | Cell/canvas/display-list model, clipping, damage, diff, transactions, pipeline, cursor/title | Done | Done | Byte-identical frame artifacts and full-pipeline goldens cover both realizations. Every retained Widget extension callback now receives its exact content-rect painter intersected with the full ancestor chain; framework Frame decoration is separately bounded to its non-margin box. The explicit child-overflow policy remains bounded by each widget's own box, nested production drops fold into frame metrics, and strict mode rejects the first ancestor-chain violation. |
| AVUI-TXT-001…007 | UTF-8, graphemes, width, sanitization, tabs, bidi scope, safe styled text | Done | Done | Pinned Unicode 15.1 tables and shared adversarial corpora are implemented. Reduced-motion preference edges now propagate from the scheduler into style resolution, pipeline layout contexts, and mounted animated widgets: blink is stripped from resolved base/part/indicator styles, marquee overflow becomes static ellipsis, indeterminate progress becomes static text, and active visual timers stop/restart immediately. No transition subsystem currently exists; any future transition scheduler must consume the same preference before registering ticks. |
| AVUI-LAY-001…011 | Integer geometry, measurement/arrangement, overflow, inspection, core and staged containers | Done | Done | Stack, Dock, Overlay, Scroll, Flex, Grid, Frame, Tabs/ViewStack, and SplitPane paths are complete. The AVUI-LAY-006 collapse path now carries the exact geometry epoch through both layout-engine sinks, deduplicates per widget/epoch, exposes the widget `too_small` projection in both inspection APIs, and publishes the declarative-runtime `widget.collapsed` diagnostic directly with its widget identity and epoch. Mirrored unit tests plus a native runtime-host repaint/resize integration test cover the contract. |
| AVUI-STY-001…007 | Semantic tokens, bounded selectors, themes, capability degradation, cache invalidation | Done | Done | Shared selector/style corpora and live theme invalidation are green. |
| AVUI-EVT-001…013 | Typed events, normalization, routing, capture/bubble, hit testing, pointer capture, channels | Done | Done | Event router, widget-tree interaction services, and bounded channels are complete. |
| AVUI-FOC-001…008 | Central focus ownership, traversal, scopes, modal traps, restoration | Done | Done | Focus manager and staged overlay/tab/dialog integrations are covered. |
| AVUI-CMD-001…004 | Semantic command registry, typed arguments, layered handlers, keymaps | Done | Done | Registration, validation, invocation, correlation, and binding are implemented. |

## Widgets and data

| Requirement IDs | Work item | C++ | Python | Current evidence / remaining work |
|---|---|---:|---:|---|
| AVUI-WID-001…005 | Widget lifecycle, reactive properties, presentation, registry, construction | Done | Done | Both realizations have native widget bases, owned trees, typed factories, and inert construction. |
| AVUI-WID-006 | Widget snapshot contract | Spec-gated | Spec-gated | Runtime state is structured, but snapshot schema/retention is owned by missing file 13. |
| AVUI-WID-007…020 | Baseline widgets, text editing/viewing, list/tree/table virtualization and interaction | Done | Done | All baseline controls are native, registered, production-pipeline tested, and bounded. Table sorting copies an immutable requested-key snapshot on the writer, computes the stable multi-key index on a bounded worker, completes generation-safely through lane 2, preserves keyed identity, and reports worker saturation without sorting inline. |
| AVUI-WID-021 | Standardized widget export service | Partial | Partial | Individual list/table export behavior exists; the shared export envelope/service depends on file 13. |
| AVUI-WID-022…032 | Staged choice surfaces, dialog, status/notifications, canvas, staged containers, custom registry | Done | Done | The full staged catalog and schemas/factories are implemented in both realizations. |
| AVUI-WID-033 | Snapshot migration for widget state | Spec-gated | Spec-gated | No snapshot version/migration contract exists without file 13. |
| AVUI-WID-034 | Custom painter and safe execution/delegation | Done | Done | Pure painting stays within bounded local painters. Long-running custom-widget work uses the application-owned, lazily started bounded worker facility: only registered qualified free functions (C++) or importable module-level functions (Python) accept and return exact bounded JSON; non-importable callables are rejected, completions return through runtime lane 2, cancellation scopes suppress late delivery, and inspection exposes saturation/failure counters. A real Python spawn-process proof passes only the qualified name and JSON payload. |
| AVUI-WID-035 | Custom widget configuration, inspection, and persistence migration | Partial | Partial | Complete bounded registration metadata, schema construction, both-origin diagnostics, executable factories, and inspection exist. Persisted-state migration remains gated by missing file 13. |
| AVUI-WID-036 | Optional submenu surface | Done | Done | Implemented as part of the staged menu/choice surface. |
| AVUI-DAT-001…009 | Sample envelope, provider lifecycle/manager, retries, freshness, registry | Done | Done | Static/callable/timer/test providers and lifecycle accounting are complete. |
| AVUI-DAT-010 | Provider type registry and applicability matrix | Done | Done | All ten mandatory Table 7.7 provider types are real implementations. Optional `http` and `stream-socket` names are absent unless an embedding registers a concrete extension factory; exact injected registries drive inert validation and live construction, preventing advertised throw-only stubs. The current `system` realization exposes the published Linux `/proc` load/memory surface; no broader counter shape is pinned. |
| AVUI-DAT-011…013 | Command execution, secrets, redaction, sandbox hooks, typed failures | Done | Done | Managed cross-platform execution and closed command configuration are covered. |
| AVUI-DAT-014 | Process-tree ownership and cancellation | Done | Done | Both realizations use POSIX process groups and native Windows kill-on-close Job Objects, with suspended assignment before execution, bounded output, timeout/cancellation, and descendant termination coverage. |
| AVUI-DAT-015…035 | Parsers, bounded buffers, command/stream/file/channel/combined providers, models, binding queues | Done | Done | Shared parser corpora and bounded provider/model/binding suites cover the complete current matrix. |
| AVUI-DAT-036 | Pure transforms and placement of CPU-heavy work | Done | Done | Both registries carry trusted inline/managed-worker placement metadata. Binding engines lazily own bounded non-blocking transform executors, preserve per-binding sample order with one managed chain member in flight, return completions through runtime lane 2, route saturation/transform failures through the declared binding error policy, and expose exact worker counters. |
| AVUI-DAT-037…040 | Endpoint bindings, merge/update/failure policy, live integration | Done | Done | Typed endpoint resolution, delivery, accounting, and failure presentation are complete. |

## Declarative configuration and CLI

| Requirement IDs | Work item | C++ | Python | Current evidence / remaining work |
|---|---|---:|---:|---|
| AVUI-CFG-001…011 | Ten-stage loader through validation, profiles, lint, security, construction | Done | Done | Shared schema/profile/lint artifacts and cross-runtime diagnostic corpora are green. |
| AVUI-CFG-012 | Versioned configuration migrations | Spec-gated | Spec-gated | Schema v1 exists, but no valid source/target migration pair or normative migration chain has been published. |
| AVUI-CFG-013 | Deprecated-key migration fixtures | Deferred | Deferred | No deprecated key exists yet; fixtures become actionable with the first real migration. |
| AVUI-CFG-014…020 | Includes, interpolation, secret handling, deterministic normalization, safe inspection | Done | Done | Composition, resolution, redaction, trust, normalize, and inspect paths are complete. |
| AVUI-CFG-021 | Config packages, SemVer resolution, and lockfile | Spec-gated | Spec-gated | Package/lock format is not present in the checked-in chapters. |
| AVUI-CFG-022 | Declarative/provider/widget registry enablement and closed stable names | Done | Done | Profile-gated stable factories are implemented. |
| AVUI-CFG-023 | Validated live reload with state preservation/control endpoint | Spec-gated | Spec-gated | General reload semantics and control envelope need files 10 and 13. |
| AVUI-CFG-024…031 | Schema metadata, trust classification, overlays, extensions, source/diagnostic fidelity | Done | Done | Both CLIs consume the same generated artifacts and pipeline semantics. |
| AVUI-CFG-032 | Keep config versions separate from snapshot versions | Partial | Partial | Config separation is enforced; the snapshot family itself awaits file 13. |
| AVUI-CLI-001 | Complete command set | Partial | Partial | `validate`, `check`, `config normalize`, `inspect`, `explain-layout`, `doctor`, `version`, `schema`, and `run` exist. `migrate`, `reload`, `record`, and `replay` remain. |
| AVUI-CLI-002 | All config-reading commands use the canonical pipeline | Partial | Partial | Every existing config-reading command does; completion follows the missing commands. |
| AVUI-CLI-003…004 | Stable exit classes and machine-readable diagnostics | Done | Done | JSON/text output and exit mappings are covered by CLI tests. |
| AVUI-CLI-005 | Migration CLI | Spec-gated | Spec-gated | Blocked with AVUI-CFG-012. |
| AVUI-CLI-006 | Reload/control CLI | Spec-gated | Spec-gated | Blocked with AVUI-CFG-023 and file 10. |
| AVUI-CLI-007…008 | Complete shared flags and output shapes | Partial | Partial | Existing commands are aligned; missing command-specific flags/shapes remain. |
| AVUI-CLI-009 | `doctor` capability and environment diagnostics | Done | Done | Native capability/degradation reports are implemented. |
| AVUI-CLI-010 | Record/replay CLI | Spec-gated | Spec-gated | Event/snapshot persistence format belongs to missing file 13. |
| AVUI-CLI-011…012 | Version/schema discovery and no terminal side effects for tooling | Done | Done | Tooling is machine-readable and terminal-inert. |
| AVUI-CLI-013 | Optional control adapter enablement posture | Done | Done | Disabled-by-default/removable build and validation posture exists; adapter operations remain under AVUI-CTL-001…002. |
| AVUI-CLI-014 | Optional `avui new` scaffolding | Deferred / optional | Deferred / optional | Not selected for the current practical pet-project roadmap. |
| AVUI-CLI-015 | Optional editor snippets, gallery generation, and codemods | Deferred / optional | Deferred / optional | Six runnable hand-authored dashboards compose 20 bounded command/stream providers through multiple model bindings into table, list, tree, text, progress, status, and nested container surfaces. Nine Python and two C++ consumer examples additionally exercise the public library API; the latest worker dashboard concurrently computes three qualified-name metric summaries off the writer, returns them through lane 2, and renders their counters and sparklines headlessly. Gallery regression tests enforce provider count, displayed-source coverage, widget diversity, and layout composition. Generation/codemod tooling is not selected. |

## Tags, selections, and agent profile

| Requirement IDs | Work item | C++ | Python | Current evidence / remaining work |
|---|---|---:|---:|---|
| AVUI-TAG-001…021 | Canonical tags, selectors, index, selections, group results and state operations | Done | Done | Shared selector corpus plus live/frozen selection and group-operation suites are green. The optional AVUI-TAG-006 capability is now supported by the common Widget API: registered normalized tag names carry provenance, receive only their exact declared reactive-property values, recompute only on successful dependency invalidations, update the live index/style projection when membership flips, fail derivation faults closed with inspection accounting, and reject direct assignment/removal. |
| AVUI-TAG-022 | Group semantic-command invocation | Partial | Partial | Local invocation with per-member context/outcome isolation exists; externally initiated capability checks depend on file 10. |
| AVUI-TAG-023 | Style/export/snapshot group operations | Partial | Partial | Style-class mutation is complete; shared export and snapshot portions depend on file 13. |
| AVUI-TAG-024 | Transitive bound-provider refresh | Done | Done | Lifecycle-aware deduplicated refresh and exact result aggregation are implemented. |
| AVUI-TAG-025 | Legacy tag/panel migration mapping | Partial | Partial | Runtime legacy shims are absent and mapping has been audited; formal migration fixtures belong to missing file 15. |
| AVUI-TAG-026 | Selector/index telemetry | Spec-gated | Spec-gated | Observability schema belongs to missing file 13. |
| AVUI-AGT-001…002 | Ordinary-widget profile realization and `agent-repl` selection/gating | Done | Done | `agent-repl` extends `dashboard` through the shared generated profile matrix. Transcript, composer, tool inspector, diff viewer, and task graph are ordinary registered widgets; their actions use the ordinary command registry, and dashboard/agent/trusted admission is schema-tested without a parallel framework. |
| AVUI-AGT-003 | Stable registered profile widget set | Partial | Partial | `agent-transcript`, `agent-composer`, `agent-tool-inspector`, `agent-diff-view`, and `agent-graph` are registered under their exact stable names, satisfy the common lifecycle/property/inspection contract, compose or specialize the specified generic widgets, and paint only through the bounded Painter. The only remaining Table 10.1 type is `agent-approval`, spec-gated with AVUI-AGT-009…012 on missing approval/control/security contracts. |
| AVUI-AGT-004 | Bounded virtualized session transcript | Done | Done | Native block models cover all roles/statuses, tool metadata, default 10,000-block drop-oldest retention, stable IDs, follow/pause, grapheme selection/copy, incremental search, collapse summaries, absolute/relative timestamps, accessibility, sanitization, and retention counters. A committed headless golden contains the complete status corpus. |
| AVUI-AGT-005 | Token-adapter transcript streaming and visible sequence gaps | Done | Done | Generic line/token/event adapters and sequencers are native in both runtimes. Frame- or byte-coalesced tokens update only the open model block; deadline flush needs no extra producer chunk, and every detected loss becomes an ordered `INTERRUPTED-GAP` block before a fresh stream segment. |
| AVUI-AGT-006 | Bounded multiline composer, history/undo, registered completion/highlighting, and editable templates | Done | Done | Native `agent-composer` widgets use grapheme-domain `text-area` editing, the 500-entry default history ring, count/byte-bounded undo, stable-name async completion adapters (200 ms/200-candidate defaults), inline registered highlight transforms, and plain-data parameterized template assets. Adapter timeout/failure degrades to ordinary unassisted editing with diagnostics. |
| AVUI-AGT-007 | Strict composer paste sanitization and atomic marked insertion | Done | Done | All paste paths run after the generic 1 MiB transport metadata, strip escapes and controls except structural LF/tab, enforce a configurable 256 KiB default strictly below 1 MiB, reject and count oversized/truncated input, insert one undo atom, retain a marked paste region, and never submit. |
| AVUI-AGT-008 | External editor through managed suspension and sanitized re-read | Done | Done | The C++ declarative host and both direct-embedding APIs provide managed composer editor services. Headless acceptance tests prove terminal release, suspended runtime/focus, capability/resize rediscovery, full frame repair, and re-read through the identical strict paste sanitizer. |
| AVUI-AGT-009…012 | Approval object lifecycle, risk presentation, keyboard flow, timeout/grant policy | Spec-gated | Spec-gated | The dialog/overlay/focus/command/timer foundations exist, but the effective capability-policy engine, external operation routing, consent audit, and security stance details are owned by missing files 10 and 14. |
| AVUI-AGT-013 | Tool-call inspector | Done | Done | Native bounded models and `agent-tool-inspector` widgets show canonical command addresses, redacted arguments, the four lifecycle states, monotonic duration, bounded stdout/stderr/result previews, bounded TextView detail, error digests, and transcript/audit trace IDs. Generic event-stream loss is a visible synthetic row. `tool.cancel` and `tool.retry` are ordinary semantic commands whose enablement and execution both consult a runtime-only host service owning the actual capability/approval policy; absence disables them safely. Empty and redacted fields remain distinct in data and presentation. |
| AVUI-AGT-014 | Virtualized inline/side-by-side diff review | Done | Done | Native `agent-diff-view` models parse sanitized unified diffs with stable hunk/line numbering, syntax-agnostic line classes, grapheme-domain changed spans, explicit truncation/drop counters, and bounded retained bytes/lines/hunks. Only a capped hunk window and capped folded rows reach inert child `text-view` panes; side panes align remove/add groups and share parent-owned scroll. Hunk-index navigation reports `hunk N/M` independently of folds. `diff.apply`/`diff.reject` are ordinary commands whose enablement and execution both consult an injected host service that owns the approval overlay and any eventual write; absent policy fails closed, truncated diffs cannot apply, and the widget exposes no filesystem mutation API. Declarative profile/runtime-host tests and a two-mode styled headless golden cover the complete local contract. |
| AVUI-AGT-015 | Agent/task dependency graph | Done | Done | The registered `agent-graph` composes a virtualized delegation TreeView with an independently focusable detail pane, closed six-state non-color markers, dependency edges, durations, origin/log/approval metadata, and bounded storage. Runtime-only task actions recheck cancel/retry/log/approval capability at execution. Collapsed logical task targets reuse the ordinary tag index, frozen selections, and group-command accounting for capability-checked batch operations. Native and Python tests cover DAG/state/bound validation, focus/commands, tag batches, declarative construction, and a two-frame headless golden; the public example renders a nine-node graph and retries a frozen failed-task set. |
| AVUI-AGT-016 | Agent/REPL cancellation chord policy | Done | Done | Selection-aware `Ctrl+C`, live scope cancellation, exact idle hint, monotonic double-press escalation, real force-quit confirmation, `Ctrl+Q`, and the `Ctrl+\` last-resort path are implemented and tested. Foreground cancellation now projects `CANCELLED` onto a concrete active transcript block in direct controller and declarative-host tests. |
| AVUI-AGT-017 | Rebindable chords and signal-safe cancellation routing | Done | Done | Ordinary defaults remain keymap-rebindable with conflict diagnostics; reserved semantic fallbacks use F10/F12. POSIX signals and Windows control notifications cross bounded queue/self-pipe seams, and injected signal-during-paint tests prove transaction integrity and restoration. Native-Windows execution proof remains tracked separately by AVUI-PORT-001. |
| AVUI-AGT-018…020 | Agent session persistence, sensitivity, and exact resume | Spec-gated | Spec-gated | Composer history/draft fields are declared sensitive and bounded, but snapshot storage, atomic retention, audit, redaction-before-write, and resume mechanics are owned by missing file 13; grant revalidation also needs files 10/14. |
| AVUI-AGT-021 | Shared bounded streaming chain for transcript and tool calls | Done | Done | Transcript tokens and tool lifecycle objects exclusively traverse the generic bounded token/event adapters and sequencers. Both surface gaps; the inspector additionally presents adapter overflow, malformed input, missing sequence, and late-drop accounting as a visible loss row, with no private streaming fast path. |
| AVUI-AGT-022 | Optional registered REPL adapters with graceful failure | Partial | Partial | Completion adapters, sanitized one-way history import, generic line/token/event bridges, and the tool lifecycle event bridge are optional typed runtime seams with no core dependency and diagnostic degradation. Package/plugin discovery and trust enforcement remain gated by missing file 13. |
| AVUI-AGT-023 | Safe cross-object operations palette | Partial | Partial | The locally specified C++/Python surface is complete: one bounded live binding projects registered commands/aliases, providers, and mounted widgets into the ordinary CommandPalette; every interactive query runs through the shared file-08 matcher; ID/type/tag/provenance and recent-action search are covered; disabled rows retain exact non-executing reasons; and typed commands open a bounded keyboard/pointer argument form that parses all seven argument kinds, validates through the command registry before invocation, keeps errors visible, and redacts sensitive entry from paint, inspection, command events, and the input journal. Alias chains carry their merged fixed defaults and final schema. Declared-capability search plus approval/audit routing remain gated by files 10/13/14, so the normative row stays Partial. |
| AVUI-AGT-024 | Restore-first panic reporting and static safe mode | Partial | Partial | Runtime/backend tests cover restoration on normal, cancellation, failure, and partial-startup paths. Crash-report path output and the provider/plugin/transport/command-inert `--safe-mode` UI require file 13’s report format and remaining CLI work. |

## Missing normative chapters

| File | Intended subject | Status and effect |
|---|---|---|
| 10 | Agent/control protocols | **Missing** — blocks the protocol-neutral operation envelope, grants, consent/audit, MCP/AHP adapters, and externally initiated clauses. |
| 11 | C++ implementation and bindings | **Missing** — blocks stable C ABI, language bindings, and `avui-host` packaging details. |
| 12 | Python implementation | **Missing** — Python proceeds from the language-neutral chapters, but normative packaging/realization detail is unavailable. |
| 13 | Persistence, plugins, and observability | **Missing** — blocks snapshots/migrations, record/replay, shared export, plugin isolation details, and final diagnostics/telemetry schemas. |
| 14 | Quality, security, and portability | **Missing** — blocks the normative threat model and final release/CI acceptance matrix. |
| 15 | Acceptance, roadmap, migration, and traceability | **Missing** — blocks the master traceability matrix, migration fixtures, and release acceptance proof. |
| 16 | Appendices | **Missing** — expected to add no new normative behavior, but remains part of AVUI-DOC-008's deliverable set. |

## Milestone view

| Milestone | Status | Summary |
|---|---|---|
| M0 — Core substrate | **Done** | Runtime queue, scheduler, lifecycle, state model, and addresses. |
| M1 — Headless rendering | **Done** | Backend abstraction, Unicode, canvas/display list, diff, frame pipeline, goldens. |
| M2 — Layout and interaction | **Done** | Layouts, styling, input/events, focus, commands, tags. |
| M3 — Widgets and data | **Done** | Baseline widgets, providers/parsers, models, bindings, transforms, virtualization. |
| M4 — Declarative CLI and native backends | **Partial / spec-gated** | Declarative pipeline/runner, the complete POSIX/Windows backend mechanism set, cross-platform owned process execution, and managed terminal suspension/reacquisition are implemented. A fresh audit found no remaining honest self-contained CLI/runtime slice: migration lacks a second schema/transform chain, reload lacks the control/state protocol, record/replay lacks the persisted display-stream format, and complete panic/safe-mode recovery lacks the crash-report/diagnostic-export contracts. Platform CI is separately deferred at the owner's request. |
| M5 — Staged catalog and group operations | **Partial** | Locally specified staged widgets/layouts/selections are implemented; snapshot/export/control/telemetry clauses remain gated. |
| M6 — Isolation, ABI, host, and agent/control capabilities | **Partial / spec-gated** | The locally specified `agent-repl` surfaces, both View lifecycle profiles, exact bounded Schema 4.1 envelope, safe JSON codec, delivery queues, HELLO/WELCOME negotiation, deterministic supervision, matching native POSIX/Windows worker transports, and revisioned View-model transfer now exist in both runtimes. `agent-approval` plus ABI/control/persistence/security portions require their missing owning chapters. |

## Current implementation queue

1. Keep completed product surfaces exercised through substantial runnable examples and close concrete local defects as they are found; do not work on CI for now.
2. Resume migration, reload, record/replay, panic/safe-mode recovery, snapshots, control protocols, IPC/host, bindings, and observability when their owning formats and protocols exist.

Native-platform CI proof remains a known AVUI-PORT-001 gap but is explicitly
outside the current work queue at the owner's request.

The detailed milestone-by-milestone handoff and exact recent test evidence live
in [`AGENTS_CONTEXT.md`](../AGENTS_CONTEXT.md).
