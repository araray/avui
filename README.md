# AVUI

A general-purpose terminal user interface (TUI) framework for rich, responsive,
data-driven text applications — usable as an embeddable library (C++17 / Python
3.11+) and as a standalone CLI runner for declarative application files.

The normative specification lives in `docs/specs/` (files 00–16 of the master
set; the set is a draft under staged review). All design decisions trace to the
ratified decision log (`D-01..D-35`) and correction register (`C-01..C-12`) in
`docs/specs/00-governance.md`.

## Repository layout

| Path | Contents |
|---|---|
| `cpp/` | AVUI/C++17+ realization (`avui_core` library) |
| `python/` | AVUI/Python 3.11+ realization (declarative tooling + native text/render/headless runtime) |
| `docs/specs/` | Normative specification master set |
| `docs/decisions/` | ADRs (process mandated by spec §1.2.3) |
| `scripts/` | Build / test / configure helpers |
| `examples/` | Example applications (from milestone M4) |
| `vendor/` | Dependency submodules (see below) |

## Dependencies (git submodules)

| Submodule | Used for | Consumed by |
|---|---|---|
| `vendor/confy-cpp` | C++ configuration reference checkout | Development reference; not consumed by AVUI |
| `vendor/confy` | Python configuration reference checkout | Development reference; not consumed by AVUI |
| `vendor/cmcpd` (`libcmcp`) | Reserved dependency for future MCP server/client support | Not consumed until the file-10 control contract and AVUI adapter exist |

The source-aware YAML 1.2/JSON `avui.app/v1` pipeline is implemented directly
in AVUI. C++ links `yaml-cpp` and `nlohmann_json` directly, and the Python wheel
has no local-path dependency. The two `confy` checkouts are retained only as
development references. Clone with submodules:

```sh
git clone --recurse-submodules <this-repo>   # or, after the fact:
git submodule update --init
```

## Build and test (C++)

```sh
scripts/configure.sh            # cmake -S . -B build
scripts/build.sh                # cmake --build build
scripts/test.sh                 # ctest + pytest
```

CMake options: `AVUI_BUILD_TESTS` (ON), `AVUI_BUILD_EXAMPLES` (ON), and
`AVUI_BUILD_ANSI_VT` (ON). Disabling ANSI/VT removes only interactive terminal
acquisition: `avui-run` still builds with validation, safe mode, render-once,
layout explanation, and doctor support, and rejects an interactive launch with
a typed environment error. The retired `AVUI_ENABLE_CONFY` option is rejected
because AVUI's canonical configuration pipeline does not use `confy-cpp`.
The MCP and AHP control adapters (spec 10/11) are implemented but excluded
from minimal builds: they compile only when `AVUI_BUILD_ADAPTERS` is `ON`
(default `OFF`), and capability profiles advertise their absence truthfully
when they are not built. There is no `AVUI_ENABLE_MCP` option; passing one
to CMake has no effect.

## Examples and implementation status

The [user guides](docs/guides/README.md) cover getting started in either
realization, core concepts, usage, the complete CLI reference, and
troubleshooting — every command in them has been executed against this
repository. The [example gallery](examples/README.md) includes
command-driven declarative dashboards and standalone C++/Python library
consumers. The [progress matrix](docs/progress_matrix.md) tracks every
canonical requirement currently present in the checked-in specification and
calls out remaining implementation evidence. The [swarm plan](docs/swarm_plan.md) points to the
dependency-safe parallel implementation pack. The [AVUI2 migration guide](docs/config_migration.md)
documents the legacy dialects, security quarantine, CLI, and pure library API.

## Milestone order

Derived from the spec's release staging (`core-1.0` → `staged-1.0` →
`optional-capability`):

- **M0 — Core substrate**: runtime queue, scopes/cancellation, scheduler +
  virtual clock, application lifecycle FSM, `avui://` addressing, state
  dimensions. *(complete)*
- **M1 — Headless rendering**: backend interface + headless backend,
  Cell/Canvas/DisplayList (`avui.display/v1`), damage/diff, frame pipeline,
  Unicode text engine, golden-test harness. *(complete)*
- **M2 — Layout + interaction**: core containers (stack/dock/overlay/scroll),
  FocusManager, input normalization, commands/keymaps, tag predicate core,
  style/theme engine. *(complete)*
- **M3 — Baseline widgets + data**: 8 baseline widgets with virtualization,
  providers + parsers + backpressure, models, bindings/transforms, built-in
  factories, and overlay-stack composition. *(complete)*
- **M4 — Declarative CLI**: `avui.app/v1` loader + validation + trust profiles,
  `avui` CLI (`validate`, `inspect`, `run`, …), and real backends. *(active:
  the shared ten-stage C++/Python declarative pipeline and CLI are complete;
  C++ has the native declarative runtime plus POSIX ANSI/VT and complete
  Windows tiering. Python now matches the backend mechanism set with curses,
  POSIX direct ANSI/VT, preferred Windows VT, semantic legacy Console fallback,
  and scenario-scoped hosted-child ConPTY; native-Windows CI proof remains.
  Python now also has native geometry, pinned Unicode 15.1
  segmentation/width/sanitization, Cell/Canvas/bounded Painter/DisplayList,
  damage/diff, capability-profile, virtual-clock, and transactional headless-
  backend foundations, the deterministic ten-stage frame pipeline, bounded
  priority queue, structured cancellation, monotonic scheduler, ordered
  Application lifecycle, and asyncio-native single-writer RuntimeSession,
  plus the Python-first POSIX stdlib-curses backend with safe tty restoration,
  transactional output, normalized input, resize settle, and event-loop-native
  waits, plus the bounded raw VT normalizer and production POSIX direct ANSI/VT
  backend with layered discovery, bounded probes/cache, signal-safe resize,
  and native async wake, plus the exact native Schema 3.1 `avui://` address codec
  with one-pass UTF-8 percent encoding, canonical comparison, and the complete
  allowed object-chain matrix, followed by the native normalized tag model,
  bounded shared predicate
  compiler, combined event selectors, and incremental document-order tag
  index, plus semantic style tokens, shared-core descendant selectors,
  canonical themes and glyph fallbacks, the fixed cached style cascade,
  capability-aware color degradation, and atomic pipeline/curses theme
  invalidation, followed by the integer-only layout engine, complete box/
  overflow/inspection/oscillation contracts, all nine core and staged
  container policies, and frame-pipeline settle/fallback wiring, then the typed
  reactive-property/coordinator/transaction foundation, followed by the native
  common Widget dual interface, owned lifecycle tree, seven-state data-widget
  presentation machine, and typed stable-name registry/factory/decorator, then
  the native Label/Text control and Stack/Dock/Overlay/ScrollView widgets with
  queue-mediated marquee, clipped child painting, retained scrolling, and
  schema-backed factories, followed by the total registered-name transform
  service and all built-ins plus the native ProgressBar with atomic range,
  formatting, presentation-state, accessibility, and scheduler-animation
  behavior, then the shared application EventEmitter, canonical normalized
  key/chord identity, layered Keymap, typed semantic CommandRegistry, and the
  application-central focus manager with scopes/modal trapping, followed by
  two-phase event routing, hit testing, pointer capture, activation
  convergence, and concrete WidgetTree interaction-service wiring, then the
  complete native Button with mnemonic rendering, semantic activation,
  correlated async busy state, modal confirmation, and lifecycle cleanup,
  followed by the grapheme-safe native TextInput with controlled editing,
  validation, clipboard injection, cursor/scroll behavior, and password-safe
  records, then the bounded multiline TextBuffer with stable identities,
  incremental UTF-8/escape filtering, grapheme-safe replacement, retention,
  and revision-keyed wrap caching, followed by the native virtualized TextView
  with stable scrolling/follow mode, bounded search, highlights, selection/
  copy, safe SGR opt-in rendering, commands, and lifecycle cleanup, then the
  native TextArea editor with grapheme-safe multiline mutation, visual-row
  navigation, cursor ownership, selection/cut/paste, search/highlights, and
  bounded-buffer integration, followed by the observable/addressable native
  model foundation (scalar, object, keyed-list, and host-pruned selection),
  atomic stable-key merges, deterministic 32-bit virtualization primitives,
  the shared registered item-renderer service, and native ListView with bounded
  filtering/sorting, keyed cursor/selection/scroll state, O(visible) rendering,
  semantic interaction, accessibility, export, and lifecycle cleanup, followed
  by bounded record retention/accounting, the typed observable TableModel, and
  native Table with sampled/sticky column sizing, stable asynchronous
  multi-sort, bounded global/per-column filters, pinned horizontal layout,
  keyed row/cell interaction, localized cell failures, accessibility, export,
  and deterministic lifecycle cleanup.
  The baseline catalog now also has an all-factory production-pipeline golden:
  every schema-backed factory constructs through the registry and converges in
  one exact native headless frame, with cross-layer modal overlay composition,
  hit-test order, cursor/title precedence, restoration, and teardown covered.
  Byte-identical C++ golden artifact and frame-stream parity, plus shared tag,
  selector, and style-consumer corpora, remain green. Baseline Python controls
  are now all implemented, schema-backed, and production-pipeline integrated.
  Live Python custom-widget registries now snapshot directly into exact inert
  stage 6–10 catalogs, preserving schemas and structural metadata without
  factory execution; explicit registry creation remains the behavior boundary.
  The staged Python catalog now also includes native Checkbox/RadioGroup/
  Toggle, TreeView, Select/Menu/CommandPalette, Dialog, StatusBar/
  NotificationCenter, CanvasWidget, Flex/Grid, themed Frame/panel, Tabs/
  ViewStack, and SplitPane factory sets. Flex and Grid expose the same bounded
  grow/shrink, alignment, track, gap, and placement configuration as the native
  C++ widgets. Frame adds its exact-one-child box model, bounded live title/
  footer/padding, semantic style parts, capability-selected border glyphs, and
  collapsed shell fallback. Tabs keeps inactive pages mounted but hidden and
  zero-arranged, retains their local state, and restores per-page focus through
  atomic bounded activation. SplitPane adds weighted/minimum-constrained
  regions, themed captured dividers, and persistent exact resize ratios. All
  run through the ordinary live property-binding and headless frame paths.
  Dialog supplies owned modal/modeless overlays, focus restoration, bounded
  scrolling, semantic actions, and the concrete FIFO Button-confirmation
  service through the same runtime and headless pipeline. StatusBar exposes
  ordered presentation-aware fields and transitive provider refresh; shared
  selector-consumer parity is proven across direct/index/style/channel
  surfaces;
  NotificationCenter adds bounded focus-neutral timed overlays, mute/overflow
  policy, semantic events/commands, and a real Dialog-backed history view.
  CanvasWidget resolves typed registered renderers or runtime-only in-code
  callbacks into immutable style/accessibility context and a local bounded
  Painter; strict mode faults on escape attempts while production counts
  clipped writes.
  The native Python data runtime now also includes the exact immutable sample
  envelope, eight-state provider lifecycle, scheduler-driven retry/slow-probe/
  freshness behavior, provider-scoped manager with lane-2 fan-out/coalescing,
  pure freshness projection, and real static/callable/timer/test providers in
  a closed registry. The complete eleven-parser matrix is native too, backed
  by the shared C++/Python conformance corpus, deterministic step-bounded
  regex VM, incremental configured decoding, cross-chunk ANSI/OSC containment,
  tab handling, exact-JSON validation, and first-class malformed accounting.
  Managed POSIX process execution is native as well: argv/cmd/shell forms,
  bounded incremental pipes, owned process-group timeout/cancellation,
  stderr policy, typed failures, sandbox-hook integration, and cross-chunk
  exact-value redaction all run off the writer context. The typed command layer
  now adds bounded point-of-use secret resolution, exact-one-element parameter
  insertion, explicit-shell quoting diagnostics, pre-parser redaction, total
  parser/result projection, and its own bounded worker. The real pull
  CommandProvider now adds manager-owned async lifecycle, monotonic scheduling/
  retries, all bounded overlap policies and counters, exact rebind cancellation
  and immediate rerun, plus generation-safe lane-2 completion delivery. The
  bounded push/append CommandStreamProvider is native too: it performs
  non-retaining incremental execution/parsing off the writer, exact 512-record-
  or-50-ms batching, all four bounded retention policies including source-
  pausing block, observable drop/parser accounting, retry/rebind/cancellation,
  and generation-safe lane-2 delivery. `command` and `command-stream` now have
  complete stable-name factories. Native file read/tail is now complete as
  well: bounded whole-file snapshots and incremental follow mode run off the
  writer, preserve parser state across sweeps, detect replace/truncate
  rotation, resolve and redact secret-backed paths at point of use, apply
  bounded buffering/backpressure, and self-heal through retry/slow probes.
  `file` now has its complete stable-name factory. The closed native Linux
  system surface is present too: bounded `loadavg` and parser-backed `meminfo`
  snapshots use the ordinary retry/freshness lifecycle and a stable `system`
  factory. Typed in-process channels are native as well: shared bounded
  event/tag selectors, keyboard-broadcast exclusion, scope-owned subscriptions,
  fixed-capacity append buffering, lane-2 batch delivery, loss accounting, and
  the stable `channel` factory now form one complete path. Native combined
  providers complete the core matrix with push/pull latest-all/latest-any
  snapshots, transactional member subscriptions, per-instance merge behavior,
  and explicit rejection of the draft's unbounded sequence-window spelling.
  The remaining Table 7.16 binding-queue stage is native too: fixed-depth
  latest/every-N/window delivery, coalesce/drop/pause overflow, immutable
  envelope aggregation, and exact overload counters feed the complete live
  endpoint, transform, validation, assignment, failure-policy, and freshness
  path. Trusted CPU-heavy transforms can be placed on lazy bounded managed
  workers in both runtimes; chains remain ordered per binding and complete
  through runtime lane 2 with saturation routed to the binding error policy.
  The configurable staged interrupt policy is implemented in both runtimes:
  selection-aware `Ctrl+C` precedence, foreground-scope cancellation, exact
  monotonic double-press escalation, real force-quit confirmation, orderly
  quit, and signal/control-event translation all stay behind normalized input
  and the single-writer frame boundary.
  The first cohesive `agent-repl` surface is now native in both runtimes:
  `agent-transcript` is a registered `text-view` specialization over a bounded
  append-only role/status block model, with frame-coalesced token streaming,
  visible sequence-gap blocks, follow/search/selection, collapse and timestamp
  commands, accessibility projection, declarative profile gating, and real
  interrupt-to-`CANCELLED` integration.
  The complete POSIX and Windows VT/legacy/hosted-ConPTY backend mechanism set
  is implemented in both runtimes; native-platform CI proof remains deferred.
  The restored 00–16 specification set now makes the remaining persistence,
  control, plugin, ABI, and observability work concrete.)*
- **M5 — Staged-1.0**: C++ selection sets and group operations are complete;
  native Python now has the Application-scoped named live/frozen selection
  core and exact `avui.selection/v1` output over the shared address/tag
  foundation, plus uniform query/selection group-result accounting and the
  total visibility/enablement operation rows and heterogeneous atomic
  per-target property assignment, document-ordered focus-first-eligible, and
  provenance-safe apply/remove style-class operations, plus local semantic
  command invocation with per-member context and isolated outcomes, and
  lifecycle-aware refresh of transitively bound providers;
  staged controls, surfaces, Canvas, and the complete staged container set are
  integrated: Flex, Grid, themed Frame/panel, state-preserving Tabs/ViewStack,
  and draggable, minimum-constrained SplitPane. Remaining tag telemetry,
  external authorization, migration, and custom-widget persistence clauses are
  tracked explicitly in the progress matrix.
- **M6 — Partial**: the complete local `agent-repl` widget surface,
  protocol-neutral control plane, approvals, snapshots, audit storage, and
  Python application recording are implemented. General plugins/DI and
  observability, native reconstructed recording, C ABI/host/bindings, and the
  optional MCP/AHP adapters remain concrete implementation work; none is
  blocked by a missing specification chapter.
